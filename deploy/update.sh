#!/usr/bin/env bash
# Pulls the latest hwdash from GitHub and restarts whatever runs on this machine (server or reporter).
# Run by hwdash-update.timer every hour; you can also run it by hand as root:  /opt/hwdash/deploy/update.sh
# Does nothing when there's nothing new. Re-runs install.sh only if a file under deploy/ changed.
# Braces: bash reads a script as it runs, and the pull below can replace this very file.
{
set -euo pipefail
APP=/opt/hwdash
[ "$(id -u)" = 0 ] || { echo "error: run as root" >&2; exit 1; }
before=$(git -C "$APP" rev-parse HEAD)
runuser -u hwdash -- git -C "$APP" pull --ff-only -q
after=$(git -C "$APP" rev-parse HEAD)
[ "$before" != "$after" ] || exit 0
echo "hwdash: updated $(git -C "$APP" rev-parse --short "$before") -> $(git -C "$APP" rev-parse --short "$after")"

if systemctl cat hwdash-server.service >/dev/null 2>&1; then ROLE=server; else ROLE=reporter; fi
if git -C "$APP" diff --name-only "$before" "$after" | grep -q '^deploy/'; then
  ARGS=""
  [ "$ROLE" = reporter ] && [ -f /etc/systemd/system/hwdash-reporter.service.d/proxmox.conf ] && ARGS="--proxmox"
  # shellcheck disable=SC2086
  "$APP/deploy/install.sh" "$ROLE" $ARGS
fi
systemctl restart "hwdash-$ROLE"
exit 0
}
