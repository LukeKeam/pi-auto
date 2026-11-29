#!/usr/bin/env bash
# HTTPS for the pi-auto dashboard.
#
# A service worker — and therefore "Add to home screen" — only works on a
# secure origin. These modes put a certificate in place:
#
#   sudo ./setup_https.sh --local-ca
#       A local certificate authority plus a leaf signed by it. The leaf is
#       valid for the Pi's hostname and every LAN IP. Android will not trust a
#       self-signed leaf, but it *will* trust an installed CA, so this is the
#       mode that makes the PWA installable on a phone. Install ca.crt once on
#       the phone (Settings > Security > Encryption & credentials > Install a
#       certificate > CA certificate).
#
#   sudo ./setup_https.sh --selfsigned
#       One self-signed leaf. Fine for curl -k and desktop "accept the warning",
#       but Android refuses it for a PWA.
#
#   sudo ./setup_https.sh --domain app.fleet-track.org --plugin cloudflare
#       Real Let's Encrypt certificate via a DNS-01 challenge. Needs certbot and
#       the matching DNS plugin credentials. No phone setup at all.
#
# Certificates land in /etc/pi-auto/tls/ and the dashboard picks them up on
# restart (find_certs() in server.py).
set -euo pipefail

TLS_DIR=/etc/pi-auto/tls
STATIC_DIR=/opt/pi-auto/dashboard/static
CERT="$TLS_DIR/fullchain.pem"
KEY="$TLS_DIR/privkey.pem"
CA_CERT="$TLS_DIR/ca.crt"
CA_KEY="$TLS_DIR/ca.key"
SERVICE=pi-auto-dashboard

MODE=local-ca
DOMAIN=""
PLUGIN=""
DAYS=825
CA_DAYS=3650

say() { printf '\n==> %s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --local-ca)   MODE=local-ca; shift ;;
    --selfsigned) MODE=selfsigned; shift ;;
    --domain)     MODE=domain; DOMAIN="${2:-}"; shift 2 ;;
    --plugin)     PLUGIN="${2:-}"; shift 2 ;;
    --days)       DAYS="${2:-}"; shift 2 ;;
    -h|--help)    sed -n '2,32p' "$0"; exit 0 ;;
    *)            die "unknown argument: $1" ;;
  esac
done

[ "$(id -u)" -eq 0 ] || die "run with sudo"

# The dashboard runs as an unprivileged user. Anything written here as root must
# be readable by it, or find_certs() cannot stat the pair and the server quietly
# falls back to plain HTTP.
SERVICE_USER=$(systemctl show -p User --value "$SERVICE" 2>/dev/null || true)
[ -n "$SERVICE_USER" ] || SERVICE_USER=pi
[ "$SERVICE_USER" = "root" ] && SERVICE_USER=root

mkdir -p "$TLS_DIR"
chmod 750 "$TLS_DIR"

LAN_IPS=$(hostname -I 2>/dev/null | tr ' ' '\n' | grep -E '^[0-9]+\.' | grep -v '^127\.' || true)
HOSTNAME_SHORT=$(hostname -s 2>/dev/null || hostname)

# Build "IP:1.2.3.4,IP:5.6.7.8" for the SAN extension.
SAN_IP="IP:127.0.0.1"
for ip in $LAN_IPS; do
  SAN_IP="$SAN_IP,IP:$ip"
done

if [ "$MODE" = "domain" ]; then
  [ -n "$DOMAIN" ] || die "--domain needs a name"
  [ -n "$PLUGIN" ] || die "--domain needs --plugin (e.g. cloudflare)"
  command -v certbot >/dev/null || die "certbot is not installed"
  say "requesting a Let's Encrypt certificate for $DOMAIN via DNS-01 ($PLUGIN)"
  certbot certonly --non-interactive --agree-tos --register-unsafely-without-email \
    --dns-"$PLUGIN" -d "$DOMAIN" || die "certbot failed"
  LIVE="/etc/letsencrypt/live/$DOMAIN"
  install -m 644 "$LIVE/fullchain.pem" "$CERT"
  install -m 600 "$LIVE/privkey.pem" "$KEY"
  mkdir -p /etc/letsencrypt/renewal-hooks/deploy
  cat > /etc/letsencrypt/renewal-hooks/deploy/pi-auto-dashboard.sh <<HOOK
#!/bin/sh
install -m 644 "$LIVE/fullchain.pem" "$CERT"
install -m 600 "$LIVE/privkey.pem" "$KEY"
chown $SERVICE_USER:$SERVICE_USER "$CERT" "$KEY"
systemctl restart $SERVICE
HOOK
  chmod +x /etc/letsencrypt/renewal-hooks/deploy/pi-auto-dashboard.sh
  say "Let's Encrypt certificate installed; renewal hook writes it back on every renewal"

elif [ "$MODE" = "selfsigned" ]; then
  say "generating a self-signed leaf (Android will not trust this for a PWA)"
  openssl req -x509 -nodes -newkey rsa:2048 -days "$DAYS" \
    -keyout "$KEY" -out "$CERT" \
    -subj "/CN=${DOMAIN:-app.fleet-track.org}" \
    -addext "subjectAltName=DNS:${DOMAIN:-app.fleet-track.org},DNS:${HOSTNAME_SHORT},DNS:${HOSTNAME_SHORT}.local,${SAN_IP}" \
    >/dev/null 2>&1

else
  # ---------------------------------------------------------------- local CA
  if [ ! -f "$CA_CERT" ] || [ ! -f "$CA_KEY" ]; then
    say "creating the local certificate authority (10 years)"
    openssl req -x509 -nodes -newkey rsa:2048 -days "$CA_DAYS" \
      -keyout "$CA_KEY" -out "$CA_CERT" \
      -subj "/CN=pi-auto local CA/O=pi-auto" \
      -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
      -addext "keyUsage=critical,keyCertSign,cRLSign" \
      -addext "subjectKeyIdentifier=hash" \
      >/dev/null 2>&1
    chmod 600 "$CA_KEY"
  else
    say "reusing the existing local CA at $CA_CERT"
  fi

  say "issuing a leaf for ${DOMAIN:-app.fleet-track.org} + this Pi's addresses"
  TMP=$(mktemp -d)
  trap 'rm -rf "$TMP"' EXIT

  cat > "$TMP/leaf.ext" <<EXT
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=DNS:${DOMAIN:-app.fleet-track.org},DNS:${HOSTNAME_SHORT},DNS:${HOSTNAME_SHORT}.local,${SAN_IP}
EXT

  openssl req -nodes -newkey rsa:2048 -keyout "$TMP/leaf.key" -out "$TMP/leaf.csr" \
    -subj "/CN=${DOMAIN:-app.fleet-track.org}" >/dev/null 2>&1

  openssl x509 -req -in "$TMP/leaf.csr" -CA "$CA_CERT" -CAkey "$CA_KEY" \
    -CAcreateserial -days "$DAYS" -extfile "$TMP/leaf.ext" \
    -out "$TMP/leaf.crt" >/dev/null 2>&1

  install -m 600 "$TMP/leaf.key" "$KEY"
  # fullchain = leaf first, then the CA, so the phone can build the chain.
  cat "$TMP/leaf.crt" "$CA_CERT" > "$CERT"
  chmod 644 "$CERT"

  # Also publish the CA as a static file so it can be fetched over HTTPS once
  # the phone trusts it (and for desktop browsers).
  if [ -d "$STATIC_DIR" ]; then
    install -m 644 "$CA_CERT" "$STATIC_DIR/ca.crt"
  fi
fi

chown "$SERVICE_USER:$SERVICE_USER" "$CERT" "$KEY" 2>/dev/null || true
chmod 644 "$CERT"
chmod 600 "$KEY"

say "restarting $SERVICE"
systemctl restart "$SERVICE"
sleep 2
systemctl is-active "$SERVICE" || die "the dashboard did not come back up - journalctl -u $SERVICE -n 40"

say "verifying TLS"
if curl -fsS -o /dev/null "https://localhost:8443/api/health" 2>/dev/null; then
  echo "  https OK (certificate trusted by this host)"
elif curl -fsSk -o /dev/null "https://localhost:8443/api/health" 2>/dev/null; then
  echo "  https OK with -k (the leaf is not in this host's trust store)"
else
  echo "  https probe failed - check the journal"
fi

IP=$(echo "$LAN_IPS" | head -n1)
cat <<EOF

------------------------------------------------------------------
Open on the phone
  https://${IP:-<pi-ip>}:8443/

Install the CA on the phone (once)
  http://${IP:-<pi-ip>}:8080/          <- start here, it serves the CA
  Settings > Security > Encryption & credentials >
  Install a certificate > CA certificate > pick pi-auto-ca.crt

The dashboard unit must run with --ca-port 8080 for that page to exist.
Check with:  systemctl cat $SERVICE | grep ca-port
------------------------------------------------------------------
EOF
