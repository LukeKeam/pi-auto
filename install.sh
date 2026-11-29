#!/usr/bin/env bash
# pi-auto one-line installer.
#
#   curl -fsSL https://raw.githubusercontent.com/LukeKeam/pi-auto/main/install.sh | sudo bash
#
# Asks two questions - a friendly name and the fleet-track token - then does
# everything else: detects the HAT, installs python3-serial, clones the code,
# writes the config and starts a systemd service that survives reboots.
set -euo pipefail

REPO_URL="${PI_AUTO_REPO:-https://github.com/LukeKeam/pi-auto.git}"
BRANCH="${PI_AUTO_BRANCH:-main}"
INSTALL_DIR="${PI_AUTO_DIR:-/opt/pi-auto}"
SERVICE="pi-auto"

say() { printf '\n==> %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run as root:  curl ... | sudo bash"

# ---------------------------------------------------------------- prompts
default_name="$(hostname -s 2>/dev/null || echo pi-auto)"
read -r -p "Friendly name for this vehicle [$default_name]: " vehicle_name
vehicle_name="${vehicle_name:-$default_name}"

read -r -p "fleet-track API token: " token
[ -n "$token" ] || die "a token is required"

# ------------------------------------------------------------ hat detect
model="$(tr -d '\0' < /proc/device-tree/model 2>/dev/null || echo unknown)"
case "$model" in
  *"Pi 4"*|*"Pi 5"*|*"Compute Module 4"*|*"Compute Module 5"*)
      hat="sim7600x"; port="/dev/ttyAMA0" ;;
  *"Zero 2"*)
      hat="sim7080g"; port="/dev/ttyUSB3" ;;
  *"Zero"*)
      hat="sim7080g"; port="/dev/ttyUSB3" ;;
  *)
      hat="sim7080g"; port="/dev/ttyUSB3" ;;
esac
say "board: $model"
say "hat:   $hat  (port $port)"

# ------------------------------------------------------------------ deps
say "installing dependencies"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3-serial git >/dev/null

# ------------------------------------------------------------------ code
say "installing code into $INSTALL_DIR"
if [ -d "$INSTALL_DIR/.git" ]; then
    git -C "$INSTALL_DIR" fetch --quiet origin "$BRANCH"
    git -C "$INSTALL_DIR" reset --hard --quiet "origin/$BRANCH"
else
    rm -rf "$INSTALL_DIR"
    git clone --quiet --branch "$BRANCH" --depth 1 "$REPO_URL" "$INSTALL_DIR"
fi

# The service runs as its own unprivileged user (see the unit below).
id -u pi-auto >/dev/null 2>&1 || \
    useradd --system --home-dir "$INSTALL_DIR" --shell /usr/sbin/nologin pi-auto
usermod -aG dialout pi-auto 2>/dev/null || true
chown -R pi-auto:pi-auto "$INSTALL_DIR"

# ---------------------------------------------------------------- config
say "writing config"
cat > "$INSTALL_DIR/config.json" <<EOF
{
  "hat": "$hat",
  "vehicle_name": "$vehicle_name",
  "token": "$token",
  "url": "https://api.fleet-track.org/gps/",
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

# --------------------------------------------------------------- service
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

say "installed. service status:"
systemctl --no-pager --lines=0 status "$SERVICE" || true

say "watch it with:  journalctl -u $SERVICE -f"
