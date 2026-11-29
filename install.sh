#!/usr/bin/env bash
# pi-auto one-line installer.
#
#   curl -fsSL https://raw.githubusercontent.com/LukeKeam/pi-auto/main/install.sh | sudo bash
#
# Onboarding is pairing-first: the dashboard shows a 6-digit code, the
# installer redeems it and stores the returned token in a 0600 config file.
# The token never appears on the command line or in shell history, and is
# never echoed. Re-running the script upgrades in place (git fetch + reset);
# the SQLite buffer survives an upgrade but not a fresh clone.
set -euo pipefail

REPO_URL="${PI_AUTO_REPO:-https://github.com/LukeKeam/pi-auto.git}"
BRANCH="${PI_AUTO_BRANCH:-main}"
INSTALL_DIR="${PI_AUTO_DIR:-/opt/pi-auto}"
SERVICE="pi-auto"
DEFAULT_SERVER="https://api.fleet-track.org/gps/"

DRY=0
UNINSTALL=0
NAME=""
PAIR_CODE=""
TOKEN=""
SERVER="$DEFAULT_SERVER"
HAT_OVERRIDE=""

say() { printf '\n==> %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
usage() {
    cat <<'USAGE'
Flags:
  --name NAME      friendly vehicle name (default: hostname)
  --pair CODE      6-digit pairing code from the dashboard (recommended)
  --token TOKEN    raw fleet-track token (legacy; never echoed)
  --server URL     upload endpoint (default https://api.fleet-track.org/gps/)
  --hat NAME       sim7600x | sim7080g  (override auto-detection)
  --dry-run        print every step, change nothing
  --uninstall      stop and remove everything the installer created
  -h | --help      show this help
USAGE
}

while [ $# -gt 0 ]; do
    case "$1" in
        --name=*)      NAME="${1#*=}" ;;
        --pair=*)      PAIR_CODE="${1#*=}" ;;
        --token=*)     TOKEN="${1#*=}" ;;
        --server=*)    SERVER="${1#*=}" ;;
        --hat=*)       HAT_OVERRIDE="${1#*=}" ;;
        --dry-run)     DRY=1 ;;
        --uninstall)   UNINSTALL=1 ;;
        -h|--help)     usage; exit 0 ;;
        *)             die "unknown flag: $1 (see --help)" ;;
    esac
    shift
done

[ "$(id -u)" -eq 0 ] || die "run as root:  curl ... | sudo bash"

# --------------------------------------------------------------- uninstall
if [ "$UNINSTALL" -eq 1 ]; then
    say "uninstalling $SERVICE"
    if [ "$DRY" -eq 1 ]; then
        echo "[dry-run] would stop+disable $SERVICE, remove the unit file,"
        echo "[dry-run]          $INSTALL_DIR (including data.db) and the pi-auto user"
        exit 0
    fi
    # Leave nothing: service, units, code, config, buffer, user.
    systemctl disable --now "$SERVICE" >/dev/null 2>&1 || true
    systemctl disable --now "${SERVICE}-tls.timer" >/dev/null 2>&1 || true
    rm -f "/etc/systemd/system/${SERVICE}.service" \
          "/etc/systemd/system/${SERVICE}-tls.service" \
          "/etc/systemd/system/${SERVICE}-tls.timer"
    systemctl daemon-reload
    if [ -d "$INSTALL_DIR" ]; then
        echo "note: removing $INSTALL_DIR deletes the buffered-fix database (data.db)"
        rm -rf "$INSTALL_DIR"
    fi
    if id -u pi-auto >/dev/null 2>&1; then
        userdel pi-auto 2>/dev/null || true
    fi
    say "removed. nothing left behind."
    exit 0
fi

# ------------------------------------------------------------- OS checks
# Hard-fail with the fix, not a half-broken install on the wrong OS.
if [ -r /etc/os-release ]; then
    # os-release defines its own NAME ("Debian GNU/Linux") which would
    # clobber the vehicle name parsed from --name, so park it and restore.
    _name_parked="$NAME"
    # shellcheck disable=SC1091  # sourced at runtime on the target Pi
    . /etc/os-release
    NAME="$_name_parked"
    unset _name_parked
    case "${ID:-}" in
        debian|raspbian) : ;;
        *) die "unsupported OS: ${PRETTY_NAME:-unknown}. pi-auto needs Raspberry Pi OS (Debian). See docs/compatibility.md" ;;
    esac
else
    die "/etc/os-release missing — this does not look like a Debian system. See docs/compatibility.md"
fi
command -v systemctl >/dev/null 2>&1 || \
    die "no systemd on PATH — the agent runs as a systemd service. Boot into multi-user target and retry."

# ------------------------------------------------------- pairing or token
if [ -n "$PAIR_CODE" ] && [ -n "$TOKEN" ]; then
    die "use either --pair CODE or --token TOKEN, not both"
fi
if [ -z "$PAIR_CODE" ] && [ -z "$TOKEN" ]; then
    if [ -t 0 ]; then
        echo "Onboarding uses a pairing code from the dashboard (Vehicles -> New device)."
        read -r -p "Pairing code: " PAIR_CODE
    else
        die "no --pair CODE given and stdin is not a terminal. Re-run with --pair=CODE (or --token=... for legacy setups)."
    fi
fi
[ -n "$PAIR_CODE" ] || [ -n "$TOKEN" ] || \
    die "a pairing code or token is required (blank input)"

if [ -z "$NAME" ]; then
    if [ -t 0 ]; then
        read -r -p "Friendly name for this vehicle [$(hostname -s 2>/dev/null || echo pi-auto)]: " NAME
    fi
    NAME="${NAME:-$(hostname -s 2>/dev/null || echo pi-auto)}"
fi

# ------------------------------------------------------------ hat detect
model="$(tr -d '\0' < /proc/device-tree/model 2>/dev/null || echo unknown)"
case "$HAT_OVERRIDE" in
    sim7600x) hat="sim7600x"; port="/dev/ttyAMA0" ;;
    sim7080g) hat="sim7080g"; port="/dev/ttyUSB3" ;;
    "")
        case "$model" in
            *"Pi 4"*|*"Pi 5"*|*"Compute Module 4"*|*"Compute Module 5"*)
                hat="sim7600x"; port="/dev/ttyAMA0" ;;
            *"Zero 2"*|*"Zero"*)
                hat="sim7080g"; port="/dev/ttyUSB3" ;;
            *)
                die "unrecognised board: '$model'. Pass --hat=sim7600x or --hat=sim7080g, and see docs/compatibility.md" ;;
        esac
        ;;
    *) die "--hat must be sim7600x or sim7080g (got '$HAT_OVERRIDE')" ;;
esac
say "board: $model"
say "hat:   $hat  (port $port)"
say "name:  $NAME"
say "server: $SERVER"

# ------------------------------------------------------------------ deps
# Install only what is missing. On EOL distros (e.g. Raspberry Pi OS buster,
# archived since 2024) `apt-get update` fails outright, so an unconditional
# update would kill the install even when both dependencies are already
# present.
if [ "$DRY" -eq 1 ]; then
    say "[dry-run] apt-get install python3-serial git (only if missing)"
else
    need=""
    python3 -c 'import serial' >/dev/null 2>&1 || need="$need python3-serial"
    command -v git >/dev/null 2>&1 || need="$need git"
    if [ -n "$need" ]; then
        say "installing dependencies:$need"
        export DEBIAN_FRONTEND=noninteractive
        apt-get update -qq
        # shellcheck disable=SC2086  # word-splitting $need is intended
        apt-get install -y -qq $need >/dev/null
    else
        say "dependencies already present (pyserial, git) — skipping apt"
    fi
fi

# ------------------------------------------------------------------ code
if [ "$DRY" -eq 1 ]; then
    if [ -d "$INSTALL_DIR/.git" ]; then
        say "[dry-run] git fetch+reset $INSTALL_DIR to origin/$BRANCH (data.db kept)"
    else
        say "[dry-run] git clone $REPO_URL ($BRANCH) into $INSTALL_DIR"
    fi
else
    say "installing code into $INSTALL_DIR"
    if [ -d "$INSTALL_DIR/.git" ]; then
        # Upgrade path: the working tree is ours to reset; data.db and
        # config.json live alongside it and are untouched.
        #
        # Run git as the service user, not root: after a previous install
        # the checkout is pi-auto-owned, and modern git (>= 2.35) refuses
        # to operate on a repo owned by someone else ("dubious ownership"),
        # which would break every in-place upgrade. The pi-auto user is
        # guaranteed to exist here — the upgrade path only exists if an
        # earlier install created it.
        sudo -u pi-auto git -C "$INSTALL_DIR" fetch --quiet origin "$BRANCH"
        sudo -u pi-auto git -C "$INSTALL_DIR" reset --hard --quiet "origin/$BRANCH"
    else
        rm -rf "$INSTALL_DIR"
        git clone --quiet --branch "$BRANCH" --depth 1 "$REPO_URL" "$INSTALL_DIR"
    fi
fi

# The service runs as its own unprivileged user (see the unit below).
if [ "$DRY" -eq 1 ]; then
    say "[dry-run] ensure system user pi-auto; chown $INSTALL_DIR"
else
    id -u pi-auto >/dev/null 2>&1 || \
        useradd --system --home-dir "$INSTALL_DIR" --shell /usr/sbin/nologin pi-auto
    usermod -aG dialout pi-auto 2>/dev/null || true
    chown -R pi-auto:pi-auto "$INSTALL_DIR"
fi

# ---------------------------------------------------------------- config
if [ "$DRY" -eq 1 ]; then
    say "[dry-run] write $INSTALL_DIR/config.json (0600, token redacted)"
else
    say "writing config"
    cat > "$INSTALL_DIR/config.json" <<EOF
{
  "hat": "$hat",
  "vehicle_name": "$NAME",
  "token": "$TOKEN",
  "url": "$SERVER",
  "db": "$INSTALL_DIR/data.db",
  "upload_interval": 60,
  "hat_config": {
    "port": "$port",
    "baud": 115200,
    "poll_interval": 5.0
  }
}
EOF
    chmod 600 "$INSTALL_DIR/config.json"
    # The chown -R above ran before the config existed; the file is written
    # as root here, so hand it to the service user explicitly or run.py
    # dies with PermissionError on every restart.
    chown pi-auto:pi-auto "$INSTALL_DIR/config.json"
fi

# --------------------------------------------------------------- service
if [ "$DRY" -eq 1 ]; then
    say "[dry-run] write /etc/systemd/system/${SERVICE}.service; daemon-reload; enable+restart"
else
    say "installing systemd service"
    cat > "/etc/systemd/system/${SERVICE}.service" <<EOF
[Unit]
Description=pi-auto vehicle telematics
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=pi-auto
Group=pi-auto
WorkingDirectory=$INSTALL_DIR
ExecStart=/usr/bin/python3 $INSTALL_DIR/run.py --config $INSTALL_DIR/config.json
Restart=always
RestartSec=10
# Hardening: the agent only needs its own directory (db + config), the HAT's
# serial port, and outbound network. Everything else is locked away.
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=$INSTALL_DIR
RestrictSUIDSGID=true
RestrictRealtime=true
RestrictNamespaces=true
LockPersonality=true
MemoryDenyWriteExecute=true
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
SystemCallArchitectures=native

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable "$SERVICE" >/dev/null 2>&1 || true
    systemctl restart "$SERVICE"
fi

# ------------------------------------------------- TLS renewal timer (Phase 5)
# Daily ACME DNS-01 check: run.py --tls-renew renews the Mode B cert only
# when < 30 days of life remain (no-op otherwise). The cert lives in
# /etc/pi-auto/tls, owned by pi-auto so the hardened service can write it.
if [ "$DRY" -eq 1 ]; then
    say "[dry-run] write ${SERVICE}-tls.service + ${SERVICE}-tls.timer (daily ACME DNS-01 check)"
else
    install -d -o pi-auto -g pi-auto /etc/pi-auto/tls
    cat > "/etc/systemd/system/${SERVICE}-tls.service" <<EOF
[Unit]
Description=pi-auto Mode B TLS certificate renewal (ACME DNS-01)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=pi-auto
Group=pi-auto
WorkingDirectory=$INSTALL_DIR
ExecStart=/usr/bin/python3 $INSTALL_DIR/run.py --tls-renew --config $INSTALL_DIR/config.json
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=$INSTALL_DIR /etc/pi-auto/tls
EOF
    cat > "/etc/systemd/system/${SERVICE}-tls.timer" <<EOF
[Unit]
Description=daily pi-auto Mode B TLS certificate check

[Timer]
OnCalendar=daily
RandomizedDelaySec=3600
Persistent=true

[Install]
WantedBy=timers.target
EOF
    systemctl daemon-reload
    systemctl enable "${SERVICE}-tls.timer" >/dev/null 2>&1 || true
fi

# ---------------------------------------------------------------- pairing
if [ -n "$PAIR_CODE" ]; then
    if [ "$DRY" -eq 1 ]; then
        say "[dry-run] run.py --pair <code> (token stored 0600, never echoed)"
    else
        say "redeeming pairing code"
        if /usr/bin/python3 "$INSTALL_DIR/run.py" --pair "$PAIR_CODE" \
                --config "$INSTALL_DIR/config.json"; then
            systemctl restart "$SERVICE"
        else
            die "pairing failed (bad/expired code or no network). The service is installed; pair later with:  sudo $INSTALL_DIR/run.py --pair CODE --config $INSTALL_DIR/config.json"
        fi
    fi
fi

say "installed. service status:"
[ "$DRY" -eq 1 ] || systemctl --no-pager --lines=0 status "$SERVICE" || true

say "watch it with:  journalctl -u $SERVICE -f"
say "local cluster (Mode B):  http://<this-pi>:8181/  once the PWA is served"
