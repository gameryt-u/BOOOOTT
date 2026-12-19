"""SQLite persistence layer for Titancloud."""

from __future__ import annotations

import secrets
import sqlite3
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .utils import now_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS instances (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    display_name TEXT,
    owner_id INTEGER NOT NULL,
    owner_name TEXT,
    guild_id INTEGER NOT NULL DEFAULT 0,
    os_key TEXT NOT NULL,
    distro TEXT NOT NULL DEFAULT '',
    release TEXT NOT NULL DEFAULT '',
    arch TEXT NOT NULL DEFAULT 'amd64',
    cpu INTEGER NOT NULL DEFAULT 1,
    ram_mb INTEGER NOT NULL DEFAULT 512,
    disk_gb INTEGER NOT NULL DEFAULT 5,
    plan TEXT NOT NULL DEFAULT 'custom',
    ip TEXT,
    ssh_port INTEGER UNIQUE,
    root_password TEXT,
    ssh_key TEXT,
    status TEXT NOT NULL DEFAULT 'deploying',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT,
    last_started_at TEXT,
    tmate TEXT,
    notes TEXT,
    expiry_warned INTEGER NOT NULL DEFAULT 0,
    auto_restart INTEGER NOT NULL DEFAULT 0,
    backup_schedule_hours INTEGER NOT NULL DEFAULT 0,
    backup_keep INTEGER NOT NULL DEFAULT 0,
    last_backup_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_instances_owner ON instances(owner_id);
CREATE INDEX IF NOT EXISTS idx_instances_status ON instances(status);

CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    user_name TEXT,
    max_instances INTEGER,
    max_cpu INTEGER,
    max_ram_mb INTEGER,
    max_disk_gb INTEGER,
    banned INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_seen TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    actor_id INTEGER,
    actor_name TEXT,
    action TEXT NOT NULL,
    target TEXT,
    details TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit(ts DESC);

CREATE TABLE IF NOT EXISTS backups (
    id TEXT PRIMARY KEY,
    instance_id TEXT NOT NULL,
    path TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    created_by INTEGER,
    note TEXT
);
CREATE INDEX IF NOT EXISTS idx_backups_instance ON backups(instance_id);

CREATE TABLE IF NOT EXISTS port_forwards (
    id TEXT PRIMARY KEY,
    instance_id TEXT NOT NULL,
    public_port INTEGER NOT NULL UNIQUE,
    private_port INTEGER NOT NULL,
    protocol TEXT NOT NULL DEFAULT 'tcp',
    label TEXT,
    created_at TEXT NOT NULL,
    created_by INTEGER
);
CREATE INDEX IF NOT EXISTS idx_forwards_instance ON port_forwards(instance_id);

CREATE TABLE IF NOT EXISTS access (
    instance_id TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    user_name TEXT,
    added_by INTEGER,
    added_at TEXT NOT NULL,
    PRIMARY KEY (instance_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_access_user ON access(user_id);

CREATE TABLE IF NOT EXISTS metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    instance_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    cpu_percent REAL NOT NULL DEFAULT 0,
    cpu_seconds REAL NOT NULL DEFAULT 0,
    memory_bytes INTEGER NOT NULL DEFAULT 0,
    rx_bytes INTEGER NOT NULL DEFAULT 0,
    tx_bytes INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_metrics_instance_ts ON metrics(instance_id, ts DESC);
"""

# Columns added after the first release. Existing databases are upgraded
# in-place by Database._migrate().
INSTANCE_MIGRATIONS: dict[str, str] = {
    "auto_restart": "INTEGER NOT NULL DEFAULT 0",
    "backup_schedule_hours": "INTEGER NOT NULL DEFAULT 0",
    "backup_keep": "INTEGER NOT NULL DEFAULT 0",
    "last_backup_at": "TEXT",
}

INSTANCE_COLUMNS = (
    "id",
    "name",
    "display_name",
    "owner_id",
    "owner_name",
    "guild_id",
    "os_key",
    "distro",
    "release",
    "arch",
    "cpu",
    "ram_mb",
    "disk_gb",
    "plan",
    "ip",
    "ssh_port",
    "root_password",
    "ssh_key",
    "status",
    "created_at",
    "updated_at",
    "expires_at",
    "last_started_at",
    "tmate",
    "notes",
    "expiry_warned",
    "auto_restart",
    "backup_schedule_hours",
    "backup_keep",
    "last_backup_at",
)

UPDATABLE_INSTANCE_FIELDS = frozenset(INSTANCE_COLUMNS) - {"id", "created_at"}

USER_UPDATABLE_FIELDS = frozenset(
    {"user_name", "max_instances", "max_cpu", "max_ram_mb", "max_disk_gb", "banned", "last_seen"}
)


class Database:
    """Small thread-safe wrapper around sqlite3.

    The bot performs short, infrequent queries, so synchronous access guarded
    by a re-entrant lock keeps the code simple and predictable.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA busy_timeout=15000")
            self._conn.executescript(SCHEMA)
            self._migrate()
            self._conn.commit()
        try:
            self.path.chmod(0o600)
        except OSError:
            pass

    def _migrate(self) -> None:
        columns = {
            str(row["name"])
            for row in self._conn.execute("PRAGMA table_info(instances)").fetchall()
        }
        for column, definition in INSTANCE_MIGRATIONS.items():
            if column not in columns:
                self._conn.execute(f"ALTER TABLE instances ADD COLUMN {column} {definition}")

    # ------------------------------------------------------------------
    # Low level helpers
    # ------------------------------------------------------------------
    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _fetchone(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(sql, tuple(params)).fetchone()
        return dict(row) if row is not None else None

    def _fetchall(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [dict(row) for row in rows]

    def _execute(self, sql: str, params: Iterable[Any] = ()) -> int:
        with self._lock, self._conn:
            cursor = self._conn.execute(sql, tuple(params))
            return cursor.rowcount

    # ------------------------------------------------------------------
    # Instances
    # ------------------------------------------------------------------
    def create_instance(self, data: dict[str, Any]) -> dict[str, Any]:
        payload = {key: data.get(key) for key in INSTANCE_COLUMNS}
        stamp = now_iso()
        payload["created_at"] = payload.get("created_at") or stamp
        payload["updated_at"] = payload.get("updated_at") or stamp
        for key in ("guild_id", "cpu", "ram_mb", "disk_gb", "expiry_warned", "auto_restart", "backup_schedule_hours", "backup_keep"):
            if payload.get(key) is None:
                payload[key] = 0
        for key in ("distro", "release", "arch", "plan", "status"):
            if payload.get(key) is None:
                payload[key] = {"arch": "amd64", "plan": "custom", "status": "deploying"}.get(key, "")
        if not payload["id"] or not payload["name"] or payload["owner_id"] is None:
            raise ValueError("id, name and owner_id are required")
        columns = ", ".join(INSTANCE_COLUMNS)
        placeholders = ", ".join(["?"] * len(INSTANCE_COLUMNS))
        with self._lock, self._conn:
            self._conn.execute(
                f"INSERT INTO instances ({columns}) VALUES ({placeholders})",
                tuple(payload[key] for key in INSTANCE_COLUMNS),
            )
        return self.get_instance(str(payload["id"])) or payload

    def get_instance(self, instance_id: str) -> dict[str, Any] | None:
        return self._fetchone("SELECT * FROM instances WHERE id = ?", (instance_id,))

    def get_instance_by_name(self, name: str) -> dict[str, Any] | None:
        return self._fetchone("SELECT * FROM instances WHERE name = ?", (name,))

    def find_instances(self, prefix: str, owner_id: int | None = None, limit: int = 10) -> list[dict[str, Any]]:
        raw = (prefix or "").strip().lower()
        if not raw:
            return []
        exact = self.get_instance_by_name(raw) or self.get_instance(raw)
        if exact and (owner_id is None or int(exact["owner_id"]) == int(owner_id)):
            return [exact]
        escaped = raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        sql = (
            "SELECT * FROM instances WHERE (LOWER(id) LIKE ? ESCAPE '\\' OR LOWER(name) LIKE ? ESCAPE '\\')"
        )
        params: list[Any] = [escaped + "%", escaped + "%"]
        if owner_id is not None:
            sql += " AND owner_id = ?"
            params.append(int(owner_id))
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(int(limit))
        return self._fetchall(sql, params)

    def list_instances(
        self,
        owner_id: int | None = None,
        status: str | None = None,
        *,
        limit: int | None = None,
        offset: int = 0,
        order: str = "created_at DESC",
    ) -> list[dict[str, Any]]:
        allowed_order = {
            "created_at DESC",
            "created_at ASC",
            "name ASC",
            "name DESC",
            "expires_at ASC",
            "cpu DESC",
            "ram_mb DESC",
        }
        order = order if order in allowed_order else "created_at DESC"
        sql = "SELECT * FROM instances"
        clauses: list[str] = []
        params: list[Any] = []
        if owner_id is not None:
            clauses.append("owner_id = ?")
            params.append(int(owner_id))
        if status:
            clauses.append("status = ?")
            params.append(status)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += f" ORDER BY {order}"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend([int(limit), int(offset)])
        return self._fetchall(sql, params)

    def count_instances(self, owner_id: int | None = None, status: str | None = None) -> int:
        sql = "SELECT COUNT(*) AS c FROM instances"
        clauses: list[str] = []
        params: list[Any] = []
        if owner_id is not None:
            clauses.append("owner_id = ?")
            params.append(int(owner_id))
        if status:
            clauses.append("status = ?")
            params.append(status)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        row = self._fetchone(sql, params)
        return int(row["c"]) if row else 0

    def sum_resources(self, owner_id: int | None = None) -> dict[str, int]:
        sql = (
            "SELECT COUNT(*) AS count, COALESCE(SUM(cpu), 0) AS cpu, "
            "COALESCE(SUM(ram_mb), 0) AS ram_mb, COALESCE(SUM(disk_gb), 0) AS disk_gb, "
            "COALESCE(SUM(CASE WHEN status = 'running' THEN 1 ELSE 0 END), 0) AS running "
            "FROM instances"
        )
        params: list[Any] = []
        if owner_id is not None:
            sql += " WHERE owner_id = ?"
            params.append(int(owner_id))
        row = self._fetchone(sql, params) or {}
        return {
            "count": int(row.get("count") or 0),
            "cpu": int(row.get("cpu") or 0),
            "ram_mb": int(row.get("ram_mb") or 0),
            "disk_gb": int(row.get("disk_gb") or 0),
            "running": int(row.get("running") or 0),
        }

    def update_instance(self, instance_id: str, **fields: Any) -> dict[str, Any] | None:
        updates = {k: v for k, v in fields.items() if k in UPDATABLE_INSTANCE_FIELDS}
        if not updates:
            return self.get_instance(instance_id)
        updates["updated_at"] = now_iso()
        assignments = ", ".join(f"{key} = ?" for key in updates)
        params = list(updates.values()) + [instance_id]
        self._execute(f"UPDATE instances SET {assignments} WHERE id = ?", params)
        return self.get_instance(instance_id)

    def delete_instance(self, instance_id: str) -> bool:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM backups WHERE instance_id = ?", (instance_id,))
            self._conn.execute("DELETE FROM port_forwards WHERE instance_id = ?", (instance_id,))
            self._conn.execute("DELETE FROM access WHERE instance_id = ?", (instance_id,))
            self._conn.execute("DELETE FROM metrics WHERE instance_id = ?", (instance_id,))
            cursor = self._conn.execute("DELETE FROM instances WHERE id = ?", (instance_id,))
            return cursor.rowcount > 0

    def status_counts(self) -> dict[str, int]:
        rows = self._fetchall("SELECT status, COUNT(*) AS c FROM instances GROUP BY status")
        return {str(row["status"]): int(row["c"]) for row in rows}

    def distinct_owners(self) -> list[dict[str, Any]]:
        return self._fetchall(
            "SELECT owner_id, owner_name, COUNT(*) AS count FROM instances GROUP BY owner_id, owner_name "
            "ORDER BY count DESC"
        )

    # ------------------------------------------------------------------
    # Ports
    # ------------------------------------------------------------------
    def port_in_use(self, port: int) -> bool:
        if self._fetchone("SELECT 1 AS x FROM instances WHERE ssh_port = ?", (int(port),)) is not None:
            return True
        return self._fetchone("SELECT 1 AS x FROM port_forwards WHERE public_port = ?", (int(port),)) is not None

    def allocate_port(self, start: int, end: int) -> int | None:
        if end < start:
            start, end = end, start
        span = end - start + 1
        for _ in range(250):
            port = start + secrets.randbelow(span)
            if not self.port_in_use(port):
                return port
        for port in range(start, end + 1):
            if not self.port_in_use(port):
                return port
        return None

    def used_ports(self) -> set[int]:
        rows = self._fetchall("SELECT ssh_port AS port FROM instances WHERE ssh_port IS NOT NULL")
        rows += self._fetchall("SELECT public_port AS port FROM port_forwards")
        return {int(row["port"]) for row in rows}

    # ------------------------------------------------------------------
    # Access sharing
    # ------------------------------------------------------------------
    def add_access(self, instance_id: str, user_id: int, user_name: str | None, added_by: int | None) -> dict[str, Any]:
        self._execute(
            "INSERT INTO access (instance_id, user_id, user_name, added_by, added_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(instance_id, user_id) DO UPDATE SET user_name = excluded.user_name",
            (instance_id, int(user_id), user_name, added_by, now_iso()),
        )
        return self.get_access(instance_id, int(user_id)) or {}

    def get_access(self, instance_id: str, user_id: int) -> dict[str, Any] | None:
        return self._fetchone(
            "SELECT * FROM access WHERE instance_id = ? AND user_id = ?", (instance_id, int(user_id))
        )

    def has_access(self, instance_id: str, user_id: int) -> bool:
        return self.get_access(instance_id, user_id) is not None

    def remove_access(self, instance_id: str, user_id: int) -> bool:
        return self._execute(
            "DELETE FROM access WHERE instance_id = ? AND user_id = ?", (instance_id, int(user_id))
        ) > 0

    def list_access(self, instance_id: str) -> list[dict[str, Any]]:
        return self._fetchall(
            "SELECT * FROM access WHERE instance_id = ? ORDER BY added_at ASC", (instance_id,)
        )

    def list_instances_for_user(self, user_id: int) -> list[dict[str, Any]]:
        """Instances a member owns or has shared access to."""

        return self._fetchall(
            "SELECT * FROM instances WHERE owner_id = ? "
            "OR id IN (SELECT instance_id FROM access WHERE user_id = ?) "
            "ORDER BY created_at DESC",
            (int(user_id), int(user_id)),
        )

    def find_accessible(self, prefix: str, user_id: int, limit: int = 10) -> list[dict[str, Any]]:
        matches = self.find_instances(prefix, owner_id=None, limit=50)
        allowed = {str(row["id"]) for row in self.list_instances_for_user(user_id)}
        return [row for row in matches if str(row["id"]) in allowed][:limit]

    def user_access_count(self, user_id: int) -> int:
        row = self._fetchone("SELECT COUNT(*) AS c FROM access WHERE user_id = ?", (int(user_id),))
        return int(row["c"]) if row else 0

    # ------------------------------------------------------------------
    # Port forwards
    # ------------------------------------------------------------------
    def get_forward(self, instance_id: str, public_port: int) -> dict[str, Any] | None:
        return self._fetchone(
            "SELECT * FROM port_forwards WHERE instance_id = ? AND public_port = ?",
            (instance_id, int(public_port)),
        )

    def list_forwards(self, instance_id: str) -> list[dict[str, Any]]:
        return self._fetchall(
            "SELECT * FROM port_forwards WHERE instance_id = ? ORDER BY public_port ASC", (instance_id,)
        )

    def all_forwards(self) -> list[dict[str, Any]]:
        return self._fetchall("SELECT * FROM port_forwards ORDER BY public_port ASC")

    def count_forwards(self, instance_id: str) -> int:
        row = self._fetchone("SELECT COUNT(*) AS c FROM port_forwards WHERE instance_id = ?", (instance_id,))
        return int(row["c"]) if row else 0

    def create_forward(
        self,
        forward_id: str,
        instance_id: str,
        public_port: int,
        private_port: int,
        *,
        protocol: str = "tcp",
        label: str | None = None,
        created_by: int | None = None,
    ) -> dict[str, Any]:
        self._execute(
            "INSERT INTO port_forwards (id, instance_id, public_port, private_port, protocol, label, created_at, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (forward_id, instance_id, int(public_port), int(private_port), protocol, label, now_iso(), created_by),
        )
        return self.get_forward(instance_id, int(public_port)) or {}

    def delete_forward(self, instance_id: str, public_port: int) -> bool:
        return self._execute(
            "DELETE FROM port_forwards WHERE instance_id = ? AND public_port = ?",
            (instance_id, int(public_port)),
        ) > 0

    # ------------------------------------------------------------------
    # Metrics history
    # ------------------------------------------------------------------
    def record_metric(
        self,
        instance_id: str,
        *,
        cpu_percent: float,
        cpu_seconds: float = 0.0,
        memory_bytes: int = 0,
        rx_bytes: int = 0,
        tx_bytes: int = 0,
        ts: str | None = None,
    ) -> None:
        self._execute(
            "INSERT INTO metrics (instance_id, ts, cpu_percent, cpu_seconds, memory_bytes, rx_bytes, tx_bytes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                instance_id,
                ts or now_iso(),
                float(cpu_percent),
                float(cpu_seconds),
                int(memory_bytes),
                int(rx_bytes),
                int(tx_bytes),
            ),
        )

    def last_metric(self, instance_id: str) -> dict[str, Any] | None:
        return self._fetchone(
            "SELECT * FROM metrics WHERE instance_id = ? ORDER BY id DESC LIMIT 1", (instance_id,)
        )

    def metrics_since(self, instance_id: str, since_iso: str, limit: int = 500) -> list[dict[str, Any]]:
        rows = self._fetchall(
            "SELECT * FROM metrics WHERE instance_id = ? AND ts >= ? ORDER BY ts ASC, id ASC",
            (instance_id, since_iso),
        )
        return rows[-limit:]

    def count_metrics(self, instance_id: str | None = None) -> int:
        if instance_id is None:
            row = self._fetchone("SELECT COUNT(*) AS c FROM metrics")
        else:
            row = self._fetchone("SELECT COUNT(*) AS c FROM metrics WHERE instance_id = ?", (instance_id,))
        return int(row["c"]) if row else 0

    def prune_metrics(self, before_iso: str) -> int:
        return self._execute("DELETE FROM metrics WHERE ts < ?", (before_iso,))

    def list_auto_restart(self) -> list[dict[str, Any]]:
        return self._fetchall(
            "SELECT * FROM instances WHERE auto_restart = 1 AND status IN ('stopped', 'error') ORDER BY created_at ASC"
        )

    # ------------------------------------------------------------------
    # Users
    # ------------------------------------------------------------------
    def get_user(self, user_id: int) -> dict[str, Any] | None:
        return self._fetchone("SELECT * FROM users WHERE user_id = ?", (int(user_id),))

    def upsert_user(self, user_id: int, user_name: str | None = None, **fields: Any) -> dict[str, Any]:
        stamp = now_iso()
        existing = self.get_user(user_id)
        if existing is None:
            payload = {
                "user_id": int(user_id),
                "user_name": user_name,
                "created_at": stamp,
                "last_seen": stamp,
            }
            for key in ("max_instances", "max_cpu", "max_ram_mb", "max_disk_gb", "banned"):
                if key in fields and key in USER_UPDATABLE_FIELDS:
                    payload[key] = fields[key]
            columns = ", ".join(payload)
            placeholders = ", ".join("?" for _ in payload)
            self._execute(f"INSERT INTO users ({columns}) VALUES ({placeholders})", list(payload.values()))
        else:
            updates: dict[str, Any] = {"last_seen": stamp}
            if user_name:
                updates["user_name"] = user_name
            for key, value in fields.items():
                if key in USER_UPDATABLE_FIELDS:
                    updates[key] = value
            assignments = ", ".join(f"{key} = ?" for key in updates)
            self._execute(
                f"UPDATE users SET {assignments} WHERE user_id = ?",
                list(updates.values()) + [int(user_id)],
            )
        return self.get_user(user_id) or {}

    def update_user(self, user_id: int, **fields: Any) -> dict[str, Any] | None:
        updates = {k: v for k, v in fields.items() if k in USER_UPDATABLE_FIELDS}
        if not updates:
            return self.get_user(user_id)
        assignments = ", ".join(f"{key} = ?" for key in updates)
        self._execute(
            f"UPDATE users SET {assignments} WHERE user_id = ?",
            list(updates.values()) + [int(user_id)],
        )
        return self.get_user(user_id)

    def list_users(self) -> list[dict[str, Any]]:
        return self._fetchall("SELECT * FROM users ORDER BY last_seen DESC")

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def get_setting(self, key: str, default: str | None = None) -> str | None:
        row = self._fetchone("SELECT value FROM settings WHERE key = ?", (key,))
        return row["value"] if row is not None else default

    def set_setting(self, key: str, value: str) -> None:
        self._execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )

    def get_bool_setting(self, key: str, default: bool = False) -> bool:
        value = self.get_setting(key)
        if value is None:
            return default
        return value.lower() in {"1", "true", "yes", "on"}

    # ------------------------------------------------------------------
    # Audit
    # ------------------------------------------------------------------
    def record_audit(
        self,
        action: str,
        actor_id: int | None,
        actor_name: str | None,
        target: str | None = None,
        details: str | None = None,
        ts: str | None = None,
    ) -> int:
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "INSERT INTO audit (ts, actor_id, actor_name, action, target, details) VALUES (?, ?, ?, ?, ?, ?)",
                (ts or now_iso(), actor_id, actor_name, action, target, details),
            )
            return int(cursor.lastrowid or 0)

    def recent_audit(self, limit: int = 10, offset: int = 0) -> list[dict[str, Any]]:
        return self._fetchall(
            "SELECT * FROM audit ORDER BY id DESC LIMIT ? OFFSET ?", (int(limit), int(offset))
        )

    def count_audit(self) -> int:
        row = self._fetchone("SELECT COUNT(*) AS c FROM audit")
        return int(row["c"]) if row else 0

    # ------------------------------------------------------------------
    # Backups
    # ------------------------------------------------------------------
    def create_backup(
        self,
        backup_id: str,
        instance_id: str,
        path: str,
        size_bytes: int,
        created_by: int | None,
        note: str | None = None,
    ) -> dict[str, Any]:
        self._execute(
            "INSERT INTO backups (id, instance_id, path, size_bytes, created_at, created_by, note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (backup_id, instance_id, path, int(size_bytes), now_iso(), created_by, note),
        )
        return self.get_backup(backup_id) or {}

    def get_backup(self, backup_id: str) -> dict[str, Any] | None:
        return self._fetchone("SELECT * FROM backups WHERE id = ?", (backup_id,))

    def find_backup(self, prefix: str, instance_id: str | None = None) -> list[dict[str, Any]]:
        raw = (prefix or "").strip().lower()
        if not raw:
            return []
        escaped = raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        sql = "SELECT * FROM backups WHERE LOWER(id) LIKE ? ESCAPE '\\'"
        params: list[Any] = [escaped + "%"]
        if instance_id:
            sql += " AND instance_id = ?"
            params.append(instance_id)
        sql += " ORDER BY created_at DESC LIMIT 10"
        return self._fetchall(sql, params)

    def list_backups(self, instance_id: str) -> list[dict[str, Any]]:
        return self._fetchall(
            "SELECT * FROM backups WHERE instance_id = ? ORDER BY created_at DESC", (instance_id,)
        )

    def count_backups(self, instance_id: str) -> int:
        row = self._fetchone("SELECT COUNT(*) AS c FROM backups WHERE instance_id = ?", (instance_id,))
        return int(row["c"]) if row else 0

    def delete_backup(self, backup_id: str) -> bool:
        return self._execute("DELETE FROM backups WHERE id = ?", (backup_id,)) > 0

    def all_backups(self) -> list[dict[str, Any]]:
        return self._fetchall("SELECT * FROM backups ORDER BY created_at DESC")

    # ------------------------------------------------------------------
    # Maintenance helpers
    # ------------------------------------------------------------------
    def instances_expiring_before(self, threshold_iso: str) -> list[dict[str, Any]]:
        return self._fetchall(
            "SELECT * FROM instances WHERE expires_at IS NOT NULL AND expires_at != '' "
            "AND expires_at <= ? AND expiry_warned = 0 ORDER BY expires_at ASC",
            (threshold_iso,),
        )

    def instances_expired_before(self, threshold_iso: str) -> list[dict[str, Any]]:
        return self._fetchall(
            "SELECT * FROM instances WHERE expires_at IS NOT NULL AND expires_at != '' "
            "AND expires_at <= ? ORDER BY expires_at ASC",
            (threshold_iso,),
        )

    def list_names(self) -> set[str]:
        rows = self._fetchall("SELECT name FROM instances")
        return {str(row["name"]) for row in rows}

    def stats(self) -> dict[str, int]:
        counts = self.status_counts()
        owners = self.distinct_owners()
        return {
            "total": sum(counts.values()),
            "running": counts.get("running", 0),
            "stopped": counts.get("stopped", 0),
            "frozen": counts.get("frozen", 0),
            "deploying": counts.get("deploying", 0),
            "errors": counts.get("error", 0),
            "owners": len(owners),
        }
