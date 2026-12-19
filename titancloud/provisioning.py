"""First-boot provisioning for freshly created LXC containers."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from .config import Settings
from .lxc import LXCManager, strip_ansi
from .utils import format_mb

log = logging.getLogger(__name__)

ProgressCallback = Callable[[str], Awaitable[None] | None]


@dataclass(slots=True)
class ProvisionResult:
    ok: bool
    ssh_ready: bool = False
    error: str = ""
    warnings: list[str] = field(default_factory=list)
    output: str = ""


BOOTSTRAP_SCRIPT = r"""#!/bin/sh
# Titancloud first-boot bootstrap. Controlled by the host bot.
echo "==> Titancloud bootstrap starting"
export DEBIAN_FRONTEND=noninteractive
export APT_LISTCHANGES_FRONTEND=none

PM=none
if command -v apt-get >/dev/null 2>&1; then PM=apt
elif command -v dnf >/dev/null 2>&1; then PM=dnf
elif command -v yum >/dev/null 2>&1; then PM=yum
elif command -v apk >/dev/null 2>&1; then PM=apk
elif command -v pacman >/dev/null 2>&1; then PM=pacman
elif command -v zypper >/dev/null 2>&1; then PM=zypper
elif command -v xbps-install >/dev/null 2>&1; then PM=xbps
fi
echo "==> Package manager: $PM"

install_ssh() {
  case "$PM" in
    apt)
      apt-get update -y >/dev/null 2>&1 || true
      if [ "@@UPDATE_SYSTEM@@" = "1" ]; then
        apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" upgrade || true
      fi
      apt-get install -y --no-install-recommends openssh-server || true
      apt-get install -y --no-install-recommends curl wget git nano htop ca-certificates tmux unzip tar sudo procps iproute2 iputils-ping bash || true
      apt-get install -y --no-install-recommends neofetch >/dev/null 2>&1 || apt-get install -y --no-install-recommends fastfetch >/dev/null 2>&1 || true
      ;;
    dnf|yum)
      $PM -y install openssh-server || true
      $PM -y install curl wget git nano htop ca-certificates tmux unzip tar sudo procps-ng iproute iputils || true
      if [ "@@INSTALL_TMATE@@" = "1" ]; then $PM -y install tmate || true; fi
      ;;
    apk)
      apk update >/dev/null 2>&1 || true
      apk add --no-cache openssh || true
      apk add --no-cache curl wget git nano htop ca-certificates tmux unzip tar sudo procps iproute2 iputils bash || true
      apk add --no-cache neofetch >/dev/null 2>&1 || apk add --no-cache fastfetch >/dev/null 2>&1 || true
      if [ "@@INSTALL_TMATE@@" = "1" ]; then apk add --no-cache tmate || true; fi
      ;;
    pacman)
      pacman -Sy --noconfirm >/dev/null 2>&1 || true
      if [ "@@UPDATE_SYSTEM@@" = "1" ]; then pacman -Su --noconfirm || true; fi
      pacman -S --noconfirm --needed openssh || true
      pacman -S --noconfirm --needed curl wget git nano htop ca-certificates tmux unzip tar sudo procps-ng iproute2 iputils || true
      pacman -S --noconfirm --needed fastfetch >/dev/null 2>&1 || pacman -S --noconfirm --needed neofetch >/dev/null 2>&1 || true
      if [ "@@INSTALL_TMATE@@" = "1" ]; then pacman -S --noconfirm --needed tmate || true; fi
      ;;
    zypper)
      zypper --non-interactive --gpg-auto-import-keys refresh >/dev/null 2>&1 || true
      zypper --non-interactive install openssh || true
      zypper --non-interactive install curl wget git nano htop ca-certificates tmux unzip tar sudo procps iproute2 iputils || true
      if [ "@@INSTALL_TMATE@@" = "1" ]; then zypper --non-interactive install tmate || true; fi
      ;;
    xbps)
      xbps-install -Sy openssh || true
      xbps-install -Sy curl wget git nano htop ca-certificates tmux unzip tar sudo procps-ng iproute2 iputils || true
      if [ "@@INSTALL_TMATE@@" = "1" ]; then xbps-install -Sy tmate || true; fi
      ;;
    *)
      echo "WARNING: unknown package manager; assuming SSH is already present"
      ;;
  esac
}
install_ssh

if [ -x /usr/sbin/sshd ] && ! command -v sshd >/dev/null 2>&1; then
  PATH="$PATH:/usr/sbin:/sbin"
  export PATH
fi

if ! command -v sshd >/dev/null 2>&1 && [ ! -x /usr/sbin/sshd ]; then
  echo "TITANCLOUD_PROVISION_ERROR: openssh-server could not be installed"
  exit 1
fi

echo "==> Configuring SSH"
mkdir -p /etc/ssh/sshd_config.d /run/sshd /var/empty /root/.ssh
chmod 700 /root/.ssh
cat > /etc/ssh/sshd_config.d/99-titancloud.conf <<'SSHEOF'
PermitRootLogin yes
PasswordAuthentication yes
PubkeyAuthentication yes
X11Forwarding yes
PrintMotd yes
ClientAliveInterval 60
ClientAliveCountMax 3
MaxAuthTries 5
SSHEOF
if ! grep -q "sshd_config.d" /etc/ssh/sshd_config 2>/dev/null; then
  printf 'Include /etc/ssh/sshd_config.d/*.conf\n' | cat - /etc/ssh/sshd_config > /etc/ssh/sshd_config.titancloud && mv /etc/ssh/sshd_config.titancloud /etc/ssh/sshd_config
fi
if command -v ssh-keygen >/dev/null 2>&1; then
  ssh-keygen -A >/dev/null 2>&1 || true
fi

if command -v ufw >/dev/null 2>&1; then ufw allow 22/tcp >/dev/null 2>&1 || true; fi
if command -v firewall-cmd >/dev/null 2>&1; then
  firewall-cmd --permanent --add-service=ssh >/dev/null 2>&1 || true
  firewall-cmd --reload >/dev/null 2>&1 || true
fi

start_ssh() {
  if command -v systemctl >/dev/null 2>&1; then
    systemctl enable ssh >/dev/null 2>&1 || systemctl enable sshd >/dev/null 2>&1 || true
    systemctl restart ssh >/dev/null 2>&1 || systemctl restart sshd >/dev/null 2>&1 || \
      systemctl start ssh >/dev/null 2>&1 || systemctl start sshd >/dev/null 2>&1 || true
  fi
  if command -v service >/dev/null 2>&1; then
    service ssh restart >/dev/null 2>&1 || service sshd restart >/dev/null 2>&1 || \
      service ssh start >/dev/null 2>&1 || service sshd start >/dev/null 2>&1 || true
  fi
  if command -v rc-update >/dev/null 2>&1; then
    rc-update add sshd default >/dev/null 2>&1 || true
    /etc/init.d/sshd restart >/dev/null 2>&1 || true
  fi
  if command -v sv >/dev/null 2>&1; then
    ln -sf /etc/sv/sshd /var/service/sshd >/dev/null 2>&1 || true
    sv restart sshd >/dev/null 2>&1 || true
  fi
}
start_ssh

echo "==> Writing Titancloud identity"
printf '%s\n' "@@NAME@@" > /etc/hostname
hostname "@@NAME@@" >/dev/null 2>&1 || true
if ! grep -q "@@NAME@@" /etc/hosts 2>/dev/null; then
  printf '127.0.1.1 @@NAME@@\n' >> /etc/hosts
fi

cat > /etc/titancloud-motd <<'MOTDEOF'
==========================================================
          T I T A N C L O U D   •   L X C   V P S
==========================================================
  Instance : @@NAME@@
  OS       : @@OS_NAME@@
  Compute  : @@CPU@@ vCPU  /  @@RAM_LABEL@@ RAM
  Disk     : @@DISK_GB@@ GB (soft quota)
  SSH      : ssh -p @@SSH_PORT@@ root@@@PUBLIC_HOST@@
----------------------------------------------------------
  Helpers  : titancloud-info  •  htop  •  tmux  •  fastfetch
==========================================================
MOTDEOF
cp /etc/titancloud-motd /etc/motd 2>/dev/null || true
if [ -d /etc/update-motd.d ]; then
  rm -f /etc/update-motd.d/50-motd-news /etc/update-motd.d/50-landscape-sysinfo \
        /etc/update-motd.d/10-help-text /etc/update-motd.d/91-contract-ua-esm-status \
        /etc/update-motd.d/88-esm-announce /etc/update-motd.d/91-release-upgrade 2>/dev/null || true
  cat > /etc/update-motd.d/00-titancloud <<'UPDEOF'
#!/bin/sh
cat /etc/titancloud-motd 2>/dev/null || true
UPDEOF
  chmod +x /etc/update-motd.d/00-titancloud
fi

cat > /usr/local/bin/titancloud-info <<'INFOEOF'
#!/bin/sh
echo "Titancloud instance information"
echo "-----------------------------"
echo "Hostname : $(hostname 2>/dev/null || echo unknown)"
echo "Kernel   : $(uname -sr 2>/dev/null || echo unknown)"
echo "CPUs     : $(nproc 2>/dev/null || echo '?') vCPU"
MEM="unknown"
if [ -r /sys/fs/cgroup/memory.max ]; then
  LIM=$(cat /sys/fs/cgroup/memory.max)
  if [ "$LIM" = "max" ]; then MEM="unlimited"; else MEM="$(awk -v b="$LIM" 'BEGIN { printf "%.0f MB", b/1024/1024 }')"; fi
elif [ -r /sys/fs/cgroup/memory/memory.limit_in_bytes ]; then
  LIM=$(cat /sys/fs/cgroup/memory/memory.limit_in_bytes)
  MEM="$(awk -v b="$LIM" 'BEGIN { printf "%.0f MB", b/1024/1024 }')"
fi
echo "RAM limit: $MEM"
echo "Disk used: $(df -h / 2>/dev/null | awk 'NR==2 {print $3 " / " $2}' || echo unknown)"
echo "SSH port : @@SSH_PORT@@ (on host @@PUBLIC_HOST@@)"
INFOEOF
chmod +x /usr/local/bin/titancloud-info

cat > /etc/profile.d/titancloud.sh <<'PROFILEEOF'
alias ll='ls -alF'
alias freeh='free -h'
if [ -t 1 ] && [ -z "$TITANCLOUD_MOTD_SHOWN" ]; then
  export TITANCLOUD_MOTD_SHOWN=1
fi
PROFILEEOF
chmod 644 /etc/profile.d/titancloud.sh

echo "==> Cleaning package caches"
case "$PM" in
  apt) apt-get clean >/dev/null 2>&1 || true; rm -rf /var/lib/apt/lists/* >/dev/null 2>&1 || true ;;
  dnf|yum) $PM clean all >/dev/null 2>&1 || true ;;
  apk) rm -rf /var/cache/apk/* >/dev/null 2>&1 || true ;;
  pacman) pacman -Scc --noconfirm >/dev/null 2>&1 || true ;;
  zypper) zypper clean -a >/dev/null 2>&1 || true ;;
esac

rm -f /root/titancloud-bootstrap.sh 2>/dev/null || true
echo "TITANCLOUD_PROVISION_OK"
"""


def build_bootstrap_script(settings: Settings, instance: dict[str, Any]) -> str:
    replacements = {
        "@@NAME@@": str(instance.get("name", "vps")),
        "@@OS_NAME@@": str(instance.get("os_key", "linux")),
        "@@CPU@@": str(instance.get("cpu", 1)),
        "@@RAM_LABEL@@": format_mb(instance.get("ram_mb", 512)),
        "@@RAM_MB@@": str(instance.get("ram_mb", 512)),
        "@@DISK_GB@@": str(instance.get("disk_gb", 5)),
        "@@SSH_PORT@@": str(instance.get("ssh_port") or "22"),
        "@@PUBLIC_HOST@@": settings.public_host or "YOUR_SERVER_IP",
        "@@UPDATE_SYSTEM@@": "1" if settings.provision_update else "0",
        "@@INSTALL_TMATE@@": "1" if settings.enable_tmate else "0",
    }
    script = BOOTSTRAP_SCRIPT
    for token, value in replacements.items():
        script = script.replace(token, value)
    return script


async def wait_for_tcp(host: str, port: int, timeout: float = 90.0, interval: float = 2.0) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        writer: asyncio.StreamWriter | None = None
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=4)
            _ = reader
            return True
        except (TimeoutError, OSError):
            await asyncio.sleep(interval)
        finally:
            if writer is not None:
                try:
                    writer.close()
                    await writer.wait_closed()
                except Exception:
                    pass
    return False


async def _maybe_await(callback: ProgressCallback | None, message: str) -> None:
    if callback is None:
        return
    try:
        result = callback(message)
        if asyncio.iscoroutine(result):
            await result
    except Exception:
        log.debug("progress callback failed", exc_info=True)


async def provision_container(
    lxc: LXCManager,
    settings: Settings,
    instance: dict[str, Any],
    password: str,
    ssh_key: str | None = None,
    *,
    progress: ProgressCallback | None = None,
) -> ProvisionResult:
    """Bootstrap SSH, a root password, MOTD and helpers inside a container."""

    name = str(instance["name"])
    ip = str(instance.get("ip") or "")
    warnings: list[str] = []

    await _maybe_await(progress, "Installing SSH server and base tools…")
    script = build_bootstrap_script(settings, instance)
    write = await lxc.write_file(name, "/root/titancloud-bootstrap.sh", script, mode="700")
    if not write.ok:
        return ProvisionResult(False, error=f"could not upload bootstrap script: {write.tail(600)}")

    result = await lxc.shell(name, "/bin/sh /root/titancloud-bootstrap.sh", timeout=settings.provision_timeout)
    output = strip_ansi(result.stdout + "\n" + result.stderr).strip()
    if result.timed_out:
        return ProvisionResult(False, error=f"provisioning timed out after {settings.provision_timeout}s", output=output)
    if not result.ok or "TITANCLOUD_PROVISION_OK" not in result.stdout:
        return ProvisionResult(
            False,
            error=f"bootstrap script failed (exit {result.returncode}): {result.tail(900)}",
            output=output,
        )

    await _maybe_await(progress, "Setting root credentials…")
    pw_result = await lxc.set_password(name, password)
    if not pw_result.ok:
        if ssh_key:
            warnings.append("Could not set the root password; SSH key login is still available.")
        else:
            return ProvisionResult(False, error=f"failed to set root password: {pw_result.tail(400)}", output=output)

    if ssh_key:
        await _maybe_await(progress, "Installing SSH public key…")
        key_result = await lxc.write_file(name, "/root/.ssh/authorized_keys", ssh_key.strip() + "\n", mode="600")
        if not key_result.ok:
            warnings.append("Could not install the SSH public key.")
        else:
            await lxc.shell(name, "chmod 700 /root/.ssh && chown -R root:root /root/.ssh", timeout=20)

    await _maybe_await(progress, "Waiting for SSH daemon…")
    ssh_ready = False
    if ip:
        ssh_ready = await wait_for_tcp(ip, 22, timeout=90)
        if not ssh_ready:
            # One more attempt to kick the daemon (some minimal images need a nudge).
            await lxc.shell(
                name,
                "systemctl restart ssh >/dev/null 2>&1 || systemctl restart sshd >/dev/null 2>&1 || "
                "service ssh restart >/dev/null 2>&1 || service sshd restart >/dev/null 2>&1 || "
                "/etc/init.d/sshd restart >/dev/null 2>&1 || true",
                timeout=30,
            )
            ssh_ready = await wait_for_tcp(ip, 22, timeout=45)
    else:
        warnings.append("No container IP address was detected.")

    if not ssh_ready:
        # Gather diagnostics for the error embed.
        diag = await lxc.shell(
            name,
            "echo '--- sshd ---'; ps aux 2>/dev/null | grep -i ssh | grep -v grep || true; "
            "echo '--- ip ---'; (ip -4 addr 2>/dev/null || ifconfig 2>/dev/null || true) | head -30; "
            "echo '--- port ---'; (ss -ltn 2>/dev/null || netstat -ltn 2>/dev/null || true) | head -20",
            timeout=25,
        )
        details = (diag.stdout or diag.stderr or "").strip()
        return ProvisionResult(
            False,
            error=(
                "SSH did not become reachable on the container IP. "
                f"{details[-700:] if details else 'no diagnostics available'}"
            ),
            warnings=warnings,
            output=output,
        )

    return ProvisionResult(True, ssh_ready=True, warnings=warnings, output=output)
