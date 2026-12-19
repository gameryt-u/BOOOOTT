"""Ephemeral tools hub for an instance.

Opened from the manage panel (or `/manage_vps`), it bundles port forwarding,
snapshots, backups, usage history, sharing, cloning and automation controls
into a single set of in-place updating panels.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

import discord

from ..checks import is_admin
from ..errors import TitanCloudError
from ..utils import code_block, discord_timestamp, format_bytes, truncate
from .common import BaseView, ConfirmView

log = logging.getLogger(__name__)

BackCallback = Callable[[discord.Interaction], Awaitable[None]] | None


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------
def _add_back_button(view: BaseView, back: BackCallback, row: int) -> None:
    if back is None:
        return
    button = discord.ui.Button(label="Back", emoji="↩️", style=discord.ButtonStyle.secondary, row=row)

    async def _go_back(interaction: discord.Interaction) -> None:
        await back(interaction)

    button.callback = _go_back  # type: ignore[method-assign]
    view.add_item(button)


async def _show_tools_hub(
    interaction: discord.Interaction,
    bot: Any,
    instance_id: str,
    author_id: int,
    is_admin_view: bool,
) -> None:
    fresh = bot.db.get_instance(instance_id)
    if fresh is None:
        embed = bot.embeds.base(
            "🗑️ Instance no longer exists", "This record has been deleted.", color=0x95A5A6
        )
        if interaction.response.is_done():
            await interaction.edit_original_response(embed=embed, view=None)
        else:
            await interaction.response.edit_message(embed=embed, view=None)
        return
    admin_flag = is_admin(interaction, bot.settings)
    try:
        bot.instances.ensure_access(fresh, interaction.user.id, admin_flag)
    except TitanCloudError as exc:
        embed = bot.embeds.error("Access denied", str(exc))
        if interaction.response.is_done():
            await interaction.edit_original_response(embed=embed, view=None)
        else:
            await interaction.response.edit_message(embed=embed, view=None)
        return
    embed = await build_hub_embed(bot, fresh)
    hub_view = build_tools_view(
        bot, fresh, author_id=author_id, is_admin_view=is_admin_view
    )
    hub_view.message = interaction.message
    if interaction.response.is_done():
        await interaction.edit_original_response(embed=embed, view=hub_view)
    else:
        await interaction.response.edit_message(embed=embed, view=hub_view)


def _hub_back(bot: Any, instance_id: str, author_id: int, is_admin_view: bool) -> BackCallback:
    async def _back(interaction: discord.Interaction) -> None:
        await _show_tools_hub(interaction, bot, instance_id, author_id, is_admin_view)

    return _back


async def build_hub_embed(bot: Any, instance: dict[str, Any]) -> discord.Embed:
    settings = bot.settings
    instance_id = str(instance["id"])
    host = await bot.network.resolve_public_host()
    display = instance.get("display_name") or instance.get("name")
    auto = int(instance.get("auto_restart") or 0) == 1
    hours = int(instance.get("backup_schedule_hours") or 0)
    keep = int(instance.get("backup_keep") or 0) or int(settings.backup_keep)
    forwards = bot.db.count_forwards(instance_id)
    shares = len(bot.db.list_access(instance_id))
    embed = bot.embeds.base(
        f"🛠️ Tools — {display}",
        f"> Instance `{instance_id}` • LXC `{instance.get('name')}` • Host `{host}`\n"
        "> Choose a tool below. Panels open privately and update in place.",
        color=0x6C5CE7,
        footer=f"{settings.brand} • Tools • {instance_id}",
    )
    embed.add_field(
        name="🔌 Port forwards",
        value=f"**{forwards}** active • limit **{settings.max_forwards_per_instance}**",
        inline=True,
    )
    embed.add_field(
        name="♻️ Auto-restart",
        value="✅ enabled" if auto else "❌ disabled",
        inline=True,
    )
    embed.add_field(name="🤝 Shared with", value=f"**{shares}** member(s)", inline=True)
    embed.add_field(
        name="⏰ Backup schedule",
        value=f"Every **{hours}h** • keep **{keep}**" if hours > 0 else "❌ disabled",
        inline=True,
    )
    embed.add_field(
        name="💾 Last backup",
        value=(
            discord_timestamp(instance.get("last_backup_at"), "R")
            if instance.get("last_backup_at")
            else "Never"
        ),
        inline=True,
    )
    embed.add_field(
        name="🧬 Clone",
        value="Create an independent copy with its own credentials",
        inline=True,
    )
    return embed


# ---------------------------------------------------------------------------
# Port forwarding
# ---------------------------------------------------------------------------
class ForwardModal(discord.ui.Modal, title="Add port forward"):
    public_port = discord.ui.TextInput(
        label="Public port (host)", placeholder="e.g. 25565", min_length=4, max_length=5
    )
    private_port = discord.ui.TextInput(
        label="Private port (instance)", placeholder="e.g. 25565", min_length=1, max_length=5
    )
    protocol = discord.ui.TextInput(
        label="Protocol (tcp or udp)", default="tcp", max_length=3, required=False
    )
    label_input = discord.ui.TextInput(
        label="Label (optional)", placeholder="Minecraft server", required=False, max_length=40
    )

    def __init__(self, bot: Any, instance_id: str, back: BackCallback = None) -> None:
        super().__init__()
        self.bot = bot
        self.instance_id = instance_id
        self.back = back

    async def on_submit(self, interaction: discord.Interaction) -> None:
        bot = self.bot
        settings = bot.settings
        try:
            public = int(str(self.public_port.value).strip())
            private = int(str(self.private_port.value).strip())
        except ValueError:
            await interaction.response.send_message(
                embed=bot.embeds.error("Invalid ports", "Both ports must be whole numbers."),
                ephemeral=True,
            )
            return
        protocol = (str(self.protocol.value or "tcp").strip().lower() or "tcp")
        await interaction.response.defer(thinking=False)
        fresh = bot.db.get_instance(self.instance_id)
        if fresh is None:
            await interaction.followup.send(
                embed=bot.embeds.error("Instance not found", "This instance no longer exists."),
                ephemeral=True,
            )
            return
        admin_flag = is_admin(interaction, settings)
        try:
            forward, warnings = await bot.instances.add_forward(
                fresh,
                public,
                private,
                interaction.user,
                label=str(self.label_input.value or "").strip() or None,
                protocol=protocol,
                is_admin=admin_flag,
            )
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Could not add port forward", str(exc)), ephemeral=True
            )
            return
        embed, panel_view = await build_forwards_panel(
            bot, fresh, requester_id=interaction.user.id, is_admin_flag=admin_flag, back=self.back
        )
        try:
            panel_view.message = await interaction.edit_original_response(embed=embed, view=panel_view)  # type: ignore[assignment]
        except Exception:
            log.debug("Could not refresh port forwards panel", exc_info=True)
            panel_view.message = await interaction.followup.send(
                embed=embed, view=panel_view, ephemeral=True, wait=True
            )  # type: ignore[assignment]
        host = await bot.network.resolve_public_host()
        notice = bot.embeds.ok(
            "Port forward added",
            f"> `{host}:{forward.get('public_port')}` → **{fresh.get('display_name') or fresh.get('name')}** "
            f"port `{forward.get('private_port')}/{forward.get('protocol')}`",
        )
        if warnings:
            notice.add_field(
                name="⚠️ Notes", value="\n".join(f"• {w}" for w in warnings[:4]), inline=False
            )
        await interaction.followup.send(embed=notice, ephemeral=True)


async def build_forwards_panel(
    bot: Any,
    instance: dict[str, Any],
    *,
    requester_id: int,
    is_admin_flag: bool,
    back: BackCallback = None,
) -> tuple[discord.Embed, BaseView]:
    settings = bot.settings
    instance_id = str(instance["id"])
    host = await bot.network.resolve_public_host()
    forwards = bot.db.list_forwards(instance_id)
    embed = bot.embeds.forwards_list(
        instance,
        forwards,
        host=host,
        max_forwards=settings.max_forwards_per_instance,
        enabled=settings.enable_port_forwards,
    )
    view = BaseView(requester_id, timeout=600, allow_admin=True, settings=settings)

    select: discord.ui.Select | None = None
    if forwards:
        options = [
            discord.SelectOption(
                label=truncate(
                    f"{str(fwd.get('protocol') or 'tcp').upper()} "
                    f"{fwd.get('public_port')} → {fwd.get('private_port')}",
                    100,
                ),
                value=str(fwd.get("public_port")),
                description=truncate(str(fwd.get("label") or "No label"), 100),
                emoji="🔐" if str(fwd.get("protocol") or "tcp").lower() == "tcp" else "📡",
            )
            for fwd in forwards[:25]
        ]
        select = discord.ui.Select(
            placeholder="Select a port forward…", options=options, row=0, min_values=1, max_values=1
        )
        view.add_item(select)

    at_limit = len(forwards) >= max(0, int(settings.max_forwards_per_instance))
    add_btn = discord.ui.Button(
        label="Add Forward",
        emoji="➕",
        style=discord.ButtonStyle.primary,
        row=1,
        disabled=(not settings.enable_port_forwards) or at_limit,
    )

    async def _add(interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ForwardModal(bot, instance_id, back))

    add_btn.callback = _add  # type: ignore[method-assign]
    view.add_item(add_btn)

    remove_btn = discord.ui.Button(
        label="Remove Selected", emoji="🗑️", style=discord.ButtonStyle.danger, row=1,
        disabled=not forwards,
    )

    async def _remove(interaction: discord.Interaction) -> None:
        if select is None or not select.values:
            await interaction.response.send_message(
                embed=bot.embeds.warn("Nothing selected", "Pick a port forward from the menu first."),
                ephemeral=True,
            )
            return
        try:
            port = int(select.values[0])
        except ValueError:
            await interaction.response.send_message(
                embed=bot.embeds.error("Invalid selection", "Please pick a port forward again."),
                ephemeral=True,
            )
            return
        await interaction.response.defer(thinking=False)
        fresh = bot.db.get_instance(instance_id)
        if fresh is None:
            await interaction.followup.send(
                embed=bot.embeds.error("Instance not found", "This instance no longer exists."),
                ephemeral=True,
            )
            return
        admin_flag = is_admin(interaction, settings)
        try:
            forward, warnings = await bot.instances.remove_forward(
                fresh, port, interaction.user, is_admin=admin_flag
            )
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Could not remove port forward", str(exc)), ephemeral=True
            )
            return
        new_embed, new_view = await build_forwards_panel(
            bot, fresh, requester_id=interaction.user.id, is_admin_flag=admin_flag, back=back
        )
        new_view.message = interaction.message
        await interaction.edit_original_response(embed=new_embed, view=new_view)
        notice = bot.embeds.ok(
            "Port forward removed",
            f"> Public **{port}/{str(forward.get('protocol') or 'tcp').upper()}** is no longer routed "
            f"to instance `{instance_id}`.",
        )
        if warnings:
            notice.add_field(
                name="⚠️ Notes", value="\n".join(f"• {w}" for w in warnings[:4]), inline=False
            )
        await interaction.followup.send(embed=notice, ephemeral=True)

    remove_btn.callback = _remove  # type: ignore[method-assign]
    view.add_item(remove_btn)

    refresh_btn = discord.ui.Button(
        label="Refresh", emoji="🔃", style=discord.ButtonStyle.secondary, row=1
    )

    async def _refresh(interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=False)
        fresh = bot.db.get_instance(instance_id) or instance
        new_embed, new_view = await build_forwards_panel(
            bot,
            fresh,
            requester_id=interaction.user.id,
            is_admin_flag=is_admin(interaction, settings),
            back=back,
        )
        new_view.message = interaction.message
        await interaction.edit_original_response(embed=new_embed, view=new_view)

    refresh_btn.callback = _refresh  # type: ignore[method-assign]
    view.add_item(refresh_btn)
    _add_back_button(view, back, 1)
    return embed, view


# ---------------------------------------------------------------------------
# Snapshots
# ---------------------------------------------------------------------------
class SnapshotModal(discord.ui.Modal, title="Create snapshot"):
    comment = discord.ui.TextInput(
        label="Comment (optional)",
        placeholder="Before upgrading nginx",
        required=False,
        max_length=200,
    )

    def __init__(self, bot: Any, instance_id: str, back: BackCallback = None) -> None:
        super().__init__()
        self.bot = bot
        self.instance_id = instance_id
        self.back = back

    async def on_submit(self, interaction: discord.Interaction) -> None:
        bot = self.bot
        settings = bot.settings
        await interaction.response.defer(thinking=False)
        fresh = bot.db.get_instance(self.instance_id)
        if fresh is None:
            await interaction.followup.send(
                embed=bot.embeds.error("Instance not found", "This instance no longer exists."),
                ephemeral=True,
            )
            return
        admin_flag = is_admin(interaction, settings)
        try:
            snapshot = await bot.instances.create_snapshot(
                fresh,
                interaction.user,
                comment=str(self.comment.value or "").strip() or None,
                is_admin=admin_flag,
            )
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Snapshot failed", str(exc)), ephemeral=True
            )
            return
        embed, panel_view = await build_snapshots_panel(
            bot, fresh, requester_id=interaction.user.id, is_admin_flag=admin_flag, back=self.back
        )
        try:
            panel_view.message = await interaction.edit_original_response(embed=embed, view=panel_view)  # type: ignore[assignment]
        except Exception:
            log.debug("Could not refresh snapshots panel", exc_info=True)
            panel_view.message = await interaction.followup.send(
                embed=embed, view=panel_view, ephemeral=True, wait=True
            )  # type: ignore[assignment]
        notice = bot.embeds.ok(
            "Snapshot created",
            f"> Snapshot `{snapshot.get('name')}` created for "
            f"**{fresh.get('display_name') or fresh.get('name')}** (`{fresh.get('id')}`).",
        )
        await interaction.followup.send(embed=notice, ephemeral=True)


async def build_snapshots_panel(
    bot: Any,
    instance: dict[str, Any],
    *,
    requester_id: int,
    is_admin_flag: bool,
    back: BackCallback = None,
) -> tuple[discord.Embed, BaseView]:
    settings = bot.settings
    instance_id = str(instance["id"])
    display = instance.get("display_name") or instance.get("name")
    load_error: str | None = None
    try:
        snapshots = await bot.instances.snapshots(
            instance, requester_id=requester_id, is_admin=is_admin_flag
        )
    except TitanCloudError as exc:
        snapshots = []
        load_error = str(exc)
    embed = bot.embeds.snapshot_list(instance, snapshots)
    if load_error:
        embed.add_field(
            name="⚠️ Could not list snapshots", value=truncate(load_error, 500), inline=False
        )
    view = BaseView(requester_id, timeout=600, allow_admin=True, settings=settings)

    select: discord.ui.Select | None = None
    if snapshots:
        options = [
            discord.SelectOption(
                label=truncate(str(snap.get("name") or "snapshot"), 100),
                value=str(snap.get("name") or "snapshot"),
                description=truncate(str(snap.get("info") or "No comment"), 100),
                emoji="📸",
            )
            for snap in snapshots[:25]
        ]
        select = discord.ui.Select(
            placeholder="Select a snapshot…", options=options, row=0, min_values=1, max_values=1
        )
        view.add_item(select)

    status = str(instance.get("status") or "unknown")
    create_btn = discord.ui.Button(
        label="Create Snapshot",
        emoji="📸",
        style=discord.ButtonStyle.primary,
        row=1,
        disabled=status != "stopped",
    )

    async def _create(interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(SnapshotModal(bot, instance_id, back))

    create_btn.callback = _create  # type: ignore[method-assign]
    view.add_item(create_btn)

    def _selected(interaction: discord.Interaction) -> str | None:
        if select is None or not select.values:
            return None
        return str(select.values[0])

    restore_btn = discord.ui.Button(
        label="Restore Selected",
        emoji="⏪",
        style=discord.ButtonStyle.danger,
        row=1,
        disabled=not snapshots,
    )

    async def _restore(interaction: discord.Interaction) -> None:
        snap_name = _selected(interaction)
        if not snap_name:
            await interaction.response.send_message(
                embed=bot.embeds.warn("Nothing selected", "Pick a snapshot from the menu first."),
                ephemeral=True,
            )
            return
        confirm = bot.embeds.warn(
            "Confirm snapshot restore",
            f"> Restore **{display}** (`{instance_id}`) to snapshot `{snap_name}`?\n"
            "> The container will be stopped and its current filesystem replaced. "
            "**This cannot be undone.**",
        )
        confirm_view = ConfirmView(
            interaction.user.id,
            confirm_label="Restore snapshot",
            confirm_emoji="📸",
            confirm_style=discord.ButtonStyle.danger,
            timeout=45,
            settings=settings,
            allow_admin=True,
            confirmed_embed=bot.embeds.progress(
                "Restoring snapshot", f"> Rolling back **{display}** to `{snap_name}`…"
            ),
        )
        await interaction.response.send_message(embed=confirm, view=confirm_view, ephemeral=True)
        confirm_view.message = await interaction.original_response()  # type: ignore[assignment]
        await confirm_view.wait()
        if confirm_view.value is not True:
            return
        admin_flag = is_admin(interaction, settings)
        fresh = bot.db.get_instance(instance_id) or instance
        try:
            updated, warnings = await bot.instances.restore_snapshot(
                fresh, snap_name, interaction.user, is_admin=admin_flag
            )
        except TitanCloudError as exc:
            await interaction.edit_original_response(
                embed=bot.embeds.error("Snapshot restore failed", truncate(str(exc), 1000)),
                view=None,
            )
            return
        done = bot.embeds.ok(
            "Snapshot restored",
            f"> **{display}** (`{instance_id}`) was rolled back to `{snap_name}` and is now "
            f"running.",
        )
        done.add_field(name="🌐 IP", value=f"`{updated.get('ip') or '—'}`", inline=True)
        done.add_field(name="🔌 SSH port", value=f"`{updated.get('ssh_port') or '—'}`", inline=True)
        if warnings:
            done.add_field(
                name="⚠️ Notes", value="\n".join(f"• {w}" for w in warnings[:4]), inline=False
            )
        await interaction.edit_original_response(embed=done, view=None)

    restore_btn.callback = _restore  # type: ignore[method-assign]
    view.add_item(restore_btn)

    delete_btn = discord.ui.Button(
        label="Delete Selected",
        emoji="🗑️",
        style=discord.ButtonStyle.secondary,
        row=1,
        disabled=not snapshots,
    )

    async def _delete(interaction: discord.Interaction) -> None:
        snap_name = _selected(interaction)
        if not snap_name:
            await interaction.response.send_message(
                embed=bot.embeds.warn("Nothing selected", "Pick a snapshot from the menu first."),
                ephemeral=True,
            )
            return
        confirm = bot.embeds.warn(
            "Confirm snapshot deletion",
            f"> Permanently delete snapshot `{snap_name}` of **{display}** (`{instance_id}`)?",
        )
        confirm_view = ConfirmView(
            interaction.user.id,
            confirm_label="Delete snapshot",
            confirm_emoji="🗑️",
            timeout=45,
            settings=settings,
            allow_admin=True,
            confirmed_embed=bot.embeds.progress(
                "Deleting snapshot", f"> Removing `{snap_name}`…"
            ),
        )
        await interaction.response.send_message(embed=confirm, view=confirm_view, ephemeral=True)
        confirm_view.message = await interaction.original_response()  # type: ignore[assignment]
        await confirm_view.wait()
        if confirm_view.value is not True:
            return
        admin_flag = is_admin(interaction, settings)
        fresh = bot.db.get_instance(instance_id) or instance
        try:
            removed = await bot.instances.delete_snapshot(
                fresh, snap_name, interaction.user, is_admin=admin_flag
            )
        except TitanCloudError as exc:
            await interaction.edit_original_response(
                embed=bot.embeds.error("Could not delete snapshot", truncate(str(exc), 1000)),
                view=None,
            )
            return
        await interaction.edit_original_response(
            embed=bot.embeds.ok(
                "Snapshot deleted",
                f"> Snapshot `{removed.get('name') or snap_name}` was deleted from **{display}**.",
            ),
            view=None,
        )

    delete_btn.callback = _delete  # type: ignore[method-assign]
    view.add_item(delete_btn)

    refresh_btn = discord.ui.Button(
        label="Refresh", emoji="🔃", style=discord.ButtonStyle.secondary, row=1
    )

    async def _refresh(interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=False)
        fresh = bot.db.get_instance(instance_id) or instance
        new_embed, new_view = await build_snapshots_panel(
            bot,
            fresh,
            requester_id=interaction.user.id,
            is_admin_flag=is_admin(interaction, settings),
            back=back,
        )
        new_view.message = interaction.message
        await interaction.edit_original_response(embed=new_embed, view=new_view)

    refresh_btn.callback = _refresh  # type: ignore[method-assign]
    view.add_item(refresh_btn)
    _add_back_button(view, back, 1)
    return embed, view


# ---------------------------------------------------------------------------
# Backups
# ---------------------------------------------------------------------------
async def build_backups_panel(
    bot: Any,
    instance: dict[str, Any],
    *,
    requester_id: int,
    is_admin_flag: bool,
    back: BackCallback = None,
) -> tuple[discord.Embed, BaseView]:
    settings = bot.settings
    instance_id = str(instance["id"])
    embed = bot.embeds.backup_list(instance, bot.db.list_backups(instance_id))
    hours = int(instance.get("backup_schedule_hours") or 0)
    keep = int(instance.get("backup_keep") or 0) or int(settings.backup_keep)
    if hours > 0:
        schedule_line = f"**Schedule:** every **{hours}h**, keeping **{keep}** archive(s)"
    else:
        schedule_line = "**Schedule:** disabled — configure with `/schedule-backup`"
    last = instance.get("last_backup_at")
    embed.add_field(
        name="⏰ Automation",
        value=f"{schedule_line}\n**Last backup:** {discord_timestamp(last, 'R') if last else 'Never'}",
        inline=False,
    )
    view = BaseView(requester_id, timeout=600, allow_admin=True, settings=settings)
    status = str(instance.get("status") or "unknown")

    create_btn = discord.ui.Button(
        label="Create Backup",
        emoji="💾",
        style=discord.ButtonStyle.primary,
        row=0,
        disabled=status in {"deploying", "deleting"},
    )

    async def _create(interaction: discord.Interaction) -> None:
        remaining = bot.limiter.retry_after(interaction.user.id, "backup", 8)
        if remaining > 0:
            await interaction.response.send_message(
                embed=bot.embeds.warn(
                    "Backup in progress", f"Wait **{remaining:.1f}s** before creating another backup."
                ),
                ephemeral=True,
            )
            return
        bot.limiter.hit(interaction.user.id, "backup")
        await interaction.response.defer(thinking=False)
        fresh = bot.db.get_instance(instance_id)
        if fresh is None:
            await interaction.followup.send(
                embed=bot.embeds.error("Instance not found", "This instance no longer exists."),
                ephemeral=True,
            )
            return
        admin_flag = is_admin(interaction, settings)
        try:
            backup = await bot.instances.backup(fresh, interaction.user, is_admin=admin_flag)
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Backup failed", str(exc)), ephemeral=True
            )
            return
        new_embed, new_view = await build_backups_panel(
            bot, fresh, requester_id=interaction.user.id, is_admin_flag=admin_flag, back=back
        )
        new_view.message = interaction.message
        await interaction.edit_original_response(embed=new_embed, view=new_view)
        notice = bot.embeds.ok(
            "Backup created",
            f"> Backup `{backup['id']}` • **{format_bytes(backup.get('size_bytes', 0))}**\n"
            f"> Restore it with `/restore {instance_id} {backup['id']}`.",
        )
        await interaction.followup.send(embed=notice, ephemeral=True)

    create_btn.callback = _create  # type: ignore[method-assign]
    view.add_item(create_btn)

    refresh_btn = discord.ui.Button(
        label="Refresh", emoji="🔃", style=discord.ButtonStyle.secondary, row=0
    )

    async def _refresh(interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=False)
        fresh = bot.db.get_instance(instance_id) or instance
        new_embed, new_view = await build_backups_panel(
            bot,
            fresh,
            requester_id=interaction.user.id,
            is_admin_flag=is_admin(interaction, settings),
            back=back,
        )
        new_view.message = interaction.message
        await interaction.edit_original_response(embed=new_embed, view=new_view)

    refresh_btn.callback = _refresh  # type: ignore[method-assign]
    view.add_item(refresh_btn)
    _add_back_button(view, back, 0)
    return embed, view


# ---------------------------------------------------------------------------
# Usage history
# ---------------------------------------------------------------------------
async def build_usage_panel(
    bot: Any,
    instance: dict[str, Any],
    *,
    hours: int,
    requester_id: int,
    is_admin_flag: bool,
    back: BackCallback = None,
) -> tuple[discord.Embed, BaseView]:
    settings = bot.settings
    instance_id = str(instance["id"])
    try:
        summary = await bot.instances.usage_history(
            instance, hours=hours, requester_id=requester_id, is_admin=is_admin_flag
        )
        embed = bot.embeds.usage_history(instance, summary)
    except TitanCloudError as exc:
        embed = bot.embeds.error("Usage unavailable", str(exc))
    view = BaseView(requester_id, timeout=600, allow_admin=True, settings=settings)
    for span in (1, 6, 24, 72):
        button = discord.ui.Button(
            label=f"{span}h",
            style=discord.ButtonStyle.primary if span == hours else discord.ButtonStyle.secondary,
            row=0,
        )

        async def _span(
            interaction: discord.Interaction, span: int = span
        ) -> None:
            await interaction.response.defer(thinking=False)
            fresh = bot.db.get_instance(instance_id) or instance
            new_embed, new_view = await build_usage_panel(
                bot,
                fresh,
                hours=span,
                requester_id=interaction.user.id,
                is_admin_flag=is_admin(interaction, settings),
                back=back,
            )
            new_view.message = interaction.message
            await interaction.edit_original_response(embed=new_embed, view=new_view)

        button.callback = _span  # type: ignore[method-assign]
        view.add_item(button)
    _add_back_button(view, back, 0)
    return embed, view


# ---------------------------------------------------------------------------
# Sharing
# ---------------------------------------------------------------------------
async def build_shares_panel(
    bot: Any,
    instance: dict[str, Any],
    *,
    requester_id: int,
    is_admin_flag: bool,
    back: BackCallback = None,
) -> tuple[discord.Embed, BaseView]:
    settings = bot.settings
    instance_id = str(instance["id"])
    display = instance.get("display_name") or instance.get("name")
    shares = bot.db.list_access(instance_id)
    embed = bot.embeds.shares_list(instance, shares)
    can_manage = is_admin_flag or requester_id == int(instance.get("owner_id") or 0)
    view = BaseView(requester_id, timeout=600, allow_admin=True, settings=settings)

    remove_select: discord.ui.Select | None = None
    if shares:
        options = [
            discord.SelectOption(
                label=truncate(
                    f"{row.get('user_name') or 'Member'} • {row.get('user_id')}", 100
                ),
                value=str(row.get("user_id")),
                description="Revoke shared access",
                emoji="👤",
            )
            for row in shares[:25]
        ]
        remove_select = discord.ui.Select(
            placeholder="Select a collaborator…",
            options=options,
            row=0,
            min_values=1,
            max_values=1,
            disabled=not can_manage,
        )
        view.add_item(remove_select)

    add_select = discord.ui.UserSelect(
        placeholder=(
            "Add a member to share with…"
            if can_manage
            else "Only the owner can manage sharing"
        ),
        row=1,
        min_values=1,
        max_values=1,
        disabled=not can_manage,
    )

    async def _add_user(interaction: discord.Interaction) -> None:
        target = add_select.values[0]
        await interaction.response.defer(thinking=False)
        fresh = bot.db.get_instance(instance_id)
        if fresh is None:
            await interaction.followup.send(
                embed=bot.embeds.error("Instance not found", "This instance no longer exists."),
                ephemeral=True,
            )
            return
        admin_flag = is_admin(interaction, settings)
        try:
            await bot.instances.share_add(
                fresh, target, interaction.user, is_admin=admin_flag
            )
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Could not share instance", str(exc)), ephemeral=True
            )
            return
        new_embed, new_view = await build_shares_panel(
            bot, fresh, requester_id=interaction.user.id, is_admin_flag=admin_flag, back=back
        )
        new_view.message = interaction.message
        await interaction.edit_original_response(embed=new_embed, view=new_view)
        await interaction.followup.send(
            embed=bot.embeds.ok(
                "Access granted",
                f"> <@{target.id}> can now view and manage **{display}** (`{instance_id}`).",
            ),
            ephemeral=True,
        )

    add_select.callback = _add_user  # type: ignore[method-assign]
    view.add_item(add_select)

    remove_btn = discord.ui.Button(
        label="Remove Selected",
        emoji="🚫",
        style=discord.ButtonStyle.danger,
        row=2,
        disabled=(not shares) or (not can_manage),
    )

    async def _remove_user(interaction: discord.Interaction) -> None:
        if remove_select is None or not remove_select.values:
            await interaction.response.send_message(
                embed=bot.embeds.warn("Nothing selected", "Pick a collaborator from the menu first."),
                ephemeral=True,
            )
            return
        try:
            target_id = int(remove_select.values[0])
        except ValueError:
            await interaction.response.send_message(
                embed=bot.embeds.error("Invalid selection", "Please pick a collaborator again."),
                ephemeral=True,
            )
            return
        await interaction.response.defer(thinking=False)
        fresh = bot.db.get_instance(instance_id)
        if fresh is None:
            await interaction.followup.send(
                embed=bot.embeds.error("Instance not found", "This instance no longer exists."),
                ephemeral=True,
            )
            return
        admin_flag = is_admin(interaction, settings)
        try:
            await bot.instances.share_remove(
                fresh, discord.Object(id=target_id), interaction.user, is_admin=admin_flag
            )
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Could not revoke access", str(exc)), ephemeral=True
            )
            return
        new_embed, new_view = await build_shares_panel(
            bot, fresh, requester_id=interaction.user.id, is_admin_flag=admin_flag, back=back
        )
        new_view.message = interaction.message
        await interaction.edit_original_response(embed=new_embed, view=new_view)
        await interaction.followup.send(
            embed=bot.embeds.ok(
                "Access revoked",
                f"> <@{target_id}> can no longer access **{display}** (`{instance_id}`).",
            ),
            ephemeral=True,
        )

    remove_btn.callback = _remove_user  # type: ignore[method-assign]
    view.add_item(remove_btn)
    _add_back_button(view, back, 2)
    return embed, view


# ---------------------------------------------------------------------------
# Modals: clone + schedule
# ---------------------------------------------------------------------------
class CloneModal(discord.ui.Modal, title="Clone instance"):
    name_input = discord.ui.TextInput(
        label="New server name (optional)",
        placeholder="e.g. web-2",
        required=False,
        min_length=2,
        max_length=24,
    )

    def __init__(self, bot: Any, instance_id: str) -> None:
        super().__init__()
        self.bot = bot
        self.instance_id = instance_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        bot = self.bot
        settings = bot.settings
        await interaction.response.defer(thinking=True, ephemeral=True)
        fresh = bot.db.get_instance(self.instance_id)
        if fresh is None:
            await interaction.edit_original_response(
                embed=bot.embeds.error("Instance not found", "This instance no longer exists.")
            )
            return
        admin_flag = is_admin(interaction, settings)
        try:
            bot.instances.ensure_owner(fresh, interaction.user.id, admin_flag)
        except TitanCloudError as exc:
            await interaction.edit_original_response(
                embed=bot.embeds.error("Owner only", str(exc))
            )
            return
        display = fresh.get("display_name") or fresh.get("name")
        await interaction.edit_original_response(
            embed=bot.embeds.progress(
                "Cloning instance",
                f"> Copying **{display}** (`{fresh.get('id')}`) into a new container. "
                "The source is briefly stopped while its filesystem is copied.",
            )
        )
        try:
            updated, ssh_command, password, warnings = await bot.deployer.clone(
                fresh,
                str(self.name_input.value or "").strip() or None,
                interaction.user,
                is_admin=admin_flag,
            )
        except TitanCloudError as exc:
            await interaction.edit_original_response(
                embed=bot.embeds.error("Clone failed", truncate(str(exc), 1500))
            )
            return
        except Exception as exc:
            log.exception("Clone failed")
            await interaction.edit_original_response(
                embed=bot.embeds.error("Clone failed", truncate(str(exc), 1500))
            )
            return
        embed = bot.embeds.ok(
            "Clone complete",
            f"> **{updated.get('display_name') or updated.get('name')}** (`{updated.get('id')}`) "
            f"was cloned from `{fresh.get('id')}` and is now running.",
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


class ScheduleModal(discord.ui.Modal, title="Backup schedule"):
    hours_input = discord.ui.TextInput(
        label="Interval in hours (0 disables)", placeholder="24", max_length=3
    )
    keep_input = discord.ui.TextInput(
        label="Archives to keep (1–50)", placeholder="7", max_length=2, required=False
    )

    def __init__(
        self,
        bot: Any,
        instance_id: str,
        *,
        author_id: int,
        is_admin_view: bool,
    ) -> None:
        super().__init__()
        self.bot = bot
        self.instance_id = instance_id
        self.author_id = author_id
        self.is_admin_view = is_admin_view
        instance = bot.db.get_instance(instance_id)
        if instance is not None:
            current_hours = int(instance.get("backup_schedule_hours") or 0)
            current_keep = int(instance.get("backup_keep") or 0) or int(bot.settings.backup_keep)
            self.hours_input.default = str(current_hours)
            self.keep_input.default = str(current_keep)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        bot = self.bot
        settings = bot.settings
        await interaction.response.defer(thinking=False)
        fresh = bot.db.get_instance(self.instance_id)
        if fresh is None:
            await interaction.followup.send(
                embed=bot.embeds.error("Instance not found", "This instance no longer exists."),
                ephemeral=True,
            )
            return
        try:
            hours = int(str(self.hours_input.value).strip())
            keep_raw = str(self.keep_input.value or "").strip()
            keep = (
                int(keep_raw)
                if keep_raw
                else (int(fresh.get("backup_keep") or 0) or int(settings.backup_keep))
            )
        except ValueError:
            await interaction.followup.send(
                embed=bot.embeds.error("Invalid values", "Enter whole numbers for both fields."),
                ephemeral=True,
            )
            return
        admin_flag = is_admin(interaction, settings)
        try:
            updated = await bot.instances.set_backup_schedule(
                fresh, hours, keep, interaction.user, is_admin=admin_flag
            )
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Could not update schedule", str(exc)), ephemeral=True
            )
            return
        hub_embed = await build_hub_embed(bot, updated)
        hub_view = build_tools_view(
            bot,
            updated,
            author_id=self.author_id,
            is_admin_view=self.is_admin_view,
        )
        try:
            hub_view.message = await interaction.edit_original_response(embed=hub_embed, view=hub_view)  # type: ignore[assignment]
        except Exception:
            log.debug("Could not refresh tools hub after schedule update", exc_info=True)
            hub_view.message = await interaction.followup.send(
                embed=hub_embed, view=hub_view, ephemeral=True, wait=True
            )  # type: ignore[assignment]
        if hours > 0:
            detail = f"automatic backups every **{hours}h**, keeping **{keep}** archive(s)."
        else:
            detail = "automatic backups are now **disabled**."
        await interaction.followup.send(
            embed=bot.embeds.ok(
                "Backup schedule updated",
                f"> **{updated.get('display_name') or updated.get('name')}**: {detail}",
            ),
            ephemeral=True,
        )


# ---------------------------------------------------------------------------
# Hub view
# ---------------------------------------------------------------------------
def build_tools_view(
    bot: Any,
    instance: dict[str, Any],
    *,
    author_id: int,
    is_admin_view: bool = False,
) -> BaseView:
    settings = bot.settings
    instance_id = str(instance["id"])
    view = BaseView(author_id, timeout=600, allow_admin=True, settings=settings)
    back = _hub_back(bot, instance_id, author_id, is_admin_view)

    async def _open(
        interaction: discord.Interaction,
        factory: Callable[
            [dict[str, Any], int, bool],
            Awaitable[tuple[discord.Embed, BaseView]],
        ],
    ) -> None:
        fresh = bot.db.get_instance(instance_id)
        if fresh is None:
            await interaction.response.send_message(
                embed=bot.embeds.error("Instance not found", "This instance no longer exists."),
                ephemeral=True,
            )
            return
        await interaction.response.defer(thinking=False)
        admin_flag = is_admin(interaction, settings)
        try:
            bot.instances.ensure_access(fresh, interaction.user.id, admin_flag)
            embed, panel_view = await factory(fresh, interaction.user.id, admin_flag)
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Tool unavailable", str(exc)), ephemeral=True
            )
            return
        panel_view.message = interaction.message
        await interaction.edit_original_response(embed=embed, view=panel_view)

    ports_btn = discord.ui.Button(
        label="Port Forwards", emoji="🔌", style=discord.ButtonStyle.primary, row=0
    )

    async def _ports(interaction: discord.Interaction) -> None:
        await _open(
            interaction,
            lambda fresh, uid, adm: build_forwards_panel(
                bot, fresh, requester_id=uid, is_admin_flag=adm, back=back
            ),
        )

    ports_btn.callback = _ports  # type: ignore[method-assign]
    view.add_item(ports_btn)

    snapshots_btn = discord.ui.Button(
        label="Snapshots", emoji="📸", style=discord.ButtonStyle.primary, row=0
    )

    async def _snapshots(interaction: discord.Interaction) -> None:
        await _open(
            interaction,
            lambda fresh, uid, adm: build_snapshots_panel(
                bot, fresh, requester_id=uid, is_admin_flag=adm, back=back
            ),
        )

    snapshots_btn.callback = _snapshots  # type: ignore[method-assign]
    view.add_item(snapshots_btn)

    backups_btn = discord.ui.Button(
        label="Backups", emoji="🗂️", style=discord.ButtonStyle.primary, row=0
    )

    async def _backups(interaction: discord.Interaction) -> None:
        await _open(
            interaction,
            lambda fresh, uid, adm: build_backups_panel(
                bot, fresh, requester_id=uid, is_admin_flag=adm, back=back
            ),
        )

    backups_btn.callback = _backups  # type: ignore[method-assign]
    view.add_item(backups_btn)

    usage_btn = discord.ui.Button(
        label="Usage History", emoji="🕘", style=discord.ButtonStyle.primary, row=0
    )

    async def _usage(interaction: discord.Interaction) -> None:
        await _open(
            interaction,
            lambda fresh, uid, adm: build_usage_panel(
                bot, fresh, hours=24, requester_id=uid, is_admin_flag=adm, back=back
            ),
        )

    usage_btn.callback = _usage  # type: ignore[method-assign]
    view.add_item(usage_btn)

    auto_enabled = int(instance.get("auto_restart") or 0) == 1
    auto_btn = discord.ui.Button(
        label=f"Auto-Restart: {'ON' if auto_enabled else 'OFF'}",
        emoji="♻️",
        style=discord.ButtonStyle.success if auto_enabled else discord.ButtonStyle.secondary,
        row=1,
    )

    async def _toggle_auto(interaction: discord.Interaction) -> None:
        remaining = bot.limiter.retry_after(interaction.user.id, "power", 2.0)
        if remaining > 0:
            await interaction.response.send_message(
                embed=bot.embeds.warn("Slow down", f"Try again in **{remaining:.1f}s**."),
                ephemeral=True,
            )
            return
        bot.limiter.hit(interaction.user.id, "power")
        await interaction.response.defer(thinking=False)
        fresh = bot.db.get_instance(instance_id)
        if fresh is None:
            await interaction.followup.send(
                embed=bot.embeds.error("Instance not found", "This instance no longer exists."),
                ephemeral=True,
            )
            return
        admin_flag = is_admin(interaction, settings)
        enable = int(fresh.get("auto_restart") or 0) != 1
        try:
            updated = await bot.instances.set_auto_restart(
                fresh, enable, interaction.user, is_admin=admin_flag
            )
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Could not update auto-restart", str(exc)), ephemeral=True
            )
            return
        hub_embed = await build_hub_embed(bot, updated)
        hub_view = build_tools_view(
            bot, updated, author_id=author_id, is_admin_view=is_admin_view
        )
        hub_view.message = interaction.message
        await interaction.edit_original_response(embed=hub_embed, view=hub_view)
        if enable:
            detail = (
                "will be restarted automatically by the watchdog if its container stops "
                "unexpectedly. A manual `/stop` or `/kill` disables this."
            )
        else:
            detail = "will no longer be restarted automatically after a crash."
        await interaction.followup.send(
            embed=bot.embeds.ok(
                "Auto-restart enabled" if enable else "Auto-restart disabled",
                f"> **{updated.get('display_name') or updated.get('name')}** {detail}",
            ),
            ephemeral=True,
        )

    auto_btn.callback = _toggle_auto  # type: ignore[method-assign]
    view.add_item(auto_btn)

    clone_btn = discord.ui.Button(
        label="Clone", emoji="🧬", style=discord.ButtonStyle.secondary, row=1
    )

    async def _clone(interaction: discord.Interaction) -> None:
        fresh = bot.db.get_instance(instance_id)
        if fresh is None:
            await interaction.response.send_message(
                embed=bot.embeds.error("Instance not found", "This instance no longer exists."),
                ephemeral=True,
            )
            return
        try:
            bot.instances.ensure_owner(fresh, interaction.user.id, is_admin(interaction, settings))
        except TitanCloudError as exc:
            await interaction.response.send_message(
                embed=bot.embeds.error("Owner only", str(exc)), ephemeral=True
            )
            return
        await interaction.response.send_modal(CloneModal(bot, instance_id))

    clone_btn.callback = _clone  # type: ignore[method-assign]
    view.add_item(clone_btn)

    share_btn = discord.ui.Button(
        label="Share", emoji="🤝", style=discord.ButtonStyle.secondary, row=1
    )

    async def _share(interaction: discord.Interaction) -> None:
        await _open(
            interaction,
            lambda fresh, uid, adm: build_shares_panel(
                bot, fresh, requester_id=uid, is_admin_flag=adm, back=back
            ),
        )

    share_btn.callback = _share  # type: ignore[method-assign]
    view.add_item(share_btn)

    schedule_btn = discord.ui.Button(
        label="Backup Schedule", emoji="⏰", style=discord.ButtonStyle.secondary, row=1
    )

    async def _schedule(interaction: discord.Interaction) -> None:
        fresh = bot.db.get_instance(instance_id)
        if fresh is None:
            await interaction.response.send_message(
                embed=bot.embeds.error("Instance not found", "This instance no longer exists."),
                ephemeral=True,
            )
            return
        try:
            bot.instances.ensure_owner(fresh, interaction.user.id, is_admin(interaction, settings))
        except TitanCloudError as exc:
            await interaction.response.send_message(
                embed=bot.embeds.error("Owner only", str(exc)), ephemeral=True
            )
            return
        await interaction.response.send_modal(
            ScheduleModal(
                bot, instance_id, author_id=author_id, is_admin_view=is_admin_view
            )
        )

    schedule_btn.callback = _schedule  # type: ignore[method-assign]
    view.add_item(schedule_btn)

    return view
