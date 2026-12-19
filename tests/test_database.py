"""Unit tests for the SQLite persistence layer."""

from __future__ import annotations

import pytest

from titancloud.database import Database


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


def test_create_get_and_defaults(db: Database):
    created = db.create_instance(make_instance())
    assert created["id"] == "abc123"
    assert created["created_at"] and created["updated_at"]
    assert created["expiry_warned"] == 0
    fetched = db.get_instance("abc123")
    assert fetched is not None and fetched["name"] == "vps-abc123"
    assert db.get_instance_by_name("vps-abc123")["id"] == "abc123"
    assert db.get_instance("missing") is None
    assert db.get_instance_by_name("missing") is None

    # Defaults are filled when optional values are missing.
    minimal = db.create_instance(
        {
            "id": "min001",
            "name": "vps-min001",
            "owner_id": 7,
            "os_key": "alpine-3.21",
            "ssh_port": 20002,
        }
    )
    assert minimal["status"] == "deploying"
    assert minimal["plan"] == "custom"
    assert minimal["arch"] == "amd64"
    assert minimal["cpu"] == 0 and minimal["ram_mb"] == 0 and minimal["disk_gb"] == 0

    with pytest.raises(ValueError):
        db.create_instance({"id": "", "name": "x", "owner_id": 1, "os_key": "debian-12"})


def test_unique_name_and_port(db: Database):
    import sqlite3

    db.create_instance(make_instance())
    with pytest.raises(sqlite3.IntegrityError):
        db.create_instance(make_instance(instance_id="other1", name="vps-abc123", ssh_port=20005))
    with pytest.raises(sqlite3.IntegrityError):
        db.create_instance(make_instance(instance_id="other2", name="vps-other2", ssh_port=20001))


def test_find_instances_prefix_and_owner_filter(db: Database):
    db.create_instance(make_instance("aaa111", "vps-aaa111", owner_id=1, ssh_port=20101))
    db.create_instance(make_instance("aab222", "web-frontend", owner_id=2, ssh_port=20102))
    db.create_instance(make_instance("bbb333", "vps-bbb333", owner_id=1, ssh_port=20103))

    assert [row["id"] for row in db.find_instances("aaa111")] == ["aaa111"]
    assert [row["id"] for row in db.find_instances("a")] == ["aab222", "aaa111"] or {
        row["id"] for row in db.find_instances("a")
    } == {"aaa111", "aab222"}
    assert [row["id"] for row in db.find_instances("vps", owner_id=1)] == ["bbb333", "aaa111"] or {
        row["id"] for row in db.find_instances("vps", owner_id=1)
    } == {"aaa111", "bbb333"}
    assert db.find_instances("vps", owner_id=2) == []
    assert db.find_instances("") == []
    assert db.find_instances("WEB")[0]["id"] == "aab222"
    # LIKE wildcards are escaped.
    assert db.find_instances("%") == []
    assert db.find_instances("_") == []


def test_list_count_sum_and_updates(db: Database):
    db.create_instance(make_instance("i1", "vps-i1", owner_id=1, ssh_port=20201, cpu=2, ram_mb=2048, disk_gb=20))
    db.create_instance(
        make_instance("i2", "vps-i2", owner_id=1, ssh_port=20202, status="stopped", cpu=4, ram_mb=4096, disk_gb=40)
    )
    db.create_instance(make_instance("i3", "vps-i3", owner_id=2, ssh_port=20203, cpu=1, ram_mb=512, disk_gb=5))

    assert db.count_instances() == 3
    assert db.count_instances(owner_id=1) == 2
    assert db.count_instances(status="running") == 2
    assert db.count_instances(owner_id=2, status="stopped") == 0

    all_rows = db.list_instances()
    assert len(all_rows) == 3
    assert [r["id"] for r in db.list_instances(owner_id=1, status="running")] == ["i1"]
    assert [r["id"] for r in db.list_instances(limit=1, offset=1)] == [all_rows[1]["id"]]
    assert len(db.list_instances(limit=2)) == 2
    assert [r["name"] for r in db.list_instances(order="name ASC")] == ["vps-i1", "vps-i2", "vps-i3"]
    # Invalid order falls back safely.
    assert len(db.list_instances(order="DROP TABLE instances")) == 3

    owner_sum = db.sum_resources(owner_id=1)
    assert owner_sum == {"count": 2, "cpu": 6, "ram_mb": 6144, "disk_gb": 60, "running": 1}
    total_sum = db.sum_resources()
    assert total_sum["count"] == 3 and total_sum["running"] == 2

    updated = db.update_instance("i1", status="stopped", ip="10.0.3.101", unknown_field="ignored")
    assert updated is not None
    assert updated["status"] == "stopped" and updated["ip"] == "10.0.3.101"
    assert "unknown_field" not in updated
    assert db.update_instance("nope", status="running") is None

    counts = db.status_counts()
    assert counts == {"running": 1, "stopped": 2}
    stats = db.stats()
    assert stats["total"] == 3 and stats["running"] == 1 and stats["stopped"] == 2
    assert stats["owners"] == 2
    assert [row["owner_id"] for row in db.distinct_owners()][0] == 1
    assert db.list_names() == {"vps-i1", "vps-i2", "vps-i3"}

    assert db.delete_instance("i1") is True
    assert db.delete_instance("i1") is False
    assert db.get_instance("i1") is None
    assert db.count_instances() == 2


def test_ports(db: Database):
    db.create_instance(make_instance("p1", "vps-p1", ssh_port=21000))
    assert db.port_in_use(21000) is True
    assert db.port_in_use(21001) is False
    assert db.used_ports() == {21000}
    allocated = db.allocate_port(21000, 21005)
    assert allocated is not None and 21000 <= allocated <= 21005 and allocated != 21000
    # Swapped ranges are accepted.
    swapped = db.allocate_port(21005, 21001)
    assert swapped is not None and 21001 <= swapped <= 21005
    # Exhausted range returns None.
    assert db.allocate_port(21000, 21000) is None
    # Allocated port can be reused after the instance is deleted.
    db.delete_instance("p1")
    assert db.allocate_port(21000, 21000) == 21000


def test_users_and_quotas(db: Database):
    assert db.get_user(5) is None
    created = db.upsert_user(5, "alice", max_instances=3, banned=0)
    assert created["user_id"] == 5 and created["user_name"] == "alice"
    assert created["max_instances"] == 3
    assert created["created_at"] and created["last_seen"]

    updated = db.update_user(5, max_cpu=12, max_ram_mb=16384, max_disk_gb=500, max_instances=None)
    assert updated is not None
    assert updated["max_cpu"] == 12 and updated["max_instances"] is None
    assert "banned" not in updated or updated["banned"] == 0

    upserted = db.upsert_user(5, "alice2", banned=1, max_cpu=99)
    assert upserted["user_name"] == "alice2" and upserted["banned"] == 1 and upserted["max_cpu"] == 99
    # Updating with no fields is a no-op returning the row.
    assert db.update_user(5)["user_name"] == "alice2"
    assert db.update_user(999, max_cpu=1) is None
    assert [row["user_id"] for row in db.list_users()] == [5]
    assert db.upsert_user(6, "bob")["banned"] == 0


def test_settings(db: Database):
    assert db.get_setting("maintenance") is None
    assert db.get_setting("maintenance", "0") == "0"
    assert db.get_bool_setting("maintenance") is False
    db.set_setting("maintenance", "1")
    assert db.get_setting("maintenance") == "1"
    assert db.get_bool_setting("maintenance") is True
    db.set_setting("maintenance", "false")
    assert db.get_bool_setting("maintenance", True) is False
    db.set_setting("maintenance", "yes")
    assert db.get_bool_setting("maintenance") is True


def test_audit(db: Database):
    assert db.count_audit() == 0
    assert db.recent_audit() == []
    first = db.record_audit("Bot online", 1, "alice", details="v2", ts="2026-01-01T00:00:00+00:00")
    second = db.record_audit("Deployed", 2, "bob", target="`abc123`", details="ubuntu")
    third = db.record_audit("Deleted", None, None)
    assert second > first and third > second
    assert db.count_audit() == 3
    recent = db.recent_audit(limit=2)
    assert [row["action"] for row in recent] == ["Deleted", "Deployed"]
    page_two = db.recent_audit(limit=2, offset=2)
    assert [row["action"] for row in page_two] == ["Bot online"]
    assert page_two[0]["ts"] == "2026-01-01T00:00:00+00:00"


def test_backups_and_cascade(db: Database):
    db.create_instance(make_instance())
    b1 = db.create_backup("bkp001", "abc123", "/backups/a.tar.gz", 1024, created_by=1, note="first")
    b2 = db.create_backup("bkp002", "abc123", "/backups/b.tar.gz", 2048, created_by=1)
    assert b1["created_at"] and b1["note"] == "first" and b2["size_bytes"] == 2048
    assert db.get_backup("bkp001")["id"] == "bkp001"
    assert db.get_backup("missing") is None
    assert db.count_backups("abc123") == 2
    assert len(db.list_backups("abc123")) == 2
    assert len(db.all_backups()) == 2
    assert [b["id"] for b in db.find_backup("bkp0", "abc123")] == ["bkp002", "bkp001"] or {
        b["id"] for b in db.find_backup("bkp0", "abc123")
    } == {"bkp001", "bkp002"}
    assert db.find_backup("bkp", "other") == []
    assert db.find_backup("") == []
    assert db.delete_backup("bkp001") is True
    assert db.delete_backup("bkp001") is False
    assert db.count_backups("abc123") == 1
    # Deleting an instance removes remaining backups.
    db.delete_instance("abc123")
    assert db.all_backups() == []


def test_expiry_queries(db: Database):
    db.create_instance(make_instance("e1", "vps-e1", ssh_port=22001, expires_at="2026-01-01T00:00:00+00:00", status="running"))
    db.create_instance(make_instance("e2", "vps-e2", ssh_port=22002, expires_at="2026-02-01T00:00:00+00:00", status="running"))
    db.create_instance(make_instance("e3", "vps-e3", ssh_port=22003, expires_at=None, status="running"))
    db.create_instance(make_instance("e4", "vps-e4", ssh_port=22004, expires_at="", status="running"))

    warning = db.instances_expiring_before("2026-01-15T00:00:00+00:00")
    assert [row["id"] for row in warning] == ["e1"]
    db.update_instance("e1", expiry_warned=1)
    assert db.instances_expiring_before("2026-01-15T00:00:00+00:00") == []

    expired = db.instances_expired_before("2026-01-15T00:00:00+00:00")
    assert [row["id"] for row in expired] == ["e1"]
    assert {row["id"] for row in db.instances_expired_before("2026-03-01T00:00:00+00:00")} == {"e1", "e2"}
    assert db.instances_expired_before("2025-01-01T00:00:00+00:00") == []
