"""Shared interactive components: base view, confirmation and pagination."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import discord

from ..checks import is_admin
from ..config import Settings
from ..constants import COLOR_ERROR, COLOR_NEUTRAL, COLOR_PRIMARY, COLOR_SUCCESS


def disable_items(view: discord.ui.View) -> None:
    for item in view.children:
        if hasattr(item, "disabled"):
            item.disabled = True  # type: ignore[attr-defined]


def _simple_embed(title: str, description: str, color: int) -> discord.Embed:
    return discord.Embed(title=title, description=description, color=color)


class BaseView(discord.ui.View):
    def __init__(
        self,
        author_id: int,
        *,
        timeout: float | None = 180,
        allow_admin: bool = False,
        settings: Settings | None = None,
    ) -> None:
        super().__init__(timeout=timeout)
        self.author_id = int(author_id)
        self.allow_admin = allow_admin
        self.settings = settings
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.author_id:
            return True
        if self.allow_admin and self.settings and is_admin(interaction, self.settings):
            return True
        if interaction.response.is_done():
            try:
                await interaction.followup.send(
                    embed=_simple_embed(
                        "🚫 Not your panel",
                        "This panel belongs to someone else. Open your own with `/panel`.",
                        COLOR_ERROR,
                    ),
                    ephemeral=True,
                )
            except Exception:
                pass
            return False
        await interaction.response.send_message(
            embed=_simple_embed(
                "🚫 Not your panel",
                "This panel belongs to someone else. Open your own with `/panel`.",
                COLOR_ERROR,
            ),
            ephemeral=True,
        )
        return False

    async def on_timeout(self) -> None:
        disable_items(self)
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass


class ConfirmView(BaseView):
    """Two-button confirmation view.

    After ``await view.wait()`` inspect ``view.value``: ``True`` confirmed,
    ``False`` cancelled, ``None`` timed out.
    """

    def __init__(
        self,
        author_id: int,
        *,
        confirm_label: str = "Confirm",
        confirm_emoji: str = "✅",
        cancel_label: str = "Cancel",
        confirm_style: discord.ButtonStyle = discord.ButtonStyle.danger,
        timeout: float = 45,
        settings: Settings | None = None,
        allow_admin: bool = False,
        cancel_embed: discord.Embed | None = None,
        confirmed_embed: discord.Embed | None = None,
    ) -> None:
        super().__init__(author_id, timeout=timeout, allow_admin=allow_admin, settings=settings)
        self.value: bool | None = None
        self.cancel_embed = cancel_embed
        self.confirmed_embed = confirmed_embed

        confirm = discord.ui.Button(
            label=confirm_label, emoji=confirm_emoji, style=confirm_style, row=0
        )
        cancel = discord.ui.Button(
            label=cancel_label, emoji="✖️", style=discord.ButtonStyle.secondary, row=0
        )
        confirm.callback = self._confirm  # type: ignore[method-assign]
        cancel.callback = self._cancel  # type: ignore[method-assign]
        self.add_item(confirm)
        self.add_item(cancel)

    async def _confirm(self, interaction: discord.Interaction) -> None:
        self.value = True
        disable_items(self)
        embed = self.confirmed_embed or _simple_embed(
            "✅ Confirmed", "Working on it…", COLOR_SUCCESS
        )
        await interaction.response.edit_message(embed=embed, view=self)
        self.stop()

    async def _cancel(self, interaction: discord.Interaction) -> None:
        self.value = False
        disable_items(self)
        embed = self.cancel_embed or _simple_embed(
            "✖️ Cancelled", "No changes were made.", COLOR_NEUTRAL
        )
        await interaction.response.edit_message(embed=embed, view=self)
        self.stop()


class PaginatorView(BaseView):
    """Button paginator over a fixed list of embeds."""

    def __init__(
        self,
        author_id: int,
        pages: Sequence[discord.Embed],
        *,
        timeout: float = 240,
        settings: Settings | None = None,
        allow_admin: bool = True,
        extra_items: Sequence[discord.ui.Item[Any]] | None = None,
    ) -> None:
        super().__init__(author_id, timeout=timeout, allow_admin=allow_admin, settings=settings)
        self.pages = list(pages) or [_simple_embed("Empty", "Nothing to show.", COLOR_PRIMARY)]
        self.index = 0

        self.first_btn = discord.ui.Button(label="« First", style=discord.ButtonStyle.secondary, row=1)
        self.prev_btn = discord.ui.Button(label="‹ Prev", style=discord.ButtonStyle.primary, row=1)
        self.page_btn = discord.ui.Button(label="1/1", style=discord.ButtonStyle.secondary, row=1, disabled=True)
        self.next_btn = discord.ui.Button(label="Next ›", style=discord.ButtonStyle.primary, row=1)
        self.last_btn = discord.ui.Button(label="Last »", style=discord.ButtonStyle.secondary, row=1)

        self.first_btn.callback = self._first  # type: ignore[method-assign]
        self.prev_btn.callback = self._prev  # type: ignore[method-assign]
        self.next_btn.callback = self._next  # type: ignore[method-assign]
        self.last_btn.callback = self._last  # type: ignore[method-assign]

        self.add_item(self.first_btn)
        self.add_item(self.prev_btn)
        self.add_item(self.page_btn)
        self.add_item(self.next_btn)
        self.add_item(self.last_btn)
        if extra_items:
            for item in extra_items:
                self.add_item(item)
        self._refresh()

    def _refresh(self) -> None:
        total = len(self.pages)
        self.index = max(0, min(self.index, total - 1))
        self.page_btn.label = f"Page {self.index + 1}/{total}"
        self.first_btn.disabled = self.index == 0
        self.prev_btn.disabled = self.index == 0
        self.next_btn.disabled = self.index >= total - 1
        self.last_btn.disabled = self.index >= total - 1
        if total <= 1:
            self.first_btn.disabled = True
            self.prev_btn.disabled = True
            self.next_btn.disabled = True
            self.last_btn.disabled = True

    async def _show(self, interaction: discord.Interaction) -> None:
        self._refresh()
        await interaction.response.edit_message(embed=self.pages[self.index], view=self)

    async def _first(self, interaction: discord.Interaction) -> None:
        self.index = 0
        await self._show(interaction)

    async def _prev(self, interaction: discord.Interaction) -> None:
        self.index = max(0, self.index - 1)
        await self._show(interaction)

    async def _next(self, interaction: discord.Interaction) -> None:
        self.index = min(len(self.pages) - 1, self.index + 1)
        await self._show(interaction)

    async def _last(self, interaction: discord.Interaction) -> None:
        self.index = len(self.pages) - 1
        await self._show(interaction)


class SelectView(BaseView):
    """Single-select menu that calls a callback with the chosen value."""

    def __init__(
        self,
        author_id: int,
        options: Sequence[discord.SelectOption],
        callback: Any,
        *,
        placeholder: str = "Choose an option…",
        timeout: float = 180,
        settings: Settings | None = None,
        allow_admin: bool = False,
        row: int = 0,
    ) -> None:
        super().__init__(author_id, timeout=timeout, allow_admin=allow_admin, settings=settings)
        self._callback = callback
        select = discord.ui.Select(placeholder=placeholder, options=list(options), min_values=1, max_values=1, row=row)
        select.callback = self._on_select  # type: ignore[method-assign]
        self.select = select
        self.add_item(select)

    async def _on_select(self, interaction: discord.Interaction) -> None:
        await self._callback(interaction, self.select.values[0])
