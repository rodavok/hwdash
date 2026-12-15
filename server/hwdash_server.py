#!/usr/bin/env python3
"""hwdash server: receives reporter reports and serves the live dashboard.

Standard library only. Run on the machine that hosts the dashboard:

    python3 hwdash_server.py [--port 8787] [--token SECRET]

Then open http://SERVER_IP:8787 in a browser.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
# Fixed URL -> file map; request paths never touch the filesystem directly.
PAGES = {
    "/": "index.html",
    "/index.html": "index.html",
    "/bridge": "bridge.html",        # stylized alternate view, same data
    "/bridge.html": "bridge.html",
}

HISTORY_POINTS = 180          # ~6 min at a 2s interval
OFFLINE_AFTER_S = 10          # also scaled by the reporter's own interval
FORGET_AFTER_S = 24 * 3600    # drop hosts silent for a day
MAX_BODY = 512 * 1024

APP = HERE.parent             # the git clone this server runs from (/opt/hwdash)
UPDATE_WINDOW_S = 30          # after the Update button: reporters that report an older version are told to update
RESTART_AFTER_S = 25          # ...and only then does the server restart itself (systemd brings it back)

lock = threading.Lock()
update_lock = threading.Lock()
update_until = 0.0
update_target = None          # the git revision reporters should be on
last_update = 0.0


def git(*args: str, timeout=60) -> str:
    """Run git in the clone. As root, run it as the owner so files don't turn root-owned."""
    cmd = ["git", "-c", f"safe.directory={APP}", "-C", str(APP), *args]
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        try:
            import pwd
            pwd.getpwnam("hwdash")
            cmd = ["runuser", "-u", "hwdash", "--", *cmd]
        except KeyError:
            pass
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip()[-300:] or f"git exited {r.returncode}")
    return r.stdout.strip()


def git_rev() -> str | None:
    try:
        return git("rev-parse", "--short", "HEAD")
    except Exception:  # noqa: BLE001
        return None


server_rev = git_rev()


def update_from_github() -> dict:
    """Pull, tell reporters to do the same for a while, and restart this server if its own code changed."""
    global server_rev, update_until, update_target, last_update
    with update_lock:
        if time.time() - last_update < 10:
            return {"ok": False, "error": "an update was just requested, wait a few seconds"}
        last_update = time.time()
        before = git_rev()
        try:
            git("pull", "--ff-only", "-q")
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"git pull failed: {e}"}
        after = git_rev()
        server_rev = after
        changed = before != after
        deploy_changed = False
        if changed:
            try:
                deploy_changed = any(f.startswith("deploy/") for f in git("diff", "--name-only", before, after).splitlines())
            except Exception:  # noqa: BLE001
                pass
        update_target, update_until = after, time.time() + UPDATE_WINDOW_S
        restarting = False
        if changed and os.environ.get("INVOCATION_ID"):   # set by systemd, which restarts us
            restarting = True
            threading.Timer(RESTART_AFTER_S, lambda: os._exit(0)).start()
        with lock:
            online = [h["snap"] for h in hosts.values() if time.time() - h["last_seen"] < OFFLINE_AFTER_S]
        behind = sum(1 for sn in online if sn.get("rev") and sn.get("rev") != after)
        unknown = sum(1 for sn in online if not sn.get("rev"))
        return {"ok": True, "rev": after, "was": before, "server_changed": changed, "restarting": restarting,
                "deploy_changed": deploy_changed, "reporters_updating": behind, "reporters_unknown": unknown}
hosts: dict[str, dict] = {}   # name -> {"snap", "last_seen", "history": deque}


def history_point(snap: dict, now: float) -> list:
    cpu = snap.get("cpu") or {}
    mem = snap.get("mem") or {}
    gpus = snap.get("gpus") or []
    # [time, cpu %, mem %, cpu °C, avg MHz, [°C per GPU, in snapshot order]]
    return [round(now, 1), cpu.get("usage_pct"), mem.get("pct"),
            snap.get("cpu_temp_c"), cpu.get("freq_mhz_avg"),
            [g.get("temp_c") if isinstance(g, dict) else None for g in gpus]]


def record(snap: dict):
    name = str(snap.get("host") or "unknown")[:64]
    now = time.time()
    with lock:
        h = hosts.get(name)
        if h is None:
            h = hosts[name] = {"history": deque(maxlen=HISTORY_POINTS)}
        h["snap"] = snap
        h["last_seen"] = now
        h["history"].append(history_point(snap, now))


def state() -> dict:
    now = time.time()
    out = []
    with lock:
        for name in list(hosts):
            h = hosts[name]
            age = now - h["last_seen"]
            if age > FORGET_AFTER_S:
                del hosts[name]
                continue
            interval = float(h["snap"].get("interval") or 2)
            out.append({
                "name": name,
                "online": age < max(OFFLINE_AFTER_S, interval * 4),
                "age_s": round(age, 1),
                "snap": h["snap"],
                "history": list(h["history"]),
            })
    out.sort(key=lambda x: (not x["online"], x["name"].lower()))
    return {"server_time": now, "server_rev": server_rev, "hosts": out}


class Handler(BaseHTTPRequestHandler):
    server_version = "hwdash/1.0"
    token: str | None = None

    def log_message(self, fmt, *args):  # keep journal quiet; only log errors
        pass

    def _send(self, code: int, body: bytes, ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, separators=(",", ":")).encode())

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in PAGES:
            page = STATIC / PAGES[path]
            try:
                self._send(200, page.read_bytes(), "text/html; charset=utf-8")
            except OSError:
                self._json(500, {"error": f"missing {page}"})
        elif path == "/api/hosts":
            self._json(200, state())
        elif path == "/healthz":
            self._json(200, {"ok": True, "hosts": len(hosts)})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/report" and self.token and self.headers.get("X-HWDash-Token") != self.token:
            return self._json(401, {"error": "bad token"})
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            return self._json(413, {"error": "body size"})
        try:
            data = json.loads(self.rfile.read(length))
        except ValueError:
            return self._json(400, {"error": "invalid json"})

        if path == "/api/report":
            if not isinstance(data, dict):
                return self._json(400, {"error": "expected object"})
            record(data)
            reply = {"ok": True}
            if time.time() < update_until and data.get("rev") != update_target:
                reply["update"] = update_target
            return self._json(200, reply)
        if path == "/api/update":
            res = update_from_github()
            return self._json(200 if res.get("ok") else 500, res)
        if path == "/api/forget":
            with lock:
                hosts.pop(str(data.get("name")), None)
            return self._json(200, {"ok": True})
        self._json(404, {"error": "not found"})


def main():
    ap = argparse.ArgumentParser(description="hwdash server")
    ap.add_argument("--host", default=os.environ.get("HWDASH_BIND", "0.0.0.0"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("HWDASH_PORT", 8787)))
    ap.add_argument("--token", default=os.environ.get("HWDASH_TOKEN"),
                    help="if set, reporters must send this in X-HWDash-Token (env HWDASH_TOKEN)")
    args = ap.parse_args()
    Handler.token = args.token or None
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    srv.daemon_threads = True
    print(f"[hwdash] listening on http://{args.host}:{args.port}"
          f" (token {'required' if Handler.token else 'not set'})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
