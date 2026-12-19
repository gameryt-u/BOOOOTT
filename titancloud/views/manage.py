"""Interactive instance management panel."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import discord

from ..checks import is_admin
from ..constants import (
    COLOR_INFO,
    COLOR_NEUTRAL,
    OS_CATALOG,
    host_arch,
    resolve_os,
)
from ..errors import TitanCloudError
from ..lxc import LXCInfo
from ..utils import (
    code_block,
    format_bytes,
    format_mb,
    progress_bar,
    status_badge,
    status_color,
    truncate,
)
from .common import BaseView, ConfirmView
from .tools import build_hub_embed, build_tools_view

log = logging.getLogger(__name__)

BackCallback = Callable[[discord.Interaction], Awaitable[None]] | None


def _info_dict(info: LXCInfo | None) -> dict[str, Any] | None:
    if info is None:
        return None
    return {
        "state": info.state,
        "missing": info.missing,
        "pid": info.pid,
        "processes": info.processes,
        "memory_bytes": info.memory_bytes,
        "memory_limit_bytes": info.memory_limit_bytes,
        "ips": info.ips,
    }


async def build_manage_embed(bot: Any, instance: dict[str, Any]) -> discord.Embed:
    info: LXCInfo | None = None
    if instance.get("status") not in {"deploying"}:
        try:
            info = await bot.lxc.info(str(instance["name"]))
        except Exception:
            log.debug("LXC info failed for %s", instance.get("name"), exc_info=True)
    embed = bot.embeds.instance_card(
        instance,
        info=_info_dict(info),
        footer=f"{bot.settings.brand} • Manage • {instance.get('id')}",
    )
    if info is not None and info.missing:
        embed.add_field(
            name="⚠️ Container missing",
            value=f"The LXC container `{instance['name']}` was not found on the host. "
            f"Delete this record with the **Delete** button.",
            inline=False,
        )
    return embed


def build_stats_embed(bot: Any, instance: dict[str, Any], stats: dict[str, Any]) -> discord.Embed:
    display = instance.get("display_name") or instance.get("name")
    state = str(stats.get("state", "UNKNOWN"))
    embed = bot.embeds.base(
        f"📈 Live Stats — {display}",
        f"> Instance `{instance.get('id')}` • {status_badge(instance.get('status'))}",
        color=status_color(instance.get("status")),
        footer=f"{bot.settings.brand} • Stats • {instance.get('id')}",
    )
    if state == "MISSING":
        embed.description += "\n\n> ⚠️ The LXC container does not exist on the host."
        return embed
    if state != "RUNNING":
        embed.add_field(name="State", value=f"**{state.title()}**", inline=False)
        embed.add_field(name="Memory held", value=format_bytes(stats.get("memory_bytes", 0)), inline=True)
        embed.add_field(name="Processes", value=str(stats.get("processes", 0)), inline=True)
        return embed

    cpu = float(stats.get("cpu_percent", 0.0))
    mem_used = int(stats.get("memory_bytes", 0))
    mem_limit = int(stats.get("memory_limit_bytes", 0)) or int(instance.get("ram_mb", 0)) * 1024 * 1024
    mem_pct = (mem_used / mem_limit * 100.0) if mem_limit else 0.0
    disk_used = int(stats.get("disk_bytes", 0))
    quota_bytes = int(instance.get("disk_gb", 0)) * 1024**3
    disk_pct = (disk_used / quota_bytes * 100.0) if quota_bytes else 0.0

    def colour(pct: float) -> str:
        return "🟢" if pct < 70 else ("🟡" if pct < 90 else "🔴")

    embed.add_field(
        name=f"{colour(cpu)} CPU",
        value=f"`{progress_bar(cpu, 12)}` **{cpu:.1f}%**\n-# of {instance.get('cpu', 1)} vCPU allocated",
        inline=False,
    )
    embed.add_field(
        name=f"{colour(mem_pct)} Memory",
        value=f"`{progress_bar(mem_pct, 12)}` **{mem_pct:.1f}%**\n"
        f"-# {format_bytes(mem_used)} / {format_bytes(mem_limit)}",
        inline=False,
    )
    embed.add_field(
        name=f"{colour(disk_pct)} Disk",
        value=f"`{progress_bar(disk_pct, 12)}` **{disk_pct:.1f}%**\n"
        f"-# {format_bytes(disk_used)} / {instance.get('disk_gb', 0)} GB soft quota",
        inline=False,
    )
    embed.add_field(
        name="🌐 Network",
        value=f"↓ **{format_bytes(stats.get('rx_bytes', 0))}** • ↑ **{format_bytes(stats.get('tx_bytes', 0))}**",
        inline=True,
    )
    embed.add_field(name="🧵 Processes", value=f"**{stats.get('processes', 0)}**", inline=True)
    embed.add_field(name="🌐 Container IP", value=f"`{stats.get('ip') or instance.get('ip') or '—'}`", inline=True)
    embed.set_footer(text=f"{bot.settings.brand} • Sampled over 1 second • {instance.get('id')}")
    return embed


def build_logs_embed(bot: Any, instance: dict[str, Any], text: str) -> discord.Embed:
    display = instance.get("display_name") or instance.get("name")
    embed = bot.embeds.base(
        f"📜 Logs — {display}",
        f"> Instance `{instance.get('id')}` • most recent output",
        color=COLOR_INFO,
        footer=f"{bot.settings.brand} • Logs • {instance.get('id')}",
    )
    body = truncate(text or "No log output available.", 3800)
    embed.description += "\n" + code_block(body)
    return embed


async def present_instance(
    bot: Any,
    interaction: discord.Interaction,
    instance_id: str,
    *,
    author_id: int,
    is_admin_view: bool,
    back: BackCallback,
) -> None:
    """Refresh the current panel message after a deferred component action."""

    instance = bot.db.get_instance(instance_id)
    if instance is None:
        embed = bot.embeds.base("🗑️ Instance no longer exists", "This record has been deleted.", color=COLOR_NEUTRAL)
        view = BaseView(author_id, timeout=60, settings=bot.settings, allow_admin=True)
        if back is not None:
            btn = discord.ui.Button(label="← Back", emoji="↩️", style=discord.ButtonStyle.secondary, row=0)

            async def _back(inter: discord.Interaction) -> None:
                await back(inter)

            btn.callback = _back  # type: ignore[method-assign]
            view.add_item(btn)
        try:
            await interaction.edit_original_response(embed=embed, view=view)
        except Exception:
            pass
        return
    embed = await build_manage_embed(bot, instance)
    view = await build_manage_view(
        bot,
        instance,
        author_id=author_id,
        is_admin_view=is_admin_view,
        back=back,
    )
    view.message = interaction.message
    await interaction.edit_original_response(embed=embed, view=view)


async def refresh_message(
    bot: Any,
    interaction: discord.Interaction,
    instance_id: str,
    *,
    author_id: int,
    is_admin_view: bool,
    back: BackCallback,
) -> None:
    """Refresh the original panel message (used when the interaction replied ephemerally)."""

    instance = bot.db.get_instance(instance_id)
    if instance is None or interaction.message is None:
        return
    embed = await build_manage_embed(bot, instance)
    view = await build_manage_view(bot, instance, author_id=author_id, is_admin_view=is_admin_view, back=back)
    view.message = interaction.message
    try:
        await interaction.message.edit(embed=embed, view=view)
    except Exception:
        log.debug("Could not refresh panel message", exc_info=True)


async def build_manage_view(
    bot: Any,
    instance: dict[str, Any],
    *,
    author_id: int,
    is_admin_view: bool,
    back: BackCallback = None,
) -> BaseView:
    settings = bot.settings
    instance_id = str(instance["id"])
    status = str(instance.get("status", "unknown"))
    view = BaseView(author_id, timeout=300, allow_admin=True, settings=settings)

    def clicker_admin(interaction: discord.Interaction) -> bool:
        return is_admin(interaction, settings)

    def fresh_instance() -> dict[str, Any]:
        return bot.db.get_instance(instance_id) or instance

    # ------------------------------------------------------------------
    # Power actions
    # ------------------------------------------------------------------
    async def power_action(
        interaction: discord.Interaction,
        label: str,
        coro_factory: Callable[[dict[str, Any], bool], Awaitable[tuple[dict[str, Any], list[str]]]],
        *,
        loading: str,
    ) -> None:
        remaining = bot.limiter.retry_after(interaction.user.id, "power", 2.5)
        if remaining > 0:
            await interaction.response.send_message(
                embed=bot.embeds.warn("Slow down", f"Try again in **{remaining:.1f}s**."), ephemeral=True
            )
            return
        bot.limiter.hit(interaction.user.id, "power")
        await interaction.response.defer()
        try:
            await interaction.edit_original_response(
                embed=bot.embeds.progress(loading, "This can take a few seconds…")
            )
        except Exception:
            pass
        admin_flag = clicker_admin(interaction)
        try:
            updated, warnings = await coro_factory(fresh_instance(), admin_flag)
        except TitanCloudError as exc:
            await interaction.followup.send(
                embed=bot.embeds.error("Action failed", str(exc)), ephemeral=True
            )
            await present_instance(
                bot, interaction, instance_id, author_id=author_id, is_admin_view=is_admin_view, back=back
            )
            return
        except Exception as exc:
            log.exception("Power action %s failed", label)
            await interaction.followup.send(
                embed=bot.embeds.error("Unexpected error", truncate(str(exc), 500)), ephemeral=True
            )
            await present_instance(
                bot, interaction, instance_id, author_id=author_id, is_admin_view=is_admin_view, back=back
            )
            return

        notice = bot.embeds.ok(
            f"{label} complete",
            f"> Instance **{updated.get('display_name') or updated.get('name')}** (`{updated.get('id')}`) is now "
            f"{status_badge(updated.get('status'))}.",
        )
        if warnings:
            notice.add_field(name="⚠️ Notes", value="\n".join(f"• {w}" for w in warnings), inline=False)
        await interaction.followup.send(embed=notice, ephemeral=True)
        await present_instance(
            bot, interaction, instance_id, author_id=author_id, is_admin_view=is_admin_view, back=back
        )

    start_btn = discord.ui.Button(
        label="Start", emoji="▶️", style=discord.ButtonStyle.success, row=0,
        disabled=status not in {"stopped", "error", "unknown"},
    )

    async def _start(inter: discord.Interaction) -> None:
        await power_action(
            inter,
            "Start",
            lambda inst, adm: bot.instances.start(inst, inter.user, is_admin=adm),
            loading="Starting instance",
        )

    start_btn.callback = _start  # type: ignore[method-assign]
    view.add_item(start_btn)

    stop_btn = discord.ui.Button(
        label="Stop", emoji="⏹️", style=discord.ButtonStyle.danger, row=0,
        disabled=status not in {"running", "frozen"},
    )

    async def _stop(inter: discord.Interaction) -> None:
        await power_action(
            inter,
            "Stop",
            lambda inst, adm: bot.instances.stop(inst, inter.user, is_admin=adm),
            loading="Stopping instance",
        )

    stop_btn.callback = _stop  # type: ignore[method-assign]
    view.add_item(stop_btn)

    restart_btn = discord.ui.Button(
        label="Restart", emoji="🔄", style=discord.ButtonStyle.primary, row=0,
        disabled=status not in {"running", "frozen"},
    )

    async def _restart(inter: discord.Interaction) -> None:
        await power_action(
            inter,
            "Restart",
            lambda inst, adm: bot.instances.restart(inst, inter.user, is_admin=adm),
            loading="Restarting instance",
        )

    restart_btn.callback = _restart  # type: ignore[method-assign]
    view.add_item(restart_btn)

    frozen = status == "frozen"
    suspend_btn = discord.ui.Button(
        label="Resume" if frozen else "Suspend",
        emoji="▶️" if frozen else "🧊",
        style=discord.ButtonStyle.secondary,
        row=0,
        disabled=status not in {"running", "frozen"},
    )

    async def _suspend(inter: discord.Interaction) -> None:
        if frozen:
            await power_action(
                inter,
                "Resume",
                lambda inst, adm: bot.instances.resume(inst, inter.user, is_admin=adm),
                loading="Resuming instance",
            )
        else:
            await power_action(
                inter,
                "Suspend",
                lambda inst, adm: bot.instances.freeze(inst, inter.user, is_admin=adm),
                loading="Suspending instance",
            )

    suspend_btn.callback = _suspend  # type: ignore[method-assign]
    view.add_item(suspend_btn)

    refresh_btn = discord.ui.Button(label="Refresh", emoji="🔃", style=discord.ButtonStyle.secondary, row=0)

    async def _refresh(inter: discord.Interaction) -> None:
        await inter.response.defer()
        await present_instance(
            bot, inter, instance_id, author_id=author_id, is_admin_view=is_admin_view, back=back
        )

    refresh_btn.callback = _refresh  # type: ignore[method-assign]
    view.add_item(refresh_btn)

    # ------------------------------------------------------------------
    # Credentials / stats / logs / backup
    # ------------------------------------------------------------------
    ssh_btn = discord.ui.Button(label="SSH Info", emoji="🔐", style=discord.ButtonStyle.secondary, row=1)

    async def _ssh(inter: discord.Interaction) -> None:
        inst = fresh_instance()
        embed = bot.embeds.ssh_credentials(inst, bot.instances.ssh_command(inst), inst.get("root_password"))
        await inter.response.send_message(embed=embed, ephemeral=True)

    ssh_btn.callback = _ssh  # type: ignore[method-assign]
    view.add_item(ssh_btn)

    stats_btn = discord.ui.Button(label="Stats", emoji="📈", style=discord.ButtonStyle.secondary, row=1)

    async def _stats(inter: discord.Interaction) -> None:
        await inter.response.defer(ephemeral=True)
        try:
            stats = await bot.instances.stats(
                fresh_instance(),
                requester_id=inter.user.id,
                is_admin=clicker_admin(inter),
            )
        except TitanCloudError as exc:
            await inter.followup.send(embed=bot.embeds.error("Stats failed", str(exc)), ephemeral=True)
            return
        await inter.followup.send(embed=build_stats_embed(bot, fresh_instance(), stats), ephemeral=True)

    stats_btn.callback = _stats  # type: ignore[method-assign]
    view.add_item(stats_btn)

    logs_btn = discord.ui.Button(
        label="Logs", emoji="📜", style=discord.ButtonStyle.secondary, row=1, disabled=status != "running"
    )

    async def _logs(inter: discord.Interaction) -> None:
        await inter.response.defer(ephemeral=True)
        try:
            text = await bot.instances.logs(
                fresh_instance(), lines=60, requester_id=inter.user.id, is_admin=clicker_admin(inter)
            )
        except TitanCloudError as exc:
            await inter.followup.send(embed=bot.embeds.error("Logs failed", str(exc)), ephemeral=True)
            return
        await inter.followup.send(embed=build_logs_embed(bot, fresh_instance(), text), ephemeral=True)

    logs_btn.callback = _logs  # type: ignore[method-assign]
    view.add_item(logs_btn)

    backup_btn = discord.ui.Button(
        label="Backup", emoji="💾", style=discord.ButtonStyle.secondary, row=1,
        disabled=status in {"deploying", "deleting"},
    )

    async def _backup(inter: discord.Interaction) -> None:
        remaining = bot.limiter.retry_after(inter.user.id, "backup", 10)
        if remaining > 0:
            await inter.response.send_message(
                embed=bot.embeds.warn("Backup in progress", f"Wait **{remaining:.0f}s** before starting another."),
                ephemeral=True,
            )
            return
        bot.limiter.hit(inter.user.id, "backup")
        await inter.response.defer()
        try:
            await inter.edit_original_response(
                embed=bot.embeds.progress("Creating backup", "Archiving the container rootfs — this may take a moment…")
            )
        except Exception:
            pass
        try:
            backup = await bot.instances.backup(fresh_instance(), inter.user, is_admin=clicker_admin(inter))
        except TitanCloudError as exc:
            await inter.followup.send(embed=bot.embeds.error("Backup failed", str(exc)), ephemeral=True)
            await present_instance(bot, inter, instance_id, author_id=author_id, is_admin_view=is_admin_view, back=back)
            return
        embed = bot.embeds.ok(
            "Backup created",
            f"> Backup `{backup['id']}` — **{format_bytes(backup.get('size_bytes', 0))}**\n"
            f"> Restore it with `/restore {instance_id} {backup['id']}`.",
        )
        await inter.followup.send(embed=embed, ephemeral=True)
        await present_instance(bot, inter, instance_id, author_id=author_id, is_admin_view=is_admin_view, back=back)

    backup_btn.callback = _backup  # type: ignore[method-assign]
    view.add_item(backup_btn)

    if back is not None:
        back_btn = discord.ui.Button(label="Back", emoji="↩️", style=discord.ButtonStyle.secondary, row=1)

        async def _back(inter: discord.Interaction) -> None:
            await back(inter)

        back_btn.callback = _back  # type: ignore[method-assign]
        view.add_item(back_btn)

    # ------------------------------------------------------------------
    # Instance switcher
    # ------------------------------------------------------------------
    if is_admin_view:
        candidates = bot.db.list_instances(limit=25)
    else:
        candidates = bot.db.list_instances_for_user(author_id)[:25]
    if candidates:
        options = []
        for inst in candidates[:25]:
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
                    default=str(inst["id"]) == instance_id,
                )
            )
        switcher = discord.ui.Select(placeholder="Switch instance…", options=options, row=4, min_values=1, max_values=1)

        async def _switch(inter: discord.Interaction) -> None:
            new_id = switcher.values[0]
            new_inst = bot.db.get_instance(new_id)
            if new_inst is None:
                await inter.response.send_message("Instance no longer exists.", ephemeral=True)
                return
            embed = await build_manage_embed(bot, new_inst)
            new_view = await build_manage_view(
                bot,
                new_inst,
                author_id=author_id,
                is_admin_view=is_admin_view,
                back=back,
            )
            new_view.message = inter.message
            await inter.response.edit_message(embed=embed, view=new_view)

        switcher.callback = _switch  # type: ignore[method-assign]
        view.add_item(switcher)

    # ------------------------------------------------------------------
    # Admin: reinstall
    # ------------------------------------------------------------------
    if is_admin_view:
        arch = settings.lxc_arch if settings.lxc_arch != "auto" else host_arch()
        reinstall_options = [
            discord.SelectOption(
                label=truncate(image.name, 100),
                value=image.key,
                description=truncate(image.description, 100),
                emoji=image.emoji,
                default=image.key == instance.get("os_key"),
            )
            for image in OS_CATALOG.values()
        ][:25]
        reinstall_select = discord.ui.Select(
            placeholder="♻️ Reinstall with another OS (destroys data)…",
            options=reinstall_options,
            row=2,
            min_values=1,
            max_values=1,
            disabled=status in {"deploying", "deleting"},
        )

        async def _reinstall(inter: discord.Interaction) -> None:
            chosen = resolve_os(reinstall_select.values[0], arch)
            if chosen is None:
                await inter.response.send_message("Unknown OS.", ephemeral=True)
                return
            inst = fresh_instance()
            confirm = bot.embeds.warn(
                "Confirm reinstall",
                f"> Reinstall **{inst.get('display_name') or inst.get('name')}** (`{inst.get('id')}`) with "
                f"{chosen.emoji} **{chosen.name}**?\n"
                "> ⚠️ **All data inside the container will be permanently lost.**",
            )
            confirmed = bot.embeds.progress("Reinstalling instance", f"Preparing {chosen.name}…")
            confirm_view = ConfirmView(
                inter.user.id,
                confirm_label="Reinstall",
                confirm_emoji="♻️",
                confirm_style=discord.ButtonStyle.danger,
                timeout=40,
                settings=settings,
                confirmed_embed=confirmed,
            )
            await inter.response.send_message(embed=confirm, view=confirm_view, ephemeral=True)
            confirm_view.message = await inter.original_response()
            await confirm_view.wait()
            if confirm_view.value is not True:
                return

            started = time.monotonic()
            owner_label = f"<@{inst.get('owner_id')}>"

            async def on_progress(step: int, stage: str, detail: str = "") -> None:
                embed = bot.embeds.deploy_progress(
                    title="Reinstalling instance",
                    step=step,
                    total_steps=7,
                    stage=stage,
                    detail=detail,
                    elapsed=time.monotonic() - started,
                    target=owner_label,
                    os_label=f"{chosen.emoji} {chosen.name}",
                    specs=f"{inst.get('cpu')} vCPU • {format_mb(inst.get('ram_mb'))} RAM • {inst.get('disk_gb')} GB",
                )
                try:
                    await inter.edit_original_response(embed=embed)
                except Exception:
                    pass

            try:
                updated, ssh_command, password, warnings = await bot.instances.reinstall(
                    inst, chosen, inter.user, progress=on_progress
                )
            except TitanCloudError as exc:
                await inter.edit_original_response(
                    embed=bot.embeds.error("Reinstall failed", truncate(str(exc), 1500))
                )
                await refresh_message(
                    bot, inter, instance_id, author_id=author_id, is_admin_view=is_admin_view, back=back
                )
                return

            owner = bot.get_user(int(updated["owner_id"]))
            if owner is None:
                try:
                    owner = await bot.fetch_user(int(updated["owner_id"]))
                except Exception:
                    owner = None
            if owner is not None:
                await bot.audit.notify(
                    owner,
                    bot.embeds.credentials_dm(updated, ssh_command, password),
                )
            done = bot.embeds.ok(
                "Reinstall complete",
                f"> **{updated.get('display_name') or updated.get('name')}** was reinstalled with {chosen.emoji} **{chosen.name}**.\n"
                "> New credentials were sent to the owner by direct message.",
            )
            done.add_field(name="🔐 New SSH command", value=code_block(ssh_command, "bash"), inline=False)
            if warnings:
                done.add_field(name="⚠️ Notes", value="\n".join(f"• {w}" for w in warnings), inline=False)
            await inter.edit_original_response(embed=done)
            await refresh_message(
                bot, inter, instance_id, author_id=author_id, is_admin_view=is_admin_view, back=back
            )

        reinstall_select.callback = _reinstall  # type: ignore[method-assign]
        view.add_item(reinstall_select)

    # ------------------------------------------------------------------
    # Tools hub, force stop + delete
    # ------------------------------------------------------------------
    tools_btn = discord.ui.Button(
        label="Tools", emoji="🛠️", style=discord.ButtonStyle.primary, row=3,
        disabled=status in {"deploying", "deleting"},
    )

    async def _tools(inter: discord.Interaction) -> None:
        inst = fresh_instance()
        try:
            bot.instances.ensure_access(inst, inter.user.id, clicker_admin(inter))
        except TitanCloudError as exc:
            await inter.response.send_message(
                embed=bot.embeds.error("Tools unavailable", str(exc)), ephemeral=True
            )
            return
        embed = await build_hub_embed(bot, inst)
        tools_view = build_tools_view(
            bot, inst, author_id=inter.user.id, is_admin_view=is_admin_view
        )
        await inter.response.send_message(embed=embed, view=tools_view, ephemeral=True)
        try:
            tools_view.message = await inter.original_response()  # type: ignore[assignment]
        except Exception:
            log.debug("Could not bind tools hub message", exc_info=True)

    tools_btn.callback = _tools  # type: ignore[method-assign]
    view.add_item(tools_btn)

    kill_btn = discord.ui.Button(
        label="Force Stop", emoji="💥", style=discord.ButtonStyle.danger, row=3,
        disabled=status not in {"running", "frozen"},
    )

    async def _kill(inter: discord.Interaction) -> None:
        await power_action(
            inter,
            "Force stop",
            lambda inst, adm: bot.instances.kill(inst, inter.user, is_admin=adm),
            loading="Force-stopping instance",
        )

    kill_btn.callback = _kill  # type: ignore[method-assign]
    view.add_item(kill_btn)

    delete_btn = discord.ui.Button(
        label="Delete", emoji="🗑️", style=discord.ButtonStyle.danger, row=3,
        disabled=status == "deleting",
    )

    async def _delete(inter: discord.Interaction) -> None:
        inst = fresh_instance()
        confirm = bot.embeds.warn(
            "Confirm deletion",
            f"> Permanently delete **{inst.get('display_name') or inst.get('name')}** (`{inst.get('id')}`)?\n"
            "> The container, all files and all backups will be destroyed. **This cannot be undone.**",
        )
        confirm_view = ConfirmView(
            inter.user.id,
            confirm_label="Delete forever",
            confirm_emoji="☠️",
            confirm_style=discord.ButtonStyle.danger,
            timeout=35,
            settings=settings,
            confirmed_embed=bot.embeds.progress(
                "Deleting instance", "Stopping the container and removing all data…"
            ),
        )
        await inter.response.send_message(embed=confirm, view=confirm_view, ephemeral=True)
        confirm_view.message = await inter.original_response()
        await confirm_view.wait()
        if confirm_view.value is not True:
            return
        try:
            await bot.instances.delete(inst, inter.user, is_admin=clicker_admin(inter))
        except TitanCloudError as exc:
            await inter.edit_original_response(
                embed=bot.embeds.error("Delete failed", truncate(str(exc), 1000))
            )
            return
        except Exception as exc:
            log.exception("Delete failed")
            await inter.edit_original_response(
                embed=bot.embeds.error("Delete failed", truncate(str(exc), 1000))
            )
            return
        await inter.edit_original_response(
            embed=bot.embeds.ok(
                "Instance deleted",
                f"> `{inst.get('id')}` ({inst.get('name')}) and all of its backups were removed.",
            )
        )
        deleted_embed = bot.embeds.base(
            "🗑️ Instance deleted",
            f"> **{inst.get('display_name') or inst.get('name')}** (`{inst.get('id')}`) was permanently deleted.",
            color=COLOR_NEUTRAL,
            footer=f"{settings.brand} • Manage • {inst.get('id')}",
        )
        dead_view = BaseView(author_id, timeout=60, allow_admin=True, settings=settings)
        if back is not None:
            back_btn = discord.ui.Button(label="Back", emoji="↩️", style=discord.ButtonStyle.secondary, row=0)

            async def _go_back(inner: discord.Interaction) -> None:
                await back(inner)

            back_btn.callback = _go_back  # type: ignore[method-assign]
            dead_view.add_item(back_btn)
        if inter.message is not None:
            try:
                await inter.message.edit(embed=deleted_embed, view=dead_view)
            except Exception:
                pass

    delete_btn.callback = _delete  # type: ignore[method-assign]
    view.add_item(delete_btn)

    return view
