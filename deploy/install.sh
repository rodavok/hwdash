#!/usr/bin/env bash
# One-shot installer, run as root on the machine itself (Proxmox console or `pct enter`).
# Assumes this repo is already cloned to /opt/hwdash (see README).
#
#   deploy/install.sh server                  # inside the hwdash LXC
#   deploy/install.sh reporter [--proxmox]       # on the Proxmox host and every other machine
#
# Safe to re-run. It never overwrites /etc/hwdash/hwdash.env once that exists.
set -euo pipefail

R="${HWDASH_TEST_ROOT:-}"   # tests only: act on a fake root
APP_DIR=$R/opt/hwdash
SVC_USER=hwdash
ENV_DIR=$R/etc/hwdash
ENV_FILE=$ENV_DIR/hwdash.env
UNIT_DIR=$R/etc/systemd/system

die() { echo "error: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || [ -n "$R" ] || die "run as root"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
[ "$HERE" = "$APP_DIR" ] || die "clone the repo to /opt/hwdash first (this copy is in $HERE)"

ROLE="${1:-}"; shift || true
PROXMOX=0
while [ $# -gt 0 ]; do
  case "$1" in
    --proxmox) PROXMOX=1; shift ;;
    *) die "unknown argument: $1" ;;
  esac
done
case "$ROLE" in server|reporter) ;; *) sed -n '2,8p' "$0"; exit 1 ;; esac

echo "==> Installing OS packages"
PKGS="python3 git ca-certificates"
[ "$ROLE" = reporter ] && PKGS="$PKGS python3-psutil"
# avahi-daemon publishes <hostname>.local on the LAN via mDNS, so the dashboard
# is reachable at http://hwdash.local once the container hostname is 'hwdash'.
[ "$ROLE" = server ] && PKGS="$PKGS avahi-daemon"
# On a Proxmox host without a subscription the enterprise repo makes `apt-get update`
# fail; the Debian repos still update, so carry on.
if command -v apt-get >/dev/null; then
  apt-get update || echo "(apt-get update reported errors; continuing)"
  # shellcheck disable=SC2086
  apt-get install -y $PKGS
elif command -v dnf >/dev/null; then
  # Fedora family (Nobara etc.): psutil is python3-psutil, the mDNS daemon is avahi.
  # shellcheck disable=SC2086
  dnf install -y $PKGS
else
  die "no apt-get or dnf found; install these yourself and re-run: $PKGS"
fi

echo "==> Creating service user '$SVC_USER'"
if ! id "$SVC_USER" >/dev/null 2>&1; then
  useradd --create-home --shell /usr/sbin/nologin "$SVC_USER"
fi

echo "==> Ownership"
chown -R "$SVC_USER":"$SVC_USER" "$APP_DIR"

echo "==> systemd unit + env file"
install -m 644 "$APP_DIR/deploy/hwdash-$ROLE.service" "$UNIT_DIR/hwdash-$ROLE.service"
install -m 644 "$APP_DIR/deploy/hwdash-update.service" "$UNIT_DIR/hwdash-update.service"
install -m 644 "$APP_DIR/deploy/hwdash-update.timer" "$UNIT_DIR/hwdash-update.timer"
mkdir -p "$ENV_DIR"
if [ ! -f "$ENV_FILE" ]; then
  install -m 600 "$APP_DIR/deploy/hwdash.env.example" "$ENV_FILE"
  chown "$SVC_USER":"$SVC_USER" "$ENV_FILE"
fi

DROPIN=$UNIT_DIR/hwdash-reporter.service.d
if [ "$ROLE" = reporter ] && [ "$PROXMOX" = 1 ]; then
  command -v pvesh >/dev/null || die "--proxmox given but this isn't a Proxmox host (no pvesh)"
  echo "==> Proxmox mode: the reporter runs as root (pvesh only works as root)"
  mkdir -p "$DROPIN"
  install -m 644 "$APP_DIR/deploy/hwdash-reporter-proxmox.conf" "$DROPIN/proxmox.conf"
  grep -q '^HWDASH_PROXMOX=' "$ENV_FILE" || echo 'HWDASH_PROXMOX=1' >> "$ENV_FILE"
elif [ "$ROLE" = reporter ]; then
  rm -f "$DROPIN/proxmox.conf"; rmdir "$DROPIN" 2>/dev/null || true
  sed -i '/^HWDASH_PROXMOX=/d' "$ENV_FILE"
fi

if [ "$ROLE" = server ]; then
  echo "==> avahi (mDNS) tweaks for an unprivileged LXC"
  # Unprivileged Proxmox containers all map their UIDs onto the same host range,
  # so the 'avahi' user here is the same kernel UID as in every other container
  # running avahi. Avahi's default rlimit-nproc=3 is then shared between them,
  # and whichever starts second can fail to fork. Drop the limit.
  AVAHI_CONF=$R/etc/avahi/avahi-daemon.conf
  sed -i 's/^\s*rlimit-nproc\s*=/#rlimit-nproc=/' "$AVAHI_CONF"
  # Only announce on the container's LAN interface; avoids the self-echo
  # "host name conflict" that renames the box to hwdash-2.local.
  if ! grep -q '^\s*allow-interfaces\s*=' "$AVAHI_CONF"; then
    sed -i '/^\[server\]/a allow-interfaces=eth0' "$AVAHI_CONF"
  fi
  systemctl enable avahi-daemon
  systemctl restart avahi-daemon
fi
systemctl daemon-reload
# Hourly self-update (deploy/update.sh). Turn it off with: systemctl disable --now hwdash-update.timer
[ -n "$R" ] || systemctl enable --now hwdash-update.timer

if [ "$ROLE" = server ]; then
  if [ "$(hostname)" != "hwdash" ]; then
    echo
    echo "!! Container hostname is '$(hostname)', not 'hwdash'. For http://hwdash.local either:"
    echo "   - set the hostname in Proxmox (Options > Hostname) and reboot the container, or"
    echo "   - run:  hostnamectl set-hostname hwdash && systemctl restart avahi-daemon"
  fi
  cat <<MSG

==> Done. Next:
  1. Optional: set a shared secret reporters must send. Edit $ENV_FILE and set
       HWDASH_TOKEN=<some long random string>     (e.g. from: openssl rand -hex 16)
  2. systemctl enable --now hwdash-server
     systemctl status hwdash-server --no-pager
  3. Open http://hwdash.local  (or http://<container-ip>)
MSG
else
  if [ "$PROXMOX" = 1 ]; then CHECK="python3 /opt/hwdash/reporter/hwreport.py --once --proxmox"
  else CHECK="runuser -u $SVC_USER -- python3 /opt/hwdash/reporter/hwreport.py --once"; fi
  cat <<MSG

==> Done. Next:
  1. Edit $ENV_FILE and set
       HWDASH_SERVER=http://<container-ip>      (or http://hwdash.local, see README)
       HWDASH_TOKEN=<same secret as the server, if it has one>
  2. Check what this machine reports:
       $CHECK
  3. systemctl enable --now hwdash-reporter
     systemctl status hwdash-reporter --no-pager
MSG
fi
