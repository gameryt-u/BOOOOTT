"""Branded Discord embed builders used by every command and GUI."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any

import discord

from .config import Settings
from .constants import (
    COLOR_ACCENT,
    COLOR_ERROR,
    COLOR_INFO,
    COLOR_NEUTRAL,
    COLOR_PRIMARY,
    COLOR_SUCCESS,
    COLOR_WARNING,
    OS_ALIASES,
    OS_CATALOG,
    PLANS,
    TAGLINE,
    VERSION,
)
from .utils import (
    code_block,
    discord_timestamp,
    expiry_status,
    format_bytes,
    format_duration,
    format_mb,
    progress_bar,
    sparkline,
    status_badge,
    status_color,
    truncate,
)


def _field(embed: discord.Embed, name: str, value: str, inline: bool = True) -> None:
    embed.add_field(name=truncate(name, 256) or "\u200b", value=truncate(value, 1024) or "\u200b", inline=inline)


def _os_label(instance: dict[str, Any]) -> str:
    image = OS_CATALOG.get(str(instance.get("os_key")))
    if image:
        return f"{image.emoji} {image.name}"
    return f"🐧 {instance.get('os_key', 'Linux')}"


class Embeds:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.bot_user: discord.abc.User | None = None

    # ------------------------------------------------------------------
    # Core builders
    # ------------------------------------------------------------------
    def set_bot_user(self, user: discord.abc.User | None) -> None:
        self.bot_user = user

    @property
    def brand(self) -> str:
        return self.settings.brand

    @property
    def icon_url(self) -> str | None:
        try:
            return self.bot_user.display_avatar.url if self.bot_user else None
        except Exception:
            return None

    def base(
        self,
        title: str,
        description: str | None = None,
        *,
        color: int = COLOR_PRIMARY,
        footer: str | None = None,
        thumbnail: bool = False,
        author: str | None = None,
        url: str | None = None,
    ) -> discord.Embed:
        embed = discord.Embed(title=title, description=description, color=color, url=url)
        if author:
            embed.set_author(name=author, icon_url=self.icon_url)
        footer_text = footer or f"{self.brand} • {TAGLINE} • v{VERSION}"
        embed.set_footer(text=footer_text, icon_url=self.icon_url)
        embed.timestamp = datetime.now().astimezone()
        if thumbnail and self.icon_url:
            embed.set_thumbnail(url=self.icon_url)
        return embed

    def ok(self, title: str, description: str | None = None, **kwargs: Any) -> discord.Embed:
        return self.base(f"✅ {title}", description, color=COLOR_SUCCESS, **kwargs)

    def error(self, title: str, description: str | None = None, **kwargs: Any) -> discord.Embed:
        return self.base(f"❌ {title}", description, color=COLOR_ERROR, **kwargs)

    def warn(self, title: str, description: str | None = None, **kwargs: Any) -> discord.Embed:
        return self.base(f"⚠️ {title}", description, color=COLOR_WARNING, **kwargs)

    def info(self, title: str, description: str | None = None, **kwargs: Any) -> discord.Embed:
        return self.base(f"ℹ️ {title}", description, color=COLOR_INFO, **kwargs)

    def progress(self, title: str, description: str | None = None, **kwargs: Any) -> discord.Embed:
        return self.base(f"⏳ {title}", description, color=COLOR_PRIMARY, **kwargs)

    # ------------------------------------------------------------------
    # Host / resources
    # ------------------------------------------------------------------
    def host_resources(self, stats: dict[str, Any], allocated: dict[str, int] | None = None) -> discord.Embed:
        cpu = float(stats.get("cpu_percent", 0.0))
        mem = stats.get("memory", {})
        disk = stats.get("disk", {})
        mem_pct = float(mem.get("percent", 0.0))
        disk_pct = float(disk.get("percent", 0.0))
        load = stats.get("load_avg") or (0.0, 0.0, 0.0)

        def dot(pct: float) -> str:
            return "🟢" if pct < 70 else ("🟡" if pct < 90 else "🔴")

        embed = self.base(
            f"📊 {self.brand} Host Resources",
            f"> **{stats.get('hostname', 'host')}** • Upstream: `{stats.get('lxc_version', 'LXC')}`",
            color=COLOR_PRIMARY,
            thumbnail=True,
        )
        _field(
            embed,
            f"{dot(cpu)} CPU",
            f"`{progress_bar(cpu, 14)}` **{cpu:.1f}%**\n"
            f"-# {stats.get('cpu_count', 0)} logical cores • Load {load[0]:.2f}, {load[1]:.2f}, {load[2]:.2f}",
            inline=False,
        )
        _field(
            embed,
            f"{dot(mem_pct)} Memory",
            f"`{progress_bar(mem_pct, 14)}` **{mem_pct:.1f}%**\n"
            f"-# {format_bytes(mem.get('used', 0))} / {format_bytes(mem.get('total', 0))}"
            f" • {format_bytes(mem.get('available', 0))} available",
            inline=False,
        )
        _field(
            embed,
            f"{dot(disk_pct)} Disk",
            f"`{progress_bar(disk_pct, 14)}` **{disk_pct:.1f}%**\n"
            f"-# {format_bytes(disk.get('used', 0))} / {format_bytes(disk.get('total', 0))}"
            f" • {format_bytes(disk.get('free', 0))} free",
            inline=False,
        )
        if allocated is not None:
            _field(
                embed,
                "📦 Allocated to instances",
                f"**{allocated.get('count', 0)}** instances • "
                f"**{allocated.get('cpu', 0)} vCPU** • "
                f"**{format_mb(allocated.get('ram_mb', 0))} RAM** • "
                f"**{allocated.get('disk_gb', 0)} GB disk**",
                inline=False,
            )
        _field(embed, "⏱️ Host uptime", format_duration(stats.get("uptime_seconds", 0)), inline=True)
        _field(
            embed,
            "🧠 Instance status",
            f"🟢 {stats.get('running', 0)} • 🔴 {stats.get('stopped', 0)} • 🧊 {stats.get('frozen', 0)}",
            inline=True,
        )
        return embed

    # ------------------------------------------------------------------
    # Instances
    # ------------------------------------------------------------------
    def instance_card(
        self,
        instance: dict[str, Any],
        *,
        info: dict[str, Any] | None = None,
        live_stats: dict[str, Any] | None = None,
        show_owner: bool = True,
        footer: str | None = None,
    ) -> discord.Embed:
        status = str(instance.get("status", "unknown"))
        display = instance.get("display_name") or instance.get("name")
        embed = self.base(
            f"🖥️ {display}",
            f"> **ID** `{instance.get('id')}`  •  **LXC** `{instance.get('name')}`  •  {status_badge(status)}",
            color=status_color(status),
            footer=footer or f"{self.brand} • Instance {instance.get('id')}",
        )
        if show_owner:
            _field(embed, "👤 Owner", f"<@{instance.get('owner_id')}>\n`{instance.get('owner_id')}`", inline=True)
        _field(embed, "🐧 Operating System", _os_label(instance), inline=True)
        _field(embed, "📦 Plan", str(instance.get("plan", "custom")).title(), inline=True)
        _field(
            embed,
            "⚙️ Resources",
            f"**{instance.get('cpu', 1)} vCPU** • **{format_mb(instance.get('ram_mb', 0))} RAM** • "
            f"**{instance.get('disk_gb', 0)} GB disk**",
            inline=False,
        )
        port = instance.get("ssh_port")
        host = self.settings.public_host or "YOUR_SERVER_IP"
        _field(
            embed,
            "🌐 Network",
            f"**SSH:** `{host}:{port or '—'}`\n"
            f"**Container IP:** `{instance.get('ip') or '—'}`",
            inline=True,
        )
        _field(
            embed,
            "📅 Lifecycle",
            f"**Created:** {discord_timestamp(instance.get('created_at'), 'R')}\n"
            f"**Expires:** {expiry_status(instance.get('expires_at'))}",
            inline=True,
        )

        if int(instance.get("auto_restart") or 0) or int(instance.get("backup_schedule_hours") or 0) > 0:
            schedule = int(instance.get("backup_schedule_hours") or 0)
            schedule_text = (
                f"every **{schedule}h** • keep **{int(instance.get('backup_keep') or 0) or self.settings.backup_keep}**"
                if schedule > 0
                else "disabled"
            )
            _field(
                embed,
                "🤖 Automation",
                f"**Auto-restart:** {'✅ enabled' if int(instance.get('auto_restart') or 0) else '❌ disabled'}\n"
                f"**Scheduled backups:** {schedule_text}\n"
                f"**Last backup:** {discord_timestamp(instance.get('last_backup_at'), 'R')}",
                inline=False,
            )

        if info and not (info.get("missing") or info.get("state") == "MISSING"):
            state = str(info.get("state", "UNKNOWN"))
            extra = []
            if state == "RUNNING":
                extra.append(f"PID `{info.get('pid', 0)}`")
            if info.get("processes"):
                extra.append(f"{info.get('processes')} processes")
            if info.get("memory_bytes"):
                extra.append(f"using {format_bytes(info.get('memory_bytes'))}")
            _field(embed, "🛰️ LXC runtime", f"**{state.title()}**" + (" • " + " • ".join(extra) if extra else ""), inline=False)

        if live_stats and live_stats.get("state") == "RUNNING":
            cpu = float(live_stats.get("cpu_percent", 0.0))
            mem_used = int(live_stats.get("memory_bytes", 0))
            mem_limit = int(live_stats.get("memory_limit_bytes", 0)) or int(instance.get("ram_mb", 0)) * 1024 * 1024
            mem_pct = (mem_used / mem_limit * 100.0) if mem_limit else 0.0
            _field(
                embed,
                "📈 Live usage",
                f"**CPU** `{progress_bar(cpu, 10)}` {cpu:.1f}%\n"
                f"**RAM** `{progress_bar(mem_pct, 10)}` {format_bytes(mem_used)} / {format_bytes(mem_limit)}\n"
                f"**Net** ↓ {format_bytes(live_stats.get('rx_bytes', 0))} • ↑ {format_bytes(live_stats.get('tx_bytes', 0))}",
                inline=False,
            )
        return embed

    def instance_list(
        self,
        instances: list[dict[str, Any]],
        *,
        title: str,
        page: int,
        total_pages: int,
        show_owner: bool = False,
        total_count: int | None = None,
    ) -> discord.Embed:
        count = total_count if total_count is not None else len(instances)
        embed = self.base(
            title,
            f"> Page **{page}/{total_pages}** • Showing **{len(instances)}** of **{count}** instance(s)",
            color=COLOR_PRIMARY,
        )
        if not instances:
            embed.description = "> You have no instances yet." if not show_owner else "> No instances exist on this host."
            return embed
        for inst in instances:
            status = str(inst.get("status", "unknown"))
            name = inst.get("display_name") or inst.get("name")
            lines = [
                f"**OS:** {_os_label(inst)}",
                f"**Specs:** {inst.get('cpu', 1)} vCPU • {format_mb(inst.get('ram_mb', 0))} RAM • {inst.get('disk_gb', 0)} GB",
                f"**Endpoint:** `{(self.settings.public_host or 'YOUR_SERVER_IP')}:{inst.get('ssh_port') or '—'}`",
            ]
            if show_owner:
                lines.insert(0, f"**Owner:** <@{inst.get('owner_id')}> (`{inst.get('owner_id')}`)")
            lines.append(f"**Created:** {discord_timestamp(inst.get('created_at'), 'R')} • **Expires:** {expiry_status(inst.get('expires_at'))}")
            _field(
                embed,
                f"{status_badge(status)} — {name} (`{inst.get('id')}`)",
                "\n".join(lines),
                inline=False,
            )
        return embed

    def ssh_credentials(self, instance: dict[str, Any], ssh_command: str, password: str | None) -> discord.Embed:
        embed = self.base(
            "🔐 SSH Access",
            f"> Credentials for **{instance.get('display_name') or instance.get('name')}** (`{instance.get('id')}`)\n"
            "> ⚠️ **Never share these credentials.** This message is only visible to you.",
            color=COLOR_ACCENT,
        )
        _field(embed, "🖥️ Connect", code_block(ssh_command, "bash"), inline=False)
        if password:
            _field(embed, "🔑 Root password", code_block(password), inline=False)
        _field(embed, "👤 Username", "`root`", inline=True)
        _field(embed, "🌐 Endpoint", f"`{self.settings.public_host or 'YOUR_SERVER_IP'}:{instance.get('ssh_port') or '—'}`", inline=True)
        _field(embed, "📌 Status", status_badge(instance.get("status")), inline=True)
        return embed

    def credentials_dm(self, instance: dict[str, Any], ssh_command: str, password: str | None, expires: str | None = None) -> discord.Embed:
        embed = self.base(
            "🎉 Your Titancloud server is ready!",
            f"> A new **{_os_label(instance)}** instance has been deployed for you.\n"
            f"> Instance **{instance.get('display_name') or instance.get('name')}** (`{instance.get('id')}`)",
            color=COLOR_SUCCESS,
        )
        _field(embed, "🔐 SSH command", code_block(ssh_command, "bash"), inline=False)
        if password:
            _field(embed, "🔑 Root password", code_block(password), inline=False)
        _field(
            embed,
            "⚙️ Specifications",
            f"**{instance.get('cpu', 1)} vCPU** • **{format_mb(instance.get('ram_mb', 0))} RAM** • **{instance.get('disk_gb', 0)} GB disk**",
            inline=False,
        )
        _field(embed, "📅 Expires", expires or expiry_status(instance.get("expires_at")), inline=True)
        _field(embed, "🛠️ Manage", "Use `/panel` or `/manage_vps` to control your server.", inline=False)
        return embed

    def deploy_progress(
        self,
        *,
        title: str = "Deploying your server",
        step: int = 1,
        total_steps: int = 7,
        stage: str = "Preparing",
        detail: str = "",
        elapsed: float = 0.0,
        target: str | None = None,
        os_label: str | None = None,
        specs: str | None = None,
    ) -> discord.Embed:
        pct = (step / max(1, total_steps)) * 100
        embed = self.base(
            f"🚀 {title}",
            f"`{progress_bar(pct, 20)}` **{pct:.0f}%**\n\n"
            f"**Stage {step}/{total_steps}:** {stage}\n"
            + (f"-# {detail}" if detail else ""),
            color=COLOR_PRIMARY,
        )
        if target:
            _field(embed, "👤 Recipient", target, inline=True)
        if os_label:
            _field(embed, "🐧 Image", os_label, inline=True)
        if specs:
            _field(embed, "⚙️ Specs", specs, inline=True)
        _field(embed, "⏱️ Elapsed", format_duration(elapsed), inline=True)
        return embed

    def deploy_success(
        self,
        instance: dict[str, Any],
        ssh_command: str,
        password: str | None,
        *,
        warnings: Iterable[str] = (),
        host: str | None = None,
    ) -> discord.Embed:
        embed = self.base(
            "🎉 Deployment complete",
            f"> **{instance.get('display_name') or instance.get('name')}** is online and ready for **<@{instance.get('owner_id')}>**.\n"
            f"> A private copy of the credentials was sent by direct message.",
            color=COLOR_SUCCESS,
            thumbnail=True,
        )
        _field(embed, "🆔 Instance", f"`{instance.get('id')}` • `{instance.get('name')}`", inline=True)
        _field(embed, "🐧 OS", _os_label(instance), inline=True)
        _field(embed, "📦 Plan", str(instance.get("plan", "custom")).title(), inline=True)
        _field(
            embed,
            "⚙️ Resources",
            f"{instance.get('cpu', 1)} vCPU • {format_mb(instance.get('ram_mb', 0))} RAM • {instance.get('disk_gb', 0)} GB",
            inline=True,
        )
        endpoint_host = (host or self.settings.public_host or "YOUR_SERVER_IP").strip() or "YOUR_SERVER_IP"
        _field(embed, "🌐 Endpoint", f"`{endpoint_host}:{instance.get('ssh_port') or '—'}`", inline=True)
        _field(embed, "📅 Expires", expiry_status(instance.get("expires_at")), inline=True)
        _field(embed, "🔐 SSH command", code_block(ssh_command, "bash"), inline=False)
        if password:
            _field(embed, "🔑 Root password", code_block(password), inline=False)
        warn_list = [w for w in warnings if w]
        if warn_list:
            _field(embed, "⚠️ Notes", "\n".join(f"• {w}" for w in warn_list), inline=False)
        return embed

    # ------------------------------------------------------------------
    # Dashboards
    # ------------------------------------------------------------------
    def user_panel(
        self,
        username: str,
        instances: list[dict[str, Any]],
        used: dict[str, int],
        limits: dict[str, int],
        *,
        maintenance: bool = False,
    ) -> discord.Embed:
        color = COLOR_WARNING if maintenance else COLOR_PRIMARY
        embed = self.base(
            f"🎛️ {self.brand} Control Panel",
            f"> Welcome back, **{username}**! Manage your servers from the menu below.\n"
            + ("> 🛠️ **Maintenance mode is active** — power actions are temporarily restricted.\n" if maintenance else ""),
            color=color,
            thumbnail=True,
        )
        _field(
            embed,
            "🖥️ Instances",
            f"**{used.get('count', 0)} / {limits.get('instances', 0)}** used\n"
            f"🟢 {used.get('running', 0)} online",
            inline=True,
        )
        _field(
            embed,
            "⚙️ Compute quota",
            f"**{used.get('cpu', 0)} / {limits.get('cpu', 0)} vCPU**\n"
            f"**{format_mb(used.get('ram_mb', 0))} / {format_mb(limits.get('ram_mb', 0))} RAM**",
            inline=True,
        )
        _field(
            embed,
            "💾 Disk quota",
            f"**{used.get('disk_gb', 0)} / {limits.get('disk_gb', 0)} GB**\n"
            f"-# Allocation based on selected plans",
            inline=True,
        )
        expiring = [i for i in instances if i.get("expires_at")]
        if expiring:
            lines = []
            for inst in expiring[:5]:
                lines.append(f"• **{inst.get('display_name') or inst.get('name')}** (`{inst.get('id')}`) — {expiry_status(inst.get('expires_at'))}")
            _field(embed, "📅 Upcoming renewals", "\n".join(lines), inline=False)
        if not instances:
            embed.add_field(
                name="🚀 Get started",
                value="You do not own any servers yet. Ask an administrator to deploy one for you.",
                inline=False,
            )
        return embed

    def admin_panel(
        self,
        stats: dict[str, Any],
        allocated: dict[str, int],
        *,
        maintenance: bool,
    ) -> discord.Embed:
        embed = self.base(
            f"🛡️ {self.brand} Admin Console",
            f"> Host **{stats.get('hostname', 'host')}** • LXC `{stats.get('lxc_version', 'unknown')}`\n"
            + ("> 🛠️ **Maintenance mode:** enabled\n" if maintenance else "> ✅ **Maintenance mode:** disabled\n"),
            color=COLOR_WARNING if maintenance else COLOR_PRIMARY,
            thumbnail=True,
        )
        _field(
            embed,
            "🖥️ Instances",
            f"**Total:** {allocated.get('count', 0)} / {self.settings.max_instances_total}\n"
            f"🟢 {stats.get('running', 0)} • 🔴 {stats.get('stopped', 0)} • 🧊 {stats.get('frozen', 0)}",
            inline=True,
        )
        _field(
            embed,
            "⚙️ Allocated compute",
            f"**{allocated.get('cpu', 0)} vCPU** • **{format_mb(allocated.get('ram_mb', 0))} RAM**\n"
            f"-# Host: {stats.get('cpu_count', 0)} cores • {format_bytes(stats.get('memory', {}).get('total', 0))} RAM",
            inline=True,
        )
        _field(
            embed,
            "💾 Host storage",
            f"**{format_bytes(stats.get('disk', {}).get('free', 0))}** free of "
            f"**{format_bytes(stats.get('disk', {}).get('total', 0))}**",
            inline=True,
        )
        mem = stats.get("memory", {})
        disk = stats.get("disk", {})
        _field(
            embed,
            "📈 Host load",
            f"**CPU** `{progress_bar(stats.get('cpu_percent', 0), 10)}` {stats.get('cpu_percent', 0):.1f}%\n"
            f"**RAM** `{progress_bar(mem.get('percent', 0), 10)}` {mem.get('percent', 0):.1f}%\n"
            f"**Disk** `{progress_bar(disk.get('percent', 0), 10)}` {disk.get('percent', 0):.1f}%",
            inline=False,
        )
        _field(embed, "🏷️ Owners", f"{stats.get('owners', 0)} user(s) with instances", inline=True)
        _field(embed, "⏱️ Uptime", format_duration(stats.get("uptime_seconds", 0)), inline=True)
        _field(embed, "🗄️ Database", f"`{self.settings.db_path}`", inline=False)
        return embed

    # ------------------------------------------------------------------
    # Help / catalogs
    # ------------------------------------------------------------------
    def help_menu(self, category: str, *, is_admin: bool, brand: str | None = None) -> discord.Embed:
        brand = brand or self.brand
        if category == "admin":
            title = "🛡️ Admin Commands"
            description = "> Tools for staff. Admin role or server administrator permission is required."
            commands = [
                ("`/deploy`", "Launch the deployment wizard or deploy directly with options."),
                ("`/admin`", "Open the interactive admin console."),
                ("`/reinstall <id> <os>`", "Reinstall an instance with another operating system."),
                ("`/delete <id>`", "Permanently destroy any instance."),
                ("`/transfer <id> <user>`", "Give an instance to another member."),
                ("`/extend <id> <days>`", "Extend (or remove) an instance expiry."),
                ("`/limits <id> <cpu> <ram>`", "Change CPU/RAM limits and restart."),
                ("`/exec <id> <command>`", "Run a shell command inside a container."),
                ("`/setquota <user> ...`", "Override a user's instance/compute quota."),
                ("`/block` / `/unblock <user>`", "Block a user from deploying or using instances."),
                ("`/userinfo <user>`", "Inspect a user's instances and quota."),
                ("`/top [metric]`", "Show the busiest instances by CPU, RAM or disk."),
                ("`/audit [limit]`", "Browse the audit log with pagination."),
                ("`/maintenance <on|off>`", "Toggle global maintenance mode."),
                ("`/broadcast <message>`", "Announce a message in the announcement channel."),
                ("`/reconcile`", "Rebuild SSH and custom port-forward firewall rules."),
                ("`/cleanup [confirm]`", "Find and remove stale records / orphan containers."),
                ("`/sync`", "Re-sync slash commands (superusers)."),
            ]
            color = COLOR_ERROR
        elif category == "os":
            embed = self.os_catalog()
            embed.title = "🐧 Supported Operating Systems"
            embed.description = (
                "> Images are downloaded on demand from the official LXC image server.\n"
                "> Use the key or an alias with `/deploy`."
            )
            return embed
        elif category == "plans":
            return self.plans_catalog()
        elif category == "support":
            title = "🆘 Support & Tips"
            description = "> Quick answers to the most common questions."
            commands = [
                ("🔐 I lost my password", "Run `/regen-ssh <id>` to generate a fresh root password."),
                ("🚀 My server is offline", "Run `/start <id>` or open `/panel` and press **Start**."),
                ("📊 Check usage", "Run `/stats <id>` for live CPU/RAM/disk usage."),
                ("💾 Before risky changes", "Run `/backup <id>` and restore with `/restore` if needed."),
                ("📜 Need logs", "Run `/logs <id>` to read the last journal entries."),
                ("🧊 Suspend / resume", "Use `/suspend <id>` and `/resume <id>` or the panel buttons."),
                ("🕘 Usage trends", "Run `/usage <id>` to see CPU/RAM history collected by the bot."),
                ("♻️ Crash recovery", "Enable `/autorestart <id> true` so the watchdog restarts crashes."),
                ("🤝 Team access", "Use `/share add <id> <user>` to let a teammate manage a server."),
                ("🛠️ Tools hub", "Open `/manage_vps <id>` → **Tools** for ports, snapshots, sharing and more."),
            ]
            if self.settings.support_url:
                description += f"\n> 🔗 Support: {self.settings.support_url}"
            color = COLOR_INFO
        else:
            title = "📖 Titancloud Help"
            description = (
                f"> **{brand}** deploys privileged LXC virtual servers from Discord.\n"
                "> Select a category below to browse commands and catalogs."
            )
            commands = [
                ("`/panel`", "Open your personal control panel with management buttons."),
                ("`/list`", "List your instances (including servers shared with you)."),
                ("`/info <id>`", "Show detailed information about an instance."),
                ("`/start` / `/stop` / `/restart`", "Control the power state of an instance."),
                ("`/suspend` / `/resume <id>`", "Freeze or unfreeze a running instance."),
                ("`/kill <id>`", "Force-stop an instance immediately."),
                ("`/ssh <id>`", "Show the SSH command and root password privately."),
                ("`/regen-ssh <id>`", "Rotate the root password."),
                ("`/addkey <id> <key>`", "Add an SSH public key to the instance."),
                ("`/stats <id>`", "Live CPU, memory, disk and network usage."),
                ("`/usage <id> [hours]`", "CPU/RAM usage history with sparkline trends."),
                ("`/logs <id> [lines]`", "Read recent system logs from inside the container."),
                ("`/backup` / `/backups` / `/restore`", "Create, list and restore tar backups."),
                ("`/schedule-backup <id> ...`", "Automate backups with a retention policy."),
                ("`/clone <id> [name]`", "Duplicate an instance into a new server."),
                ("`/snapshot list|create|restore|delete`", "LXC snapshots for fast rollbacks (stopped instances)."),
                ("`/ports list|add|remove`", "Publish TCP/UDP ports from an instance on the host."),
                ("`/share add|remove|list`", "Grant other members access to an instance."),
                ("`/autorestart <id> <enabled>`", "Restart automatically if the container crashes."),
                ("`/remove <id>`", "Permanently delete one of your instances."),
                ("`/quota`", "Show your resource quota usage."),
                ("`/resources`", "Show live host resource usage."),
                ("`/oslist` / `/plans`", "Browse available images and plans."),
                ("`/health`", "Check the LXC host and bot health."),
                ("`/ping` / `/uptime` / `/about`", "Bot latency, uptime and version info."),
            ]
            color = COLOR_PRIMARY
        embed = self.base(title, description, color=color)
        for cmd, desc in commands:
            _field(embed, cmd, desc, inline=False)
        if category == "user" and is_admin:
            embed.set_footer(text=f"{self.brand} • You have admin access — see the Admin category • v{VERSION}", icon_url=self.icon_url)
        return embed

    def os_catalog(self) -> discord.Embed:
        embed = self.base(
            "🐧 Operating System Catalog",
            "> Official LXC images. Use the **key** or an alias with `/deploy`.",
            color=COLOR_INFO,
        )
        for key, image in OS_CATALOG.items():
            aliases = [alias for alias, target in OS_ALIASES.items() if target == key and alias != key]
            alias_text = f"\n-# Aliases: {', '.join(f'`{a}`' for a in aliases[:4])}" if aliases else ""
            _field(embed, f"{image.emoji} {image.name}", f"**Key:** `{key}`\n{image.description}{alias_text}", inline=False)
        return embed

    def plans_catalog(self) -> discord.Embed:
        embed = self.base(
            "📦 Service Plans",
            "> Plans are presets — administrators can also deploy custom specifications.",
            color=COLOR_ACCENT,
        )
        for plan in PLANS.values():
            _field(
                embed,
                f"{plan.emoji} {plan.name}",
                f"**{plan.cpu} vCPU** • **{plan.ram_label} RAM** • **{plan.disk_gb} GB disk**\n"
                f"-# `{plan.key}` — {plan.description}",
                inline=False,
            )
        return embed

    # ------------------------------------------------------------------
    # Health / audit / misc
    # ------------------------------------------------------------------
    def health(self, checks: list[dict[str, Any]], *, lxc_version: str, db_ok: bool, bot_latency_ms: int | None = None) -> discord.Embed:
        all_ok = db_ok and all(bool(c.get("ok")) for c in checks)
        embed = self.base(
            "🩺 System Health",
            "> All checks passed — the host is ready to deploy." if all_ok else "> One or more checks need attention.",
            color=COLOR_SUCCESS if all_ok else COLOR_WARNING,
        )
        lines = [f"{'✅' if db_ok else '❌'} **Database** — {'writable' if db_ok else 'unavailable'}"]
        for check in checks:
            lines.append(f"{'✅' if check.get('ok') else '❌'} **{check.get('name')}** — {check.get('detail')}")
        _field(embed, "Checks", "\n".join(lines), inline=False)
        _field(embed, "🧱 LXC", f"`{lxc_version}`", inline=True)
        if bot_latency_ms is not None:
            _field(embed, "🏓 Gateway latency", f"`{bot_latency_ms} ms`", inline=True)
        return embed

    def audit_log(self, entries: list[dict[str, Any]], *, page: int, total_pages: int, total: int) -> discord.Embed:
        embed = self.base(
            "📜 Audit Log",
            f"> Page **{page}/{total_pages}** • **{total}** recorded action(s)",
            color=COLOR_NEUTRAL,
        )
        if not entries:
            embed.description = "> No audit entries found."
            return embed
        for row in entries:
            ts = discord_timestamp(row.get("ts"), "f")
            actor = row.get("actor_name") or f"<@{row.get('actor_id')}>" if row.get("actor_id") else "system"
            value = f"**Actor:** {actor}\n"
            if row.get("target"):
                value += f"**Target:** `{row.get('target')}`\n"
            if row.get("details"):
                value += f"-# {truncate(str(row.get('details')), 300)}"
            _field(embed, f"`#{row.get('id')}` • {row.get('action')} • {ts}", value, inline=False)
        return embed

    def quota_card(self, username: str, used: dict[str, int], limits: dict[str, int]) -> discord.Embed:
        embed = self.base(
            f"📊 Quota — {username}",
            "> Your current allocation compared with your personal limits.",
            color=COLOR_PRIMARY,
        )
        _field(embed, "🖥️ Instances", f"**{used.get('count', 0)} / {limits.get('instances', 0)}**", inline=True)
        _field(embed, "⚙️ vCPU", f"**{used.get('cpu', 0)} / {limits.get('cpu', 0)}**", inline=True)
        _field(embed, "🧠 RAM", f"**{format_mb(used.get('ram_mb', 0))} / {format_mb(limits.get('ram_mb', 0))}**", inline=True)
        _field(embed, "💾 Disk", f"**{used.get('disk_gb', 0)} / {limits.get('disk_gb', 0)} GB**", inline=False)
        return embed

    def maintenance_embed(self, enabled: bool) -> discord.Embed:
        if enabled:
            return self.warn(
                "Maintenance mode enabled",
                "> Non-admin users can no longer start, stop or deploy instances.\n"
                "> Administrators are unaffected.",
            )
        return self.ok("Maintenance mode disabled", "> Normal operations have resumed.")

    def backup_list(self, instance: dict[str, Any], backups: list[dict[str, Any]]) -> discord.Embed:
        embed = self.base(
            f"💾 Backups — {instance.get('display_name') or instance.get('name')}",
            f"> Instance `{instance.get('id')}` • **{len(backups)}** backup(s)",
            color=COLOR_INFO,
        )
        if not backups:
            embed.description += "\n\n> No backups yet. Use `/backup` to create one."
            return embed
        if len(backups) > 25:
            embed.description += f"\n> Showing the 25 most recent of **{len(backups)}** backups."
        for backup in backups[:25]:
            _field(
                embed,
                f"`{backup.get('id')}` • {format_bytes(backup.get('size_bytes', 0))}",
                f"**Created:** {discord_timestamp(backup.get('created_at'), 'R')}\n"
                f"**File:** `{truncate(str(backup.get('path', '')), 120)}`",
                inline=False,
            )
        return embed

    def forwards_list(
        self,
        instance: dict[str, Any],
        forwards: list[dict[str, Any]],
        *,
        host: str,
        max_forwards: int = 5,
        enabled: bool = True,
    ) -> discord.Embed:
        display = instance.get("display_name") or instance.get("name")
        embed = self.base(
            f"🔌 Port Forwards — {display}",
            f"> Instance `{instance.get('id')}` • **{len(forwards)}/{max(max_forwards, 0)}** custom forward(s) • Host `{host}`",
            color=COLOR_INFO,
            footer=f"{self.brand} • Port Forwards • {instance.get('id')}",
        )
        if not enabled:
            embed.description += "\n\n> ⚠️ Custom port forwarding is disabled in the bot configuration."
            return embed
        if not forwards:
            embed.description += (
                "\n\n> No custom port forwards yet. Use `/ports add` or the **Add Forward** button "
                "to publish a TCP or UDP port from this instance."
            )
            return embed
        if len(forwards) > 25:
            embed.description += f"\n> Showing the first 25 of **{len(forwards)}** forwards."
        for fwd in forwards[:25]:
            protocol = str(fwd.get("protocol") or "tcp").lower()
            icon = "🔐" if protocol == "tcp" else "📡"
            label = f"\n**Label:** {fwd.get('label')}" if fwd.get("label") else ""
            _field(
                embed,
                f"{icon} {host}:{fwd.get('public_port')} → {fwd.get('private_port')}/{protocol}",
                f"**Protocol:** `{protocol.upper()}` • **ID:** `{fwd.get('id')}`{label}\n"
                f"**Added:** {discord_timestamp(fwd.get('created_at'), 'R')}",
                inline=False,
            )
        return embed

    def snapshot_list(
        self, instance: dict[str, Any], snapshots: list[dict[str, str]]
    ) -> discord.Embed:
        display = instance.get("display_name") or instance.get("name")
        embed = self.base(
            f"📸 Snapshots — {display}",
            f"> Instance `{instance.get('id')}` • **{len(snapshots)}** snapshot(s)",
            color=COLOR_ACCENT,
            footer=f"{self.brand} • Snapshots • {instance.get('id')}",
        )
        if not snapshots:
            embed.description += (
                "\n\n> No snapshots yet. Stop the instance, then use `/snapshot create` "
                "or the **Create snapshot** button."
            )
            return embed
        if len(snapshots) > 25:
            embed.description += f"\n> Showing the first 25 of **{len(snapshots)}** snapshots."
        for snap in snapshots[:25]:
            info = snap.get("info") or "No comment"
            _field(
                embed,
                f"📸 `{snap.get('name')}`",
                f"**Comment:** {truncate(info, 300)}\n**Path:** `{truncate(snap.get('path') or '—', 160)}`",
                inline=False,
            )
        return embed

    def shares_list(
        self, instance: dict[str, Any], shares: list[dict[str, Any]]
    ) -> discord.Embed:
        display = instance.get("display_name") or instance.get("name")
        embed = self.base(
            f"🤝 Shared Access — {display}",
            f"> Instance `{instance.get('id')}` • **{len(shares)}** collaborator(s)\n"
            f"> **Owner:** <@{instance.get('owner_id')}> (`{instance.get('owner_id')}`)",
            color=COLOR_ACCENT,
            footer=f"{self.brand} • Access • {instance.get('id')}",
        )
        if not shares:
            embed.description += (
                "\n\n> This instance is private. Use `/share add` or the **Share** tool "
                "to let another member manage it."
            )
            return embed
        if len(shares) > 25:
            embed.description += f"\n> Showing the first 25 of **{len(shares)}** collaborators."
        for row in shares[:25]:
            user_id = row.get("user_id")
            _field(
                embed,
                f"👤 <@{user_id}>",
                f"**User ID:** `{user_id}`\n"
                f"**Added:** {discord_timestamp(row.get('added_at'), 'R')} • **By:** <@{row.get('added_by')}>",
                inline=False,
            )
        return embed

    def usage_history(self, instance: dict[str, Any], summary: dict[str, Any]) -> discord.Embed:
        display = instance.get("display_name") or instance.get("name")
        hours = int(summary.get("hours", 24))
        rows = summary.get("rows") or []
        embed = self.base(
            f"🕘 Usage History — {display}",
            f"> Instance `{instance.get('id')}` • last **{hours}h** • **{len(rows)}** sample(s)\n"
            "> Samples are collected in the background; trends appear after a few intervals.",
            color=COLOR_INFO,
            footer=f"{self.brand} • Usage History • {instance.get('id')}",
        )
        if not rows:
            embed.description += "\n\n> No samples recorded in this window yet."
            return embed
        cpu_series = [float(row.get("cpu_percent") or 0.0) for row in rows]
        mem_series = [float(row.get("memory_bytes") or 0.0) for row in rows]
        rx_series = [float(row.get("rx_bytes") or 0.0) for row in rows]
        tx_series = [float(row.get("tx_bytes") or 0.0) for row in rows]
        _field(
            embed,
            "🧠 CPU",
            f"`{sparkline(cpu_series, 28)}`\n"
            f"**Now:** {summary.get('cpu_last', 0.0):.1f}% • **Avg:** {summary.get('cpu_avg', 0.0):.1f}% • "
            f"**Peak:** {summary.get('cpu_peak', 0.0):.1f}%",
            inline=False,
        )
        _field(
            embed,
            "💾 Memory",
            f"`{sparkline(mem_series, 28)}`\n"
            f"**Now:** {format_bytes(summary.get('mem_last', 0))} • **Avg:** {format_bytes(summary.get('mem_avg', 0))} • "
            f"**Peak:** {format_bytes(summary.get('mem_peak', 0))}",
            inline=False,
        )
        latest = summary.get("latest") or rows[-1]
        _field(
            embed,
            "🌐 Network (latest cumulative counters)",
            f"**↓ RX:** {format_bytes(latest.get('rx_bytes', 0))} • **↑ TX:** {format_bytes(latest.get('tx_bytes', 0))}\n"
            f"-# RX trend `{sparkline(rx_series, 20)}` • TX trend `{sparkline(tx_series, 20)}`",
            inline=False,
        )
        _field(
            embed,
            "🕒 Window",
            f"**First sample:** {discord_timestamp(rows[0].get('ts'), 'R')}\n"
            f"**Latest sample:** {discord_timestamp(latest.get('ts'), 'R')}",
            inline=False,
        )
        return embed

    def log_event(
        self,
        action: str,
        actor: discord.abc.User | int | str | None = None,
        *,
        target: str | None = None,
        details: str | None = None,
        color: int = COLOR_PRIMARY,
        emoji: str = "📌",
    ) -> discord.Embed:
        if isinstance(actor, int):
            actor_text = f"<@{actor}>"
        elif actor is None:
            actor_text = "System"
        else:
            actor_text = str(actor)
        embed = self.base(f"{emoji} {action}", color=color, footer=f"{self.brand} • Audit Log")
        _field(embed, "👤 Actor", actor_text, inline=True)
        if target:
            _field(embed, "🎯 Target", target, inline=True)
        if details:
            _field(embed, "📝 Details", details, inline=False)
        return embed

    def top_instances(self, metric: str, rows: list[dict[str, Any]]) -> discord.Embed:
        embed = self.base(
            f"🏆 Top instances by {metric}",
            "> Sorted by live usage across all managed containers.",
            color=COLOR_ACCENT,
        )
        if not rows:
            embed.description += "\n\n> No running instances to measure."
            return embed
        medals = ["🥇", "🥈", "🥉"]
        for idx, row in enumerate(rows):
            medal = medals[idx] if idx < len(medals) else f"`#{idx + 1}`"
            inst = row["instance"]
            value = row.get("value", "—")
            _field(
                embed,
                f"{medal} {inst.get('display_name') or inst.get('name')} (`{inst.get('id')}`)",
                f"**Owner:** <@{inst.get('owner_id')}> • **OS:** {_os_label(inst)}\n"
                f"**{metric.title()}:** {value}",
                inline=False,
            )
        return embed

    def exec_result(self, instance: dict[str, Any], command: str, output: str, returncode: int) -> discord.Embed:
        ok = returncode == 0
        embed = self.base(
            f"{'✅' if ok else '⚠️'} Command {'finished' if ok else 'returned an error'}",
            f"> Instance `{instance.get('id')}` • exit code `{returncode}`",
            color=COLOR_SUCCESS if ok else COLOR_WARNING,
        )
        _field(embed, "Command", code_block(command, "bash"), inline=False)
        _field(embed, "Output", code_block(output or "(no output)"), inline=False)
        return embed

    def error_details(self, title: str, detail: str, *, hint: str | None = None) -> discord.Embed:
        embed = self.error(title, code_block(truncate(detail, 1800)))
        if hint:
            _field(embed, "Hint", hint, inline=False)
        return embed
