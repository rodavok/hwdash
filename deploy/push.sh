#!/usr/bin/env bash
# Install hwdash on another machine over SSH, from this folder.
#
#   ./deploy/push.sh root@SERVER_IP server --token SECRET
#   ./deploy/push.sh root@SERVER_IP agent http://localhost:8787 --token SECRET --proxmox
#   ./deploy/push.sh you@OTHER_PC agent http://SERVER_IP:8787 --token SECRET
#
# Everything after the host is passed to install-linux.sh. Uses sudo on the far side
# unless you log in as root (it may prompt for your sudo password).
set -euo pipefail
[ $# -ge 2 ] || { sed -n '2,9p' "$0"; exit 1; }
HOST="$1"; shift
SRC="$(cd "$(dirname "$0")/.." && pwd)"
ARGS="$(printf '%q ' "$@")"

echo "→ copying to $HOST"
tar -C "$SRC" --exclude=__pycache__ -czf - agent server deploy |
  ssh "$HOST" 'rm -rf /tmp/hwdash-src && mkdir -p /tmp/hwdash-src && tar -C /tmp/hwdash-src -xzf -'

echo "→ installing on $HOST"
ssh -t "$HOST" "cd /tmp/hwdash-src && if [ \"\$(id -u)\" = 0 ]; then ./deploy/install-linux.sh $ARGS; else sudo ./deploy/install-linux.sh $ARGS; fi; rc=\$?; rm -rf /tmp/hwdash-src; exit \$rc"
