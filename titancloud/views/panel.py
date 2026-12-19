"""Personal control panel GUI (/panel)."""

from __future__ import annotations

from typing import Any

import discord

from ..checks import is_admin, is_admin_member
from ..services import effective_limits, get_host_stats, maintenance_enabled
from ..utils import format_mb, truncate
from .common import BaseView
from .manage import build_manage_embed, build_manage_view


async def build_panel(bot: Any, user_id: int, username: str) -> tuple[discord.Embed, BaseView]:
    settings = bot.settings
    instances = bot.db.list_instances(owner_id=user_id)
    used = bot.db.sum_resources(user_id)
    limits = effective_limits(bot.db, settings, user_id)
    embed = bot.embeds.user_panel(
        username,
        instances,
        used,
        limits,
        maintenance=maintenance_enabled(bot.db),
    )
    view = BaseView(user_id, timeout=300, allow_admin=True, settings=settings)

    async def back_to_panel(inter: discord.Interaction) -> None:
        fresh_embed, fresh_view = await build_panel(bot, user_id, username)
        fresh_view.message = inter.message
        if inter.response.is_done():
            if inter.message is not None:
                await inter.message.edit(embed=fresh_embed, view=fresh_view)
        else:
            await inter.response.edit_message(embed=fresh_embed, view=fresh_view)

    if instances:
        options = []
        for inst in instances[:25]:
            st = str(inst.get("status", "unknown"))
            emoji = {"running": "🟢", "stopped": "🔴", "frozen": "🧊", "deploying": "🟡", "error": "⚠️"}.get(st, "⚪")
            options.append(
                discord.SelectOption(
                    label=truncate(f"{inst.get('display_name') or inst.get('name')} • {inst.get('id')}", 100),
                    value=str(inst["id"]),
                    description=truncate(
                        f"{inst.get('os_key')} • {inst.get('cpu')} vCPU / {format_mb(inst.get('ram_mb'))}", 100
                    ),
                    emoji=emoji,
                )
            )
        select = discord.ui.Select(
            placeholder="Select an instance to manage…",
            options=options,
            row=0,
            min_values=1,
            max_values=1,
        )

        async def _open(inter: discord.Interaction) -> None:
            inst = bot.db.get_instance(select.values[0])
            if inst is None:
                await inter.response.send_message("That instance no longer exists.", ephemeral=True)
                return
            manage_embed = await build_manage_embed(bot, inst)
            manage_view = await build_manage_view(
                bot,
                inst,
                author_id=user_id,
                is_admin_view=False,
                back=back_to_panel,
            )
            manage_view.message = inter.message
            await inter.response.edit_message(embed=manage_embed, view=manage_view)

        select.callback = _open  # type: ignore[method-assign]
        view.add_item(select)

    refresh_btn = discord.ui.Button(label="Refresh", emoji="🔃", style=discord.ButtonStyle.secondary, row=1)

    async def _refresh(inter: discord.Interaction) -> None:
        await inter.response.defer()
        fresh_embed, fresh_view = await build_panel(bot, user_id, username)
        fresh_view.message = inter.message
        await inter.edit_original_response(embed=fresh_embed, view=fresh_view)

    refresh_btn.callback = _refresh  # type: ignore[method-assign]
    view.add_item(refresh_btn)

    resources_btn = discord.ui.Button(label="Host Stats", emoji="📊", style=discord.ButtonStyle.secondary, row=1)

    async def _resources(inter: discord.Interaction) -> None:
        await inter.response.defer(ephemeral=True)
        stats = await get_host_stats(settings, bot.db, bot.lxc_version)
        await inter.followup.send(
            embed=bot.embeds.host_resources(stats, bot.db.sum_resources()), ephemeral=True
        )

    resources_btn.callback = _resources  # type: ignore[method-assign]
    view.add_item(resources_btn)

    quota_btn = discord.ui.Button(label="My Quota", emoji="📦", style=discord.ButtonStyle.secondary, row=1)

    async def _quota(inter: discord.Interaction) -> None:
        used_now = bot.db.sum_resources(user_id)
        limits_now = effective_limits(bot.db, settings, user_id)
        await inter.response.send_message(
            embed=bot.embeds.quota_card(username, used_now, limits_now), ephemeral=True
        )

    quota_btn.callback = _quota  # type: ignore[method-assign]
    view.add_item(quota_btn)

    help_btn = discord.ui.Button(label="Help", emoji="❓", style=discord.ButtonStyle.secondary, row=1)

    async def _help(inter: discord.Interaction) -> None:
        from .help import send_help_menu

        await send_help_menu(inter, bot, ephemeral=True)

    help_btn.callback = _help  # type: ignore[method-assign]
    view.add_item(help_btn)

    if await is_admin_user(bot, user_id):
        deploy_btn = discord.ui.Button(label="Deploy", emoji="🚀", style=discord.ButtonStyle.primary, row=1)

        async def _deploy(inter: discord.Interaction) -> None:
            if not is_admin(inter, settings):
                await inter.response.send_message(
                    embed=bot.embeds.error("Admins only", "Only administrators can deploy instances."),
                    ephemeral=True,
                )
                return
            from .deploy import send_deploy_wizard

            await send_deploy_wizard(inter, bot)

        deploy_btn.callback = _deploy  # type: ignore[method-assign]
        view.add_item(deploy_btn)

    return embed, view


async def is_admin_user(bot: Any, user_id: int) -> bool:
    """Check whether a user id belongs to an administrator (uses cached members)."""

    settings = bot.settings
    if int(user_id) in settings.superuser_ids:
        return True
    for guild in getattr(bot, "guilds", []):
        member = guild.get_member(int(user_id))
        if member is not None and is_admin_member(member, settings):
            return True
    return False
