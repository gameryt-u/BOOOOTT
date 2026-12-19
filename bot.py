#!/usr/bin/env python3
"""Titancloud — privileged LXC VPS control plane for Discord."""

from __future__ import annotations

import asyncio
import logging
import logging.handlers
import sys
import time
import traceback
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from titancloud.audit import AuditLogger
from titancloud.checks import RateLimiter
from titancloud.config import Settings, load_settings
from titancloud.constants import COLOR_ERROR, VERSION
from titancloud.database import Database
from titancloud.embeds import Embeds
from titancloud.errors import (
    AdminOnly,
    AmbiguousInstance,
    BlockedError,
    DeployError,
    FeatureDisabled,
    MaintenanceError,
    NotFoundError,
    OwnerOnly,
    QuotaError,
    SuperuserOnly,
    TitanCloudError,
    ValidationError,
)
from titancloud.lxc import LXCManager
from titancloud.network import NetworkManager
from titancloud.services import DeployService, InstanceService
from titancloud.utils import truncate, utcnow

log = logging.getLogger("titancloud")

COG_EXTENSIONS = (
    "titancloud.cogs.general",
    "titancloud.cogs.user",
    "titancloud.cogs.admin",
    "titancloud.cogs.tasks",
)

ERROR_TITLES: dict[type[TitanCloudError], str] = {
    AdminOnly: "Admins only",
    SuperuserOnly: "Superusers only",
    OwnerOnly: "Not your instance",
    NotFoundError: "Not found",
    AmbiguousInstance: "Multiple matches",
    MaintenanceError: "Maintenance mode",
    BlockedError: "Access blocked",
    QuotaError: "Quota exceeded",
    ValidationError: "Invalid request",
    FeatureDisabled: "Feature disabled",
    DeployError: "Deployment failed",
}


def setup_logging(settings: Settings) -> None:
    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )
    root = logging.getLogger()
    root.setLevel(level)
    for handler in list(root.handlers):
        root.removeHandler(handler)
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(formatter)
    root.addHandler(console)
    try:
        settings.log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            settings.log_dir / "titancloud.log", maxBytes=5 * 1024 * 1024, backupCount=4, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    except OSError as exc:
        log.warning("Could not open log file in %s: %s", settings.log_dir, exc)
    logging.getLogger("discord").setLevel(logging.WARNING)
    logging.getLogger("discord.http").setLevel(logging.WARNING)
    logging.getLogger("discord.gateway").setLevel(logging.WARNING)


class TitanCloudBot(commands.Bot):
    def __init__(self, settings: Settings) -> None:
        intents = discord.Intents.default()
        intents.members = True  # needed for role-based admin checks and DM delivery
        intents.message_content = False
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            help_command=None,
            allowed_mentions=discord.AllowedMentions(everyone=False, users=True, roles=False, replied_user=False),
            activity=discord.Activity(
                type=discord.ActivityType.watching, name=f"{settings.brand} • /help"
            ),
            status=discord.Status.online,
        )
        self.settings = settings
        self.started_at = utcnow()
        self._started_monotonic = time.monotonic()
        self.lxc_version = "unknown"
        self._ready_logged = False

        self.db: Database | None = None  # type: ignore[assignment]
        self.embeds: Embeds | None = None  # type: ignore[assignment]
        self.audit: AuditLogger | None = None  # type: ignore[assignment]
        self.network: NetworkManager | None = None  # type: ignore[assignment]
        self.lxc: LXCManager | None = None  # type: ignore[assignment]
        self.limiter: RateLimiter | None = None  # type: ignore[assignment]
        self.deployer: DeployService | None = None  # type: ignore[assignment]
        self.instances: InstanceService | None = None  # type: ignore[assignment]

    # ------------------------------------------------------------------
    # Basic helpers
    # ------------------------------------------------------------------
    def uptime_seconds(self) -> float:
        return max(0.0, time.monotonic() - self._started_monotonic)

    @property
    def brand(self) -> str:
        return self.settings.brand

    # ------------------------------------------------------------------
    # Startup
    # ------------------------------------------------------------------
    async def setup_hook(self) -> None:
        settings = self.settings
        self.db = Database(settings.db_path)
        self.embeds = Embeds(settings)
        self.audit = AuditLogger(settings, self.db, self.embeds, self)
        self.network = NetworkManager(settings)
        self.lxc = LXCManager(settings)
        self.limiter = RateLimiter()
        self.deployer = DeployService(
            settings, self.db, self.lxc, self.network, self.embeds, self.audit
        )
        self.instances = InstanceService(
            settings, self.db, self.lxc, self.network, self.embeds, self.audit, self.limiter
        )
        self.instances.deployer = self.deployer

        self.tree.on_error = self._on_app_command_error  # type: ignore[method-assign]

        # Discover host environment before loading cogs.
        try:
            self.lxc_version = await self.lxc.version()
            if not await self.lxc.is_installed():
                log.warning(
                    "LXC tooling was not found on this host. Deployments will fail until install.sh has been run."
                )
            else:
                log.info("LXC runtime detected: %s", self.lxc_version)
        except Exception:
            log.exception("Failed to query LXC version")

        try:
            host = await self.network.resolve_public_host()
            log.info("Public host: %s", host)
            if host == "YOUR_SERVER_IP":
                log.warning("PUBLIC_HOST is not configured and could not be auto-detected.")
        except Exception:
            log.exception("Failed to resolve public host")

        for extension in COG_EXTENSIONS:
            try:
                await self.load_extension(extension)
                log.info("Loaded extension %s", extension)
            except Exception:
                log.exception("Failed to load extension %s", extension)

        await self._sync_tree()

    async def _sync_tree(self) -> None:
        try:
            if self.settings.guild_id:
                guild = discord.Object(id=self.settings.guild_id)
                synced = await self.tree.sync(guild=guild)
                log.info("Synced %d slash command(s) to guild %s", len(synced), self.settings.guild_id)
            else:
                synced = await self.tree.sync()
                log.info("Synced %d slash command(s) globally", len(synced))
        except Exception:
            log.exception("Slash command sync failed — existing commands may be stale")

    async def on_ready(self) -> None:
        if self.embeds is not None and self.user is not None:
            self.embeds.set_bot_user(self.user)
        if self._ready_logged:
            return
        self._ready_logged = True
        log.info(
            "Logged in as %s (%s) • %d guild(s) • %s v%s",
            self.user,
            getattr(self.user, "id", "?"),
            len(self.guilds),
            self.settings.brand,
            VERSION,
        )
        if self.audit is not None:
            try:
                await self.audit.log(
                    "Bot online",
                    self.user,
                    details=f"Version {VERSION} • LXC {self.lxc_version} • host `{self.settings.public_host or 'unknown'}`",
                    emoji="🟢",
                )
            except Exception:
                log.debug("Startup audit log failed", exc_info=True)

    async def close(self) -> None:
        log.info("Shutting down %s…", self.settings.brand)
        try:
            await super().close()
        finally:
            if getattr(self, "db", None) is not None:
                try:
                    self.db.close()
                except Exception:
                    log.debug("Database close failed", exc_info=True)

    # ------------------------------------------------------------------
    # Global slash-command error handler
    # ------------------------------------------------------------------
    async def _send_error(
        self, interaction: discord.Interaction, embed: discord.Embed
    ) -> None:
        try:
            if interaction.response.is_done():
                await interaction.followup.send(embed=embed, ephemeral=True)
            else:
                await interaction.response.send_message(embed=embed, ephemeral=True)
        except discord.HTTPException:
            log.debug("Could not deliver error embed", exc_info=True)
        except Exception:
            log.debug("Unexpected failure delivering error embed", exc_info=True)

    async def _on_app_command_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        embeds = self.embeds
        if embeds is None:
            log.error("Command error before initialisation: %s", error)
            return
        original: Any = getattr(error, "original", error)

        if isinstance(error, app_commands.CommandOnCooldown):
            embed = embeds.warn(
                "Slow down",
                f"> Try that command again in **{error.retry_after:.1f}s**.",
            )
            await self._send_error(interaction, embed)
            return
        if isinstance(error, app_commands.MissingPermissions):
            missing = ", ".join(f"`{perm}`" for perm in error.missing_permissions) or "unknown"
            await self._send_error(
                interaction, embeds.error("Missing permissions", f"> Required: {missing}")
            )
            return
        if isinstance(error, app_commands.CheckFailure):
            await self._send_error(
                interaction,
                embeds.error("Not allowed", "> You do not have permission to use this command."),
            )
            return
        if isinstance(error, app_commands.TransformerError):
            await self._send_error(
                interaction,
                embeds.error(
                    "Invalid option",
                    f"> {truncate(str(error), 300)}\n"
                    "> Check the option description and try again.",
                ),
            )
            return
        if isinstance(original, TitanCloudError):
            title = "Request failed"
            for cls, label in ERROR_TITLES.items():
                if isinstance(original, cls):
                    title = label
                    break
            description = str(original) or "The request could not be completed."
            if isinstance(original, AmbiguousInstance) and getattr(original, "matches", None):
                description += "\n\n**Matches:** " + ", ".join(original.matches[:10])
            if isinstance(original, DeployError) and getattr(original, "detail", ""):
                description += "\n```\n" + truncate(original.detail, 800) + "\n```"
            embed = embeds.error(title, description)
            await self._send_error(interaction, embed)
            return

        # Fallback: log the full traceback and tell the user something went wrong.
        log.error(
            "Unhandled error in command /%s",
            getattr(getattr(interaction, "command", None), "qualified_name", "unknown"),
            exc_info=(type(original), original, original.__traceback__) if isinstance(original, BaseException) else None,
        )
        embed = embeds.error(
            "Unexpected error",
            "> Something went wrong while processing that command.\n"
            "> The error was logged for the administrators.\n"
            f"```\n{truncate(str(original), 500)}\n```",
        )
        embed.color = COLOR_ERROR
        await self._send_error(interaction, embed)

    # Prefix commands are not advertised; answer mentions politely.
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or self.user is None:
            return
        if message.content.strip() in {f"<@{self.user.id}>", f"<@!{self.user.id}>"}:
            if self.embeds is not None:
                embed = self.embeds.info(
                    "Use slash commands",
                    "> Type `/help` to browse everything Titancloud can do.\n"
                    "> Try `/panel` for your personal dashboard or `/deploy` to launch a server.",
                )
                try:
                    await message.channel.send(embed=embed)
                except Exception:
                    pass
        await self.process_commands(message)


def main() -> int:
    settings = load_settings()
    try:
        settings.ensure_directories()
    except Exception:
        pass
    setup_logging(settings)

    if not settings.token:
        log.error(
            "DISCORD_TOKEN is not set. Copy .env.example to .env (or edit .env) and add your bot token."
        )
        return 2

    bot = TitanCloudBot(settings)

    async def runner() -> None:
        async with bot:
            await bot.start(settings.token)

    try:
        asyncio.run(runner())
    except KeyboardInterrupt:
        log.info("Interrupted — goodbye!")
    except discord.LoginFailure:
        log.error("Discord rejected the bot token. Check DISCORD_TOKEN in .env.")
        return 1
    except discord.PrivilegedIntentsRequired:
        log.error(
            "The Server Members privileged intent is not enabled in the Discord Developer Portal. "
            "Enable it under Bot → Privileged Gateway Intents, then restart."
        )
        return 1
    except Exception:
        log.error("Fatal error:\n%s", traceback.format_exc())
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
