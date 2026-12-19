"""Networking helpers: public SSH port forwarding and host checks."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import socket
import urllib.request
from pathlib import Path
from typing import Any

from .config import Settings
from .utils import run_command

log = logging.getLogger(__name__)

NAT_CHAIN = "TITANCLOUD-PREROUTING"
FORWARD_CHAIN = "TITANCLOUD-FORWARD"
_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")


class NetworkManager:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = asyncio.Lock()
        self._public_host: str = settings.public_host.strip()
        self._iptables_missing = False

    # ------------------------------------------------------------------
    # Public host
    # ------------------------------------------------------------------
    @property
    def public_host(self) -> str:
        return self._public_host or "YOUR_SERVER_IP"

    async def resolve_public_host(self, force: bool = False) -> str:
        if self._public_host and not force:
            return self._public_host
        if self.settings.public_host and not force:
            self._public_host = self.settings.public_host.strip()
            return self._public_host

        for url in ("https://api.ipify.org", "https://ifconfig.me/ip", "https://icanhazip.com"):
            try:
                text = await asyncio.to_thread(self._fetch_url, url)
            except Exception:
                continue
            candidate = (text or "").strip()
            if self._valid_host(candidate):
                self._public_host = candidate
                log.info("Detected public host: %s", candidate)
                return candidate

        self._public_host = socket.gethostname()
        log.warning("Could not detect public IP; falling back to hostname %s", self._public_host)
        return self._public_host

    @staticmethod
    def _fetch_url(url: str) -> str:
        req = urllib.request.Request(url, headers={"User-Agent": "titancloud/2.2"})
        with urllib.request.urlopen(req, timeout=6) as response:  # noqa: S310 - fixed https URLs
            return response.read(256).decode("utf-8", errors="replace")

    @staticmethod
    def _valid_host(value: str) -> bool:
        if not value:
            return False
        try:
            ipaddress.ip_address(value)
            return True
        except ValueError:
            return bool(_HOSTNAME_RE.match(value))

    def ssh_command(self, port: int | str | None, host: str | None = None, user: str = "root") -> str:
        target_host = host or self.public_host
        if not port:
            return "Port not assigned yet"
        return f"ssh -p {port} {user}@{target_host}"

    # ------------------------------------------------------------------
    # Bridge / kernel checks
    # ------------------------------------------------------------------
    def bridge_exists(self) -> bool:
        return Path(f"/sys/class/net/{self.settings.bridge}").exists()

    def ip_forward_enabled(self) -> bool:
        try:
            return Path("/proc/sys/net/ipv4/ip_forward").read_text(encoding="utf-8").strip() == "1"
        except OSError:
            return False

    async def ensure_ip_forward(self) -> bool:
        if self.ip_forward_enabled():
            return True
        result = await run_command(["sysctl", "-w", "net.ipv4.ip_forward=1"], timeout=10)
        if not result.ok:
            log.warning("Unable to enable ip_forward: %s", result.tail(300))
        return result.ok

    async def iptables_available(self) -> bool:
        if self._iptables_missing:
            # Re-check occasionally so a package install does not require a restart.
            self._iptables_missing = False
        result = await run_command(["iptables", "--version"], timeout=10)
        if not result.ok:
            self._iptables_missing = True
            return False
        return True

    # ------------------------------------------------------------------
    # Ports
    # ------------------------------------------------------------------
    @staticmethod
    def _can_bind(port: int) -> bool:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("0.0.0.0", int(port)))
            return True
        except OSError:
            return False
        finally:
            sock.close()

    async def port_is_bindable(self, port: int) -> bool:
        return await asyncio.to_thread(self._can_bind, int(port))

    async def pick_port(self, allocate: Any) -> int | None:
        """Use a DB allocator callback and verify the chosen port is free."""

        for _ in range(12):
            port = allocate(self.settings.port_range_start, self.settings.port_range_end)
            if port is None:
                return None
            if await self.port_is_bindable(port):
                return int(port)
        return None

    # ------------------------------------------------------------------
    # iptables
    # ------------------------------------------------------------------
    async def _ipt(self, *args: str, table: str | None = None) -> Any:
        argv = ["iptables", "-w", "5"]
        if table:
            argv += ["-t", table]
        argv += list(args)
        return await run_command(argv, timeout=20)

    async def _ensure_chain(self, chain: str, table: str | None = None) -> bool:
        check = await self._ipt("-L", chain, "-n", table=table)
        if check.ok:
            return True
        create = await self._ipt("-N", chain, table=table)
        return create.ok or (await self._ipt("-L", chain, "-n", table=table)).ok

    async def _ensure_jump(self, parent: str, chain: str, table: str | None = None) -> bool:
        check = await self._ipt("-C", parent, "-j", chain, table=table)
        if check.ok:
            return True
        append = await self._ipt("-A", parent, "-j", chain, table=table)
        return append.ok

    async def flush_rules(self) -> tuple[bool, str]:
        async with self._lock:
            if not await self.iptables_available():
                return False, "iptables is not installed or not available"
            errors: list[str] = []
            for table, chain in ((None, FORWARD_CHAIN), ("nat", NAT_CHAIN)):
                exists = await self._ipt("-L", chain, "-n", table=table)
                if exists.ok:
                    result = await self._ipt("-F", chain, table=table)
                    if not result.ok:
                        errors.append(result.tail(200))
            return (not errors), "; ".join(errors)

    @staticmethod
    def plan_rules(
        instances: list[dict[str, Any]], forwards: list[dict[str, Any]] | None = None
    ) -> tuple[list[tuple[str, ...]], list[tuple[str, ...]], int, int]:
        """Build the NAT and FORWARD rules for running instances and port forwards.

        Returns ``(nat_rules, forward_rules, ssh_count, forward_count)`` where each
        rule is the argument list passed to ``iptables`` (without the table flag).
        """

        nat_rules: list[tuple[str, ...]] = []
        fwd_rules: list[tuple[str, ...]] = []
        by_id: dict[str, tuple[str, dict[str, Any]]] = {}
        ssh_count = 0
        forward_count = 0

        for inst in instances:
            if inst.get("status") != "running":
                continue
            ip = str(inst.get("ip") or "").strip()
            port = inst.get("ssh_port")
            if not ip or not port:
                continue
            try:
                ipaddress.IPv4Address(ip)
                port_int = int(port)
            except (ValueError, TypeError):
                continue
            if not (1024 <= port_int <= 65535):
                continue
            instance_id = str(inst.get("id") or "unknown")
            by_id[instance_id] = (ip, inst)
            comment = f"titancloud-{instance_id}"
            nat_rules.append(
                (
                    "-A", NAT_CHAIN, "-p", "tcp", "--dport", str(port_int),
                    "-m", "comment", "--comment", comment,
                    "-j", "DNAT", "--to-destination", f"{ip}:22",
                )
            )
            fwd_rules.append(
                (
                    "-A", FORWARD_CHAIN, "-p", "tcp", "-d", ip, "--dport", "22",
                    "-m", "comment", "--comment", comment, "-j", "ACCEPT",
                )
            )
            ssh_count += 1

        for fwd in forwards or ():
            entry = by_id.get(str(fwd.get("instance_id") or ""))
            if entry is None:
                continue
            ip, inst = entry
            try:
                public_port = int(fwd.get("public_port"))
                private_port = int(fwd.get("private_port"))
            except (TypeError, ValueError):
                continue
            protocol = str(fwd.get("protocol") or "tcp").lower()
            if protocol not in {"tcp", "udp"}:
                continue
            if not (1024 <= public_port <= 65535 and 1 <= private_port <= 65535):
                continue
            if public_port == int(inst.get("ssh_port") or 0):
                continue
            comment = f"titancloud-fwd-{fwd.get('id', 'x')}"
            nat_rules.append(
                (
                    "-A", NAT_CHAIN, "-p", protocol, "--dport", str(public_port),
                    "-m", "comment", "--comment", comment,
                    "-j", "DNAT", "--to-destination", f"{ip}:{private_port}",
                )
            )
            fwd_rules.append(
                (
                    "-A", FORWARD_CHAIN, "-p", protocol, "-d", ip, "--dport", str(private_port),
                    "-m", "comment", "--comment", comment, "-j", "ACCEPT",
                )
            )
            forward_count += 1

        return nat_rules, fwd_rules, ssh_count, forward_count

    async def sync_rules(
        self,
        instances: list[dict[str, Any]],
        forwards: list[dict[str, Any]] | None = None,
    ) -> tuple[bool, str]:
        """Rebuild the Titancloud NAT/FORWARD chains from the database state.

        All rules live in dedicated chains, so host firewall rules are never
        touched. Rebuilding from scratch makes IP changes and restarts safe.
        """

        async with self._lock:
            if not await self.iptables_available():
                return False, "iptables is not installed or not available"

            await self.ensure_ip_forward()

            if not await self._ensure_chain(NAT_CHAIN, "nat"):
                return False, "failed to create NAT chain"
            if not await self._ensure_chain(FORWARD_CHAIN):
                return False, "failed to create FORWARD chain"
            if not await self._ensure_jump("PREROUTING", NAT_CHAIN, "nat"):
                return False, "failed to hook PREROUTING chain"
            if not await self._ensure_jump("FORWARD", FORWARD_CHAIN):
                return False, "failed to hook FORWARD chain"

            await self._ipt("-F", NAT_CHAIN, table="nat")
            await self._ipt("-F", FORWARD_CHAIN)

            # Established/related traffic must always be accepted.
            ct = await self._ipt(
                "-A", FORWARD_CHAIN, "-m", "conntrack", "--ctstate", "RELATED,ESTABLISHED", "-j", "ACCEPT"
            )
            if not ct.ok:
                await self._ipt(
                    "-A", FORWARD_CHAIN, "-m", "state", "--state", "RELATED,ESTABLISHED", "-j", "ACCEPT"
                )

            nat_rules, fwd_rules, ssh_count, forward_count = self.plan_rules(instances, forwards)
            errors: list[str] = []
            for rule in nat_rules:
                result = await self._ipt(*rule, table="nat")
                if not result.ok:
                    errors.append(result.tail(200))
            for rule in fwd_rules:
                result = await self._ipt(*rule)
                if not result.ok:
                    errors.append(result.tail(200))

            if errors:
                return False, "; ".join(errors)[:600]
            return True, f"{ssh_count} SSH forward(s) and {forward_count} custom port(s) active"

    async def check_health(self) -> list[dict[str, Any]]:
        checks: list[dict[str, Any]] = []
        bridge_ok = self.bridge_exists()
        checks.append(
            {
                "name": "LXC bridge",
                "ok": bridge_ok,
                "detail": f"{self.settings.bridge} is up" if bridge_ok else f"{self.settings.bridge} is missing",
            }
        )
        ipt_ok = await self.iptables_available()
        checks.append(
            {
                "name": "iptables",
                "ok": ipt_ok,
                "detail": "available" if ipt_ok else "iptables binary not found",
            }
        )
        fwd_ok = self.ip_forward_enabled()
        checks.append(
            {
                "name": "IPv4 forwarding",
                "ok": fwd_ok,
                "detail": "enabled" if fwd_ok else "disabled (net.ipv4.ip_forward=0)",
            }
        )
        if ipt_ok:
            nat_ok = (await self._ipt("-L", NAT_CHAIN, "-n", table="nat")).ok
            fwd_chain_ok = (await self._ipt("-L", FORWARD_CHAIN, "-n")).ok
            jump_ok = (await self._ipt("-C", "PREROUTING", "-j", NAT_CHAIN, table="nat")).ok
            checks.append(
                {
                    "name": "Port-forward rules",
                    "ok": nat_ok and fwd_chain_ok and jump_ok,
                    "detail": "chains installed" if nat_ok and fwd_chain_ok and jump_ok else "run /reconcile",
                }
            )
        public_host = self.public_host
        valid_public = bool(public_host) and public_host != "YOUR_SERVER_IP"
        checks.append(
            {
                "name": "Public host",
                "ok": valid_public,
                "detail": public_host if valid_public else "not configured (set PUBLIC_HOST)",
            }
        )
        return checks
