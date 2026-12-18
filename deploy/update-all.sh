#!/usr/bin/env bash
# Run on YOUR laptop: updates every hwdash machine over SSH. Nothing is pushed from the dashboard.
#
#   deploy/update-all.sh            # all machines in the list
#   deploy/update-all.sh pve        # only lines containing "pve"
# A target of `local` means this very machine (no SSH).
#
# The list is ~/.config/hwdash/hosts (or $HWDASH_HOSTS), one machine per line, see deploy/hosts.example.
# On each machine it pulls /opt/hwdash, re-runs install.sh only if a file under deploy/ changed, and
# restarts the service only if something new arrived. Safe to run any time.
set -uo pipefail
LIST="${HWDASH_HOSTS:-$HOME/.config/hwdash/hosts}"
[ -f "$LIST" ] || { echo "No list at $LIST. Copy deploy/hosts.example there and edit it." >&2; exit 1; }
FILTER="${1:-}"

# Runs as root on the machine (or inside the container). @ROLE@ and @FLAGS@ are filled in below.
read -r -d '' REMOTE <<'EOS'
set -eu
A="${HWDASH_APP:-/opt/hwdash}"
if [ "$(id -u)" = 0 ]; then g() { runuser -u hwdash -- git -C "$A" "$@"; }; else g() { git -C "$A" "$@"; }; fi
before=$(g rev-parse --short HEAD)
g pull --ff-only -q
after=$(g rev-parse --short HEAD)
if [ "$before" = "$after" ]; then echo "already up to date ($after)"; exit 0; fi
echo "updated $before -> $after"
if g diff --name-only "$before" "$after" | grep -q '^deploy/'; then
  echo "deploy/ changed: running install.sh"
  [ -n "${HWDASH_DRYRUN:-}" ] || "$A/deploy/install.sh" @ROLE@ @FLAGS@
fi
[ -n "${HWDASH_DRYRUN:-}" ] || systemctl restart hwdash-@ROLE@
echo "restarted hwdash-@ROLE@"
EOS

ok=(); bad=()
while read -r target role rest <&3; do
  case "$target" in ''|\#*) continue ;; esac
  [ -z "$FILTER" ] || [[ "$target $role $rest" == *"$FILTER"* ]] || continue
  flags=""; ct=""
  for w in $rest; do
    case "$w" in ct=*) ct="${w#ct=}" ;; --proxmox) flags="--proxmox" ;; \#*) break ;; esac
  done
  case "$role" in server|reporter) ;; *) echo "skipping '$target': role must be server or reporter" >&2; continue ;; esac
  script="${REMOTE//@ROLE@/$role}"; script="${script//@FLAGS@/$flags}"
  cmd="bash -c $(printf %q "$script")"
  [ -z "$ct" ] || cmd="pct exec $ct -- $cmd"            # a container on a Proxmox host
  [[ "$target" == root@* || ( "$target" == local && "$(id -u)" = 0 ) ]] || cmd="sudo $cmd"   # asks for the password on that machine
  label="$target $role${ct:+ (container $ct)}${flags:+ $flags}"
  echo "=== $label"
  if [ "$target" = local ]; then run=(bash -c "$cmd"); else run=(ssh -t "$target" "$cmd"); fi
  if "${run[@]}"; then ok+=("$label"); else bad+=("$label"); fi
done 3< "$LIST"   # the list is on fd 3 so ssh/sudo can use the terminal on stdin

echo; echo "Done: ${#ok[@]} ok, ${#bad[@]} failed"
for b in "${bad[@]}"; do echo "  FAILED: $b"; done
[ ${#bad[@]} -eq 0 ]
