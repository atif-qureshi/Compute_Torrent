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
import secrets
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
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
# New for every start and written only into the portal's own page. Other websites cannot
# read that page, so they cannot send commands to the devices.
SESSION_TOKEN = secrets.token_urlsafe(32)
# Device keys are remembered at the first connection and checked at every later one.
KNOWN_HOSTS_FILE = Path.home() / ".ssh" / "computetorrent_known_hosts"
TOOLS_DIR = Path(__file__).resolve().parent
DEVICES_FILE = TOOLS_DIR / "aws_fleet_devices.json"
DEFAULT_COORDINATOR_URL = "ws://54.252.145.14:8001/ws/seeder"
DEFAULT_DASHBOARD_URL = "http://54.252.145.14:3002"

DEFAULT_DEVICES = [
    {"id": "device-1", "name": "AWS Device 1", "ip": "203.0.113.11", "user": "ubuntu"},
    {"id": "device-2", "name": "AWS Device 2", "ip": "203.0.113.12", "user": "ubuntu"},
    {"id": "device-3", "name": "AWS Device 3", "ip": "203.0.113.13", "user": "ubuntu"},
]

DEVICES_LOCK = threading.Lock()
IP_RE = re.compile(r"^[a-zA-Z0-9.\-]{3,128}$")
USER_RE = re.compile(r"^[a-zA-Z0-9._\-]{1,64}$")


def resolve_ssh_keys() -> list[Path]:
    """Every ct-key*.pem, so that devices of different AWS accounts can use different keys.

    ssh offers them in turn. Keys found outside ~/.ssh are copied there once.
    """
    ssh_dir = Path.home() / ".ssh"
    found: dict[str, Path] = {}
    for folder in (ssh_dir, Path(r"D:\pem_key"), Path(r"D:\downloads"), Path.home() / "Downloads"):
        for path in sorted(folder.glob("ct-key*.pem")) if folder.is_dir() else []:
            if path.name in found or not path.is_file():
                continue
            # Ensure Windows OpenSSH strict permissions on user .ssh copy
            if folder != ssh_dir and os.name == "nt":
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
                path = target
            found[path.name] = path
    # ct-key.pem first. A server refuses the login after six wrong keys.
    return sorted(found.values(), key=lambda p: (p.name != "ct-key.pem", p.name))[:5]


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
    keys = resolve_ssh_keys()
    if not keys:
        return False, "", f"No SSH key found. Save it as {Path.home() / '.ssh' / 'ct-key.pem'}"
    cmd = [
        "ssh",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", f'UserKnownHostsFile="{KNOWN_HOSTS_FILE.as_posix()}"',
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=6",
        "-o", "LogLevel=ERROR",
        "-o", "IdentitiesOnly=yes",
        *(arg for key in keys for arg in ("-i", str(key))),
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
        if "REMOTE HOST IDENTIFICATION HAS CHANGED" in err or "Host key verification failed" in err:
            err = (f"The device at {ip} has a different identity than before. If AWS gave this IP to a new "
                   f"device, run: ssh-keygen -R {ip} -f \"{KNOWN_HOSTS_FILE}\"")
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
    # The operator chose this address here, so the device may use it even without TLS.
    host = urlparse((coordinator_url or DEFAULT_COORDINATOR_URL).strip()).hostname or ""
    host_b64 = base64.b64encode(host.encode("utf-8")).decode("ascii")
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

# Nobody can press Confirm on a device without a screen. Its owner started this
# runner, so the saved limits count as confirmed. They are logged here, and the app
# still checks them when a job starts.
def _confirm(app, limits, on_confirm, on_cancel):
    print("RENT_CONFIRMED", limits.text, *limits.notes, sep=" | ", flush=True)
    on_confirm()

production_seeder.ui.confirm_sharing = _confirm
production_seeder.ui.rent_warning = lambda app, text: None  # _watch_rent logs it.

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
    if app.connection_thread is None:
        print("AUTO_CONNECT_FAILED", app.connection_error.cget("text"), flush=True)

_logged = [None]
def _watch_rent():
    text = (getattr(app.petals, "rent", None) or {{}}).get("text")
    if text and text != _logged[0]:
        print("RENT_CHECK", text, flush=True)
    _logged[0] = text
    app.after(2000, _watch_rent)

def _report():
    print(
        f"STATUS state={{app.connection_state}} node_id={{app.node_id or 'none'}} note={{app.connection_note}}",
        flush=True,
    )

app.after(2000, _auto)
app.after(2000, _watch_rent)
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
export COMPUTETORRENT_PLAINTEXT_COORDINATORS="$(printf '%s' "{host_b64}" | base64 -d)"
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
    # Code, runtime image and running app must change together: the container gets
    # layer_server.py from the folder, but model_adapter.py from the image.
    script = r"""
set -e
cd ~/Compute_Torrent
git fetch origin main
if pgrep -f "auto_connect_provider.py|production_seeder.py" >/dev/null; then echo "WAS_RUNNING"; fi
pkill -f auto_connect_provider.py 2>/dev/null || true
pkill -f production_seeder.py 2>/dev/null || true
docker ps -aq --filter label=computetorrent.role=layer-provider | xargs -r docker rm -f >/dev/null
git reset --hard origin/main
git lfs pull
cd ~/Compute_Torrent/08-provider-node/05-desktop-app-shell
~/ct-venv/bin/python -c "from pathlib import Path; from petals_control import PetalsControl; c = PetalsControl(Path.home() / '.local/share/ComputeTorrent'); img = c.install_runtime('cpu'); print('RUNTIME_OK:', img[:16])"
"""
    ok, out, err = run_ssh_script(device["ip"], device.get("user", "ubuntu"), script, timeout=900)
    was_running = "WAS_RUNNING" in out
    if ok and was_running:
        return start_device_provider(device)  # Keeps the saved address, identity and limits.
    status = probe_device(device)
    status["action_ok"] = ok
    if not ok:
        stopped = "Provider is stopped; update again, then connect. " if was_running else ""
        status["action_error"] = stopped + (err or out).strip()[-400:]
    return status


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="dark light">
  <title>ComputeTorrent · AWS Fleet Command Center</title>
  <style>
    :root {
      --bg: #070b14;
      --bg-glow-1: rgba(99, 102, 241, 0.14);
      --bg-glow-2: rgba(14, 165, 233, 0.10);
      --surface: rgba(15, 23, 42, 0.86);
      --surface-solid: #0f172a;
      --surface-alt: rgba(30, 41, 59, 0.72);
      --surface-hover: rgba(51, 65, 85, 0.55);
      --border: rgba(148, 163, 184, 0.16);
      --border-strong: rgba(148, 163, 184, 0.28);
      --text: #f1f5f9;
      --text-soft: #cbd5e1;
      --muted: #94a3b8;
      --brand: #6366f1;
      --brand-2: #38bdf8;
      --brand-soft: rgba(99, 102, 241, 0.16);
      --brand-contrast: #ffffff;
      --ok: #34d399;
      --ok-soft: rgba(52, 211, 153, 0.14);
      --warn: #fbbf24;
      --warn-soft: rgba(251, 191, 36, 0.14);
      --err: #fb7185;
      --err-soft: rgba(251, 113, 133, 0.14);
      --shadow: 0 12px 32px rgba(2, 6, 23, 0.45);
      --shadow-sm: 0 4px 14px rgba(2, 6, 23, 0.28);
      --term-bg: #050811;
      --term-text: #cbd5e1;
      --radius: 16px;
      --radius-sm: 10px;
    }

    html[data-theme="light"] {
      --bg: #f1f5f9;
      --bg-glow-1: rgba(79, 70, 229, 0.08);
      --bg-glow-2: rgba(14, 165, 233, 0.07);
      --surface: rgba(255, 255, 255, 0.92);
      --surface-solid: #ffffff;
      --surface-alt: #f8fafc;
      --surface-hover: #eef2ff;
      --border: rgba(15, 23, 42, 0.10);
      --border-strong: rgba(15, 23, 42, 0.20);
      --text: #0f172a;
      --text-soft: #334155;
      --muted: #64748b;
      --brand: #4f46e5;
      --brand-2: #0284c7;
      --brand-soft: rgba(79, 70, 229, 0.10);
      --brand-contrast: #ffffff;
      --ok: #059669;
      --ok-soft: rgba(5, 150, 105, 0.12);
      --warn: #d97706;
      --warn-soft: rgba(217, 119, 6, 0.12);
      --err: #e11d48;
      --err-soft: rgba(225, 29, 72, 0.10);
      --shadow: 0 10px 28px rgba(15, 23, 42, 0.08);
      --shadow-sm: 0 2px 10px rgba(15, 23, 42, 0.05);
      --term-bg: #0b1120;
      --term-text: #dbeafe;
    }

    *, *::before, *::after { box-sizing: border-box; }

    body {
      margin: 0;
      min-height: 100vh;
      font-family: "Inter", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      line-height: 1.45;
      color: var(--text);
      background-color: var(--bg);
      background-image:
        radial-gradient(ellipse 80% 50% at 15% -10%, var(--bg-glow-1), transparent 60%),
        radial-gradient(ellipse 70% 45% at 88% -5%, var(--bg-glow-2), transparent 55%);
      background-attachment: fixed;
      padding: 1.4rem 1.25rem 2.5rem;
    }

    .container {
      max-width: 1360px;
      margin-inline: auto;
    }

    /* Header */
    header {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 1rem;
      margin-block-end: 1.25rem;
      padding-bottom: 1rem;
      border-bottom: 1px solid var(--border);
    }

    .brand-block {
      display: flex;
      align-items: center;
      gap: 0.85rem;
    }

    .brand-logo {
      width: 44px;
      height: 44px;
      border-radius: 12px;
      background: linear-gradient(135deg, var(--brand), var(--brand-2));
      display: grid;
      place-items: center;
      color: #fff;
      box-shadow: 0 8px 20px rgba(99, 102, 241, 0.35);
      flex-shrink: 0;
    }

    .title-wrap h1 {
      margin: 0;
      font-size: 1.35rem;
      font-weight: 700;
      letter-spacing: -0.025em;
      display: flex;
      align-items: center;
      gap: 0.55rem;
      flex-wrap: wrap;
    }

    .env-chip {
      font-size: 0.7rem;
      font-weight: 700;
      letter-spacing: 0.06em;
      text-transform: uppercase;
      padding: 0.2rem 0.55rem;
      border-radius: 999px;
      background: var(--brand-soft);
      color: var(--brand-2);
      border: 1px solid color-mix(in srgb, var(--brand) 35%, transparent);
    }

    .title-wrap p {
      margin: 0.15rem 0 0;
      color: var(--muted);
      font-size: 0.86rem;
    }

    .header-links {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.55rem;
    }

    /* Buttons & Links */
    button, .pill-link {
      font: inherit;
      font-size: 0.85rem;
      font-weight: 600;
      min-height: 38px;
      padding: 0.45rem 0.9rem;
      border-radius: var(--radius-sm);
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      text-decoration: none;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 0.42rem;
      white-space: nowrap;
      transition: transform 0.12s ease, border-color 0.15s ease, background-color 0.15s ease, box-shadow 0.15s ease;
    }

    button:hover:not(:disabled), .pill-link:hover {
      border-color: var(--border-strong);
      background: var(--surface-hover);
      transform: translateY(-1px);
    }

    button:active:not(:disabled) { transform: translateY(0); }
    button:disabled { opacity: 0.52; cursor: progress; transform: none; }

    button.primary {
      background: linear-gradient(135deg, var(--brand), #4f46e5);
      color: var(--brand-contrast);
      border-color: transparent;
      box-shadow: 0 4px 14px rgba(99, 102, 241, 0.32);
    }

    button.primary:hover:not(:disabled) {
      filter: brightness(1.08);
      box-shadow: 0 6px 18px rgba(99, 102, 241, 0.42);
    }

    button.soft-brand {
      background: var(--brand-soft);
      color: var(--text);
      border-color: color-mix(in srgb, var(--brand) 35%, var(--border));
    }

    button.danger {
      color: var(--err);
      background: var(--err-soft);
      border-color: color-mix(in srgb, var(--err) 35%, transparent);
    }

    button.danger:hover:not(:disabled) {
      background: color-mix(in srgb, var(--err) 22%, transparent);
      border-color: color-mix(in srgb, var(--err) 55%, transparent);
    }

    button.compact {
      min-height: 33px;
      padding: 0.3rem 0.65rem;
      font-size: 0.78rem;
      border-radius: 8px;
    }

    button.icon-btn {
      padding: 0.45rem 0.65rem;
    }

    input:focus-visible, button:focus-visible, a:focus-visible {
      outline: 2px solid var(--brand-2);
      outline-offset: 2px;
    }

    /* Summary KPI Strip */
    .summary-strip {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
      gap: 0.85rem;
      margin-block-end: 1.15rem;
    }

    .stat-box {
      background: var(--surface);
      backdrop-filter: blur(12px);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 0.95rem 1.1rem;
      box-shadow: var(--shadow-sm);
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 0.75rem;
    }

    .stat-label {
      font-size: 0.73rem;
      font-weight: 700;
      color: var(--muted);
      text-transform: uppercase;
      letter-spacing: 0.06em;
    }

    .stat-value {
      font-size: 1.45rem;
      font-weight: 800;
      letter-spacing: -0.03em;
      margin-block-start: 0.15rem;
    }

    .stat-sub {
      font-size: 0.76rem;
      color: var(--muted);
      margin-top: 0.15rem;
    }

    .stat-icon {
      width: 40px;
      height: 40px;
      border-radius: 11px;
      display: grid;
      place-items: center;
      flex-shrink: 0;
    }

    .stat-icon.ok { background: var(--ok-soft); color: var(--ok); }
    .stat-icon.brand { background: var(--brand-soft); color: var(--brand-2); }
    .stat-icon.warn { background: var(--warn-soft); color: var(--warn); }

    /* Control Deck */
    .panel {
      background: var(--surface);
      backdrop-filter: blur(14px);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 1.1rem 1.25rem;
      margin-block-end: 1.1rem;
      box-shadow: var(--shadow-sm);
    }

    .control-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
      gap: 1rem;
      align-items: end;
    }

    .field {
      display: flex;
      flex-direction: column;
      gap: 0.32rem;
    }

    .field label {
      font-size: 0.8rem;
      font-weight: 600;
      color: var(--text-soft);
    }

    .hint {
      font-size: 0.75rem;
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
      font-size: 0.88rem;
      min-height: 40px;
      padding: 0.45rem 0.75rem;
      border-radius: var(--radius-sm);
      border: 1px solid var(--border);
      background: var(--surface-alt);
      color: var(--text);
      transition: border-color 0.15s ease, box-shadow 0.15s ease;
    }

    input[type="text"]:focus,
    input[type="password"]:focus,
    input[type="url"]:focus {
      border-color: var(--brand);
      box-shadow: 0 0 0 3px var(--brand-soft);
      outline: none;
    }

    .actions-bar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 0.75rem;
      margin-block-start: 0.95rem;
      padding-block-start: 0.9rem;
      border-top: 1px solid var(--border);
    }

    .actions-group {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.5rem;
    }

    .checkbox-inline {
      display: inline-flex;
      align-items: center;
      gap: 0.45rem;
      font-size: 0.82rem;
      color: var(--text-soft);
      padding: 0.35rem 0.7rem;
      border-radius: 999px;
      background: var(--surface-alt);
      border: 1px solid var(--border);
      cursor: pointer;
      user-select: none;
    }

    .checkbox-inline input[type="checkbox"] {
      width: 0.95rem;
      height: 0.95rem;
      accent-color: var(--brand);
      margin: 0;
    }

    /* Toolbar: Filters + Status Banner */
    .fleet-toolbar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 0.75rem;
      margin-block-end: 1rem;
    }

    .filter-pills {
      display: inline-flex;
      flex-wrap: wrap;
      gap: 0.35rem;
      padding: 0.25rem;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
    }

    .filter-pill {
      min-height: 30px;
      padding: 0.25rem 0.75rem;
      font-size: 0.78rem;
      font-weight: 600;
      border-radius: 8px;
      border: 1px solid transparent;
      background: transparent;
      color: var(--muted);
    }

    .filter-pill:hover { transform: none; color: var(--text); background: var(--surface-alt); }
    .filter-pill.active {
      background: var(--brand);
      color: #fff;
      box-shadow: 0 2px 8px rgba(99, 102, 241, 0.3);
    }

    .banner {
      flex: 1 1 320px;
      padding: 0.52rem 0.85rem;
      border-radius: 12px;
      border: 1px solid var(--border);
      background: var(--surface);
      font-size: 0.83rem;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 0.75rem;
    }

    .banner-left {
      display: inline-flex;
      align-items: center;
      gap: 0.5rem;
      min-width: 0;
    }

    .spinner {
      width: 14px;
      height: 14px;
      border: 2px solid var(--border-strong);
      border-top-color: var(--brand-2);
      border-radius: 50%;
      animation: spin 0.75s linear infinite;
      flex-shrink: 0;
      display: none;
    }

    .banner.loading .spinner { display: inline-block; }

    @keyframes spin { to { transform: rotate(360deg); } }

    /* Cards Grid */
    .cards-grid {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(365px, 1fr));
      gap: 1rem;
    }

    .card {
      position: relative;
      background: var(--surface);
      backdrop-filter: blur(12px);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 1.05rem 1.1rem 1rem;
      display: flex;
      flex-direction: column;
      gap: 0.85rem;
      box-shadow: var(--shadow-sm);
      overflow: hidden;
      transition: transform 0.16s ease, border-color 0.18s ease, box-shadow 0.18s ease;
    }

    .card::before {
      content: "";
      position: absolute;
      inset: 0 0 auto 0;
      height: 3px;
      background: var(--border);
    }

    .card.state-ok::before { background: linear-gradient(90deg, var(--ok), var(--brand-2)); }
    .card.state-warn::before { background: linear-gradient(90deg, var(--warn), #f97316); }
    .card.state-err::before { background: linear-gradient(90deg, var(--err), #f43f5e); }

    .card:hover {
      transform: translateY(-2px);
      border-color: var(--border-strong);
      box-shadow: var(--shadow);
    }

    .card-head {
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 0.6rem;
    }

    .card-title-wrap { min-width: 0; }

    .card-title {
      margin: 0;
      font-size: 1.04rem;
      font-weight: 700;
      letter-spacing: -0.015em;
      display: flex;
      align-items: center;
      gap: 0.45rem;
    }

    .card-sub {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.35rem;
      margin-block-start: 0.28rem;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.75rem;
      color: var(--muted);
    }

    .ip-chip {
      display: inline-flex;
      align-items: center;
      gap: 0.25rem;
      padding: 0.1rem 0.45rem;
      border-radius: 6px;
      background: var(--surface-alt);
      border: 1px solid var(--border);
      color: var(--text-soft);
      cursor: pointer;
      transition: border-color 0.15s ease, color 0.15s ease;
    }

    .ip-chip:hover { border-color: var(--brand-2); color: var(--brand-2); }

    .badge {
      display: inline-flex;
      align-items: center;
      gap: 0.38rem;
      padding: 0.24rem 0.62rem;
      border-radius: 999px;
      font-size: 0.73rem;
      font-weight: 700;
      border: 1px solid transparent;
      white-space: nowrap;
      flex-shrink: 0;
    }

    .badge-dot {
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: currentColor;
    }

    .badge.ok {
      color: var(--ok);
      background: var(--ok-soft);
      border-color: color-mix(in srgb, var(--ok) 35%, transparent);
    }

    .badge.ok .badge-dot {
      box-shadow: 0 0 0 0 color-mix(in srgb, var(--ok) 70%, transparent);
      animation: pulse-ok 2s infinite;
    }

    @keyframes pulse-ok {
      0% { box-shadow: 0 0 0 0 rgba(52, 211, 153, 0.55); }
      70% { box-shadow: 0 0 0 6px rgba(52, 211, 153, 0); }
      100% { box-shadow: 0 0 0 0 rgba(52, 211, 153, 0); }
    }

    .badge.warn {
      color: var(--warn);
      background: var(--warn-soft);
      border-color: color-mix(in srgb, var(--warn) 35%, transparent);
    }

    .badge.err {
      color: var(--err);
      background: var(--err-soft);
      border-color: color-mix(in srgb, var(--err) 35%, transparent);
    }

    .meta-grid {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 0.55rem;
    }

    .meta-tile {
      background: var(--surface-alt);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 0.5rem 0.65rem;
      min-width: 0;
    }

    .meta-key {
      color: var(--muted);
      font-size: 0.7rem;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.04em;
    }

    .meta-val {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.77rem;
      color: var(--text);
      margin-top: 0.15rem;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    /* Sleek Custom Resource Bars */
    .meter-group {
      display: flex;
      flex-direction: column;
      gap: 0.55rem;
    }

    .meter-row {
      display: flex;
      flex-direction: column;
      gap: 0.25rem;
    }

    .meter-label {
      display: flex;
      justify-content: space-between;
      align-items: center;
      font-size: 0.76rem;
      color: var(--muted);
    }

    .meter-label strong { color: var(--text-soft); font-weight: 600; }

    .bar-track {
      width: 100%;
      height: 7px;
      border-radius: 999px;
      background: var(--surface-alt);
      overflow: hidden;
      border: 1px solid var(--border);
    }

    .bar-fill {
      height: 100%;
      border-radius: 999px;
      background: linear-gradient(90deg, var(--brand), var(--brand-2));
      transition: width 0.35s ease;
    }

    .bar-fill.ok { background: linear-gradient(90deg, #10b981, #34d399); }
    .bar-fill.warn { background: linear-gradient(90deg, #f59e0b, #fbbf24); }
    .bar-fill.err { background: linear-gradient(90deg, #f43f5e, #fb7185); }

    .cpu-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      font-size: 0.76rem;
      color: var(--muted);
      padding-top: 0.1rem;
    }

    .containers-box {
      background: var(--surface-alt);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 0.55rem 0.7rem;
      font-size: 0.78rem;
    }

    .containers-box.err-box {
      background: var(--err-soft);
      border-color: color-mix(in srgb, var(--err) 30%, transparent);
    }

    .containers-box strong {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin-block-end: 0.28rem;
      font-size: 0.72rem;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: var(--muted);
    }

    .containers-box.err-box strong { color: var(--err); }

    .container-item {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.74rem;
      color: var(--text-soft);
      padding-block: 0.12rem;
      word-break: break-word;
    }

    /* Terminal Preview */
    .log-box {
      border-radius: 10px;
      overflow: hidden;
      border: 1px solid var(--border);
      background: var(--term-bg);
    }

    .log-box-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 0.3rem 0.65rem;
      background: rgba(255, 255, 255, 0.04);
      border-bottom: 1px solid rgba(255, 255, 255, 0.07);
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.7rem;
      color: #94a3b8;
    }

    .log-expand-btn {
      min-height: 22px;
      padding: 0.1rem 0.45rem;
      font-size: 0.68rem;
      background: rgba(255, 255, 255, 0.06);
      color: #cbd5e1;
      border: 1px solid rgba(255, 255, 255, 0.10);
      border-radius: 6px;
    }

    .log-expand-btn:hover { background: rgba(255, 255, 255, 0.14); transform: none; }

    .log-preview {
      color: var(--term-text);
      padding: 0.55rem 0.7rem;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.72rem;
      line-height: 1.4;
      height: 86px;
      overflow: auto;
      white-space: pre-wrap;
      word-break: break-word;
      margin: 0;
    }

    /* Organized 2-row Card Actions (no awkward orphan button) */
    .card-actions {
      display: flex;
      flex-direction: column;
      gap: 0.4rem;
      margin-block-start: auto;
      padding-block-start: 0.65rem;
      border-top: 1px solid var(--border);
    }

    .action-row {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 0.4rem;
    }

    .action-row button {
      width: 100%;
    }

    /* Dialogs */
    dialog {
      max-width: min(760px, 94vw);
      width: 100%;
      border-radius: var(--radius);
      border: 1px solid var(--border-strong);
      background: var(--surface-solid);
      color: var(--text);
      padding: 1.25rem;
      box-shadow: var(--shadow);
    }

    dialog::backdrop {
      background: rgba(2, 6, 23, 0.68);
      backdrop-filter: blur(4px);
    }

    .dialog-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 0.75rem;
      margin-block-end: 0.95rem;
      padding-bottom: 0.7rem;
      border-bottom: 1px solid var(--border);
    }

    .dialog-head h2 { margin: 0; font-size: 1.08rem; }

    .dialog-log {
      background: var(--term-bg);
      color: var(--term-text);
      padding: 0.9rem;
      border-radius: 10px;
      border: 1px solid var(--border);
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.79rem;
      line-height: 1.45;
      max-height: 62vh;
      overflow: auto;
      white-space: pre-wrap;
      word-break: break-word;
      margin: 0;
    }

    .bulk-ip-list {
      display: flex;
      flex-direction: column;
      gap: 0.65rem;
      margin-block-end: 1rem;
    }

    .bulk-ip-row {
      display: grid;
      grid-template-columns: 165px 1fr;
      gap: 0.65rem;
      align-items: center;
    }

    .bulk-ip-row label {
      font-size: 0.84rem;
      font-weight: 600;
      color: var(--text-soft);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .toast {
      position: fixed;
      right: 1.25rem;
      bottom: 1.25rem;
      background: var(--surface-solid);
      color: var(--text);
      border: 1px solid var(--border-strong);
      border-radius: 10px;
      padding: 0.6rem 0.95rem;
      font-size: 0.82rem;
      font-weight: 600;
      box-shadow: var(--shadow);
      opacity: 0;
      transform: translateY(10px);
      pointer-events: none;
      transition: opacity 0.2s ease, transform 0.2s ease;
      z-index: 50;
    }

    .toast.show { opacity: 1; transform: translateY(0); }

    .empty-state {
      grid-column: 1 / -1;
      text-align: center;
      padding: 2.5rem 1rem;
      color: var(--muted);
      background: var(--surface);
      border: 1px dashed var(--border-strong);
      border-radius: var(--radius);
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

    @media (max-width: 640px) {
      .cards-grid { grid-template-columns: 1fr; }
      .bulk-ip-row { grid-template-columns: 1fr; gap: 0.25rem; }
    }
  </style>
</head>
<body>
  <div class="container">
    <header>
      <div class="brand-block">
        <div class="brand-logo" aria-hidden="true">
          <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round">
            <rect x="2" y="3" width="20" height="6" rx="2"/>
            <rect x="2" y="15" width="20" height="6" rx="2"/>
            <line x1="6" y1="6" x2="6.01" y2="6"/>
            <line x1="6" y1="18" x2="6.01" y2="18"/>
            <line x1="12" y1="9" x2="12" y2="15"/>
          </svg>
        </div>
        <div class="title-wrap">
          <h1>
            ComputeTorrent Fleet Portal
            <span class="env-chip">AWS Testbed</span>
          </h1>
          <p>Monitor, deploy, and control all AWS EC2 provider nodes over parallel SSH.</p>
        </div>
      </div>

      <div class="header-links">
        <a class="pill-link" href="http://54.252.145.14:3002" target="_blank" rel="noopener">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>
          Live Portal
        </a>
        <button type="button" class="soft-brand" id="bulk-ip-btn">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 1 1 3 3L7 19l-4 1 1-4Z"/></svg>
          Bulk Edit IPs
        </button>
        <button type="button" id="add-device-btn">+ Add Device</button>
        <button type="button" class="icon-btn" id="theme-toggle-btn" title="Switch light/dark theme" aria-label="Switch theme">☀️</button>
      </div>
    </header>

    <section class="summary-strip" aria-label="Fleet Totals">
      <div class="stat-box">
        <div>
          <div class="stat-label">Online &amp; Running</div>
          <div class="stat-value" id="stat-running">—</div>
          <div class="stat-sub" id="stat-reachable-sub">Polling nodes…</div>
        </div>
        <div class="stat-icon ok" aria-hidden="true">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg>
        </div>
      </div>

      <div class="stat-box">
        <div>
          <div class="stat-label">Enrolled Nodes</div>
          <div class="stat-value" id="stat-enrolled">—</div>
          <div class="stat-sub" id="stat-petals-sub">Petals runtime check</div>
        </div>
        <div class="stat-icon brand" aria-hidden="true">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>
        </div>
      </div>

      <div class="stat-box">
        <div>
          <div class="stat-label">Combined RAM</div>
          <div class="stat-value" id="stat-ram">—</div>
          <div class="stat-sub" id="stat-ram-sub">Across reachable nodes</div>
        </div>
        <div class="stat-icon brand" aria-hidden="true">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><rect x="4" y="4" width="16" height="16" rx="2"/><rect x="9" y="9" width="6" height="6"/><path d="M9 1v3M15 1v3M9 20v3M15 20v3M20 9h3M20 14h3M1 9h3M1 14h3"/></svg>
        </div>
      </div>

      <div class="stat-box">
        <div>
          <div class="stat-label">Active Docker Jobs</div>
          <div class="stat-value" id="stat-containers">—</div>
          <div class="stat-sub" id="stat-cpu-sub">Total cluster vCPUs</div>
        </div>
        <div class="stat-icon warn" aria-hidden="true">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/></svg>
        </div>
      </div>
    </section>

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
              value="ws://54.252.145.14:8001/ws/seeder"
              autocorrect="off"
              autocapitalize="none"
              spellcheck="false"
              required
            >
            <span class="hint">Pre-filled with your live AWS coordinator endpoint.</span>
          </div>

          <div class="field">
            <label for="enrollment-code">Enrollment Code (optional for already-enrolled devices)</label>
            <div class="input-row">
              <input
                type="password"
                id="enrollment-code"
                name="enrollment_code"
                autocomplete="off"
                autocorrect="off"
                autocapitalize="none"
                spellcheck="false"
                placeholder="Paste enrollment code only for new / reset devices"
                aria-describedby="enroll-hint"
              >
              <button type="button" id="toggle-code-btn" aria-pressed="false" aria-label="Show enrollment code">Show</button>
            </div>
            <span id="enroll-hint" class="hint">Memory-only (never saved to disk). Already-enrolled nodes reconnect automatically.</span>
          </div>
        </div>

        <div class="actions-bar">
          <div class="actions-group">
            <button type="submit" class="primary" id="connect-all-btn">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><polygon points="5 3 19 12 5 21 5 3"/></svg>
              Connect / Enroll All
            </button>
            <button type="button" id="refresh-all-btn">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>
              Refresh
            </button>
            <button type="button" id="update-all-btn" class="soft-brand">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
              Git Pull All
            </button>
            <button type="button" class="danger" id="stop-all-btn">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>
              Stop All
            </button>
          </div>

          <label class="checkbox-inline" for="auto-refresh-chk">
            <input type="checkbox" id="auto-refresh-chk" checked>
            <span>Auto-refresh (10s)</span>
          </label>
        </div>
      </form>
    </section>

    <div class="fleet-toolbar">
      <div class="filter-pills" role="tablist" aria-label="Filter devices">
        <button type="button" class="filter-pill active" data-filter="all">All (<span id="cnt-all">0</span>)</button>
        <button type="button" class="filter-pill" data-filter="running">Running (<span id="cnt-running">0</span>)</button>
        <button type="button" class="filter-pill" data-filter="stopped">Stopped (<span id="cnt-stopped">0</span>)</button>
        <button type="button" class="filter-pill" data-filter="unreachable">Unreachable (<span id="cnt-err">0</span>)</button>
      </div>

      <div id="status-banner" class="banner" role="status" aria-live="polite">
        <span class="banner-left">
          <span class="spinner" aria-hidden="true"></span>
          <span id="banner-text">Loading AWS devices…</span>
        </span>
        <span id="last-updated" class="hint"></span>
      </div>
    </div>

    <main id="cards-grid" class="cards-grid" aria-label="AWS Provider Devices"></main>
  </div>

  <!-- Logs Modal -->
  <dialog id="logs-dialog" aria-labelledby="logs-dialog-title">
    <div class="dialog-head">
      <h2 id="logs-dialog-title">Device Logs</h2>
      <div class="actions-group">
        <button type="button" class="compact" id="copy-logs-btn">Copy</button>
        <button type="button" class="compact" id="close-logs-btn">Close</button>
      </div>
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
        <input type="text" id="dev-name" name="name" placeholder="e.g. Testbed_Device_6" required>
      </div>
      <div class="field" style="margin-block-end: 0.85rem;">
        <label for="dev-ip">Public IPv4 Address</label>
        <input type="text" id="dev-ip" name="ip" placeholder="e.g. 3.27.229.137" autocorrect="off" autocapitalize="none" spellcheck="false" required>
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

  <!-- Bulk Edit IPs Modal -->
  <dialog id="bulk-ip-dialog" aria-labelledby="bulk-ip-title">
    <div class="dialog-head">
      <h2 id="bulk-ip-title">Bulk Update AWS Public IPs</h2>
      <button type="button" class="compact" id="close-bulk-ip-btn">Close</button>
    </div>
    <p class="hint" style="margin: 0 0 0.85rem;">Paste new Public IPv4 addresses after restarting your EC2 instances, then save all at once.</p>
    <form id="bulk-ip-form">
      <div id="bulk-ip-list" class="bulk-ip-list"></div>
      <div class="actions-group" style="justify-content: flex-end;">
        <button type="button" id="cancel-bulk-ip-btn">Cancel</button>
        <button type="submit" class="primary">Save All IPs &amp; Refresh</button>
      </div>
    </form>
  </dialog>

  <div id="toast" class="toast" role="status" aria-live="polite"></div>

  <script>
    const state = { devices: [], busy: false, timer: null, filter: "all" };

    const grid = document.getElementById("cards-grid");
    const statusBanner = document.getElementById("status-banner");
    const bannerText = document.getElementById("banner-text");
    const lastUpdated = document.getElementById("last-updated");
    const coordInput = document.getElementById("coordinator-url");
    const codeInput = document.getElementById("enrollment-code");
    const toggleCodeBtn = document.getElementById("toggle-code-btn");
    const fleetForm = document.getElementById("fleet-form");
    const connectAllBtn = document.getElementById("connect-all-btn");
    const refreshAllBtn = document.getElementById("refresh-all-btn");
    const updateAllBtn = document.getElementById("update-all-btn");
    const stopAllBtn = document.getElementById("stop-all-btn");
    const autoRefreshChk = document.getElementById("auto-refresh-chk");
    const themeToggleBtn = document.getElementById("theme-toggle-btn");

    const logsDialog = document.getElementById("logs-dialog");
    const logsTitle = document.getElementById("logs-dialog-title");
    const logsContent = document.getElementById("logs-dialog-content");
    const deviceDialog = document.getElementById("device-dialog");
    const deviceForm = document.getElementById("device-form");
    const deleteDeviceBtn = document.getElementById("delete-device-btn");
    const bulkIpDialog = document.getElementById("bulk-ip-dialog");
    const bulkIpList = document.getElementById("bulk-ip-list");
    const bulkIpForm = document.getElementById("bulk-ip-form");
    const toastEl = document.getElementById("toast");

    let toastTimer = null;
    function showToast(msg) {
      toastEl.textContent = msg;
      toastEl.classList.add("show");
      if (toastTimer) clearTimeout(toastTimer);
      toastTimer = setTimeout(() => toastEl.classList.remove("show"), 2200);
    }

    function setBanner(msg, loading = false) {
      bannerText.textContent = msg;
      statusBanner.classList.toggle("loading", loading);
    }

    function copyText(text, label = "Copied") {
      if (!text) return;
      navigator.clipboard?.writeText(text).then(() => showToast(`${label}: ${text}`)).catch(() => {});
    }

    // Theme handling
    function applyTheme(theme) {
      document.documentElement.setAttribute("data-theme", theme);
      themeToggleBtn.textContent = theme === "dark" ? "☀️" : "🌙";
      try { localStorage.setItem("ct_fleet_theme", theme); } catch (_) {}
    }
    try {
      applyTheme(localStorage.getItem("ct_fleet_theme") || "dark");
    } catch (_) {
      applyTheme("dark");
    }
    themeToggleBtn.addEventListener("click", () => {
      const cur = document.documentElement.getAttribute("data-theme") || "dark";
      applyTheme(cur === "dark" ? "light" : "dark");
    });

    const FLEET_TOKEN = "__FLEET_TOKEN__";

    async function apiPost(url, payload = {}) {
      const res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Fleet-Token": FLEET_TOKEN },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      return data;
    }

    function barTone(pct) {
      const n = Number(pct) || 0;
      if (n >= 85) return "err";
      if (n >= 68) return "warn";
      return "ok";
    }

    function updateSummary(devices) {
      const total = devices.length;
      const reachable = devices.filter(d => d.reachable).length;
      const running = devices.filter(d => d.reachable && d.running).length;
      const stopped = devices.filter(d => d.reachable && !d.running).length;
      const unreachable = total - reachable;
      const enrolled = devices.filter(d => d.enrolled).length;
      const petalsReady = devices.filter(d => d.petals_ready).length;
      const totalRam = devices.reduce((acc, d) => acc + (Number(d.ram_total_gb) || 0), 0);
      const usedRam = devices.reduce((acc, d) => acc + (Number(d.ram_used_gb) || 0), 0);
      const totalCpus = devices.reduce((acc, d) => acc + (Number(d.cpu_cores) || 0), 0);
      const totalContainers = devices.reduce((acc, d) => acc + ((d.containers && d.containers.length) || 0), 0);

      document.getElementById("stat-running").textContent = `${running} / ${total}`;
      document.getElementById("stat-reachable-sub").textContent = `${reachable} reachable · ${stopped} standby`;
      document.getElementById("stat-enrolled").textContent = `${enrolled} / ${total}`;
      document.getElementById("stat-petals-sub").textContent = `${petalsReady} / ${total} Petals image ready`;
      document.getElementById("stat-ram").textContent = `${totalRam.toFixed(1)} GB`;
      document.getElementById("stat-ram-sub").textContent = totalRam > 0 ? `${usedRam.toFixed(1)} GB used · ${(totalRam - usedRam).toFixed(1)} GB free` : "No reachable nodes";
      document.getElementById("stat-containers").textContent = String(totalContainers);
      document.getElementById("stat-cpu-sub").textContent = `${totalCpus} total vCPUs online`;

      document.getElementById("cnt-all").textContent = String(total);
      document.getElementById("cnt-running").textContent = String(running);
      document.getElementById("cnt-stopped").textContent = String(stopped);
      document.getElementById("cnt-err").textContent = String(unreachable);
    }

    function el(tag, props = {}, children = []) {
      const node = document.createElement(tag);
      for (const [k, v] of Object.entries(props)) {
        if (k === "className") node.className = v;
        else if (k === "textContent") node.textContent = v;
        else if (k === "title") node.title = v;
        else node.setAttribute(k, v);
      }
      for (const child of children) {
        if (typeof child === "string") node.appendChild(document.createTextNode(child));
        else if (child) node.appendChild(child);
      }
      return node;
    }

    function matchesFilter(dev) {
      if (state.filter === "running") return dev.reachable && dev.running;
      if (state.filter === "stopped") return dev.reachable && !dev.running;
      if (state.filter === "unreachable") return !dev.reachable;
      return true;
    }

    function renderCards(devices) {
      state.devices = devices;
      updateSummary(devices);
      grid.replaceChildren();

      const filtered = devices.filter(matchesFilter);
      if (filtered.length === 0) {
        grid.appendChild(el("div", { className: "empty-state", textContent: `No devices match filter "${state.filter}".` }));
        return;
      }

      for (const dev of filtered) {
        let badgeClass = "err";
        let stateClass = "state-err";
        let badgeLabel = "Unreachable";
        if (dev.reachable) {
          if (dev.running && dev.enrolled) {
            badgeClass = "ok";
            stateClass = "state-ok";
            badgeLabel = "Connected & Running";
          } else if (dev.running && !dev.enrolled) {
            badgeClass = "warn";
            stateClass = "state-warn";
            badgeLabel = "Running · Needs Enroll";
          } else if (dev.enrolled) {
            badgeClass = "warn";
            stateClass = "state-warn";
            badgeLabel = "Standby · Enrolled";
          } else {
            badgeClass = "warn";
            stateClass = "state-warn";
            badgeLabel = "Ready · Not Enrolled";
          }
        }

        const ipChip = el("span", { className: "ip-chip", title: "Click to copy Public IP", textContent: dev.ip });
        ipChip.addEventListener("click", () => copyText(dev.ip, "Copied IP"));

        const subChildren = [ipChip];
        if (dev.private_ip) subChildren.push(el("span", { textContent: `LAN ${dev.private_ip}` }));
        if (dev.ssh_ms) subChildren.push(el("span", { textContent: `${dev.ssh_ms}ms` }));

        const head = el("div", { className: "card-head" }, [
          el("div", { className: "card-title-wrap" }, [
            el("h3", { className: "card-title", textContent: dev.name }),
            el("div", { className: "card-sub" }, subChildren),
          ]),
          el("span", { className: `badge ${badgeClass}` }, [
            el("span", { className: "badge-dot" }),
            document.createTextNode(badgeLabel),
          ]),
        ]);

        const card = el("article", { className: `card ${stateClass}` }, [head]);

        if (!dev.reachable) {
          card.appendChild(
            el("div", { className: "containers-box err-box" }, [
              el("strong", { textContent: "SSH Connection Error" }),
              el("div", { className: "container-item", textContent: dev.error || "Instance unreachable (check if Stopped or IP changed in AWS)" }),
            ])
          );
        } else {
          const nodeValEl = el("div", {
            className: "meta-val",
            title: dev.node_id ? `Click to copy: ${dev.node_id}` : "Not enrolled yet",
            textContent: dev.node_id || "Not enrolled yet",
          });
          if (dev.node_id) {
            nodeValEl.style.cursor = "pointer";
            nodeValEl.addEventListener("click", () => copyText(dev.node_id, "Node ID"));
          }

          const meta = el("div", { className: "meta-grid" }, [
            el("div", { className: "meta-tile" }, [
              el("div", { className: "meta-key", textContent: "Node Identity" }),
              nodeValEl,
            ]),
            el("div", { className: "meta-tile" }, [
              el("div", { className: "meta-key", textContent: "Commit · Runtime" }),
              el("div", {
                className: "meta-val",
                title: `${dev.git_commit || "?"} · ${dev.petals_ready ? "Petals Image Ready" : "Not Built"}`,
                textContent: `${dev.git_commit || "?"} · ${dev.petals_ready ? "Petals Ready" : "Not Built"}`,
              }),
            ]),
          ]);
          card.appendChild(meta);

          const ramPct = Math.min(100, Math.max(0, Number(dev.ram_pct) || 0));
          const diskPct = Math.min(100, Math.max(0, Number(dev.disk_pct) || 0));
          const ramFill = el("div", { className: `bar-fill ${barTone(ramPct)}` });
          ramFill.style.width = `${ramPct}%`;
          const diskFill = el("div", { className: `bar-fill ${barTone(diskPct)}` });
          diskFill.style.width = `${diskPct}%`;

          const meters = el("div", { className: "meter-group" }, [
            el("div", { className: "meter-row" }, [
              el("div", { className: "meter-label" }, [
                el("span", {}, [el("strong", { textContent: "RAM" }), document.createTextNode(` ${dev.ram_used_gb} / ${dev.ram_total_gb} GB`)]),
                el("strong", { textContent: `${ramPct}%` }),
              ]),
              el("div", { className: "bar-track" }, [ramFill]),
            ]),
            el("div", { className: "meter-row" }, [
              el("div", { className: "meter-label" }, [
                el("span", {}, [el("strong", { textContent: "Disk" }), document.createTextNode(` ${dev.disk_free_gb} GB free / ${dev.disk_total_gb} GB`)]),
                el("strong", { textContent: `${diskPct}%` }),
              ]),
              el("div", { className: "bar-track" }, [diskFill]),
            ]),
            el("div", { className: "cpu-row" }, [
              el("span", { textContent: `CPU: ${dev.cpu_cores} vCPU` }),
              el("span", { textContent: `1m Load: ${dev.load_1m}` }),
            ]),
          ]);
          card.appendChild(meters);

          const cCount = (dev.containers || []).length;
          const cBox = el("div", { className: "containers-box" }, [
            el("strong", {}, [
              document.createTextNode("Docker Containers"),
              el("span", { textContent: String(cCount) }),
            ]),
          ]);
          if (cCount > 0) {
            for (const c of dev.containers) {
              cBox.appendChild(el("div", { className: "container-item", textContent: `▸ ${c.name} (${c.image}) — ${c.status}` }));
            }
          } else {
            cBox.appendChild(el("div", { className: "container-item", textContent: "Idle — ready for Petals inference layers" }));
          }
          card.appendChild(cBox);

          const expandBtn = el("button", { type: "button", className: "log-expand-btn", textContent: "Expand ⤢" });
          expandBtn.addEventListener("click", () => {
            logsTitle.textContent = `${dev.name} (${dev.ip}) · /tmp/provider.log`;
            logsContent.textContent = dev.log_tail || "(Log is empty)";
            logsDialog.showModal();
          });

          card.appendChild(
            el("div", { className: "log-box" }, [
              el("div", { className: "log-box-head" }, [
                el("span", { textContent: "/tmp/provider.log" }),
                expandBtn,
              ]),
              el("pre", {
                className: "log-preview",
                textContent: dev.log_tail || "(No provider log output yet)",
              }),
            ])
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

        card.appendChild(
          el("div", { className: "card-actions" }, [
            el("div", { className: "action-row" }, [startBtn, stopBtn, logsBtn]),
            el("div", { className: "action-row" }, [editBtn, updateBtn, resetBtn]),
          ])
        );
        grid.appendChild(card);
      }
    }

    document.querySelectorAll(".filter-pill").forEach(btn => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".filter-pill").forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        state.filter = btn.dataset.filter || "all";
        renderCards(state.devices);
      });
    });

    async function refreshAll(silent = false) {
      if (state.busy) return;
      if (!silent) setBanner("Polling all AWS devices over SSH…", true);
      try {
        const res = await fetch("/api/status", { headers: { "X-Fleet-Token": FLEET_TOKEN } });
        const data = await res.json();
        renderCards(data.devices || []);
        lastUpdated.textContent = `Updated ${new Date().toLocaleTimeString()}`;
        if (!silent) setBanner("All devices synced.", false);
      } catch (err) {
        setBanner(`Refresh failed: ${err.message}`, false);
      }
    }

    async function runDeviceAction(dev, action) {
      if (state.busy) return;
      state.busy = true;
      setBanner(`Running "${action}" on ${dev.name} (${dev.ip})…`, true);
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
          setBanner(`${dev.name}: ${res.device.action_error}`, false);
        } else {
          setBanner(`${dev.name}: "${action}" completed.`, false);
          showToast(`${dev.name}: ${action} done`);
        }
      } catch (err) {
        setBanner(`Action failed on ${dev.name}: ${err.message}`, false);
      } finally {
        state.busy = false;
      }
    }

    fleetForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (state.busy) return;
      state.busy = true;
      connectAllBtn.disabled = true;
      setBanner("Connecting & enrolling all AWS devices in parallel (~10s)…", true);
      try {
        const res = await apiPost("/api/connect-all", {
          coordinator_url: coordInput.value.trim(),
          enrollment_code: codeInput.value.trim(),
        });
        renderCards(res.devices || []);
        const enrolledCount = (res.devices || []).filter(d => d.enrolled && d.running).length;
        setBanner(`Done! ${enrolledCount} / ${(res.devices || []).length} devices running & enrolled.`, false);
        showToast(`${enrolledCount} devices connected`);
      } catch (err) {
        setBanner(`Connect All failed: ${err.message}`, false);
      } finally {
        state.busy = false;
        connectAllBtn.disabled = false;
      }
    });

    updateAllBtn.addEventListener("click", async () => {
      if (state.busy) return;
      if (!confirm("Pull latest git main & rebuild Petals CPU runtime on ALL reachable devices?")) return;
      state.busy = true;
      updateAllBtn.disabled = true;
      setBanner("Running git pull & runtime build on all AWS devices in parallel…", true);
      try {
        const res = await apiPost("/api/update-all", {});
        renderCards(res.devices || []);
        const okCount = (res.devices || []).filter(d => d.action_ok).length;
        setBanner(`Updated ${okCount} / ${(res.devices || []).length} devices to latest main.`, false);
        showToast(`Git Pull complete on ${okCount} devices`);
      } catch (err) {
        setBanner(`Git Pull All failed: ${err.message}`, false);
      } finally {
        state.busy = false;
        updateAllBtn.disabled = false;
      }
    });

    stopAllBtn.addEventListener("click", async () => {
      if (state.busy) return;
      state.busy = true;
      stopAllBtn.disabled = true;
      setBanner("Stopping providers on all AWS devices…", true);
      try {
        const res = await apiPost("/api/stop-all", {});
        renderCards(res.devices || []);
        setBanner("Stopped providers on all AWS devices.", false);
        showToast("All providers stopped");
      } catch (err) {
        setBanner(`Stop All failed: ${err.message}`, false);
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
    document.getElementById("copy-logs-btn").addEventListener("click", () => copyText(logsContent.textContent, "Logs copied"));
    document.getElementById("close-device-btn").addEventListener("click", () => deviceDialog.close());

    function openDeviceModal(dev = null) {
      document.getElementById("edit-device-id").value = dev ? dev.id : "";
      document.getElementById("dev-name").value = dev ? dev.name : `Testbed_Device_${state.devices.length + 1}`;
      document.getElementById("dev-ip").value = dev ? dev.ip : "";
      document.getElementById("dev-user").value = dev ? (dev.user || "ubuntu") : "ubuntu";
      document.getElementById("device-dialog-title").textContent = dev ? `Edit ${dev.name}` : "Add New AWS Device";
      deleteDeviceBtn.hidden = !dev;
      deviceDialog.showModal();
    }

    document.getElementById("add-device-btn").addEventListener("click", () => openDeviceModal(null));

    // Bulk Edit IPs modal
    document.getElementById("bulk-ip-btn").addEventListener("click", () => {
      bulkIpList.replaceChildren();
      for (const dev of state.devices) {
        const input = el("input", {
          type: "text",
          value: dev.ip,
          placeholder: "Public IPv4",
          "data-id": dev.id,
          autocorrect: "off",
          autocapitalize: "none",
          spellcheck: "false",
          required: "true",
        });
        bulkIpList.appendChild(
          el("div", { className: "bulk-ip-row" }, [
            el("label", { textContent: dev.name }),
            input,
          ])
        );
      }
      bulkIpDialog.showModal();
    });
    document.getElementById("close-bulk-ip-btn").addEventListener("click", () => bulkIpDialog.close());
    document.getElementById("cancel-bulk-ip-btn").addEventListener("click", () => bulkIpDialog.close());

    bulkIpForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const updates = [];
      bulkIpList.querySelectorAll("input[data-id]").forEach(inp => {
        updates.push({ id: inp.dataset.id, ip: inp.value.trim() });
      });
      try {
        await apiPost("/api/devices/bulk-ips", { updates });
        bulkIpDialog.close();
        showToast("Updated all Public IPs");
        await refreshAll(false);
      } catch (err) {
        setBanner(`Bulk IP update failed: ${err.message}`, false);
      }
    });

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
        showToast("Device saved");
        await refreshAll(false);
      } catch (err) {
        setBanner(`Save failed: ${err.message}`, false);
      }
    });

    deleteDeviceBtn.addEventListener("click", async () => {
      const id = document.getElementById("edit-device-id").value.trim();
      if (!id) return;
      try {
        await apiPost("/api/devices/delete", { id });
        deviceDialog.close();
        showToast("Device removed");
        await refreshAll(false);
      } catch (err) {
        setBanner(`Delete failed: ${err.message}`, false);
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

    def _allowed(self, needs_token: bool = True) -> bool:
        """Accept only the portal's own page, so that no other website can drive the devices."""
        # A different Host means that another site's name was pointed at this computer.
        host_ok = (self.headers.get("Host") or "").lower() in ALLOWED_HOSTS
        origin = self.headers.get("Origin")
        origin_ok = origin is None or origin.lower() in {f"http://{name}" for name in ALLOWED_HOSTS}
        token = (self.headers.get("X-Fleet-Token") or "").encode("utf-8", "replace")
        token_ok = not needs_token or secrets.compare_digest(token, SESSION_TOKEN.encode("utf-8"))
        if host_ok and origin_ok and token_ok:
            return True
        self.close_connection = True
        self._send_json({"error": "Open the fleet portal page again; this request did not come from it"}, status=403)
        return False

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
        if not self._allowed(needs_token=path not in ("/", "/index.html")):
            return
        if path in ("/", "/index.html"):
            body = HTML_PAGE.replace("__FLEET_TOKEN__", SESSION_TOKEN).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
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
        if not self._allowed():
            return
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

        if path == "/api/update-all":
            devices = load_devices()
            with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(devices))) as pool:
                results = list(pool.map(update_device_runtime, devices))
            self._send_json({"devices": results})
            return

        if path == "/api/devices/bulk-ips":
            updates = body.get("updates")
            if not isinstance(updates, list):
                self._send_json({"error": "Invalid updates list"}, status=400)
                return
            by_id = {}
            for item in updates:
                if not isinstance(item, dict):
                    continue
                did = str(item.get("id") or "").strip()
                ip = str(item.get("ip") or "").strip()
                if not did or not IP_RE.match(ip):
                    self._send_json({"error": f"Invalid IP '{ip}' for device '{did}'"}, status=400)
                    return
                by_id[did] = ip
            devices = load_devices()
            for d in devices:
                if d["id"] in by_id:
                    d["ip"] = by_id[d["id"]]
            save_devices(devices)
            self._send_json({"devices": devices})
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
