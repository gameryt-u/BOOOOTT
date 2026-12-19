#!/usr/bin/env bash
# =============================================================================
#  Titancloud updater — sync code, refresh Python dependencies, restart service.
#  Usage: sudo bash update.sh            (run from the new checkout)
#         sudo APP_DIR=/opt/titancloud bash update.sh
# =============================================================================
set -Eeuo pipefail

APP_DIR="${APP_DIR:-/opt/titancloud}"
SERVICE_NAME="titancloud"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"

C_RESET='\033[0m'; C_GREEN='\033[0;32m'; C_YELLOW='\033[1;33m'; C_RED='\033[0;31m'; C_BLUE='\033[0;36m'
info() { echo -e "${C_BLUE}[titancloud]${C_RESET} $*"; }
ok()   { echo -e "${C_GREEN}  ✔${C_RESET} $*"; }
warn() { echo -e "${C_YELLOW}  ▲${C_RESET} $*"; }
fail() { echo -e "${C_RED}  ✖ $*${C_RESET}" >&2; exit 1; }

[[ "${EUID}" -eq 0 ]] || fail "Please run the updater as root: sudo bash update.sh"
[[ -d "${APP_DIR}" ]] || fail "App directory ${APP_DIR} does not exist. Run install.sh first."
[[ -f "${SCRIPT_DIR}/bot.py" ]] || fail "bot.py was not found next to update.sh."

info "Backing up configuration and database…"
STAMP="$(date +%Y%m%d-%H%M%S)"
mkdir -p /var/backups/titancloud
if [[ -f /var/lib/titancloud/titancloud.db ]]; then
  python3 - <<PY
import sqlite3
src = sqlite3.connect("/var/lib/titancloud/titancloud.db")
dst = sqlite3.connect("/var/backups/titancloud/titancloud-db-${STAMP}.db")
with dst:
    src.backup(dst)
src.close(); dst.close()
PY
  ok "Database snapshot: /var/backups/titancloud/titancloud-db-${STAMP}.db"
fi
if [[ -f "${APP_DIR}/.env" ]]; then
  cp "${APP_DIR}/.env" "/var/backups/titancloud/titancloud-env-${STAMP}.bak"
  chmod 600 "/var/backups/titancloud/titancloud-env-${STAMP}.bak"
fi

if [[ "${SCRIPT_DIR}" != "${APP_DIR}" ]]; then
  info "Syncing application files to ${APP_DIR}…"
  rsync -a \
    --exclude '.git' --exclude '.venv' --exclude 'venv' --exclude '__pycache__' \
    --exclude '*.pyc' --exclude '.pytest_cache' --exclude 'logs' --exclude '.env' \
    --exclude '*.db' --exclude '*.db-wal' --exclude '*.db-shm' \
    "${SCRIPT_DIR}/" "${APP_DIR}/"
  ok "Files synced."
else
  ok "Running inside ${APP_DIR}; code already in place."
fi
chmod +x "${APP_DIR}/install.sh" "${APP_DIR}/update.sh" 2>/dev/null || true

if [[ ! -x "${APP_DIR}/.venv/bin/python" ]]; then
  warn "Virtual environment missing — creating it now."
  python3 -m venv "${APP_DIR}/.venv"
fi
info "Updating Python dependencies…"
"${APP_DIR}/.venv/bin/python" -m pip install --disable-pip-version-check -q --upgrade pip wheel
"${APP_DIR}/.venv/bin/python" -m pip install --disable-pip-version-check -q -r "${APP_DIR}/requirements.txt"
ok "Dependencies up to date."

if command -v systemctl >/dev/null 2>&1; then
  info "Restarting ${SERVICE_NAME}.service…"
  systemctl daemon-reload
  systemctl restart "${SERVICE_NAME}.service" || true
  sleep 4
  if systemctl is-active --quiet "${SERVICE_NAME}.service"; then
    ok "${SERVICE_NAME}.service restarted successfully."
  else
    warn "${SERVICE_NAME}.service failed to start. Recent logs:"
    journalctl -u "${SERVICE_NAME}" -n 40 --no-pager || true
    exit 1
  fi
else
  warn "systemd not available — restart the bot manually."
fi

echo
echo -e "${C_GREEN}Titancloud updated.${C_RESET} Database snapshot and .env backup are in /var/backups/titancloud/."
