"""Small helpers shared by slash-command cogs."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import discord
from discord import app_commands

from ..checks import is_admin
from ..errors import TitanCloudError
from ..utils import truncate
from ..views.common import PaginatorView


async def _list_choices(
    bot: Any, interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    admin = is_admin(interaction, bot.settings)
    try:
        instances = bot.db.list_instances(owner_id=None) if admin else bot.db.list_instances_for_user(interaction.user.id)
    except Exception:
        return []
    needle = (current or "").strip().lower()
    choices: list[app_commands.Choice[str]] = []
    for inst in instances:
        label = f"{inst['id']} • {inst.get('display_name') or inst.get('name')}"
        haystack = f"{label} {inst.get('name')} {inst.get('os_key')}".lower()
        if needle and needle not in haystack:
            continue
        choices.append(app_commands.Choice(name=truncate(label, 100), value=str(inst["id"])))
        if len(choices) >= 25:
            break
    return choices


async def instance_id_ac(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    """Module-level autocomplete callback usable in decorators."""

    return await _list_choices(interaction.client, interaction, current)


def instance_autocomplete(bot: Any, *, admin_all: bool = False):
    """Build an autocomplete callback listing instances the caller can access."""

    async def _autocomplete(
        interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        if admin_all and not is_admin(interaction, bot.settings):
            return []
        return await _list_choices(bot, interaction, current)

    return _autocomplete


async def respond_error(
    interaction: discord.Interaction,
    bot: Any,
    title: str,
    message: str,
    *,
    ephemeral: bool = True,
) -> None:
    embed = bot.embeds.error(title, message)
    if interaction.response.is_done():
        try:
            await interaction.followup.send(embed=embed, ephemeral=ephemeral)
        except Exception:
            pass
    else:
        try:
            await interaction.response.send_message(embed=embed, ephemeral=ephemeral)
        except Exception:
            pass


async def respond_titancloud_error(
    interaction: discord.Interaction, bot: Any, exc: TitanCloudError, *, title: str = "Request failed"
) -> None:
    description = str(exc)
    if not description:
        description = "The request could not be completed."
    await respond_error(interaction, bot, title, description)


async def send_paginator(
    interaction: discord.Interaction,
    bot: Any,
    pages: Sequence[discord.Embed],
    *,
    ephemeral: bool = False,
    timeout: float = 300,
    allow_admin: bool = False,
    start_page: int = 0,
) -> None:
    view = PaginatorView(
        interaction.user.id,
        list(pages),
        timeout=timeout,
        settings=bot.settings,
        allow_admin=allow_admin,
    )
    view.index = max(0, min(start_page, len(view.pages) - 1))
    view._refresh()
    if interaction.response.is_done():
        msg = await interaction.followup.send(
            embed=view.pages[view.index], view=view, ephemeral=ephemeral, wait=True
        )
    else:
        await interaction.response.send_message(embed=view.pages[view.index], view=view, ephemeral=ephemeral)
        msg = await interaction.original_response()
    view.message = msg  # type: ignore[assignment]
