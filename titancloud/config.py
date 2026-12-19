"""Environment driven configuration for Titancloud."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:  # python-dotenv is optional at import time (useful for tests)
    from dotenv import load_dotenv
except Exception:  # pragma: no cover - fallback path
    load_dotenv = None  # type: ignore[assignment]


BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    if load_dotenv is not None:
        load_dotenv(path, override=False)
        return
    # Minimal fallback parser so the bot still starts without python-dotenv.
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _int(name: str, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
    raw = _env(name)
    try:
        value = int(raw) if raw else default
    except ValueError:
        value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def _float(name: str, default: float, minimum: float | None = None, maximum: float | None = None) -> float:
    raw = _env(name)
    try:
        value = float(raw) if raw else default
    except ValueError:
        value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def _bool(name: str, default: bool) -> bool:
    raw = _env(name)
    if not raw:
        return default
    return raw.lower() in {"1", "true", "yes", "y", "on"}


def _id_list(name: str) -> tuple[int, ...]:
    ids: list[int] = []
    for chunk in _env(name).replace(";", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            ids.append(int(chunk))
        except ValueError:
            continue
    return tuple(dict.fromkeys(ids))


def _abs_path(raw: str, base_dir: Path, default: str) -> Path:
    value = raw or default
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    return path


@dataclass(slots=True)
class Settings:
    # Discord
    token: str = ""
    guild_id: int = 0
    admin_role_ids: tuple[int, ...] = field(default_factory=tuple)
    superuser_ids: tuple[int, ...] = field(default_factory=tuple)
    log_channel_id: int = 0
    announce_channel_id: int = 0

    # Networking
    public_host: str = ""
    bridge: str = "lxcbr0"
    port_range_start: int = 20000
    port_range_end: int = 40000
    enable_tmate: bool = False
    enable_port_forwards: bool = True
    max_forwards_per_instance: int = 5

    # Storage / paths
    lxc_path: Path = Path("/var/lib/lxc")
    lxc_arch: str = "auto"
    db_path: Path = Path("/var/lib/titancloud/titancloud.db")
    backup_dir: Path = Path("/var/backups/titancloud")
    backup_keep: int = 3
    backup_max_age_days: int = 30

    # Limits
    max_instances_per_user: int = 2
    max_instances_total: int = 12
    max_user_cpu: int = 8
    max_user_ram_mb: int = 8192
    max_user_disk_gb: int = 100
    max_cpu_per_instance: int = 8
    max_ram_mb_per_instance: int = 16384
    max_disk_gb_per_instance: int = 200
    min_free_disk_gb: int = 3
    overcommit_ram: float = 1.0
    overcommit_cpu: float = 1.5

    # Expiry / monitoring
    enable_expiry: bool = True
    default_expiry_days: int = 30
    expiry_grace_hours: int = 24
    expiry_warn_hours: int = 24
    enforce_disk_quota: bool = True
    disk_warn_percent: int = 90
    disk_stop_percent: int = 115
    monitor_interval: int = 60
    network_sync_interval: int = 300
    disk_check_interval: int = 900
    backup_check_interval: int = 900
    autoheal_cooldown_minutes: int = 15
    enable_metrics: bool = True
    metrics_interval: int = 300
    metrics_retention_days: int = 7

    # Behaviour
    allow_exec: bool = True
    provision_update: bool = False
    provision_timeout: int = 900
    brand: str = "Titancloud"
    support_url: str = ""
    log_level: str = "INFO"
    log_dir: Path = Path("logs")

    def ensure_directories(self) -> None:
        for path in (self.db_path.parent, self.backup_dir, self.log_dir):
            try:
                path.mkdir(parents=True, exist_ok=True)
            except OSError:
                # Paths are validated again when the related feature is used.
                pass


def load_settings(base_dir: Path | None = None) -> Settings:
    """Read settings from the environment / .env file."""

    root = Path(base_dir) if base_dir else BASE_DIR
    _load_dotenv(root / ".env")

    settings = Settings(
        token=_env("DISCORD_TOKEN") or _env("TOKEN"),
        guild_id=_int("GUILD_ID", 0),
        admin_role_ids=_id_list("ADMIN_ROLE_IDS") or _id_list("ADMIN_ROLE_ID"),
        superuser_ids=_id_list("SUPERUSER_IDS"),
        log_channel_id=_int("LOG_CHANNEL_ID", 0) or _int("LOGS_CHANNEL_ID", 0),
        announce_channel_id=_int("ANNOUNCE_CHANNEL_ID", 0),
        public_host=_env("PUBLIC_HOST"),
        bridge=_env("BRIDGE", "lxcbr0") or "lxcbr0",
        port_range_start=_int("PORT_RANGE_START", 20000, 1024, 65000),
        port_range_end=_int("PORT_RANGE_END", 40000, 1024, 65535),
        enable_tmate=_bool("ENABLE_TMATE", False),
        enable_port_forwards=_bool("ENABLE_PORT_FORWARDS", True),
        max_forwards_per_instance=_int("MAX_FORWARDS_PER_INSTANCE", 5, 0, 50),
        lxc_path=_abs_path(_env("LXC_PATH"), root, "/var/lib/lxc"),
        lxc_arch=_env("LXC_ARCH", "auto") or "auto",
        db_path=_abs_path(_env("DB_PATH"), root, "/var/lib/titancloud/titancloud.db"),
        backup_dir=_abs_path(_env("BACKUP_DIR"), root, "/var/backups/titancloud"),
        backup_keep=_int("BACKUP_KEEP", 3, 1, 20),
        backup_max_age_days=_int("BACKUP_MAX_AGE_DAYS", 30, 0, 3650),
        max_instances_per_user=_int("MAX_INSTANCES_PER_USER", 2, 1, 100),
        max_instances_total=_int("MAX_INSTANCES_TOTAL", 12, 1, 500),
        max_user_cpu=_int("MAX_USER_CPU", 8, 1, 512),
        max_user_ram_mb=_int("MAX_USER_RAM_MB", 8192, 256, 2_000_000),
        max_user_disk_gb=_int("MAX_USER_DISK_GB", 100, 5, 100_000),
        max_cpu_per_instance=_int("MAX_CPU_PER_INSTANCE", 8, 1, 128),
        max_ram_mb_per_instance=_int("MAX_RAM_MB_PER_INSTANCE", 16384, 256, 1_000_000),
        max_disk_gb_per_instance=_int("MAX_DISK_GB_PER_INSTANCE", 200, 5, 100_000),
        min_free_disk_gb=_int("MIN_FREE_DISK_GB", 3, 1, 1000),
        overcommit_ram=_float("OVERCOMMIT_RAM", 1.0, 0.25, 4.0),
        overcommit_cpu=_float("OVERCOMMIT_CPU", 1.5, 0.25, 8.0),
        enable_expiry=_bool("ENABLE_EXPIRY", True),
        default_expiry_days=_int("DEFAULT_EXPIRY_DAYS", 30, 0, 3650),
        expiry_grace_hours=_int("EXPIRY_GRACE_HOURS", 24, 0, 8760),
        expiry_warn_hours=_int("EXPIRY_WARN_HOURS", 24, 1, 720),
        enforce_disk_quota=_bool("ENFORCE_DISK_QUOTA", True),
        disk_warn_percent=_int("DISK_WARN_PERCENT", 90, 50, 100),
        disk_stop_percent=_int("DISK_STOP_PERCENT", 115, 100, 300),
        monitor_interval=_int("MONITOR_INTERVAL", 60, 20, 3600),
        network_sync_interval=_int("NETWORK_SYNC_INTERVAL", 300, 30, 86400),
        disk_check_interval=_int("DISK_CHECK_INTERVAL", 900, 60, 86400),
        backup_check_interval=_int("BACKUP_CHECK_INTERVAL", 900, 60, 86400),
        autoheal_cooldown_minutes=_int("AUTOHEAL_COOLDOWN_MINUTES", 15, 1, 1440),
        enable_metrics=_bool("ENABLE_METRICS", True),
        metrics_interval=_int("METRICS_INTERVAL", 300, 60, 86400),
        metrics_retention_days=_int("METRICS_RETENTION_DAYS", 7, 1, 365),
        allow_exec=_bool("ALLOW_EXEC", True),
        provision_update=_bool("PROVISION_UPDATE", False),
        provision_timeout=_int("PROVISION_TIMEOUT", 900, 120, 7200),
        brand=_env("BRAND_NAME", "Titancloud") or "Titancloud",
        support_url=_env("SUPPORT_URL"),
        log_level=_env("LOG_LEVEL", "INFO").upper() or "INFO",
        log_dir=_abs_path(_env("LOG_DIR"), root, "logs"),
    )

    if settings.port_range_end <= settings.port_range_start:
        settings.port_range_end = settings.port_range_start + 1000
    return settings
