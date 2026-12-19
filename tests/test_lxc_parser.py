"""Tests for LXC output parsers."""

from __future__ import annotations

from titancloud.lxc import LXCInfo, parse_lxc_info, strip_ansi

SAMPLE_INFO = """\
Name:           vps-abc123
State:          RUNNING
PID:            4321
IP:             10.0.3.105
IP:             10.0.3.105
Link:           vethAB12CD
 TX bytes:      1.50 MiB
 RX bytes:      512.00 KiB
 Total bytes:   1.99 MiB
CPU use:        12.50 seconds
BlkIO use:      0 bytes
Memory use:     45.25 MiB
KMem use:       0 bytes
Link:           vethAB12CD
 TX bytes:      1.50 MiB
 RX bytes:      512.00 KiB
 Total bytes:   1.99 MiB
"""


def test_parse_running_info():
    info = parse_lxc_info(SAMPLE_INFO, name="fallback")
    assert isinstance(info, LXCInfo)
    assert info.name == "vps-abc123"
    assert info.state == "RUNNING"
    assert info.running is True and info.missing is False
    assert info.pid == 4321
    assert info.ips == ["10.0.3.105"]
    assert info.ipv4 == "10.0.3.105"
    assert info.cpu_seconds == 12.5
    assert info.memory_bytes == int(45.25 * 1024**2)
    assert info.processes == 0
    assert info.tx_bytes == int(1.5 * 1024**2)
    assert info.rx_bytes == 512 * 1024


def test_parse_stopped_and_frozen():
    stopped = parse_lxc_info("Name: vps-x\nState: STOPPED\n", name="ignored")
    assert stopped.state == "STOPPED" and not stopped.running and not stopped.missing
    assert stopped.ipv4 is None
    assert stopped.name == "vps-x"

    frozen = parse_lxc_info("Name: vps-y\nState: frozen\nIP: 10.0.3.9\nProcesses: 17\nMemory limit: 2.00 GiB\n")
    assert frozen.state == "FROZEN"
    assert frozen.ipv4 == "10.0.3.9"
    assert frozen.processes == 17
    assert frozen.memory_limit_bytes == 2 * 1024**3


def test_parse_empty_and_unknown():
    empty = parse_lxc_info("", name="ghost")
    assert empty.state == "MISSING" and empty.missing and empty.name == "ghost"
    garbage = parse_lxc_info("not lxc output\nno colons here", name="weird")
    assert garbage.state == "UNKNOWN" and not garbage.missing
    unknown = parse_lxc_info("Name: x\n", name="y")
    assert unknown.state == "UNKNOWN" and unknown.name == "x"


def test_parse_ips_and_ipv4_preference():
    info = parse_lxc_info("Name: x\nState: RUNNING\nIP: 127.0.0.1, 10.0.3.44 fe80::1\n")
    assert "127.0.0.1" in info.ips and "10.0.3.44" in info.ips and "fe80::1" in info.ips
    assert info.ipv4 == "10.0.3.44"
    only_loopback = parse_lxc_info("Name: x\nState: RUNNING\nIP: 127.0.0.1\n")
    assert only_loopback.ipv4 is None


def test_parse_invalid_numbers_and_duplicates():
    info = parse_lxc_info(
        "Name: x\nState: RUNNING\nPID: abc\nProcesses: nope\nIP: 10.0.3.7\nIP: 10.0.3.7\n"
        "CPU use: garbage\nMemory use: ???\n"
    )
    assert info.pid == 0
    assert info.processes == 0
    assert info.ips == ["10.0.3.7"]
    assert info.cpu_seconds == 0.0
    assert info.memory_bytes == 0


def test_strip_ansi():
    assert strip_ansi("\x1b[32mRUNNING\x1b[0m") == "RUNNING"
    assert strip_ansi(None) == ""
    assert strip_ansi("plain") == "plain"
