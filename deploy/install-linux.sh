#!/usr/bin/env bash
# hwdash installer for Linux (Debian/Ubuntu/Proxmox, Fedora, Arch).
#
#   ./deploy/install-linux.sh server [--token SECRET]
#   ./deploy/install-linux.sh agent  http://SERVER:8787 [--token SECRET] [--proxmox]
#   ./deploy/install-linux.sh uninstall
#
# Run as root (Proxmox) or with sudo. Re-running is safe: it updates files and restarts.
set -euo pipefail
umask 077   # /etc/hwdash.env holds the token

die() { echo "error: $*" >&2; exit 1; }
R="${HWDASH_TEST_ROOT:-}"   # tests only: install under a fake root
[ "$(id -u)" = 0 ] || [ -n "$R" ] || die "run as root (or with sudo)"
command -v systemctl >/dev/null || die "systemd is required"

SRC="$(cd "$(dirname "$0")/.." && pwd)"
ENV=$R/etc/hwdash.env
UNIT_DIR=$R/etc/systemd/system
OPT=$R/opt/hwdash

ROLE="${1:-}"; shift || true
SERVER_URL="" TOKEN="" PROXMOX=0
while [ $# -gt 0 ]; do
  case "$1" in
    --token) TOKEN="${2:?--token needs a value}"; shift 2 ;;
    --proxmox) PROXMOX=1; shift ;;
    http://*|https://*) SERVER_URL="$1"; shift ;;
    *) die "unknown argument: $1" ;;
  esac
done

# set_env KEY VALUE  /  unset_env KEY   (keeps other keys, so server + agent can share the file)
set_env()   { touch "$ENV"; chmod 600 "$ENV"; grep -v "^$1=" "$ENV" > "$ENV.tmp" || true; echo "$1=$2" >> "$ENV.tmp"; mv "$ENV.tmp" "$ENV"; }
unset_env() { [ -f "$ENV" ] || return 0; grep -v "^$1=" "$ENV" > "$ENV.tmp" || true; mv "$ENV.tmp" "$ENV"; chmod 600 "$ENV"; }

pkg_install() {  # pkg_install <debian-name> <fedora-name> <arch-name>
  if command -v apt-get >/dev/null; then
    # On Proxmox without a subscription the enterprise repo makes `apt-get update` fail;
    # the Debian repos still update fine, so don't let that abort the install.
    apt-get install -y "$1" 2>/dev/null || { apt-get update || true; apt-get install -y "$1"; }
  elif command -v dnf >/dev/null; then dnf install -y "$2"
  elif command -v pacman >/dev/null; then pacman -S --noconfirm "$3"
  else die "install $1 manually, then re-run"; fi
}

copy_files() {
  command -v python3 >/dev/null || pkg_install python3 python3 python
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' || die "python 3.8+ required"
  mkdir -p "$OPT"
  rm -rf "$OPT/agent" "$OPT/server"
  cp -r "$SRC/agent" "$SRC/server" "$OPT/"
  chmod -R u=rwX,go=rX "$OPT"
  find "$OPT" -name __pycache__ -prune -exec rm -rf {} +
}

case "$ROLE" in
  server)
    copy_files
    if [ -n "$TOKEN" ]; then set_env HWDASH_TOKEN "$TOKEN"; else touch "$ENV"; chmod 600 "$ENV"; fi
    install -m 644 "$SRC/deploy/hwdash-server.service" "$UNIT_DIR/"
    systemctl daemon-reload
    systemctl enable hwdash-server >/dev/null 2>&1
    systemctl restart hwdash-server
    sleep 1
    systemctl is-active --quiet hwdash-server || { journalctl -u hwdash-server -n 20 --no-pager; die "server failed to start"; }
    IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
    echo "hwdash server running. Dashboard: http://${IP:-<this-ip>}:8787"
    if command -v pve-firewall >/dev/null && pve-firewall status 2>/dev/null | grep -q "enabled/running"; then
      echo "note: the Proxmox firewall is on; allow TCP 8787 (Datacenter → Firewall, or the node's firewall)"
    fi
    ;;

  agent)
    [ -n "$SERVER_URL" ] || die "give the server URL, e.g. http://192.168.1.50:8787"
    copy_files
    python3 -c 'import psutil' 2>/dev/null || pkg_install python3-psutil python3-psutil python-psutil
    set_env HWDASH_SERVER "$SERVER_URL"
    [ -n "$TOKEN" ] && set_env HWDASH_TOKEN "$TOKEN"   # keep an existing token if none given

    install -m 644 "$SRC/deploy/hwdash-agent.service" "$UNIT_DIR/"
    DROPIN="$UNIT_DIR/hwdash-agent.service.d"
    if [ "$PROXMOX" = 1 ]; then
      command -v pvesh >/dev/null || die "--proxmox given but this isn't a Proxmox host (no pvesh)"
      # pvesh only works as root, so the Proxmox mode drops the unprivileged sandbox.
      mkdir -p -m 755 "$DROPIN"
      printf '[Service]\nDynamicUser=no\nUser=root\n' > "$DROPIN/proxmox.conf"
      chmod 644 "$DROPIN/proxmox.conf"
      set_env HWDASH_PROXMOX 1
    else
      rm -f "$DROPIN/proxmox.conf"; rmdir "$DROPIN" 2>/dev/null || true
      unset_env HWDASH_PROXMOX
      command -v pvesh >/dev/null && echo "tip: this is a Proxmox host; add --proxmox to also show VMs, containers and storage"
    fi
    systemctl daemon-reload
    systemctl enable hwdash-agent >/dev/null 2>&1
    systemctl restart hwdash-agent
    sleep 3
    systemctl is-active --quiet hwdash-agent || { journalctl -u hwdash-agent -n 20 --no-pager; die "agent failed to start"; }
    echo "hwdash agent running, reporting to $SERVER_URL. Recent log:"
    journalctl -u hwdash-agent -n 3 --no-pager -o cat || true
    ;;

  uninstall)
    systemctl disable --now hwdash-agent hwdash-server 2>/dev/null || true
    rm -rf "$UNIT_DIR/hwdash-agent.service" "$UNIT_DIR/hwdash-agent.service.d" "$UNIT_DIR/hwdash-server.service" "$OPT" "$ENV"
    systemctl daemon-reload
    echo "hwdash removed"
    ;;

  *) sed -n '2,8p' "$0"; exit 1 ;;
esac
