"""Static catalogs and presentation constants used across Titancloud."""

from __future__ import annotations

import platform
from dataclasses import dataclass
from typing import Final

VERSION: Final = "2.2.0"
BRAND: Final = "Titancloud"
TAGLINE: Final = "Privileged LXC Virtual Private Servers"
CONTAINER_PREFIX: Final = "vps-"
DEFAULT_PREFIX_LENGTH: Final = 6

# ---------------------------------------------------------------------------
# Colours
# ---------------------------------------------------------------------------
COLOR_PRIMARY: Final = 0x6C5CE7
COLOR_ACCENT: Final = 0xA29BFE
COLOR_SUCCESS: Final = 0x2ECC71
COLOR_WARNING: Final = 0xF1C40F
COLOR_ERROR: Final = 0xE74C3C
COLOR_INFO: Final = 0x3498DB
COLOR_NEUTRAL: Final = 0x95A5A6
COLOR_DARK: Final = 0x23272A

STATUS_META: Final[dict[str, dict[str, object]]] = {
    "running": {"emoji": "🟢", "label": "Online", "color": COLOR_SUCCESS},
    "stopped": {"emoji": "🔴", "label": "Offline", "color": COLOR_ERROR},
    "frozen": {"emoji": "🧊", "label": "Suspended", "color": COLOR_INFO},
    "deploying": {"emoji": "🟡", "label": "Deploying", "color": COLOR_WARNING},
    "deleting": {"emoji": "🗑️", "label": "Deleting", "color": COLOR_ERROR},
    "error": {"emoji": "⚠️", "label": "Error", "color": COLOR_WARNING},
    "unknown": {"emoji": "⚪", "label": "Unknown", "color": COLOR_NEUTRAL},
}

# ---------------------------------------------------------------------------
# Plans
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Plan:
    key: str
    name: str
    cpu: int
    ram_mb: int
    disk_gb: int
    emoji: str
    description: str

    @property
    def ram_label(self) -> str:
        if self.ram_mb >= 1024:
            value = self.ram_mb / 1024
            return f"{value:g} GB"
        return f"{self.ram_mb} MB"


PLANS: Final[dict[str, Plan]] = {
    "nano": Plan("nano", "Nano", 1, 512, 5, "🌱", "A tiny box for bots and light tests."),
    "micro": Plan("micro", "Micro", 1, 1024, 10, "🔹", "Small services, panels and monitors."),
    "small": Plan("small", "Small", 2, 2048, 20, "🔷", "A balanced everyday development VPS."),
    "medium": Plan("medium", "Medium", 2, 4096, 40, "🔶", "Heavier builds, databases and game bots."),
    "large": Plan("large", "Large", 4, 8192, 80, "🚀", "Production-style workloads with headroom."),
    "xl": Plan("xl", "XL", 8, 16384, 160, "🛰️", "Dedicated-grade power for demanding apps."),
}

PLAN_ALIASES: Final[dict[str, str]] = {
    "n": "nano",
    "m": "micro",
    "s": "small",
    "med": "medium",
    "l": "large",
    "x": "xl",
    "custom": "custom",
}

# ---------------------------------------------------------------------------
# Operating system catalog
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class OSImage:
    key: str
    name: str
    distro: str
    release: str
    emoji: str
    family: str
    description: str
    arch: str = "amd64"

    @property
    def slug(self) -> str:
        return f"{self.distro}/{self.release}"


OS_CATALOG: Final[dict[str, OSImage]] = {
    "ubuntu-24.04": OSImage(
        "ubuntu-24.04", "Ubuntu 24.04 LTS", "ubuntu", "noble", "🟠", "debian",
        "Long-term support, excellent documentation and the widest ecosystem.",
    ),
    "ubuntu-22.04": OSImage(
        "ubuntu-22.04", "Ubuntu 22.04 LTS", "ubuntu", "jammy", "🟠", "debian",
        "Battle-tested LTS release with maximum third-party compatibility.",
    ),
    "debian-12": OSImage(
        "debian-12", "Debian 12 Bookworm", "debian", "bookworm", "🦕", "debian",
        "Rock-solid stability with a huge, well-maintained package repository.",
    ),
    "debian-13": OSImage(
        "debian-13", "Debian 13 Trixie", "debian", "trixie", "🦕", "debian",
        "The newest Debian stable branch with refreshed toolchains.",
    ),
    "alpine-3.21": OSImage(
        "alpine-3.21", "Alpine Linux 3.21", "alpine", "3.21", "⛰️", "alpine",
        "Ultra-lightweight, security-focused and perfect for small services.",
    ),
    "alpine-3.20": OSImage(
        "alpine-3.20", "Alpine Linux 3.20", "alpine", "3.20", "⛰️", "alpine",
        "Lightweight musl-based distribution with a minimal footprint.",
    ),
    "archlinux": OSImage(
        "archlinux", "Arch Linux", "archlinux", "current", "🎯", "arch",
        "Rolling release with bleeding-edge software and the AUR.",
    ),
    "kali": OSImage(
        "kali", "Kali Linux", "kali", "current", "💣", "debian",
        "Security auditing and penetration-testing toolkit.",
    ),
    "fedora-42": OSImage(
        "fedora-42", "Fedora 42", "fedora", "42", "🎩", "fedora",
        "Modern packages, SELinux and a fast-moving upstream ecosystem.",
    ),
    "fedora-41": OSImage(
        "fedora-41", "Fedora 41", "fedora", "41", "🎩", "fedora",
        "Previous Fedora release for compatibility with older tooling.",
    ),
    "rocky-9": OSImage(
        "rocky-9", "Rocky Linux 9", "rockylinux", "9", "🪨", "fedora",
        "Enterprise-grade RHEL-compatible distribution with long support.",
    ),
    "alma-9": OSImage(
        "alma-9", "AlmaLinux 9", "almalinux", "9", "🌟", "fedora",
        "Community-owned RHEL-compatible operating system.",
    ),
    "opensuse-15.6": OSImage(
        "opensuse-15.6", "openSUSE Leap 15.6", "opensuse", "15.6", "🦎", "suse",
        "Stable enterprise Linux with YaST and the OBS ecosystem.",
    ),
    "voidlinux": OSImage(
        "voidlinux", "Void Linux", "voidlinux", "current", "🌑", "void",
        "Independent, rolling-release distribution with runit.",
    ),
}

OS_ALIASES: Final[dict[str, str]] = {
    "ubuntu": "ubuntu-24.04",
    "ubuntu24": "ubuntu-24.04",
    "ubuntu2404": "ubuntu-24.04",
    "noble": "ubuntu-24.04",
    "ubuntu22": "ubuntu-22.04",
    "ubuntu2204": "ubuntu-22.04",
    "jammy": "ubuntu-22.04",
    "debian": "debian-12",
    "debian12": "debian-12",
    "bookworm": "debian-12",
    "debian13": "debian-13",
    "trixie": "debian-13",
    "alpine": "alpine-3.21",
    "alpine3.21": "alpine-3.21",
    "alpine3.20": "alpine-3.20",
    "arch": "archlinux",
    "archlinux": "archlinux",
    "kali": "kali",
    "fedora": "fedora-42",
    "fedora42": "fedora-42",
    "fedora41": "fedora-41",
    "rocky": "rocky-9",
    "rockylinux": "rocky-9",
    "alma": "alma-9",
    "almalinux": "alma-9",
    "opensuse": "opensuse-15.6",
    "leap": "opensuse-15.6",
    "void": "voidlinux",
    "voidlinux": "voidlinux",
}


def host_arch() -> str:
    """Return the LXC architecture name for the current host."""

    machine = platform.machine().lower()
    return {
        "x86_64": "amd64",
        "amd64": "amd64",
        "aarch64": "arm64",
        "arm64": "arm64",
        "i386": "i386",
        "i686": "i386",
        "armv7l": "armhf",
        "ppc64le": "ppc64el",
        "s390x": "s390x",
        "riscv64": "riscv64",
    }.get(machine, "amd64")


def resolve_os(value: str | None, arch: str | None = None) -> OSImage | None:
    """Resolve an OS key or alias into a catalog entry."""

    if not value:
        return None
    key = value.strip().lower()
    key = OS_ALIASES.get(key, key)
    image = OS_CATALOG.get(key)
    if image is None:
        return None
    if arch and arch not in ("auto", image.arch):
        return OSImage(
            image.key,
            image.name,
            image.distro,
            image.release,
            image.emoji,
            image.family,
            image.description,
            arch,
        )
    return image


def resolve_plan(value: str | None) -> Plan | None:
    if not value:
        return None
    key = value.strip().lower()
    key = PLAN_ALIASES.get(key, key)
    return PLANS.get(key)


# ---------------------------------------------------------------------------
# Hard limits
# ---------------------------------------------------------------------------
MIN_CPU: Final = 1
MAX_CPU: Final = 16
MIN_RAM_MB: Final = 256
MAX_RAM_MB: Final = 32768
MIN_DISK_GB: Final = 5
MAX_DISK_GB: Final = 500

CPU_PERIOD: Final = 100_000  # microseconds
PIDS_LIMIT: Final = 2048

BACKUP_KEEP_DEFAULT: Final = 3
