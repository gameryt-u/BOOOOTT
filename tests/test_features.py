"""Tests for the 2.1 feature set: forwarding, snapshots, sharing, metrics, automation."""

from __future__ import annotations

import asyncio
import os
from datetime import timedelta

import pytest

from titancloud.config import Settings, load_settings
from titancloud.database import Database
from titancloud.embeds import Embeds
from titancloud.errors import NotFoundError, OwnerOnly, ValidationError
from titancloud.lxc import LXCManager, parse_snapshot_list
from titancloud.network import NetworkManager
from titancloud.services import InstanceService
from titancloud.utils import CommandResult, iso, sparkline, utcnow


@pytest.fixture()
def db(tmp_path):
    database = Database(tmp_path / "titancloud.db")
    try:
        yield database
    finally:
        database.close()


def make_instance(instance_id: str = "abc123", name: str = "vps-abc123", owner_id: int = 100, **overrides):
    data = {
        "id": instance_id,
        "name": name,
        "display_name": f"Server {instance_id}",
        "owner_id": owner_id,
        "owner_name": "alice",
        "guild_id": 42,
        "os_key": "ubuntu-24.04",
        "distro": "ubuntu",
        "release": "noble",
        "arch": "amd64",
        "cpu": 2,
        "ram_mb": 2048,
        "disk_gb": 20,
        "plan": "small",
        "status": "running",
        "ssh_port": 20001,
        "root_password": "secret",
    }
    data.update(overrides)
    return data


class _Audit:
    def __init__(self) -> None:
        self.logs: list[tuple[str, object, dict]] = []

    async def log(self, action, actor, **kwargs):  # noqa: ANN001
        self.logs.append((action, actor, kwargs))


class _Actor:
    def __init__(self, uid: int) -> None:
        self.id = uid


def _service(db: Database) -> InstanceService:
    settings = Settings()
    settings.db_path = db.path
    return InstanceService(settings, db, None, None, None, _Audit())  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Database: sharing, forwarding, metrics, automation fields
# ---------------------------------------------------------------------------
def test_shared_access_queries_and_cascade(db: Database):
    db.create_instance(make_instance("s1", "vps-s1", owner_id=10, ssh_port=23001))
    db.create_instance(make_instance("s2", "vps-s2", owner_id=20, ssh_port=23002))
    db.create_instance(make_instance("s3", "vps-s3", owner_id=10, ssh_port=23003))

    row = db.add_access("s1", 20, "bob", added_by=10)
    assert row["user_id"] == 20 and row["user_name"] == "bob" and row["added_by"] == 10
    assert db.get_access("s1", 20)["user_name"] == "bob"
    assert db.has_access("s1", 20) is True
    assert db.has_access("s1", 30) is False
    assert db.user_access_count(20) == 1

    db.add_access("s1", 20, "bobby", added_by=10)
    assert len(db.list_access("s1")) == 1
    assert db.list_access("s1")[0]["user_name"] == "bobby"

    ids = {row["id"] for row in db.list_instances_for_user(20)}
    assert ids == {"s1", "s2"}
    assert [row["id"] for row in db.find_accessible("s1", 20)] == ["s1"]
    assert db.find_accessible("s1", 30) == []
    assert {row["id"] for row in db.find_accessible("s", 20)} == {"s1", "s2"}

    assert db.remove_access("s1", 20) is True
    assert db.remove_access("s1", 20) is False
    db.add_access("s1", 20, "bob", added_by=10)
    assert db.delete_instance("s1") is True
    assert db.list_access("s1") == []
    assert db.user_access_count(20) == 0


def test_port_forward_crud_and_port_reservations(db: Database):
    db.create_instance(make_instance("f1", "vps-f1", ssh_port=24001))
    db.create_instance(make_instance("f2", "vps-f2", ssh_port=24002))

    forward = db.create_forward("fwd1", "f1", 24010, 25565, protocol="tcp", label="Minecraft", created_by=7)
    assert forward["id"] == "fwd1" and forward["public_port"] == 24010
    assert forward["private_port"] == 25565 and forward["protocol"] == "tcp"
    assert forward["label"] == "Minecraft" and forward["created_by"] == 7

    assert db.get_forward("f1", 24010)["id"] == "fwd1"
    assert db.get_forward("f2", 24010) is None
    assert [row["id"] for row in db.list_forwards("f1")] == ["fwd1"]
    assert [row["id"] for row in db.all_forwards()] == ["fwd1"]
    assert db.count_forwards("f1") == 1 and db.count_forwards("f2") == 0
    assert db.port_in_use(24010) is True
    assert db.port_in_use(24011) is False
    assert {24001, 24002, 24010}.issubset(db.used_ports())
    assert db.allocate_port(24001, 24002) is None or db.allocate_port(24001, 24002) not in {24001, 24002}

    assert db.delete_forward("f1", 24010) is True
    assert db.delete_forward("f1", 24010) is False
    assert db.port_in_use(24010) is False

    db.create_forward("fwd2", "f1", 24011, 443)
    db.delete_instance("f1")
    assert db.all_forwards() == []
    assert db.port_in_use(24011) is False


def test_metrics_history_and_pruning(db: Database):
    db.create_instance(make_instance("m1", "vps-m1", ssh_port=25001))
    assert db.last_metric("m1") is None

    db.record_metric(
        "m1", cpu_percent=10.5, cpu_seconds=1.0, memory_bytes=100,
        rx_bytes=10, tx_bytes=20, ts="2026-01-01T00:00:00+00:00",
    )
    db.record_metric(
        "m1", cpu_percent=20.0, cpu_seconds=2.0, memory_bytes=200,
        rx_bytes=30, tx_bytes=40, ts="2026-01-01T00:05:00+00:00",
    )
    db.record_metric(
        "m1", cpu_percent=30.0, cpu_seconds=3.0, memory_bytes=300,
        rx_bytes=60, tx_bytes=80, ts="2026-01-01T00:10:00+00:00",
    )
    latest = db.last_metric("m1")
    assert latest is not None and latest["cpu_percent"] == 30.0 and latest["memory_bytes"] == 300
    assert db.count_metrics() == 3 and db.count_metrics("m1") == 3
    window = db.metrics_since("m1", "2026-01-01T00:05:00+00:00")
    assert [row["cpu_percent"] for row in window] == [20.0, 30.0]
    assert len(db.metrics_since("m1", "2026-01-01T00:00:00+00:00", limit=2)) == 2
    assert db.metrics_since("other", "2026-01-01T00:00:00+00:00") == []

    assert db.prune_metrics("2026-01-01T00:06:00+00:00") == 2
    assert db.count_metrics("m1") == 1
    db.delete_instance("m1")
    assert db.count_metrics() == 0


def test_automation_fields_and_autoheal_query(db: Database):
    created = db.create_instance(
        make_instance(
            "a1", "vps-a1", ssh_port=26001, auto_restart=1,
            backup_schedule_hours=24, backup_keep=5, status="stopped",
        )
    )
    assert created["auto_restart"] == 1
    assert created["backup_schedule_hours"] == 24 and created["backup_keep"] == 5
    assert created["last_backup_at"] is None
    stamp = "2026-01-01T00:00:00+00:00"
    assert db.update_instance("a1", last_backup_at=stamp)["last_backup_at"] == stamp

    db.create_instance(make_instance("a2", "vps-a2", ssh_port=26002, auto_restart=1, status="running"))
    db.create_instance(make_instance("a3", "vps-a3", ssh_port=26003, auto_restart=0, status="stopped"))
    assert [row["id"] for row in db.list_auto_restart()] == ["a1"]
    db.update_instance("a2", status="error")
    assert {row["id"] for row in db.list_auto_restart()} == {"a1", "a2"}


def test_schema_migration_adds_new_columns(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE instances ("
        "id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, owner_id INTEGER NOT NULL, "
        "status TEXT NOT NULL, created_at TEXT, updated_at TEXT);"
        "INSERT INTO instances (id, name, owner_id, status) VALUES ('old1', 'vps-old1', 5, 'stopped');"
    )
    conn.commit()
    conn.close()

    database = Database(path)
    try:
        row = database.get_instance("old1")
        assert row is not None
        assert row["auto_restart"] == 0 and row["backup_schedule_hours"] == 0
        assert row["backup_keep"] == 0 and row["last_backup_at"] is None
        database.add_access("old1", 9, "bob", added_by=5)
        assert database.has_access("old1", 9)
        database.record_metric("old1", cpu_percent=1.5)
        assert database.count_metrics("old1") == 1
    finally:
        database.close()


# ---------------------------------------------------------------------------
# Network rules
# ---------------------------------------------------------------------------
def test_plan_rules_includes_ssh_and_custom_forwards():
    instances = [
        {"id": "run1", "status": "running", "ip": "10.0.3.101", "ssh_port": 20001},
        {"id": "stop1", "status": "stopped", "ip": "10.0.3.102", "ssh_port": 20002},
        {"id": "bad1", "status": "running", "ip": "not-an-ip", "ssh_port": 20003},
    ]
    forwards = [
        {"id": "fw1", "instance_id": "run1", "public_port": 25565, "private_port": 25565, "protocol": "tcp"},
        {"id": "fw2", "instance_id": "run1", "public_port": 20005, "private_port": 53, "protocol": "udp"},
        # Same public port as the instance SSH port: skipped.
        {"id": "fw3", "instance_id": "run1", "public_port": 20001, "private_port": 8080, "protocol": "tcp"},
        # Invalid protocol: skipped.
        {"id": "fw4", "instance_id": "run1", "public_port": 20006, "private_port": 80, "protocol": "sctp"},
        # Instance is not running: skipped.
        {"id": "fw5", "instance_id": "stop1", "public_port": 20007, "private_port": 22, "protocol": "tcp"},
        # Forward for a missing instance: skipped.
        {"id": "fw6", "instance_id": "ghost", "public_port": 20008, "private_port": 80, "protocol": "tcp"},
    ]
    nat, fwd, ssh_count, forward_count = NetworkManager.plan_rules(instances, forwards)
    assert ssh_count == 1 and forward_count == 2
    assert len(nat) == 3 and len(fwd) == 3

    nat_text = [" ".join(rule) for rule in nat]
    fwd_text = [" ".join(rule) for rule in fwd]
    assert any("titancloud-run1" in line and "10.0.3.101:22" in line for line in nat_text)
    assert any("titancloud-fwd-fw1" in line and "--dport 25565" in line and "10.0.3.101:25565" in line for line in nat_text)
    assert any("udp" in line and "--dport 20005" in line and "10.0.3.101:53" in line for line in nat_text)
    assert not any("20001" in line and "8080" in line for line in nat_text)
    assert not any("sctp" in line for line in nat_text)
    assert not any("20002" in line for line in nat_text)
    assert any("ACCEPT" in line and "10.0.3.101" in line and "--dport 22" in line for line in fwd_text)
    assert any("ACCEPT" in line and "10.0.3.101" in line and "--dport 25565" in line for line in fwd_text)

    # Default forwards argument gives SSH-only rules.
    nat_only, fwd_only, ssh_only, forward_only = NetworkManager.plan_rules(instances)
    assert ssh_only == 1 and forward_only == 0
    assert len(nat_only) == 1 and len(fwd_only) == 1
    assert NetworkManager.plan_rules([]) == ([], [], 0, 0)


# ---------------------------------------------------------------------------
# Parsers / helpers
# ---------------------------------------------------------------------------
def test_parse_snapshot_list():
    output = (
        "\x1b[32msnap0\x1b[0m (/var/lib/lxc/vps-x/snaps/snap0) 2026-01-01T00:00:00Z\n"
        "No snapshots\n"
        "snapshot list\n"
        "snap1 (/var/lib/lxc/vps-x/snaps/snap1) before upgrade\n"
        "name\n"
        "\n"
    )
    snapshots = parse_snapshot_list(output)
    assert [snap["name"] for snap in snapshots] == ["snap0", "snap1"]
    assert snapshots[0]["path"] == "/var/lib/lxc/vps-x/snaps/snap0"
    assert "2026-01-01T00:00:00Z" in snapshots[0]["info"]
    assert snapshots[1]["info"] == "before upgrade"
    assert parse_snapshot_list("") == []
    assert parse_snapshot_list("no snapshots for this container") == []


def test_sparkline():
    assert sparkline([]) == "—"
    assert sparkline([None, "bad"]) == "—"
    assert sparkline([5]) == "▁"
    assert sparkline([3, 3, 3]) == "▁▁▁"
    assert sparkline([0, 5, 10]) == "▁▅█"
    assert sparkline([10, 0]) == "█▁"
    series = sparkline(list(range(100)), width=12)
    assert len(series) == 12
    assert len(sparkline([1, 2, 3, 4], width=2)) == 2
    assert sparkline([1, 2, 3], width=0) == "▁"


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
def test_new_feature_settings(tmp_path, monkeypatch):
    keys = {
        "ENABLE_PORT_FORWARDS": "false",
        "MAX_FORWARDS_PER_INSTANCE": "99",
        "BACKUP_CHECK_INTERVAL": "120",
        "AUTOHEAL_COOLDOWN_MINUTES": "5",
        "ENABLE_METRICS": "false",
        "METRICS_INTERVAL": "600",
        "METRICS_RETENTION_DAYS": "14",
    }
    for key, value in keys.items():
        monkeypatch.setenv(key, value)
    settings = load_settings(base_dir=tmp_path)
    assert settings.enable_port_forwards is False
    assert settings.max_forwards_per_instance == 50  # clamped
    assert settings.backup_check_interval == 120
    assert settings.autoheal_cooldown_minutes == 5
    assert settings.enable_metrics is False
    assert settings.metrics_interval == 600
    assert settings.metrics_retention_days == 14

    for key in keys:
        monkeypatch.delenv(key)
    defaults = load_settings(base_dir=tmp_path)
    assert defaults.enable_port_forwards is True
    assert defaults.max_forwards_per_instance == 5
    assert defaults.backup_check_interval == 900
    assert defaults.autoheal_cooldown_minutes == 15
    assert defaults.enable_metrics is True
    assert defaults.metrics_interval == 300
    assert defaults.metrics_retention_days == 7


# ---------------------------------------------------------------------------
# InstanceService helpers
# ---------------------------------------------------------------------------
def test_service_resolution_access_and_owner_guards(db: Database):
    db.create_instance(make_instance("s1", "vps-s1", owner_id=10, ssh_port=27001))
    db.add_access("s1", 20, "bob", added_by=10)
    service = _service(db)

    assert service.resolve("s1", requester_id=20, is_admin=False)["id"] == "s1"
    with pytest.raises(NotFoundError):
        service.resolve("s1", requester_id=30, is_admin=False)
    assert service.resolve("s1", requester_id=30, is_admin=True)["id"] == "s1"

    instance = db.get_instance("s1")
    service.ensure_access(instance, 20, False)
    service.ensure_access(instance, 30, True)
    with pytest.raises(OwnerOnly):
        service.ensure_access(instance, 30, False)
    with pytest.raises(OwnerOnly):
        service.ensure_owner(instance, 20, False)
    service.ensure_owner(instance, 10, False)
    service.ensure_owner(instance, 30, True)


def test_service_backup_schedule_validation(db: Database):
    asyncio.run(_backup_schedule_scenario(db))


async def _backup_schedule_scenario(db: Database):
    db.create_instance(make_instance("s1", "vps-s1", owner_id=10, ssh_port=27011))
    db.add_access("s1", 20, "bob", added_by=10)
    service = _service(db)
    instance = db.get_instance("s1")
    owner = _Actor(10)
    collaborator = _Actor(20)

    updated = await service.set_backup_schedule(instance, 12, 4, owner)
    assert updated["backup_schedule_hours"] == 12 and updated["backup_keep"] == 4

    disabled = await service.set_backup_schedule(db.get_instance("s1"), 0, 9, owner)
    assert disabled["backup_schedule_hours"] == 0 and disabled["backup_keep"] == 0

    with pytest.raises(OwnerOnly):
        await service.set_backup_schedule(instance, 6, 2, collaborator)
    with pytest.raises(ValidationError):
        await service.set_backup_schedule(instance, 721, 2, owner)
    with pytest.raises(ValidationError):
        await service.set_backup_schedule(instance, -1, 2, owner)
    with pytest.raises(ValidationError):
        await service.set_backup_schedule(instance, 24, 0, owner)
    with pytest.raises(ValidationError):
        await service.set_backup_schedule(instance, 24, 51, owner)


def test_service_usage_history_aggregation(db: Database):
    asyncio.run(_usage_history_scenario(db))


async def _usage_history_scenario(db: Database):
    db.create_instance(make_instance("s1", "vps-s1", owner_id=10, ssh_port=27021))
    db.add_access("s1", 20, "bob", added_by=10)
    service = _service(db)
    instance = db.get_instance("s1")

    now = utcnow()
    db.record_metric(
        "s1", cpu_percent=10.0, cpu_seconds=1.0, memory_bytes=100,
        rx_bytes=1, tx_bytes=2, ts=iso(now - timedelta(hours=48)) or "",
    )
    db.record_metric(
        "s1", cpu_percent=20.0, cpu_seconds=2.0, memory_bytes=200,
        rx_bytes=10, tx_bytes=20, ts=iso(now - timedelta(hours=2)) or "",
    )
    db.record_metric(
        "s1", cpu_percent=40.0, cpu_seconds=3.0, memory_bytes=600,
        rx_bytes=30, tx_bytes=60, ts=iso(now - timedelta(hours=1)) or "",
    )

    summary = await service.usage_history(instance, hours=24, requester_id=10, is_admin=False)
    assert summary["hours"] == 24
    assert summary["count"] == 2
    assert summary["cpu_avg"] == 30.0 and summary["cpu_peak"] == 40.0 and summary["cpu_last"] == 40.0
    assert summary["mem_avg"] == 400.0 and summary["mem_peak"] == 600.0 and summary["mem_last"] == 600.0
    assert summary["latest"]["rx_bytes"] == 30 and summary["latest"]["tx_bytes"] == 60
    assert [row["cpu_percent"] for row in summary["rows"]] == [20.0, 40.0]

    shared = await service.usage_history(instance, hours=72, requester_id=20, is_admin=False)
    assert shared["count"] == 3 and shared["hours"] == 72
    assert shared["cpu_avg"] == pytest.approx(70.0 / 3)
    with pytest.raises(OwnerOnly):
        await service.usage_history(instance, hours=24, requester_id=30, is_admin=False)

    db.create_instance(make_instance("s2", "vps-s2", owner_id=10, ssh_port=27022))
    empty = await service.usage_history(db.get_instance("s2"), hours=1, requester_id=10, is_admin=False)
    assert empty["count"] == 0 and empty["cpu_avg"] == 0.0 and empty["latest"] is None
    clamped = await service.usage_history(instance, hours=999, requester_id=10, is_admin=False)
    assert clamped["hours"] == 168


# ---------------------------------------------------------------------------
# Embed builders & LXC command construction
# ---------------------------------------------------------------------------
def test_embed_lists_handle_more_than_25_items():
    embeds = Embeds(Settings())
    instance = make_instance("e1", "vps-e1")
    forwards = [
        {
            "id": f"f{i}",
            "instance_id": "e1",
            "public_port": 21000 + i,
            "private_port": 80,
            "protocol": "tcp" if i % 2 == 0 else "udp",
            "label": "web" if i == 0 else None,
            "created_at": "2026-01-01T00:00:00+00:00",
        }
        for i in range(30)
    ]
    embed = embeds.forwards_list(instance, forwards, host="203.0.113.5", max_forwards=50)
    assert len(embed.fields) == 25
    assert "first 25" in (embed.description or "")
    assert "TCP" in embed.fields[0].value and "UDP" in embed.fields[1].value
    assert "/tcp" in embed.fields[0].name and "/udp" in embed.fields[1].name
    disabled = embeds.forwards_list(instance, [], host="203.0.113.5", enabled=False)
    assert "disabled" in (disabled.description or "")

    snapshots = [
        {"name": f"snap{i}", "path": f"/var/lib/lxc/vps-e1/snaps/snap{i}", "info": f"note {i}"}
        for i in range(30)
    ]
    snap_embed = embeds.snapshot_list(instance, snapshots)
    assert len(snap_embed.fields) == 25 and "first 25" in (snap_embed.description or "")

    shares = [
        {"user_id": 1000 + i, "user_name": f"user{i}", "added_at": "2026-01-01T00:00:00+00:00", "added_by": 100}
        for i in range(30)
    ]
    share_embed = embeds.shares_list(instance, shares)
    assert len(share_embed.fields) == 25 and "first 25" in (share_embed.description or "")
    assert "private" in (embeds.shares_list(instance, []).description or "")

    backups = [
        {"id": f"b{i}", "size_bytes": 1024 * (i + 1), "created_at": "2026-01-01T00:00:00+00:00", "path": "/b.tar.gz"}
        for i in range(30)
    ]
    backup_embed = embeds.backup_list(instance, backups)
    assert len(backup_embed.fields) == 25 and "most recent" in (backup_embed.description or "")
    assert "No backups yet" in (embeds.backup_list(instance, []).description or "")


def test_usage_history_embed_renders_rows():
    embeds = Embeds(Settings())
    instance = make_instance("u1", "vps-u1")
    rows = [
        {
            "ts": "2026-01-01T00:00:00+00:00",
            "cpu_percent": 10.0 + i,
            "memory_bytes": 100 * (i + 1),
            "rx_bytes": 5 * i,
            "tx_bytes": 7 * i,
        }
        for i in range(5)
    ]
    summary = {
        "hours": 24,
        "rows": rows,
        "count": len(rows),
        "cpu_avg": 12.0,
        "cpu_peak": 14.0,
        "cpu_last": 14.0,
        "mem_avg": 300.0,
        "mem_peak": 500.0,
        "mem_last": 500.0,
        "latest": rows[-1],
    }
    embed = embeds.usage_history(instance, summary)
    names = [field.name for field in embed.fields]
    assert any("CPU" in name for name in names) and any("Memory" in name for name in names)
    assert any("Network" in name for name in names)
    empty = embeds.usage_history(instance, {**summary, "rows": [], "latest": None})
    assert "No samples" in (empty.description or "")


def test_lxc_copy_and_snapshot_argv(monkeypatch, tmp_path):
    calls: list[tuple[list[str], str | None]] = []

    async def fake_run_command(argv, timeout=60, **kwargs):  # noqa: ANN001, ARG001
        argv = list(argv)
        comment_text = None
        if "lxc-snapshot" in argv and "-c" in argv:
            index = argv.index("-c")
            with open(argv[index + 1], encoding="utf-8") as handle:
                comment_text = handle.read()
        if argv[:1] == ["lxc-copy"] and "vps-never-created" not in argv:
            destination = tmp_path / argv[argv.index("-N") + 1]
            destination.mkdir()
            (destination / "config").write_text("config", encoding="utf-8")
        calls.append((argv, comment_text))
        return CommandResult(tuple(argv), 0, "", "", 0.01)

    monkeypatch.setattr("titancloud.lxc.run_command", fake_run_command)
    settings = Settings()
    settings.lxc_path = str(tmp_path)
    lxc = LXCManager(settings)

    # Full clone: lxc-copy must NOT receive -p (that flag expects --newpath PATH).
    result = asyncio.run(lxc.copy("vps-src", "vps-new"))
    assert result.ok
    assert calls[-1][0] == ["lxc-copy", "-n", "vps-src", "-N", "vps-new"]
    assert "-p" not in calls[-1][0]
    assert (tmp_path / "vps-new" / "config").exists()

    # Missing destination config after lxc-copy is treated as a failure.
    missing = asyncio.run(lxc.copy("vps-src", "vps-never-created"))
    assert not missing.ok and "config is missing" in missing.stderr

    # Snapshot creation with a comment writes a temporary file consumed by -c and removes it.
    await_result = asyncio.run(lxc.snapshot_create("vps-src", "before upgrade"))
    assert await_result.ok
    argv, comment_text = calls[-1]
    assert argv[:3] == ["lxc-snapshot", "-n", "vps-src"] and "-c" in argv
    assert comment_text == "before upgrade"
    comment_path = argv[argv.index("-c") + 1]
    assert not os.path.exists(comment_path)

    asyncio.run(lxc.snapshot_create("vps-src"))
    assert calls[-1] == (["lxc-snapshot", "-n", "vps-src"], None)
    asyncio.run(lxc.snapshot_restore("vps-src", "snap0"))
    assert calls[-1][0] == ["lxc-snapshot", "-n", "vps-src", "-r", "snap0"]
    asyncio.run(lxc.snapshot_destroy("vps-src", "snap0"))
    assert calls[-1][0] == ["lxc-snapshot", "-n", "vps-src", "-d", "snap0"]
