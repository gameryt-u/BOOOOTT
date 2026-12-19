"""Unit tests for pure helper functions in titancloud.utils."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from titancloud.constants import COLOR_SUCCESS
from titancloud.utils import (
    CommandResult,
    chunked,
    clamp,
    code_block,
    discord_timestamp,
    expiry_status,
    format_bytes,
    format_duration,
    format_mb,
    generate_instance_id,
    generate_password,
    iso,
    paginate,
    parse_iso,
    parse_lxc_human_bytes,
    parse_lxc_seconds,
    parse_memory_mb,
    progress_bar,
    sanitize_name,
    status_badge,
    status_color,
    truncate,
    utcnow,
    validate_ssh_key,
)


def test_format_duration():
    assert format_duration(None) == "—"
    assert format_duration(0) == "0s"
    assert format_duration(45) == "45s"
    assert format_duration(125) == "2m 5s"
    assert format_duration(3600) == "1h"
    assert format_duration(90061) == "1d 1h"
    assert format_duration(-5) == "0s"


def test_format_bytes_and_mb():
    assert format_bytes(None) == "—"
    assert format_bytes(0) == "0 B"
    assert format_bytes(512) == "512 B"
    assert format_bytes(1024) == "1.00 KiB"
    assert format_bytes(5 * 1024**3) == "5.00 GiB"
    assert format_mb(None) == "—"
    assert format_mb(512) == "512 MB"
    assert format_mb(2048) == "2.00 GB"


def test_progress_bar_and_percent_edges():
    assert progress_bar(0, 10) == "░" * 10
    assert progress_bar(100, 10) == "█" * 10
    assert progress_bar(50, 10) == "█" * 5 + "░" * 5
    # Out-of-range values are clamped.
    assert progress_bar(-20, 8) == "░" * 8
    assert progress_bar(500, 8) == "█" * 8
    assert progress_bar("not a number", 4) == "░" * 4  # type: ignore[arg-type]


def test_truncate_and_code_block():
    assert truncate(None, 5) == ""
    assert truncate("hello", 10) == "hello"
    assert truncate("hello world", 8) == "hello w…"
    assert len(truncate("x" * 100, 10)) == 10
    block = code_block("echo hi")
    assert block.startswith("```\n") and block.endswith("\n```")
    assert "```" not in code_block("a ``` b")[3:-3]
    assert code_block("ls", "bash").startswith("```bash\n")


def test_sanitize_name():
    assert sanitize_name(None) is None
    assert sanitize_name("   ") is None
    assert sanitize_name("!!!") is None
    assert sanitize_name("My Server 01") == "my-server-01"
    assert sanitize_name("  --Web_App!! ") == "webapp"
    assert sanitize_name("---trim---") == "trim"
    long_name = sanitize_name("a" * 40)
    assert long_name is not None and len(long_name) == 20
    assert sanitize_name("a") == "a"


def test_generators():
    password = generate_password(24)
    assert len(password) == 24
    assert any(ch.isupper() for ch in password)
    assert any(ch.islower() for ch in password)
    assert any(ch.isdigit() for ch in password)
    assert any(ch in "!@#%+=-_" for ch in password)
    instance_id = generate_instance_id()
    assert len(instance_id) == 6
    assert all(ch in "0123456789abcdef" for ch in instance_id)


def test_validate_ssh_key():
    valid = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl user@example"
    assert validate_ssh_key(valid) == valid
    assert validate_ssh_key("  " + valid + "  ") == valid
    ecdsa = "ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBB test"
    assert validate_ssh_key(ecdsa) == ecdsa
    assert validate_ssh_key(None) is None
    assert validate_ssh_key("") is None
    assert validate_ssh_key("not-a-key") is None
    assert validate_ssh_key(valid + "\n" + valid) is None
    assert validate_ssh_key("ssh-rsa !!!notbase64!!!") is None


def test_parse_memory_mb():
    assert parse_memory_mb(None) is None
    assert parse_memory_mb("") is None
    assert parse_memory_mb("garbage") is None
    assert parse_memory_mb(512) == 512
    assert parse_memory_mb(1024.0) == 1024
    assert parse_memory_mb("512m") == 512
    assert parse_memory_mb("512 MB") == 512
    assert parse_memory_mb("1024") == 1024
    assert parse_memory_mb("2g") == 2048
    assert parse_memory_mb("1.5 GiB") == 1536
    assert parse_memory_mb("1048576b") == 1
    assert parse_memory_mb("2048k") == 2


def test_time_helpers():
    now = utcnow()
    stamp = iso(now)
    assert stamp is not None
    parsed = parse_iso(stamp)
    assert parsed is not None
    assert abs((parsed - now).total_seconds()) < 1.5

    naive = datetime(2026, 1, 2, 3, 4, 5)
    assert iso(naive) == "2026-01-02T03:04:05+00:00"
    assert parse_iso("2026-01-02T03:04:05Z") == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert parse_iso("not-a-date") is None
    assert parse_iso(None) is None
    assert iso(None) is None

    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    assert discord_timestamp(epoch, "R") == "<t:0:R>"
    assert discord_timestamp(None) == "—"
    assert discord_timestamp("garbage") == "—"


def test_expiry_status():
    assert expiry_status(None) == "♾️ Never"
    future = utcnow() + timedelta(days=3)
    text = expiry_status(future)
    assert text.startswith("<t:") and text.endswith(":R>")
    past = utcnow() - timedelta(hours=1)
    assert "Expired" in expiry_status(past)


def test_status_helpers():
    assert status_badge("running") == "🟢 Online"
    assert status_badge("STOPPED") == "🔴 Offline"
    assert status_badge("frozen") == "🧊 Suspended"
    assert status_badge("unknown-thing") == "⚪ Unknown"
    assert status_badge(None) == "⚪ Unknown"
    assert status_color("running") == COLOR_SUCCESS


def test_lxc_parsers():
    assert parse_lxc_human_bytes(None) == 0
    assert parse_lxc_human_bytes("") == 0
    assert parse_lxc_human_bytes("512 B") == 512
    assert parse_lxc_human_bytes("12.50 MiB") == int(12.5 * 1024**2)
    assert parse_lxc_human_bytes("1.00 GiB") == 1024**3
    assert parse_lxc_human_bytes("2 KiB") == 2048
    assert parse_lxc_human_bytes("nonsense") == 0
    assert parse_lxc_seconds("12.50 seconds") == 12.5
    assert parse_lxc_seconds("") == 0.0
    assert parse_lxc_seconds("bad") == 0.0


def test_chunked_paginate_clamp():
    assert chunked([1, 2, 3, 4, 5], 2) == [[1, 2], [3, 4], [5]]
    assert chunked([1, 2], 0) == [[1, 2]]
    items, page, total = paginate(list(range(12)), 2, 5)
    assert items == [5, 6, 7, 8, 9]
    assert page == 2 and total == 3
    items, page, total = paginate(list(range(12)), 99, 5)
    assert page == 3 and total == 3 and items == [10, 11]
    _, page, total = paginate([], 1, 5)
    assert page == 1 and total == 1
    assert clamp(5, 1, 10) == 5
    assert clamp(-1, 1, 10) == 1
    assert clamp(99, 1, 10) == 10


def test_command_result_helpers():
    result = CommandResult(("cmd",), 1, "out", "err", 0.1)
    assert not result.ok
    assert result.combined() == "out\nerr"
    assert result.tail(4) == "…\nerr"
    ok = CommandResult(("cmd",), 0, "fine", "", 0.1)
    assert ok.ok
    timed = CommandResult(("cmd",), 0, "", "", 1.0, timed_out=True)
    assert not timed.ok
