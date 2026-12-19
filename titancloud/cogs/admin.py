"""Administrator slash commands for deployment and fleet operations."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from pathlib import Path
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from ..checks import ensure_admin, ensure_superuser
from ..constants import (
    COLOR_ACCENT,
    COLOR_ERROR,
    COLOR_INFO,
    COLOR_PRIMARY,
    COLOR_SUCCESS,
    COLOR_WARNING,
    CONTAINER_PREFIX,
    OS_CATALOG,
    host_arch,
    resolve_os,
    resolve_plan,
)
from ..errors import TitanCloudError
from ..services import effective_limits
from ..utils import (
    code_block,
    expiry_status,
    format_bytes,
    format_mb,
    status_badge,
    truncate,
)
from ..views.common import ConfirmView
from ..views.deploy import run_deploy_flow, send_deploy_wizard
from ._shared import (
    instance_id_ac,
    respond_error,
    respond_titancloud_error,
    send_paginator,
)

log = logging.getLogger(__name__)


def _status_emoji(status: str | None) -> str:
    return {
        "running": "🟢",
        "stopped": "🔴",
        "frozen": "🧊",
        "deploying": "🟡",
        "deleting": "🗑️",
        "error": "⚠️",
        "unknown": "⚪",
    }.get(str(status or "unknown"), "⚪")


class Admin(commands.Cog):
    """Staff-only commands."""

    def __init__(self, bot: Any) -> None:
        self.bot = bot

    # ==================================================================
    # Deployment
    # ==================================================================
    @app_commands.command(
        name="deploy",
        description="Deploy a new privileged LXC server for a member (opens a wizard without options).",
    )
    @app_commands.describe(
        user="Member who will own the new server.",
        os="Operating system key or alias (see /oslist). Omit to open the wizard.",
        plan="Preset plan key (nano, micro, small, medium, large, xl, custom).",
        cpu="Override vCPU count.",
        ram_mb="Override RAM in MB.",
        disk_gb="Override disk soft-quota in GB.",
        name="Optional friendly name (letters, numbers, hyphens).",
        expiry_days="Days until expiry (0 = never).",
        ssh_key="Optional OpenSSH public key to install for root.",
        wizard="Force the interactive wizard even if options were supplied.",
    )
    async def deploy_command(
        self,
        interaction: discord.Interaction,
        user: discord.User | None = None,
        os: str | None = None,
        plan: str | None = None,
        cpu: int | None = None,
        ram_mb: int | None = None,
        disk_gb: int | None = None,
        name: str | None = None,
        expiry_days: int | None = None,
        ssh_key: str | None = None,
        wizard: bool = False,
    ) -> None:
        bot = self.bot
        try:
            ensure_admin(interaction, bot.settings)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Admins only")
            return

        if wizard or not os:
            if user is not None and getattr(user, "bot", False):
                await respond_error(interaction, bot, "Invalid recipient", "Bots cannot own instances.")
                return
            await send_deploy_wizard(
                interaction,
                bot,
                user,
                initial_os=os,
                initial_plan=plan,
                name=name,
                expiry_days=expiry_days,
                ssh_key=ssh_key,
            )
            return

        if user is None:
            await respond_error(
                interaction,
                bot,
                "Recipient required",
                "Provide a **user** to deploy for, or omit **os** to open the interactive wizard and pick one there.",
            )
            return
        if getattr(user, "bot", False):
            await respond_error(interaction, bot, "Invalid recipient", "Bots cannot own instances.")
            return
        arch = bot.settings.lxc_arch if bot.settings.lxc_arch != "auto" else host_arch()
        if resolve_os(os, arch) is None:
            keys = ", ".join(f"`{k}`" for k in list(OS_CATALOG)[:8])
            await respond_error(
                interaction,
                bot,
                "Unknown operating system",
                f"`{os}` is not in the catalog. Use `/oslist` to browse images, for example: {keys}.",
            )
            return
        if plan and plan.lower() != "custom" and resolve_plan(plan) is None:
            await respond_error(
                interaction,
                bot,
                "Unknown plan",
                f"`{plan}` is not a valid plan. Use `/plans` to see presets, or omit it with explicit specs.",
            )
            return
        await run_deploy_flow(
            interaction,
            bot,
            user,
            os_key=os,
            plan_key=plan,
            cpu=cpu,
            ram_mb=ram_mb,
            disk_gb=disk_gb,
            name=name,
            expiry_days=expiry_days,
            ssh_key=ssh_key,
        )

    @app_commands.command(name="reinstall", description="Reinstall an instance with a fresh operating system (destroys data).")
    @app_commands.describe(container_id="Instance ID or name.", os="Operating system key or alias (see /oslist).")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def reinstall_command(
        self, interaction: discord.Interaction, container_id: str, os: str
    ) -> None:
        bot = self.bot
        try:
            ensure_admin(interaction, bot.settings)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Admins only")
            return
        try:
            instance = bot.instances.resolve(container_id, is_admin=True)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        if instance.get("status") == "deploying":
            await respond_error(
                interaction,
                bot,
                "Busy",
                "This instance is currently deploying. Wait for it to finish first.",
            )
            return
        arch = bot.settings.lxc_arch if bot.settings.lxc_arch != "auto" else host_arch()
        image = resolve_os(os, arch)
        if image is None:
            await respond_error(
                interaction,
                bot,
                "Unknown operating system",
                f"`{os}` is not in the catalog. Use `/oslist` to see valid keys.",
            )
            return
        display = instance.get("display_name") or instance.get("name")
        confirm = bot.embeds.warn(
            "Confirm reinstall",
            f"> Reinstall **{display}** (`{instance.get('id')}`) with {image.emoji} **{image.name}**?\n"
            "> ⚠️ **All data inside the container will be permanently lost.**\n"
            "> The instance ID, SSH port and owner stay the same; a new root password is generated.",
        )
        view = ConfirmView(
            interaction.user.id,
            confirm_label="Reinstall",
            confirm_emoji="♻️",
            timeout=45,
            settings=bot.settings,
            allow_admin=True,
            confirmed_embed=bot.embeds.progress("Reinstalling instance", f"Preparing {image.name}…"),
        )
        await interaction.response.send_message(embed=confirm, view=view, ephemeral=True)
        view.message = await interaction.original_response()  # type: ignore[assignment]
        await view.wait()
        if view.value is not True:
            return

        started = time.monotonic()
        owner_label = f"<@{instance.get('owner_id')}>"

        async def on_progress(step: int, stage: str, detail: str = "") -> None:
            embed = bot.embeds.deploy_progress(
                title="Reinstalling instance",
                step=step,
                total_steps=7,
                stage=stage,
                detail=detail,
                elapsed=time.monotonic() - started,
                target=owner_label,
                os_label=f"{image.emoji} {image.name}",
                specs=f"{instance.get('cpu')} vCPU • {format_mb(instance.get('ram_mb'))} RAM • {instance.get('disk_gb')} GB",
            )
            try:
                await interaction.edit_original_response(embed=embed, view=None)
            except Exception:
                pass

        try:
            updated, ssh_command, password, warnings = await bot.instances.reinstall(
                instance, image, interaction.user, progress=on_progress
            )
        except TitanCloudError as exc:
            await interaction.edit_original_response(
                embed=bot.embeds.error("Reinstall failed", truncate(str(exc), 1500)), view=None
            )
            return

        owner = bot.get_user(int(updated["owner_id"]))
        if owner is None:
            try:
                owner = await bot.fetch_user(int(updated["owner_id"]))
            except Exception:
                owner = None
        dm_sent = False
        if owner is not None:
            dm_sent = await bot.audit.notify(
                owner, bot.embeds.credentials_dm(updated, ssh_command, password)
            )
        if not dm_sent:
            warnings.append("Could not DM the new credentials to the owner.")
        done = bot.embeds.ok(
            "Reinstall complete",
            f"> **{updated.get('display_name') or updated.get('name')}** was reinstalled with "
            f"{image.emoji} **{image.name}** and is now {status_badge(updated.get('status'))}.",
        )
        done.add_field(name="🔐 New SSH command", value=code_block(ssh_command, "bash"), inline=False)
        done.add_field(name="🔑 New root password", value=code_block(password), inline=False)
        if warnings:
            done.add_field(name="⚠️ Notes", value="\n".join(f"• {w}" for w in warnings), inline=False)
        await interaction.edit_original_response(embed=done, view=None)

    # ==================================================================
    # Lifecycle administration
    # ==================================================================
    @app_commands.command(name="delete", description="Permanently destroy any instance and its backups.")
    @app_commands.describe(container_id="Instance ID or name.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def delete_command(self, interaction: discord.Interaction, container_id: str) -> None:
        bot = self.bot
        try:
            ensure_admin(interaction, bot.settings)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Admins only")
            return
        try:
            instance = bot.instances.resolve(container_id, is_admin=True)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        confirm = bot.embeds.warn(
            "Confirm deletion",
            f"> Permanently destroy **{instance.get('display_name') or instance.get('name')}** "
            f"(`{instance.get('id')}`) owned by <@{instance.get('owner_id')}>?\n"
            "> The container, its files and all backups will be destroyed. **This cannot be undone.**",
        )
        view = ConfirmView(
            interaction.user.id,
            confirm_label="Delete forever",
            confirm_emoji="☠️",
            timeout=45,
            settings=bot.settings,
            allow_admin=True,
            confirmed_embed=bot.embeds.progress("Deleting instance", "Removing container and backups…"),
        )
        await interaction.response.send_message(embed=confirm, view=view, ephemeral=True)
        view.message = await interaction.original_response()  # type: ignore[assignment]
        await view.wait()
        if view.value is not True:
            return
        try:
            await bot.instances.delete(instance, interaction.user, is_admin=True)
        except TitanCloudError as exc:
            await interaction.edit_original_response(
                embed=bot.embeds.error("Delete failed", truncate(str(exc), 1000)), view=None
            )
            return
        await interaction.edit_original_response(
            embed=bot.embeds.ok(
                "Instance deleted",
                f"> **{instance.get('display_name') or instance.get('name')}** (`{instance.get('id')}`) "
                "was permanently destroyed.",
            ),
            view=None,
        )

    @app_commands.command(name="transfer", description="Transfer ownership of an instance to another member.")
    @app_commands.describe(container_id="Instance ID or name.", user="New owner.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def transfer_command(
        self, interaction: discord.Interaction, container_id: str, user: discord.User
    ) -> None:
        bot = self.bot
        try:
            ensure_admin(interaction, bot.settings)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Admins only")
            return
        try:
            instance = bot.instances.resolve(container_id, is_admin=True)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        if getattr(user, "bot", False):
            await respond_error(interaction, bot, "Invalid recipient", "Bots cannot own instances.")
            return
        if int(instance.get("owner_id") or 0) == int(user.id):
            await respond_error(
                interaction, bot, "No change", f"<@{user.id}> already owns `{instance.get('id')}`."
            )
            return
        old_owner = int(instance.get("owner_id") or 0)
        await interaction.response.defer(ephemeral=True)
        updated = await bot.instances.transfer(instance, user, interaction.user)
        new_embed = bot.embeds.base(
            "🔁 Instance transferred to you",
            f"> **{updated.get('display_name') or updated.get('name')}** (`{updated.get('id')}`) is now yours.\n"
            f"> Use `/panel` or `/manage_vps {updated.get('id')}` to manage it.",
            color=COLOR_ACCENT,
        )
        new_embed.add_field(
            name="🔐 SSH",
            value=code_block(bot.instances.ssh_command(updated), "bash"),
            inline=False,
        )
        delivered = await bot.audit.notify(user, new_embed)
        result = bot.embeds.ok(
            "Instance transferred",
            f"> `{updated.get('id')}` ({updated.get('name')}) moved from <@{old_owner}> to <@{user.id}>.",
        )
        result.add_field(
            name="📬 Notification",
            value="Owner notified by DM." if delivered else "Could not DM the new owner.",
            inline=False,
        )
        await interaction.followup.send(embed=result, ephemeral=True)

    @app_commands.command(name="extend", description="Extend (or clear) an instance's expiry date.")
    @app_commands.describe(container_id="Instance ID or name.", days="Days to add (0 removes expiry).")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def extend_command(
        self, interaction: discord.Interaction, container_id: str, days: int
    ) -> None:
        bot = self.bot
        try:
            ensure_admin(interaction, bot.settings)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Admins only")
            return
        try:
            instance = bot.instances.resolve(container_id, is_admin=True)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        if days < 0 or days > 3650:
            await respond_error(
                interaction, bot, "Out of range", "Days must be between 0 and 3650 (0 removes the expiry)."
            )
            return
        updated = await bot.instances.extend(instance, days, interaction.user)
        embed = bot.embeds.ok(
            "Expiry updated",
            f"> Instance `{updated.get('id')}` ({updated.get('name')}) — "
            f"**Expires:** {expiry_status(updated.get('expires_at'))}",
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="limits", description="Change CPU and RAM limits of an instance (restarts it if running).")
    @app_commands.describe(
        container_id="Instance ID or name.",
        cpu="New vCPU count.",
        ram_mb="New RAM limit in MB.",
    )
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def limits_command(
        self,
        interaction: discord.Interaction,
        container_id: str,
        cpu: app_commands.Range[int, 1, 128],
        ram_mb: app_commands.Range[int, 256, 1_000_000],
    ) -> None:
        bot = self.bot
        try:
            ensure_admin(interaction, bot.settings)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Admins only")
            return
        try:
            instance = bot.instances.resolve(container_id, is_admin=True)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        await interaction.response.defer(ephemeral=True)
        try:
            updated, warnings = await bot.instances.update_limits(
                instance, int(cpu), int(ram_mb), interaction.user
            )
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Could not update limits", str(exc)), ephemeral=True
            )
            return
        embed = bot.embeds.ok(
            "Limits updated",
            f"> Instance `{updated.get('id')}` ({updated.get('name')}) now has "
            f"**{updated.get('cpu')} vCPU** and **{format_mb(updated.get('ram_mb'))} RAM**.",
        )
        embed.add_field(name="📌 Status", value=status_badge(updated.get("status")), inline=True)
        embed.add_field(name="🌐 IP", value=f"`{updated.get('ip') or '—'}`", inline=True)
        if warnings:
            embed.add_field(name="⚠️ Notes", value="\n".join(f"• {w}" for w in warnings), inline=False)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="exec", description="Run a shell command inside a running container.")
    @app_commands.describe(container_id="Instance ID or name.", command="Shell command to run as root.")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def exec_command(
        self, interaction: discord.Interaction, container_id: str, command: str
    ) -> None:
        bot = self.bot
        try:
            ensure_admin(interaction, bot.settings)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Admins only")
            return
        try:
            instance = bot.instances.resolve(container_id, is_admin=True)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        await interaction.response.defer(ephemeral=True)
        try:
            returncode, output = await bot.instances.exec_command(
                instance, command, actor=interaction.user, is_admin=True
            )
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Command failed", str(exc)), ephemeral=True
            )
            return
        await interaction.followup.send(
            embed=bot.embeds.exec_result(instance, command, output, returncode), ephemeral=True
        )

    # ==================================================================
    # Host controls
    # ==================================================================
    @app_commands.command(name="maintenance", description="Enable or disable global maintenance mode.")
    @app_commands.describe(enabled="True pauses non-admin actions; False resumes normal service.")
    async def maintenance_command(self, interaction: discord.Interaction, enabled: bool) -> None:
        bot = self.bot
        try:
            ensure_admin(interaction, bot.settings)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Admins only")
            return
        bot.db.set_setting("maintenance", "1" if enabled else "0")
        await bot.audit.log(
            "Maintenance mode enabled" if enabled else "Maintenance mode disabled",
            interaction.user,
            color=COLOR_WARNING if enabled else COLOR_PRIMARY,
            emoji="🛠️",
        )
        await interaction.response.send_message(embed=bot.embeds.maintenance_embed(enabled))

    @app_commands.command(name="broadcast", description="Post an announcement embed in the announcement channel.")
    @app_commands.describe(message="Announcement body.", title="Optional announcement title.")
    async def broadcast_command(
        self, interaction: discord.Interaction, message: str, title: str | None = None
    ) -> None:
        bot = self.bot
        try:
            ensure_admin(interaction, bot.settings)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Admins only")
            return
        settings = bot.settings
        channel_id = settings.announce_channel_id or settings.log_channel_id
        channel = bot.get_channel(channel_id) if channel_id else None
        if channel is None and channel_id:
            try:
                channel = await bot.fetch_channel(channel_id)
            except Exception:
                channel = None
        if channel is None or not isinstance(channel, discord.abc.Messageable):
            await respond_error(
                interaction,
                bot,
                "No announcement channel",
                "Set `ANNOUNCE_CHANNEL_ID` (or `LOG_CHANNEL_ID`) to a channel the bot can post in.",
            )
            return
        heading = (title or "").strip() or f"📣 Announcement from {settings.brand}"
        embed = bot.embeds.base(
            heading,
            message.strip(),
            color=COLOR_INFO,
            author=settings.brand,
            footer=f"{settings.brand} • Broadcast",
        )
        try:
            await channel.send(embed=embed)
        except Exception as exc:
            await respond_error(interaction, bot, "Broadcast failed", truncate(str(exc), 500))
            return
        await bot.audit.log(
            "Broadcast sent",
            interaction.user,
            target=f"<#{getattr(channel, 'id', channel_id)}>",
            details=heading,
            color=COLOR_INFO,
            emoji="📣",
        )
        await interaction.response.send_message(
            embed=bot.embeds.ok(
                "Broadcast delivered", f"> Announcement posted in <#{getattr(channel, 'id', channel_id)}>."
            ),
            ephemeral=True,
        )

    @app_commands.command(name="reconcile", description="Rebuild SSH port-forwarding rules from the database.")
    async def reconcile_command(self, interaction: discord.Interaction) -> None:
        bot = self.bot
        try:
            ensure_admin(interaction, bot.settings)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Admins only")
            return
        await interaction.response.defer(ephemeral=True)
        ok, message = await bot.network.sync_rules(bot.db.list_instances(), bot.db.all_forwards())
        await bot.audit.log(
            "Network reconciled" if ok else "Network reconcile failed",
            interaction.user,
            details=(message or "")[:400],
            color=COLOR_INFO if ok else COLOR_ERROR,
            emoji="🧹",
        )
        if ok:
            embed = bot.embeds.ok(
                "Network reconciled",
                f"> {message or 'SSH port-forwarding rules rebuilt from the database.'}",
            )
        else:
            embed = bot.embeds.error("Reconcile failed", truncate(message or "Unknown error", 900))
        await interaction.followup.send(embed=embed, ephemeral=True)

    # ==================================================================
    # Auditing / inspection
    # ==================================================================
    @app_commands.command(name="audit", description="Browse the audit log.")
    @app_commands.describe(limit="How many recent entries to load (1–200).")
    async def audit_command(
        self, interaction: discord.Interaction, limit: app_commands.Range[int, 1, 200] = 30
    ) -> None:
        bot = self.bot
        try:
            ensure_admin(interaction, bot.settings)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Admins only")
            return
        await interaction.response.defer(ephemeral=True)
        total = bot.db.count_audit()
        per_page = 6
        wanted = min(int(limit), total) if total else 0
        pages_count = max(1, math.ceil(wanted / per_page)) if wanted else 1
        pages: list[discord.Embed] = []
        for page in range(pages_count):
            entries = bot.db.recent_audit(limit=per_page, offset=page * per_page)
            if not entries and page > 0:
                break
            pages.append(
                bot.embeds.audit_log(
                    entries,
                    page=page + 1,
                    total_pages=pages_count,
                    total=total,
                )
            )
        await send_paginator(
            interaction, bot, pages, ephemeral=True, allow_admin=True, timeout=420
        )

    @app_commands.command(name="userinfo", description="Inspect a member's instances, quota and status.")
    @app_commands.describe(user="Member to inspect.")
    async def userinfo_command(self, interaction: discord.Interaction, user: discord.User) -> None:
        bot = self.bot
        try:
            ensure_admin(interaction, bot.settings)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Admins only")
            return
        instances = bot.db.list_instances(owner_id=user.id)
        used = bot.db.sum_resources(user.id)
        limits = effective_limits(bot.db, bot.settings, user.id)
        row = bot.db.get_user(user.id) or {}
        blocked = int(row.get("banned") or 0) == 1
        embed = bot.embeds.base(
            f"👤 User Info — {getattr(user, 'display_name', str(user))}",
            f"> <@{user.id}> • `{user.id}`"
            + ("\n> 🚫 **Blocked from using instances**" if blocked else ""),
            color=COLOR_ERROR if blocked else COLOR_PRIMARY,
            thumbnail=False,
        )
        embed.add_field(
            name="📦 Quota usage",
            value=(
                f"**Instances:** {used['count']} / {limits['instances']}\n"
                f"**vCPU:** {used['cpu']} / {limits['cpu']}\n"
                f"**RAM:** {format_mb(used['ram_mb'])} / {format_mb(limits['ram_mb'])}\n"
                f"**Disk:** {used['disk_gb']} / {limits['disk_gb']} GB"
            ),
            inline=True,
        )
        embed.add_field(
            name="⚙️ Custom limits",
            value=(
                f"Instances: `{row.get('max_instances') or 'default'}`\n"
                f"CPU: `{row.get('max_cpu') or 'default'}`\n"
                f"RAM: `{row.get('max_ram_mb') or 'default'}`\n"
                f"Disk: `{row.get('max_disk_gb') or 'default'}`"
            ),
            inline=True,
        )
        if instances:
            lines = []
            for inst in instances[:12]:
                lines.append(
                    f"{_status_emoji(inst.get('status'))} `{inst.get('id')}` — "
                    f"{inst.get('display_name') or inst.get('name')} • {inst.get('os_key')} • "
                    f"{inst.get('cpu')} vCPU / {format_mb(inst.get('ram_mb'))}"
                )
            if len(instances) > 12:
                lines.append(f"… and {len(instances) - 12} more")
            embed.add_field(name=f"🖥️ Instances ({len(instances)})", value="\n".join(lines), inline=False)
        else:
            embed.add_field(name="🖥️ Instances", value="This member owns no instances.", inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="top", description="Show the busiest running instances by CPU, RAM, disk or network.")
    @app_commands.describe(metric="Which live metric to rank by.")
    @app_commands.choices(
        metric=[
            app_commands.Choice(name="CPU usage", value="cpu"),
            app_commands.Choice(name="Memory usage", value="ram"),
            app_commands.Choice(name="Disk usage", value="disk"),
            app_commands.Choice(name="Network traffic", value="network"),
        ]
    )
    async def top_command(
        self, interaction: discord.Interaction, metric: app_commands.Choice[str] | None = None
    ) -> None:
        bot = self.bot
        try:
            ensure_admin(interaction, bot.settings)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Admins only")
            return
        metric_key = metric.value if metric is not None else "cpu"
        await interaction.response.defer(ephemeral=True)
        running = [i for i in bot.db.list_instances() if i.get("status") == "running"]
        if not running:
            await interaction.followup.send(
                embed=bot.embeds.top_instances(metric_key, []), ephemeral=True
            )
            return
        semaphore = asyncio.Semaphore(4)

        async def measure(inst: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
            async with semaphore:
                try:
                    stats = await bot.instances.stats(
                        inst, requester_id=interaction.user.id, is_admin=True
                    )
                except Exception:
                    return None
            return inst, stats

        measured = await asyncio.gather(*(measure(inst) for inst in running))
        rows: list[dict[str, Any]] = []
        for item in measured:
            if item is None:
                continue
            inst, stats = item
            if stats.get("state") != "RUNNING":
                continue
            cpu = float(stats.get("cpu_percent", 0.0))
            mem_used = int(stats.get("memory_bytes", 0))
            mem_limit = int(stats.get("memory_limit_bytes", 0)) or int(inst.get("ram_mb", 0)) * 1024 * 1024
            mem_pct = (mem_used / mem_limit * 100.0) if mem_limit else 0.0
            disk_used = int(stats.get("disk_bytes", 0))
            disk_quota = int(inst.get("disk_gb", 0)) * 1024**3
            disk_pct = (disk_used / disk_quota * 100.0) if disk_quota else 0.0
            network = int(stats.get("rx_bytes", 0)) + int(stats.get("tx_bytes", 0))
            if metric_key == "cpu":
                score, value = cpu, f"**{cpu:.1f}%** of {inst.get('cpu', 1)} vCPU"
            elif metric_key == "ram":
                score = mem_used
                value = f"**{format_bytes(mem_used)}** / {format_bytes(mem_limit)} ({mem_pct:.1f}%)"
            elif metric_key == "disk":
                score = disk_used
                value = f"**{format_bytes(disk_used)}** / {inst.get('disk_gb', 0)} GB ({disk_pct:.1f}%)"
            else:
                score = network
                value = f"↓ {format_bytes(stats.get('rx_bytes', 0))} • ↑ {format_bytes(stats.get('tx_bytes', 0))}"
            rows.append({"instance": inst, "score": score, "value": value})
        rows.sort(key=lambda r: r["score"], reverse=True)
        embed = bot.embeds.top_instances(metric_key, rows[:10])
        await interaction.followup.send(embed=embed, ephemeral=True)

    # ==================================================================
    # User management
    # ==================================================================
    @app_commands.command(name="setquota", description="Override a member's instance/compute quota.")
    @app_commands.describe(
        user="Member whose quota should change.",
        instances="Maximum number of instances.",
        cpu="Maximum total vCPU.",
        ram_mb="Maximum total RAM in MB.",
        disk_gb="Maximum total disk soft-quota in GB.",
        reset="Remove all custom limits and fall back to defaults.",
    )
    async def setquota_command(
        self,
        interaction: discord.Interaction,
        user: discord.User,
        instances: app_commands.Range[int, 1, 100] | None = None,
        cpu: app_commands.Range[int, 1, 512] | None = None,
        ram_mb: app_commands.Range[int, 256, 2_000_000] | None = None,
        disk_gb: app_commands.Range[int, 5, 100_000] | None = None,
        reset: bool = False,
    ) -> None:
        bot = self.bot
        try:
            ensure_admin(interaction, bot.settings)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Admins only")
            return
        if not reset and instances is None and cpu is None and ram_mb is None and disk_gb is None:
            await respond_error(
                interaction,
                bot,
                "Nothing to update",
                "Provide at least one limit to change, or set `reset` to true to restore defaults.",
            )
            return
        bot.db.upsert_user(user.id, getattr(user, "name", str(user)))
        if reset:
            changes: dict[str, Any] = {
                "max_instances": None,
                "max_cpu": None,
                "max_ram_mb": None,
                "max_disk_gb": None,
            }
        else:
            changes = {}
            if instances is not None:
                changes["max_instances"] = int(instances)
            if cpu is not None:
                changes["max_cpu"] = int(cpu)
            if ram_mb is not None:
                changes["max_ram_mb"] = int(ram_mb)
            if disk_gb is not None:
                changes["max_disk_gb"] = int(disk_gb)
        bot.db.update_user(user.id, **changes)
        limits = effective_limits(bot.db, bot.settings, user.id)
        embed = bot.embeds.ok(
            "Quota updated",
            f"> New limits for <@{user.id}>" + (" (defaults restored)." if reset else "."),
        )
        embed.add_field(name="🖥️ Instances", value=f"**{limits['instances']}**", inline=True)
        embed.add_field(name="⚙️ vCPU", value=f"**{limits['cpu']}**", inline=True)
        embed.add_field(name="🧠 RAM", value=f"**{format_mb(limits['ram_mb'])}**", inline=True)
        embed.add_field(name="💾 Disk", value=f"**{limits['disk_gb']} GB**", inline=True)
        await bot.audit.log(
            "Quota updated",
            interaction.user,
            target=f"<@{user.id}>",
            details=f"instances={limits['instances']} cpu={limits['cpu']} ram={limits['ram_mb']}MB disk={limits['disk_gb']}GB",
            color=COLOR_INFO,
            emoji="📦",
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="block", description="Block a member from deploying or using instances.")
    @app_commands.describe(user="Member to block.", reason="Optional reason recorded in the audit log.")
    async def block_command(
        self, interaction: discord.Interaction, user: discord.User, reason: str | None = None
    ) -> None:
        bot = self.bot
        try:
            ensure_admin(interaction, bot.settings)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Admins only")
            return
        if user.id == interaction.user.id:
            await respond_error(interaction, bot, "Not allowed", "You cannot block yourself.")
            return
        if user.id in bot.settings.superuser_ids:
            await respond_error(interaction, bot, "Not allowed", "Superusers cannot be blocked.")
            return
        bot.db.upsert_user(user.id, getattr(user, "name", str(user)), banned=1)
        await bot.audit.log(
            "User blocked",
            interaction.user,
            target=f"<@{user.id}>",
            details=reason,
            color=COLOR_ERROR,
            emoji="🚫",
        )
        await bot.audit.notify(
            user,
            bot.embeds.warn(
                f"You have been blocked from {bot.settings.brand}",
                f"> Reason: {reason}" if reason else "> Contact an administrator if you believe this is a mistake.",
            ),
        )
        await interaction.response.send_message(
            embed=bot.embeds.warn(
                "Member blocked",
                f"> <@{user.id}> can no longer deploy or control instances."
                + (f"\n> **Reason:** {truncate(reason, 300)}" if reason else ""),
            ),
            ephemeral=True,
        )

    @app_commands.command(name="unblock", description="Remove a block from a member.")
    @app_commands.describe(user="Member to unblock.")
    async def unblock_command(self, interaction: discord.Interaction, user: discord.User) -> None:
        bot = self.bot
        try:
            ensure_admin(interaction, bot.settings)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Admins only")
            return
        bot.db.upsert_user(user.id, getattr(user, "name", str(user)), banned=0)
        await bot.audit.log(
            "User unblocked", interaction.user, target=f"<@{user.id}>", color=COLOR_SUCCESS, emoji="✅"
        )
        await bot.audit.notify(
            user,
            bot.embeds.ok(
                f"You have been unblocked from {bot.settings.brand}",
                "> You can use your instances and deploy again.",
            ),
        )
        await interaction.response.send_message(
            embed=bot.embeds.ok("Member unblocked", f"> <@{user.id}> may use Titancloud again."),
            ephemeral=True,
        )

    # ==================================================================
    # Maintenance utilities
    # ==================================================================
    @app_commands.command(name="cleanup", description="Find (and optionally remove) stale records and orphan containers.")
    @app_commands.describe(apply="Actually delete stale records, orphan containers and missing backup entries.")
    async def cleanup_command(
        self, interaction: discord.Interaction, apply: bool = False
    ) -> None:
        bot = self.bot
        try:
            ensure_admin(interaction, bot.settings)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Admins only")
            return
        await interaction.response.defer(ephemeral=True)
        if not await bot.lxc.is_installed():
            await interaction.followup.send(
                embed=bot.embeds.error(
                    "LXC unavailable", "LXC tooling is not installed on this host, so cleanup cannot run."
                ),
                ephemeral=True,
            )
            return
        instances = bot.db.list_instances()
        stale: list[dict[str, Any]] = []
        for inst in instances:
            if inst.get("status") in {"deploying", "deleting"}:
                continue
            info = await bot.lxc.info(str(inst["name"]))
            if info.missing:
                stale.append(inst)
        db_names = bot.db.list_names()
        host_names = await bot.lxc.list_lxc_names()
        orphans = [
            name
            for name in host_names
            if name.startswith(CONTAINER_PREFIX) and name not in db_names
        ]
        missing_backups = [
            backup for backup in bot.db.all_backups() if not Path(str(backup.get("path", ""))).exists()
        ]

        lines: list[str] = []
        if stale:
            lines.append("**Stale database records:**")
            lines.extend(
                f"• `{inst['id']}` — `{inst['name']}` ({_status_emoji(inst.get('status'))} {inst.get('status')})"
                for inst in stale[:15]
            )
        if orphans:
            lines.append("**Orphan containers:**")
            lines.extend(f"• `{name}`" for name in orphans[:15])
        if missing_backups:
            lines.append("**Backup rows with missing files:**")
            lines.extend(f"• `{b['id']}` → `{truncate(str(b.get('path', '')), 80)}`" for b in missing_backups[:10])

        if not lines:
            await interaction.followup.send(
                embed=bot.embeds.ok(
                    "Everything is clean",
                    f"> Checked **{len(instances)}** record(s) and **{len(host_names)}** host container(s). "
                    "Nothing to fix.",
                ),
                ephemeral=True,
            )
            return

        title = "Cleanup report"
        description = "> Dry run — nothing was changed. Re-run with `apply: true` to fix these items."
        color = COLOR_WARNING
        if apply:
            removed_records = 0
            destroyed: list[str] = []
            removed_backups = 0
            failed: list[str] = []
            for inst in stale:
                try:
                    bot.db.delete_instance(str(inst["id"]))
                    removed_records += 1
                except Exception as exc:
                    failed.append(f"`{inst['id']}`: {truncate(str(exc), 100)}")
            for name in orphans:
                try:
                    await bot.lxc.stop(name, force=True)
                    result = await bot.lxc.destroy(name)
                    if result.ok or not await bot.lxc.exists(name):
                        destroyed.append(name)
                    else:
                        failed.append(f"`{name}`: {truncate(result.tail(120), 120)}")
                except Exception as exc:
                    failed.append(f"`{name}`: {truncate(str(exc), 100)}")
            for backup in missing_backups:
                try:
                    bot.db.delete_backup(str(backup["id"]))
                    removed_backups += 1
                except Exception:
                    pass
            try:
                await bot.network.sync_rules(bot.db.list_instances(), bot.db.all_forwards())
            except Exception:
                log.exception("Network sync after cleanup failed")
            title = "Cleanup applied"
            description = (
                f"> Removed **{removed_records}** stale record(s), destroyed **{len(destroyed)}** orphan "
                f"container(s), pruned **{removed_backups}** missing backup row(s)."
            )
            color = COLOR_SUCCESS if not failed else COLOR_WARNING
            if failed:
                lines.append("**Failures:**")
                lines.extend(f"• {item}" for item in failed[:10])
            await bot.audit.log(
                "Cleanup applied",
                interaction.user,
                details=f"stale={removed_records} orphans={len(destroyed)} backups={removed_backups} failed={len(failed)}",
                color=color,
                emoji="🧽",
            )
        embed = bot.embeds.base(f"🧽 {title}", description, color=color)
        embed.add_field(name="Findings", value=truncate("\n".join(lines), 1024), inline=False)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="sync", description="Re-sync slash commands with Discord (superusers only).")
    async def sync_command(self, interaction: discord.Interaction) -> None:
        bot = self.bot
        try:
            ensure_superuser(interaction, bot.settings)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Superusers only")
            return
        await interaction.response.defer(ephemeral=True)
        try:
            if bot.settings.guild_id:
                synced = await bot.tree.sync(guild=discord.Object(id=bot.settings.guild_id))
                scope = f"guild `{bot.settings.guild_id}`"
            else:
                synced = await bot.tree.sync()
                scope = "globally (may take up to an hour to appear)"
        except Exception as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Sync failed", truncate(str(exc), 900)), ephemeral=True
            )
            return
        await interaction.followup.send(
            embed=bot.embeds.ok(
                "Commands synced",
                f"> Synced **{len(synced)}** application command(s) {scope}.",
            ),
            ephemeral=True,
        )


async def setup(bot: Any) -> None:
    await bot.add_cog(Admin(bot))
