#!/usr/bin/env bash
# =============================================================================
#  Titancloud — privileged LXC VPS deployer installer
#  Supports Debian / Ubuntu hosts with systemd. Must be run as root:
#      sudo bash install.sh
# =============================================================================
set -Eeuo pipefail

APP_DIR="${APP_DIR:-/opt/titancloud}"
DATA_DIR="/var/lib/titancloud"
BACKUP_DIR="/var/backups/titancloud"
SERVICE_NAME="titancloud"
BRIDGE="${BRIDGE:-lxcbr0}"
LXC_ADDR="10.0.3.1"
LXC_NETWORK="10.0.3.0/24"
DHCP_RANGE="10.0.3.100,10.0.3.254"
NONINTERACTIVE="${TITANCLOUD_NONINTERACTIVE:-0}"

C_RESET='\033[0m'
C_GREEN='\033[0;32m'
C_YELLOW='\033[1;33m'
C_RED='\033[0;31m'
C_BLUE='\033[0;36m'
C_BOLD='\033[1m'

info() { echo -e "${C_BLUE}[titancloud]${C_RESET} $*"; }
ok()   { echo -e "${C_GREEN}  ✔${C_RESET} $*"; }
warn() { echo -e "${C_YELLOW}  ▲${C_RESET} $*"; }
fail() { echo -e "${C_RED}  ✖ $*${C_RESET}" >&2; exit 1; }
trap 'echo -e "${C_RED}Installation failed at line $LINENO. Run the script again after fixing the error.${C_RESET}" >&2' ERR

# -----------------------------------------------------------------------------
# 0. Pre-flight checks
# -----------------------------------------------------------------------------
echo -e "${C_BOLD}"
echo "  ╔══════════════════════════════════════════════════════════╗"
echo "  ║          Titancloud  •  Privileged LXC Installer         ║"
echo "  ╚══════════════════════════════════════════════════════════╝"
echo -e "${C_RESET}"

[[ "${EUID}" -eq 0 ]] || fail "Please run this installer as root:  sudo bash install.sh"
command -v apt-get >/dev/null 2>&1 || fail "This installer supports Debian/Ubuntu (apt) systems only."
command -v systemctl >/dev/null 2>&1 || warn "systemd was not detected; the service unit will be installed but not started."

if [[ -r /etc/os-release ]]; then
  # shellcheck disable=SC1091
  . /etc/os-release
  info "Detected OS: ${PRETTY_NAME:-unknown}"
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
[[ -f "${SCRIPT_DIR}/bot.py" ]] || fail "bot.py was not found next to install.sh (${SCRIPT_DIR})."
if [[ "${SCRIPT_DIR}" != "${APP_DIR}" ]]; then
  info "Installing application from ${SCRIPT_DIR} → ${APP_DIR}"
fi

export DEBIAN_FRONTEND=noninteractive

# -----------------------------------------------------------------------------
# 1. System packages
# -----------------------------------------------------------------------------
info "Installing system packages (LXC, networking, Python)…"
apt-get update -qq
apt-get install -y -qq \
  lxc lxc-templates bridge-utils dnsmasq-base iptables iproute2 iputils-ping \
  ca-certificates curl git gnupg openssl rsync tar gzip xz-utils \
  python3 python3-venv python3-pip procps >/dev/null
ok "Packages installed."

if [[ ! -f /usr/share/lxc/templates/lxc-download && ! -x /usr/share/lxc/templates/lxc-download ]]; then
  warn "lxc-download template was not found in /usr/share/lxc/templates. Deployments may fail; install the lxc-templates package for your distro."
fi

# -----------------------------------------------------------------------------
# 2. LXC bridge + DHCP (lxc-net)
# -----------------------------------------------------------------------------
info "Configuring LXC bridge ${BRIDGE} (${LXC_NETWORK})…"
if [[ -f /etc/default/lxc-net ]] && ! grep -q "Titancloud managed" /etc/default/lxc-net; then
  cp /etc/default/lxc-net "/etc/default/lxc-net.bak.$(date +%s)"
  warn "Backed up the existing /etc/default/lxc-net."
fi
cat > /etc/default/lxc-net <<EOF
# Titancloud managed — LXC bridge configuration
USE_LXC_BRIDGE="true"
LXC_BRIDGE="${BRIDGE}"
LXC_ADDR="${LXC_ADDR}"
LXC_NETMASK="255.255.255.0"
LXC_NETWORK="${LXC_NETWORK}"
LXC_DHCP_RANGE="${DHCP_RANGE}"
LXC_DHCP_MAX="155"
LXC_DHCP_CONFILE=""
LXC_DOMAIN=""
EOF
ok "Wrote /etc/default/lxc-net"

if command -v systemctl >/dev/null 2>&1; then
  systemctl enable lxc-net >/dev/null 2>&1 || true
  systemctl restart lxc-net >/dev/null 2>&1 || systemctl start lxc-net >/dev/null 2>&1 || warn "Could not start lxc-net.service (check: systemctl status lxc-net)."
  systemctl enable lxc >/dev/null 2>&1 || true
  sleep 1
fi
if ip link show "${BRIDGE}" >/dev/null 2>&1; then
  ok "Bridge ${BRIDGE} is up."
else
  warn "Bridge ${BRIDGE} is not visible yet. Try: systemctl restart lxc-net"
fi

# -----------------------------------------------------------------------------
# 3. IPv4 forwarding
# -----------------------------------------------------------------------------
info "Enabling IPv4 forwarding…"
cat > /etc/sysctl.d/99-titancloud.conf <<'EOF'
# Titancloud — allow containers to reach the internet through the host
net.ipv4.ip_forward = 1
EOF
sysctl --system >/dev/null 2>&1 || sysctl -p /etc/sysctl.d/99-titancloud.conf >/dev/null 2>&1 || warn "Could not apply sysctl settings automatically."
ok "net.ipv4.ip_forward = 1"

# -----------------------------------------------------------------------------
# 4. Application files
# -----------------------------------------------------------------------------
info "Preparing ${APP_DIR}…"
mkdir -p "${APP_DIR}" "${DATA_DIR}" "${BACKUP_DIR}" "${APP_DIR}/logs"
if [[ "${SCRIPT_DIR}" != "${APP_DIR}" ]]; then
  rsync -a \
    --exclude '.git' --exclude '.venv' --exclude 'venv' --exclude '__pycache__' \
    --exclude '*.pyc' --exclude '.pytest_cache' --exclude 'logs' --exclude '.env' \
    --exclude '*.db' --exclude '*.db-wal' --exclude '*.db-shm' \
    "${SCRIPT_DIR}/" "${APP_DIR}/"
fi
chmod +x "${APP_DIR}/install.sh" "${APP_DIR}/update.sh" 2>/dev/null || true
chmod 755 "${DATA_DIR}" "${BACKUP_DIR}"
ok "Application files in place."

# -----------------------------------------------------------------------------
# 5. Python virtual environment
# -----------------------------------------------------------------------------
info "Creating Python virtual environment…"
if [[ ! -x "${APP_DIR}/.venv/bin/python" ]]; then
  python3 -m venv "${APP_DIR}/.venv"
fi
"${APP_DIR}/.venv/bin/python" -m pip install --disable-pip-version-check -q --upgrade pip wheel
"${APP_DIR}/.venv/bin/python" -m pip install --disable-pip-version-check -q -r "${APP_DIR}/requirements.txt"
ok "Python dependencies installed ($("${APP_DIR}/.venv/bin/python" --version 2>&1))."

# -----------------------------------------------------------------------------
# 6. Configuration (.env)
# -----------------------------------------------------------------------------
DETECTED_HOST="$(curl -fsS --max-time 6 https://api.ipify.org 2>/dev/null || true)"
if [[ -z "${DETECTED_HOST}" ]]; then
  DETECTED_HOST="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
fi
[[ -n "${DETECTED_HOST}" ]] || DETECTED_HOST="YOUR_SERVER_IP"

if [[ ! -f "${APP_DIR}/.env" ]]; then
  info "Creating ${APP_DIR}/.env…"
  if [[ "${NONINTERACTIVE}" != "1" && -t 0 ]]; then
    echo
    echo -e "${C_BOLD}Discord configuration${C_RESET} (press Enter to accept defaults where shown)"
    echo "  Create a bot at https://discord.com/developers/applications and enable the"
    echo "  Server Members privileged intent under Bot → Privileged Gateway Intents."
    echo
    DISCORD_TOKEN=""
    while [[ -z "${DISCORD_TOKEN}" ]]; do
      read -rp "Discord bot token: " DISCORD_TOKEN || true
      DISCORD_TOKEN="${DISCORD_TOKEN//[[:space:]]/}"
      [[ -n "${DISCORD_TOKEN}" ]] || warn "A bot token is required to start the service."
    done
    read -rp "Guild ID for instant command sync (blank = global): " GUILD_ID || true
    read -rp "Admin role IDs, comma separated (blank = none): " ADMIN_ROLE_IDS || true
    read -rp "Superuser user IDs, comma separated (blank = none): " SUPERUSER_IDS || true
    read -rp "Audit log channel ID (blank = disabled): " LOG_CHANNEL_ID || true
    read -rp "Announcement channel ID (blank = same as log): " ANNOUNCE_CHANNEL_ID || true
    read -rp "Public IP or hostname for SSH [${DETECTED_HOST}]: " PUBLIC_HOST || true
    PUBLIC_HOST="${PUBLIC_HOST:-${DETECTED_HOST}}"
    cat > "${APP_DIR}/.env" <<EOF
# Titancloud configuration — generated by install.sh on $(date -Iseconds)
DISCORD_TOKEN=${DISCORD_TOKEN}
GUILD_ID=${GUILD_ID:-}
ADMIN_ROLE_IDS=${ADMIN_ROLE_IDS:-}
SUPERUSER_IDS=${SUPERUSER_IDS:-}
LOG_CHANNEL_ID=${LOG_CHANNEL_ID:-}
ANNOUNCE_CHANNEL_ID=${ANNOUNCE_CHANNEL_ID:-}
PUBLIC_HOST=${PUBLIC_HOST}
BRIDGE=${BRIDGE}
PORT_RANGE_START=20000
PORT_RANGE_END=40000
MAX_INSTANCES_PER_USER=2
MAX_INSTANCES_TOTAL=12
EOF
    ok "Interactive configuration saved."
  else
    cp "${APP_DIR}/.env.example" "${APP_DIR}/.env"
    if [[ "${DETECTED_HOST}" != "YOUR_SERVER_IP" ]]; then
      sed -i "s|^PUBLIC_HOST=.*|PUBLIC_HOST=${DETECTED_HOST}|" "${APP_DIR}/.env"
    fi
    warn "Non-interactive install: ${APP_DIR}/.env was created from .env.example. Edit it and add DISCORD_TOKEN."
  fi
  chmod 600 "${APP_DIR}/.env"
else
  ok "Keeping existing ${APP_DIR}/.env"
fi

# -----------------------------------------------------------------------------
# 7. systemd service
# -----------------------------------------------------------------------------
info "Installing systemd unit ${SERVICE_NAME}.service…"
cat > "/etc/systemd/system/${SERVICE_NAME}.service" <<EOF
[Unit]
Description=Titancloud — Discord LXC VPS control plane
Documentation=https://github.com/gameryt-u/BOOOOTT
After=network-online.target lxc-net.service
Wants=network-online.target lxc-net.service

[Service]
Type=simple
User=root
WorkingDirectory=${APP_DIR}
EnvironmentFile=${APP_DIR}/.env
ExecStart=${APP_DIR}/.venv/bin/python ${APP_DIR}/bot.py
Restart=always
RestartSec=5
TimeoutStopSec=30
KillSignal=SIGINT
LimitNOFILE=65535
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF
if command -v systemctl >/dev/null 2>&1; then
  systemctl daemon-reload
  systemctl enable "${SERVICE_NAME}.service" >/dev/null 2>&1 || true
  ok "Service enabled."
fi

# -----------------------------------------------------------------------------
# 8. Firewall (optional)
# -----------------------------------------------------------------------------
PORT_RANGE_START="$(grep -E '^PORT_RANGE_START=' "${APP_DIR}/.env" 2>/dev/null | head -n1 | cut -d= -f2 | tr -dc '0-9' || true)"
PORT_RANGE_END="$(grep -E '^PORT_RANGE_END=' "${APP_DIR}/.env" 2>/dev/null | head -n1 | cut -d= -f2 | tr -dc '0-9' || true)"
PORT_RANGE_START="${PORT_RANGE_START:-20000}"
PORT_RANGE_END="${PORT_RANGE_END:-40000}"
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -qi "Status: active"; then
  info "Opening SSH port range ${PORT_RANGE_START}:${PORT_RANGE_END}/tcp in ufw…"
  ufw allow "${PORT_RANGE_START}:${PORT_RANGE_END}/tcp" comment "Titancloud SSH range" >/dev/null 2>&1 || warn "Could not add ufw rule."
  ok "ufw rule added."
elif command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
  info "Opening SSH port range ${PORT_RANGE_START}-${PORT_RANGE_END}/tcp in firewalld…"
  firewall-cmd --permanent --add-port="${PORT_RANGE_START}-${PORT_RANGE_END}/tcp" >/dev/null 2>&1 || true
  firewall-cmd --reload >/dev/null 2>&1 || true
  ok "firewalld rule added."
else
  info "No active ufw/firewalld detected — make sure ports ${PORT_RANGE_START}-${PORT_RANGE_END}/tcp are reachable from the internet."
fi

# -----------------------------------------------------------------------------
# 9. Start the bot
# -----------------------------------------------------------------------------
TOKEN_VALUE="$(grep -E '^DISCORD_TOKEN=' "${APP_DIR}/.env" 2>/dev/null | head -n1 | cut -d= -f2- | tr -d '[:space:]' || true)"
if [[ -n "${TOKEN_VALUE}" && "${TOKEN_VALUE}" != "your-token-here" ]]; then
  if command -v systemctl >/dev/null 2>&1; then
    info "Starting ${SERVICE_NAME}.service…"
    systemctl restart "${SERVICE_NAME}.service" || true
    sleep 4
    if systemctl is-active --quiet "${SERVICE_NAME}.service"; then
      ok "${SERVICE_NAME}.service is running."
    else
      warn "${SERVICE_NAME}.service is not active yet. Inspect logs with: journalctl -u ${SERVICE_NAME} -n 80 --no-pager"
    fi
  fi
else
  warn "DISCORD_TOKEN is empty — add it to ${APP_DIR}/.env and run: systemctl restart ${SERVICE_NAME}"
fi

# -----------------------------------------------------------------------------
# Done
# -----------------------------------------------------------------------------
ADMIN_ROLES_VALUE="$(grep -E '^ADMIN_ROLE_IDS=' "${APP_DIR}/.env" 2>/dev/null | head -n1 | cut -d= -f2- || true)"
echo
echo -e "${C_GREEN}${C_BOLD}Titancloud installation complete!${C_RESET}"
echo
echo "  App directory : ${APP_DIR}"
echo "  Database      : ${DATA_DIR}/titancloud.db"
echo "  Backups       : ${BACKUP_DIR}"
echo "  Configuration : ${APP_DIR}/.env"
echo
echo -e "${C_BOLD}Next steps${C_RESET}"
echo "  1. Enable the Server Members privileged intent in the Discord Developer Portal"
echo "     (your application → Bot → Privileged Gateway Intents)."
echo "  2. Invite the bot with the 'bot' and 'applications.commands' scopes and at least"
echo "     Send Messages + Embed Links + Read Message History permissions:"
echo "     https://discord.com/api/oauth2/authorize?client_id=YOUR_APP_ID&permissions=83968&scope=bot%20applications.commands"
echo "  3. Add at least one of ADMIN_ROLE_IDS or SUPERUSER_IDS in ${APP_DIR}/.env."
echo "     Current ADMIN_ROLE_IDS: ${ADMIN_ROLES_VALUE:-<empty>}"
echo "  4. Restart after editing:  systemctl restart ${SERVICE_NAME}"
echo
echo -e "${C_BOLD}Useful commands${C_RESET}"
echo "  systemctl status ${SERVICE_NAME}"
echo "  journalctl -u ${SERVICE_NAME} -f"
echo "  systemctl restart ${SERVICE_NAME}"
echo
echo -e "${C_YELLOW}Security note:${C_RED} privileged LXC containers are root-equivalent on this host."
echo -e "  Only give admin access to people you fully trust.${C_RESET}"
