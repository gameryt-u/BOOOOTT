"""Tests for the static catalogs in titancloud.constants."""

from __future__ import annotations

from titancloud.constants import (
    MAX_CPU,
    MAX_DISK_GB,
    MAX_RAM_MB,
    MIN_CPU,
    MIN_DISK_GB,
    MIN_RAM_MB,
    OS_ALIASES,
    OS_CATALOG,
    PLANS,
    host_arch,
    resolve_os,
    resolve_plan,
)


def test_os_catalog_is_consistent():
    assert len(OS_CATALOG) >= 14
    for key, image in OS_CATALOG.items():
        assert image.key == key
        assert image.distro and image.release
        assert image.arch == "amd64"
        assert "/" in image.slug


def test_resolve_os_aliases_and_case():
    assert resolve_os("ubuntu").key == "ubuntu-24.04"
    assert resolve_os("UBUNTU22").key == "ubuntu-22.04"
    assert resolve_os("  Debian  ").key == "debian-12"
    assert resolve_os("debian").key == "debian-12"
    assert resolve_os("arch").key == "archlinux"
    assert resolve_os("ubuntu-24.04").key == "ubuntu-24.04"
    assert resolve_os("windows-xp") is None
    assert resolve_os(None) is None
    assert resolve_os("") is None
    # Every alias must point at a catalog entry.
    for alias, target in OS_ALIASES.items():
        assert target in OS_CATALOG, alias
        resolved = resolve_os(alias)
        assert resolved is not None and resolved.key == target


def test_resolve_os_arch_override():
    image = resolve_os("ubuntu-24.04", "arm64")
    assert image is not None
    assert image.key == "ubuntu-24.04"
    assert image.arch == "arm64"
    same = resolve_os("ubuntu-24.04", "amd64")
    assert same is not None and same.arch == "amd64"
    auto = resolve_os("ubuntu-24.04", "auto")
    assert auto is not None and auto.arch == "amd64"


def test_resolve_plan():
    assert resolve_plan("nano").key == "nano"
    assert resolve_plan("S").key == "small"
    assert resolve_plan("med").key == "medium"
    assert resolve_plan("XL").key == "xl"
    assert resolve_plan("custom") is None
    assert resolve_plan("does-not-exist") is None
    assert resolve_plan(None) is None
    for key, plan in PLANS.items():
        assert plan.key == key
        assert plan.cpu >= MIN_CPU and plan.ram_mb >= MIN_RAM_MB and plan.disk_gb >= MIN_DISK_GB
        assert plan.name and plan.emoji and plan.description


def test_plan_ram_labels():
    assert PLANS["nano"].ram_label == "512 MB"
    assert PLANS["micro"].ram_label == "1 GB"
    assert PLANS["small"].ram_label == "2 GB"
    assert PLANS["xl"].ram_label == "16 GB"


def test_hard_limits_sane():
    assert 1 <= MIN_CPU < MAX_CPU
    assert 128 <= MIN_RAM_MB < MAX_RAM_MB
    assert 1 <= MIN_DISK_GB < MAX_DISK_GB
    arch = host_arch()
    assert arch in {"amd64", "arm64", "i386", "armhf", "ppc64el", "s390x", "riscv64"}
