"""Interactive staff console GUI (/admin)."""

from __future__ import annotations

import logging
import math
from typing import Any

import discord

from ..checks import ensure_admin, is_admin
from ..constants import COLOR_INFO, COLOR_PRIMARY, COLOR_WARNING
from ..errors import TitanCloudError
from ..services import get_host_stats, maintenance_enabled
from ..utils import truncate
from .common import BaseView, PaginatorView

log = logging.getLogger(__name__)


async def build_admin_panel(bot: Any, author_id: int) -> tuple[discord.Embed, AdminPanelView]:
    stats = await get_host_stats(bot.settings, bot.db, bot.lxc_version)
    allocated = bot.db.sum_resources()
    maintenance = maintenance_enabled(bot.db)
    embed = bot.embeds.admin_panel(stats, allocated, maintenance=maintenance)
    return embed, AdminPanelView(bot, author_id)


class BroadcastModal(discord.ui.Modal, title="Broadcast announcement"):
    title_input = discord.ui.TextInput(
        label="Title (optional)",
        placeholder="Leave empty for a generic announcement header",
        required=False,
        max_length=120,
    )
    message_input = discord.ui.TextInput(
        label="Message",
        style=discord.TextStyle.paragraph,
        placeholder="Write the announcement shown to the server…",
        required=True,
        max_length=1800,
    )

    def __init__(self, bot: Any) -> None:
        super().__init__(timeout=300)
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction) -> None:
        bot = self.bot
        settings = bot.settings
        try:
            ensure_admin(interaction, settings)
        except TitanCloudError as exc:
            await interaction.response.send_message(
                embed=bot.embeds.error("Admins only", str(exc)), ephemeral=True
            )
            return
        channel_id = settings.announce_channel_id or settings.log_channel_id
        channel = bot.get_channel(channel_id) if channel_id else None
        if channel is None and channel_id:
            try:
                channel = await bot.fetch_channel(channel_id)
            except Exception:
                channel = None
        if channel is None or not isinstance(channel, discord.abc.Messageable):
            await interaction.response.send_message(
                embed=bot.embeds.error(
                    "No announcement channel",
                    "Set `ANNOUNCE_CHANNEL_ID` (or `LOG_CHANNEL_ID`) to a channel the bot can post in.",
                ),
                ephemeral=True,
            )
            return
        title = str(self.title_input.value).strip() or f"📣 Announcement from {settings.brand}"
        body = str(self.message_input.value).strip()
        embed = bot.embeds.base(
            title,
            body,
            color=COLOR_INFO,
            author=settings.brand,
            footer=f"{settings.brand} • Broadcast",
        )
        try:
            await channel.send(embed=embed)
        except Exception as exc:
            await interaction.response.send_message(
                embed=bot.embeds.error("Could not send broadcast", truncate(str(exc), 500)),
                ephemeral=True,
            )
            return
        await bot.audit.log(
            "Broadcast sent",
            interaction.user,
            target=f"<#{getattr(channel, 'id', channel_id)}>",
            details=title,
            color=COLOR_INFO,
            emoji="📣",
        )
        await interaction.response.send_message(
            embed=bot.embeds.ok(
                "Broadcast delivered",
                f"> Announcement posted in <#{getattr(channel, 'id', channel_id)}>.",
            ),
            ephemeral=True,
        )


class AdminPanelView(BaseView):
    def __init__(self, bot: Any, author_id: int) -> None:
        super().__init__(author_id, timeout=600, allow_admin=True, settings=bot.settings)
        self.bot = bot
        self._maintenance = maintenance_enabled(bot.db)

        # Row 0
        self.refresh_btn = discord.ui.Button(label="Refresh", emoji="🔃", style=discord.ButtonStyle.secondary, row=0)
        self.instances_btn = discord.ui.Button(label="Instances", emoji="🖥️", style=discord.ButtonStyle.primary, row=0)
        self.resources_btn = discord.ui.Button(label="Host Resources", emoji="📊", style=discord.ButtonStyle.secondary, row=0)
        self.health_btn = discord.ui.Button(label="Health", emoji="🩺", style=discord.ButtonStyle.secondary, row=0)

        # Row 1
        self.audit_btn = discord.ui.Button(label="Audit Log", emoji="📜", style=discord.ButtonStyle.secondary, row=1)
        self.reconcile_btn = discord.ui.Button(label="Reconcile Network", emoji="🧹", style=discord.ButtonStyle.secondary, row=1)
        self.maintenance_btn = discord.ui.Button(
            label="Disable Maintenance" if self._maintenance else "Enable Maintenance",
            emoji="🛠️",
            style=discord.ButtonStyle.success if self._maintenance else discord.ButtonStyle.danger,
            row=1,
        )

        # Row 2
        self.broadcast_btn = discord.ui.Button(label="Broadcast", emoji="📣", style=discord.ButtonStyle.secondary, row=2)
        self.deploy_btn = discord.ui.Button(label="Deploy Server", emoji="🚀", style=discord.ButtonStyle.success, row=2)

        self.refresh_btn.callback = self._refresh  # type: ignore[method-assign]
        self.instances_btn.callback = self._instances  # type: ignore[method-assign]
        self.resources_btn.callback = self._resources  # type: ignore[method-assign]
        self.health_btn.callback = self._health  # type: ignore[method-assign]
        self.audit_btn.callback = self._audit  # type: ignore[method-assign]
        self.reconcile_btn.callback = self._reconcile  # type: ignore[method-assign]
        self.maintenance_btn.callback = self._toggle_maintenance  # type: ignore[method-assign]
        self.broadcast_btn.callback = self._broadcast  # type: ignore[method-assign]
        self.deploy_btn.callback = self._deploy  # type: ignore[method-assign]

        for item in (
            self.refresh_btn,
            self.instances_btn,
            self.resources_btn,
            self.health_btn,
            self.audit_btn,
            self.reconcile_btn,
            self.maintenance_btn,
            self.broadcast_btn,
            self.deploy_btn,
        ):
            self.add_item(item)

    # ------------------------------------------------------------------
    async def _require_admin(self, interaction: discord.Interaction) -> bool:
        if is_admin(interaction, self.bot.settings):
            return True
        await interaction.response.send_message(
            embed=self.bot.embeds.error("Admins only", "This console is restricted to administrators."),
            ephemeral=True,
        )
        return False

    async def _show_panel(self, interaction: discord.Interaction) -> None:
        embed, view = await build_admin_panel(self.bot, interaction.user.id)
        view.message = interaction.message
        if interaction.response.is_done():
            if interaction.message is not None:
                await interaction.message.edit(embed=embed, view=view)
            else:
                await interaction.edit_original_response(embed=embed, view=view)
        else:
            await interaction.response.edit_message(embed=embed, view=view)

    async def _refresh(self, interaction: discord.Interaction) -> None:
        if not await self._require_admin(interaction):
            return
        await interaction.response.defer()
        await self._show_panel(interaction)

    async def _resources(self, interaction: discord.Interaction) -> None:
        if not await self._require_admin(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        stats = await get_host_stats(self.bot.settings, self.bot.db, self.bot.lxc_version)
        await interaction.followup.send(
            embed=self.bot.embeds.host_resources(stats, self.bot.db.sum_resources()),
            ephemeral=True,
        )

    async def _health(self, interaction: discord.Interaction) -> None:
        if not await self._require_admin(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        bot = self.bot
        checks = await bot.network.check_health()
        db_ok = True
        try:
            bot.db.get_bool_setting("maintenance", False)
            bot.db.stats()
        except Exception:
            db_ok = False
        latency = round(bot.latency * 1000) if bot.latency else None
        await interaction.followup.send(
            embed=bot.embeds.health(checks, lxc_version=bot.lxc_version, db_ok=db_ok, bot_latency_ms=latency),
            ephemeral=True,
        )

    # ------------------------------------------------------------------
    async def _instances(self, interaction: discord.Interaction) -> None:
        if not await self._require_admin(interaction):
            return
        await interaction.response.defer()
        bot = self.bot
        instances = bot.db.list_instances()
        per_page = 5
        total_pages = max(1, math.ceil(len(instances) / per_page))
        pages: list[discord.Embed] = []
        for page in range(total_pages):
            chunk = instances[page * per_page : (page + 1) * per_page]
            pages.append(
                bot.embeds.instance_list(
                    chunk,
                    title="🛡️ All Instances",
                    page=page + 1,
                    total_pages=total_pages,
                    show_owner=True,
                    total_count=len(instances),
                )
            )
        view = PaginatorView(interaction.user.id, pages, settings=bot.settings, allow_admin=True, timeout=420)
        back_btn = discord.ui.Button(label="Back to Console", emoji="↩️", style=discord.ButtonStyle.secondary, row=2)

        async def _back(inter: discord.Interaction) -> None:
            if not is_admin(inter, bot.settings):
                await inter.response.send_message(
                    embed=bot.embeds.error("Admins only", "This console is restricted to administrators."),
                    ephemeral=True,
                )
                return
            embed, fresh_view = await build_admin_panel(bot, interaction.user.id)
            fresh_view.message = inter.message
            await inter.response.edit_message(embed=embed, view=fresh_view)

        back_btn.callback = _back  # type: ignore[method-assign]
        view.add_item(back_btn)
        view.message = interaction.message
        if interaction.message is not None:
            await interaction.message.edit(embed=pages[0], view=view)
        else:
            await interaction.edit_original_response(embed=pages[0], view=view)

    async def _audit(self, interaction: discord.Interaction) -> None:
        if not await self._require_admin(interaction):
            return
        await interaction.response.defer()
        bot = self.bot
        total = bot.db.count_audit()
        per_page = 6
        total_pages = max(1, math.ceil(total / per_page))
        pages: list[discord.Embed] = []
        for page in range(min(total_pages, 40)):
            entries = bot.db.recent_audit(limit=per_page, offset=page * per_page)
            pages.append(
                bot.embeds.audit_log(entries, page=page + 1, total_pages=min(total_pages, 40), total=total)
            )
        view = PaginatorView(interaction.user.id, pages, settings=bot.settings, allow_admin=True, timeout=420)
        back_btn = discord.ui.Button(label="Back to Console", emoji="↩️", style=discord.ButtonStyle.secondary, row=2)

        async def _back(inter: discord.Interaction) -> None:
            if not is_admin(inter, bot.settings):
                await inter.response.send_message(
                    embed=bot.embeds.error("Admins only", "This console is restricted to administrators."),
                    ephemeral=True,
                )
                return
            embed, fresh_view = await build_admin_panel(bot, interaction.user.id)
            fresh_view.message = inter.message
            await inter.response.edit_message(embed=embed, view=fresh_view)

        back_btn.callback = _back  # type: ignore[method-assign]
        view.add_item(back_btn)
        view.message = interaction.message
        if interaction.message is not None:
            await interaction.message.edit(embed=pages[0], view=view)
        else:
            await interaction.edit_original_response(embed=pages[0], view=view)

    # ------------------------------------------------------------------
    async def _reconcile(self, interaction: discord.Interaction) -> None:
        if not await self._require_admin(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        bot = self.bot
        try:
            ok, message = await bot.network.sync_rules(bot.db.list_instances(), bot.db.all_forwards())
        except Exception as exc:
            log.exception("Reconcile failed")
            ok, message = False, str(exc)
        if ok:
            embed = bot.embeds.ok("Network reconciled", f"> {message or 'SSH port-forwarding rules rebuilt from the database.'}")
        else:
            embed = bot.embeds.error("Reconcile failed", truncate(message or "Unknown error", 900))
        await bot.audit.log(
            "Network reconciled" if ok else "Network reconcile failed",
            interaction.user,
            details=message[:400] if message else None,
            color=COLOR_INFO if ok else 0xE74C3C,
            emoji="🧹",
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    async def _toggle_maintenance(self, interaction: discord.Interaction) -> None:
        if not await self._require_admin(interaction):
            return
        await interaction.response.defer()
        bot = self.bot
        new_state = not maintenance_enabled(bot.db)
        bot.db.set_setting("maintenance", "1" if new_state else "0")
        await bot.audit.log(
            "Maintenance mode enabled" if new_state else "Maintenance mode disabled",
            interaction.user,
            color=COLOR_WARNING if new_state else COLOR_PRIMARY,
            emoji="🛠️",
        )
        embed, view = await build_admin_panel(bot, interaction.user.id)
        view.message = interaction.message
        if interaction.message is not None:
            await interaction.message.edit(embed=embed, view=view)
            await interaction.followup.send(
                embed=bot.embeds.maintenance_embed(new_state), ephemeral=True
            )
        else:
            await interaction.edit_original_response(embed=embed, view=view)

    async def _broadcast(self, interaction: discord.Interaction) -> None:
        if not await self._require_admin(interaction):
            return
        await interaction.response.send_modal(BroadcastModal(self.bot))

    async def _deploy(self, interaction: discord.Interaction) -> None:
        if not await self._require_admin(interaction):
            return
        from .deploy import send_deploy_wizard

        await send_deploy_wizard(interaction, self.bot)


async def send_admin_panel(interaction: discord.Interaction, bot: Any) -> None:
    try:
        ensure_admin(interaction, bot.settings)
    except TitanCloudError as exc:
        if interaction.response.is_done():
            await interaction.followup.send(embed=bot.embeds.error("Admins only", str(exc)), ephemeral=True)
        else:
            await interaction.response.send_message(embed=bot.embeds.error("Admins only", str(exc)), ephemeral=True)
        return
    if not interaction.response.is_done():
        await interaction.response.defer()
    embed, view = await build_admin_panel(bot, interaction.user.id)
    msg = await interaction.followup.send(embed=embed, view=view, ephemeral=True, wait=True)
    view.message = msg
