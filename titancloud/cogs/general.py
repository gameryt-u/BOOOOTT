"""General, informational and legacy-compatible commands."""

from __future__ import annotations

import logging
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from ..checks import ensure_admin, is_admin
from ..errors import TitanCloudError
from ..services import get_host_stats, maintenance_enabled
from ..utils import (
    discord_timestamp,
    format_duration,
    truncate,
)
from ..views.admin import send_admin_panel
from ..views.common import ConfirmView
from ..views.help import send_help_menu
from ..views.manage import build_manage_embed, build_manage_view
from ..views.panel import build_panel
from ._shared import (
    instance_id_ac,
    respond_error,
    respond_titancloud_error,
    send_paginator,
)

log = logging.getLogger(__name__)


class General(commands.Cog):
    """Help, dashboards and informational commands."""

    def __init__(self, bot: Any) -> None:
        self.bot = bot

    # ------------------------------------------------------------------
    # Information
    # ------------------------------------------------------------------
    @app_commands.command(name="help", description="Browse commands, plans, operating systems and support tips.")
    async def help_command(self, interaction: discord.Interaction) -> None:
        await send_help_menu(interaction, self.bot)

    @app_commands.command(name="ping", description="Check Discord gateway latency.")
    async def ping_command(self, interaction: discord.Interaction) -> None:
        latency = round(self.bot.latency * 1000)
        status = "🟢 Connected" if self.bot.is_ready() else "🟡 Reconnecting"
        embed = self.bot.embeds.base(
            "🏓 Pong!",
            f"> **Gateway latency:** `{latency} ms`\n> **WebSocket:** {status}",
            color=0x2ECC71 if latency < 150 else (0xF1C40F if latency < 400 else 0xE74C3C),
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="uptime", description="Show how long the bot has been online.")
    async def uptime_command(self, interaction: discord.Interaction) -> None:
        stats = self.bot.db.stats()
        embed = self.bot.embeds.base(
            "⏱️ Bot Uptime",
            f"> **Online for:** {format_duration(self.bot.uptime_seconds())}\n"
            f"> **Started:** {discord_timestamp(self.bot.started_at, 'f')}",
            color=0x6C5CE7,
        )
        embed.add_field(name="🖥️ Instances", value=f"**{stats.get('total', 0)}** managed", inline=True)
        embed.add_field(name="🟢 Running", value=f"**{stats.get('running', 0)}**", inline=True)
        embed.add_field(name="👥 Owners", value=f"**{stats.get('owners', 0)}**", inline=True)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="about", description="About Titancloud and this bot.")
    async def about_command(self, interaction: discord.Interaction) -> None:
        from ..constants import TAGLINE, VERSION

        settings = self.bot.settings
        embed = self.bot.embeds.base(
            f"☁️ About {settings.brand}",
            f"> **{settings.brand}** — {TAGLINE}.\n"
            "> A self-hosted control plane that turns Discord into a professional dashboard for "
            "privileged LXC virtual servers.",
            color=0x6C5CE7,
            thumbnail=True,
        )
        embed.add_field(
            name="✨ Highlights",
            value="\n".join(
                [
                    "🚀 One-command deploy wizard with live progress",
                    "🖥️ Privileged LXC containers — no Docker required",
                    "🎛️ Interactive control panel and staff console",
                    "🔐 Per-instance SSH port-forwarding & root credentials",
                    "📈 Live CPU / RAM / disk / network statistics",
                    "💾 Backup, restore and reinstall workflows",
                    "📅 Expiry, quota and disk enforcement automation",
                    "📜 Full SQLite audit trail and log channel events",
                ]
            ),
            inline=False,
        )
        embed.add_field(name="🏷️ Version", value=f"`v{VERSION}`", inline=True)
        embed.add_field(name="🧱 Engine", value=f"`{self.bot.lxc_version}`", inline=True)
        embed.add_field(name="🐍 Runtime", value=f"`discord.py {discord.__version__}`", inline=True)
        if settings.support_url:
            embed.add_field(name="🆘 Support", value=settings.support_url, inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="health", description="Check host health: LXC bridge, iptables, forwarding and database.")
    async def health_command(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        bot = self.bot
        checks = await bot.network.check_health()
        try:
            installed = await bot.lxc.is_installed()
        except Exception:
            installed = False
        checks.insert(
            0,
            {
                "name": "LXC tooling",
                "ok": installed,
                "detail": bot.lxc_version if installed else "lxc-info not found",
            },
        )
        db_ok = True
        try:
            bot.db.stats()
            maintenance_enabled(bot.db)
        except Exception:
            db_ok = False
        latency = round(bot.latency * 1000) if bot.latency else None
        embed = bot.embeds.health(
            checks, lxc_version=bot.lxc_version, db_ok=db_ok, bot_latency_ms=latency
        )
        if maintenance_enabled(bot.db):
            embed.add_field(name="🛠️ Maintenance", value="**Enabled** — non-admin actions are paused.", inline=False)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="resources", description="Show live host CPU, memory, disk and allocation usage.")
    async def resources_command(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        stats = await get_host_stats(self.bot.settings, self.bot.db, self.bot.lxc_version)
        allocated = self.bot.db.sum_resources()
        await interaction.followup.send(
            embed=self.bot.embeds.host_resources(stats, allocated), ephemeral=True
        )

    @app_commands.command(name="oslist", description="List all operating systems available for deployment.")
    async def oslist_command(self, interaction: discord.Interaction) -> None:
        embed = self.bot.embeds.os_catalog()
        embed.description = (
            "> Images are downloaded on demand from the official LXC image server.\n"
            "> Use the key or an alias with `/deploy`."
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="plans", description="List preset service plans.")
    async def plans_command(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=self.bot.embeds.plans_catalog(), ephemeral=True)

    # ------------------------------------------------------------------
    # Panels
    # ------------------------------------------------------------------
    @app_commands.command(name="panel", description="Open your personal Titancloud control panel.")
    async def panel_command(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        embed, view = await build_panel(
            self.bot, interaction.user.id, interaction.user.display_name
        )
        msg = await interaction.followup.send(embed=embed, view=view, ephemeral=True, wait=True)
        view.message = msg

    @app_commands.command(name="admin", description="Open the staff console (administrators only).")
    async def admin_command(self, interaction: discord.Interaction) -> None:
        await send_admin_panel(interaction, self.bot)

    # ------------------------------------------------------------------
    # Legacy compatibility
    # ------------------------------------------------------------------
    @app_commands.command(
        name="manage_vps",
        description="Open the management panel for one of your instances.",
    )
    @app_commands.describe(container_id="Instance ID or name (prefix match allowed).")
    @app_commands.autocomplete(container_id=instance_id_ac)
    async def manage_vps(self, interaction: discord.Interaction, container_id: str) -> None:
        bot = self.bot
        admin = is_admin(interaction, bot.settings)
        try:
            instance = bot.instances.resolve(
                container_id, requester_id=interaction.user.id, is_admin=admin
            )
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Instance not found")
            return
        await interaction.response.defer(ephemeral=True)
        username = interaction.user.display_name

        async def back_to_panel(inter: discord.Interaction) -> None:
            fresh_embed, fresh_view = await build_panel(bot, interaction.user.id, username)
            fresh_view.message = inter.message
            await inter.response.edit_message(embed=fresh_embed, view=fresh_view)

        embed = await build_manage_embed(bot, instance)
        view = await build_manage_view(
            bot,
            instance,
            author_id=interaction.user.id,
            is_admin_view=admin,
            back=back_to_panel,
        )
        msg = await interaction.followup.send(embed=embed, view=view, ephemeral=True, wait=True)
        view.message = msg  # type: ignore[assignment]

    @app_commands.command(
        name="list-all",
        description="List every instance on the host (administrators only).",
    )
    async def list_all(self, interaction: discord.Interaction) -> None:
        try:
            ensure_admin(interaction, self.bot.settings)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, self.bot, exc, title="Admins only")
            return
        await interaction.response.defer(ephemeral=True)
        await self._send_all_instances(interaction)

    async def _send_all_instances(self, interaction: discord.Interaction) -> None:
        bot = self.bot
        instances = bot.db.list_instances()
        per_page = 5
        total_pages = max(1, (len(instances) + per_page - 1) // per_page)
        pages = [
            bot.embeds.instance_list(
                instances[i * per_page : (i + 1) * per_page],
                title="🛡️ All Instances",
                page=i + 1,
                total_pages=total_pages,
                show_owner=True,
                total_count=len(instances),
            )
            for i in range(total_pages)
        ]
        await send_paginator(interaction, bot, pages, ephemeral=True, allow_admin=True)

    @app_commands.command(
        name="delete-user-container",
        description="Delete every instance owned by a user (administrators only).",
    )
    @app_commands.describe(user="The member whose instances should be removed.")
    async def delete_user_container(
        self, interaction: discord.Interaction, user: discord.User
    ) -> None:
        bot = self.bot
        try:
            ensure_admin(interaction, bot.settings)
        except TitanCloudError as exc:
            await respond_titancloud_error(interaction, bot, exc, title="Admins only")
            return
        instances = bot.db.list_instances(owner_id=user.id)
        if not instances:
            await respond_error(
                interaction,
                bot,
                "Nothing to delete",
                f"<@{user.id}> does not own any instances.",
            )
            return
        listing = "\n".join(
            f"• `{inst['id']}` — {inst.get('display_name') or inst.get('name')} ({inst.get('status')})"
            for inst in instances[:15]
        )
        if len(instances) > 15:
            listing += f"\n… and {len(instances) - 15} more"
        confirm = bot.embeds.warn(
            f"Delete all instances for {user}?",
            f"> This will permanently destroy **{len(instances)}** instance(s) and all backups.\n"
            "> **This cannot be undone.**",
        )
        confirm.add_field(name="Instances", value=truncate(listing, 1024), inline=False)
        view = ConfirmView(
            interaction.user.id,
            confirm_label=f"Delete {len(instances)} instance(s)",
            confirm_emoji="☠️",
            timeout=45,
            settings=bot.settings,
            allow_admin=True,
            confirmed_embed=bot.embeds.progress(
                "Deleting instances", "Stopping containers and removing their data…"
            ),
        )
        await interaction.response.send_message(embed=confirm, view=view, ephemeral=True)
        view.message = await interaction.original_response()  # type: ignore[assignment]
        await view.wait()
        if view.value is not True:
            return
        deleted: list[str] = []
        failed: list[str] = []
        for inst in instances:
            try:
                await bot.instances.delete(inst, interaction.user, is_admin=True)
                deleted.append(str(inst["id"]))
            except Exception as exc:
                log.exception("Failed to delete %s", inst.get("id"))
                failed.append(f"`{inst['id']}`: {truncate(str(exc), 120)}")
        embed = bot.embeds.ok(
            "Cleanup complete",
            f"> Deleted **{len(deleted)}** instance(s) owned by <@{user.id}>."
            + (f"\n> ⚠️ **{len(failed)}** failed:\n" + "\n".join(failed[:10]) if failed else ""),
        )
        try:
            await interaction.edit_original_response(embed=embed, view=None)
        except Exception:
            await interaction.followup.send(embed=embed, ephemeral=True)


async def setup(bot: Any) -> None:
    await bot.add_cog(General(bot))
