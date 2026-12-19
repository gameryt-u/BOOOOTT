# Changelog

All notable changes to Titancloud are documented in this file.

## [2.2.0] — 2026-12-19

Rebrand from **GP Cloud** (`gpcloud`) to **Titancloud** (`titancloud`).

### Changed

- Display brand renamed from **GP Cloud** to **Titancloud** (`BRAND_NAME` default is now `Titancloud`).
- Python package renamed from `gpcloud/` to `titancloud/`; all imports, loggers and package metadata use `titancloud` (`pyproject.toml` name `titancloud`).
- Default host paths renamed: application in `/opt/titancloud`, SQLite database at `/var/lib/titancloud/titancloud.db`, backups in `/var/backups/titancloud`, sysctl file `/etc/sysctl.d/99-titancloud.conf`, logs in `titancloud.log`.
- systemd service renamed to `titancloud.service`; `install.sh` and `update.sh` manage the new paths and service, and the installer banner, MOTD and helper branding are Titancloud.
- In-container helpers and files renamed: `titancloud-info`, `/etc/titancloud-motd`, `/etc/update-motd.d/00-titancloud`, `/etc/profile.d/titancloud.sh`, `/root/titancloud-bootstrap.sh`, SSH `99-titancloud.conf`, markers `TITANCLOUD_PROVISION_OK`, `TITANCLOUD_PROVISION_ERROR` and `TITANCLOUD_MOTD_SHOWN`.
- iptables chains renamed from `GPVPS-PREROUTING` / `GPVPS-FORWARD` to `TITANCLOUD-PREROUTING` / `TITANCLOUD-FORWARD`; rule comments use `titancloud-<instance>` and `titancloud-fwd-<forward>`.
- Exception and bot classes renamed to `TitanCloudError` and `TitanCloudBot`.
- Installer non-interactive switch renamed from `GPC_NONINTERACTIVE` to `TITANCLOUD_NONINTERACTIVE`; the systemd unit documentation URL now points to this repository.
- Bumped version to **2.2.0**.

### Migration notes

- Existing GP Cloud v2.1 deployments are not migrated automatically: the service name, app/data directories and firewall chains changed. Re-run `sudo bash install.sh` from the new checkout, or move `/opt/gpcloud`, `/var/lib/gpcloud` and `/var/backups/gpcloud` to the new paths, rename the unit and run `/reconcile`.

## [2.1.0] — 2026-12-18

Major feature expansion focused on day-2 operations, automation and collaboration.

### Added

- **Custom port forwarding** — `/ports list|add|remove` publishes TCP or UDP ports from a container on the host using the same dedicated iptables chains. Public ports are validated against the configured range, checked for conflicts with SSH ports and other forwards, limited per instance (`MAX_FORWARDS_PER_INSTANCE`) and rebuilt automatically with `/reconcile`.
- **LXC snapshots** — `/snapshot list|create|restore|delete` wraps `lxc-snapshot` for fast rollbacks of stopped instances, with confirmation prompts and private ephemeral panels.
- **Instance cloning** — `/clone` (and the **Clone** tool button) copies an instance with `lxc-copy`, stops/restarts the source safely, regenerates the MAC address, allocates a new SSH port and root password, and respects quotas.
- **Shared access / collaborators** — `/share list|add|remove` grants other members access to an instance. Collaborators can list it, view info, run power actions, read credentials, stats, logs, backups, ports and snapshots; owner-only actions (delete, password rotation, schedule, clone, sharing) stay protected. Autocomplete, `/list` and panel switchers include shared servers.
- **Scheduled backups with retention** — `/schedule-backup <id> <every_hours> [keep]` configures per-instance automatic backup intervals (`0` disables) and archive retention, executed by the background scheduler with DM notifications for success and failure.
- **Watchdog auto-restart** — `/autorestart <id> <enabled>` (and the **Auto-Restart** tool button) restarts an instance automatically when its container stops unexpectedly. Manual `/stop` or `/kill` disables it; repeated failures are cooled down (`AUTOHEAL_COOLDOWN_MINUTES`) and crash loops disable themselves after 3 failed attempts within an hour.
- **Usage history** — the scheduler samples CPU, memory and network counters (`ENABLE_METRICS`, `METRICS_INTERVAL`, `METRICS_RETENTION_DAYS`); `/usage <id> [hours]` and the **Usage History** panel render sparklines, averages and peaks over 1–168 hours.
- **Interactive Tools hub** — a new **Tools** button in every management panel opens an ephemeral hub for port forwards, snapshots, backups, usage history, auto-restart, cloning, sharing and backup schedules, with in-place refreshing panels, modals and confirmations.
- **Instance card automation summary** — shows auto-restart state, backup schedule and last backup time.
- **New unit tests** covering port-forward rule planning, shared access, metrics retention, snapshot list parsing, scheduled backup config and validation models.

### Changed

- `/list` now shows instances shared with you (with owner column) in addition to owned servers.
- Instance switchers and autocomplete include shared instances.
- `/reconcile` rebuilds SSH and custom port-forward rules together.
- Instance service `resolve`, `ensure_access` and guards support shared access and owner-only operations.
- Bumped version to **2.1.0**; expanded help menus, README and `.env.example` with all new commands and settings.

## [2.0.0] — 2026-12-17

Complete rewrite of the original Docker-based `vps-deploy-bot` into a privileged LXC VPS control plane.

### Added

- **Privileged LXC backend** replacing Docker entirely:
  - Container creation via `lxc-create -t download` with 14 operating systems and aliases.
  - Privileged configuration (`lxc.apparmor.profile = unconfined`, no `lxc.idmap`, no capability drops) with cgroup v2 limits and cgroup v1 fallback for CPU, RAM and pids.
  - Lifecycle: start, stop, restart, force stop, freeze/unfreeze, reinstall, destroy.
  - Live stats (CPU %, memory, disk, network, processes) and in-container logs/exec.
  - Rootfs tar backups with rotation and safe restore.
  - Optional tmate web terminal sessions.
- **Networking**:
  - `lxcbr0` bridge + DHCP and container IP discovery through `lxc-info`.
  - Per-instance public SSH ports mapped with dedicated iptables chains (`TITANCLOUD-PREROUTING`, `TITANCLOUD-FORWARD`), rebuilt idempotently from the database.
  - Auto-detected public host, bindable port selection, health checks.
  - Bridge/IP forwarding/iptables setup automated by the new `install.sh`.
- **First-boot provisioning**:
  - Multi-distro package installation (apt, dnf/yum, apk, pacman, zypper, xbps) of OpenSSH and common tools.
  - Root password and optional SSH public key setup, branded MOTD and `titancloud-info` helper, optional tmate.
- **SQLite persistence** (`titancloud/database.py`) replacing `database.txt`: instances, users/quotas, settings, audit log, backups, WAL mode and thread-safe access.
- **Services layer** (`DeployService`, `InstanceService`) with validation, quota/overcommit/disk checks, rollback on failure and audit logging.
- **Modern Discord UX**:
  - Interactive deploy wizard with OS/plan/user menus and custom-spec modal.
  - Live 7-stage deployment progress embed and DM credential delivery.
  - Personal `/panel` dashboard and full instance manager with buttons, selectors, confirmations and pagination.
  - Staff `/admin` console with host resources, instances, audit, reconcile, maintenance toggle, broadcast modal and health checks.
  - Interactive `/help` menu with command categories, OS catalog, plans and support tips.
  - Branded embeds for every response, including friendly error embeds for expected and unexpected failures.
- **51 slash commands**:
  - Member: `panel`, `manage_vps`, `list`, `info`, `start`, `stop`, `restart`, `kill`, `suspend`, `resume`, `ssh`, `regen-ssh`, `addkey`, `stats`, `logs`, `backup`, `backups`, `restore`, `delbackup`, `remove`, `quota`, `tmate`, `help`, `resources`, `oslist`, `plans`, `health`, `ping`, `uptime`, `about`.
  - Admin: `deploy`, `admin`, `reinstall`, `delete`, `transfer`, `extend`, `limits`, `exec`, `setquota`, `block`, `unblock`, `userinfo`, `top`, `audit`, `maintenance`, `broadcast`, `reconcile`, `cleanup`, `list-all`, `delete-user-container`.
  - Superuser: `sync`.
- **Background scheduler**: presence rotation, state reconciliation, periodic firewall sync, soft disk quota warnings/stops, expiry warnings/DMs/grace removal.
- **Installer & updater**: rewritten `install.sh` (LXC bridge, sysctl, venv, interactive `.env`, systemd unit, firewall) and new `update.sh` (database/.env backups, dependency refresh, restart).
- **Documentation & tests**: comprehensive README, `.env.example`, `pyproject.toml`, and pytest unit tests for utils, constants, database, LXC parser and network helpers.

### Changed

- Brand renamed to **GP Cloud** (rebranded to **Titancloud** in 2.2.0), version `2.0.0`, indigo color palette (`0x6C5CE7`).
- Legacy command names preserved where sensible: `/manage_vps`, `/list-all`, `/delete-user-container`, `/regen-ssh`.
- Configuration moved from `config.json` to `.env` (environment variables, optional `python-dotenv`).
- `setup.py`-free packaging metadata via `pyproject.toml`.

### Removed

- Docker deployment/provisioning and `Dockerfile.*`.
- `bot.py` v1 and `config.json`.
- Pipe-delimited `database.txt` storage (no automatic migration).
