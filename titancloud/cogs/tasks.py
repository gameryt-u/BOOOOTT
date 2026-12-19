"""Background maintenance loops: state reconciliation, network sync, quotas, expiry."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import timedelta
from typing import Any

import discord
from discord.ext import commands, tasks

from ..constants import COLOR_ERROR, COLOR_INFO, COLOR_WARNING, VERSION
from ..utils import (
    format_bytes,
    iso,
    now_iso,
    parse_iso,
    truncate,
    utcnow,
)

log = logging.getLogger(__name__)


class Tasks(commands.Cog):
    """Periodic housekeeping that keeps the host and database in sync."""

    def __init__(self, bot: Any) -> None:
        self.bot = bot
        self._last_sync = 0.0
        self._last_disk = 0.0
        self._last_expiry = 0.0
        self._last_backup = 0.0
        self._last_metrics = 0.0
        self._presence_index = 0
        self._tick_lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def cog_load(self) -> None:
        interval = max(20, int(self.bot.settings.monitor_interval))
        self.monitor_task.change_interval(seconds=interval)
        self.monitor_task.start()
        self.presence_task.start()

    async def cog_unload(self) -> None:
        self.monitor_task.cancel()
        self.presence_task.cancel()

    # ------------------------------------------------------------------
    # Presence
    # ------------------------------------------------------------------
    @tasks.loop(seconds=90)
    async def presence_task(self) -> None:
        await self.bot.wait_until_ready()
        try:
            stats = self.bot.db.stats()
            options = [
                discord.Activity(
                    type=discord.ActivityType.watching,
                    name=f"{stats.get('running', 0)} servers • /panel",
                ),
                discord.Activity(
                    type=discord.ActivityType.watching,
                    name=f"{stats.get('total', 0)} instances • /help",
                ),
                discord.Activity(
                    type=discord.ActivityType.playing,
                    name=f"{self.bot.settings.brand} v{VERSION}",
                ),
            ]
            activity = options[self._presence_index % len(options)]
            self._presence_index += 1
            await self.bot.change_presence(status=discord.Status.online, activity=activity)
        except Exception:
            log.debug("Presence update failed", exc_info=True)

    @presence_task.before_loop
    async def _before_presence(self) -> None:
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------------
    # Monitor tick
    # ------------------------------------------------------------------
    @tasks.loop(seconds=60)
    async def monitor_task(self) -> None:
        await self.bot.wait_until_ready()
        if self._tick_lock.locked():
            log.debug("Skipping monitor tick; previous tick is still running")
            return
        async with self._tick_lock:
            settings = self.bot.settings
            try:
                state_changed = await self._reconcile_states()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("State reconciliation failed")
                state_changed = False
            try:
                if await self._autoheal():
                    state_changed = True
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Auto-heal tick failed")
            now = time.monotonic()
            if state_changed or self._last_sync == 0.0 or now - self._last_sync >= settings.network_sync_interval:
                self._last_sync = now
                try:
                    await self._sync_network()
                except Exception:
                    log.exception("Network sync tick failed")
            if settings.enforce_disk_quota and (
                self._last_disk == 0.0 or now - self._last_disk >= settings.disk_check_interval
            ):
                self._last_disk = now
                try:
                    await self._enforce_disk()
                except Exception:
                    log.exception("Disk enforcement tick failed")
            if settings.enable_expiry and (
                self._last_expiry == 0.0 or now - self._last_expiry >= 300
            ):
                self._last_expiry = now
                try:
                    await self._handle_expiry()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("Expiry tick failed")
            if self._last_backup == 0.0 or now - self._last_backup >= settings.backup_check_interval:
                self._last_backup = now
                try:
                    await self._run_scheduled_backups()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("Scheduled backup tick failed")
            if settings.enable_metrics and (
                self._last_metrics == 0.0 or now - self._last_metrics >= settings.metrics_interval
            ):
                self._last_metrics = now
                try:
                    await self._collect_metrics()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("Metrics tick failed")

    @monitor_task.before_loop
    async def _before_monitor(self) -> None:
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    async def _notify_owner(self, owner_id: int, embed: discord.Embed) -> bool:
        bot = self.bot
        user = bot.get_user(int(owner_id))
        if user is None:
            try:
                user = await bot.fetch_user(int(owner_id))
            except Exception:
                user = None
        if user is None:
            return False
        return await bot.audit.notify(user, embed)

    async def _sync_network(self) -> None:
        bot = self.bot
        ok, message = await bot.network.sync_rules(bot.db.list_instances(), bot.db.all_forwards())
        if not ok:
            log.warning("Network sync failed: %s", message)

    # ------------------------------------------------------------------
    # Watchdog auto-restart
    # ------------------------------------------------------------------
    async def _autoheal(self) -> bool:
        bot = self.bot
        settings = bot.settings
        candidates = bot.db.list_auto_restart()
        if not candidates or not await bot.lxc.is_installed():
            return False
        cooldown = timedelta(minutes=max(1, int(settings.autoheal_cooldown_minutes)))
        now = utcnow()
        changed = False
        for inst in candidates:
            instance_id = str(inst["id"])
            if str(inst.get("status")) not in {"stopped", "error"}:
                continue
            key = f"autoheal:{instance_id}"
            try:
                state = json.loads(bot.db.get_setting(key) or "{}")
                if not isinstance(state, dict):
                    state = {}
            except Exception:
                state = {}
            last = parse_iso(state.get("last"))
            if last is not None and (now - last) < cooldown:
                continue
            try:
                info = await bot.lxc.info(str(inst["name"]))
            except Exception:
                continue
            if info.missing or info.state == "FROZEN":
                continue
            display = inst.get("display_name") or inst.get("name")
            try:
                updated, warnings = await bot.instances.autoheal(inst)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                fails = [
                    parsed
                    for parsed in (parse_iso(value) for value in state.get("fails", []) or [])
                    if parsed is not None and (now - parsed) < timedelta(hours=1)
                ]
                fails.append(now)
                bot.db.set_setting(key, json.dumps({"last": iso(now), "fails": [iso(f) for f in fails]}))
                log.warning("Auto-restart failed for %s: %s", instance_id, exc)
                if len(fails) >= 3:
                    bot.db.update_instance(instance_id, auto_restart=0)
                    bot.db.set_setting(key, "")
                    await self._notify_owner(
                        int(inst["owner_id"]),
                        bot.embeds.error(
                            "Auto-restart disabled",
                            f"> **{display}** (`{instance_id}`) failed to restart **3** times within an hour, "
                            "so the watchdog disabled auto-restart to prevent a restart loop.\n"
                            f"> Last error: `{truncate(str(exc), 300)}`",
                        ),
                    )
                    await bot.audit.log(
                        "Auto-restart disabled (crash loop)",
                        None,
                        target=f"`{instance_id}` ({inst['name']})",
                        details=truncate(str(exc), 400),
                        color=COLOR_ERROR,
                        emoji="♻️",
                    )
                continue
            changed = True
            bot.db.set_setting(key, json.dumps({"last": iso(now), "fails": []}))
            embed = bot.embeds.ok(
                "Instance auto-restarted",
                f"> **{display}** (`{instance_id}`) stopped unexpectedly and was restarted by the watchdog.\n"
                f"> **New IP:** `{updated.get('ip') or '—'}`",
            )
            if warnings:
                embed.add_field(
                    name="⚠️ Notes", value="\n".join(f"• {w}" for w in warnings[:4]), inline=False
                )
            await self._notify_owner(int(inst["owner_id"]), embed)
        return changed

    # ------------------------------------------------------------------
    # Scheduled backups
    # ------------------------------------------------------------------
    async def _run_scheduled_backups(self) -> None:
        bot = self.bot
        if not await bot.lxc.is_installed():
            return
        now = utcnow()
        for inst in bot.db.list_instances():
            status = str(inst.get("status") or "unknown")
            if status in {"deploying", "deleting"}:
                continue
            hours = int(inst.get("backup_schedule_hours") or 0)
            if hours <= 0:
                continue
            last = parse_iso(inst.get("last_backup_at"))
            if last is not None and (now - last) < timedelta(hours=hours):
                continue
            instance_id = str(inst["id"])
            name = str(inst["name"])
            display = inst.get("display_name") or name
            try:
                backup = await bot.instances.backup(
                    inst,
                    bot.user,
                    is_admin=True,
                    keep=int(inst.get("backup_keep") or 0) or None,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Scheduled backup failed for %s: %s", instance_id, exc)
                # Record the attempt so a persistent failure is not retried on every tick.
                bot.db.update_instance(instance_id, last_backup_at=now_iso())
                await self._notify_owner(
                    int(inst["owner_id"]),
                    bot.embeds.warn(
                        "Scheduled backup failed",
                        f"> Automatic backup for **{display}** (`{instance_id}`) failed.\n"
                        f"> `{truncate(str(exc), 300)}`",
                    ),
                )
                await bot.audit.log(
                    "Scheduled backup failed",
                    None,
                    target=f"`{instance_id}` ({name})",
                    details=truncate(str(exc), 400),
                    color=COLOR_ERROR,
                    emoji="⏰",
                )
                continue
            await self._notify_owner(
                int(inst["owner_id"]),
                bot.embeds.ok(
                    "Scheduled backup created",
                    f"> **{display}** (`{instance_id}`) • backup `{backup['id']}` • "
                    f"{format_bytes(backup.get('size_bytes', 0))}",
                ),
            )

    # ------------------------------------------------------------------
    # Metrics history
    # ------------------------------------------------------------------
    async def _collect_metrics(self) -> None:
        bot = self.bot
        settings = bot.settings
        if not await bot.lxc.is_installed():
            return
        now_dt = utcnow()
        now_stamp = iso(now_dt) or now_iso()
        for inst in bot.db.list_instances(status="running"):
            instance_id = str(inst["id"])
            try:
                info = await bot.lxc.info(str(inst["name"]))
            except Exception:
                continue
            if not info.running:
                continue
            prev = bot.db.last_metric(instance_id)
            cpu_percent = 0.0
            if prev:
                prev_dt = parse_iso(prev.get("ts"))
                elapsed = (now_dt - prev_dt).total_seconds() if prev_dt else 0.0
                delta_cpu = float(info.cpu_seconds) - float(prev.get("cpu_seconds") or 0.0)
                cores = max(1, int(inst.get("cpu") or 1))
                if elapsed > 0 and delta_cpu >= 0:
                    cpu_percent = min(100.0, max(0.0, delta_cpu / elapsed * 100.0 / cores))
            bot.db.record_metric(
                instance_id,
                cpu_percent=round(cpu_percent, 2),
                cpu_seconds=float(info.cpu_seconds),
                memory_bytes=int(info.memory_bytes),
                rx_bytes=int(info.rx_bytes),
                tx_bytes=int(info.tx_bytes),
                ts=now_stamp,
            )
        cutoff = iso(now_dt - timedelta(days=max(1, int(settings.metrics_retention_days)))) or ""
        bot.db.prune_metrics(cutoff)

    # ------------------------------------------------------------------
    # State reconciliation
    # ------------------------------------------------------------------
    async def _reconcile_states(self) -> bool:
        bot = self.bot
        if not await bot.lxc.is_installed():
            return False
        changed = False
        for inst in bot.db.list_instances():
            status = str(inst.get("status") or "unknown")
            if status in {"deploying", "deleting"}:
                continue
            name = str(inst["name"])
            try:
                info = await bot.lxc.info(name)
            except Exception:
                log.debug("Could not inspect %s", name, exc_info=True)
                continue
            if info.missing:
                new_status = "error"
                new_ip = None
            elif info.state == "RUNNING":
                new_status = "running"
                new_ip = info.ipv4 or inst.get("ip")
            elif info.state == "STOPPED":
                new_status = "stopped"
                new_ip = None
            elif info.state == "FROZEN":
                new_status = "frozen"
                new_ip = info.ipv4 or inst.get("ip")
            else:
                # Transitional states (STARTING, STOPPING, …) — wait for next tick.
                continue
            if new_status == status and new_ip == inst.get("ip"):
                continue
            updates: dict[str, Any] = {"status": new_status, "ip": new_ip}
            if new_status == "running" and status != "running":
                updates["last_started_at"] = now_iso()
            bot.db.update_instance(str(inst["id"]), **updates)
            changed = True
            log.info(
                "Reconciled %s (%s): %s → %s", inst["id"], name, status, new_status
            )
            try:
                await bot.audit.log(
                    "Instance state reconciled",
                    None,
                    target=f"`{inst['id']}` ({name})",
                    details=f"`{status}` → `{new_status}` (runtime state: {info.state})",
                    color=COLOR_WARNING if new_status == "error" else COLOR_INFO,
                    emoji="🔄",
                )
            except Exception:
                log.debug("Audit write failed during reconciliation", exc_info=True)
        return changed

    # ------------------------------------------------------------------
    # Disk quota enforcement
    # ------------------------------------------------------------------
    async def _enforce_disk(self) -> None:
        bot = self.bot
        settings = bot.settings
        if not await bot.lxc.is_installed():
            return
        warn_pct = float(settings.disk_warn_percent)
        stop_pct = float(settings.disk_stop_percent)
        for inst in bot.db.list_instances(status="running"):
            instance_id = str(inst["id"])
            name = str(inst["name"])
            quota_gb = int(inst.get("disk_gb") or 0)
            if quota_gb <= 0:
                continue
            try:
                used = await bot.lxc.disk_usage_bytes(name)
            except Exception:
                log.debug("Disk usage failed for %s", name, exc_info=True)
                continue
            quota_bytes = quota_gb * 1024**3
            pct = (used / quota_bytes * 100.0) if quota_bytes else 0.0
            warn_key = f"disk_warn:{instance_id}"
            display = inst.get("display_name") or name

            if pct >= stop_pct:
                log.warning("Disk quota exceeded for %s: %.1f%%", name, pct)
                try:
                    await bot.lxc.stop(name, force=True)
                except Exception:
                    log.exception("Failed to stop %s after disk quota violation", name)
                state = await bot.lxc.state(name)
                if state == "STOPPED":
                    bot.db.update_instance(instance_id, status="stopped", ip=None)
                    try:
                        await self._sync_network()
                    except Exception:
                        log.exception("Network sync failed after disk stop")
                bot.db.set_setting(warn_key, "")
                embed = bot.embeds.error(
                    "Instance stopped — disk quota exceeded",
                    f"> **{display}** (`{instance_id}`) used **{format_bytes(used)}** "
                    f"({pct:.0f}% of its {quota_gb} GB soft quota) and was stopped automatically.\n"
                    "> Free up space or contact an administrator before starting it again.",
                )
                await self._notify_owner(int(inst["owner_id"]), embed)
                await bot.audit.log(
                    "Disk quota exceeded — instance stopped",
                    None,
                    target=f"`{instance_id}` ({name})",
                    details=f"{format_bytes(used)} / {quota_gb} GB ({pct:.1f}%)",
                    color=COLOR_ERROR,
                    emoji="💾",
                )
            elif pct >= warn_pct:
                last_raw = bot.db.get_setting(warn_key) or ""
                needs_warning = True
                if last_raw:
                    try:
                        last = parse_iso(last_raw)
                    except Exception:
                        last = None
                    if last is not None and (utcnow() - last) < timedelta(hours=24):
                        needs_warning = False
                if needs_warning:
                    bot.db.set_setting(warn_key, now_iso())
                    embed = bot.embeds.warn(
                        "Disk usage warning",
                        f"> **{display}** (`{instance_id}`) is using **{format_bytes(used)}** "
                        f"({pct:.0f}% of its {quota_gb} GB soft quota).\n"
                        f"> At **{stop_pct:.0f}%** the instance will be stopped automatically.",
                    )
                    await self._notify_owner(int(inst["owner_id"]), embed)
                    await bot.audit.log(
                        "Disk usage warning",
                        None,
                        target=f"`{instance_id}` ({name})",
                        details=f"{format_bytes(used)} / {quota_gb} GB ({pct:.1f}%)",
                        color=COLOR_WARNING,
                        emoji="💾",
                    )
            else:
                if bot.db.get_setting(warn_key):
                    bot.db.set_setting(warn_key, "")

    # ------------------------------------------------------------------
    # Expiry handling
    # ------------------------------------------------------------------
    async def _handle_expiry(self) -> None:
        bot = self.bot
        settings = bot.settings
        now = utcnow()
        warn_before = now + timedelta(hours=max(1, settings.expiry_warn_hours))
        for inst in bot.db.instances_expiring_before(iso(warn_before) or ""):
            instance_id = str(inst["id"])
            display = inst.get("display_name") or inst.get("name")
            bot.db.update_instance(instance_id, expiry_warned=1)
            embed = bot.embeds.warn(
                "Your server is expiring soon",
                f"> **{display}** (`{instance_id}`) will expire soon.\n"
                f"> **Expires:** `{inst.get('expires_at')}`\n"
                f"> After expiry there is a **{settings.expiry_grace_hours}h** grace period before automatic removal.\n"
                "> Contact an administrator to extend it.",
            )
            await self._notify_owner(int(inst["owner_id"]), embed)
            try:
                await bot.audit.log(
                    "Expiry warning sent",
                    None,
                    target=f"`{instance_id}` ({inst.get('name')})",
                    details=f"Expires at {inst.get('expires_at')}",
                    color=COLOR_WARNING,
                    emoji="⏰",
                )
            except Exception:
                log.debug("Audit write failed for expiry warning", exc_info=True)

        grace_before = now - timedelta(hours=max(0, settings.expiry_grace_hours))
        for inst in bot.db.instances_expired_before(iso(grace_before) or ""):
            instance_id = str(inst["id"])
            name = str(inst["name"])
            owner_id = int(inst["owner_id"])
            display = inst.get("display_name") or name
            log.info("Removing expired instance %s (%s)", instance_id, name)
            try:
                await bot.instances.delete(inst, bot.user, is_admin=True)
            except Exception as exc:
                log.exception("Failed to delete expired instance %s", instance_id)
                await bot.audit.log(
                    "Expired instance removal failed",
                    None,
                    target=f"`{instance_id}` ({name})",
                    details=str(exc)[:400],
                    color=COLOR_ERROR,
                    emoji="⚠️",
                )
                continue
            await self._notify_owner(
                owner_id,
                bot.embeds.error(
                    "Your server has expired",
                    f"> **{display}** (`{instance_id}`) passed its expiry date and grace period, "
                    "so it was removed automatically.\n> Contact an administrator if you need a new server.",
                ),
            )
            await bot.audit.log(
                "Instance expired and removed",
                None,
                target=f"`{instance_id}` ({name})",
                details=f"Owner <@{owner_id}> • expired at {inst.get('expires_at')}",
                color=COLOR_ERROR,
                emoji="⌛",
            )


async def setup(bot: Any) -> None:
    await bot.add_cog(Tasks(bot))
