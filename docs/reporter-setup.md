# Setting up a reporter

The **reporter** (`reporter/hwreport.py`) is a small Python program. Every 2 seconds it reads this machine's sensors from `/proc` and `/sys` and sends the numbers to the hwdash server. It uses no AI and no outside services. Its only dependency is `psutil`, and it talks only to your hwdash server.

**Where it goes:**

- **The Proxmox host itself**, with `--proxmox`, so it also lists your VMs, containers and storage ([section B](#b-the-proxmox-host)).
- **Every other Linux machine** you want on the dashboard ([section A](#a-a-linux-desktop-or-laptop)).
- **Never inside a container or VM.** A guest only sees virtual hardware: no real temperatures, fans or clocks. The host's card lists your guests anyway.

## Before you start

The server must already be running in its container (see the main [README](../README.md#deploy-the-server-to-a-proxmox-lxc)). From the machine you're about to set up, check that it can reach the server:

```bash
curl http://hwdash.local/healthz
```

You should get `{"ok":true,...}`. If you get `Could not resolve host`, this machine can't resolve `.local` names. Use the container's IP everywhere below instead, as in `http://<container-ip>`. The Proxmox host is usually one of these machines.

The commands below use `hwdash.local`. Every placeholder is something you replace **before** pasting. Never type the `<` `>` brackets into a shell.

## A. A Linux desktop or laptop

Run these as your normal user. Each `sudo` asks for your password.

### 1. Get the code into /opt/hwdash

**From GitHub:**

```bash
sudo git clone https://github.com/rodavok/hwdash /opt/hwdash
```

While the repo is private, this asks for a username and password. The username is your GitHub name. The password is a **fine-grained personal access token** with only this repository selected and **Contents: Read-only**, not your GitHub password. Keep the token in your password manager: git doesn't store it, and you'll need it again for updates.

**From a checkout you already have on this machine** (no token needed):

```bash
git clone ~/path/to/hwdash /tmp/hwdash && sudo mv /tmp/hwdash /opt/hwdash
```

```bash
sudo git -C /opt/hwdash remote set-url origin https://github.com/rodavok/hwdash
```

Cloning to `/tmp` as yourself first avoids git's ownership checks, which can refuse when root reads another user's repo.

### 2. Run the installer

```bash
sudo /opt/hwdash/deploy/install.sh reporter
```

This installs `python3-psutil`, creates the `hwdash` user, hands `/opt/hwdash` to it, and installs `hwdash-reporter.service`. It also creates `/etc/hwdash/hwdash.env`, but never overwrites it once it exists. It doesn't start anything.

### 3. Tell it where the server is

```bash
sudo sed -i 's|^#\?HWDASH_SERVER=.*|HWDASH_SERVER=http://hwdash.local|' /etc/hwdash/hwdash.env
```

This works whether the line is still commented out or already set. To use the IP instead, change `hwdash.local` in the command.

If the server has a shared secret (`HWDASH_TOKEN` in the container's `/etc/hwdash/hwdash.env`), give this machine the same value:

```bash
sudo nano /etc/hwdash/hwdash.env
```

Uncomment `HWDASH_TOKEN=` and paste the secret after it. To read the server's value, run `pct exec <CTID> -- grep HWDASH_TOKEN /etc/hwdash/hwdash.env` on the Proxmox host.

### 4. Check what it will report

```bash
sudo runuser -u hwdash -- python3 /opt/hwdash/reporter/hwreport.py --once | head -30
```

You should see JSON with your CPU, temperatures and fans. Empty `temps` or `fans` lists aren't an error. They just mean this hardware doesn't expose those sensors yet; see [Troubleshooting](#troubleshooting).

### 5. Start it

```bash
sudo systemctl enable --now hwdash-reporter
```

```bash
journalctl -u hwdash-reporter -n 5 --no-pager
```

The log should say `reporting as '<this hostname>' to http://hwdash.local/api/report`. The machine appears on the dashboard within a couple of seconds.

## B. The Proxmox host

Same steps, with three differences:

- You're **root** in the Proxmox shell, so leave out `sudo`.
- Add **`--proxmox`** to the installer. This makes the reporter run as root, because `pvesh` only works as root. Leave it out if you'd rather not, and you still get all the hardware stats, just not the guest list and Proxmox storage.
- A stock Proxmox host **can't resolve `hwdash.local`**, so use the container's IP. Check with `getent hosts hwdash.local`.

```bash
apt-get update && apt-get install -y git
```

```bash
git clone https://github.com/rodavok/hwdash /opt/hwdash
```

```bash
/opt/hwdash/deploy/install.sh reporter --proxmox
```

Replace `<container-ip>` in the next command first:

```bash
sed -i 's|^#\?HWDASH_SERVER=.*|HWDASH_SERVER=http://<container-ip>|' /etc/hwdash/hwdash.env
```

Check the output, then start it:

```bash
python3 /opt/hwdash/reporter/hwreport.py --once --proxmox | head -60
```

```bash
systemctl enable --now hwdash-reporter && journalctl -u hwdash-reporter -n 5 --no-pager
```

The `--once` output should end with a `"proxmox"` section listing your VMs, containers and storage. If that section shows an `error`, or the list looks wrong, keep the output: the Proxmox parsing was written against the documented format and hasn't been tested on a real host yet.

## Updating a reporter

```bash
sudo runuser -u hwdash -- git -C /opt/hwdash pull --ff-only
```

```bash
sudo systemctl restart hwdash-reporter
```

On the Proxmox host, drop `sudo`. If a file under `deploy/` changed, re-run the installer before restarting: `sudo /opt/hwdash/deploy/install.sh reporter`, with `--proxmox` on the host. While the repo is private, `pull` asks for your GitHub name and the token again.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Log: `cannot reach server: Name or service not known` | This machine can't resolve `hwdash.local`. Set `HWDASH_SERVER` to the container's IP (step 3). |
| Log: `cannot reach server: Connection refused` | The server isn't running. In the container: `systemctl status hwdash-server`. |
| Log: `server rejected token (401)` | `HWDASH_TOKEN` here doesn't match the server's. |
| Reporter won't start, `journalctl` mentions `hwdash.env` | `/etc/hwdash/hwdash.env` is missing. Re-run the installer. |
| Card shows no fans or few temperatures | `sudo apt install lm-sensors && sudo sensors-detect`, then load the module it suggests (often `nct6775` or `it87`) and restart the reporter. Laptops and mini PCs usually work without this. |
| `fatal: detected dubious ownership` from git | You ran git as root or as yourself in `/opt/hwdash`. Use `runuser -u hwdash -- git ...`. If root already wrote files: `sudo chown -R hwdash:hwdash /opt/hwdash`. |
| Card says "Offline" | The machine is off, asleep, or the reporter stopped: `systemctl status hwdash-reporter`. The card disappears by itself after 24 hours, or right away with **Remove**. |
| Machine shows up under the wrong name | Set `HWDASH_NAME=` in `/etc/hwdash/hwdash.env` and restart. Then **Remove** the old card. |

## Removing a reporter

```bash
sudo systemctl disable --now hwdash-reporter
```

```bash
sudo rm -rf /etc/systemd/system/hwdash-reporter.service /etc/systemd/system/hwdash-reporter.service.d /etc/hwdash /opt/hwdash
```

```bash
sudo systemctl daemon-reload && sudo userdel -r hwdash
```

Then click **Remove** on its card, or wait 24 hours.
