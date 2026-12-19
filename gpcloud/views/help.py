"""Interactive help menu."""

from __future__ import annotations

from typing import Any

import discord

from ..checks import is_admin
from .common import BaseView


def build_help_view(bot: Any, user_id: int, *, admin: bool) -> tuple[discord.Embed, BaseView]:
    settings = bot.settings
    embed = bot.embeds.help_menu("user", is_admin=admin)
    view = BaseView(user_id, timeout=300, allow_admin=False, settings=settings)

    options = [
        discord.SelectOption(label="User Commands", value="user", emoji="👤", description="Everything members can do"),
        discord.SelectOption(label="Operating Systems", value="os", emoji="🐧", description="Supported LXC images"),
        discord.SelectOption(label="Service Plans", value="plans", emoji="📦", description="Preset resource plans"),
        discord.SelectOption(label="Support & Tips", value="support", emoji="🆘", description="Common fixes and tips"),
    ]
    if admin:
        options.insert(
            1,
            discord.SelectOption(
                label="Admin Commands", value="admin", emoji="🛡️", description="Staff-only management tools"
            ),
        )
    select = discord.ui.Select(placeholder="Choose a help category…", options=options, row=0, min_values=1, max_values=1)

    async def _on_select(inter: discord.Interaction) -> None:
        category = select.values[0]
        if category == "admin" and not admin:
            category = "user"
        await inter.response.edit_message(embed=bot.embeds.help_menu(category, is_admin=admin), view=view)

    select.callback = _on_select  # type: ignore[method-assign]
    view.add_item(select)
    return embed, view


async def send_help_menu(interaction: discord.Interaction, bot: Any, *, ephemeral: bool = True) -> None:
    admin = is_admin(interaction, bot.settings)
    embed, view = build_help_view(bot, interaction.user.id, admin=admin)
    if interaction.response.is_done():
        msg = await interaction.followup.send(embed=embed, view=view, ephemeral=ephemeral, wait=True)
    else:
        await interaction.response.send_message(embed=embed, view=view, ephemeral=ephemeral)
        msg = await interaction.original_response()
    view.message = msg
