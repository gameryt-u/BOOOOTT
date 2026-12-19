"""Async wrapper around the LXC command line tools.

This module deliberately uses argument lists (never a shell on the host) and
operates only on containers managed by Titancloud.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import shlex
import tempfile
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Settings
from .constants import PIDS_LIMIT
from .utils import (
    CommandResult,
    parse_lxc_human_bytes,
    parse_lxc_seconds,
    run_command,
    run_command_with_progress,
)

log = logging.getLogger(__name__)

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_SAFE_PATH_RE = re.compile(r"^/[A-Za-z0-9_./@+-]+$")


def strip_ansi(text: str | None) -> str:
    return _ANSI_RE.sub("", text or "")


@dataclass(slots=True)
class LXCInfo:
    name: str
    state: str = "UNKNOWN"
    pid: int = 0
    ips: list[str] = field(default_factory=list)
    cpu_seconds: float = 0.0
    memory_bytes: int = 0
    memory_limit_bytes: int = 0
    processes: int = 0
    tx_bytes: int = 0
    rx_bytes: int = 0
    raw: str = ""

    @property
    def missing(self) -> bool:
        return self.state == "MISSING"

    @property
    def running(self) -> bool:
        return self.state == "RUNNING"

    @property
    def ipv4(self) -> str | None:
        for value in self.ips:
            if "." in value and not value.startswith("127."):
                return value
        return None


def parse_lxc_info(output: str, name: str = "") -> LXCInfo:
    info = LXCInfo(name=name, raw=output)
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        if key == "name":
            info.name = value
        elif key == "state":
            info.state = value.upper()
        elif key == "pid":
            try:
                info.pid = int(value)
            except ValueError:
                info.pid = 0
        elif key == "ip":
            for chunk in re.split(r"[,\s]+", value):
                chunk = chunk.strip()
                if chunk and chunk not in info.ips:
                    info.ips.append(chunk)
        elif key == "cpu use":
            info.cpu_seconds = parse_lxc_seconds(value)
        elif key == "memory use":
            info.memory_bytes = parse_lxc_human_bytes(value)
        elif key == "memory limit":
            info.memory_limit_bytes = parse_lxc_human_bytes(value)
        elif key == "processes":
            try:
                info.processes = int(value.split()[0])
            except (ValueError, IndexError):
                info.processes = 0
        elif key == "tx bytes":
            info.tx_bytes = parse_lxc_human_bytes(value)
        elif key == "rx bytes":
            info.rx_bytes = parse_lxc_human_bytes(value)
    if info.state == "UNKNOWN" and not output.strip():
        info.state = "MISSING"
    return info


_SNAPSHOT_LINE_RE = re.compile(r"^([A-Za-z0-9_.-]+)(?:\s+\(([^)]+)\))?(?:\s+(.*))?$")


def parse_snapshot_list(output: str) -> list[dict[str, str]]:
    """Parse ``lxc-snapshot -L`` lines into name/path/info records."""

    snapshots: list[dict[str, str]] = []
    for raw_line in (output or "").splitlines():
        line = strip_ansi(raw_line).strip()
        if not line:
            continue
        lower = line.lower()
        if "no snapshot" in lower or lower.startswith(("snapshot", "list")):
            continue
        match = _SNAPSHOT_LINE_RE.match(line)
        if not match:
            continue
        name = match.group(1)
        if name.lower() in {"name", "none"}:
            continue
        snapshots.append(
            {
                "name": name,
                "path": match.group(2) or "",
                "info": (match.group(3) or "").strip(),
            }
        )
    return snapshots


class LXCManager:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.lxc_path = Path(settings.lxc_path)

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------
    async def version(self) -> str:
        result = await run_command(["lxc-start", "--version"], timeout=10)
        if result.ok:
            return (result.stdout or result.stderr).strip().splitlines()[0]
        return "not installed"

    async def is_installed(self) -> bool:
        result = await run_command(["lxc-info", "--version"], timeout=10)
        return result.ok

    def container_dir(self, name: str) -> Path:
        return self.lxc_path / name

    def config_path(self, name: str) -> Path:
        return self.container_dir(name) / "config"

    def rootfs_path(self, name: str) -> Path:
        return self.container_dir(name) / "rootfs"

    async def list_lxc_names(self) -> list[str]:
        result = await run_command(["lxc-ls", "-1"], timeout=15)
        if not result.ok:
            return []
        return [line.strip() for line in result.stdout.splitlines() if line.strip()]

    # ------------------------------------------------------------------
    # Inspection
    # ------------------------------------------------------------------
    async def info(self, name: str) -> LXCInfo:
        result = await run_command(["lxc-info", "-n", name], timeout=15)
        output = strip_ansi(result.stdout + "\n" + result.stderr)
        if not result.ok:
            return LXCInfo(name=name, state="MISSING", raw=output)
        parsed = parse_lxc_info(result.stdout, name)
        if parsed.state == "UNKNOWN":
            lower = output.lower()
            if "not found" in lower or "does not exist" in lower or "no such" in lower:
                parsed.state = "MISSING"
        return parsed

    async def exists(self, name: str) -> bool:
        info = await self.info(name)
        if not info.missing:
            return True
        return self.config_path(name).exists()

    async def state(self, name: str) -> str:
        return (await self.info(name)).state

    async def wait_for_state(self, name: str, state: str, timeout: float = 60.0) -> bool:
        deadline = time.monotonic() + timeout
        target = state.upper()
        while time.monotonic() < deadline:
            current = await self.state(name)
            if current == target:
                return True
            if current == "MISSING" and target != "MISSING":
                return False
            await asyncio.sleep(1.0)
        return (await self.state(name)) == target

    async def wait_for_ip(self, name: str, timeout: float = 100.0) -> str | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            info = await self.info(name)
            if info.missing or info.state in {"STOPPED", "STOPPING", "ABORTING"}:
                return None
            ip = info.ipv4
            if ip:
                return ip
            await asyncio.sleep(1.5)
        return (await self.info(name)).ipv4

    async def live_stats(self, name: str, cores: int = 1, interval: float = 1.0) -> dict[str, Any]:
        first = await self.info(name)
        if first.missing:
            return {"state": "MISSING"}
        if not first.running:
            return {
                "state": first.state,
                "cpu_percent": 0.0,
                "memory_bytes": first.memory_bytes,
                "memory_limit_bytes": first.memory_limit_bytes,
                "processes": first.processes,
                "tx_bytes": first.tx_bytes,
                "rx_bytes": first.rx_bytes,
                "ip": first.ipv4,
                "cpu_seconds": first.cpu_seconds,
            }
        started = time.monotonic()
        await asyncio.sleep(max(0.2, interval))
        second = await self.info(name)
        elapsed = max(0.2, time.monotonic() - started)
        cpu_delta = max(0.0, second.cpu_seconds - first.cpu_seconds)
        cpu_percent = (cpu_delta / elapsed) / max(1, cores) * 100.0
        cpu_percent = max(0.0, min(100.0 * max(1, cores), cpu_percent))
        return {
            "state": second.state,
            "cpu_percent": round(cpu_percent, 2),
            "memory_bytes": second.memory_bytes,
            "memory_limit_bytes": second.memory_limit_bytes,
            "processes": second.processes,
            "tx_bytes": second.tx_bytes,
            "rx_bytes": second.rx_bytes,
            "ip": second.ipv4,
            "cpu_seconds": second.cpu_seconds,
        }

    async def disk_usage_bytes(self, name: str) -> int:
        rootfs = self.rootfs_path(name)
        if not rootfs.exists():
            return 0
        result = await run_command(["du", "-s", "--block-size=1", str(rootfs)], timeout=120)
        if not result.ok:
            return 0
        first = result.stdout.strip().split()
        try:
            return int(first[0])
        except (ValueError, IndexError):
            return 0

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def create(
        self,
        name: str,
        image: Any,
        *,
        timeout: float | None = None,
        progress: Callable[[float], Awaitable[None] | None] | None = None,
    ) -> CommandResult:
        if self.config_path(name).exists():
            return CommandResult(("lxc-create",), 1, "", f"container directory already exists: {name}", 0.0)
        argv = [
            "lxc-create",
            "-n",
            name,
            "-t",
            "download",
            "--",
            "-d",
            image.distro,
            "-r",
            image.release,
            "-a",
            image.arch,
        ]
        result = await run_command_with_progress(
            argv,
            timeout=timeout or max(600, self.settings.provision_timeout),
            progress=progress,
            tick=5.0,
        )
        if result.ok and not self.config_path(name).exists():
            return CommandResult(
                result.argv,
                1,
                result.stdout,
                result.stderr + "\nlxc-create finished but the container config is missing",
                result.duration,
            )
        return result

    def _cgroup_v2(self) -> bool:
        return Path("/sys/fs/cgroup/cgroup.controllers").exists()

    @staticmethod
    def _generate_mac() -> str:
        tail = [secrets.randbelow(256) for _ in range(3)]
        return "00:16:3e:" + ":".join(f"{b:02x}" for b in tail)

    async def apply_config(
        self,
        name: str,
        cpu: int,
        ram_mb: int,
        auto_start: bool = True,
        *,
        regenerate_mac: bool = False,
    ) -> None:
        """Rewrite the managed parts of an LXC container configuration.

        Titancloud containers are privileged: any ``lxc.idmap`` entries are
        removed and AppArmor confinement is disabled. Resource limits are
        applied through cgroups (v2 by default, v1 fallback).
        """

        config_path = self.config_path(name)
        if not config_path.exists():
            raise FileNotFoundError(f"LXC config not found for {name}")
        original = config_path.read_text(encoding="utf-8", errors="replace")
        original_lines = original.splitlines()

        managed_prefixes = (
            "lxc.apparmor.profile",
            "lxc.cap.drop",
            "lxc.start.auto",
            "lxc.start.delay",
            "lxc.idmap",
            "lxc.cgroup2.cpu.max",
            "lxc.cgroup2.memory.max",
            "lxc.cgroup2.memory.swap.max",
            "lxc.cgroup2.pids.max",
            "lxc.cgroup.cpu.cfs_period_us",
            "lxc.cgroup.cpu.cfs_quota_us",
            "lxc.cgroup.memory.limit_in_bytes",
            "lxc.cgroup.memory.memsw.limit_in_bytes",
            "lxc.cgroup.pids.max",
            "lxc.net.0.type",
            "lxc.net.0.link",
            "lxc.net.0.flags",
        )
        managed_exact = set(managed_prefixes)

        kept: list[str] = []
        has_hwaddr = False
        for line in original_lines:
            key = line.split("=", 1)[0].strip().lower() if "=" in line else ""
            if key == "lxc.net.0.hwaddr":
                if not regenerate_mac:
                    has_hwaddr = True
                    kept.append(line)
                continue
            if key in managed_exact:
                continue
            kept.append(line)

        ram_bytes = int(ram_mb) * 1024 * 1024
        block: list[str] = [
            "",
            "# --- Titancloud managed settings (changes are overwritten) ---",
            "# Privileged container profile",
            "lxc.apparmor.profile = unconfined",
            "lxc.cap.drop =",
            f"lxc.start.auto = {1 if auto_start else 0}",
            "lxc.start.delay = 2",
            "# Networking",
            "lxc.net.0.type = veth",
            f"lxc.net.0.link = {self.settings.bridge}",
            "lxc.net.0.flags = up",
        ]
        if not has_hwaddr:
            block.append(f"lxc.net.0.hwaddr = {self._generate_mac()}")
        block.append("# Resource limits")
        if self._cgroup_v2():
            block += [
                f"lxc.cgroup2.cpu.max = {int(cpu) * 100000} 100000",
                f"lxc.cgroup2.memory.max = {ram_bytes}",
                "lxc.cgroup2.memory.swap.max = 0",
                f"lxc.cgroup2.pids.max = {PIDS_LIMIT}",
            ]
        else:
            block += [
                "lxc.cgroup.cpu.cfs_period_us = 100000",
                f"lxc.cgroup.cpu.cfs_quota_us = {int(cpu) * 100000}",
                f"lxc.cgroup.memory.limit_in_bytes = {ram_bytes}",
                f"lxc.cgroup.memory.memsw.limit_in_bytes = {ram_bytes}",
                f"lxc.cgroup.pids.max = {PIDS_LIMIT}",
            ]

        new_content = "\n".join(kept).rstrip() + "\n" + "\n".join(block) + "\n"
        try:
            backup = config_path.with_suffix(".config.titancloud.bak")
            backup.write_text(original, encoding="utf-8")
        except OSError:
            pass
        tmp = config_path.with_suffix(".config.titancloud.tmp")
        tmp.write_text(new_content, encoding="utf-8")
        os.replace(tmp, config_path)

    async def start(self, name: str, *, wait: bool = True, timeout: float = 90.0) -> CommandResult:
        current = await self.info(name)
        if current.missing:
            return CommandResult(("lxc-start",), 1, "", f"container {name} does not exist", 0.0)
        if current.running:
            return CommandResult(("lxc-start",), 0, "already running", "", 0.0)
        result = await run_command(["lxc-start", "-n", name, "-d"], timeout=60)
        if wait and result.ok:
            await self.wait_for_state(name, "RUNNING", timeout=timeout)
        return result

    async def stop(self, name: str, *, force: bool = False, timeout: float = 60.0) -> CommandResult:
        current = await self.info(name)
        if current.missing:
            return CommandResult(("lxc-stop",), 0, "", "", 0.0)
        if current.state == "STOPPED":
            return CommandResult(("lxc-stop",), 0, "already stopped", "", 0.0)
        if force:
            result = await run_command(["lxc-stop", "-n", name, "-k"], timeout=30)
        else:
            result = await run_command(["lxc-stop", "-n", name, "-t", "25"], timeout=timeout)
        if not result.ok and not force:
            fallback = await run_command(["lxc-stop", "-n", name, "-k"], timeout=30)
            if fallback.ok:
                result = fallback
        await self.wait_for_state(name, "STOPPED", timeout=20)
        return result

    async def destroy(self, name: str) -> CommandResult:
        if not (await self.exists(name)):
            return CommandResult(("lxc-destroy",), 0, "not present", "", 0.0)
        result = await run_command(["lxc-destroy", "-n", name, "-f"], timeout=120)
        if not result.ok and (await self.info(name)).running:
            await self.stop(name, force=True)
            result = await run_command(["lxc-destroy", "-n", name, "-f"], timeout=120)
        # Best-effort cleanup of any leftover directory.
        if result.ok and self.container_dir(name).exists():
            await asyncio.sleep(1)
        return result

    async def freeze(self, name: str) -> CommandResult:
        return await run_command(["lxc-freeze", "-n", name], timeout=30)

    async def unfreeze(self, name: str) -> CommandResult:
        return await run_command(["lxc-unfreeze", "-n", name], timeout=30)

    async def copy(self, source: str, destination: str, *, timeout: float = 1800.0) -> CommandResult:
        """Clone a stopped container to a new name as a full copy."""

        if self.config_path(destination).exists():
            return CommandResult(("lxc-copy",), 1, "", f"container directory already exists: {destination}", 0.0)
        result = await run_command(
            ["lxc-copy", "-n", source, "-N", destination],
            timeout=timeout,
        )
        if result.ok and not self.config_path(destination).exists():
            return CommandResult(
                result.argv,
                1,
                result.stdout,
                result.stderr + "\nlxc-copy finished but the new container config is missing",
                result.duration,
            )
        return result

    # ------------------------------------------------------------------
    # LXC snapshots (stored under <lxc_path>/<name>/snaps)
    # ------------------------------------------------------------------
    async def snapshot_list(self, name: str) -> list[dict[str, str]]:
        result = await run_command(["lxc-snapshot", "-n", name, "-L"], timeout=30)
        if not result.ok:
            return []
        return parse_snapshot_list(result.stdout + "\n" + result.stderr)

    async def snapshot_create(self, name: str, comment: str | None = None) -> CommandResult:
        argv = ["lxc-snapshot", "-n", name]
        comment_file: str | None = None
        if comment:
            # lxc-snapshot -c expects a *file* containing the comment, not raw text.
            try:
                fd, comment_file = tempfile.mkstemp(prefix="titancloud-snap-", suffix=".txt")
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(comment[:200])
            except OSError:
                comment_file = None
            if comment_file:
                argv += ["-c", comment_file]
        try:
            return await run_command(argv, timeout=600)
        finally:
            if comment_file:
                try:
                    os.unlink(comment_file)
                except OSError:
                    pass

    async def snapshot_restore(self, name: str, snapshot: str) -> CommandResult:
        return await run_command(["lxc-snapshot", "-n", name, "-r", snapshot], timeout=600)

    async def snapshot_destroy(self, name: str, snapshot: str) -> CommandResult:
        return await run_command(["lxc-snapshot", "-n", name, "-d", snapshot], timeout=120)

    # ------------------------------------------------------------------
    # Execution inside containers
    # ------------------------------------------------------------------
    async def attach(
        self,
        name: str,
        argv: Sequence[str],
        *,
        input_data: bytes | str | None = None,
        timeout: float = 120.0,
    ) -> CommandResult:
        args = ["lxc-attach", "-n", name, "--", *[str(a) for a in argv]]
        return await run_command(args, input_data=input_data, timeout=timeout)

    async def shell(
        self,
        name: str,
        script: str,
        *,
        input_data: bytes | str | None = None,
        timeout: float = 120.0,
    ) -> CommandResult:
        return await self.attach(name, ["/bin/sh", "-c", script], input_data=input_data, timeout=timeout)

    async def write_file(self, name: str, path: str, content: str | bytes, mode: str | None = None) -> CommandResult:
        if not _SAFE_PATH_RE.match(path) or ".." in path.split("/"):
            return CommandResult(("write_file",), 1, "", f"unsafe path: {path}", 0.0)
        parent = os.path.dirname(path) or "/"
        command = f"mkdir -p {shlex.quote(parent)} && cat > {shlex.quote(path)}"
        if mode:
            if not re.match(r"^[0-7]{3,4}$", mode):
                return CommandResult(("write_file",), 1, "", "invalid mode", 0.0)
            command += f" && chmod {mode} {shlex.quote(path)}"
        data = content.encode("utf-8") if isinstance(content, str) else content
        return await self.shell(name, command, input_data=data, timeout=60)

    async def read_file(self, name: str, path: str, timeout: float = 30.0) -> CommandResult:
        if not _SAFE_PATH_RE.match(path):
            return CommandResult(("read_file",), 1, "", f"unsafe path: {path}", 0.0)
        return await self.shell(name, f"cat {shlex.quote(path)}", timeout=timeout)

    async def set_password(self, name: str, password: str) -> CommandResult:
        result = await self.attach(name, ["chpasswd"], input_data=f"root:{password}\n", timeout=30)
        if result.ok:
            return result
        # Fallback for images without chpasswd: generate a SHA-512 hash with openssl.
        hashed = await run_command(["openssl", "passwd", "-6", "-stdin"], input_data=password, timeout=15)
        if hashed.ok and hashed.stdout.strip():
            return await self.attach(name, ["usermod", "-p", hashed.stdout.strip(), "root"], timeout=30)
        return result

    async def exec_simple(self, name: str, command: str, timeout: float = 60.0) -> CommandResult:
        return await self.shell(name, command, timeout=timeout)

    # ------------------------------------------------------------------
    # Backups
    # ------------------------------------------------------------------
    async def backup(self, name: str, destination: Path) -> tuple[bool, int, str]:
        rootfs = self.rootfs_path(name)
        if not rootfs.exists():
            return False, 0, "rootfs not found"
        destination.parent.mkdir(parents=True, exist_ok=True)
        argv = [
            "tar",
            "-C",
            str(rootfs),
            "--numeric-owner",
            "--exclude=./proc",
            "--exclude=./sys",
            "--exclude=./dev",
            "--exclude=./run",
            "--exclude=./tmp",
            "-czf",
            str(destination),
            ".",
        ]
        result = await run_command(argv, timeout=2400)
        if not result.ok:
            try:
                destination.unlink(missing_ok=True)
            except OSError:
                pass
            return False, 0, result.tail(800)
        size = destination.stat().st_size if destination.exists() else 0
        return True, size, ""

    async def restore(self, name: str, archive: Path) -> tuple[bool, str]:
        if not archive.exists():
            return False, "backup archive not found"
        current = await self.info(name)
        if current.running or current.state == "FROZEN":
            return False, "stop the instance before restoring a backup"
        rootfs = self.rootfs_path(name)
        pre = self.container_dir(name) / "rootfs.pre-restore"
        try:
            if pre.exists():
                await run_command(["rm", "-rf", str(pre)], timeout=120)
            if rootfs.exists():
                os.replace(rootfs, pre)
            rootfs.mkdir(parents=True, exist_ok=True)
            result = await run_command(
                ["tar", "-xzf", str(archive), "-C", str(rootfs), "--numeric-owner"], timeout=2400
            )
            if not result.ok:
                # Roll back to the previous rootfs.
                if rootfs.exists():
                    await run_command(["rm", "-rf", str(rootfs)], timeout=120)
                if pre.exists():
                    os.replace(pre, rootfs)
                return False, result.tail(800)
            if pre.exists():
                await run_command(["rm", "-rf", str(pre)], timeout=120)
            return True, ""
        except Exception as exc:  # pragma: no cover - defensive
            return False, str(exc)

    # ------------------------------------------------------------------
    # Tmate (optional fallback access)
    # ------------------------------------------------------------------
    async def start_tmate(self, name: str, timeout: float = 45.0) -> tuple[str | None, str]:
        script = (
            "pkill -x tmate >/dev/null 2>&1 || true; "
            "rm -f /tmp/titancloud-tmate.log; "
            "nohup tmate -F >/tmp/titancloud-tmate.log 2>&1 &"
        )
        await self.shell(name, script, timeout=15)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            read = await self.read_file(name, "/tmp/titancloud-tmate.log", timeout=15)
            text = strip_ansi(read.stdout + "\n" + read.stderr)
            match = re.search(r"ssh session:\s*(ssh\s+\S+)", text)
            if match:
                return match.group(1), ""
            await asyncio.sleep(1.5)
        return None, "timed out waiting for a tmate session"


def device_tuple(argv: Sequence[str]) -> tuple[str, ...]:
    return tuple(str(a) for a in argv)
