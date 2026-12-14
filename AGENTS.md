# hwdash

Live hardware stats from every Linux machine on the home network, on one dashboard.

## Before you start

1. Read `AGENTS.local.md` if it exists. It isn't committed: it holds this machine's
   paths, such as where the project note and real-hardware samples are.
2. Read `git log` for the current state.

## Rules

- Work on a branch, not `main`.
- End every work session with a commit whose message says what was done and what's next.
- Deploys happen from a machine on the home LAN, never from a remote dev box.
- Real-hardware samples (`hwreport.py --once --proxmox` output and so on) are the source of truth for parser changes; `AGENTS.local.md` says where they arrive.
- The reporter uses no AI and no outside services. Its only dependency is `psutil`; the server uses the standard library only.
- Deploy style: one unprivileged Debian LXC per app, a git clone at `/opt/hwdash`, `deploy/install.sh` run in place, a nologin `hwdash` user, updates with `runuser -u hwdash -- git pull`. The user works from the Proxmox console, not SSH.
- Commands meant to be copied and pasted contain no `<placeholder>` text.

## Layout

- `reporter/hwreport.py`: the reporter, one per machine (`--proxmox` on the Proxmox host).
- `server/hwdash_server.py` and `server/static/index.html`: the server and dashboard.
- `server/static/bridge.html`: the Bridge view at `/bridge`, a stylized retro-futuristic display of
  the same `/api/hosts` data. Every gauge, digit and rotor must come from a real reported field;
  missing values read as "no signal", never as zero. Text there gives readings, scales and alerts
  only: nothing that restates what a visual already shows (the bottom ticker is the one deliberate
  exception; the user chose to keep it). No decorative foreign-language text: CJK
  appears only as the own name of a maker actually from China, Taiwan, Korea or Japan (`MAKERS`).
  It must work on any reporter: test with fixtures that have no GPU, no battery, no clock or no
  topology, not just this laptop.
- `deploy/`: `install.sh`, systemd units, `hwdash.env.example`.
- `docs/reporter-setup.md`: the reporter setup guide.

Check a reporter without sending anything: `python3 reporter/hwreport.py --once`.
