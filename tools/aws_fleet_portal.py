#!/usr/bin/env python3
"""
ComputeTorrent Local AWS Fleet Monitor & Controller Portal.
Runs strictly on http://127.0.0.1:8787 (local machine only).
Zero external Python dependencies (standard library only).
"""

from __future__ import annotations

import base64
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

PORT = int(os.environ.get("AWS_FLEET_PORTAL_PORT", "8787"))
HOST = "127.0.0.1"
TOOLS_DIR = Path(__file__).resolve().parent
DEVICES_FILE = TOOLS_DIR / "aws_fleet_devices.json"
DEFAULT_COORDINATOR_URL = "ws://3.107.53.87:8001/ws/seeder"
DEFAULT_DASHBOARD_URL = "http://3.107.53.87:3000"

DEFAULT_DEVICES = [
    {"id": "device-1", "name": "AWS Device 1", "ip": "203.0.113.11", "user": "ubuntu"},
    {"id": "device-2", "name": "AWS Device 2", "ip": "203.0.113.12", "user": "ubuntu"},
    {"id": "device-3", "name": "AWS Device 3", "ip": "203.0.113.13", "user": "ubuntu"},
]

DEVICES_LOCK = threading.Lock()
IP_RE = re.compile(r"^[a-zA-Z0-9.\-]{3,128}$")
USER_RE = re.compile(r"^[a-zA-Z0-9._\-]{1,64}$")


def resolve_ssh_key() -> Path:
    candidates = [
        Path.home() / ".ssh" / "ct-key.pem",
        Path(r"D:\downloads\ct-key.pem"),
        Path.home() / "Downloads" / "ct-key.pem",
    ]
    for path in candidates:
        if path.is_file():
            # Ensure Windows OpenSSH strict permissions on user .ssh copy
            if path.parent.name != ".ssh" and os.name == "nt":
                ssh_dir = Path.home() / ".ssh"
                ssh_dir.mkdir(parents=True, exist_ok=True)
                target = ssh_dir / path.name
                shutil.copy2(path, target)
                user = os.environ.get("USERNAME", "")
                if user:
                    subprocess.run(
                        ["icacls", str(target), "/inheritance:r", "/grant:r", f"{user}:(R)"],
                        capture_output=True,
                        check=False,
                    )
                return target
            return path
    return candidates[0]


def load_devices() -> list[dict]:
    with DEVICES_LOCK:
        if not DEVICES_FILE.is_file():
            DEVICES_FILE.write_text(json.dumps(DEFAULT_DEVICES, indent=2), encoding="utf-8")
            return [dict(d) for d in DEFAULT_DEVICES]
        try:
            data = json.loads(DEVICES_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception:
            pass
        return [dict(d) for d in DEFAULT_DEVICES]


def save_devices(devices: list[dict]) -> None:
    with DEVICES_LOCK:
        DEVICES_FILE.write_text(json.dumps(devices, indent=2), encoding="utf-8")


def run_ssh_script(ip: str, user: str, script: str, timeout: int = 25) -> tuple[bool, str, str]:
    key_path = resolve_ssh_key()
    if not key_path.is_file():
        return False, "", f"SSH key not found at {key_path}"
    cmd = [
        "ssh",
        "-o", "StrictHostKeyChecking=no",
        "-o", "UserKnownHostsFile=/dev/null",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=6",
        "-o", "LogLevel=ERROR",
        "-i", str(key_path),
        f"{user}@{ip}",
        "bash", "-s",
    ]
    clean_script = script.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
    try:
        proc = subprocess.run(
            cmd,
            input=clean_script,
            capture_output=True,
            timeout=timeout,
        )
        out = (proc.stdout or b"").decode("utf-8", errors="replace")
        err = (proc.stderr or b"").decode("utf-8", errors="replace")
        return proc.returncode == 0, out, err
    except subprocess.TimeoutExpired:
        return False, "", f"SSH timed out after {timeout}s"
    except Exception as exc:
        return False, "", str(exc)


PROBE_SCRIPT = r"""
python3 - << 'PYEOF'
import json, os, pathlib, shutil, subprocess

def cmd(args):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=5)
        return p.stdout.strip()
    except Exception:
        return ""

settings_path = pathlib.Path.home() / ".local/share/ComputeTorrent/seeder-settings.json"
settings = {}
if settings_path.is_file():
    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
    except Exception:
        settings = {}

node_id = settings.get("node_id") or ""
enrolled = bool(node_id and settings.get("access_token"))
orch_url = settings.get("orchestrator_url") or ""

# Running provider process
pids_out = cmd(["pgrep", "-af", "auto_connect_provider.py|production_seeder.py"])
running_lines = [ln for ln in pids_out.splitlines() if "pgrep" not in ln and "bash" not in ln and ln.strip()]
running = len(running_lines) > 0
pid = running_lines[0].split()[0] if running else ""

# Memory via /proc/meminfo
mem = {}
try:
    for line in pathlib.Path("/proc/meminfo").read_text().splitlines():
        parts = line.split()
        if len(parts) >= 2:
            mem[parts[0].rstrip(":")] = int(parts[1])
except Exception:
    pass
ram_total_gb = round(mem.get("MemTotal", 0) / (1024 * 1024), 2)
ram_avail_gb = round(mem.get("MemAvailable", 0) / (1024 * 1024), 2)
ram_used_gb = round(max(0.0, ram_total_gb - ram_avail_gb), 2)
ram_pct = round((ram_used_gb / ram_total_gb) * 100, 1) if ram_total_gb > 0 else 0.0

# Disk
du = shutil.disk_usage("/")
disk_total_gb = round(du.total / (1024 ** 3), 1)
disk_used_gb = round(du.used / (1024 ** 3), 1)
disk_free_gb = round(du.free / (1024 ** 3), 1)
disk_pct = round((du.used / du.total) * 100, 1) if du.total > 0 else 0.0

# CPU & Load
cpu_cores = os.cpu_count() or 1
try:
    load_1m = round(os.getloadavg()[0], 2)
except Exception:
    load_1m = 0.0

# Private IP
priv_ips = cmd(["hostname", "-I"]).split()
private_ip = priv_ips[0] if priv_ips else ""

# Docker containers & petals image
containers_raw = cmd(["docker", "ps", "--format", "{{.Names}}\t{{.Image}}\t{{.Status}}"])
containers = []
for line in containers_raw.splitlines():
    if line.strip():
        parts = line.split("\t")
        containers.append({
            "name": parts[0] if len(parts) > 0 else "",
            "image": parts[1] if len(parts) > 1 else "",
            "status": parts[2] if len(parts) > 2 else "",
        })
petals_ready = bool(cmd(["docker", "images", "-q", "computetorrent-petals:local"]))

# Git commit
git_commit = cmd(["git", "-C", str(pathlib.Path.home() / "Compute_Torrent"), "rev-parse", "--short", "HEAD"])

# Log tail
log_path = pathlib.Path("/tmp/provider.log")
log_tail = ""
if log_path.is_file():
    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        log_tail = "\n".join(lines[-40:])
    except Exception:
        log_tail = ""

print(json.dumps({
    "reachable": True,
    "running": running,
    "pid": pid,
    "private_ip": private_ip,
    "node_id": node_id,
    "enrolled": enrolled,
    "orchestrator_url": orch_url,
    "cpu_cores": cpu_cores,
    "load_1m": load_1m,
    "ram_used_gb": ram_used_gb,
    "ram_total_gb": ram_total_gb,
    "ram_pct": ram_pct,
    "disk_used_gb": disk_used_gb,
    "disk_total_gb": disk_total_gb,
    "disk_free_gb": disk_free_gb,
    "disk_pct": disk_pct,
    "containers": containers,
    "petals_ready": petals_ready,
    "git_commit": git_commit,
    "log_tail": log_tail,
}))
PYEOF
"""


def probe_device(device: dict) -> dict:
    t0 = time.perf_counter()
    ok, out, err = run_ssh_script(device["ip"], device.get("user", "ubuntu"), PROBE_SCRIPT, timeout=14)
    latency_ms = int((time.perf_counter() - t0) * 1000)
    base = {
        "id": device["id"],
        "name": device["name"],
        "ip": device["ip"],
        "user": device.get("user", "ubuntu"),
        "ssh_ms": latency_ms,
        "checked_at": int(time.time()),
    }
    if not ok:
        base.update({
            "reachable": False,
            "running": False,
            "enrolled": False,
            "error": (err or out or "SSH connection failed").strip()[:300],
            "containers": [],
            "log_tail": "",
        })
        return base
    try:
        # Take the last JSON line in case login banner printed anything
        json_line = [ln for ln in out.splitlines() if ln.strip().startswith("{")][-1]
        data = json.loads(json_line)
        base.update(data)
        return base
    except Exception as exc:
        base.update({
            "reachable": False,
            "running": False,
            "enrolled": False,
            "error": f"Invalid probe output: {exc}",
            "containers": [],
            "log_tail": out[-500:],
        })
        return base


def start_device_provider(device: dict, coordinator_url: str = "", enrollment_code: str = "") -> dict:
    # Encode sensitive code & URL as base64 so shell quoting can never break or leak
    coord_b64 = base64.b64encode(coordinator_url.strip().encode("utf-8")).decode("ascii")
    code_b64 = base64.b64encode(enrollment_code.strip().encode("utf-8")).decode("ascii")

    script = f"""
set -e
if ! command -v xvfb-run >/dev/null 2>&1; then
  sudo apt-get update -qq && sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq xvfb
fi

python3 - << 'PYEOF'
import base64, json, pathlib

coord = base64.b64decode("{coord_b64}").decode("utf-8").strip()
settings_dir = pathlib.Path.home() / ".local/share/ComputeTorrent"
settings_dir.mkdir(parents=True, exist_ok=True)
p = settings_dir / "seeder-settings.json"
d = {{}}
if p.is_file():
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        d = {{}}
if coord:
    if d.get("orchestrator_url") and d.get("orchestrator_url") != coord:
        d.pop("node_id", None)
        d.pop("access_token", None)
    d["orchestrator_url"] = coord
d["auto_install_updates"] = False
d["petals_enabled"] = True
p.write_text(json.dumps(d, indent=2), encoding="utf-8")
PYEOF

cat << 'PYRUNNER' > ~/auto_connect_provider.py
import os, pathlib, sys
sys.path.insert(0, os.path.expanduser("~/Compute_Torrent/08-provider-node/05-desktop-app-shell"))
import production_seeder

token_file = pathlib.Path("/tmp/.ct_enroll_once")
enroll_code = ""
if token_file.is_file():
    try:
        enroll_code = token_file.read_text(encoding="utf-8").strip()
    finally:
        try:
            token_file.unlink()
        except OSError:
            pass

app = production_seeder.ComputeTorrentSeeder()

_tries = [0]
def _auto():
    _tries[0] += 1
    if not app.profile.get("docker_ok") and _tries[0] < 6:
        app.after(1500, _auto)
        return
    if enroll_code and hasattr(app, "enrollment_entry"):
        app.enrollment_entry.delete(0, "end")
        app.enrollment_entry.insert(0, enroll_code)
    print("AUTO_CONNECT_START node_id=", app.node_id or "(enrolling)", "docker_ok=", app.profile.get("docker_ok"), flush=True)
    app.start_connection()

def _report():
    print(
        f"STATUS state={{app.connection_state}} node_id={{app.node_id or 'none'}} note={{app.connection_note}}",
        flush=True,
    )

app.after(2000, _auto)
app.after(8000, _report)
app.after(15000, _report)
app.mainloop()
PYRUNNER

if [ -n "{code_b64}" ]; then
  umask 077
  printf '%s' "{code_b64}" | base64 -d > /tmp/.ct_enroll_once
fi

pkill -f auto_connect_provider.py 2>/dev/null || true
pkill -f production_seeder.py 2>/dev/null || true
sleep 1
export LOCALAPPDATA="$HOME/.local/share"
cd "$HOME/Compute_Torrent/08-provider-node/05-desktop-app-shell"
nohup xvfb-run -a "$HOME/ct-venv/bin/python" -u ~/auto_connect_provider.py > /tmp/provider.log 2>&1 < /dev/null &
sleep 7
echo "LAUNCHED_OK"
"""
    ok, out, err = run_ssh_script(device["ip"], device.get("user", "ubuntu"), script, timeout=60)
    status = probe_device(device)
    status["action_ok"] = ok
    if not ok:
        status["action_error"] = (err or out or "Failed to launch provider").strip()[:400]
    return status


def stop_device_provider(device: dict) -> dict:
    script = r"""
pkill -f auto_connect_provider.py 2>/dev/null || true
pkill -f production_seeder.py 2>/dev/null || true
rm -f /tmp/.ct_enroll_once
sleep 1
echo "STOPPED_OK"
"""
    ok, out, err = run_ssh_script(device["ip"], device.get("user", "ubuntu"), script, timeout=20)
    status = probe_device(device)
    status["action_ok"] = ok
    if not ok:
        status["action_error"] = (err or out).strip()[:300]
    return status


def reset_device_identity(device: dict) -> dict:
    script = r"""
pkill -f auto_connect_provider.py 2>/dev/null || true
pkill -f production_seeder.py 2>/dev/null || true
rm -f /tmp/.ct_enroll_once
python3 - << 'PYEOF'
import json, pathlib
p = pathlib.Path.home() / ".local/share/ComputeTorrent/seeder-settings.json"
if p.is_file():
    d = json.loads(p.read_text(encoding="utf-8"))
    d.pop("node_id", None)
    d.pop("access_token", None)
    d["recent_work"] = []
    d["auto_install_updates"] = False
    p.write_text(json.dumps(d, indent=2), encoding="utf-8")
PYEOF
rm -rf ~/.local/share/ComputeTorrent/petals/* ~/.local/share/ComputeTorrent/libp2p.log
echo "RESET_ID_OK"
"""
    ok, out, err = run_ssh_script(device["ip"], device.get("user", "ubuntu"), script, timeout=20)
    status = probe_device(device)
    status["action_ok"] = ok
    if not ok:
        status["action_error"] = (err or out).strip()[:300]
    return status


def update_device_runtime(device: dict) -> dict:
    script = r"""
set -e
cd ~/Compute_Torrent
git fetch origin main
git reset --hard origin/main
git lfs pull
cd ~/Compute_Torrent/08-provider-node/05-desktop-app-shell
~/ct-venv/bin/python -c "from pathlib import Path; from petals_control import PetalsControl; c = PetalsControl(Path.home() / '.local/share/ComputeTorrent'); img = c.install_runtime('cpu'); print('RUNTIME_OK:', img[:16])"
"""
    ok, out, err = run_ssh_script(device["ip"], device.get("user", "ubuntu"), script, timeout=180)
    status = probe_device(device)
    status["action_ok"] = ok
    if not ok:
        status["action_error"] = (err or out).strip()[:400]
    return status


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light dark">
  <title>ComputeTorrent · AWS Fleet Portal</title>
  <style>
    :root {
      --bg-light: #f4f6fb;
      --bg-dark: #0b1020;
      --surface-light: #ffffff;
      --surface-dark: #131b2e;
      --surface-alt-light: #eef2fa;
      --surface-alt-dark: #1b2540;
      --border-light: #d5dce9;
      --border-dark: #2a3656;
      --text-light: #111827;
      --text-dark: #edf2ff;
      --muted-light: #4b5563;
      --muted-dark: #9aa7c7;
      --brand-light: #4f46e5;
      --brand-dark: #818cf8;
      --brand-contrast-light: #ffffff;
      --brand-contrast-dark: #0b1020;
      --ok-light: #15803d;
      --ok-dark: #4ade80;
      --warn-light: #b45309;
      --warn-dark: #fbbf24;
      --err-light: #b91c1c;
      --err-dark: #f87171;

      --bg: var(--bg-light);
      --surface: var(--surface-light);
      --surface-alt: var(--surface-alt-light);
      --border: var(--border-light);
      --text: var(--text-light);
      --muted: var(--muted-light);
      --brand: var(--brand-light);
      --brand-contrast: var(--brand-contrast-light);
      --ok: var(--ok-light);
      --warn: var(--warn-light);
      --err: var(--err-light);

      color-scheme: light dark;
      accent-color: var(--brand);
    }

    @media (prefers-color-scheme: dark) {
      :root {
        --bg: var(--bg-dark);
        --surface: var(--surface-dark);
        --surface-alt: var(--surface-alt-dark);
        --border: var(--border-dark);
        --text: var(--text-dark);
        --muted: var(--muted-dark);
        --brand: var(--brand-dark);
        --brand-contrast: var(--brand-contrast-dark);
        --ok: var(--ok-dark);
        --warn: var(--warn-dark);
        --err: var(--err-dark);
      }
    }

    @supports (color: light-dark(white, black)) {
      :root {
        --bg: light-dark(var(--bg-light), var(--bg-dark));
        --surface: light-dark(var(--surface-light), var(--surface-dark));
        --surface-alt: light-dark(var(--surface-alt-light), var(--surface-alt-dark));
        --border: light-dark(var(--border-light), var(--border-dark));
        --text: light-dark(var(--text-light), var(--text-dark));
        --muted: light-dark(var(--muted-light), var(--muted-dark));
        --brand: light-dark(var(--brand-light), var(--brand-dark));
        --brand-contrast: light-dark(var(--brand-contrast-light), var(--brand-contrast-dark));
        --ok: light-dark(var(--ok-light), var(--ok-dark));
        --warn: light-dark(var(--warn-light), var(--warn-dark));
        --err: light-dark(var(--err-light), var(--err-dark));
      }
    }

    *, *::before, *::after { box-sizing: border-box; }

    body {
      margin: 0;
      font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      line-height: 1.45;
      background: var(--bg);
      color: var(--text);
      padding: 1.25rem;
    }

    .container {
      max-width: 1280px;
      margin-inline: auto;
    }

    header {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 1rem;
      margin-block-end: 1.25rem;
    }

    .title-wrap h1 {
      margin: 0;
      font-size: 1.5rem;
      letter-spacing: -0.02em;
    }

    .title-wrap p {
      margin: 0.2rem 0 0;
      color: var(--muted);
      font-size: 0.92rem;
    }

    .header-links {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.65rem;
    }

    .pill-link {
      display: inline-flex;
      align-items: center;
      gap: 0.4rem;
      padding: 0.55rem 0.9rem;
      border-radius: 0.6rem;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      text-decoration: none;
      font-weight: 600;
      font-size: 0.9rem;
    }

    .pill-link:hover { border-color: var(--brand); }

    .panel {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 0.9rem;
      padding: 1.15rem 1.25rem;
      margin-block-end: 1.25rem;
    }

    .control-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
      gap: 1rem;
      align-items: end;
    }

    .field {
      display: flex;
      flex-direction: column;
      gap: 0.3rem;
    }

    .field label {
      font-size: 0.85rem;
      font-weight: 600;
      color: var(--text);
    }

    .hint {
      font-size: 0.78rem;
      color: var(--muted);
    }

    .input-row {
      display: flex;
      gap: 0.45rem;
    }

    input[type="text"],
    input[type="password"],
    input[type="url"] {
      width: 100%;
      font: inherit;
      font-size: max(0.95rem, 1em);
      min-height: 44px;
      padding: 0.5rem 0.75rem;
      border-radius: 0.55rem;
      border: 1px solid var(--border);
      background: var(--surface-alt);
      color: var(--text);
    }

    input:focus-visible,
    button:focus-visible,
    a:focus-visible {
      outline: 3px solid var(--brand);
      outline-offset: 2px;
    }

    button {
      font: inherit;
      font-size: 0.9rem;
      font-weight: 600;
      min-height: 44px;
      padding: 0.5rem 0.95rem;
      border-radius: 0.55rem;
      border: 1px solid var(--border);
      background: var(--surface-alt);
      color: var(--text);
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 0.4rem;
      white-space: nowrap;
    }

    button:hover:not(:disabled) { border-color: var(--brand); }
    button:disabled { opacity: 0.55; cursor: progress; }

    button.primary {
      background: var(--brand);
      color: var(--brand-contrast);
      border-color: var(--brand);
    }

    button.danger {
      color: var(--err);
      border-color: color-mix(in srgb, var(--err) 45%, var(--border));
    }

    button.compact {
      min-height: 36px;
      padding: 0.35rem 0.7rem;
      font-size: 0.82rem;
    }

    .actions-bar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 0.75rem;
      margin-block-start: 1rem;
      padding-block-start: 0.9rem;
      border-top: 1px solid var(--border);
    }

    .actions-group {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.55rem;
    }

    .checkbox-inline {
      display: inline-flex;
      align-items: center;
      gap: 0.45rem;
      font-size: 0.88rem;
      cursor: pointer;
      user-select: none;
    }

    .checkbox-inline input[type="checkbox"] {
      width: 1.1rem;
      height: 1.1rem;
      margin: 0;
    }

    .banner {
      padding: 0.7rem 0.95rem;
      border-radius: 0.65rem;
      border: 1px solid var(--border);
      background: var(--surface-alt);
      font-size: 0.9rem;
      margin-block-end: 1.1rem;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 0.75rem;
    }

    .summary-strip {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
      gap: 0.75rem;
      margin-block-end: 1.25rem;
    }

    .stat-box {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 0.75rem;
      padding: 0.8rem 1rem;
    }

    .stat-label {
      font-size: 0.78rem;
      color: var(--muted);
      text-transform: uppercase;
      letter-spacing: 0.04em;
    }

    .stat-value {
      font-size: 1.35rem;
      font-weight: 700;
      margin-block-start: 0.15rem;
    }

    .cards-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(340px, 1fr));
      gap: 1rem;
    }

    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 0.9rem;
      padding: 1.05rem 1.1rem;
      display: flex;
      flex-direction: column;
      gap: 0.85rem;
    }

    .card-head {
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 0.6rem;
    }

    .card-title {
      margin: 0;
      font-size: 1.1rem;
    }

    .card-sub {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.8rem;
      color: var(--muted);
      margin-block-start: 0.15rem;
    }

    .badge {
      display: inline-flex;
      align-items: center;
      gap: 0.35rem;
      padding: 0.25rem 0.6rem;
      border-radius: 999px;
      font-size: 0.78rem;
      font-weight: 700;
      border: 1px solid var(--border);
      white-space: nowrap;
    }

    .badge.ok { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 45%, var(--border)); }
    .badge.warn { color: var(--warn); border-color: color-mix(in srgb, var(--warn) 45%, var(--border)); }
    .badge.err { color: var(--err); border-color: color-mix(in srgb, var(--err) 45%, var(--border)); }

    .meta-grid {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 0.5rem 0.75rem;
      font-size: 0.84rem;
    }

    .meta-key { color: var(--muted); font-size: 0.76rem; }
    .meta-val {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.8rem;
      word-break: break-all;
    }

    .meter-group {
      display: flex;
      flex-direction: column;
      gap: 0.5rem;
    }

    .meter-row {
      display: flex;
      flex-direction: column;
      gap: 0.2rem;
    }

    .meter-label {
      display: flex;
      justify-content: space-between;
      font-size: 0.8rem;
      color: var(--muted);
    }

    progress {
      width: 100%;
      height: 0.55rem;
      border-radius: 999px;
    }

    @supports not (accent-color: auto) {
      progress {
        -webkit-appearance: none;
        appearance: none;
        border: none;
        background: var(--surface-alt);
      }
      progress::-webkit-progress-bar {
        background: var(--surface-alt);
        border-radius: 999px;
      }
      progress::-webkit-progress-value {
        background: var(--brand);
        border-radius: 999px;
      }
    }

    .containers-box {
      background: var(--surface-alt);
      border-radius: 0.55rem;
      padding: 0.55rem 0.7rem;
      font-size: 0.8rem;
    }

    .containers-box strong { display: block; margin-block-end: 0.25rem; font-size: 0.76rem; color: var(--muted); }

    .container-item {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.76rem;
      padding-block: 0.15rem;
    }

    .log-preview {
      background: #0b1020;
      color: #dbe7ff;
      color-scheme: dark;
      border-radius: 0.55rem;
      padding: 0.6rem 0.7rem;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.74rem;
      line-height: 1.35;
      max-height: 110px;
      overflow: auto;
      white-space: pre-wrap;
      word-break: break-word;
      margin: 0;
    }

    .card-actions {
      display: flex;
      flex-wrap: wrap;
      gap: 0.45rem;
      margin-block-start: auto;
      padding-block-start: 0.5rem;
      border-top: 1px solid var(--border);
    }

    dialog {
      max-width: min(760px, 94vw);
      width: 100%;
      border-radius: 0.9rem;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      padding: 1.25rem;
    }

    dialog::backdrop {
      background: rgba(0, 0, 0, 0.58);
    }

    .dialog-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-block-end: 0.9rem;
    }

    .dialog-head h2 { margin: 0; font-size: 1.15rem; }

    .dialog-log {
      background: #0b1020;
      color: #e5edff;
      color-scheme: dark;
      padding: 0.85rem;
      border-radius: 0.6rem;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.8rem;
      max-height: 60vh;
      overflow: auto;
      white-space: pre-wrap;
      word-break: break-word;
      margin: 0;
    }

    .visually-hidden {
      position: absolute;
      clip-path: inset(50%);
      overflow: hidden;
      width: 1px;
      height: 1px;
      margin: -1px;
      padding: 0;
      border: 0;
      white-space: nowrap;
    }
  </style>
</head>
<body>
  <div class="container">
    <header>
      <div class="title-wrap">
        <h1>ComputeTorrent · AWS Fleet Portal</h1>
        <p>Control &amp; monitor all your AWS virtual provider devices in one tab — zero RDP lag.</p>
      </div>
      <div class="header-links">
        <a class="pill-link" href="http://3.107.53.87:3000" target="_blank" rel="noopener">Open Live Portal ↗</a>
        <button type="button" id="add-device-btn">+ Add / Edit Device</button>
      </div>
    </header>

    <section class="panel" aria-labelledby="fleet-controls-heading">
      <h2 id="fleet-controls-heading" class="visually-hidden">Fleet Connection Controls</h2>
      <form id="fleet-form" method="POST" action="/api/connect-all">
        <div class="control-grid">
          <div class="field">
            <label for="coordinator-url">Live Coordinator WebSocket URL</label>
            <input
              type="url"
              id="coordinator-url"
              name="coordinator_url"
              value="ws://3.107.53.87:8001/ws/seeder"
              autocorrect="off"
              autocapitalize="none"
              spellcheck="false"
              required
            >
            <span class="hint">Pre-filled with your live AWS coordinator.</span>
          </div>

          <div class="field">
            <label for="enrollment-code">Enrollment Code (for unenrolled devices)</label>
            <div class="input-row">
              <input
                type="password"
                id="enrollment-code"
                name="enrollment_code"
                autocomplete="off"
                autocorrect="off"
                autocapitalize="none"
                spellcheck="false"
                placeholder="Paste your enrollment code here"
                aria-describedby="enroll-hint"
              >
              <button type="button" id="toggle-code-btn" aria-pressed="false" aria-label="Show enrollment code">Show</button>
            </div>
            <span id="enroll-hint" class="hint">Memory-only (never saved to disk). Needed once for Device 2 &amp; Device 3.</span>
          </div>
        </div>

        <div class="actions-bar">
          <div class="actions-group">
            <button type="submit" class="primary" id="connect-all-btn">Connect / Enroll All Devices</button>
            <button type="button" id="refresh-all-btn">Refresh Status</button>
            <button type="button" class="danger" id="stop-all-btn">Stop All Providers</button>
          </div>
          <label class="checkbox-inline" for="auto-refresh-chk">
            <input type="checkbox" id="auto-refresh-chk" checked>
            <span>Auto-refresh every 10s</span>
          </label>
        </div>
      </form>
    </section>

    <div id="status-banner" class="banner" role="status" aria-live="polite">
      <span id="banner-text">Loading AWS devices…</span>
      <span id="last-updated" class="hint"></span>
    </div>

    <section class="summary-strip" aria-label="Fleet Totals">
      <div class="stat-box">
        <div class="stat-label">Online &amp; Running</div>
        <div class="stat-value" id="stat-running">—</div>
      </div>
      <div class="stat-box">
        <div class="stat-label">Enrolled Devices</div>
        <div class="stat-value" id="stat-enrolled">—</div>
      </div>
      <div class="stat-box">
        <div class="stat-label">Combined RAM</div>
        <div class="stat-value" id="stat-ram">—</div>
      </div>
      <div class="stat-box">
        <div class="stat-label">Active Docker Jobs</div>
        <div class="stat-value" id="stat-containers">—</div>
      </div>
    </section>

    <main id="cards-grid" class="cards-grid" aria-label="AWS Provider Devices"></main>
  </div>

  <!-- Logs Modal -->
  <dialog id="logs-dialog" aria-labelledby="logs-dialog-title">
    <div class="dialog-head">
      <h2 id="logs-dialog-title">Device Logs</h2>
      <button type="button" class="compact" id="close-logs-btn">Close</button>
    </div>
    <pre id="logs-dialog-content" class="dialog-log"></pre>
  </dialog>

  <!-- Add / Edit Device Modal -->
  <dialog id="device-dialog" aria-labelledby="device-dialog-title">
    <div class="dialog-head">
      <h2 id="device-dialog-title">Add / Edit AWS Device</h2>
      <button type="button" class="compact" id="close-device-btn">Close</button>
    </div>
    <form id="device-form" method="POST" action="/api/devices">
      <input type="hidden" id="edit-device-id" name="id" value="">
      <div class="field" style="margin-block-end: 0.85rem;">
        <label for="dev-name">Device Name</label>
        <input type="text" id="dev-name" name="name" placeholder="e.g. AWS Device 4" required>
      </div>
      <div class="field" style="margin-block-end: 0.85rem;">
        <label for="dev-ip">Public IPv4 Address</label>
        <input type="text" id="dev-ip" name="ip" placeholder="e.g. 203.0.113.11" autocorrect="off" autocapitalize="none" spellcheck="false" required>
        <span class="hint">Update this whenever AWS assigns a new Public IP after Stop/Start.</span>
      </div>
      <div class="field" style="margin-block-end: 1rem;">
        <label for="dev-user">SSH Username</label>
        <input type="text" id="dev-user" name="user" value="ubuntu" autocorrect="off" autocapitalize="none" spellcheck="false" required>
      </div>
      <div class="actions-group" style="justify-content: flex-end;">
        <button type="button" class="danger" id="delete-device-btn" hidden>Remove Device</button>
        <button type="submit" class="primary">Save Device</button>
      </div>
    </form>
  </dialog>

  <script>
    const state = { devices: [], busy: false, timer: null };

    const grid = document.getElementById("cards-grid");
    const bannerText = document.getElementById("banner-text");
    const lastUpdated = document.getElementById("last-updated");
    const coordInput = document.getElementById("coordinator-url");
    const codeInput = document.getElementById("enrollment-code");
    const toggleCodeBtn = document.getElementById("toggle-code-btn");
    const fleetForm = document.getElementById("fleet-form");
    const connectAllBtn = document.getElementById("connect-all-btn");
    const refreshAllBtn = document.getElementById("refresh-all-btn");
    const stopAllBtn = document.getElementById("stop-all-btn");
    const autoRefreshChk = document.getElementById("auto-refresh-chk");

    const logsDialog = document.getElementById("logs-dialog");
    const logsTitle = document.getElementById("logs-dialog-title");
    const logsContent = document.getElementById("logs-dialog-content");
    const deviceDialog = document.getElementById("device-dialog");
    const deviceForm = document.getElementById("device-form");
    const deleteDeviceBtn = document.getElementById("delete-device-btn");

    function setBanner(msg) {
      bannerText.textContent = msg;
    }

    async function apiPost(url, payload = {}) {
      const res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      return data;
    }

    function updateSummary(devices) {
      const total = devices.length;
      const running = devices.filter(d => d.running).length;
      const enrolled = devices.filter(d => d.enrolled).length;
      const totalRam = devices.reduce((acc, d) => acc + (Number(d.ram_total_gb) || 0), 0);
      const totalContainers = devices.reduce((acc, d) => acc + ((d.containers && d.containers.length) || 0), 0);

      document.getElementById("stat-running").textContent = `${running} / ${total}`;
      document.getElementById("stat-enrolled").textContent = `${enrolled} / ${total}`;
      document.getElementById("stat-ram").textContent = `${totalRam.toFixed(1)} GB`;
      document.getElementById("stat-containers").textContent = String(totalContainers);
    }

    function el(tag, props = {}, children = []) {
      const node = document.createElement(tag);
      for (const [k, v] of Object.entries(props)) {
        if (k === "className") node.className = v;
        else if (k === "textContent") node.textContent = v;
        else node.setAttribute(k, v);
      }
      for (const child of children) {
        if (typeof child === "string") node.appendChild(document.createTextNode(child));
        else if (child) node.appendChild(child);
      }
      return node;
    }

    function renderCards(devices) {
      state.devices = devices;
      updateSummary(devices);
      grid.replaceChildren();

      for (const dev of devices) {
        let badgeClass = "err";
        let badgeLabel = "● Unreachable";
        if (dev.reachable) {
          if (dev.running && dev.enrolled) {
            badgeClass = "ok";
            badgeLabel = "● Connected & Running";
          } else if (dev.running && !dev.enrolled) {
            badgeClass = "warn";
            badgeLabel = "● Running (Needs Enroll)";
          } else if (dev.enrolled) {
            badgeClass = "warn";
            badgeLabel = "○ Stopped (Enrolled)";
          } else {
            badgeClass = "warn";
            badgeLabel = "○ Ready (Not Enrolled)";
          }
        }

        const head = el("div", { className: "card-head" }, [
          el("div", {}, [
            el("h3", { className: "card-title", textContent: dev.name }),
            el("div", {
              className: "card-sub",
              textContent: `${dev.ip}${dev.private_ip ? " · LAN " + dev.private_ip : ""}${dev.ssh_ms ? " · " + dev.ssh_ms + "ms" : ""}`,
            }),
          ]),
          el("span", { className: `badge ${badgeClass}`, textContent: badgeLabel }),
        ]);

        const card = el("article", { className: "card" }, [head]);

        if (!dev.reachable) {
          card.appendChild(
            el("div", { className: "containers-box" }, [
              el("strong", { textContent: "SSH Connection Error" }),
              el("div", { className: "container-item", textContent: dev.error || "Instance unreachable (is it Stopped in AWS?)" }),
            ])
          );
        } else {
          const meta = el("div", { className: "meta-grid" }, [
            el("div", {}, [
              el("div", { className: "meta-key", textContent: "Node ID" }),
              el("div", { className: "meta-val", textContent: dev.node_id || "Not enrolled yet" }),
            ]),
            el("div", {}, [
              el("div", { className: "meta-key", textContent: "Git / Petals Image" }),
              el("div", { className: "meta-val", textContent: `${dev.git_commit || "?"} · ${dev.petals_ready ? "Image Ready" : "Not Built"}` }),
            ]),
          ]);
          card.appendChild(meta);

          const meters = el("div", { className: "meter-group" }, [
            el("div", { className: "meter-row" }, [
              el("div", { className: "meter-label" }, [
                el("span", { textContent: `RAM (${dev.ram_used_gb} / ${dev.ram_total_gb} GB)` }),
                el("span", { textContent: `${dev.ram_pct}%` }),
              ]),
              el("progress", { max: "100", value: String(dev.ram_pct || 0) }),
            ]),
            el("div", { className: "meter-row" }, [
              el("div", { className: "meter-label" }, [
                el("span", { textContent: `Disk (${dev.disk_free_gb} GB free of ${dev.disk_total_gb} GB)` }),
                el("span", { textContent: `${dev.disk_pct}%` }),
              ]),
              el("progress", { max: "100", value: String(dev.disk_pct || 0) }),
            ]),
            el("div", { className: "meter-label" }, [
              el("span", { textContent: `CPU: ${dev.cpu_cores} vCPU` }),
              el("span", { textContent: `Load (1m): ${dev.load_1m}` }),
            ]),
          ]);
          card.appendChild(meters);

          const cBox = el("div", { className: "containers-box" }, [
            el("strong", { textContent: `Running Docker Containers (${(dev.containers || []).length})` }),
          ]);
          if (dev.containers && dev.containers.length > 0) {
            for (const c of dev.containers) {
              cBox.appendChild(el("div", { className: "container-item", textContent: `${c.name} (${c.image}) — ${c.status}` }));
            }
          } else {
            cBox.appendChild(el("div", { className: "container-item", textContent: "Idle — waiting for inference jobs" }));
          }
          card.appendChild(cBox);

          card.appendChild(
            el("pre", {
              className: "log-preview",
              textContent: dev.log_tail || "(No provider log output yet)",
            })
          );
        }

        const startBtn = el("button", {
          type: "button",
          className: "compact primary",
          textContent: dev.running ? "Restart" : (dev.enrolled ? "Start" : "Enroll & Start"),
        });
        startBtn.addEventListener("click", () => runDeviceAction(dev, "start"));

        const stopBtn = el("button", { type: "button", className: "compact", textContent: "Stop" });
        stopBtn.addEventListener("click", () => runDeviceAction(dev, "stop"));

        const logsBtn = el("button", { type: "button", className: "compact", textContent: "Logs" });
        logsBtn.addEventListener("click", () => {
          logsTitle.textContent = `${dev.name} (${dev.ip}) · /tmp/provider.log`;
          logsContent.textContent = dev.log_tail || "(Log is empty)";
          logsDialog.showModal();
        });

        const editBtn = el("button", { type: "button", className: "compact", textContent: "Edit IP" });
        editBtn.addEventListener("click", () => openDeviceModal(dev));

        const updateBtn = el("button", { type: "button", className: "compact", textContent: "Git Pull" });
        updateBtn.addEventListener("click", () => runDeviceAction(dev, "update"));

        const resetBtn = el("button", { type: "button", className: "compact danger", textContent: "Reset ID" });
        resetBtn.addEventListener("click", () => {
          if (confirm(`Clear saved Node ID on ${dev.name}? You will need the Enrollment Code to re-enroll it.`)) {
            runDeviceAction(dev, "reset-id");
          }
        });

        card.appendChild(el("div", { className: "card-actions" }, [startBtn, stopBtn, logsBtn, editBtn, updateBtn, resetBtn]));
        grid.appendChild(card);
      }
    }

    async function refreshAll(silent = false) {
      if (state.busy) return;
      if (!silent) setBanner("Polling all AWS devices over SSH…");
      try {
        const res = await fetch("/api/status");
        const data = await res.json();
        renderCards(data.devices || []);
        lastUpdated.textContent = `Updated ${new Date().toLocaleTimeString()}`;
        if (!silent) setBanner("All devices refreshed.");
      } catch (err) {
        setBanner(`Refresh failed: ${err.message}`);
      }
    }

    async function runDeviceAction(dev, action) {
      if (state.busy) return;
      state.busy = true;
      setBanner(`Running "${action}" on ${dev.name} (${dev.ip})…`);
      try {
        const payload = {
          id: dev.id,
          coordinator_url: coordInput.value.trim(),
          enrollment_code: codeInput.value.trim(),
        };
        const res = await apiPost(`/api/device/${action}`, payload);
        const updated = state.devices.map(d => (d.id === dev.id ? res.device : d));
        renderCards(updated);
        if (res.device.action_error) {
          setBanner(`${dev.name}: ${res.device.action_error}`);
        } else {
          setBanner(`${dev.name}: "${action}" completed.`);
        }
      } catch (err) {
        setBanner(`Action failed on ${dev.name}: ${err.message}`);
      } finally {
        state.busy = false;
      }
    }

    fleetForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (state.busy) return;
      state.busy = true;
      connectAllBtn.disabled = true;
      setBanner("Connecting & enrolling all AWS devices in parallel (takes ~10s)…");
      try {
        const res = await apiPost("/api/connect-all", {
          coordinator_url: coordInput.value.trim(),
          enrollment_code: codeInput.value.trim(),
        });
        renderCards(res.devices || []);
        const enrolledCount = (res.devices || []).filter(d => d.enrolled && d.running).length;
        setBanner(`Done! ${enrolledCount} / ${(res.devices || []).length} devices running & enrolled.`);
      } catch (err) {
        setBanner(`Connect All failed: ${err.message}`);
      } finally {
        state.busy = false;
        connectAllBtn.disabled = false;
      }
    });

    stopAllBtn.addEventListener("click", async () => {
      if (state.busy) return;
      state.busy = true;
      stopAllBtn.disabled = true;
      setBanner("Stopping providers on all AWS devices…");
      try {
        const res = await apiPost("/api/stop-all", {});
        renderCards(res.devices || []);
        setBanner("Stopped providers on all AWS devices.");
      } catch (err) {
        setBanner(`Stop All failed: ${err.message}`);
      } finally {
        state.busy = false;
        stopAllBtn.disabled = false;
      }
    });

    refreshAllBtn.addEventListener("click", () => refreshAll(false));

    toggleCodeBtn.addEventListener("click", () => {
      const showing = codeInput.type === "text";
      codeInput.type = showing ? "password" : "text";
      toggleCodeBtn.textContent = showing ? "Show" : "Hide";
      toggleCodeBtn.setAttribute("aria-pressed", String(!showing));
      toggleCodeBtn.setAttribute("aria-label", showing ? "Show enrollment code" : "Hide enrollment code");
    });

    document.getElementById("close-logs-btn").addEventListener("click", () => logsDialog.close());
    document.getElementById("close-device-btn").addEventListener("click", () => deviceDialog.close());

    function openDeviceModal(dev = null) {
      document.getElementById("edit-device-id").value = dev ? dev.id : "";
      document.getElementById("dev-name").value = dev ? dev.name : `AWS Device ${state.devices.length + 1}`;
      document.getElementById("dev-ip").value = dev ? dev.ip : "";
      document.getElementById("dev-user").value = dev ? (dev.user || "ubuntu") : "ubuntu";
      document.getElementById("device-dialog-title").textContent = dev ? `Edit ${dev.name}` : "Add New AWS Device";
      deleteDeviceBtn.hidden = !dev;
      deviceDialog.showModal();
    }

    document.getElementById("add-device-btn").addEventListener("click", () => openDeviceModal(null));

    deviceForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await apiPost("/api/devices/save", {
          id: document.getElementById("edit-device-id").value.trim(),
          name: document.getElementById("dev-name").value.trim(),
          ip: document.getElementById("dev-ip").value.trim(),
          user: document.getElementById("dev-user").value.trim() || "ubuntu",
        });
        deviceDialog.close();
        await refreshAll(false);
      } catch (err) {
        setBanner(`Save failed: ${err.message}`);
      }
    });

    deleteDeviceBtn.addEventListener("click", async () => {
      const id = document.getElementById("edit-device-id").value.trim();
      if (!id) return;
      try {
        await apiPost("/api/devices/delete", { id });
        deviceDialog.close();
        await refreshAll(false);
      } catch (err) {
        setBanner(`Delete failed: ${err.message}`);
      }
    });

    function setupTimer() {
      if (state.timer) clearInterval(state.timer);
      if (autoRefreshChk.checked) {
        state.timer = setInterval(() => refreshAll(true), 10000);
      }
    }

    autoRefreshChk.addEventListener("change", setupTimer);

    refreshAll(false);
    setupTimer();
  </script>
</body>
</html>
"""


class PortalHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        # Keep daemon console clean
        pass

    def _send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0 or length > 1024 * 64:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            body = HTML_PAGE.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/status":
            devices = load_devices()
            with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(devices))) as pool:
                results = list(pool.map(probe_device, devices))
            self._send_json({"devices": results})
            return

        self._send_json({"error": "Not found"}, status=404)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            body = self._read_json()
        except Exception as exc:
            self._send_json({"error": f"Invalid JSON: {exc}"}, status=400)
            return

        if path == "/api/connect-all":
            devices = load_devices()
            coord = str(body.get("coordinator_url") or DEFAULT_COORDINATOR_URL).strip()
            code = str(body.get("enrollment_code") or "").strip()
            with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(devices))) as pool:
                results = list(pool.map(lambda d: start_device_provider(d, coord, code), devices))
            self._send_json({"devices": results})
            return

        if path == "/api/stop-all":
            devices = load_devices()
            with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(devices))) as pool:
                results = list(pool.map(stop_device_provider, devices))
            self._send_json({"devices": results})
            return

        if path.startswith("/api/device/"):
            action = path.split("/")[-1]
            dev_id = str(body.get("id") or "")
            devices = load_devices()
            dev = next((d for d in devices if d["id"] == dev_id), None)
            if not dev:
                self._send_json({"error": "Device not found"}, status=404)
                return
            if action == "start":
                coord = str(body.get("coordinator_url") or DEFAULT_COORDINATOR_URL).strip()
                code = str(body.get("enrollment_code") or "").strip()
                result = start_device_provider(dev, coord, code)
            elif action == "stop":
                result = stop_device_provider(dev)
            elif action == "reset-id":
                result = reset_device_identity(dev)
            elif action == "update":
                result = update_device_runtime(dev)
            else:
                self._send_json({"error": f"Unknown action: {action}"}, status=400)
                return
            self._send_json({"device": result})
            return

        if path == "/api/devices/save":
            name = str(body.get("name") or "").strip()[:60]
            ip = str(body.get("ip") or "").strip()
            user = str(body.get("user") or "ubuntu").strip()
            dev_id = str(body.get("id") or "").strip()
            if not name or not IP_RE.match(ip) or not USER_RE.match(user):
                self._send_json({"error": "Invalid device name, IP, or SSH username"}, status=400)
                return
            devices = load_devices()
            if dev_id:
                for d in devices:
                    if d["id"] == dev_id:
                        d["name"] = name
                        d["ip"] = ip
                        d["user"] = user
                        break
            else:
                new_id = f"device-{int(time.time())}"
                devices.append({"id": new_id, "name": name, "ip": ip, "user": user})
            save_devices(devices)
            self._send_json({"devices": devices})
            return

        if path == "/api/devices/delete":
            dev_id = str(body.get("id") or "").strip()
            devices = [d for d in load_devices() if d["id"] != dev_id]
            save_devices(devices)
            self._send_json({"devices": devices})
            return

        self._send_json({"error": "Not found"}, status=404)


def main() -> None:
    load_devices()
    server = ThreadingHTTPServer((HOST, PORT), PortalHandler)
    url = f"http://{HOST}:{PORT}"
    print(f"ComputeTorrent AWS Fleet Portal running at {url}", flush=True)
    if "--open" in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
