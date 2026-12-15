#!/usr/bin/env python3
"""hwdash reporter: collects hardware stats and pushes them to the hwdash server.

Run on every computer you want on the dashboard:

    python3 hwreport.py --server http://SERVER_IP:8787 [--token SECRET] [--interval 2]

Needs only `psutil`. Optional extras it picks up automatically:
  * Linux: temps/fans/fan PWM % from /sys/class/hwmon, AMD GPU stats from sysfs
  * NVIDIA: `nvidia-smi` on PATH
  * Windows: LibreHardwareMonitor running with its web server enabled (port 8085)
    for temps, fans and GPU (Windows has no built-in sensor API psutil can read)
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

try:
    import psutil
except ImportError:  # pragma: no cover
    sys.exit("psutil is required: `apt install python3-psutil` or `pip install psutil`")

REPORTER_VERSION = "1.1"
IS_LINUX = sys.platform.startswith("linux")
IS_WINDOWS = sys.platform == "win32"

SKIP_FSTYPES = {
    "squashfs", "tmpfs", "devtmpfs", "overlay", "aufs", "proc", "sysfs", "cgroup",
    "cgroup2", "devpts", "autofs", "fuse.snapfuse", "nsfs", "tracefs", "debugfs",
    "efivarfs", "iso9660", "udf", "ramfs", "fuse.gvfsd-fuse", "fuse.portal",
}


def safe(fn, default=None):
    """Run one collector; a broken sensor must never kill the reporter."""
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001
        if os.environ.get("HWDASH_DEBUG"):
            print(f"[hwreport] {getattr(fn, '__name__', fn)} failed: {exc!r}", file=sys.stderr)
        return default


def read_file(path: str) -> str | None:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def read_num(path: str) -> float | None:
    v = read_file(path)
    try:
        return float(v) if v is not None else None
    except ValueError:
        return None


def sane_temp(v):
    return v is not None and 0.0 < v < 150.0


def sane_limit(v):
    return v if (v is not None and 0.0 < v < 200.0) else None


# --------------------------------------------------------------------- static
def cpu_model() -> str:
    if IS_LINUX:
        txt = read_file("/proc/cpuinfo") or ""
        m = re.search(r"^model name\s*:\s*(.+)$", txt, re.M)
        if m:
            return m.group(1).strip()
    if sys.platform == "darwin":
        try:
            return subprocess.check_output(
                ["sysctl", "-n", "machdep.cpu.brand_string"], text=True, timeout=3
            ).strip()
        except Exception:  # noqa: BLE001
            pass
    if IS_WINDOWS:
        try:
            import winreg  # type: ignore

            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
            )
            return winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
        except Exception:  # noqa: BLE001
            pass
    return platform.processor() or platform.machine()


def os_name() -> str:
    if IS_LINUX:
        txt = read_file("/etc/os-release") or ""
        m = re.search(r'^PRETTY_NAME="?([^"\n]+)"?', txt, re.M)
        if m:
            return m.group(1)
    if sys.platform == "darwin":
        return f"macOS {platform.mac_ver()[0]}"
    return f"{platform.system()} {platform.release()}"


_THREAD_CORE: list | None = None


def thread_core_map(n: int) -> list | None:
    """Index of the physical core each logical CPU belongs to (Linux sysfs topology), so the UI
    can group hyperthread siblings. Topology doesn't change while running; read it once."""
    global _THREAD_CORE
    if _THREAD_CORE is None:
        keys = []
        for i in range(n):
            base = f"/sys/devices/system/cpu/cpu{i}/topology"
            pkg, core = read_file(f"{base}/physical_package_id"), read_file(f"{base}/core_id")
            if pkg is None or core is None:
                _THREAD_CORE = []
                break
            keys.append((int(pkg), int(core)))
        else:
            order = {k: j for j, k in enumerate(sorted(set(keys)))}
            _THREAD_CORE = [order[k] for k in keys]
    return _THREAD_CORE if len(_THREAD_CORE) == n else None


# ------------------------------------------------------------------ dynamic
def collect_cpu() -> dict:
    per_core = psutil.cpu_percent(percpu=True)
    out = {
        "usage_pct": round(sum(per_core) / len(per_core), 1) if per_core else None,
        "per_core_pct": per_core,
        "cores_logical": psutil.cpu_count(),
        "cores_physical": psutil.cpu_count(logical=False),
    }
    freqs = safe(lambda: psutil.cpu_freq(percpu=True), []) or []
    cur = [f.current for f in freqs if f and f.current]
    if cur:
        out["freq_mhz_avg"] = round(sum(cur) / len(cur))
        out["freq_mhz_max_core"] = round(max(cur))
    if len(freqs) == len(per_core) > 1:  # one entry per logical CPU, in the same order as per_core_pct
        out["freq_mhz_per_thread"] = [round(f.current) if f and f.current else None for f in freqs]
    agg = safe(psutil.cpu_freq)
    if agg:
        out.setdefault("freq_mhz_avg", round(agg.current) if agg.current else None)
        if agg.max:
            out["freq_mhz_rated_max"] = round(agg.max)
        if agg.min:
            out["freq_mhz_min"] = round(agg.min)
    if IS_LINUX:
        tc = safe(lambda: thread_core_map(len(per_core)))
        if tc:
            out["thread_core"] = tc
    if hasattr(os, "getloadavg"):
        out["load_avg"] = [round(x, 2) for x in os.getloadavg()]
    return out


def mem_breakdown() -> dict:
    """Where RAM goes, from /proc/meminfo (Linux only; {} elsewhere). Segments add up to total:
    used (programs + kernel, not reclaimable), cache (file data), shared (tmpfs/shm), buffers,
    slab_reclaimable (kernel dentry/inode caches) and free. Everything except `used` and
    `shared` is given back when programs need memory."""
    info = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, _, v = line.partition(":")
            info[k] = int(v.split()[0]) * 1024
    need = ("MemTotal", "MemFree", "Buffers", "Cached", "Shmem", "SReclaimable")
    if not all(k in info for k in need):
        return {}
    total, free, buf = info["MemTotal"], info["MemFree"], info["Buffers"]
    cached, shmem, srec = info["Cached"], info["Shmem"], info["SReclaimable"]
    return {
        "used": max(0, total - free - buf - cached - srec),
        "cache": max(0, cached - shmem),
        "shared": shmem,
        "buffers": buf,
        "slab_reclaimable": srec,
        "free": free,
        "dirty": info.get("Dirty", 0),
    }


def collect_mem() -> dict:
    vm = psutil.virtual_memory()
    sw = psutil.swap_memory()
    return {
        "breakdown": safe(mem_breakdown, {}),
        "total": vm.total,
        "used": vm.total - vm.available,
        "available": vm.available,
        "pct": vm.percent,
        "swap_total": sw.total,
        "swap_used": sw.used,
        "swap_pct": sw.percent,
    }


def _zpool_list() -> list:
    """One entry per ZFS pool. Datasets all share the pool's free space, so listing
    each mounted dataset would repeat the same pool several times."""
    if not shutil.which("zpool"):
        return []
    out = subprocess.check_output(["zpool", "list", "-Hp", "-o", "name,size,alloc,free,health"],
                                  text=True, timeout=10, stderr=subprocess.DEVNULL)
    pools = []
    for line in out.strip().splitlines():
        name, size, alloc, free, health = line.split("\t")
        size, alloc, free = int(size), int(alloc), int(free)
        pools.append({"mount": f"zfs: {name}", "device": name, "fstype": "zfs", "health": health,
                      "total": size, "used": alloc, "free": free,
                      "pct": round(alloc / size * 100, 1) if size else 0})
    return pools


class Background:
    """Run a slow or possibly-hanging collector off the report loop; keep its last result."""

    def __init__(self, fn, every: float):
        self.fn, self.every, self.value = fn, every, None
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            self.value = safe(self.fn)
            time.sleep(self.every)


_zpools = None


def collect_zpools() -> list:
    """Pool sizes change slowly and `zpool` can hang on a sick pool, so poll every 30s."""
    global _zpools
    if _zpools is None:
        _zpools = Background(_zpool_list, 30)
        for _ in range(20):  # first call: wait briefly for a result
            if _zpools.value is not None:
                break
            time.sleep(0.1)
    return _zpools.value or []


def collect_disks() -> list:
    seen, disks, has_zfs = set(), [], False
    for p in psutil.disk_partitions(all=False):
        fstype = p.fstype.lower()
        if fstype == "zfs":
            has_zfs = True
            continue  # reported per pool below
        if fstype in SKIP_FSTYPES or not fstype:
            continue
        if "cdrom" in p.opts or p.mountpoint.startswith(("/snap", "/var/lib/docker", "/run", "/boot")):
            continue
        if p.device in seen:  # btrfs subvolumes, bind mounts
            continue
        seen.add(p.device)
        u = safe(lambda: psutil.disk_usage(p.mountpoint))
        if not u or u.total < 256 * 1024 * 1024:  # ignore tiny boot/efi partitions
            continue
        disks.append({
            "mount": p.mountpoint, "device": p.device, "fstype": p.fstype,
            "total": u.total, "used": u.used, "free": u.free, "pct": u.percent,
        })
    if has_zfs or shutil.which("zpool"):
        disks += safe(collect_zpools, []) or []
    return disks


def collect_linux_hwmon():
    """Temps + fans (with PWM %) straight from sysfs; labels made unique."""
    temps, fans = [], []
    for hw in sorted(glob.glob("/sys/class/hwmon/hwmon*"), key=lambda s: int(re.sub(r"\D", "", s) or 0)):
        chip = read_file(f"{hw}/name") or os.path.basename(hw)
        if chip == "amdgpu" or chip == "nouveau":
            chip_disp = "GPU"
        else:
            chip_disp = chip
        for inp in sorted(glob.glob(f"{hw}/temp*_input")):
            n = re.search(r"temp(\d+)_input", inp).group(1)
            v = read_num(inp)
            if v is None:
                continue
            v /= 1000.0
            if not sane_temp(v):
                continue
            label = read_file(f"{hw}/temp{n}_label") or f"#{n}"
            hi = read_num(f"{hw}/temp{n}_max")
            cr = read_num(f"{hw}/temp{n}_crit")
            temps.append({
                "chip": chip_disp, "label": label, "c": round(v, 1),
                "high": sane_limit(hi / 1000 if hi else None),
                "crit": sane_limit(cr / 1000 if cr else None),
            })
        for inp in sorted(glob.glob(f"{hw}/fan*_input")):
            n = re.search(r"fan(\d+)_input", inp).group(1)
            rpm = read_num(inp)
            pwm = read_num(f"{hw}/pwm{n}")
            pct = round(pwm / 255 * 100) if pwm is not None and 0 <= pwm <= 255 else None
            if chip == "thinkpad":
                pct = None  # thinkpad_acpi pwm1 doesn't reflect real duty in auto mode
            if rpm is None and pct is None:
                continue
            if chip == "acpi_fan" and not rpm:
                continue  # ACPI stub that reports 0 on most laptops
            fans.append({
                "chip": chip_disp, "label": read_file(f"{hw}/fan{n}_label") or f"Fan {n}",
                "rpm": int(rpm) if rpm is not None else None, "pct": pct,
            })
    return temps, fans


def collect_psutil_sensors():
    temps, fans = [], []
    for chip, entries in (safe(psutil.sensors_temperatures, {}) or {}).items():
        for i, s in enumerate(entries, 1):
            if sane_temp(s.current):
                temps.append({"chip": chip, "label": s.label or f"#{i}", "c": round(s.current, 1),
                              "high": sane_limit(s.high), "crit": sane_limit(s.critical)})
    for chip, entries in (safe(psutil.sensors_fans, {}) or {}).items():
        for i, s in enumerate(entries, 1):
            fans.append({"chip": chip, "label": s.label or f"Fan {i}", "rpm": s.current, "pct": None})
    return temps, fans


def collect_lhm(url="http://127.0.0.1:8085/data.json") -> dict:
    """Windows: read LibreHardwareMonitor's web-server JSON tree."""
    with urllib.request.urlopen(url, timeout=1.5) as r:
        return parse_lhm(json.load(r))


def parse_lhm(root: dict) -> dict:
    """Tree is Sensor > Computer > Hardware [> Sub-hardware] > Group > sensor.
    The hardware name is always the node right above the group."""
    temps, fans, gpus, cpu_clocks = [], [], {}, []
    cpu_temp = None

    def num(s):
        """Locale-tolerant: '1,234 RPM', '1.234,5 MHz', '45,5 °C', '4,950.3 MHz'."""
        m = re.search(r"-?\d[\d.,\u00a0 ]*", s or "")
        if not m:
            return None
        tok = re.sub(r"[\u00a0 ]", "", m.group(0)).rstrip(".,")
        if "," in tok and "." in tok:  # last separator is the decimal one
            dec = "," if tok.rfind(",") > tok.rfind(".") else "."
            tok = tok.replace("." if dec == "," else ",", "").replace(dec, ".")
        elif tok.count(",") + tok.count(".") >= 1:
            sep = "," if "," in tok else "."
            parts = tok.lstrip("-").split(sep)
            if len(parts) > 2 or (len(parts[-1]) == 3 and parts[0] not in ("0", "")):
                tok = tok.replace(sep, "")  # thousands grouping
            else:
                tok = tok.replace(",", ".")
        try:
            return float(tok)
        except ValueError:
            return None

    def walk(node, path):
        nonlocal cpu_temp
        text = node.get("Text", "")
        kids = node.get("Children") or []
        val = str(node.get("Value", ""))
        if kids:
            for k in kids:
                walk(k, path + [text])
            return
        if len(path) < 3 or not val:
            return
        hw, group, t = path[-2], path[-1], text.lower()
        v = num(val)
        if v is None:
            return
        is_gpu = bool(re.search(r"gpu|nvidia|geforce|radeon|graphics|\barc\b", hw, re.I))
        is_cpu = not is_gpu and bool(re.search(r"intel|amd|ryzen|epyc|xeon|core|athlon|cpu", hw, re.I))

        if group == "Temperatures" and sane_temp(v):
            temps.append({"chip": hw, "label": text, "c": round(v, 1), "high": None, "crit": None})
            if is_cpu and cpu_temp is None and ("tctl" in t or "package" in t or "tdie" in t):
                cpu_temp = round(v, 1)
        elif group == "Fans":
            fans.append({"chip": hw, "label": text, "rpm": int(v), "pct": None})
        elif group == "Controls":
            match = next((f for f in fans if f["chip"] == hw and f["label"] == text), None) \
                or next((f for f in fans if f["chip"] == hw and f["pct"] is None), None)
            if match:
                match["pct"] = round(v)
            else:
                fans.append({"chip": hw, "label": text, "rpm": None, "pct": round(v)})
        elif group == "Clocks" and is_cpu and re.search(r"core #\d+", t):
            cpu_clocks.append(v)

        if is_gpu:
            g = gpus.setdefault(hw, {"name": hw})
            gb = 1024**3 if "GB" in val else 1024**2
            if group == "Temperatures" and "core" in t or (group == "Temperatures" and t == "gpu"):
                g.setdefault("temp_c", round(v, 1))
            elif group == "Load" and t in ("gpu core", "d3d 3d"):
                g["util_pct"] = max(g.get("util_pct", 0), v)
            elif group == "Clocks" and "core" in t:
                g["clock_mhz"] = round(v)
            elif group == "Power" and any(k in t for k in ("package", "total", "core", "board")):
                g.setdefault("power_w", round(v, 1))
            elif group in ("Data", "SmallData") and t in ("gpu memory used", "d3d dedicated memory used"):
                g["mem_used"] = int(v * gb)
            elif group in ("Data", "SmallData") and t in ("gpu memory total", "d3d dedicated memory total"):
                g["mem_total"] = int(v * gb)
            elif group == "Controls":
                g["fan_pct"] = round(v)

    walk(root, [])
    return {"temps": temps, "fans": fans, "gpus": list(gpus.values()),
            "cpu_temp": cpu_temp, "cpu_clocks": cpu_clocks}


def collect_nvidia() -> list:
    if not shutil.which("nvidia-smi"):
        return []
    q = "name,utilization.gpu,temperature.gpu,fan.speed,memory.used,memory.total,clocks.gr,power.draw"
    extra = ",power.limit,clocks.max.gr"
    try:
        out = subprocess.check_output(["nvidia-smi", f"--query-gpu={q}{extra}", "--format=csv,noheader,nounits"],
                                      text=True, timeout=4, stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError:  # an older driver that rejects a field: use the base query
        out = subprocess.check_output(["nvidia-smi", f"--query-gpu={q}", "--format=csv,noheader,nounits"],
                                      text=True, timeout=4)
    gpus = []
    for line in out.strip().splitlines():
        f = [x.strip() for x in line.split(",")]
        n = lambda s: float(s) if re.match(r"^-?[\d.]+$", s) else None  # noqa: E731
        mu, mt = n(f[4]), n(f[5])
        gpus.append({
            "name": f[0], "util_pct": n(f[1]), "temp_c": n(f[2]), "fan_pct": n(f[3]),
            "mem_used": int(mu * 1048576) if mu is not None else None,
            "mem_total": int(mt * 1048576) if mt is not None else None,
            "clock_mhz": n(f[6]), "power_w": n(f[7]),
            "power_cap_w": n(f[8]) if len(f) > 8 else None,
            "clock_mhz_max": n(f[9]) if len(f) > 9 else None,
        })
    return gpus


def collect_amdgpu() -> list:
    gpus = []
    for dev in sorted(glob.glob("/sys/class/drm/card[0-9]*/device")):
        if read_file(f"{dev}/vendor") != "0x1002":
            continue
        busy = read_num(f"{dev}/gpu_busy_percent")
        if busy is None:
            continue
        g = {"name": "AMD GPU", "util_pct": busy,
             "mem_used": int(read_num(f"{dev}/mem_info_vram_used") or 0) or None,
             "mem_total": int(read_num(f"{dev}/mem_info_vram_total") or 0) or None}
        gtt_used, gtt_total = read_num(f"{dev}/mem_info_gtt_used"), read_num(f"{dev}/mem_info_gtt_total")
        if gtt_total:  # system RAM the GPU has mapped (on an APU: borrowed on top of its carve-out)
            g["gtt_used"], g["gtt_total"] = int(gtt_used or 0), int(gtt_total)
        sclk = read_file(f"{dev}/pp_dpm_sclk") or ""
        m = re.search(r"(\d+)\s*Mhz\s*\*", sclk, re.I)
        if m:
            g["clock_mhz"] = int(m.group(1))
        levels = [int(x) for x in re.findall(r"(\d+)\s*Mhz", sclk, re.I)]
        if levels:
            g["clock_mhz_max"] = max(levels)
        hw = (glob.glob(f"{dev}/hwmon/hwmon*") or [None])[0]
        if hw:
            t = read_num(f"{hw}/temp1_input")
            g["temp_c"] = round(t / 1000, 1) if t else None
            p = read_num(f"{hw}/power1_average") or read_num(f"{hw}/power1_input")
            g["power_w"] = round(p / 1e6, 1) if p else None
            g["power_label"] = read_file(f"{hw}/power1_label")  # "PPT" on APUs: whole package, CPU included
            cap = read_num(f"{hw}/power1_cap")
            g["power_cap_w"] = round(cap / 1e6) if cap else None
            pwm = read_num(f"{hw}/pwm1")
            g["fan_pct"] = round(pwm / 255 * 100) if pwm is not None else None
        # Integrated (APU) or discrete. The kernel gives the northbridge voltage (in1, "vddnb") only on
        # APUs (amdgpu_pm.c: "only APUs ... have vddnb"), so its presence is the reliable test. On an APU
        # the "VRAM" is a carve-out of system RAM and power1 is the whole package, CPU included.
        if hw:
            g["integrated"] = read_file(f"{hw}/in1_label") == "vddnb"
        else:  # no hwmon: fall back to a small carve-out that the CPU can see in full
            vis = read_num(f"{dev}/mem_info_vis_vram_total")
            g["integrated"] = bool(g["mem_total"] and g["mem_total"] <= 2 * 1024**3 and vis == g["mem_total"])
        gpus.append(g)
    return gpus


def linux_battery() -> dict:
    """Extra battery detail from sysfs. Some batteries report energy (uWh/uW), others charge
    (uAh/uA, converted with the voltage). Identifying fields like serial_number are never read."""
    for bat in sorted(glob.glob("/sys/class/power_supply/BAT*")):
        if read_num(f"{bat}/present") == 0:
            continue
        out = {"status": read_file(f"{bat}/status")}
        volt = read_num(f"{bat}/voltage_now")
        vdesign = read_num(f"{bat}/voltage_min_design") or volt
        p = read_num(f"{bat}/power_now")
        if p is None:
            cur = read_num(f"{bat}/current_now")
            p = cur * volt / 1e6 if cur is not None and volt else None
        if p is not None:
            out["power_w"] = round(abs(p) / 1e6, 1)
        for key, name in (("now", "energy_now_wh"), ("full", "energy_full_wh"), ("full_design", "energy_design_wh")):
            e = read_num(f"{bat}/energy_{key}")
            if e is None:
                c = read_num(f"{bat}/charge_{key}")
                e = c * vdesign / 1e6 if c is not None and vdesign else None
            if e:
                out[name] = round(e / 1e6, 2)
        cyc = read_num(f"{bat}/cycle_count")
        if cyc:
            out["cycles"] = int(cyc)
        return out
    return {}


def collect_battery():
    b = psutil.sensors_battery() if hasattr(psutil, "sensors_battery") else None
    if not b:
        return None
    out = {"pct": round(b.percent), "plugged": b.power_plugged}
    if b.secsleft is not None and b.secsleft > 0 and not b.power_plugged:  # negatives are "unknown"/"unlimited"
        out["secs_left"] = int(b.secsleft)
    if IS_LINUX:
        out.update(safe(linux_battery, {}) or {})
    return out


def physical_counters():
    """Sum only real NICs and whole physical disks. On a hypervisor or Docker host the
    same bytes also pass through bridges, tap/veth devices, dm/LVM and zvols, so the
    plain totals count them several times over."""
    d = safe(lambda: psutil.disk_io_counters(perdisk=True), {}) or {}
    n = safe(lambda: psutil.net_io_counters(pernic=True), {}) or {}
    if IS_LINUX:
        pd = {k: v for k, v in d.items() if os.path.exists(f"/sys/block/{k}/device")}
        pn = {k: v for k, v in n.items() if os.path.exists(f"/sys/class/net/{k}/device")}
        d = pd or d
        n = pn or {k: v for k, v in n.items() if k != "lo"}
    return (sum(v.read_bytes for v in d.values()), sum(v.write_bytes for v in d.values()),
            sum(v.bytes_recv for v in n.values()), sum(v.bytes_sent for v in n.values()))


class Rates:
    """Turn cumulative disk/net counters into bytes-per-second."""

    def __init__(self):
        self.prev = None

    def __call__(self):
        now = time.monotonic()
        cur = (now, *physical_counters())
        prev, self.prev = self.prev, cur
        if not prev:
            return None
        dt = max(now - prev[0], 1e-3)
        r = [max(0, (c - p) / dt) for c, p in zip(cur[1:], prev[1:])]
        return {"disk_read_bps": round(r[0]), "disk_write_bps": round(r[1]),
                "net_rx_bps": round(r[2]), "net_tx_bps": round(r[3])}


def _num(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def parse_pve_resources(rows: list, node: str) -> dict:
    """Shape `pvesh get /cluster/resources` output into guests + storage for this node.
    Defensive: field types differ a little between PVE versions (vmid int vs str)."""
    rows = [r for r in rows if isinstance(r, dict)]
    mine = [r for r in rows if r.get("node") == node]
    if not mine:  # hostname doesn't match the PVE node name; single-node setups only have one
        nodes = {r.get("node") for r in rows if r.get("node")}
        mine = rows if len(nodes) <= 1 else []
    guests, storage = [], []
    for r in mine:
        t = r.get("type")
        if t in ("qemu", "lxc") and not r.get("template"):
            vmid = r.get("vmid") or str(r.get("id", "")).split("/")[-1]
            guests.append({
                "vmid": int(_num(vmid, 0)), "type": "VM" if t == "qemu" else "CT",
                "name": r.get("name") or f"{t}-{vmid}", "status": r.get("status", "unknown"),
                "cpu_pct": round(_num(r.get("cpu"), 0) * 100, 1), "cpus": _num(r.get("maxcpu")),
                "mem": _num(r.get("mem")), "maxmem": _num(r.get("maxmem")),
                "uptime_s": int(_num(r.get("uptime"), 0)),
            })
        elif t == "storage" and r.get("status") == "available":
            total, used = _num(r.get("maxdisk"), 0), _num(r.get("disk"), 0)
            if total > 0:
                storage.append({
                    "name": r.get("storage") or str(r.get("id", "")).split("/")[-1],
                    "kind": r.get("plugintype", ""), "shared": bool(r.get("shared")),
                    "total": int(total), "used": int(used), "free": int(total - used),
                    "pct": round(used / total * 100, 1),
                })
    guests.sort(key=lambda g: (g["status"] != "running", g["vmid"]))
    storage.sort(key=lambda x: x["name"])
    return {"node": node, "guests": guests, "storage": storage}


class Proxmox:
    """Polls pvesh in a background thread: it is slow (perl startup) and can hang when the
    cluster filesystem is unhappy, and must never stall the 2s report loop."""

    def __init__(self, every=15.0):
        self.every, self.data, self.error = every, None, None
        self.node = socket.gethostname().split(".")[0]
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                out = subprocess.check_output(
                    ["pvesh", "get", "/cluster/resources", "--output-format", "json"],
                    text=True, timeout=10, stderr=subprocess.PIPE)
                self.data, self.error = parse_pve_resources(json.loads(out), self.node), None
            except subprocess.CalledProcessError as e:
                self.error = (e.stderr or str(e)).strip()[:200]
            except Exception as e:  # noqa: BLE001
                self.error = str(e)[:200]
            time.sleep(self.every)

    def __call__(self):
        if self.data is None and self.error:
            return {"error": self.error}
        return self.data


def pick_cpu_temp(temps: list):
    prefs = [("k10temp", "Tctl"), ("k10temp", "Tdie"), ("coretemp", "Package id 0"),
             ("zenpower", "Tdie"), ("cpu_thermal", None), ("thinkpad", "CPU")]
    for chip, label in prefs:
        for t in temps:
            if t["chip"] == chip and (label is None or t["label"] == label):
                return t["c"]
    for t in temps:  # Windows / LHM naming
        if "cpu" in t["chip"].lower() and ("package" in t["label"].lower() or "tctl" in t["label"].lower()):
            return t["c"]
    for t in temps:
        if "cpu" in (t["chip"] + t["label"]).lower():
            return t["c"]
    return None


def snapshot(static: dict, rates: Rates, interval: float, pve=None) -> dict:
    temps, fans, gpus, lhm = [], [], [], None
    if IS_LINUX:
        temps, fans = safe(collect_linux_hwmon, ([], []))
        gpus = safe(collect_amdgpu, []) or []
    elif IS_WINDOWS:
        lhm = safe(collect_lhm)
        if lhm:
            temps, fans, gpus = lhm["temps"], lhm["fans"], lhm["gpus"]
            static["sensor_source"] = "LibreHardwareMonitor"
        else:
            static["sensor_source"] = "none (start LibreHardwareMonitor with web server on :8085)"
    else:
        temps, fans = safe(collect_psutil_sensors, ([], []))
    nv = safe(collect_nvidia, []) or []
    if nv:
        gpus = [g for g in gpus if "nvidia" not in g.get("name", "").lower()] + nv

    cpu = safe(collect_cpu, {})
    cpu_temp = pick_cpu_temp(temps)
    if IS_WINDOWS and lhm:
        # psutil reports the fixed nominal clock on Windows; LHM has the live per-core clocks
        if lhm["cpu_clocks"]:
            cpu["freq_mhz_avg"] = round(sum(lhm["cpu_clocks"]) / len(lhm["cpu_clocks"]))
            cpu["freq_mhz_max_core"] = round(max(lhm["cpu_clocks"]))
        cpu_temp = lhm["cpu_temp"] if lhm["cpu_temp"] is not None else cpu_temp
    return {
        **static,
        "reporter_version": REPORTER_VERSION,
        "rev": REV,
        "interval": interval,
        "uptime_s": int(time.time() - psutil.boot_time()),
        "cpu": cpu,
        "cpu_temp_c": cpu_temp,
        "mem": safe(collect_mem, {}),
        "disks": safe(collect_disks, []),
        "io": rates(),
        "temps": temps,
        "fans": fans,
        "gpus": gpus,
        "battery": safe(collect_battery),
        "proxmox": pve() if pve else None,
    }


APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def git(*args: str) -> str:
    """git in the clone this file lives in. As root, run as the clone's owner so files don't turn root-owned."""
    cmd = ["git", "-c", f"safe.directory={APP_DIR}", "-C", APP_DIR, *args]
    if hasattr(os, "geteuid") and os.geteuid() == 0 and shutil.which("runuser"):
        try:
            import pwd
            pwd.getpwnam("hwdash")
            cmd = ["runuser", "-u", "hwdash", "--", *cmd]
        except KeyError:
            pass
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip()[-200:])
    return r.stdout.strip()


def git_rev():
    try:
        return git("rev-parse", "--short", "HEAD")
    except Exception:  # noqa: BLE001
        return None


REV = git_rev()


def post(url: str, token: str | None, data: dict) -> dict:
    body = json.dumps(data, separators=(",", ":")).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    if token:
        req.add_header("X-HWDash-Token", token)
    with urllib.request.urlopen(req, timeout=5) as r:
        try:
            return json.loads(r.read())
        except ValueError:
            return {}


def update_self(target: str) -> bool:
    """Server asked (someone pressed Update on the dashboard): pull, and exit so the service manager restarts us
    on the new code. Returns False if nothing changed or it failed."""
    try:
        git("pull", "--ff-only", "-q")
    except Exception as e:  # noqa: BLE001
        print(f"[hwreport] update failed: {e}", file=sys.stderr, flush=True)
        return False
    new = git_rev()
    if new == REV:
        print(f"[hwreport] update requested ({target}) but this clone is already at {new}", file=sys.stderr, flush=True)
        return False
    print(f"[hwreport] updated {REV} -> {new}; restarting", flush=True)
    return True


def main():
    ap = argparse.ArgumentParser(description="hwdash reporter")
    ap.add_argument("--server", default=os.environ.get("HWDASH_SERVER"),
                    help="server base URL, e.g. http://192.168.1.50:8787 (env HWDASH_SERVER)")
    ap.add_argument("--token", default=os.environ.get("HWDASH_TOKEN"), help="shared secret (env HWDASH_TOKEN)")
    ap.add_argument("--interval", type=float, default=float(os.environ.get("HWDASH_INTERVAL", 2)))
    ap.add_argument("--name", default=os.environ.get("HWDASH_NAME") or socket.gethostname(),
                    help="name shown on the dashboard (default: hostname)")
    ap.add_argument("--proxmox", action="store_true",
                    default=os.environ.get("HWDASH_PROXMOX", "").lower() in ("1", "true", "yes"),
                    help="also report Proxmox VMs/containers and storage (needs root; env HWDASH_PROXMOX=1)")
    ap.add_argument("--once", action="store_true", help="print one snapshot as JSON and exit")
    args = ap.parse_args()

    static = {"host": args.name, "os": os_name(), "arch": platform.machine(), "cpu_model": cpu_model()}
    rates = Rates()
    rates()
    pve = None
    if args.proxmox:
        if not shutil.which("pvesh"):
            print("[hwreport] --proxmox given but pvesh not found; ignoring", file=sys.stderr)
        else:
            pve = Proxmox()
    psutil.cpu_percent(percpu=True)  # prime: first call always returns 0
    time.sleep(0.5 if args.once else min(args.interval, 1.0))

    if args.once:
        if pve:
            for _ in range(30):  # give the first pvesh call a chance to finish
                if pve.data is not None or pve.error:
                    break
                time.sleep(0.5)
        print(json.dumps(snapshot(static, rates, args.interval, pve), indent=2))
        return
    if not args.server:
        ap.error("--server (or HWDASH_SERVER) is required unless --once is used")

    url = args.server.rstrip("/") + "/api/report"
    print(f"[hwreport] reporting as '{args.name}' to {url} every {args.interval}s", flush=True)
    failing = False
    tried_update = None
    while True:
        t0 = time.monotonic()
        try:
            reply = post(url, args.token, snapshot(static, rates, args.interval, pve))
            want = reply.get("update") if isinstance(reply, dict) else None
            if want and REV and want != REV and want != tried_update:
                tried_update = want   # one attempt per target, so a failure doesn't loop
                if update_self(want):
                    if os.environ.get("INVOCATION_ID"):   # under systemd: exit, it restarts us
                        sys.exit(0)
                    print("[hwreport] restart me by hand to run the new code", flush=True)
            if failing:
                print("[hwreport] server reachable again", flush=True)
            failing = False
        except urllib.error.HTTPError as e:
            if not failing and e.code == 401:
                print("[hwreport] server rejected token (401), check --token", file=sys.stderr, flush=True)
            elif not failing:
                print(f"[hwreport] server error {e.code}", file=sys.stderr, flush=True)
            failing = True
        except Exception as e:  # noqa: BLE001
            if not failing:
                print(f"[hwreport] cannot reach server: {e} (will keep retrying)", file=sys.stderr, flush=True)
            failing = True
        time.sleep(max(0.2, args.interval - (time.monotonic() - t0)))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
