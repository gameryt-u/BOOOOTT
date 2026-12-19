"""Audit logging to SQLite, Python logging and an optional Discord channel."""

from __future__ import annotations

import logging
from typing import Any

import discord

from .config import Settings
from .constants import COLOR_PRIMARY
from .database import Database
from .embeds import Embeds

log = logging.getLogger(__name__)


class AuditLogger:
    def __init__(self, settings: Settings, db: Database, embeds: Embeds, bot: Any = None) -> None:
        self.settings = settings
        self.db = db
        self.embeds = embeds
        self.bot = bot

    @staticmethod
    def _actor_parts(actor: Any) -> tuple[int | None, str | None, str]:
        if actor is None:
            return None, None, "System"
        if isinstance(actor, int):
            return actor, str(actor), f"<@{actor}>"
        actor_id = getattr(actor, "id", None)
        name = str(actor)
        mention = getattr(actor, "mention", None) or (f"<@{actor_id}>" if actor_id else name)
        return (int(actor_id) if actor_id is not None else None), name, mention

    async def log(
        self,
        action: str,
        actor: Any = None,
        *,
        target: str | None = None,
        details: str | None = None,
        color: int = COLOR_PRIMARY,
        emoji: str = "📌",
        silent: bool = False,
    ) -> None:
        actor_id, actor_name, actor_mention = self._actor_parts(actor)
        try:
            self.db.record_audit(action, actor_id, actor_name, target, details)
        except Exception:
            log.exception("Failed to write audit row for %s", action)
        log.info("AUDIT | %s | actor=%s | target=%s | %s", action, actor_name, target or "-", details or "")
        if silent or not self.settings.log_channel_id or self.bot is None:
            return
        try:
            channel = self.bot.get_channel(self.settings.log_channel_id)
            if channel is None:
                channel = await self.bot.fetch_channel(self.settings.log_channel_id)
            if isinstance(channel, discord.abc.Messageable):
                embed = self.embeds.log_event(
                    action,
                    actor_mention,
                    target=target,
                    details=details,
                    color=color,
                    emoji=emoji,
                )
                await channel.send(embed=embed)
        except Exception:
            log.debug("Unable to deliver audit embed to log channel", exc_info=True)

    async def notify(self, user: Any, embed: discord.Embed) -> bool:
        """Best-effort direct message."""

        if user is None:
            return False
        try:
            await user.send(embed=embed)
            return True
        except (discord.Forbidden, discord.HTTPException, AttributeError):
            return False
        except Exception:
            log.debug("DM delivery failed", exc_info=True)
            return False
