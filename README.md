# hwdash: live hardware stats for every computer on your network

```
 [desktop agent] ─┐
 [laptop agent]  ─┼─ POST every 2s ─▶ [server :8787 on the Proxmox host] ◀── browser
 [Proxmox agent] ─┘        (the host also runs an agent, with --proxmox)
```

* **agent/hwagent.py** runs on each computer. It reports:
  - CPU usage, per-thread load and clock speed
  - RAM and swap
  - every temperature sensor, fan RPM and fan duty %
  - free space per drive (ZFS per pool, with pool health)
  - disk and network throughput
  - GPU load, temperature, clock and VRAM
  - battery

  Its only dependency is `psutil`.
* **server/hwdash_server.py** uses the Python standard library only. It keeps about 6 minutes of history per machine and serves the dashboard at `http://<server>:8787`.
* **Proxmox mode** (`--proxmox`, on the host only) also lists every VM and container with its status, CPU and memory, plus each Proxmox storage. That includes `local-lvm`, which isn't a mounted filesystem, so it wouldn't show up otherwise.

## Where things go on Proxmox

| What | Where | Why |
|---|---|---|
| Agent | **on the Proxmox host itself** | Inside a VM or container you only see virtual hardware: no real temperatures, fans or clocks, and RAM is the guest's limit. |
| Server | on the Proxmox host (simplest) **or** in a small Debian LXC | It's one stdlib Python process running as an unprivileged throwaway user. Use an LXC if you keep the hypervisor untouched. |

Don't install the agent inside your VMs or containers. The host's card already lists them.

## Install

Run these from this folder on your PC. `push.sh` copies the files over SSH and runs the installer remotely. Use `root@` for Proxmox, since it has no sudo by default.

**1. Server on the Proxmox host**

```bash
./deploy/push.sh root@SERVER_IP server --token MY_SECRET
```

**2. Agent on the Proxmox host, with VMs and containers**

```bash
./deploy/push.sh root@SERVER_IP agent http://localhost:8787 --token MY_SECRET --proxmox
```

**3. Agent on every other Linux machine**

```bash
./deploy/push.sh you@OTHER_PC agent http://SERVER_IP:8787 --token MY_SECRET
```

**4. This machine**

```bash
sudo ./deploy/install-linux.sh agent http://SERVER_IP:8787 --token MY_SECRET
```

Then open `http://SERVER_IP:8787`.

If you'd rather copy the files yourself, put this folder on the machine and run `./deploy/install-linux.sh ...` there as root, with the same arguments. Re-running updates the files and restarts the service. `install-linux.sh uninstall` removes everything.

### Things worth knowing

* **Token:** it's optional. If you set one, the server refuses agents that don't send it. The dashboard itself is readable by anyone on your LAN, so don't port-forward 8787.
* **Proxmox mode runs the agent as root**, because `pvesh` only works as root. Without `--proxmox` the agent runs as an unprivileged throwaway user (systemd `DynamicUser`), like the server.
* **Proxmox firewall:** it's off by default. If you turned it on, allow TCP 8787 to the host. Desktops using `ufw` need nothing, because agents only make outgoing connections.
* **No subscription:** without one, Proxmox's enterprise apt repo makes `apt update` fail. The installer ignores that, and `python3-psutil` still comes from the Debian repos.
* **Desktop shows no fans:** install `lm-sensors`, run `sensors-detect`, and load the module it suggests (often `nct6775` or `it87`).

## Troubleshooting

```bash
python3 agent/hwagent.py --once
```

```bash
python3 agent/hwagent.py --once --proxmox
```

```bash
journalctl -u hwdash-agent -f
```

```bash
journalctl -u hwdash-server -f
```

```bash
cat /etc/hwdash.env
```

* `--once` prints exactly what this machine reports; run it as root for the `--proxmox` variant.
* `journalctl` shows why an agent or the server can't connect or crashed.
* `/etc/hwdash.env` holds the settings: server URL, token and Proxmox mode.

A machine that stops reporting turns grey ("Offline · 3m ago") after about 10 seconds. It disappears after 24 hours, or right away with **Remove**.

## Agent options

| flag / env | meaning |
|---|---|
| `--server` / `HWDASH_SERVER` | server URL (required) |
| `--token` / `HWDASH_TOKEN` | shared secret |
| `--proxmox` / `HWDASH_PROXMOX=1` | also report Proxmox guests and storage (needs root) |
| `--interval` / `HWDASH_INTERVAL` | seconds between reports (default 2) |
| `--name` / `HWDASH_NAME` | name on the dashboard (default: hostname) |
| `--once` | print one snapshot and exit |
| `HWDASH_DEBUG=1` | log collectors that fail |

## Notes

* **Throughput** counts only physical NICs and disks. Bridges, tap/veth, Docker, VPN tunnels, LVM and zvols would otherwise count the same bytes several times.
* **Fan %** only appears where the hardware reports a PWM duty cycle; otherwise you see RPM. ThinkPad `pwm1` is ignored because it doesn't reflect the real speed.
* **CPU temp** on the headline tile is the first of these that exists: k10temp Tctl (AMD), coretemp Package (Intel), cpu_thermal (Raspberry Pi), or ThinkPad CPU. Every other sensor is listed below it.
* **Windows/macOS:** the agent also runs there with reduced sensors; see the notes at the top of `agent/hwagent.py`. This setup was built for Linux.
