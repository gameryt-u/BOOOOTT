"""Deployment wizard and deployment progress flow."""

from __future__ import annotations

import logging
import time
from typing import Any

import discord

from ..constants import (
    COLOR_ERROR,
    COLOR_NEUTRAL,
    MAX_CPU,
    MAX_DISK_GB,
    MAX_RAM_MB,
    MIN_CPU,
    MIN_DISK_GB,
    MIN_RAM_MB,
    OS_CATALOG,
    PLANS,
    host_arch,
    resolve_os,
    resolve_plan,
)
from ..errors import DeployError, TitanCloudError
from ..utils import code_block, format_mb, truncate
from .common import BaseView, disable_items

log = logging.getLogger(__name__)


def _spec_text(cpu: int, ram_mb: int, disk_gb: int) -> str:
    return f"{cpu} vCPU • {format_mb(ram_mb)} RAM • {disk_gb} GB disk"


class DeployDoneView(BaseView):
    def __init__(self, bot: Any, instance_id: str, author_id: int) -> None:
        super().__init__(author_id, timeout=600, allow_admin=True, settings=bot.settings)
        self.bot = bot
        self.instance_id = instance_id
        btn = discord.ui.Button(label="Manage Instance", emoji="🛠️", style=discord.ButtonStyle.primary, row=0)

        async def _manage(inter: discord.Interaction) -> None:
            from .manage import build_manage_embed, build_manage_view

            inst = bot.db.get_instance(instance_id)
            if inst is None:
                await inter.response.send_message("Instance no longer exists.", ephemeral=True)
                return
            embed = await build_manage_embed(bot, inst)
            view = await build_manage_view(
                bot, inst, author_id=author_id, is_admin_view=True, back=None
            )
            view.message = inter.message
            await inter.response.edit_message(embed=embed, view=view)

        btn.callback = _manage  # type: ignore[method-assign]
        self.add_item(btn)


async def run_deploy_flow(
    interaction: discord.Interaction,
    bot: Any,
    target: Any,
    *,
    os_key: str | None,
    plan_key: str | None,
    cpu: int | None = None,
    ram_mb: int | None = None,
    disk_gb: int | None = None,
    name: str | None = None,
    expiry_days: int | None = None,
    ssh_key: str | None = None,
    already_deferred: bool = False,
) -> None:
    settings = bot.settings
    arch = settings.lxc_arch if settings.lxc_arch != "auto" else host_arch()
    image = resolve_os(os_key or "ubuntu-24.04", arch)
    plan = resolve_plan(plan_key) if plan_key and plan_key != "custom" else None
    p_cpu = cpu if cpu is not None else (plan.cpu if plan else 1)
    p_ram = ram_mb if ram_mb is not None else (plan.ram_mb if plan else 1024)
    p_disk = disk_gb if disk_gb is not None else (plan.disk_gb if plan else 10)
    started = time.monotonic()
    os_label = f"{image.emoji} {image.name}" if image else str(os_key)
    specs = _spec_text(p_cpu, p_ram, p_disk)
    target_label = getattr(target, "mention", None) or str(target)

    def progress_embed(step: int, stage: str, detail: str = "") -> discord.Embed:
        return bot.embeds.deploy_progress(
            step=step,
            total_steps=7,
            stage=stage,
            detail=detail,
            elapsed=time.monotonic() - started,
            target=target_label,
            os_label=os_label,
            specs=specs,
        )

    if not already_deferred:
        await interaction.response.send_message(
            embed=progress_embed(1, "Validating request", "Preparing deployment"),
            ephemeral=True,
        )

    if image is None:
        await interaction.edit_original_response(
            embed=bot.embeds.error(
                "Unknown operating system",
                f"`{os_key}` is not in the catalog. Use `/oslist` to see valid keys.",
            )
        )
        return
    if plan_key and plan_key != "custom" and plan is None:
        await interaction.edit_original_response(
            embed=bot.embeds.error(
                "Unknown plan",
                f"`{plan_key}` is not a valid plan. Use `/plans` to see available presets.",
            )
        )
        return

    async def on_progress(step: int, stage: str, detail: str = "") -> None:
        try:
            await interaction.edit_original_response(embed=progress_embed(step, stage, detail))
        except Exception:
            log.debug("Could not update deploy progress", exc_info=True)

    try:
        instance, ssh_command, password, warnings = await bot.deployer.deploy(
            interaction.user,
            target,
            image,
            plan,
            cpu=cpu,
            ram_mb=ram_mb,
            disk_gb=disk_gb,
            name=name,
            expiry_days=expiry_days,
            ssh_key=ssh_key,
            guild_id=int(interaction.guild_id or 0),
            progress=on_progress,
        )
    except DeployError as exc:
        desc = f"> **{exc.message}**"
        if exc.detail:
            desc += "\n" + code_block(truncate(exc.detail, 900))
        await interaction.edit_original_response(
            embed=bot.embeds.error(f"Deployment failed — {exc.stage}", desc)
        )
        await bot.audit.log(
            "Deployment failed",
            interaction.user,
            target=target_label,
            details=f"{exc.stage}: {exc.message}"[:400],
            color=COLOR_ERROR,
            emoji="💥",
        )
        return
    except TitanCloudError as exc:
        await interaction.edit_original_response(
            embed=bot.embeds.error("Deployment failed", str(exc))
        )
        await bot.audit.log(
            "Deployment rejected",
            interaction.user,
            target=target_label,
            details=str(exc)[:400],
            color=COLOR_ERROR,
            emoji="🚫",
        )
        return
    except Exception as exc:  # pragma: no cover - defensive
        log.exception("Unexpected deployment error")
        await interaction.edit_original_response(
            embed=bot.embeds.error("Unexpected error", truncate(str(exc), 1000))
        )
        return

    # Deliver credentials to the owner.
    dm_embed = bot.embeds.credentials_dm(instance, ssh_command, password)
    delivered = await bot.audit.notify(target, dm_embed)
    if not delivered:
        owner = bot.get_user(int(target.id)) or target
        delivered = await bot.audit.notify(owner, dm_embed)
    if not delivered:
        warnings.append("Could not DM the owner — share the credentials from this panel securely.")

    await bot.audit.log(
        "Instance deployed",
        interaction.user,
        target=f"`{instance['id']}` ({instance['name']}) → <@{instance['owner_id']}>",
        details=f"{image.name} • {specs} • port {instance.get('ssh_port')}",
        color=0x2ECC71,
        emoji="🚀",
    )

    final_embed = bot.embeds.deploy_success(
        instance, ssh_command, password, warnings=warnings, host=bot.network.public_host
    )
    view = DeployDoneView(bot, str(instance["id"]), interaction.user.id)
    try:
        await interaction.edit_original_response(embed=final_embed, view=view)
        view.message = await interaction.original_response()
    except Exception:
        log.debug("Could not attach manage button to deploy result", exc_info=True)


class CustomSpecsModal(discord.ui.Modal, title="Custom Specifications"):
    cpu_input = discord.ui.TextInput(label="vCPU cores", default="2", placeholder="1 – 8", max_length=3)
    ram_input = discord.ui.TextInput(label="RAM (MB)", default="2048", placeholder="256 – 16384", max_length=6)
    disk_input = discord.ui.TextInput(label="Disk (GB, soft quota)", default="20", placeholder="5 – 200", max_length=4)

    def __init__(self, wizard: DeployWizardView) -> None:
        super().__init__(timeout=120)
        self.wizard = wizard
        if wizard.custom_specs:
            cpu, ram, disk = wizard.custom_specs
            self.cpu_input.default = str(cpu)
            self.ram_input.default = str(ram)
            self.disk_input.default = str(disk)
        elif wizard.plan is not None:
            self.cpu_input.default = str(wizard.plan.cpu)
            self.ram_input.default = str(wizard.plan.ram_mb)
            self.disk_input.default = str(wizard.plan.disk_gb)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        settings = self.wizard.bot.settings
        try:
            cpu = int(str(self.cpu_input.value).strip())
            ram = int(str(self.ram_input.value).strip())
            disk = int(str(self.disk_input.value).strip())
        except ValueError:
            await interaction.response.send_message(
                embed=self.wizard.bot.embeds.error("Invalid numbers", "CPU, RAM and disk must be whole numbers."),
                ephemeral=True,
            )
            return
        max_cpu = min(MAX_CPU, settings.max_cpu_per_instance)
        max_ram = min(MAX_RAM_MB, settings.max_ram_mb_per_instance)
        max_disk = min(MAX_DISK_GB, settings.max_disk_gb_per_instance)
        if not (MIN_CPU <= cpu <= max_cpu and MIN_RAM_MB <= ram <= max_ram and MIN_DISK_GB <= disk <= max_disk):
            await interaction.response.send_message(
                embed=self.wizard.bot.embeds.error(
                    "Out of range",
                    f"CPU must be {MIN_CPU}–{max_cpu} vCPU, RAM {MIN_RAM_MB}–{max_ram} MB, disk {MIN_DISK_GB}–{max_disk} GB.",
                ),
                ephemeral=True,
            )
            return
        self.wizard.custom_specs = (cpu, ram, disk)
        self.wizard.plan_key = "custom"
        self.wizard.plan = None
        try:
            await interaction.response.edit_message(embed=self.wizard.build_embed(), view=self.wizard)
        except discord.HTTPException:
            log.debug("Could not edit wizard via modal response; falling back to message edit", exc_info=True)
            if not interaction.response.is_done():
                try:
                    await interaction.response.defer()
                except discord.HTTPException:
                    pass
            if interaction.message is not None:
                try:
                    await interaction.message.edit(embed=self.wizard.build_embed(), view=self.wizard)
                except discord.HTTPException:
                    log.debug("Could not refresh deploy wizard after custom specs", exc_info=True)


class DeployWizardView(BaseView):
    def __init__(
        self,
        bot: Any,
        author_id: int,
        target: Any = None,
        *,
        initial_os: str | None = None,
        initial_plan: str | None = None,
        name: str | None = None,
        expiry_days: int | None = None,
        ssh_key: str | None = None,
    ) -> None:
        super().__init__(author_id, timeout=600, allow_admin=False, settings=bot.settings)
        self.bot = bot
        self.target = target
        self.name = name
        self.expiry_days = expiry_days
        self.ssh_key = ssh_key
        self.arch = bot.settings.lxc_arch if bot.settings.lxc_arch != "auto" else host_arch()
        self.os_key = (resolve_os(initial_os, self.arch).key if resolve_os(initial_os, self.arch) else "ubuntu-24.04")
        plan = resolve_plan(initial_plan)
        self.plan = plan if plan is not None else PLANS["small"]
        self.plan_key = self.plan.key
        self.custom_specs: tuple[int, int, int] | None = None

        # Row 0: user selector (when no target was supplied)
        self.user_select: discord.ui.UserSelect | None = None
        if self.target is None:
            self.user_select = discord.ui.UserSelect(placeholder="1️⃣ Select the recipient…", row=0, min_values=1, max_values=1)
            self.user_select.callback = self._on_user  # type: ignore[method-assign]
            self.add_item(self.user_select)

        # Row 1: OS selector
        self.os_select = discord.ui.Select(
            placeholder="2️⃣ Choose an operating system…",
            row=1,
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(
                    label=truncate(image.name, 100),
                    value=image.key,
                    description=truncate(image.description, 100),
                    emoji=image.emoji,
                    default=image.key == self.os_key,
                )
                for image in OS_CATALOG.values()
            ],
        )
        self.os_select.callback = self._on_os  # type: ignore[method-assign]
        self.add_item(self.os_select)

        # Row 2: plan selector
        self.plan_select = discord.ui.Select(
            placeholder="3️⃣ Choose a plan…",
            row=2,
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(
                    label=f"{p.name} — {p.cpu} vCPU / {p.ram_label} / {p.disk_gb} GB",
                    value=p.key,
                    description=truncate(p.description, 100),
                    emoji=p.emoji,
                    default=p.key == self.plan_key,
                )
                for p in PLANS.values()
            ],
        )
        self.plan_select.callback = self._on_plan  # type: ignore[method-assign]
        self.add_item(self.plan_select)

        # Row 3: actions
        self.custom_btn = discord.ui.Button(label="Custom Specs", emoji="🎚️", style=discord.ButtonStyle.secondary, row=3)
        self.deploy_btn = discord.ui.Button(
            label="Deploy Server", emoji="🚀", style=discord.ButtonStyle.success, row=3, disabled=self.target is None
        )
        self.cancel_btn = discord.ui.Button(label="Cancel", emoji="✖️", style=discord.ButtonStyle.secondary, row=3)
        self.custom_btn.callback = self._open_custom  # type: ignore[method-assign]
        self.deploy_btn.callback = self._deploy  # type: ignore[method-assign]
        self.cancel_btn.callback = self._cancel  # type: ignore[method-assign]
        self.add_item(self.custom_btn)
        self.add_item(self.deploy_btn)
        self.add_item(self.cancel_btn)

    # ------------------------------------------------------------------
    def current_specs(self) -> tuple[int, int, int]:
        if self.custom_specs:
            return self.custom_specs
        if self.plan is not None:
            return self.plan.cpu, self.plan.ram_mb, self.plan.disk_gb
        return 1, 1024, 10

    def _sync_defaults(self) -> None:
        for option in self.os_select.options:
            option.default = option.value == self.os_key
        for option in self.plan_select.options:
            option.default = option.value == self.plan_key and self.custom_specs is None
        self.deploy_btn.disabled = self.target is None

    def build_embed(self) -> discord.Embed:
        settings = self.bot.settings
        embed = self.bot.embeds.base(
            "🚀 Deployment Wizard",
            "> Choose the recipient, operating system and plan, then press **Deploy Server**.",
        )
        embed.add_field(
            name="👤 Recipient",
            value=self.target.mention if self.target is not None else "-# Select a user below",
            inline=True,
        )
        image = resolve_os(self.os_key, self.arch)
        embed.add_field(
            name="🐧 Operating System",
            value=f"{image.emoji} **{image.name}**\n-# `{image.key}`" if image else f"`{self.os_key}`",
            inline=True,
        )
        cpu, ram, disk = self.current_specs()
        if self.plan_key == "custom" or self.custom_specs:
            plan_text = "🎚️ **Custom**"
        else:
            plan = self.plan
            plan_text = f"{plan.emoji} **{plan.name}**" if plan else "—"
        embed.add_field(name="📦 Plan", value=plan_text, inline=True)
        embed.add_field(name="⚙️ Specifications", value=f"**{_spec_text(cpu, ram, disk)}**", inline=False)
        expiry = self.expiry_days
        if expiry is None:
            expiry_text = (
                f"{settings.default_expiry_days} day(s) (default)" if settings.enable_expiry and settings.default_expiry_days else "Never"
            )
        else:
            expiry_text = "Never" if int(expiry) == 0 else f"{int(expiry)} day(s)"
        embed.add_field(name="📅 Expiry", value=expiry_text, inline=True)
        embed.add_field(name="🔑 SSH key", value="Provided" if self.ssh_key else "Password only", inline=True)
        embed.add_field(
            name="📌 Notes",
            value="-# Privileged LXC container • soft disk quota • SSH port-forward on the host",
            inline=False,
        )
        embed.set_footer(text=f"{settings.brand} • Deploy Wizard • Step 1 of 1", icon_url=self.bot.embeds.icon_url)
        return embed

    # ------------------------------------------------------------------
    async def _on_user(self, interaction: discord.Interaction) -> None:
        selected = self.user_select.values[0] if self.user_select else None
        if selected is None:
            await interaction.response.defer()
            return
        if getattr(selected, "bot", False):
            await interaction.response.send_message(
                embed=self.bot.embeds.error("Invalid recipient", "Bots cannot own instances."), ephemeral=True
            )
            return
        self.target = selected
        self._sync_defaults()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _on_os(self, interaction: discord.Interaction) -> None:
        self.os_key = self.os_select.values[0]
        self._sync_defaults()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _on_plan(self, interaction: discord.Interaction) -> None:
        self.plan_key = self.plan_select.values[0]
        self.plan = PLANS.get(self.plan_key)
        self.custom_specs = None
        self._sync_defaults()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def _open_custom(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(CustomSpecsModal(self))

    async def _cancel(self, interaction: discord.Interaction) -> None:
        disable_items(self)
        self.stop()
        await interaction.response.edit_message(
            embed=self.bot.embeds.base("Deployment cancelled", "> No changes were made.", color=COLOR_NEUTRAL),
            view=self,
        )

    async def _deploy(self, interaction: discord.Interaction) -> None:
        if self.target is None:
            await interaction.response.send_message(
                embed=self.bot.embeds.warn("Pick a recipient", "Select the user who should receive the server first."),
                ephemeral=True,
            )
            return
        cpu, ram, disk = self.current_specs()
        disable_items(self)
        self.stop()
        await interaction.response.defer()
        await run_deploy_flow(
            interaction,
            self.bot,
            self.target,
            os_key=self.os_key,
            plan_key=self.plan_key if self.plan_key != "custom" else None,
            cpu=cpu if self.plan_key == "custom" else None,
            ram_mb=ram if self.plan_key == "custom" else None,
            disk_gb=disk if self.plan_key == "custom" else None,
            name=self.name,
            expiry_days=self.expiry_days,
            ssh_key=self.ssh_key,
            already_deferred=True,
        )


async def send_deploy_wizard(
    interaction: discord.Interaction,
    bot: Any,
    target: Any = None,
    *,
    initial_os: str | None = None,
    initial_plan: str | None = None,
    name: str | None = None,
    expiry_days: int | None = None,
    ssh_key: str | None = None,
) -> None:
    view = DeployWizardView(
        bot,
        interaction.user.id,
        target,
        initial_os=initial_os,
        initial_plan=initial_plan,
        name=name,
        expiry_days=expiry_days,
        ssh_key=ssh_key,
    )
    embed = view.build_embed()
    if interaction.response.is_done():
        msg = await interaction.followup.send(embed=embed, view=view, ephemeral=True, wait=True)
    else:
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        msg = await interaction.original_response()
    view.message = msg
