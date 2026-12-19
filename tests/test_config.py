"""Tests for environment-driven configuration loading."""

from __future__ import annotations

from titancloud.config import Settings, load_settings

ENV_KEYS = [
    "DISCORD_TOKEN",
    "TOKEN",
    "GUILD_ID",
    "ADMIN_ROLE_IDS",
    "ADMIN_ROLE_ID",
    "SUPERUSER_IDS",
    "LOG_CHANNEL_ID",
    "LOGS_CHANNEL_ID",
    "ANNOUNCE_CHANNEL_ID",
    "PUBLIC_HOST",
    "BRIDGE",
    "PORT_RANGE_START",
    "PORT_RANGE_END",
    "ENABLE_TMATE",
    "LXC_PATH",
    "LXC_ARCH",
    "DB_PATH",
    "BACKUP_DIR",
    "BACKUP_KEEP",
    "BACKUP_MAX_AGE_DAYS",
    "MAX_INSTANCES_PER_USER",
    "MAX_INSTANCES_TOTAL",
    "MAX_USER_CPU",
    "MAX_USER_RAM_MB",
    "MAX_USER_DISK_GB",
    "MAX_CPU_PER_INSTANCE",
    "MAX_RAM_MB_PER_INSTANCE",
    "MAX_DISK_GB_PER_INSTANCE",
    "MIN_FREE_DISK_GB",
    "OVERCOMMIT_RAM",
    "OVERCOMMIT_CPU",
    "ENABLE_EXPIRY",
    "DEFAULT_EXPIRY_DAYS",
    "EXPIRY_GRACE_HOURS",
    "EXPIRY_WARN_HOURS",
    "ENFORCE_DISK_QUOTA",
    "DISK_WARN_PERCENT",
    "DISK_STOP_PERCENT",
    "MONITOR_INTERVAL",
    "NETWORK_SYNC_INTERVAL",
    "DISK_CHECK_INTERVAL",
    "ALLOW_EXEC",
    "PROVISION_UPDATE",
    "PROVISION_TIMEOUT",
    "BRAND_NAME",
    "SUPPORT_URL",
    "LOG_LEVEL",
    "LOG_DIR",
]


def _clean_env(monkeypatch):
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_defaults_without_env(tmp_path, monkeypatch):
    _clean_env(monkeypatch)
    settings = load_settings(base_dir=tmp_path)
    assert isinstance(settings, Settings)
    assert settings.token == ""
    assert settings.guild_id == 0
    assert settings.admin_role_ids == () and settings.superuser_ids == ()
    assert settings.bridge == "lxcbr0"
    assert settings.port_range_start == 20000 and settings.port_range_end == 40000
    assert settings.enable_tmate is False
    assert settings.lxc_arch == "auto"
    assert settings.backup_keep == 3
    assert settings.max_instances_per_user == 2
    assert settings.enable_expiry is True and settings.default_expiry_days == 30
    assert settings.enforce_disk_quota is True
    assert settings.monitor_interval == 60 and settings.network_sync_interval == 300 and settings.disk_check_interval == 900
    assert settings.allow_exec is True and settings.provision_update is False
    assert settings.brand == "Titancloud"
    assert settings.log_level == "INFO"
    # Relative defaults are anchored at the project/base directory; absolute defaults stay absolute.
    assert settings.log_dir == tmp_path / "logs"
    assert settings.backup_dir.name == "titancloud" and settings.backup_dir.is_absolute()


def test_custom_env_values(tmp_path, monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.setenv("DISCORD_TOKEN", "  secret-token  ")
    monkeypatch.setenv("GUILD_ID", "1234567890")
    monkeypatch.setenv("ADMIN_ROLE_IDS", "11, 22, bad, 11;33")
    monkeypatch.setenv("SUPERUSER_IDS", "99")
    monkeypatch.setenv("LOG_CHANNEL_ID", "555")
    monkeypatch.setenv("ANNOUNCE_CHANNEL_ID", "556")
    monkeypatch.setenv("PUBLIC_HOST", "vps.example.com")
    monkeypatch.setenv("BRIDGE", "br-custom")
    monkeypatch.setenv("PORT_RANGE_START", "30000")
    monkeypatch.setenv("PORT_RANGE_END", "31000")
    monkeypatch.setenv("ENABLE_TMATE", "yes")
    monkeypatch.setenv("LXC_PATH", str(tmp_path / "lxc"))
    monkeypatch.setenv("DB_PATH", "data/custom.db")
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "bk"))
    monkeypatch.setenv("BACKUP_KEEP", "9")
    monkeypatch.setenv("BACKUP_MAX_AGE_DAYS", "7")
    monkeypatch.setenv("MAX_INSTANCES_PER_USER", "5")
    monkeypatch.setenv("MAX_INSTANCES_TOTAL", "50")
    monkeypatch.setenv("MAX_USER_CPU", "16")
    monkeypatch.setenv("MAX_USER_RAM_MB", "32768")
    monkeypatch.setenv("MAX_USER_DISK_GB", "500")
    monkeypatch.setenv("MAX_CPU_PER_INSTANCE", "6")
    monkeypatch.setenv("MAX_RAM_MB_PER_INSTANCE", "12288")
    monkeypatch.setenv("MAX_DISK_GB_PER_INSTANCE", "150")
    monkeypatch.setenv("MIN_FREE_DISK_GB", "10")
    monkeypatch.setenv("OVERCOMMIT_RAM", "1.5")
    monkeypatch.setenv("OVERCOMMIT_CPU", "2.5")
    monkeypatch.setenv("ENABLE_EXPIRY", "false")
    monkeypatch.setenv("DEFAULT_EXPIRY_DAYS", "14")
    monkeypatch.setenv("EXPIRY_GRACE_HOURS", "48")
    monkeypatch.setenv("EXPIRY_WARN_HOURS", "12")
    monkeypatch.setenv("ENFORCE_DISK_QUOTA", "off")
    monkeypatch.setenv("DISK_WARN_PERCENT", "85")
    monkeypatch.setenv("DISK_STOP_PERCENT", "120")
    monkeypatch.setenv("MONITOR_INTERVAL", "120")
    monkeypatch.setenv("NETWORK_SYNC_INTERVAL", "600")
    monkeypatch.setenv("DISK_CHECK_INTERVAL", "1800")
    monkeypatch.setenv("ALLOW_EXEC", "false")
    monkeypatch.setenv("PROVISION_UPDATE", "true")
    monkeypatch.setenv("PROVISION_TIMEOUT", "1200")
    monkeypatch.setenv("BRAND_NAME", "Test Cloud")
    monkeypatch.setenv("SUPPORT_URL", "https://support.example.com")
    monkeypatch.setenv("LOG_LEVEL", "debug")
    monkeypatch.setenv("LOG_DIR", "mylogs")

    settings = load_settings(base_dir=tmp_path)
    assert settings.token == "secret-token"
    assert settings.guild_id == 1234567890
    assert settings.admin_role_ids == (11, 22, 33)
    assert settings.superuser_ids == (99,)
    assert settings.log_channel_id == 555 and settings.announce_channel_id == 556
    assert settings.public_host == "vps.example.com"
    assert settings.bridge == "br-custom"
    assert (settings.port_range_start, settings.port_range_end) == (30000, 31000)
    assert settings.enable_tmate is True
    assert settings.lxc_path == tmp_path / "lxc"
    assert settings.db_path == tmp_path / "data" / "custom.db"
    assert settings.backup_dir == tmp_path / "bk"
    assert settings.backup_keep == 9 and settings.backup_max_age_days == 7
    assert settings.max_instances_per_user == 5 and settings.max_instances_total == 50
    assert settings.max_user_cpu == 16 and settings.max_user_ram_mb == 32768 and settings.max_user_disk_gb == 500
    assert settings.max_cpu_per_instance == 6
    assert settings.max_ram_mb_per_instance == 12288
    assert settings.max_disk_gb_per_instance == 150
    assert settings.min_free_disk_gb == 10
    assert settings.overcommit_ram == 1.5 and settings.overcommit_cpu == 2.5
    assert settings.enable_expiry is False and settings.default_expiry_days == 14
    assert settings.expiry_grace_hours == 48 and settings.expiry_warn_hours == 12
    assert settings.enforce_disk_quota is False
    assert settings.disk_warn_percent == 85 and settings.disk_stop_percent == 120
    assert settings.monitor_interval == 120 and settings.network_sync_interval == 600 and settings.disk_check_interval == 1800
    assert settings.allow_exec is False and settings.provision_update is True and settings.provision_timeout == 1200
    assert settings.brand == "Test Cloud"
    assert settings.support_url == "https://support.example.com"
    assert settings.log_level == "DEBUG"
    assert settings.log_dir == tmp_path / "mylogs"


def test_invalid_and_out_of_range_values_are_sanitised(tmp_path, monkeypatch):
    _clean_env(monkeypatch)
    monkeypatch.setenv("GUILD_ID", "not-a-number")
    monkeypatch.setenv("PORT_RANGE_START", "40000")
    monkeypatch.setenv("PORT_RANGE_END", "30000")
    monkeypatch.setenv("BACKUP_KEEP", "0")
    monkeypatch.setenv("MAX_INSTANCES_PER_USER", "-5")
    monkeypatch.setenv("OVERCOMMIT_RAM", "99")
    monkeypatch.setenv("DISK_WARN_PERCENT", "10")
    monkeypatch.setenv("DISK_STOP_PERCENT", "500")
    monkeypatch.setenv("MONITOR_INTERVAL", "1")
    monkeypatch.setenv("LOG_LEVEL", "   ")

    settings = load_settings(base_dir=tmp_path)
    assert settings.guild_id == 0
    # End must be greater than start; invalid ordering is repaired.
    assert settings.port_range_end > settings.port_range_start
    assert settings.port_range_start == 40000 and settings.port_range_end == 41000
    assert settings.backup_keep == 1
    assert settings.max_instances_per_user == 1
    assert settings.overcommit_ram == 4.0
    assert settings.disk_warn_percent == 50
    assert settings.disk_stop_percent == 300
    assert settings.monitor_interval == 20
    assert settings.log_level == "INFO"


def test_settings_ensure_directories(tmp_path):
    settings = Settings(
        db_path=tmp_path / "db" / "titancloud.db",
        backup_dir=tmp_path / "backups",
        log_dir=tmp_path / "logs",
    )
    settings.ensure_directories()
    assert (tmp_path / "db").is_dir()
    assert (tmp_path / "backups").is_dir()
    assert (tmp_path / "logs").is_dir()
