"""Business logic shared by slash commands and interactive views."""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import socket
import time
from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import psutil

from .audit import AuditLogger
from .checks import RateLimiter, ensure_not_blocked
from .config import Settings
from .constants import (
    COLOR_ACCENT,
    COLOR_ERROR,
    COLOR_INFO,
    COLOR_SUCCESS,
    COLOR_WARNING,
    CONTAINER_PREFIX,
    MAX_CPU,
    MAX_DISK_GB,
    MAX_RAM_MB,
    MIN_CPU,
    MIN_DISK_GB,
    MIN_RAM_MB,
    OSImage,
    Plan,
)
from .database import Database
from .embeds import Embeds
from .errors import (
    AmbiguousInstance,
    DeployError,
    MaintenanceError,
    NotFoundError,
    OwnerOnly,
    QuotaError,
    TitanCloudError,
    ValidationError,
)
from .lxc import LXCInfo, LXCManager, strip_ansi
from .network import NetworkManager
from .provisioning import provision_container, wait_for_tcp
from .utils import (
    code_block,
    generate_instance_id,
    generate_password,
    iso,
    now_iso,
    parse_iso,
    sanitize_name,
    truncate,
    utcnow,
    validate_ssh_key,
)

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Host info & quota helpers
# ---------------------------------------------------------------------------
def _collect_host_stats(settings: Settings, db: Database, lxc_version: str) -> dict[str, Any]:
    cpu_count = psutil.cpu_count(logical=True) or 1
    try:
        cpu_percent = float(psutil.cpu_percent(interval=0.25))
    except Exception:
        cpu_percent = 0.0
    mem = psutil.virtual_memory()
    disk_path = settings.lxc_path if Path(settings.lxc_path).exists() else Path("/")
    try:
        disk = psutil.disk_usage(str(disk_path))
        disk_info = {
            "total": int(disk.total),
            "used": int(disk.used),
            "free": int(disk.free),
            "percent": float(disk.percent),
            "path": str(disk_path),
        }
    except Exception:
        disk_info = {"total": 0, "used": 0, "free": 0, "percent": 0.0, "path": str(disk_path)}
    try:
        load = tuple(round(v, 2) for v in os.getloadavg())
    except (AttributeError, OSError):
        load = (0.0, 0.0, 0.0)
    memory = {
        "total": int(mem.total),
        "used": int(mem.used),
        "available": int(mem.available),
        "percent": float(mem.percent),
    }
    try:
        uptime_seconds = max(0.0, time.time() - psutil.boot_time())
    except Exception:
        uptime_seconds = 0.0
    counts = db.stats()
    data: dict[str, Any] = {
        "hostname": socket.gethostname(),
        "cpu_count": cpu_count,
        "cpu_percent": round(cpu_percent, 2),
        "memory": memory,
        "disk": disk_info,
        "load_avg": load,
        "uptime_seconds": uptime_seconds,
        "lxc_version": lxc_version,
        "running": counts.get("running", 0),
        "stopped": counts.get("stopped", 0),
        "frozen": counts.get("frozen", 0),
        "owners": counts.get("owners", 0),
    }
    return data


async def get_host_stats(settings: Settings, db: Database, lxc_version: str) -> dict[str, Any]:
    return await asyncio.to_thread(_collect_host_stats, settings, db, lxc_version)


def effective_limits(db: Database, settings: Settings, user_id: int) -> dict[str, int]:
    row = db.get_user(user_id) or {}

    def pick(field: str, default: int) -> int:
        value = row.get(field)
        return int(value) if value is not None and int(value) > 0 else int(default)

    return {
        "instances": pick("max_instances", settings.max_instances_per_user),
        "cpu": pick("max_cpu", settings.max_user_cpu),
        "ram_mb": pick("max_ram_mb", settings.max_user_ram_mb),
        "disk_gb": pick("max_disk_gb", settings.max_user_disk_gb),
    }


def maintenance_enabled(db: Database) -> bool:
    return db.get_bool_setting("maintenance", False)


def _validate_range(name: str, value: int, minimum: int, maximum: int, unit: str = "") -> None:
    if value < minimum or value > maximum:
        suffix = f" {unit}" if unit else ""
        raise ValidationError(f"{name} must be between {minimum} and {maximum}{suffix} (got {value}).")


# ---------------------------------------------------------------------------
# Deployer
# ---------------------------------------------------------------------------
class DeployService:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        lxc: LXCManager,
        network: NetworkManager,
        embeds: Embeds,
        audit: AuditLogger,
    ) -> None:
        self.settings = settings
        self.db = db
        self.lxc = lxc
        self.network = network
        self.embeds = embeds
        self.audit = audit
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------
    def _resolve_specs(
        self,
        image: OSImage,
        plan: Plan | None,
        cpu: int | None,
        ram_mb: int | None,
        disk_gb: int | None,
    ) -> tuple[int, int, int, str]:
        if plan is not None:
            cpu = cpu if cpu is not None else plan.cpu
            ram_mb = ram_mb if ram_mb is not None else plan.ram_mb
            disk_gb = disk_gb if disk_gb is not None else plan.disk_gb
            plan_key = plan.key
        else:
            cpu = cpu if cpu is not None else 1
            ram_mb = ram_mb if ram_mb is not None else 1024
            disk_gb = disk_gb if disk_gb is not None else 10
            plan_key = "custom"
        cpu = int(cpu or 0)
        ram_mb = int(ram_mb or 0)
        disk_gb = int(disk_gb or 0)
        _validate_range("CPU", cpu, MIN_CPU, min(MAX_CPU, self.settings.max_cpu_per_instance), "vCPU")
        _validate_range("RAM", ram_mb, MIN_RAM_MB, min(MAX_RAM_MB, self.settings.max_ram_mb_per_instance), "MB")
        _validate_range("Disk", disk_gb, MIN_DISK_GB, min(MAX_DISK_GB, self.settings.max_disk_gb_per_instance), "GB")
        _ = image
        return cpu, ram_mb, disk_gb, plan_key

    def _check_quotas(self, owner_id: int, owner_label: str, cpu: int, ram_mb: int, disk_gb: int) -> None:
        total = self.db.count_instances()
        if total >= self.settings.max_instances_total:
            raise QuotaError(
                f"The host is at its instance limit ({self.settings.max_instances_total}). "
                "Delete an instance or raise `MAX_INSTANCES_TOTAL`."
            )
        limits = effective_limits(self.db, self.settings, owner_id)
        used = self.db.sum_resources(owner_id)
        if used["count"] + 1 > limits["instances"]:
            raise QuotaError(
                f"{owner_label} already has {used['count']} instance(s); the limit is {limits['instances']}. "
                "An admin can raise it with `/setquota`."
            )
        if used["cpu"] + cpu > limits["cpu"]:
            raise QuotaError(
                f"{owner_label} would use {used['cpu'] + cpu} vCPU, above the quota of {limits['cpu']}. "
                "An admin can raise it with `/setquota`."
            )
        if used["ram_mb"] + ram_mb > limits["ram_mb"]:
            raise QuotaError(
                f"{owner_label} would use {used['ram_mb'] + ram_mb} MB RAM, above the quota of {limits['ram_mb']} MB."
            )
        if used["disk_gb"] + disk_gb > limits["disk_gb"]:
            raise QuotaError(
                f"{owner_label} would use {used['disk_gb'] + disk_gb} GB disk, above the quota of {limits['disk_gb']} GB."
            )

        # Host overcommit checks.
        host = _collect_host_stats(self.settings, self.db, "")
        total_alloc = self.db.sum_resources()
        host_ram_mb = host["memory"]["total"] / (1024 * 1024)
        max_ram_mb = host_ram_mb * self.settings.overcommit_ram
        if total_alloc["ram_mb"] + ram_mb > max_ram_mb:
            raise QuotaError(
                f"Host memory capacity exceeded: allocated {total_alloc['ram_mb']} MB + {ram_mb} MB "
                f"> {int(max_ram_mb)} MB (overcommit ×{self.settings.overcommit_ram:g})."
            )
        max_cpu = host["cpu_count"] * self.settings.overcommit_cpu
        if total_alloc["cpu"] + cpu > max_cpu:
            raise QuotaError(
                f"Host CPU capacity exceeded: allocated {total_alloc['cpu']} + {cpu} vCPU "
                f"> {max_cpu:g} vCPU (overcommit ×{self.settings.overcommit_cpu:g})."
            )
        min_free_gb = self.settings.min_free_disk_gb
        if host["disk"]["free"] < min_free_gb * 1024**3:
            raise QuotaError(
                f"Host disk is too full ({host['disk']['free'] / 1024**3:.1f} GB free); "
                f"at least {min_free_gb} GB must remain free."
            )

    def _pick_name(self, requested_name: str | None) -> tuple[str, str, str]:
        """Return (instance_id, lxc_name, display_name)."""

        clean = sanitize_name(requested_name) if requested_name else None
        if requested_name and not clean:
            raise ValidationError(
                "Instance names may only contain letters, numbers and hyphens (max 20 characters, "
                "starting and ending with a letter or number)."
            )
        for _ in range(20):
            instance_id = generate_instance_id()
            if self.db.get_instance(instance_id) is not None:
                continue
            lxc_name = f"{CONTAINER_PREFIX}{clean or instance_id}"
            if self.db.get_instance_by_name(lxc_name) is None and not self.lxc.container_dir(lxc_name).exists():
                return instance_id, lxc_name, clean or lxc_name
        raise ValidationError("Could not allocate a unique instance name. Please try again.")

    async def _allocate_port(self) -> int:
        port = await self.network.pick_port(self.db.allocate_port)
        if port is None:
            raise DeployError("Allocating network port", "No free SSH ports are available in the configured range.")
        return port

    def _expiry_value(self, expiry_days: int | None) -> str | None:
        if not self.settings.enable_expiry:
            return None
        days = self.settings.default_expiry_days if expiry_days is None else int(expiry_days)
        if days <= 0:
            return None
        if days > 3650:
            raise ValidationError("Expiry must be between 0 and 3650 days (0 = never).")
        return iso(utcnow() + timedelta(days=days))

    # ------------------------------------------------------------------
    async def deploy(
        self,
        actor: Any,
        target_user: Any,
        image: OSImage,
        plan: Plan | None,
        *,
        cpu: int | None = None,
        ram_mb: int | None = None,
        disk_gb: int | None = None,
        name: str | None = None,
        expiry_days: int | None = None,
        ssh_key: str | None = None,
        guild_id: int = 0,
        progress: Callable[[int, str, str], Awaitable[None] | None] | None = None,
    ) -> tuple[dict[str, Any], str, str, list[str]]:
        """Create and provision a brand new privileged LXC instance."""

        async def report(step: int, stage: str, detail: str = "") -> None:
            if progress is None:
                return
            try:
                result = progress(step, stage, detail)
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                log.debug("deploy progress callback failed", exc_info=True)

        if ssh_key is not None:
            ssh_key = validate_ssh_key(ssh_key)
            if not ssh_key:
                raise ValidationError("That SSH public key is not valid. Provide a single OpenSSH public key line.")

        cpu, ram_mb, disk_gb, plan_key = self._resolve_specs(image, plan, cpu, ram_mb, disk_gb)
        owner_id = int(target_user.id)
        owner_label = getattr(target_user, "mention", None) or str(target_user)
        ensure_not_blocked(self.db, owner_id)
        self._check_quotas(owner_id, owner_label, cpu, ram_mb, disk_gb)
        expiry = self._expiry_value(expiry_days)

        async with self._lock:
            await report(1, "Validating request", "Checking permissions and image availability")
            if not await self.lxc.is_installed():
                raise DeployError("Checking host", "LXC tools are not installed on this host. Run install.sh.")
            if not self.network.bridge_exists():
                raise DeployError(
                    "Checking host",
                    f"The LXC bridge `{self.settings.bridge}` is missing. Start `lxc-net` or re-run install.sh.",
                )

            await report(2, "Allocating resources", "Reserving a container name and SSH port")
            instance_id, lxc_name, display_name = self._pick_name(name)
            port = await self._allocate_port()
            password = generate_password(20)
            warnings: list[str] = []
            host = _collect_host_stats(self.settings, self.db, "")
            if host["disk"]["free"] < disk_gb * 1024**3:
                warnings.append(
                    f"Host free disk ({host['disk']['free'] / 1024**3:.1f} GB) is below the soft quota "
                    f"of {disk_gb} GB."
                )

            record = self.db.create_instance(
                {
                    "id": instance_id,
                    "name": lxc_name,
                    "display_name": display_name,
                    "owner_id": owner_id,
                    "owner_name": str(getattr(target_user, "name", target_user)),
                    "guild_id": int(guild_id or 0),
                    "os_key": image.key,
                    "distro": image.distro,
                    "release": image.release,
                    "arch": image.arch,
                    "cpu": cpu,
                    "ram_mb": ram_mb,
                    "disk_gb": disk_gb,
                    "plan": plan_key,
                    "ssh_port": port,
                    "root_password": password,
                    "ssh_key": ssh_key,
                    "status": "deploying",
                    "expires_at": expiry,
                }
            )

            stage = "Preparing"
            try:
                await report(3, "Downloading OS image", f"{image.name} — this can take a few minutes")

                async def create_progress(elapsed: float) -> None:
                    await report(3, "Downloading OS image", f"{image.name} — {elapsed:.0f}s elapsed")

                result = await self.lxc.create(lxc_name, image, progress=create_progress)
                if not result.ok:
                    raise DeployError(
                        "Downloading OS image",
                        "lxc-create failed. The image or release may be unavailable.",
                        result.tail(1000),
                    )

                await report(4, "Configuring container", "Applying privileged profile and cgroup limits")
                stage = "Configuring container"
                await self.lxc.apply_config(lxc_name, cpu, ram_mb)

                await report(5, "Booting container", "Starting the container and waiting for networking")
                stage = "Booting container"
                start_result = await self.lxc.start(lxc_name)
                if not start_result.ok:
                    raise DeployError("Booting container", "lxc-start failed.", start_result.tail(900))
                ip = await self.lxc.wait_for_ip(lxc_name, timeout=110)
                if not ip:
                    raise DeployError("Booting container", "The container did not obtain an IP address in time.")
                self.db.update_instance(instance_id, ip=ip)
                record = self.db.get_instance(instance_id) or record

                await report(6, "Provisioning SSH", "Installing OpenSSH, tools and shell profile")

                async def provision_progress(message: str) -> None:
                    await report(6, "Provisioning SSH", message)

                provision = await provision_container(
                    self.lxc,
                    self.settings,
                    record,
                    password,
                    ssh_key,
                    progress=provision_progress,
                )
                if not provision.ok:
                    raise DeployError("Provisioning SSH", provision.error or "Provisioning failed.")
                warnings.extend(provision.warnings)

                await report(7, "Finalizing", "Publishing SSH port-forward and saving state")
                stage = "Finalizing"
                started_iso = now_iso()
                updated = self.db.update_instance(
                    instance_id,
                    status="running",
                    ip=ip,
                    last_started_at=started_iso,
                    expiry_warned=0,
                ) or record
                ok_rules, rule_msg = await self.network.sync_rules(
                    self.db.list_instances(), self.db.all_forwards()
                )
                if not ok_rules:
                    warnings.append(f"Firewall rules could not be applied: {rule_msg}")
                submit_host = await self.network.resolve_public_host()
                _ = submit_host
                ssh_command = self.network.ssh_command(port)
                return updated, ssh_command, password, warnings

            except Exception as exc:
                await self._rollback_new(instance_id, lxc_name)
                if isinstance(exc, DeployError):
                    raise
                if isinstance(exc, TitanCloudError):
                    raise
                log.exception("Unexpected deploy failure for %s", lxc_name)
                raise DeployError(stage, f"Unexpected error: {exc}") from exc

    async def _rollback_new(self, instance_id: str, lxc_name: str) -> None:
        try:
            await self.lxc.stop(lxc_name, force=True)
        except Exception:
            pass
        try:
            if await self.lxc.exists(lxc_name):
                await self.lxc.destroy(lxc_name)
        except Exception:
            log.exception("Rollback destroy failed for %s", lxc_name)
        try:
            self.db.delete_instance(instance_id)
        except Exception:
            log.exception("Rollback DB cleanup failed for %s", instance_id)
        try:
            await self.network.sync_rules(self.db.list_instances(), self.db.all_forwards())
        except Exception:
            pass

    # ------------------------------------------------------------------
    async def recreate(
        self,
        instance: dict[str, Any],
        image: OSImage,
        actor: Any,
        *,
        progress: Callable[[int, str, str], Awaitable[None] | None] | None = None,
    ) -> tuple[dict[str, Any], str, str, list[str]]:
        """Reinstall an existing instance, keeping its ID, port and owner."""

        async def report(step: int, stage: str, detail: str = "") -> None:
            if progress is None:
                return
            try:
                result = progress(step, stage, detail)
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                log.debug("recreate progress callback failed", exc_info=True)

        name = str(instance["name"])
        instance_id = str(instance["id"])
        password = generate_password(20)
        warnings: list[str] = []
        stage = "Preparing"

        async with self._lock:
            await report(1, "Validating reinstall", f"Preparing {image.name}")
            if self.db.count_instances() >= self.settings.max_instances_total + 1:
                # Reinstall keeps the same slot, this is just a sanity guard.
                pass
            await report(2, "Removing old container", "Stopping and deleting the previous rootfs")
            stage = "Removing old container"
            try:
                await self.lxc.stop(name, force=True)
                await self.lxc.destroy(name)
            except Exception as exc:
                raise DeployError(stage, f"Could not remove the old container: {exc}") from exc

            self.db.update_instance(
                instance_id,
                status="deploying",
                os_key=image.key,
                distro=image.distro,
                release=image.release,
                arch=image.arch,
                root_password=password,
                ip=None,
                tmate=None,
                expiry_warned=0,
            )
            self.db.update_instance(
                instance_id, tmate=None, expiry_warned=0
            )
            await self.network.sync_rules(self.db.list_instances(), self.db.all_forwards())
            record = self.db.get_instance(instance_id) or instance

            try:
                await report(3, "Downloading OS image", f"{image.name} — this can take a few minutes")

                async def create_progress(elapsed: float) -> None:
                    await report(3, "Downloading OS image", f"{image.name} — {elapsed:.0f}s elapsed")

                result = await self.lxc.create(name, image, progress=create_progress)
                if not result.ok:
                    raise DeployError("Downloading OS image", "lxc-create failed.", result.tail(1000))

                await report(4, "Configuring container", "Applying privileged profile and cgroup limits")
                stage = "Configuring container"
                await self.lxc.apply_config(name, int(instance["cpu"]), int(instance["ram_mb"]))

                await report(5, "Booting container", "Starting the container and waiting for networking")
                stage = "Booting container"
                start_result = await self.lxc.start(name)
                if not start_result.ok:
                    raise DeployError("Booting container", "lxc-start failed.", start_result.tail(900))
                ip = await self.lxc.wait_for_ip(name, timeout=110)
                if not ip:
                    raise DeployError("Booting container", "The container did not obtain an IP address in time.")
                self.db.update_instance(instance_id, ip=ip)
                record = self.db.get_instance(instance_id) or record

                await report(6, "Provisioning SSH", "Installing OpenSSH, tools and shell profile")

                async def provision_progress(message: str) -> None:
                    await report(6, "Provisioning SSH", message)

                provision = await provision_container(
                    self.lxc,
                    self.settings,
                    record,
                    password,
                    record.get("ssh_key"),
                    progress=provision_progress,
                )
                if not provision.ok:
                    raise DeployError("Provisioning SSH", provision.error or "Provisioning failed.")
                warnings.extend(provision.warnings)

                await report(7, "Finalizing", "Publishing SSH port-forward and saving state")
                stage = "Finalizing"
                updated = self.db.update_instance(
                    instance_id,
                    status="running",
                    ip=ip,
                    last_started_at=now_iso(),
                    expiry_warned=0,
                ) or record
                ok_rules, rule_msg = await self.network.sync_rules(
                    self.db.list_instances(), self.db.all_forwards()
                )
                if not ok_rules:
                    warnings.append(f"Firewall rules could not be applied: {rule_msg}")
                await self.network.resolve_public_host()
                return updated, self.network.ssh_command(record.get("ssh_port")), password, warnings

            except Exception as exc:
                try:
                    if await self.lxc.exists(name):
                        await self.lxc.destroy(name)
                except Exception:
                    log.exception("Failed to clean up partial reinstall for %s", name)
                self.db.update_instance(instance_id, status="error", ip=None)
                try:
                    await self.network.sync_rules(self.db.list_instances(), self.db.all_forwards())
                except Exception:
                    pass
                if isinstance(exc, DeployError):
                    raise
                if isinstance(exc, TitanCloudError):
                    raise
                log.exception("Unexpected reinstall failure for %s", name)
                raise DeployError(stage, f"Unexpected error: {exc}") from exc

    # ------------------------------------------------------------------
    async def clone(
        self,
        instance: dict[str, Any],
        requested_name: str | None,
        actor: Any,
        *,
        is_admin: bool = False,
    ) -> tuple[dict[str, Any], str, str, list[str]]:
        """Clone an instance into a new container with its own SSH port and password."""

        self.ensure_owner(instance, int(actor.id), is_admin)
        self._guard(instance, int(actor.id), is_admin)
        source_name = str(instance["name"])
        owner_id = int(instance["owner_id"])
        owner_label = f"<@{owner_id}>"
        ensure_not_blocked(self.db, owner_id)
        cpu = int(instance.get("cpu") or 1)
        ram_mb = int(instance.get("ram_mb") or 512)
        disk_gb = int(instance.get("disk_gb") or 5)
        self._check_quotas(owner_id, owner_label, cpu, ram_mb, disk_gb)

        warnings: list[str] = []
        async with self._lock:
            if not await self.lxc.is_installed():
                raise DeployError("Checking host", "LXC tools are not installed on this host.")
            if instance.get("status") in {"deploying", "deleting"}:
                raise ValidationError("This instance is busy. Wait for the current operation to finish.")
            info = await self.lxc.info(source_name)
            if info.missing:
                raise NotFoundError("The source container is missing on the host.")

            instance_id, lxc_name, display_name = self._pick_name(requested_name)
            port = await self._allocate_port()
            password = generate_password(20)
            record = self.db.create_instance(
                {
                    "id": instance_id,
                    "name": lxc_name,
                    "display_name": display_name,
                    "owner_id": owner_id,
                    "owner_name": instance.get("owner_name"),
                    "guild_id": int(instance.get("guild_id") or 0),
                    "os_key": instance.get("os_key"),
                    "distro": instance.get("distro"),
                    "release": instance.get("release"),
                    "arch": instance.get("arch"),
                    "cpu": cpu,
                    "ram_mb": ram_mb,
                    "disk_gb": disk_gb,
                    "plan": instance.get("plan") or "custom",
                    "ssh_port": port,
                    "root_password": password,
                    "ssh_key": instance.get("ssh_key"),
                    "status": "deploying",
                    "expires_at": instance.get("expires_at"),
                }
            )

            was_running = info.running
            was_frozen = info.state == "FROZEN"

            async def resume_source() -> None:
                if not (was_running or was_frozen):
                    return
                start_result = await self.lxc.start(source_name)
                if not start_result.ok:
                    raise TitanCloudError(f"Could not restart source `{source_name}`: {start_result.tail(300)}")
                src_ip = await self.lxc.wait_for_ip(source_name, timeout=110)
                if not src_ip:
                    raise TitanCloudError(f"Source `{source_name}` restarted but did not obtain an IP address in time.")
                if was_frozen:
                    await self.lxc.freeze(source_name)
                    self.db.update_instance(str(instance["id"]), status="frozen", ip=src_ip)
                else:
                    self.db.update_instance(str(instance["id"]), status="running", ip=src_ip)

            try:
                if was_frozen:
                    await self.lxc.unfreeze(source_name)
                if was_running or was_frozen:
                    stop_result = await self.lxc.stop(source_name, force=False)
                    if not stop_result.ok and (await self.lxc.state(source_name)) != "STOPPED":
                        raise DeployError("Stopping source", f"Could not stop `{source_name}` for cloning.")
                copy_result = await self.lxc.copy(source_name, lxc_name)
                if not copy_result.ok:
                    raise DeployError("Copying container", "lxc-copy failed.", copy_result.tail(900))
                await self.lxc.apply_config(
                    lxc_name, cpu, ram_mb, regenerate_mac=True
                )
                start_result = await self.lxc.start(lxc_name)
                if not start_result.ok:
                    raise DeployError("Booting clone", "lxc-start failed.", start_result.tail(900))
                ip = await self.lxc.wait_for_ip(lxc_name, timeout=110)
                if not ip:
                    raise DeployError("Booting clone", "The cloned container did not obtain an IP address in time.")
                await self.lxc.set_password(lxc_name, password)
                updated = self.db.update_instance(
                    instance_id, status="running", ip=ip, last_started_at=now_iso()
                ) or record
                ok_rules, rule_msg = await self.network.sync_rules(
                    self.db.list_instances(), self.db.all_forwards()
                )
                if not ok_rules:
                    warnings.append(f"Firewall rules could not be applied: {rule_msg}")
                ssh_command = self.network.ssh_command(port)
            except Exception as exc:
                try:
                    await self.lxc.stop(lxc_name, force=True)
                    if await self.lxc.exists(lxc_name):
                        await self.lxc.destroy(lxc_name)
                except Exception:
                    log.exception("Failed to clean up partial clone %s", lxc_name)
                self.db.delete_instance(instance_id)
                try:
                    await resume_source()
                except Exception:
                    log.exception("Failed to restart source %s after clone failure", source_name)
                try:
                    await self.network.sync_rules(self.db.list_instances(), self.db.all_forwards())
                except Exception:
                    pass
                if isinstance(exc, TitanCloudError):
                    raise
                log.exception("Unexpected clone failure for %s", lxc_name)
                raise DeployError("Cloning container", f"Unexpected error: {exc}") from exc

            try:
                await resume_source()
            except Exception as exc:
                warnings.append(f"The source instance could not be restarted automatically: {exc}")
            # Rebuild rules again so the source's refreshed IP (or frozen state) is published.
            try:
                ok_rules, rule_msg = await self.network.sync_rules(
                    self.db.list_instances(), self.db.all_forwards()
                )
                if not ok_rules:
                    warnings.append(f"Firewall rules could not be applied: {rule_msg}")
            except Exception as exc:
                warnings.append(f"Firewall rules could not be applied: {exc}")

            await self.audit.log(
                "Instance cloned",
                actor,
                target=f"`{instance_id}` ({lxc_name}) ← `{instance['id']}`",
                details=f"Copy of `{source_name}` • owner <@{owner_id}>",
                color=COLOR_ACCENT,
                emoji="🧬",
            )
            return updated, ssh_command, password, warnings


# ---------------------------------------------------------------------------
# Instance operations
# ---------------------------------------------------------------------------
class InstanceService:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        lxc: LXCManager,
        network: NetworkManager,
        embeds: Embeds,
        audit: AuditLogger,
        limiter: RateLimiter | None = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self.lxc = lxc
        self.network = network
        self.embeds = embeds
        self.audit = audit
        self.limiter = limiter or RateLimiter()
        self.deployer: DeployService | None = None

    # ------------------------------------------------------------------
    # Resolution / guards
    # ------------------------------------------------------------------
    def resolve(self, prefix: str, *, requester_id: int | None = None, is_admin: bool = False) -> dict[str, Any]:
        clean = (prefix or "").strip()
        if not clean:
            raise ValidationError("Provide an instance ID or name.")
        if is_admin or requester_id is None:
            matches = self.db.find_instances(clean, owner_id=None)
            scope_note = ""
        else:
            matches = self.db.find_accessible(clean, int(requester_id))
            scope_note = " in your account"
        if not matches:
            raise NotFoundError(f"No instance matches `{clean}`{scope_note}.")
        if len(matches) > 1:
            raise AmbiguousInstance([f"`{m['id']}` ({m['name']})" for m in matches])
        return matches[0]

    def ensure_access(self, instance: dict[str, Any], user_id: int, is_admin: bool) -> None:
        if is_admin:
            return
        if int(instance.get("owner_id") or 0) == int(user_id):
            return
        if self.db.has_access(str(instance.get("id")), int(user_id)):
            return
        raise OwnerOnly("You do not own or have access to this instance.")

    def ensure_owner(self, instance: dict[str, Any], user_id: int, is_admin: bool) -> None:
        if is_admin:
            return
        if int(instance.get("owner_id") or 0) != int(user_id):
            raise OwnerOnly("Only the instance owner can perform this action.")

    def _guard(self, instance: dict[str, Any], user_id: int, is_admin: bool) -> None:
        self.ensure_access(instance, user_id, is_admin)
        if not is_admin:
            ensure_not_blocked(self.db, user_id)
            if maintenance_enabled(self.db):
                raise MaintenanceError("Maintenance mode is active. Please try again later.")
        if instance.get("status") == "deploying":
            raise ValidationError("This instance is currently being provisioned. Wait a moment and refresh.")

    async def _current_info(self, instance: dict[str, Any]) -> LXCInfo:
        return await self.lxc.info(str(instance["name"]))

    async def _sync(self) -> list[str]:
        ok, message = await self.network.sync_rules(self.db.list_instances(), self.db.all_forwards())
        return [] if ok else [f"Firewall rules could not be applied: {message}"]

    # ------------------------------------------------------------------
    # Power actions
    # ------------------------------------------------------------------
    async def _start_raw(self, instance: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        name = str(instance["name"])
        info = await self._current_info(instance)
        if info.missing:
            self.db.update_instance(str(instance["id"]), status="error", ip=None)
            raise NotFoundError(
                f"The LXC container `{name}` is missing on the host. Use `/delete {instance['id']}` to clean it up."
            )
        if info.state == "FROZEN":
            raise ValidationError("The instance is suspended. Use `/resume` to unfreeze it.")
        warnings: list[str] = []
        if not info.running:
            result = await self.lxc.start(name)
            if not result.ok:
                self.db.update_instance(str(instance["id"]), status="error")
                raise TitanCloudError(f"Could not start `{name}`: {result.tail(500)}")
        ip = await self.lxc.wait_for_ip(name, timeout=110)
        if not ip:
            await self.lxc.stop(name, force=True)
            self.db.update_instance(str(instance["id"]), status="stopped", ip=None)
            raise TitanCloudError(f"`{name}` started but did not obtain an IP address; it was stopped again.")
        updated = self.db.update_instance(
            str(instance["id"]), status="running", ip=ip, last_started_at=now_iso()
        ) or instance
        warnings.extend(await self._sync())
        if not await wait_for_tcp(ip, 22, timeout=30):
            warnings.append("SSH did not answer on port 22 yet. It may still be booting — try again shortly.")
        return updated, warnings

    async def _stop_raw(self, instance: dict[str, Any], force: bool = False) -> tuple[dict[str, Any], list[str]]:
        name = str(instance["name"])
        info = await self._current_info(instance)
        if info.missing:
            self.db.update_instance(str(instance["id"]), status="error", ip=None)
            raise NotFoundError(f"The LXC container `{name}` is missing on the host.")
        if info.state == "FROZEN":
            await self.lxc.unfreeze(name)
        if info.state != "STOPPED":
            result = await self.lxc.stop(name, force=force)
            if not result.ok and (await self.lxc.state(name)) != "STOPPED":
                raise TitanCloudError(f"Could not stop `{name}`: {result.tail(500)}")
        updated = self.db.update_instance(str(instance["id"]), status="stopped") or instance
        warnings = await self._sync()
        return updated, warnings

    async def start(self, instance: dict[str, Any], actor: Any, *, is_admin: bool = False) -> tuple[dict[str, Any], list[str]]:
        self._guard(instance, int(actor.id), is_admin)
        updated, warnings = await self._start_raw(instance)
        await self.audit.log(
            "Instance started", actor, target=f"`{instance['id']}` ({instance['name']})",
            details=f"IP: `{updated.get('ip')}`", color=COLOR_SUCCESS, emoji="🟢",
        )
        return updated, warnings

    async def stop(self, instance: dict[str, Any], actor: Any, *, is_admin: bool = False) -> tuple[dict[str, Any], list[str]]:
        self._guard(instance, int(actor.id), is_admin)
        updated, warnings = await self._stop_raw(instance)
        # An explicit stop is a deliberate user action: disable crash auto-restart.
        if int(instance.get("auto_restart") or 0) == 1:
            updated = self.db.update_instance(str(instance["id"]), auto_restart=0) or updated
            warnings.append("Auto-restart was disabled by the manual stop. Re-enable it with `/autorestart`.")
        await self.audit.log(
            "Instance stopped", actor, target=f"`{instance['id']}` ({instance['name']})",
            color=COLOR_WARNING, emoji="🛑",
        )
        return updated, warnings

    async def kill(self, instance: dict[str, Any], actor: Any, *, is_admin: bool = False) -> tuple[dict[str, Any], list[str]]:
        self._guard(instance, int(actor.id), is_admin)
        updated, warnings = await self._stop_raw(instance, force=True)
        if int(instance.get("auto_restart") or 0) == 1:
            updated = self.db.update_instance(str(instance["id"]), auto_restart=0) or updated
            warnings.append("Auto-restart was disabled by the manual stop. Re-enable it with `/autorestart`.")
        await self.audit.log(
            "Instance force-stopped", actor, target=f"`{instance['id']}` ({instance['name']})",
            color=COLOR_ERROR, emoji="💥",
        )
        return updated, warnings

    async def restart(self, instance: dict[str, Any], actor: Any, *, is_admin: bool = False) -> tuple[dict[str, Any], list[str]]:
        self._guard(instance, int(actor.id), is_admin)
        warnings: list[str] = []
        info = await self._current_info(instance)
        if not info.missing and info.state != "STOPPED":
            _, stop_warn = await self._stop_raw(instance)
            warnings.extend(stop_warn)
        updated, start_warn = await self._start_raw(self.db.get_instance(str(instance["id"])) or instance)
        warnings.extend(start_warn)
        await self.audit.log(
            "Instance restarted", actor, target=f"`{instance['id']}` ({instance['name']})",
            details=f"IP: `{updated.get('ip')}`", color=COLOR_INFO, emoji="🔄",
        )
        return updated, warnings

    async def freeze(self, instance: dict[str, Any], actor: Any, *, is_admin: bool = False) -> tuple[dict[str, Any], list[str]]:
        self._guard(instance, int(actor.id), is_admin)
        name = str(instance["name"])
        info = await self._current_info(instance)
        if info.missing:
            raise NotFoundError(f"The LXC container `{name}` is missing on the host.")
        if info.state != "RUNNING":
            raise ValidationError("Only running instances can be suspended.")
        result = await self.lxc.freeze(name)
        if not result.ok:
            raise TitanCloudError(f"Could not suspend `{name}`: {result.tail(500)}")
        updated = self.db.update_instance(str(instance["id"]), status="frozen") or instance
        warnings = await self._sync()
        await self.audit.log(
            "Instance suspended", actor, target=f"`{instance['id']}` ({instance['name']})",
            color=COLOR_INFO, emoji="🧊",
        )
        return updated, warnings

    async def resume(self, instance: dict[str, Any], actor: Any, *, is_admin: bool = False) -> tuple[dict[str, Any], list[str]]:
        self._guard(instance, int(actor.id), is_admin)
        name = str(instance["name"])
        info = await self._current_info(instance)
        if info.missing:
            raise NotFoundError(f"The LXC container `{name}` is missing on the host.")
        if info.state != "FROZEN":
            raise ValidationError("This instance is not suspended.")
        result = await self.lxc.unfreeze(name)
        if not result.ok:
            raise TitanCloudError(f"Could not resume `{name}`: {result.tail(500)}")
        updated = self.db.update_instance(str(instance["id"]), status="running") or instance
        warnings = await self._sync()
        await self.audit.log(
            "Instance resumed", actor, target=f"`{instance['id']}` ({instance['name']})",
            color=COLOR_SUCCESS, emoji="▶️",
        )
        return updated, warnings

    # ------------------------------------------------------------------
    # Credentials & access
    # ------------------------------------------------------------------
    def ssh_command(self, instance: dict[str, Any]) -> str:
        return self.network.ssh_command(instance.get("ssh_port"))

    async def regen_password(
        self, instance: dict[str, Any], actor: Any, *, is_admin: bool = False
    ) -> tuple[dict[str, Any], str]:
        self._guard(instance, int(actor.id), is_admin)
        self.ensure_owner(instance, int(actor.id), is_admin)
        info = await self._current_info(instance)
        if info.missing:
            raise NotFoundError("The LXC container is missing on the host.")
        if not info.running:
            raise ValidationError("Start the instance before rotating its root password.")
        password = generate_password(20)
        result = await self.lxc.set_password(str(instance["name"]), password)
        if not result.ok:
            raise TitanCloudError(f"Could not update the root password: {result.tail(500)}")
        updated = self.db.update_instance(str(instance["id"]), root_password=password) or instance
        await self.audit.log(
            "Root password rotated", actor, target=f"`{instance['id']}` ({instance['name']})",
            color=COLOR_ACCENT, emoji="🔐",
        )
        return updated, password

    async def add_ssh_key(
        self, instance: dict[str, Any], key: str, actor: Any, *, is_admin: bool = False
    ) -> dict[str, Any]:
        self._guard(instance, int(actor.id), is_admin)
        clean = validate_ssh_key(key)
        if not clean:
            raise ValidationError("Invalid SSH public key. Provide a single OpenSSH public key line.")
        info = await self._current_info(instance)
        if info.missing:
            raise NotFoundError("The LXC container is missing on the host.")
        if not info.running:
            raise ValidationError("Start the instance before adding an SSH key.")
        existing = await self.lxc.read_file(str(instance["name"]), "/root/.ssh/authorized_keys", timeout=20)
        lines = [line.strip() for line in existing.stdout.splitlines() if line.strip()] if existing.ok else []
        if clean not in lines:
            lines.append(clean)
        content = "\n".join(lines) + "\n"
        write = await self.lxc.write_file(str(instance["name"]), "/root/.ssh/authorized_keys", content, mode="600")
        if not write.ok:
            raise TitanCloudError(f"Could not write authorized_keys: {write.tail(400)}")
        await self.lxc.shell(str(instance["name"]), "chmod 700 /root/.ssh && chown -R root:root /root/.ssh", timeout=20)
        updated = self.db.update_instance(str(instance["id"]), ssh_key=clean) or instance
        await self.audit.log(
            "SSH key added", actor, target=f"`{instance['id']}` ({instance['name']})",
            color=COLOR_SUCCESS, emoji="🔑",
        )
        return updated

    # ------------------------------------------------------------------
    # Watchdog / auto-restart
    # ------------------------------------------------------------------
    async def set_auto_restart(
        self, instance: dict[str, Any], enabled: bool, actor: Any, *, is_admin: bool = False
    ) -> dict[str, Any]:
        self._guard(instance, int(actor.id), is_admin)
        info = await self._current_info(instance)
        if info.missing:
            raise NotFoundError("The LXC container is missing on the host.")
        if enabled and not info.running:
            raise ValidationError("Start the instance before enabling auto-restart.")
        updated = self.db.update_instance(
            str(instance["id"]), auto_restart=1 if enabled else 0
        ) or instance
        await self.audit.log(
            "Auto-restart enabled" if enabled else "Auto-restart disabled",
            actor,
            target=f"`{instance['id']}` ({instance['name']})",
            color=COLOR_SUCCESS if enabled else COLOR_INFO,
            emoji="♻️",
        )
        return updated

    async def autoheal(self, instance: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        """Restart an instance whose container stopped unexpectedly (watchdog)."""

        updated, warnings = await self._start_raw(instance)
        await self.audit.log(
            "Instance auto-restarted",
            None,
            target=f"`{instance['id']}` ({instance['name']})",
            details=f"Watchdog restarted the container • IP: `{updated.get('ip')}`",
            color=COLOR_SUCCESS,
            emoji="♻️",
        )
        return updated, warnings

    # ------------------------------------------------------------------
    # Port forwarding
    # ------------------------------------------------------------------
    async def list_forwards(
        self, instance: dict[str, Any], *, requester_id: int, is_admin: bool
    ) -> list[dict[str, Any]]:
        self.ensure_access(instance, requester_id, is_admin)
        return self.db.list_forwards(str(instance["id"]))

    async def add_forward(
        self,
        instance: dict[str, Any],
        public_port: int,
        private_port: int,
        actor: Any,
        *,
        label: str | None = None,
        protocol: str = "tcp",
        is_admin: bool = False,
    ) -> tuple[dict[str, Any], list[str]]:
        self._guard(instance, int(actor.id), is_admin)
        if not self.settings.enable_port_forwards:
            raise ValidationError("Custom port forwarding is disabled in the bot configuration.")
        instance_id = str(instance["id"])
        public_port = int(public_port)
        private_port = int(private_port)
        protocol = (protocol or "tcp").lower()
        start, end = self.settings.port_range_start, self.settings.port_range_end
        if not (start <= public_port <= end):
            raise ValidationError(f"Public port must be inside the configured range **{start}–{end}**.")
        if not (1 <= private_port <= 65535):
            raise ValidationError("Private port must be between **1** and **65535**.")
        if protocol not in {"tcp", "udp"}:
            raise ValidationError("Protocol must be `tcp` or `udp`.")
        if int(instance.get("ssh_port") or 0) == public_port or self.db.port_in_use(public_port):
            raise ValidationError(
                f"Public port **{public_port}** is already assigned to an instance or another forward."
            )
        limit = max(0, int(self.settings.max_forwards_per_instance))
        if self.db.count_forwards(instance_id) >= limit:
            raise ValidationError(f"This instance already has the maximum of **{limit}** port forward(s).")
        clean_label = (label or "").strip()[:40] or None
        forward = self.db.create_forward(
            secrets.token_hex(4),
            instance_id,
            public_port,
            private_port,
            protocol=protocol,
            label=clean_label,
            created_by=int(actor.id),
        )
        warnings = await self._sync()
        await self.audit.log(
            "Port forward added",
            actor,
            target=f"`{instance['id']}` ({instance['name']})",
            details=f"{protocol.upper()} {public_port} → {private_port}",
            color=COLOR_INFO,
            emoji="🔌",
        )
        return forward, warnings

    async def remove_forward(
        self,
        instance: dict[str, Any],
        public_port: int,
        actor: Any,
        *,
        is_admin: bool = False,
    ) -> tuple[dict[str, Any], list[str]]:
        self._guard(instance, int(actor.id), is_admin)
        forward = self.db.get_forward(str(instance["id"]), int(public_port))
        if forward is None:
            raise NotFoundError(f"No port forward uses public port **{public_port}** on this instance.")
        self.db.delete_forward(str(instance["id"]), int(public_port))
        warnings = await self._sync()
        await self.audit.log(
            "Port forward removed",
            actor,
            target=f"`{instance['id']}` ({instance['name']})",
            details=f"{str(forward.get('protocol', 'tcp')).upper()} {public_port} → {forward.get('private_port')}",
            color=COLOR_WARNING,
            emoji="🔌",
        )
        return forward, warnings

    # ------------------------------------------------------------------
    # LXC snapshots
    # ------------------------------------------------------------------
    async def snapshots(
        self, instance: dict[str, Any], *, requester_id: int, is_admin: bool
    ) -> list[dict[str, str]]:
        self.ensure_access(instance, requester_id, is_admin)
        info = await self._current_info(instance)
        if info.missing:
            raise NotFoundError("The LXC container is missing on the host.")
        return await self.lxc.snapshot_list(str(instance["name"]))

    async def create_snapshot(
        self, instance: dict[str, Any], actor: Any, *, comment: str | None = None, is_admin: bool = False
    ) -> dict[str, str]:
        self._guard(instance, int(actor.id), is_admin)
        name = str(instance["name"])
        info = await self._current_info(instance)
        if info.missing:
            raise NotFoundError("The LXC container is missing on the host.")
        if info.state != "STOPPED":
            raise ValidationError(
                "Stop the instance before creating a snapshot so the filesystem is consistent."
            )
        result = await self.lxc.snapshot_create(name, comment)
        if not result.ok:
            raise TitanCloudError(f"Snapshot failed: {result.tail(600)}")
        snapshots = await self.lxc.snapshot_list(name)
        snapshot = snapshots[-1] if snapshots else {"name": "snapshot", "path": "", "info": comment or ""}
        await self.audit.log(
            "Snapshot created",
            actor,
            target=f"`{instance['id']}` ({name})",
            details=f"Snapshot `{snapshot.get('name')}`" + (f" • {comment}" if comment else ""),
            color=COLOR_INFO,
            emoji="📸",
        )
        return snapshot

    async def restore_snapshot(
        self, instance: dict[str, Any], snapshot_name: str, actor: Any, *, is_admin: bool = False
    ) -> tuple[dict[str, Any], list[str]]:
        self._guard(instance, int(actor.id), is_admin)
        name = str(instance["name"])
        info = await self._current_info(instance)
        if info.missing:
            raise NotFoundError("The LXC container is missing on the host.")
        snapshots = await self.lxc.snapshot_list(name)
        match = next((s for s in snapshots if s.get("name") == snapshot_name), None)
        if match is None:
            raise NotFoundError(f"No snapshot named `{snapshot_name}` exists for this instance.")
        was_active = info.running or info.state == "FROZEN"
        if info.state == "FROZEN":
            await self.lxc.unfreeze(name)
        if info.state in {"RUNNING", "FROZEN"}:
            await self.lxc.stop(name, force=False)
        result = await self.lxc.snapshot_restore(name, snapshot_name)
        if not result.ok:
            if was_active:
                try:
                    await self.lxc.start(name)
                except Exception:
                    pass
            raise TitanCloudError(f"Snapshot restore failed: {result.tail(700)}")
        fresh = self.db.get_instance(str(instance["id"])) or instance
        updated, warnings = await self._start_raw(fresh)
        await self.audit.log(
            "Snapshot restored",
            actor,
            target=f"`{instance['id']}` ({name})",
            details=f"Snapshot `{snapshot_name}`",
            color=COLOR_WARNING,
            emoji="📸",
        )
        return updated, warnings

    async def delete_snapshot(
        self, instance: dict[str, Any], snapshot_name: str, actor: Any, *, is_admin: bool = False
    ) -> dict[str, str]:
        self._guard(instance, int(actor.id), is_admin)
        name = str(instance["name"])
        snapshots = await self.lxc.snapshot_list(name)
        match = next((s for s in snapshots if s.get("name") == snapshot_name), None)
        if match is None:
            raise NotFoundError(f"No snapshot named `{snapshot_name}` exists for this instance.")
        result = await self.lxc.snapshot_destroy(name, snapshot_name)
        if not result.ok:
            raise TitanCloudError(f"Could not delete snapshot: {result.tail(500)}")
        await self.audit.log(
            "Snapshot deleted",
            actor,
            target=f"`{instance['id']}` ({name})",
            details=f"Snapshot `{snapshot_name}`",
            color=COLOR_WARNING,
            emoji="🗑️",
        )
        return match

    # ------------------------------------------------------------------
    # Access sharing
    # ------------------------------------------------------------------
    async def share_add(
        self, instance: dict[str, Any], target: Any, actor: Any, *, is_admin: bool = False
    ) -> dict[str, Any]:
        self._guard(instance, int(actor.id), is_admin)
        self.ensure_owner(instance, int(actor.id), is_admin)
        target_id = int(getattr(target, "id", 0))
        if getattr(target, "bot", False):
            raise ValidationError("Bots cannot be granted access.")
        if target_id == int(instance.get("owner_id") or 0):
            raise ValidationError("The owner already has full access.")
        ensure_not_blocked(self.db, target_id)
        row = self.db.add_access(
            str(instance["id"]), target_id, str(getattr(target, "name", target)), int(actor.id)
        )
        await self.audit.log(
            "Instance access granted",
            actor,
            target=f"`{instance['id']}` ({instance['name']})",
            details=f"Shared with <@{target_id}>",
            color=COLOR_ACCENT,
            emoji="🤝",
        )
        return row

    async def share_remove(
        self, instance: dict[str, Any], target: Any, actor: Any, *, is_admin: bool = False
    ) -> bool:
        self._guard(instance, int(actor.id), is_admin)
        self.ensure_owner(instance, int(actor.id), is_admin)
        target_id = int(getattr(target, "id", 0))
        removed = self.db.remove_access(str(instance["id"]), target_id)
        if not removed:
            raise NotFoundError(f"<@{target_id}> does not have shared access to this instance.")
        await self.audit.log(
            "Instance access revoked",
            actor,
            target=f"`{instance['id']}` ({instance['name']})",
            details=f"Removed <@{target_id}>",
            color=COLOR_WARNING,
            emoji="🤝",
        )
        return True

    async def share_list(self, instance: dict[str, Any], *, requester_id: int, is_admin: bool) -> list[dict[str, Any]]:
        self.ensure_access(instance, requester_id, is_admin)
        return self.db.list_access(str(instance["id"]))

    # ------------------------------------------------------------------
    # Backup schedule / usage history
    # ------------------------------------------------------------------
    async def set_backup_schedule(
        self,
        instance: dict[str, Any],
        hours: int,
        keep: int,
        actor: Any,
        *,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        self._guard(instance, int(actor.id), is_admin)
        self.ensure_owner(instance, int(actor.id), is_admin)
        hours = int(hours)
        keep = int(keep)
        if hours < 0 or hours > 720:
            raise ValidationError("Backup interval must be between **0** (disabled) and **720** hours.")
        if hours > 0 and not (1 <= keep <= 50):
            raise ValidationError("Backup retention must be between **1** and **50** archives.")
        if hours == 0:
            keep = 0
        updated = self.db.update_instance(
            str(instance["id"]), backup_schedule_hours=hours, backup_keep=keep
        ) or instance
        await self.audit.log(
            "Backup schedule updated",
            actor,
            target=f"`{instance['id']}` ({instance['name']})",
            details=(
                f"Every {hours}h, keeping {keep} archive(s)"
                if hours > 0
                else "Scheduled backups disabled"
            ),
            color=COLOR_ACCENT,
            emoji="⏰",
        )
        return updated

    async def usage_history(
        self,
        instance: dict[str, Any],
        *,
        hours: int = 24,
        requester_id: int,
        is_admin: bool,
    ) -> dict[str, Any]:
        self.ensure_access(instance, requester_id, is_admin)
        hours = max(1, min(168, int(hours)))
        since = iso(utcnow() - timedelta(hours=hours)) or ""
        rows = self.db.metrics_since(str(instance["id"]), since, limit=1000)

        def stats(field: str) -> tuple[float, float, float]:
            values = [float(row.get(field) or 0.0) for row in rows]
            if not values:
                return 0.0, 0.0, 0.0
            return sum(values) / len(values), max(values), values[-1]

        cpu_avg, cpu_peak, cpu_last = stats("cpu_percent")
        mem_avg, mem_peak, mem_last = stats("memory_bytes")
        latest = rows[-1] if rows else None
        return {
            "hours": hours,
            "rows": rows,
            "count": len(rows),
            "cpu_avg": cpu_avg,
            "cpu_peak": cpu_peak,
            "cpu_last": cpu_last,
            "mem_avg": mem_avg,
            "mem_peak": mem_peak,
            "mem_last": mem_last,
            "latest": latest,
        }

    # ------------------------------------------------------------------
    # Stats / logs / exec
    # ------------------------------------------------------------------
    async def stats(self, instance: dict[str, Any], *, requester_id: int, is_admin: bool) -> dict[str, Any]:
        self.ensure_access(instance, requester_id, is_admin)
        name = str(instance["name"])
        info = await self._current_info(instance)
        if info.missing:
            return {"state": "MISSING", "info": info, "disk_bytes": 0}
        live = await self.lxc.live_stats(name, cores=int(instance.get("cpu") or 1), interval=1.0)
        disk_bytes = await self.lxc.disk_usage_bytes(name)
        live["disk_bytes"] = disk_bytes
        live["name"] = name
        return live

    async def logs(
        self, instance: dict[str, Any], *, lines: int = 40, requester_id: int, is_admin: bool
    ) -> str:
        self.ensure_access(instance, requester_id, is_admin)
        lines = max(1, min(200, int(lines)))
        info = await self._current_info(instance)
        if info.missing:
            raise NotFoundError("The LXC container is missing on the host.")
        if not info.running:
            raise ValidationError("Start the instance before reading its logs.")
        script = (
            f"L={lines}; "
            "if command -v journalctl >/dev/null 2>&1; then "
            "  OUT=$(journalctl -n $L --no-pager -o short-iso 2>/dev/null); "
            "  if [ -n \"$OUT\" ]; then printf '%s\\n' \"$OUT\"; exit 0; fi; "
            "fi; "
            "for f in /var/log/syslog /var/log/messages /var/log/dmesg; do "
            "  if [ -r \"$f\" ]; then tail -n $L \"$f\"; exit 0; fi; "
            "done; "
            "dmesg 2>/dev/null | tail -n $L || echo 'No logs available'"
        )
        result = await self.lxc.shell(str(instance["name"]), script, timeout=30)
        text = strip_ansi(result.stdout + "\n" + result.stderr).strip()
        return text or "No log output available."

    async def exec_command(
        self, instance: dict[str, Any], command: str, *, actor: Any, is_admin: bool = False
    ) -> tuple[int, str]:
        if not is_admin:
            raise OwnerOnly("Command execution is restricted to administrators.")
        self._guard(instance, int(actor.id), is_admin)
        if not self.settings.allow_exec:
            raise ValidationError("Remote command execution is disabled in the bot configuration.")
        command = (command or "").strip()
        if not command:
            raise ValidationError("Provide a command to execute.")
        info = await self._current_info(instance)
        if info.missing:
            raise NotFoundError("The LXC container is missing on the host.")
        if not info.running:
            raise ValidationError("Start the instance before executing commands.")
        result = await self.lxc.shell(str(instance["name"]), command, timeout=45)
        output = strip_ansi(result.stdout + "\n" + result.stderr).strip() or "(no output)"
        await self.audit.log(
            "Command executed", actor, target=f"`{instance['id']}` ({instance['name']})",
            details=f"`{truncate(command, 200)}` → exit {result.returncode}",
            color=COLOR_WARNING if result.returncode else COLOR_INFO, emoji="💻",
        )
        return result.returncode, truncate(output, 1800)

    async def tmate(self, instance: dict[str, Any], actor: Any, *, is_admin: bool = False) -> str:
        self._guard(instance, int(actor.id), is_admin)
        if not self.settings.enable_tmate:
            raise ValidationError("tmate support is disabled. Enable `ENABLE_TMATE=true` and redeploy the instance.")
        info = await self._current_info(instance)
        if info.missing:
            raise NotFoundError("The LXC container is missing on the host.")
        if not info.running:
            raise ValidationError("Start the instance before opening a tmate session.")
        session, error = await self.lxc.start_tmate(str(instance["name"]))
        if not session:
            raise TitanCloudError(f"Could not create a tmate session: {error}")
        self.db.update_instance(str(instance["id"]), tmate=session)
        await self.audit.log(
            "tmate session opened", actor, target=f"`{instance['id']}` ({instance['name']})",
            color=COLOR_ACCENT, emoji="🔗",
        )
        return session

    # ------------------------------------------------------------------
    # Backups
    # ------------------------------------------------------------------
    async def backup(
        self,
        instance: dict[str, Any],
        actor: Any,
        *,
        is_admin: bool = False,
        keep: int | None = None,
    ) -> dict[str, Any]:
        self._guard(instance, int(actor.id), is_admin)
        name = str(instance["name"])
        if not self.lxc.rootfs_path(name).exists():
            raise NotFoundError("The container rootfs is missing; nothing to back up.")
        timestamp = utcnow().strftime("%Y%m%d-%H%M%S")
        backup_id = secrets.token_hex(3)
        while self.db.get_backup(backup_id) is not None:
            backup_id = secrets.token_hex(3)
        dest = self.settings.backup_dir / f"{instance['id']}-{backup_id}-{timestamp}.tar.gz"
        ok, size, error = await self.lxc.backup(name, dest)
        if not ok:
            raise TitanCloudError(f"Backup failed: {error}")
        backup = self.db.create_backup(backup_id, str(instance["id"]), str(dest), size, int(actor.id))
        self.db.update_instance(str(instance["id"]), last_backup_at=now_iso())
        # Rotate old backups.
        backups = self.db.list_backups(str(instance["id"]))
        configured_keep = int(keep) if keep else int(instance.get("backup_keep") or 0)
        retention = configured_keep if configured_keep > 0 else self.settings.backup_keep
        keep_count = max(1, retention)
        for old in backups[keep_count:]:
            try:
                Path(str(old["path"])).unlink(missing_ok=True)
            except OSError:
                pass
            self.db.delete_backup(str(old["id"]))
        await self.audit.log(
            "Backup created", actor, target=f"`{instance['id']}` ({name})",
            details=f"Backup `{backup_id}` • {size / 1024**2:.2f} MB", color=COLOR_INFO, emoji="💾",
        )
        return backup

    async def resolve_backup(self, instance: dict[str, Any], prefix: str) -> dict[str, Any]:
        matches = self.db.find_backup(prefix, str(instance["id"]))
        if not matches:
            raise NotFoundError(f"No backup matches `{prefix}` for instance `{instance['id']}`.")
        if len(matches) > 1:
            raise AmbiguousInstance([f"`{m['id']}`" for m in matches])
        return matches[0]

    async def restore(
        self, instance: dict[str, Any], backup_prefix: str, actor: Any, *, is_admin: bool = False
    ) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
        self._guard(instance, int(actor.id), is_admin)
        backup = await self.resolve_backup(instance, backup_prefix)
        archive = Path(str(backup["path"]))
        if not archive.exists():
            raise NotFoundError("The backup archive is missing from disk.")
        name = str(instance["name"])
        warnings: list[str] = []
        info = await self._current_info(instance)
        if info.running or info.state == "FROZEN":
            if info.state == "FROZEN":
                await self.lxc.unfreeze(name)
            await self.lxc.stop(name, force=False)
        ok, error = await self.lxc.restore(name, archive)
        if not ok:
            # Try to bring the old rootfs back online.
            try:
                await self.lxc.start(name)
            except Exception:
                pass
            raise TitanCloudError(f"Restore failed: {error}")
        updated, start_warn = await self._start_raw(instance)
        warnings.extend(start_warn)
        await self.audit.log(
            "Backup restored", actor, target=f"`{instance['id']}` ({name})",
            details=f"Backup `{backup['id']}`", color=COLOR_WARNING, emoji="♻️",
        )
        return updated, backup, warnings

    async def delete_backup(
        self, instance: dict[str, Any], backup_prefix: str, actor: Any, *, is_admin: bool = False
    ) -> dict[str, Any]:
        self._guard(instance, int(actor.id), is_admin)
        backup = await self.resolve_backup(instance, backup_prefix)
        try:
            Path(str(backup["path"])).unlink(missing_ok=True)
        except OSError:
            pass
        self.db.delete_backup(str(backup["id"]))
        await self.audit.log(
            "Backup deleted", actor, target=f"`{instance['id']}` ({instance['name']})",
            details=f"Backup `{backup['id']}`", color=COLOR_WARNING, emoji="🗑️",
        )
        return backup

    # ------------------------------------------------------------------
    # Administration
    # ------------------------------------------------------------------
    async def delete(self, instance: dict[str, Any], actor: Any, *, is_admin: bool = False) -> None:
        self._guard(instance, int(actor.id), is_admin)
        self.ensure_owner(instance, int(actor.id), is_admin)
        name = str(instance["name"])
        info = await self._current_info(instance)
        if not info.missing:
            await self.lxc.stop(name, force=True)
            result = await self.lxc.destroy(name)
            if not result.ok and await self.lxc.exists(name):
                raise TitanCloudError(f"Could not destroy `{name}`: {result.tail(600)}")
        for backup in self.db.list_backups(str(instance["id"])):
            try:
                Path(str(backup["path"])).unlink(missing_ok=True)
            except OSError:
                pass
        self.db.delete_instance(str(instance["id"]))
        await self._sync()
        await self.audit.log(
            "Instance deleted", actor, target=f"`{instance['id']}` ({name})",
            details=f"Owner: <@{instance['owner_id']}>", color=COLOR_ERROR, emoji="☠️",
        )

    async def transfer(self, instance: dict[str, Any], new_owner: Any, actor: Any) -> dict[str, Any]:
        old_owner = instance.get("owner_id")
        updated = self.db.update_instance(
            str(instance["id"]),
            owner_id=int(new_owner.id),
            owner_name=str(getattr(new_owner, "name", new_owner)),
            expiry_warned=0,
        ) or instance
        await self.audit.log(
            "Instance transferred", actor, target=f"`{instance['id']}` ({instance['name']})",
            details=f"<@{old_owner}> → <@{new_owner.id}>", color=COLOR_ACCENT, emoji="🔁",
        )
        return updated

    async def extend(self, instance: dict[str, Any], days: int, actor: Any) -> dict[str, Any]:
        if days < 0 or days > 3650:
            raise ValidationError("Days must be between 0 and 3650 (0 removes the expiry).")
        if days == 0:
            expires = None
        else:
            current = parse_iso(instance.get("expires_at"))
            base = current if current and current > utcnow() else utcnow()
            expires = iso(base + timedelta(days=days))
        updated = self.db.update_instance(str(instance["id"]), expires_at=expires, expiry_warned=0) or instance
        await self.audit.log(
            "Expiry updated", actor, target=f"`{instance['id']}` ({instance['name']})",
            details="Never expires" if expires is None else f"New expiry: {expires}",
            color=COLOR_INFO, emoji="📅",
        )
        return updated

    async def update_limits(
        self, instance: dict[str, Any], cpu: int, ram_mb: int, actor: Any
    ) -> tuple[dict[str, Any], list[str]]:
        max_cpu = min(MAX_CPU, self.settings.max_cpu_per_instance)
        max_ram = min(MAX_RAM_MB, self.settings.max_ram_mb_per_instance)
        _validate_range("CPU", int(cpu), MIN_CPU, max_cpu, "vCPU")
        _validate_range("RAM", int(ram_mb), MIN_RAM_MB, max_ram, "MB")
        name = str(instance["name"])
        info = await self._current_info(instance)
        if info.missing:
            raise NotFoundError("The LXC container is missing on the host.")
        was_running = info.state == "RUNNING"
        was_frozen = info.state == "FROZEN"
        if was_frozen:
            await self.lxc.unfreeze(name)
        if info.state != "STOPPED":
            await self.lxc.stop(name, force=False)
        await self.lxc.apply_config(name, int(cpu), int(ram_mb))
        warnings: list[str] = []
        fresh = self.db.get_instance(str(instance["id"])) or instance
        if was_running or was_frozen:
            updated, start_warnings = await self._start_raw(fresh)
            warnings.extend(start_warnings)
            if was_frozen:
                freeze_result = await self.lxc.freeze(name)
                if freeze_result.ok:
                    updated = self.db.update_instance(str(instance["id"]), status="frozen") or updated
                else:
                    warnings.append("Limits were applied, but the instance could not be suspended again.")
        else:
            updated = self.db.update_instance(str(instance["id"]), cpu=int(cpu), ram_mb=int(ram_mb)) or fresh
        await self.audit.log(
            "Limits updated", actor, target=f"`{instance['id']}` ({name})",
            details=f"CPU: {instance.get('cpu')} → {cpu} vCPU • RAM: {instance.get('ram_mb')} → {ram_mb} MB",
            color=COLOR_INFO, emoji="🎚️",
        )
        return updated, warnings

    async def reinstall(
        self, instance: dict[str, Any], image: OSImage, actor: Any, *,
        progress: Callable[[int, str, str], Awaitable[None] | None] | None = None,
    ) -> tuple[dict[str, Any], str, str, list[str]]:
        if self.deployer is None:
            raise TitanCloudError("Deploy service is not initialised.")
        result = await self.deployer.recreate(instance, image, actor, progress=progress)
        updated, ssh_command, password, warnings = result
        await self.audit.log(
            "Instance reinstalled", actor, target=f"`{instance['id']}` ({instance['name']})",
            details=f"New OS: {image.name}", color=COLOR_ACCENT, emoji="🧩",
        )
        return updated, ssh_command, password, warnings


# ---------------------------------------------------------------------------
# Miscellaneous helpers used by views/commands
# ---------------------------------------------------------------------------
def format_instance_summary(instance: dict[str, Any]) -> str:
    port = instance.get("ssh_port")
    return (
        f"`{instance['id']}` • {instance.get('os_key')} • "
        f"{instance.get('cpu')} vCPU / {instance.get('ram_mb')} MB • port {port}"
    )


async def probe_ssh(host: str, port: int, timeout: float = 3.0) -> bool:
    try:
        async with asyncio.timeout(timeout):
            reader, writer = await asyncio.open_connection(host, int(port))
            _ = reader
            writer.close()
            await writer.wait_closed()
            return True
    except Exception:
        return False


def reserved_disk_gb(db: Database) -> int:
    return int(db.sum_resources().get("disk_gb", 0))


def backup_total_size(settings: Settings, backups: list[dict[str, Any]]) -> int:
    total = 0
    for backup in backups:
        try:
            total += Path(str(backup.get("path", ""))).stat().st_size
        except OSError:
            total += int(backup.get("size_bytes") or 0)
    _ = settings
    return total


def trim_error(text: str, limit: int = 900) -> str:
    return truncate(code_block(text or "no details"), limit)
