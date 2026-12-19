"""Member-facing instance management commands."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from ..checks import is_admin
from ..errors import TitanCloudError
from ..services import effective_limits
from ..utils import code_block, format_bytes, format_mb, status_badge, truncate
from ..views.common import ConfirmView
from ..views.manage import build_logs_embed, build_stats_embed
from ._shared import instance_id_ac, respond_titancloud_error

log = logging.getLogger(__name__)

InstanceAction = Callable[[dict[str, Any], bool], Awaitable[tuple[dict[str, Any], list[str]]]]


class User(commands.Cog):
    """Commands every member can use on their own instances."""

    def __init__(self, bot: Any) -> None:
        self.bot = bot

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _resolve(self, interaction: discord.Interaction, container_id: str) -> tuple[dict[str, Any], bool]:
        admin = is_admin(interaction, self.bot.settings)
        instance = self.bot.instances.resolve(
            container_id, requester_id=interaction.user.id, is_admin=admin
        )
        return instance, admin

    async def _run_power(
        self,
        interaction: discord.Interaction,
        container_id: str,
        label: str,
        action: InstanceAction,
        loading: str,
    ) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        await interaction.response.defer(ephemeral=True)
        await interaction.edit_original_response(
            embed=bot.embeds.progress(loading, f"> Working on **{instance.get('display_name') or instance.get('name')}**…")
        )
        try:
            updated, warnings = await action(instance, admin)
        except TitanCloudError as exc:
            await interaction.edit_original_response(
                embed=bot.embeds.error(f"{label} failed", str(exc))
            )
            return
        display = updated.get("display_name") or updated.get("name")
        embed = bot.embeds.ok(
            f"{label} complete",
            f"> **{display}** (`{updated.get('id')}`) is now {status_badge(updated.get('status'))}.",
        )
        embed.add_field(name="🆔 Instance", value=f"`{updated.get('id')}`", inline=True)
        embed.add_field(name="🌐 IP", value=f"`{updated.get('ip') or '—'}`", inline=True)
        embed.add_field(name="🔌 SSH port", value=f"`{updated.get('ssh_port') or '—'}`", inline=True)
        if warnings:
            embed.add_field(name="⚠️ Notes", value="\n".join(f"• {w}" for w in warnings), inline=False)
        await interaction.edit_original_response(embed=embed)

    # ------------------------------------------------------------------
    # Listing / information
    # ------------------------------------------------------------------
    @app_commands.command(name="list", description="List your instances.")
    async def list_command(self, interaction: discord.Interaction) -> None:
        bot = self.bot
        await interaction.response.defer(ephemeral=True)
        instances = bot.db.list_instances_for_user(interaction.user.id)
        per_page = 5
        total_pages = max(1, (len(instances) + per_page - 1) // per_page)
        pages = [
            bot.embeds.instance_list(
                instances[i * per_page : (i + 1) * per_page],
                title="🖥️ Your Instances",
                page=i + 1,
                total_pages=total_pages,
                show_owner=True,
                total_count=len(instances),
            )
            for i in range(total_pages)
        ]
        from ._shared import send_paginator

        await send_paginator(interaction, bot, pages, ephemeral=True)

    @app_commands.command(name="info", description="Show detailed information about an instance.")
    @app_commands.describe(container_id="Instance ID or name.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def info_command(self, interaction: discord.Interaction, container_id: str) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        await interaction.response.defer(ephemeral=True)
        info_data: dict[str, Any] | None = None
        live: dict[str, Any] | None = None
        try:
            info = await bot.lxc.info(str(instance["name"]))
            info_data = {
                "state": info.state,
                "missing": info.missing,
                "pid": info.pid,
                "processes": info.processes,
                "memory_bytes": info.memory_bytes,
                "memory_limit_bytes": info.memory_limit_bytes,
                "ips": info.ips,
            }
            if info.running and instance.get("status") != "deploying":
                try:
                    live = await bot.instances.stats(
                        instance, requester_id=interaction.user.id, is_admin=admin
                    )
                except Exception:
                    live = None
        except Exception:
            log.debug("Could not fetch LXC info", exc_info=True)
        embed = bot.embeds.instance_card(instance, info=info_data, live_stats=live, show_owner=admin)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="ssh", description="Privately show the SSH command and root password for an instance.")
    @app_commands.describe(container_id="Instance ID or name.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def ssh_command(self, interaction: discord.Interaction, container_id: str) -> None:
        bot = self.bot
        try:
            instance, _admin = self._resolve(interaction, container_id)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        embed = bot.embeds.ssh_credentials(
            instance, bot.instances.ssh_command(instance), instance.get("root_password")
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="quota", description="Show your resource quota usage.")
    @app_commands.describe(user="Administrators can inspect another member's quota.")
    async def quota_command(
        self, interaction: discord.Interaction, user: discord.User | None = None
    ) -> None:
        bot = self.bot
        target = interaction.user
        if user is not None and user.id != interaction.user.id:
            if not is_admin(interaction, bot.settings):
                await interaction.response.send_message(
                    embed=bot.embeds.error("Admins only", "Only administrators can inspect another user's quota."),
                    ephemeral=True,
                )
                return
            target = user
        used = bot.db.sum_resources(target.id)
        limits = effective_limits(bot.db, bot.settings, target.id)
        await interaction.response.send_message(
            embed=bot.embeds.quota_card(getattr(target, "display_name", str(target)), used, limits),
            ephemeral=True,
        )

    # ------------------------------------------------------------------
    # Power actions
    # ------------------------------------------------------------------
    @app_commands.command(name="start", description="Start a stopped instance.")
    @app_commands.describe(container_id="Instance ID or name.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def start_command(self, interaction: discord.Interaction, container_id: str) -> None:
        await self._run_power(
            interaction,
            container_id,
            "Start",
            lambda inst, adm: self.bot.instances.start(inst, interaction.user, is_admin=adm),
            "Starting instance",
        )

    @app_commands.command(name="stop", description="Gracefully stop a running instance.")
    @app_commands.describe(container_id="Instance ID or name.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def stop_command(self, interaction: discord.Interaction, container_id: str) -> None:
        await self._run_power(
            interaction,
            container_id,
            "Stop",
            lambda inst, adm: self.bot.instances.stop(inst, interaction.user, is_admin=adm),
            "Stopping instance",
        )

    @app_commands.command(name="restart", description="Restart an instance.")
    @app_commands.describe(container_id="Instance ID or name.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def restart_command(self, interaction: discord.Interaction, container_id: str) -> None:
        await self._run_power(
            interaction,
            container_id,
            "Restart",
            lambda inst, adm: self.bot.instances.restart(inst, interaction.user, is_admin=adm),
            "Restarting instance",
        )

    @app_commands.command(name="kill", description="Force-stop an instance immediately.")
    @app_commands.describe(container_id="Instance ID or name.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def kill_command(self, interaction: discord.Interaction, container_id: str) -> None:
        await self._run_power(
            interaction,
            container_id,
            "Force stop",
            lambda inst, adm: self.bot.instances.kill(inst, interaction.user, is_admin=adm),
            "Force-stopping instance",
        )

    @app_commands.command(name="suspend", description="Freeze (suspend) a running instance.")
    @app_commands.describe(container_id="Instance ID or name.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def suspend_command(self, interaction: discord.Interaction, container_id: str) -> None:
        await self._run_power(
            interaction,
            container_id,
            "Suspend",
            lambda inst, adm: self.bot.instances.freeze(inst, interaction.user, is_admin=adm),
            "Suspending instance",
        )

    @app_commands.command(name="resume", description="Unfreeze (resume) a suspended instance.")
    @app_commands.describe(container_id="Instance ID or name.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def resume_command(self, interaction: discord.Interaction, container_id: str) -> None:
        await self._run_power(
            interaction,
            container_id,
            "Resume",
            lambda inst, adm: self.bot.instances.resume(inst, interaction.user, is_admin=adm),
            "Resuming instance",
        )

    # ------------------------------------------------------------------
    # Credentials
    # ------------------------------------------------------------------
    @app_commands.command(name="regen-ssh", description="Generate a new root password for an instance.")
    @app_commands.describe(container_id="Instance ID or name.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def regen_ssh(self, interaction: discord.Interaction, container_id: str) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        await interaction.response.defer(ephemeral=True)
        try:
            updated, password = await bot.instances.regen_password(
                instance, interaction.user, is_admin=admin
            )
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Password rotation failed", str(exc)), ephemeral=True
            )
            return
        embed = bot.embeds.ssh_credentials(
            updated, bot.instances.ssh_command(updated), password
        )
        embed.title = "🔐 Root password rotated"
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="addkey", description="Add an SSH public key to an instance's root account.")
    @app_commands.describe(container_id="Instance ID or name.", key="OpenSSH public key (ssh-ed25519 AAAA…).")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def addkey_command(
        self, interaction: discord.Interaction, container_id: str, key: str
    ) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        await interaction.response.defer(ephemeral=True)
        try:
            updated = await bot.instances.add_ssh_key(instance, key, interaction.user, is_admin=admin)
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Could not add SSH key", str(exc)), ephemeral=True
            )
            return
        embed = bot.embeds.ok(
            "SSH key added",
            f"> The public key was appended to `/root/.ssh/authorized_keys` on "
            f"**{updated.get('display_name') or updated.get('name')}** (`{updated.get('id')}`).",
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    # ------------------------------------------------------------------
    # Stats / logs / tmate
    # ------------------------------------------------------------------
    @app_commands.command(name="stats", description="Show live CPU, memory, disk and network usage for an instance.")
    @app_commands.describe(container_id="Instance ID or name.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def stats_command(self, interaction: discord.Interaction, container_id: str) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        await interaction.response.defer(ephemeral=True)
        try:
            stats = await bot.instances.stats(
                instance, requester_id=interaction.user.id, is_admin=admin
            )
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Stats unavailable", str(exc)), ephemeral=True
            )
            return
        fresh = bot.db.get_instance(str(instance["id"])) or instance
        await interaction.followup.send(
            embed=build_stats_embed(bot, fresh, stats), ephemeral=True
        )

    @app_commands.command(name="logs", description="Read recent system logs from inside an instance.")
    @app_commands.describe(container_id="Instance ID or name.", lines="How many lines to read (1–200).")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def logs_command(
        self,
        interaction: discord.Interaction,
        container_id: str,
        lines: app_commands.Range[int, 1, 200] = 50,
    ) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        await interaction.response.defer(ephemeral=True)
        try:
            text = await bot.instances.logs(
                instance, lines=int(lines), requester_id=interaction.user.id, is_admin=admin
            )
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Logs unavailable", str(exc)), ephemeral=True
            )
            return
        fresh = bot.db.get_instance(str(instance["id"])) or instance
        await interaction.followup.send(embed=build_logs_embed(bot, fresh, text), ephemeral=True)

    @app_commands.command(name="tmate", description="Open a temporary tmate web terminal session (if enabled).")
    @app_commands.describe(container_id="Instance ID or name.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def tmate_command(self, interaction: discord.Interaction, container_id: str) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        await interaction.response.defer(ephemeral=True)
        try:
            session = await bot.instances.tmate(instance, interaction.user, is_admin=admin)
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("tmate unavailable", str(exc)), ephemeral=True
            )
            return
        embed = bot.embeds.base(
            "🔗 tmate session opened",
            f"> Instance `{instance.get('id')}` — share this link only with people you trust.",
            color=0xA29BFE,
        )
        from ..utils import code_block

        embed.add_field(name="Connect", value=code_block(session, "bash"), inline=False)
        await interaction.followup.send(embed=embed, ephemeral=True)

    # ------------------------------------------------------------------
    # Backups
    # ------------------------------------------------------------------
    @app_commands.command(name="backup", description="Create a full backup archive of an instance.")
    @app_commands.describe(container_id="Instance ID or name.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def backup_command(self, interaction: discord.Interaction, container_id: str) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        remaining = bot.limiter.retry_after(interaction.user.id, "backup", 8)
        if remaining > 0:
            await interaction.response.send_message(
                embed=bot.embeds.warn("Slow down", f"Wait **{remaining:.1f}s** before creating another backup."),
                ephemeral=True,
            )
            return
        bot.limiter.hit(interaction.user.id, "backup")
        await interaction.response.defer(ephemeral=True)
        await interaction.edit_original_response(
            embed=bot.embeds.progress(
                "Creating backup",
                f"> Archiving **{instance.get('display_name') or instance.get('name')}** — this can take a moment…",
            )
        )
        try:
            backup = await bot.instances.backup(instance, interaction.user, is_admin=admin)
        except TitanCloudError as exc:
            await interaction.edit_original_response(
                embed=bot.embeds.error("Backup failed", str(exc))
            )
            return
        embed = bot.embeds.ok(
            "Backup created",
            f"> **{instance.get('display_name') or instance.get('name')}** (`{instance.get('id')}`)",
        )
        embed.add_field(name="🆔 Backup ID", value=f"`{backup['id']}`", inline=True)
        embed.add_field(name="📦 Size", value=format_bytes(backup.get("size_bytes", 0)), inline=True)
        embed.add_field(
            name="♻️ Restore",
            value=f"`/restore {instance.get('id')} {backup['id']}`",
            inline=False,
        )
        await interaction.edit_original_response(embed=embed)

    @app_commands.command(name="backups", description="List backup archives for an instance.")
    @app_commands.describe(container_id="Instance ID or name.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def backups_command(self, interaction: discord.Interaction, container_id: str) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        backups = bot.db.list_backups(str(instance["id"]))
        embed = bot.embeds.backup_list(instance, backups)
        if admin:
            embed.set_footer(text=f"{bot.settings.brand} • {len(backups)} backup(s) • Admins also see file paths")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="restore", description="Restore an instance from a backup archive.")
    @app_commands.describe(container_id="Instance ID or name.", backup="Backup ID (prefix allowed).")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def restore_command(
        self, interaction: discord.Interaction, container_id: str, backup: str
    ) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
            record = await bot.instances.resolve_backup(instance, backup)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Backup not found")
            return
        confirm = bot.embeds.warn(
            "Confirm restore",
            f"> Restore **{instance.get('display_name') or instance.get('name')}** (`{instance.get('id')}`) "
            f"from backup `{record['id']}`?\n"
            f"> The instance will be stopped and its current filesystem replaced by the backup "
            f"({format_bytes(record.get('size_bytes', 0))}).",
        )
        view = ConfirmView(
            interaction.user.id,
            confirm_label="Restore backup",
            confirm_emoji="♻️",
            timeout=45,
            settings=bot.settings,
            allow_admin=True,
            confirmed_embed=bot.embeds.progress(
                "Restoring backup",
                f"> Replacing the filesystem of **{instance.get('display_name') or instance.get('name')}**…",
            ),
        )
        await interaction.response.send_message(embed=confirm, view=view, ephemeral=True)
        view.message = await interaction.original_response()  # type: ignore[assignment]
        await view.wait()
        if view.value is not True:
            return
        try:
            updated, restored, warnings = await bot.instances.restore(
                instance, str(record["id"]), interaction.user, is_admin=admin
            )
        except TitanCloudError as exc:
            await interaction.edit_original_response(
                embed=bot.embeds.error("Restore failed", str(exc)), view=None
            )
            return
        embed = bot.embeds.ok(
            "Restore complete",
            f"> **{updated.get('display_name') or updated.get('name')}** (`{updated.get('id')}`) was restored "
            f"from backup `{restored['id']}` and is now {status_badge(updated.get('status'))}.",
        )
        if warnings:
            embed.add_field(name="⚠️ Notes", value="\n".join(f"• {w}" for w in warnings), inline=False)
        await interaction.edit_original_response(embed=embed, view=None)

    @app_commands.command(name="delbackup", description="Delete a backup archive of an instance.")
    @app_commands.describe(container_id="Instance ID or name.", backup="Backup ID (prefix allowed).")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def delbackup_command(
        self, interaction: discord.Interaction, container_id: str, backup: str
    ) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        await interaction.response.defer(ephemeral=True)
        try:
            removed = await bot.instances.delete_backup(
                instance, backup, interaction.user, is_admin=admin
            )
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Could not delete backup", str(exc)), ephemeral=True
            )
            return
        await interaction.followup.send(
            embed=bot.embeds.ok(
                "Backup deleted",
                f"> Backup `{removed['id']}` for instance `{instance.get('id')}` was removed.",
            ),
            ephemeral=True,
        )

    # ------------------------------------------------------------------
    # Usage history, automation, clone
    # ------------------------------------------------------------------
    @app_commands.command(name="usage", description="Show recorded CPU and memory usage history for an instance.")
    @app_commands.describe(container_id="Instance ID or name.", hours="Look-back window in hours (1–168).")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def usage_command(
        self,
        interaction: discord.Interaction,
        container_id: str,
        hours: app_commands.Range[int, 1, 168] = 24,
    ) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        await interaction.response.defer(ephemeral=True)
        try:
            summary = await bot.instances.usage_history(
                instance,
                hours=int(hours),
                requester_id=interaction.user.id,
                is_admin=admin,
            )
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Usage unavailable", str(exc)), ephemeral=True
            )
            return
        fresh = bot.db.get_instance(str(instance["id"])) or instance
        await interaction.followup.send(
            embed=bot.embeds.usage_history(fresh, summary), ephemeral=True
        )

    @app_commands.command(name="autorestart", description="Automatically restart this instance if its container crashes.")
    @app_commands.describe(container_id="Instance ID or name.", enabled="Turn watchdog auto-restart on or off.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def autorestart_command(
        self, interaction: discord.Interaction, container_id: str, enabled: bool
    ) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        await interaction.response.defer(ephemeral=True)
        try:
            updated = await bot.instances.set_auto_restart(
                instance, bool(enabled), interaction.user, is_admin=admin
            )
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Could not update auto-restart", str(exc)), ephemeral=True
            )
            return
        display = updated.get("display_name") or updated.get("name")
        if enabled:
            body = (
                f"> **{display}** (`{updated.get('id')}`) will be restarted automatically by the watchdog "
                "if its container stops unexpectedly.\n"
                "> A manual `/stop` or `/kill` disables auto-restart. Crash loops are stopped after 3 failures."
            )
        else:
            body = (
                f"> **{display}** (`{updated.get('id')}`) will no longer be restarted automatically after a crash."
            )
        embed = bot.embeds.ok(
            "Auto-restart enabled" if enabled else "Auto-restart disabled", body
        )
        embed.add_field(
            name="♻️ Watchdog",
            value="Enabled" if int(updated.get("auto_restart") or 0) else "Disabled",
            inline=True,
        )
        embed.add_field(name="🖥️ Status", value=status_badge(updated.get("status")), inline=True)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="schedule-backup", description="Configure automatic backups with retention for an instance.")
    @app_commands.describe(
        container_id="Instance ID or name.",
        every_hours="Hours between backups (0 disables automatic backups).",
        keep="How many recent archives to keep (1–50). Defaults to the current or global setting.",
    )
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def schedule_backup_command(
        self,
        interaction: discord.Interaction,
        container_id: str,
        every_hours: app_commands.Range[int, 0, 720],
        keep: app_commands.Range[int, 0, 50] = 0,
    ) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
            bot.instances.ensure_owner(instance, interaction.user.id, admin)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Request failed")
            return
        await interaction.response.defer(ephemeral=True)
        keep_value = int(keep) if int(keep) > 0 else (
            int(instance.get("backup_keep") or 0) or int(bot.settings.backup_keep)
        )
        try:
            updated = await bot.instances.set_backup_schedule(
                instance, int(every_hours), keep_value, interaction.user, is_admin=admin
            )
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Could not update schedule", str(exc)), ephemeral=True
            )
            return
        hours = int(updated.get("backup_schedule_hours") or 0)
        actual_keep = int(updated.get("backup_keep") or 0)
        display = updated.get("display_name") or updated.get("name")
        if hours > 0:
            body = (
                f"> **{display}** (`{updated.get('id')}`) will be backed up automatically every "
                f"**{hours}h**, keeping the **{actual_keep}** most recent archive(s).\n"
                "> Backups run in the background; failures and successes are reported by DM."
            )
        else:
            body = f"> Automatic backups for **{display}** (`{updated.get('id')}`) are now **disabled**."
        embed = bot.embeds.ok(
            "Backup schedule updated" if hours > 0 else "Backup schedule disabled", body
        )
        embed.add_field(
            name="⏰ Interval", value=f"Every {hours}h" if hours > 0 else "Off", inline=True
        )
        embed.add_field(
            name="🗂️ Retention", value=f"{actual_keep} archive(s)" if hours > 0 else "—", inline=True
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="clone", description="Clone one of your instances into a brand-new server.")
    @app_commands.describe(container_id="Instance ID or name.", name="Optional name for the new instance.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def clone_command(
        self, interaction: discord.Interaction, container_id: str, name: str | None = None
    ) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
            bot.instances.ensure_owner(instance, interaction.user.id, admin)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Request failed")
            return
        await interaction.response.defer(ephemeral=True)
        display = instance.get("display_name") or instance.get("name")
        await interaction.edit_original_response(
            embed=bot.embeds.progress(
                "Cloning instance",
                f"> Copying **{display}** (`{instance.get('id')}`). The source is briefly stopped "
                "while its filesystem is copied — this can take a few minutes.",
            )
        )
        try:
            updated, ssh_command, password, warnings = await bot.deployer.clone(
                instance, name, interaction.user, is_admin=admin
            )
        except TitanCloudError as exc:
            await interaction.edit_original_response(
                embed=bot.embeds.error("Clone failed", truncate(str(exc), 1500))
            )
            return
        embed = bot.embeds.ok(
            "Clone complete",
            f"> **{updated.get('display_name') or updated.get('name')}** (`{updated.get('id')}`) "
            f"was cloned from `{instance.get('id')}` and is now running.",
        )
        embed.add_field(name="🆔 New instance", value=f"`{updated.get('id')}`", inline=True)
        embed.add_field(name="🔌 SSH port", value=f"`{updated.get('ssh_port')}`", inline=True)
        embed.add_field(name="🌐 IP", value=f"`{updated.get('ip') or '—'}`", inline=True)
        embed.add_field(name="🔐 SSH command", value=code_block(ssh_command, "bash"), inline=False)
        embed.add_field(name="🔑 Root password", value=code_block(password, "txt"), inline=False)
        if warnings:
            embed.add_field(
                name="⚠️ Notes", value="\n".join(f"• {w}" for w in warnings[:4]), inline=False
            )
        await interaction.edit_original_response(embed=embed)

    # ------------------------------------------------------------------
    # Port forwarding
    # ------------------------------------------------------------------
    ports_group = app_commands.Group(
        name="ports", description="Manage public TCP/UDP port forwards for an instance."
    )

    @ports_group.command(name="list", description="List custom port forwards for an instance.")
    @app_commands.describe(container_id="Instance ID or name.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def ports_list(self, interaction: discord.Interaction, container_id: str) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
            forwards = await bot.instances.list_forwards(
                instance, requester_id=interaction.user.id, is_admin=admin
            )
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Port forwards unavailable")
            return
        host = await bot.network.resolve_public_host()
        fresh = bot.db.get_instance(str(instance["id"])) or instance
        embed = bot.embeds.forwards_list(
            fresh,
            forwards,
            host=host,
            max_forwards=bot.settings.max_forwards_per_instance,
            enabled=bot.settings.enable_port_forwards,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @ports_group.command(name="add", description="Publish a TCP or UDP port from an instance on the host.")
    @app_commands.describe(
        container_id="Instance ID or name.",
        public_port="Public port on the host (inside the configured range).",
        private_port="Port inside the instance (1–65535).",
        protocol="Protocol to forward.",
        label="Optional note (e.g. Minecraft).",
    )
    @app_commands.choices(
        protocol=[
            app_commands.Choice(name="TCP", value="tcp"),
            app_commands.Choice(name="UDP", value="udp"),
        ]
    )
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def ports_add(
        self,
        interaction: discord.Interaction,
        container_id: str,
        public_port: app_commands.Range[int, 1024, 65535],
        private_port: app_commands.Range[int, 1, 65535],
        protocol: str = "tcp",
        label: str | None = None,
    ) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        await interaction.response.defer(ephemeral=True)
        try:
            forward, warnings = await bot.instances.add_forward(
                instance,
                int(public_port),
                int(private_port),
                interaction.user,
                label=label,
                protocol=protocol,
                is_admin=admin,
            )
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Could not add port forward", str(exc)), ephemeral=True
            )
            return
        host = await bot.network.resolve_public_host()
        display = instance.get("display_name") or instance.get("name")
        proto_label = str(forward.get("protocol") or "tcp").upper()
        embed = bot.embeds.ok(
            "Port forward added",
            f"> **{host}:{forward.get('public_port')}** ({proto_label}) → **{display}** "
            f"(`{instance.get('id')}`) port `{forward.get('private_port')}`",
        )
        embed.add_field(
            name="🌐 Public endpoint",
            value=code_block(f"{host}:{forward.get('public_port')}", proto_label.lower()),
            inline=False,
        )
        embed.add_field(
            name="🎯 Internal target",
            value=f"`{instance.get('ip') or 'container IP'}:{forward.get('private_port')}/{forward.get('protocol')}`",
            inline=True,
        )
        embed.add_field(name="📡 Protocol", value=f"`{proto_label}`", inline=True)
        if forward.get("label"):
            embed.add_field(name="🏷️ Label", value=str(forward["label"]), inline=True)
        if warnings:
            embed.add_field(
                name="⚠️ Notes", value="\n".join(f"• {w}" for w in warnings[:4]), inline=False
            )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @ports_group.command(name="remove", description="Remove a custom port forward from an instance.")
    @app_commands.describe(container_id="Instance ID or name.", public_port="Public host port of the forward to remove.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def ports_remove(
        self,
        interaction: discord.Interaction,
        container_id: str,
        public_port: app_commands.Range[int, 1024, 65535],
    ) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        await interaction.response.defer(ephemeral=True)
        try:
            forward, warnings = await bot.instances.remove_forward(
                instance, int(public_port), interaction.user, is_admin=admin
            )
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Could not remove port forward", str(exc)), ephemeral=True
            )
            return
        embed = bot.embeds.ok(
            "Port forward removed",
            f"> Public **{public_port}/{str(forward.get('protocol') or 'tcp').upper()}** is no longer "
            f"routed to instance `{instance.get('id')}`.",
        )
        if warnings:
            embed.add_field(
                name="⚠️ Notes", value="\n".join(f"• {w}" for w in warnings[:4]), inline=False
            )
        await interaction.followup.send(embed=embed, ephemeral=True)

    # ------------------------------------------------------------------
    # Snapshots
    # ------------------------------------------------------------------
    snapshot_group = app_commands.Group(
        name="snapshot", description="Create, restore and manage LXC snapshots."
    )

    @snapshot_group.command(name="list", description="List snapshots of an instance.")
    @app_commands.describe(container_id="Instance ID or name.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def snapshot_list(self, interaction: discord.Interaction, container_id: str) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        await interaction.response.defer(ephemeral=True)
        try:
            snapshots = await bot.instances.snapshots(
                instance, requester_id=interaction.user.id, is_admin=admin
            )
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Snapshots unavailable", str(exc)), ephemeral=True
            )
            return
        await interaction.followup.send(
            embed=bot.embeds.snapshot_list(instance, snapshots), ephemeral=True
        )

    @snapshot_group.command(name="create", description="Create an LXC snapshot of a stopped instance.")
    @app_commands.describe(container_id="Instance ID or name.", comment="Optional description for the snapshot.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def snapshot_create(
        self, interaction: discord.Interaction, container_id: str, comment: str | None = None
    ) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        await interaction.response.defer(ephemeral=True)
        await interaction.edit_original_response(
            embed=bot.embeds.progress(
                "Creating snapshot",
                f"> Snapshotting **{instance.get('display_name') or instance.get('name')}**…",
            )
        )
        try:
            snapshot = await bot.instances.create_snapshot(
                instance, interaction.user, comment=comment, is_admin=admin
            )
        except TitanCloudError as exc:
            await interaction.edit_original_response(
                embed=bot.embeds.error("Snapshot failed", str(exc))
            )
            return
        embed = bot.embeds.ok(
            "Snapshot created",
            f"> Snapshot `{snapshot.get('name')}` created for **{instance.get('display_name') or instance.get('name')}** "
            f"(`{instance.get('id')}`).",
        )
        if comment:
            embed.add_field(name="💬 Comment", value=truncate(comment, 300), inline=False)
        embed.add_field(
            name="⏪ Restore",
            value=f"`/snapshot restore {instance.get('id')} {snapshot.get('name')}`",
            inline=False,
        )
        await interaction.edit_original_response(embed=embed)

    @snapshot_group.command(name="restore", description="Roll an instance back to a snapshot.")
    @app_commands.describe(container_id="Instance ID or name.", snapshot="Snapshot name (see /snapshot list).")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def snapshot_restore(
        self, interaction: discord.Interaction, container_id: str, snapshot: str
    ) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
            snapshots = await bot.instances.snapshots(
                instance, requester_id=interaction.user.id, is_admin=admin
            )
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Snapshots unavailable")
            return
        match = next((s for s in snapshots if s.get("name") == snapshot), None)
        if match is None:
            names = ", ".join(f"`{s.get('name')}`" for s in snapshots[:15]) or "none"
            await interaction.response.send_message(
                embed=bot.embeds.error(
                    "Snapshot not found",
                    f"No snapshot named `{snapshot}` exists for this instance.\n**Available:** {names}",
                ),
                ephemeral=True,
            )
            return
        display = instance.get("display_name") or instance.get("name")
        confirm = bot.embeds.warn(
            "Confirm snapshot restore",
            f"> Restore **{display}** (`{instance.get('id')}`) to snapshot `{snapshot}`?\n"
            "> The container will be stopped and its current filesystem replaced. **This cannot be undone.**",
        )
        view = ConfirmView(
            interaction.user.id,
            confirm_label="Restore snapshot",
            confirm_emoji="📸",
            confirm_style=discord.ButtonStyle.danger,
            timeout=45,
            settings=bot.settings,
            allow_admin=True,
            confirmed_embed=bot.embeds.progress(
                "Restoring snapshot", f"> Rolling back **{display}** to `{snapshot}`…"
            ),
        )
        await interaction.response.send_message(embed=confirm, view=view, ephemeral=True)
        view.message = await interaction.original_response()  # type: ignore[assignment]
        await view.wait()
        if view.value is not True:
            return
        try:
            updated, warnings = await bot.instances.restore_snapshot(
                instance, snapshot, interaction.user, is_admin=admin
            )
        except TitanCloudError as exc:
            await interaction.edit_original_response(
                embed=bot.embeds.error("Snapshot restore failed", truncate(str(exc), 1000)), view=None
            )
            return
        embed = bot.embeds.ok(
            "Snapshot restored",
            f"> **{display}** (`{instance.get('id')}`) was rolled back to `{snapshot}` and is now running.",
        )
        embed.add_field(name="🌐 IP", value=f"`{updated.get('ip') or '—'}`", inline=True)
        embed.add_field(name="🔌 SSH port", value=f"`{updated.get('ssh_port') or '—'}`", inline=True)
        if warnings:
            embed.add_field(
                name="⚠️ Notes", value="\n".join(f"• {w}" for w in warnings[:4]), inline=False
            )
        await interaction.edit_original_response(embed=embed, view=None)

    @snapshot_group.command(name="delete", description="Permanently delete a snapshot.")
    @app_commands.describe(container_id="Instance ID or name.", snapshot="Snapshot name (see /snapshot list).")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def snapshot_delete(
        self, interaction: discord.Interaction, container_id: str, snapshot: str
    ) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
            snapshots = await bot.instances.snapshots(
                instance, requester_id=interaction.user.id, is_admin=admin
            )
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Snapshots unavailable")
            return
        match = next((s for s in snapshots if s.get("name") == snapshot), None)
        if match is None:
            await interaction.response.send_message(
                embed=bot.embeds.error(
                    "Snapshot not found", f"No snapshot named `{snapshot}` exists for this instance."
                ),
                ephemeral=True,
            )
            return
        display = instance.get("display_name") or instance.get("name")
        confirm = bot.embeds.warn(
            "Confirm snapshot deletion",
            f"> Permanently delete snapshot `{snapshot}` of **{display}** (`{instance.get('id')}`)?",
        )
        view = ConfirmView(
            interaction.user.id,
            confirm_label="Delete snapshot",
            confirm_emoji="🗑️",
            timeout=45,
            settings=bot.settings,
            allow_admin=True,
            confirmed_embed=bot.embeds.progress("Deleting snapshot", f"> Removing `{snapshot}`…"),
        )
        await interaction.response.send_message(embed=confirm, view=view, ephemeral=True)
        view.message = await interaction.original_response()  # type: ignore[assignment]
        await view.wait()
        if view.value is not True:
            return
        try:
            removed = await bot.instances.delete_snapshot(
                instance, snapshot, interaction.user, is_admin=admin
            )
        except TitanCloudError as exc:
            await interaction.edit_original_response(
                embed=bot.embeds.error("Could not delete snapshot", truncate(str(exc), 1000)), view=None
            )
            return
        await interaction.edit_original_response(
            embed=bot.embeds.ok(
                "Snapshot deleted",
                f"> Snapshot `{removed.get('name') or snapshot}` was deleted from **{display}**.",
            ),
            view=None,
        )

    # ------------------------------------------------------------------
    # Access sharing
    # ------------------------------------------------------------------
    share_group = app_commands.Group(
        name="share", description="Share instance access with other members."
    )

    @share_group.command(name="list", description="List members with shared access to an instance.")
    @app_commands.describe(container_id="Instance ID or name.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def share_list(self, interaction: discord.Interaction, container_id: str) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
            shares = bot.instances.share_list(
                instance, requester_id=interaction.user.id, is_admin=admin
            )
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Access list unavailable")
            return
        await interaction.response.send_message(
            embed=bot.embeds.shares_list(instance, shares), ephemeral=True
        )

    @share_group.command(name="add", description="Allow another member to manage an instance.")
    @app_commands.describe(container_id="Instance ID or name.", user="Member to grant access to.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def share_add(
        self, interaction: discord.Interaction, container_id: str, user: discord.User
    ) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        await interaction.response.defer(ephemeral=True)
        try:
            await bot.instances.share_add(instance, user, interaction.user, is_admin=admin)
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Could not share instance", str(exc)), ephemeral=True
            )
            return
        display = instance.get("display_name") or instance.get("name")
        embed = bot.embeds.ok(
            "Access granted",
            f"> **{user.mention}** (`{user.id}`) can now view and manage **{display}** "
            f"(`{instance.get('id')}`).",
        )
        embed.add_field(
            name="✅ Collaborators can",
            value="Start, stop, restart, view credentials, read logs, create backups, manage ports and snapshots.",
            inline=False,
        )
        embed.add_field(
            name="🔒 Owner-only actions",
            value="Delete, transfer, rotate the root password, change backup schedule, clone and sharing.",
            inline=False,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @share_group.command(name="remove", description="Revoke a member's shared access to an instance.")
    @app_commands.describe(container_id="Instance ID or name.", user="Member whose access should be removed.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def share_remove(
        self, interaction: discord.Interaction, container_id: str, user: discord.User
    ) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        await interaction.response.defer(ephemeral=True)
        try:
            await bot.instances.share_remove(instance, user, interaction.user, is_admin=admin)
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Could not revoke access", str(exc)), ephemeral=True
            )
            return
        display = instance.get("display_name") or instance.get("name")
        await interaction.followup.send(
            embed=bot.embeds.ok(
                "Access revoked",
                f"> **{user.mention}** (`{user.id}`) can no longer access **{display}** "
                f"(`{instance.get('id')}`).",
            ),
            ephemeral=True,
        )

    # ------------------------------------------------------------------
    # Remove
    # ------------------------------------------------------------------
    @app_commands.command(name="remove", description="Permanently delete one of your instances.")
    @app_commands.describe(container_id="Instance ID or name.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def remove_command(self, interaction: discord.Interaction, container_id: str) -> None:
        bot = self.bot
        try:
            instance, admin = self._resolve(interaction, container_id)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        confirm = bot.embeds.warn(
            "Confirm deletion",
            f"> Permanently delete **{instance.get('display_name') or instance.get('name')}** "
            f"(`{instance.get('id')}`)?\n"
            f"> {instance.get('cpu')} vCPU • {format_mb(instance.get('ram_mb'))} RAM • "
            f"{instance.get('disk_gb')} GB disk\n"
            "> The container, all files and **all backups** will be destroyed. This cannot be undone.",
        )
        view = ConfirmView(
            interaction.user.id,
            confirm_label="Delete forever",
            confirm_emoji="☠️",
            timeout=40,
            settings=bot.settings,
            allow_admin=True,
            confirmed_embed=bot.embeds.progress(
                "Deleting instance",
                "> Stopping the container and removing its files…",
            ),
        )
        await interaction.response.send_message(embed=confirm, view=view, ephemeral=True)
        view.message = await interaction.original_response()  # type: ignore[assignment]
        await view.wait()
        if view.value is not True:
            return
        try:
            await bot.instances.delete(instance, interaction.user, is_admin=admin)
        except TitanCloudError as exc:
            await interaction.edit_original_response(
                embed=bot.embeds.error("Delete failed", truncate(str(exc), 1000)), view=None
            )
            return
        await interaction.edit_original_response(
            embed=bot.embeds.ok(
                "Instance deleted",
                f"> **{instance.get('display_name') or instance.get('name')}** (`{instance.get('id')}`) "
                "and all of its backups were permanently removed.",
            ),
            view=None,
        )


async def setup(bot: Any) -> None:
    await bot.add_cog(User(bot))
