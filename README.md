# ☁️ Titancloud — Privileged LXC VPS Deployer for Discord

**Titancloud** turns a Discord server into a professional control plane for **privileged LXC containers**. Administrators deploy complete Linux servers with one slash command (or the interactive deploy wizard), members manage them from polished Discord panels, and the bot takes care of provisioning, SSH access, firewall port forwarding, monitoring, quotas, backups and expiry automatically.

> **Version 2.2.0** — Titancloud (formerly GP Cloud): a full rewrite of the original Docker-based `vps-deploy-bot` into a privileged LXC control plane, with day-2 operations: custom port forwarding, snapshots, cloning, shared access, scheduled backups, watchdog auto-restart and usage history.

---

## ✨ Features

- **Real LXC servers, no Docker** — containers are created with `lxc-create -t download`, privileged, with cgroup v2 (or v1 fallback) CPU and RAM limits.
- **One-command deployment** — `/deploy` opens a guided wizard (recipient → OS → plan → custom specs → deploy) with a live progress embed and DM credentials on completion.
- **14 operating systems** — Ubuntu 24.04/22.04, Debian 12/13, Alpine 3.21/3.20, Arch Linux, Kali, Fedora 42/41, Rocky 9, AlmaLinux 9, openSUSE Leap 15.6 and Void Linux (aliases supported).
- **Service plans** — Nano, Micro, Small, Medium, Large and XL presets, plus custom CPU/RAM/disk specifications.
- **Interactive control panel** — `/panel` gives every member a personal dashboard: select an instance and start, stop, restart, suspend/resume, force-stop, view SSH credentials, live stats, logs, create backups, reinstall (admins) or delete. A **Tools** button opens the instance tools hub.
- **Tools hub** — one **Tools** button in every management panel opens a private hub for port forwards, snapshots, backups, usage history, auto-restart, cloning, sharing and backup schedules, with in-place refreshing panels, modals and confirmations.
- **Custom port forwarding** — `/ports list|add|remove` publishes TCP or UDP ports on the host and routes them to an instance through the same dedicated iptables chains. Public ports are range-checked, conflict-checked against SSH ports and other forwards, capped per instance (`MAX_FORWARDS_PER_INSTANCE`) and rebuilt with `/reconcile`.
- **LXC snapshots** — `/snapshot list|create|restore|delete` wraps `lxc-snapshot` for fast rollbacks of stopped instances, with confirmation prompts and private ephemeral panels.
- **Instance cloning** — `/clone` (or the **Clone** tool) copies an instance with `lxc-copy`, briefly stops/restarts the source, regenerates the MAC address, allocates a new SSH port and root password, and respects quotas.
- **Shared access / collaborators** — `/share list|add|remove` grants other members access to an instance. Collaborators can list it, view info, use power actions, read credentials, stats, logs, backups, ports and snapshots; delete, transfer, password rotation, schedules, cloning and sharing stay owner-only.
- **Watchdog auto-restart** — `/autorestart <id> <enabled>` restarts an instance automatically when its container stops unexpectedly. Manual `/stop` or `/kill` disables it, repeated failures are cooled down (`AUTOHEAL_COOLDOWN_MINUTES`), and crash loops disable themselves after 3 failed attempts within an hour.
- **Scheduled backups with retention** — `/schedule-backup <id> <every_hours> [keep]` configures per-instance automatic backup intervals and archive retention, executed by the background scheduler with DM notifications for successes and failures.
- **Usage history** — `/usage <id> [hours]` renders CPU and memory sparklines, averages and peaks from samples collected by the scheduler (`ENABLE_METRICS`, `METRICS_INTERVAL`, `METRICS_RETENTION_DAYS`).
- **Staff console** — `/admin` shows host resources, all instances, audit log, network reconciliation, maintenance mode, broadcasts, health checks and a shortcut to the deploy wizard.
- **First-boot provisioning** — installs OpenSSH and useful tools, enables root password/key login, writes a branded MOTD and `titancloud-info` helper, works across `apt`, `dnf`/`yum`, `apk`, `pacman`, `zypper` and `xbps`.
- **Per-instance SSH access** — each container gets a random port in the configured range, published through dedicated iptables chains (`TITANCLOUD-PREROUTING` / `TITANCLOUD-FORWARD`) that are rebuilt from the database at any time with `/reconcile`.
- **Rich lifecycle management** — start, stop, restart, kill, freeze/resume, reinstall another OS, change CPU/RAM live, transfer ownership, extend expiry, inspect via `/exec` and `/logs`.
- **Backups** — `/backup`, `/backups`, `/restore`, `/delbackup`; archives are rotated automatically and stored in `BACKUP_DIR`, with optional per-instance scheduled backups and retention.
- **Quotas & overcommit protection** — per-user defaults with per-member overrides (`/setquota`), global host limits, RAM/CPU overcommit factors and minimum free disk checks.
- **Automated housekeeping** — a background scheduler reconciles real container states, keeps firewall rules in sync, enforces soft disk quotas (warn at 90 %, stop at 115 %), warns before expiry and removes instances after the grace period, runs watchdog auto-restart, executes scheduled backups and records usage metrics with pruning.
- **Audit trail** — every important action is stored in SQLite and optionally posted as an embed to a log channel.
- **Persistence in SQLite** — thread-safe database replaces the old pipe-delimited `database.txt`, with WAL mode enabled, automatic column migrations and cascading cleanup for forwards, shares and metrics.
- **Professional embeds everywhere** — consistent indigo branding, progress bars, status badges, relative timestamps, field limits respected and friendly error messages for every failure mode.

---

## ⚠️ Security notice

Privileged LXC containers share the host kernel and run without user-namespace remapping (`lxc.idmap` is intentionally removed, AppArmor is unconfined). Inside a container, **root can be equivalent to root on the host**.

- Only give admin access (`ADMIN_ROLE_IDS`, `SUPERUSER_IDS`, or Discord Administrator permission) to people you fully trust.
- Root passwords are stored in the SQLite database so the owner can retrieve them with `/ssh`; protect the host and the database file (mode `600` by default).
- `/exec` runs arbitrary commands inside containers as root and is restricted to administrators; disable it with `ALLOW_EXEC=false` if you do not need it.
- Keep your bot token secret; anyone with it controls the bot.

---

## 🖥️ Requirements

- A **Debian 12 / Ubuntu 22.04 / 24.04** host (installer uses `apt`) with `systemd`.
- A kernel with LXC support (most KVM VPS work; OpenVZ/LXC-inside-LXC hosts usually cannot run nested containers).
- Root access on the host.
- Python 3.11+ (installer creates a virtual environment automatically).
- A Discord application with a bot user — https://discord.com/developers/applications

---

## 🚀 Quick start

```bash
# 1. Clone the repository (or copy this directory to your server)
git clone https://github.com/gameryt-u/BOOOOTT.git
cd BOOOOTT

# 2. Run the installer as root
sudo bash install.sh
```

The installer will:

1. Install `lxc`, `lxc-templates`, `bridge-utils`, `dnsmasq-base`, `iptables`, Python and friends.
2. Configure `/etc/default/lxc-net` with the `lxcbr0` bridge (`10.0.3.0/24`, DHCP `10.0.3.100–254`) and enable `lxc-net.service`.
3. Enable IPv4 forwarding (`/etc/sysctl.d/99-titancloud.conf`).
4. Copy the application to `/opt/titancloud`, create `/var/lib/titancloud` and `/var/backups/titancloud`.
5. Create `/opt/titancloud/.venv` and install `requirements.txt`.
6. Ask for your Discord token, guild ID, admin roles, channels and public host (or create `.env` from `.env.example` in non-interactive mode).
7. Install and enable the `titancloud.service` systemd unit.
8. Open the SSH port range in `ufw`/`firewalld` if one of them is active.
9. Start the bot when a token is configured.

### Enable Discord intents and invite the bot

1. In the [Discord Developer Portal](https://discord.com/developers/applications) open your application → **Bot**.
2. Enable **Server Members Intent** under *Privileged Gateway Intents* (required for role checks and DM delivery).
3. Invite the bot with the `bot` and `applications.commands` scopes and Send Messages, Embed Links and Read Message History permissions:

   ```
   https://discord.com/api/oauth2/authorize?client_id=YOUR_APP_ID&permissions=83968&scope=bot%20applications.commands
   ```

4. Put at least one of `ADMIN_ROLE_IDS` or `SUPERUSER_IDS` in `/opt/titancloud/.env`, then restart: `systemctl restart titancloud`.

> 💡 Set `GUILD_ID` while testing so slash commands sync instantly to your server. Without it, commands sync globally and can take up to an hour to appear.

### Useful service commands

```bash
systemctl status titancloud
journalctl -u titancloud -f
systemctl restart titancloud
```

---

## ⚙️ Configuration

Configuration lives in `/opt/titancloud/.env`. Copy `.env.example` to `.env` and edit it; every key has a sensible default.

| Key | Default | Description |
| --- | --- | --- |
| `DISCORD_TOKEN` | — | **Required.** Bot token. |
| `GUILD_ID` | `0` | Register slash commands in this guild instantly (0 = global sync). |
| `ADMIN_ROLE_IDS` | — | Comma-separated role IDs allowed to use admin commands and `/admin`. |
| `SUPERUSER_IDS` | — | Comma-separated user IDs with superuser powers (`/sync`, cannot be blocked). |
| `LOG_CHANNEL_ID` | `0` | Channel for audit log embeds (0 = disabled). |
| `ANNOUNCE_CHANNEL_ID` | `0` | Channel used by `/broadcast` (falls back to `LOG_CHANNEL_ID`). |
| `PUBLIC_HOST` | auto | Public IP/hostname used in SSH instructions. Auto-detected when empty. |
| `BRIDGE` | `lxcbr0` | LXC bridge interface. |
| `PORT_RANGE_START` / `PORT_RANGE_END` | `20000` / `40000` | Public port range for SSH ports and custom port forwards. |
| `ENABLE_PORT_FORWARDS` | `true` | Allow `/ports` and the Port Forwards tool. |
| `MAX_FORWARDS_PER_INSTANCE` | `5` | Maximum custom port forwards per instance (0–50). |
| `LXC_PATH` | `/var/lib/lxc` | LXC container directory. |
| `LXC_ARCH` | `auto` | LXC architecture (`auto`, `amd64`, `arm64`, …). |
| `DB_PATH` | `/var/lib/titancloud/titancloud.db` | SQLite database path. |
| `BACKUP_DIR` | `/var/backups/titancloud` | Backup archive directory. |
| `LOG_DIR` | `logs` | Log directory (rotating `titancloud.log`). |
| `BACKUP_KEEP` | `3` | Number of backups kept per instance. |
| `BACKUP_MAX_AGE_DAYS` | `30` | Reserved for backup retention policies. |
| `MAX_INSTANCES_PER_USER` | `2` | Default instance quota per member. |
| `MAX_INSTANCES_TOTAL` | `12` | Hard cap of instances on the host. |
| `MAX_USER_CPU` | `8` | Default total vCPU per member. |
| `MAX_USER_RAM_MB` | `8192` | Default total RAM per member (MB). |
| `MAX_USER_DISK_GB` | `100` | Default total disk soft-quota per member (GB). |
| `MAX_CPU_PER_INSTANCE` | `8` | Hard per-instance vCPU limit. |
| `MAX_RAM_MB_PER_INSTANCE` | `16384` | Hard per-instance RAM limit (MB). |
| `MAX_DISK_GB_PER_INSTANCE` | `200` | Hard per-instance disk soft-quota (GB). |
| `MIN_FREE_DISK_GB` | `3` | Refuse deployments when host free disk is below this. |
| `OVERCOMMIT_RAM` | `1.0` | Host RAM overcommit factor. |
| `OVERCOMMIT_CPU` | `1.5` | Host CPU overcommit factor. |
| `ENABLE_EXPIRY` | `true` | Enable expiry dates for new instances. |
| `DEFAULT_EXPIRY_DAYS` | `30` | Default expiry for new instances (0 = never). |
| `EXPIRY_GRACE_HOURS` | `24` | Grace period after expiry before automatic removal. |
| `EXPIRY_WARN_HOURS` | `24` | Send an expiry warning this many hours before expiry. |
| `ENFORCE_DISK_QUOTA` | `true` | Enable automatic disk quota warnings/stops. |
| `DISK_WARN_PERCENT` | `90` | Warn owner when usage reaches this % of soft quota. |
| `DISK_STOP_PERCENT` | `115` | Stop instance when usage reaches this % of soft quota. |
| `MONITOR_INTERVAL` | `60` | Scheduler tick in seconds. |
| `NETWORK_SYNC_INTERVAL` | `300` | Firewall rule reconciliation interval in seconds. |
| `DISK_CHECK_INTERVAL` | `900` | Disk usage check interval in seconds. |
| `BACKUP_CHECK_INTERVAL` | `900` | How often scheduled backups are checked (seconds). |
| `AUTOHEAL_COOLDOWN_MINUTES` | `15` | Minimum minutes between watchdog restarts per instance. |
| `ENABLE_METRICS` | `true` | Record CPU/memory/network samples for `/usage`. |
| `METRICS_INTERVAL` | `300` | Seconds between metric samples. |
| `METRICS_RETENTION_DAYS` | `7` | Days of metric history kept before pruning. |
| `ENABLE_TMATE` | `false` | Enable `/tmate` (installs tmate during provisioning). |
| `ALLOW_EXEC` | `true` | Allow administrators to use `/exec`. |
| `PROVISION_UPDATE` | `false` | Run a full system upgrade during first-boot provisioning. |
| `PROVISION_TIMEOUT` | `900` | Timeout for the provisioning script in seconds. |
| `BRAND_NAME` | `Titancloud` | Brand shown in embeds. |
| `SUPPORT_URL` | — | Optional support link shown in `/help`. |
| `LOG_LEVEL` | `INFO` | Python logging level. |

After editing `.env`, restart the service: `systemctl restart titancloud`.

---

## 🧭 Commands

All responses are embeds. Instance arguments accept an instance **ID or name** (prefix matching allowed) with autocomplete.

### Member commands

| Command | Description |
| --- | --- |
| `/panel` | Open your personal control panel with instance selector and action buttons. |
| `/manage_vps <id>` | Open the management panel for one instance (legacy-compatible). |
| `/list` | Paginated list of your instances and servers shared with you (with owner column). |
| `/info <id>` | Detailed instance card with runtime state, live usage and automation summary. |
| `/start <id>` / `/stop <id>` / `/restart <id>` / `/kill <id>` | Power actions (manual `/stop` or `/kill` disables auto-restart). |
| `/suspend <id>` / `/resume <id>` | Freeze/unfreeze a running container. |
| `/ssh <id>` | Privately show the SSH command and root password. |
| `/regen-ssh <id>` | Rotate the root password (owner only). |
| `/addkey <id> <key>` | Append an SSH public key to `/root/.ssh/authorized_keys`. |
| `/stats <id>` | Live CPU, RAM, disk, network and process statistics. |
| `/logs <id> [lines]` | Read recent journal/syslog output from inside the container. |
| `/usage <id> [hours]` | CPU/memory history with sparklines, averages and peaks (1–168 h). |
| `/autorestart <id> <enabled>` | Toggle watchdog crash auto-restart. |
| `/backup <id>` / `/backups <id>` / `/restore <id> <backup>` / `/delbackup <id> <backup>` | Backup management. |
| `/schedule-backup <id> <every_hours> [keep]` | Configure automatic backups and retention for an owned instance. |
| `/remove <id>` | Permanently delete one of your instances (owner only, with confirmation). |
| `/clone <id> [name]` | Clone an owned instance into a brand-new server. |
| `/ports list <id>` / `/ports add <id> <public_port> <private_port> [protocol] [label]` / `/ports remove <id> <public_port>` | Manage public TCP/UDP port forwards. |
| `/snapshot list <id>` / `/snapshot create <id> [comment]` / `/snapshot restore <id> <snapshot>` / `/snapshot delete <id> <snapshot>` | Manage LXC snapshots. |
| `/share list <id>` / `/share add <id> <user>` / `/share remove <id> <user>` | View, grant and revoke shared instance access (add/remove owner-only). |
| `/quota` | Show your quota usage (admins can pass a user). |
| `/tmate <id>` | Open a temporary tmate web terminal (if enabled). |
| `/help` | Interactive help menu: user commands, admin commands, OS catalog, plans, support tips. |
| `/resources` | Live host resource usage and allocation. |
| `/oslist` / `/plans` | Catalog of supported operating systems and plans. |
| `/health` | Host health: LXC tooling, bridge, iptables, forwarding, database, public host. |
| `/ping` / `/uptime` / `/about` | Latency, uptime and bot information. |

### Administrator commands

Require an admin role in `ADMIN_ROLE_IDS`, Discord Administrator permission, or superuser status.

| Command | Description |
| --- | --- |
| `/deploy [user] [os] [plan] [cpu] [ram_mb] [disk_gb] [name] [expiry_days] [ssh_key] [wizard]` | Launch the deploy wizard (no options or `wizard:true`) or deploy directly. |
| `/admin` | Open the staff console. |
| `/reinstall <id> <os>` | Reinstall an instance with another OS (keeps ID, port and owner). |
| `/delete <id>` | Destroy any instance and its backups. |
| `/transfer <id> <user>` | Transfer ownership and DM the new owner. |
| `/extend <id> <days>` | Extend expiry (0 removes expiry). |
| `/limits <id> <cpu> <ram_mb>` | Change CPU/RAM limits and restart if running. |
| `/exec <id> <command>` | Run a shell command inside a container. |
| `/setquota <user> [instances] [cpu] [ram_mb] [disk_gb] [reset]` | Override a member's quota. |
| `/block <user> [reason]` / `/unblock <user>` | Block/unblock a member. |
| `/userinfo <user>` | Inspect a member's instances, quota and block state. |
| `/top [metric]` | Rank running instances by CPU, RAM, disk or network. |
| `/audit [limit]` | Paginated audit log. |
| `/maintenance <enabled>` | Toggle global maintenance mode. |
| `/broadcast <message> [title]` | Post an announcement embed. |
| `/reconcile` | Rebuild SSH and custom port-forward iptables rules from the database. |
| `/cleanup [apply]` | Find stale DB records, orphan `vps-*` containers and missing backup files; `apply:true` fixes them. |
| `/list-all` | List every instance on the host (legacy-compatible). |
| `/delete-user-container <user>` | Delete all instances owned by a member (legacy-compatible). |
| `/sync` | Re-sync slash commands — **superusers only**. |

---

## 🎛️ Panels & user experience

- **`/deploy` wizard** — select the recipient, OS and plan via menus, open a modal for custom specs, then confirm. The wizard message turns into a live progress embed showing the current stage, elapsed time, target, image and specs. When finished it becomes a success summary with a **Manage Instance** button. Credentials are DM'd to the owner.
- **`/panel`** — personal dashboard with quota usage, upcoming renewals, an instance selector (owned and shared instances), and buttons for Refresh, Host Stats, My Quota, Help and Deploy (administrators only). Selecting an instance opens the management panel with a **Back** button.
- **Instance manager** — rows of buttons for Start, Stop, Restart, Suspend/Resume, Refresh, SSH Info, Stats, Logs, Backup, Force Stop, Delete (with confirmation), a **Tools** hub button, an instance switcher and, for admins, an OS selector to reinstall.
- **Tools hub** — opens privately from the management panel with buttons for **Port Forwards**, **Snapshots**, **Backups** (create, browse, restore, delete), **Usage History**, **Auto-Restart**, **Share Access**, **Clone**, **Backup Schedule** and **Back**. Every sub-panel updates in place, respects owner/collaborator permissions and refreshes when an action completes.
- **`/admin`** — staff console with Refresh, Instances paginator, Host Resources, Health, Audit Log paginator, Reconcile Network, Maintenance toggle, Broadcast modal and Deploy.
- **`/help`** — category selector with user commands, admin commands (admins only), OS catalog, plans and support tips.
- **Confirmations** — destructive actions (delete, restore, reinstall) always require a button confirmation and are disabled after use or timeout.
- **Owner protection** — panels use interaction checks so only the author or an administrator can press the buttons.

---

## 🔄 How deployment works

1. **Validating request** — checks SSH key syntax, permission checks, blocked users, per-user quotas, host overcommit limits and free disk, then reserves a name, ID and SSH port.
2. **Allocating resources** — generates a 20-character root password, inserts a `deploying` record into SQLite and picks a bindable port from the configured range.
3. **Downloading OS image** — `lxc-create -n <name> -t download -- --dist <distro> --release <release> --arch <arch>`.
4. **Configuring container** — rewrites `/var/lib/lxc/<name>/config` as a privileged profile: removes `lxc.idmap`, sets `lxc.apparmor.profile = unconfined`, clears capability drops, applies cgroup v2 (`lxc.cgroup2.*`) or v1 limits for CPU/RAM/pids, configures the bridge with DHCP and a generated MAC.
5. **Booting container** — `lxc-start`, then waits for an IPv4 address reported by `lxc-info`.
6. **Provisioning SSH** — uploads and runs a POSIX bootstrap script: installs `openssh-server` and common tools for the detected package manager, configures root login, enables the daemon (systemd/openrc/runit), writes a branded MOTD and `titancloud-info`, then sets the root password and optional SSH key and waits for SSH on port 22.
7. **Finalizing** — marks the instance `running`, rebuilds iptables rules, resolves the public host and returns credentials.

If anything fails, the new container is stopped and destroyed, the database record is removed and firewall rules are resynced.

**Reinstall** follows the same flow but keeps the instance ID, SSH port, specs and owner.

---

## 🌐 Networking & SSH

- Containers attach to the `lxcbr0` bridge and receive a DHCP address (`10.0.3.100–254` by default).
- Public SSH access and custom port forwards use two dedicated iptables chains:
  - `TITANCLOUD-PREROUTING` in the `nat` table: `DNAT` from `<public>:<ssh_port>` to `<container_ip>:22`, plus one `DNAT` rule per custom forward from `<public>:<public_port>` to `<container_ip>:<private_port>` (`tcp` or `udp`), for instances whose status is `running` and whose container IP is known.
  - `TITANCLOUD-FORWARD` in the `filter` table: accepts the matching forwarded traffic to those containers.
- Each rule is tagged with an iptables comment (`titancloud-<instance>` or `titancloud-fwd-<forward>`), so rebuilding the chains is deterministic and never touches unrelated rules.
- `NetworkManager.sync_rules()` rebuilds these chains idempotently from the database; it runs after every power action, port-forward change, deployment/deletion, on the scheduler interval, and manually via `/reconcile`.
- **Custom port forwarding** — `/ports add` validates TCP/UDP protocol, private port `1–65535`, public port inside `PORT_RANGE_START–PORT_RANGE_END`, uniqueness against every SSH port and forward, and the per-instance limit `MAX_FORWARDS_PER_INSTANCE`. Set `ENABLE_PORT_FORWARDS=false` to disable the feature. Forwards to stopped instances stay stored and are applied automatically when the instance starts.
- Make sure your cloud provider firewall / `ufw` / `firewalld` allows the configured port range (`20000–40000` by default).
- Run `/health` to verify bridge, iptables, IP forwarding, rule presence and public host detection.

> **Note:** container IPs come from DHCP and may change after restarts. Titancloud re-reads the IP on every start and rebuilds rules, so forwards stay correct.

---

## 🤖 Background scheduler

The `tasks` cog runs while the bot is online:

- **Presence rotation** every 90 seconds (running servers, total instances, brand).
- **Every `MONITOR_INTERVAL` (60 s)**:
  - Reconciles database status with real `lxc-info` state (`running`, `stopped`, `frozen`, `error` when a container is missing) and logs unexpected transitions.
  - Syncs firewall rules (SSH + custom forwards) when state changed or every `NETWORK_SYNC_INTERVAL` (300 s).
  - Checks soft disk quotas every `DISK_CHECK_INTERVAL` (900 s): warns owners at `DISK_WARN_PERCENT` (max once per 24 h) and stops instances at `DISK_STOP_PERCENT`.
  - Every 5 minutes: warns owners about instances expiring within `EXPIRY_WARN_HOURS` and removes instances that expired more than `EXPIRY_GRACE_HOURS` ago.
- **Watchdog auto-restart** runs on every monitor tick: instances with `auto_restart = 1` whose status is `stopped` or `error` are restarted through the normal start path when their LXC container exists and is not frozen. Restarts are spaced by `AUTOHEAL_COOLDOWN_MINUTES` per instance; successes notify the owner and audit log, failures are tracked and auto-restart is disabled after **3 failures within an hour** to stop crash loops. Auto-restart cannot be enabled while an instance is not running, and a manual `/stop` or `/kill` turns it off.
- **Scheduled backups** run every `BACKUP_CHECK_INTERVAL` (900 s): each instance with `backup_schedule_hours > 0` is backed up once that interval has passed since `last_backup_at`, keeping its per-instance `backup_keep` archives (or `BACKUP_KEEP`). Owners receive a DM for each success or failure, and failures are recorded so they are not retried on every tick.
- **Metrics history** every `METRICS_INTERVAL` (300 s) when `ENABLE_METRICS=true`: samples CPU %, memory and network counters for running containers into SQLite and prunes rows older than `METRICS_RETENTION_DAYS`.

---

## 💾 Backups

- `/backup <id>` archives the container rootfs to `BACKUP_DIR/<instance>-<backup_id>-<timestamp>.tar.gz` (excluding `proc`, `sys`, `dev`, `run`, `tmp`).
- Old backups are rotated to keep `BACKUP_KEEP` archives per instance, or the instance's own `backup_keep` when set.
- `/restore <id> <backup>` stops the container, swaps the rootfs safely with rollback on failure, and starts it again.
- `/schedule-backup <id> <every_hours> [keep]` (or the **Backup Schedule** tool) enables automatic backups every `1–720` hours with `1–50` retained archives per instance; `every_hours: 0` disables the schedule. Schedules require owner (or admin) permission.
- Deleting an instance removes its backup archives, shares, port forwards, scheduled settings and metric history.

---

## 📸 Snapshots & cloning

- `/snapshot create <id> [comment]` creates an `lxc-snapshot` of a **stopped** instance. Stop the instance first if it is running.
- `/snapshot list <id>` lists snapshot names, paths and timestamps; `/snapshot restore <id> <snapshot>` stops the container and replaces its filesystem with the snapshot (with confirmation); `/snapshot delete <id> <snapshot>` removes one permanently.
- `/clone <id> [name]` copies an owned instance with `lxc-copy` into a new container. If the source is running it is stopped for the copy and restarted afterwards. The clone gets a regenerated MAC address, its own SSH port, a fresh root password, starts running, respects quotas and leaves the source untouched. Cloning requires owner (or admin) permission.

---

## 🤝 Sharing & collaborators

- `/share add <id> <user>` grants another member shared access to an owned instance; `/share remove` revokes it and `/share list` shows everyone with access. Adding, removing and changing shares is restricted to the owner or administrators.
- Shared instances appear in `/list`, `/panel`, management switchers and command autocomplete. Collaborators can view instance info and SSH credentials, use power actions, read stats/logs, create/list/restore/delete backups, manage port forwards and snapshots, and toggle auto-restart.
- Owner-only actions remain protected: delete, transfer, root password rotation (`/regen-ssh`), backup schedule, cloning and sharing. Blocked users and maintenance mode still apply to collaborators.

---

## 📁 Project structure

```
BOOOOTT/
├── bot.py                     # Entry point: logging, bot bootstrap, error handler
├── titancloud/
│   ├── config.py              # Settings dataclass + .env loader
│   ├── constants.py           # Version, colors, plans, OS catalog, limits
│   ├── database.py            # Thread-safe SQLite layer (instances, shares, forwards, metrics)
│   ├── lxc.py                 # LXC wrapper: create, config, lifecycle, backups, snapshots, clone
│   ├── network.py             # Public host detection, bridge/iptables rules (SSH + forwards)
│   ├── provisioning.py        # First-boot bootstrap script + SSH wait
│   ├── services.py            # DeployService and InstanceService business logic
│   ├── embeds.py              # Branded embed builders
│   ├── checks.py              # Admin/superuser checks, rate limiter
│   ├── audit.py               # SQLite + log channel audit logger and DM helper
│   ├── errors.py              # User-facing exception hierarchy
│   ├── utils.py               # Formatting, validation, sparklines, subprocess helpers
│   ├── views/                 # common, panel, manage, tools hub, deploy, admin, help
│   └── cogs/                  # general, user, admin, tasks (watchdog, backups, metrics)
├── tests/                     # Pytest unit tests
├── install.sh                 # Debian/Ubuntu LXC + service installer
├── update.sh                  # Safe updater with DB/.env backups
├── requirements.txt
├── .env.example
└── pyproject.toml
```

---

## 🧪 Development & tests

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt pytest

# Run unit tests (utils, database, constants, LXC parsers, network rules, feature suite)
pytest -q
ruff check .
```

The test suite does not require LXC, iptables or root: it covers pure helpers, SQLite persistence/migrations, LXC and snapshot output parsers, iptables rule planning with custom forwards, shared-access resolution, usage aggregation, backup schedule validation, sparklines and the new configuration keys. Full runtime testing requires a Linux host with LXC.

---

## 🛠️ Troubleshooting

| Symptom | Likely cause / fix |
| --- | --- |
| Bot exits with "Server Members privileged intent is not enabled" | Enable **Server Members Intent** in the Developer Portal → Bot → Privileged Gateway Intents. |
| Slash commands do not appear | Set `GUILD_ID` for instant sync, restart, or run `/sync` (superuser). Global sync can take up to an hour. |
| Deploy fails at "Downloading OS image" | Check the host can reach `https://images.linuxcontainers.org` (`curl -I https://images.linuxcontainers.org`). Ensure `lxc-templates` is installed. |
| Deploy fails at "Booting container" with no IP | The bridge is missing or DHCP is not working. Check `systemctl status lxc-net`, `ip addr show lxcbr0`, `journalctl -u lxc-net`. |
| `/health` says bridge missing | Run `systemctl restart lxc-net` or re-run `sudo bash install.sh`. |
| Container starts but SSH is unreachable | Run `/health`; check rules with `/reconcile`; ensure the cloud firewall allows the port range; try `/exec <id> ps aux | grep sshd` or read `/logs <id>`. |
| Port forward rules missing after reboot | `lxc-net` and iptables rules are rebuilt by the scheduler at startup; run `/reconcile` to rebuild manually right away. |
| Custom port is not reachable | Confirm the instance is running, the public port is inside `PORT_RANGE_START–PORT_RANGE_END`, your cloud firewall allows it, and run `/reconcile`; check `/ports list <id>`. |
| `/snapshot create` refuses to run | Snapshots require a stopped instance — run `/stop <id>` first, then create the snapshot. |
| Auto-restart keeps getting disabled | The watchdog disabled it after 3 failed restarts within an hour. Check `/logs <id>`, fix the container issue, start it and enable `/autorestart` again. |
| `/deploy` says host memory/CPU capacity exceeded | Raise `OVERCOMMIT_RAM` / `OVERCOMMIT_CPU` carefully or lower instance specs. |
| `/cleanup` reports orphan containers | Containers named `vps-*` on the host are not in the database (e.g. after restoring a backup). Review the report, then run `/cleanup apply:true`. |
| Bot cannot write database | Ensure `/var/lib/titancloud` is writable by root (the service runs as root). |
| `pip`/install issues on Debian | Ensure `python3-venv` is installed (the installer handles this). |

---

## 🔁 Migrating from v1

The original bot stored `user|container_id|ssh_line` rows in `database.txt` and used Docker images such as `ubuntu-vps`. Version 2 drops Docker entirely and uses SQLite (`DB_PATH`). Old containers and `database.txt` records are not imported automatically — deploy fresh instances with `/deploy`. If you want to keep the old files for reference, leave them outside `/opt/titancloud`.

### Upgrading from GP Cloud (v2.1)

The v2.2 rebrand renames the Python package, systemd unit, default directories and iptables chains. Existing GP Cloud installs are not moved automatically: either re-run `sudo bash install.sh` from the new checkout (which installs fresh to `/opt/titancloud`), or move the app, `.env`, database and backups from `/opt/gpcloud`, `/var/lib/gpcloud` and `/var/backups/gpcloud` to the new `titancloud` paths, update `DB_PATH`/`BACKUP_DIR`, and run `/reconcile` so firewall rules are rebuilt on the `TITANCLOUD-*` chains. Disable and remove the old `gpcloud.service` unit afterwards.

---

## 📄 License

MIT — see [LICENSE](LICENSE). Original project by [gpteamofficial](https://github.com/gpteamofficial/vps-deploy-bot).
