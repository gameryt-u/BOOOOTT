"""Permission checks, quotas and simple per-user rate limiting."""

from __future__ import annotations

import time
from typing import Any

import discord

from .config import Settings
from .database import Database
from .errors import AdminOnly, BlockedError, SuperuserOnly


def is_superuser(user_id: int, settings: Settings) -> bool:
    return int(user_id) in settings.superuser_ids


def is_admin_member(member: Any, settings: Settings) -> bool:
    if member is None:
        return False
    if is_superuser(getattr(member, "id", 0), settings):
        return True
    guild_permissions = getattr(member, "guild_permissions", None)
    if guild_permissions is not None and getattr(guild_permissions, "administrator", False):
        return True
    roles = getattr(member, "roles", None) or []
    admin_roles = set(settings.admin_role_ids)
    return any(getattr(role, "id", None) in admin_roles for role in roles)


def is_admin(interaction: discord.Interaction, settings: Settings) -> bool:
    return is_admin_member(interaction.user, settings)


def ensure_admin(interaction: discord.Interaction, settings: Settings) -> None:
    if not is_admin(interaction, settings):
        raise AdminOnly("This command is restricted to administrators.")


def ensure_superuser(interaction: discord.Interaction, settings: Settings) -> None:
    if not is_superuser(interaction.user.id, settings):
        raise SuperuserOnly("This command is restricted to bot superusers.")


def ensure_not_blocked(db: Database, user_id: int) -> None:
    row = db.get_user(int(user_id))
    if row and int(row.get("banned") or 0) == 1:
        raise BlockedError("This user is blocked from using Titancloud instances.")


class RateLimiter:
    """In-memory cooldown helper for rapid button presses."""

    def __init__(self) -> None:
        self._hits: dict[tuple[int, str], float] = {}

    def retry_after(self, user_id: int, action: str, seconds: float) -> float:
        now = time.monotonic()
        key = (int(user_id), action)
        last = self._hits.get(key)
        if last is not None and now - last < seconds:
            return seconds - (now - last)
        return 0.0

    def hit(self, user_id: int, action: str) -> None:
        self._hits[(int(user_id), action)] = time.monotonic()

    def check(self, user_id: int, action: str, seconds: float) -> float:
        """Return remaining cooldown, recording the hit when allowed."""

        remaining = self.retry_after(user_id, action, seconds)
        if remaining > 0:
            return remaining
        self.hit(user_id, action)
        return 0.0
