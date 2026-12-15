# hwdash: live hardware stats for every computer on your network

```
 [desktop reporter] ─┐
 [laptop reporter]  ─┼─ POST every 2s ─▶ [server in the hwdash LXC] ◀── browser: http://hwdash.local
 [Proxmox reporter] ─┘   (the Proxmox host runs a reporter too, with --proxmox)
```

* **reporter/hwreport.py** runs on each computer. It reports:
  - CPU usage, per-thread load and clock speed, which threads share a core, and the load average
  - RAM and swap
  - every temperature sensor, fan RPM and fan duty %
  - free space per drive (ZFS per pool, with pool health)
  - disk and network throughput
  - GPU load, temperature, clock, power and memory (VRAM; on AMD also the system RAM the GPU has mapped, GTT)
  - battery charge, which way power is flowing and how fast, capacity against design, and cycle count

  Its only dependency is `psutil`.
* **server/hwdash_server.py** uses the Python standard library only and keeps no data on disk. It holds about 6 minutes of history per machine in memory and serves the dashboard.
* **Proxmox mode** (`--proxmox`, on the Proxmox host only) also lists every VM and container with its status, CPU and memory, plus each Proxmox storage. That includes `local-lvm`, which isn't a mounted filesystem, so it wouldn't show up otherwise.

A machine that stops reporting turns grey ("Offline · 3m ago") after about 10 seconds. It disappears after 24 hours, or right away with **Remove**.

## Layout

```
reporter/hwreport.py      the reporter (one file)
server/hwdash_server.py   the server (one file)
server/static/index.html  the dashboard page
server/static/bridge.html the Bridge view: a stylized display of the same data, at /bridge
deploy/                   install.sh, systemd units, hwdash.env.example,
                          hwdash-reporter-proxmox.conf (root drop-in for --proxmox)
```

Everything runs straight from a git checkout at `/opt/hwdash`, owned by an `hwdash` user.

## Deploy the server to a Proxmox LXC

### 1. Create the container (Proxmox host shell)

In the Proxmox GUI, the host's **Shell**, or the console. Adjust the container ID, storage, bridge and addresses to taste:

```bash
# Grab a Debian template if you don't have one
pveam update && pveam available --section system | grep debian
pveam download local <debian-template-name>

# Create an unprivileged container (1 core / 256 MB / 2 GB disk is plenty)
pct create <CTID> local:vztmpl/<debian-template-name> \
  --hostname hwdash \
  --cores 1 --memory 256 --swap 256 \
  --rootfs local-lvm:2 \
  --net0 name=eth0,bridge=vmbr0,ip=<CONTAINER_IP>/24,gw=<GATEWAY_IP> \
  --unprivileged 1 --features nesting=1 --onboot 1

pct start <CTID>
pct enter <CTID>
```

Give it a fixed address, either as above or with a DHCP reservation on the router, because the reporters need to find it. You can also create the container in the GUI (**Create CT**) with the same settings.

### 2. Get the code and run the installer (inside the container, as root)

```bash
apt-get update && apt-get install -y git
git clone https://github.com/<you>/hwdash /opt/hwdash
/opt/hwdash/deploy/install.sh server
```

### 3. Optional: set a shared secret

```bash
openssl rand -hex 16
nano /etc/hwdash/hwdash.env
```

Put the random string after `HWDASH_TOKEN=` and uncomment it. Reporters without the same token are then rejected. The dashboard itself stays readable by anyone on your LAN, so don't port-forward it.

### 4. Start it

```bash
systemctl enable --now hwdash-server
systemctl status hwdash-server --no-pager
```

Open **http://hwdash.local**, or `http://<CONTAINER_IP>`. mDNS comes from `avahi-daemon`, which the installer sets up with fixes for unprivileged containers. Until the first machine reports, the page says so.

## Install the reporter

**Step-by-step guide: [docs/reporter-setup.md](docs/reporter-setup.md)**

The reporter goes on the **Proxmox host itself** (with `--proxmox`, which runs it as root so it can list your VMs, containers and storage) and on **every other Linux machine**. Never put it inside a container or VM: a guest only sees virtual hardware.

In short, on each machine:

```bash
sudo git clone https://github.com/<you>/hwdash /opt/hwdash
sudo /opt/hwdash/deploy/install.sh reporter            # Proxmox host: add --proxmox, drop sudo
sudo sed -i 's|^#\?HWDASH_SERVER=.*|HWDASH_SERVER=http://hwdash.local|' /etc/hwdash/hwdash.env
sudo systemctl enable --now hwdash-reporter
```

Use the container's IP instead of `hwdash.local` on machines that can't resolve `.local` names, including a stock Proxmox host. The guide covers checking the output first, the shared secret, updating, troubleshooting and removal.

## Logging in and running commands

There are two users:

- **root** is the account you log in as: the Proxmox console, `pct enter <CTID>` for the container, or `sudo -i` on a desktop.
- **hwdash** owns `/opt/hwdash` and runs the service. Proxmox mode is the exception: there the reporter runs as root. `hwdash` has no password and a `nologin` shell on purpose.

Run anything that touches `/opt/hwdash` as hwdash with `runuser -u hwdash -- <command>`. Running git as plain root leaves root-owned files and makes git refuse with "detected dubious ownership". Don't add the `safe.directory` exception it suggests; use `runuser` instead.

## Updating

**Update button:** press **Update** in the dashboard (or Bridge) header. The server pulls the latest version from GitHub and restarts itself if its own code changed. For the next 30 seconds every reporter that reports an older version pulls and restarts itself, so no command line is needed. Two limits: a reporter must already be on a version that has this feature (update each one by hand once), and if a file under `deploy/` changed the message says so, and you run `install.sh` on each machine. Offline reporters miss it; press the button again when they're back.

By hand, as root, on each machine (the container for the server, everywhere else for reporters):

```bash
runuser -u hwdash -- git -C /opt/hwdash pull --ff-only
systemctl restart hwdash-server      # in the container
systemctl restart hwdash-reporter       # on reporter machines
```

Only when a file under `deploy/` changed in the update, re-run the installer first. It keeps your `/etc/hwdash/hwdash.env`:

```bash
/opt/hwdash/deploy/install.sh server             # or: reporter [--proxmox]
```


If `git pull` says the branches have diverged, the history on GitHub was rewritten. Check that `runuser -u hwdash -- git -C /opt/hwdash status --short` prints nothing, then:

```bash
runuser -u hwdash -- git -C /opt/hwdash fetch
runuser -u hwdash -- git -C /opt/hwdash reset --hard origin/main
```

If root already ran git in there, hand the files back with `chown -R hwdash:hwdash /opt/hwdash`.

## Configuration

All in `/etc/hwdash/hwdash.env`. See `deploy/hwdash.env.example`.

| Variable | Used by | Purpose |
|---|---|---|
| `HWDASH_TOKEN` | both | shared secret; the server rejects reporters without it |
| `HWDASH_SERVER` | reporter | where to report, e.g. `http://<CONTAINER_IP>` (required) |
| `HWDASH_PROXMOX` | reporter | `1` = also report VMs/containers and storage (set by `--proxmox`) |
| `HWDASH_INTERVAL` | reporter | seconds between reports (default 2) |
| `HWDASH_NAME` | reporter | name on the dashboard (default: hostname) |
| `HWDASH_DEBUG` | reporter | `1` = log collectors that fail |

After editing, `systemctl restart hwdash-server` or `systemctl restart hwdash-reporter`.

## Troubleshooting

To see why a reporter or the server can't connect or crashed:

```bash
journalctl -u hwdash-reporter -n 50 --no-pager
```

```bash
journalctl -u hwdash-server -n 50 --no-pager
```

To see exactly what this machine reports:

```bash
runuser -u hwdash -- python3 /opt/hwdash/reporter/hwreport.py --once
```

* **Reporter says "cannot reach server":** check `HWDASH_SERVER` with `curl http://<CONTAINER_IP>/healthz`.
* **Reporter says "server rejected token (401)":** the reporter's `HWDASH_TOKEN` doesn't match the server's.
* **hwdash.local stops resolving:** run `journalctl -u avahi-daemon -n 50` in the container. "fork() failed" means the process limit shared between containers (the installer removes it); "host name conflict" means it renamed itself to `hwdash-2.local`.
* **A desktop shows no fans:** install `lm-sensors`, run `sensors-detect`, and load the module it suggests (often `nct6775` or `it87`).

## Removing

```bash
systemctl disable --now hwdash-reporter hwdash-server
rm -rf /etc/systemd/system/hwdash-* /etc/hwdash /opt/hwdash
systemctl daemon-reload && userdel -r hwdash
```

For the server, deleting the container does the same.

## Notes

* **Throughput** counts only physical NICs and disks. Bridges, tap/veth, Docker, VPN tunnels, LVM and zvols would otherwise count the same bytes several times.
* **Fan %** only appears where the hardware reports a PWM duty cycle; otherwise you see RPM. ThinkPad `pwm1` is ignored because it doesn't reflect the real speed.
* **GPU power on an AMD APU** (Radeon graphics built into a Ryzen laptop or handheld chip) is the whole processor package, CPU cores included: the kernel's amdgpu sensor (`PPT`) measures the package, not the GPU alone. Both views label it that way. A discrete card's reading is the card's own board power.
* **The Bridge view** draws each reading as what it physically is: a clock signal per hardware thread, a run queue for the load average, memory pools on one scale where they physically sit (RAM on the board, VRAM on the card, swap on disk), and power as 5-joule packets, so more packets per second means more watts. The page's legends give the scales. Hosts on reporter 1.0 still show, with the average clock in every lane. It has three colour schemes (ION, PHOSPHOR, GRAPHITE): the SCHEME button cycles them and the browser remembers the choice, and `/bridge?scheme=phosphor` picks one directly, for a wall display.
* **CPU temp** on the headline tile is the first of these that exists: k10temp Tctl (AMD), coretemp Package (Intel), cpu_thermal (Raspberry Pi), or ThinkPad CPU. Every other sensor is listed below it.
* **Running it by hand:** `python3 server/hwdash_server.py --port 8787` and `python3 reporter/hwreport.py --server http://localhost:8787` work from any checkout; see `--help`.
* **Windows/macOS:** the reporter also runs there with reduced sensors; see the notes at the top of `reporter/hwreport.py`. Deployment here is Linux-only.
