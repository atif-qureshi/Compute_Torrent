# ComputeTorrent — AWS Virtual Provider Devices Setup Guide

This guide explains how to spin up **multiple AWS EC2 instances** so they act as separate **ComputeTorrent Provider devices** (just like physical laptops/PCs) and connect them to your live ComputeTorrent Coordinator — well within an **AWS Free Plan / Student Credit** account.

---

## Before You Start (Important Notes)

1. **Use Ubuntu Linux EC2, NOT Windows EC2:**
   - Standard Windows EC2 instances do not support nested virtualization, so Docker Desktop (WSL2/Hyper-V) will fail on them.
   - Ubuntu Linux runs Docker natively, uses less RAM, and costs less.
2. **AWS Free Plan Instance Limits:**
   - AWS Free Plan accounts block GPU instances (`g4dn.xlarge`) unless you upgrade to a Paid Plan.
   - Stay on the Free Plan and use **`m7i-flex.large`** (2 vCPU, 8 GB RAM — Free Plan eligible).
   - **Do NOT use `t3.micro`** (1 GB RAM is too small for Docker + Petals).
   - **Capacity guide:** 1× `m7i-flex.large` (~7.5 GB RAM) runs 1B–3B models; **3× `m7i-flex.large` (~22.8 GB combined RAM)** splits models across nodes cleanly.
3. **Protect Your AWS Credits:**
   - **Always `Stop instance` (never `Terminate`)** as soon as you finish testing. Stopped instances cost \$0/hr for compute while keeping all your Docker images and files saved.

---

## Part 1: Launch Device 1 on AWS EC2

Open **AWS Console → EC2 → Launch Instance** (make sure you are in the **same AWS Region & VPC** as your live ComputeTorrent server):

1. **Name:** `ComputeTorrent-Device-1`
2. **Application and OS Images (AMI):**
   - Select **Ubuntu** → **Ubuntu Server 24.04 LTS (HVM), SSD Volume Type**.
   - Make sure it has the **`Free tier eligible`** badge (do **not** pick Ubuntu Pro or Deep Learning AMI on Free Plan).
3. **Instance type:**
   - Search and select **`m7i-flex.large`** (2 vCPU, 8 GB RAM). *(If `t3.xlarge` with 16 GB RAM is unlocked on your plan, you can use that instead.)*
4. **Key pair (login):**
   - Select your existing `.pem` key pair (e.g. `ct-key`) or click **Create new key pair** (RSA, `.pem`) and save the downloaded file safely.
5. **Network settings → Click `Edit`:**
   - **VPC:** Same VPC as your live server (e.g. default VPC `172.31.0.0/16`).
   - **Auto-assign public IP:** `Enable`.
   - **Firewall (security groups):** Select **Create security group**, name it **`computetorrent-provider-sg`**, and add these **Inbound rules**:
     - **Rule 1:** Type `SSH` (Port `22`) → Source `Anywhere` (or `My IP`)
     - **Rule 2:** Type `Custom TCP` → Port range **`31330-31331`** *(no spaces around the dash!)* → Source `Custom` → **`172.31.0.0/16`** *(your VPC CIDR)*
     - **Rule 3 (Optional — only if you want Remote Desktop GUI):** Type `RDP` (Port `3389`) → Source `My IP`
6. **Configure storage:**
   - Set volume size to **`40` or `50 GiB`** (`gp3`). *(Needed for Docker images + HuggingFace/Petals model weights. Note: if you ever change the AMI, AWS resets storage back to 8 GiB, so re-check this before launching!)*
7. Click **Launch instance** and wait ~1 minute until Status Check shows **3/3 checks passed**.

---

## Part 2: One-Time Setup on Device 1

Open the terminal on Device 1:
- Go to **EC2 → Instances** → tick **`ComputeTorrent-Device-1`** → click **Connect** → **EC2 Instance Connect** → **Connect**.

Run the following blocks in order:

### Block 1 — Install Docker, Node.js 20, Python, Git LFS, and Virtual Display (`xvfb`)
```bash
sudo apt update && sudo DEBIAN_FRONTEND=noninteractive apt install -y \
  python3-full python3-venv python3-pip python3-tk git git-lfs curl xvfb

# Docker Engine
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker ubuntu

# Node.js 20 (required by WebTorrent / libp2p helper)
curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash -
sudo apt install -y nodejs
```

*(Optional — ONLY if you also want Windows Remote Desktop GUI via `mstsc`:)*
```bash
sudo DEBIAN_FRONTEND=noninteractive apt install -y xfce4 xfce4-goodies xrdp dbus-x11
echo "xfce4-session" > ~/.xsession
sudo adduser xrdp ssl-cert
sudo systemctl enable --now xrdp
sudo passwd ubuntu   # Set a password for Remote Desktop login
```

### Block 2 — Clone ComputeTorrent, Pull LFS Weights/Wheels, and Install Dependencies
> **Important:** `git lfs pull` is required! Without it, `bitsandbytes-0.41.1-py3-none-any.whl` stays a 133-byte pointer file and the Petals Docker build will fail.

```bash
cd ~
git clone https://github.com/atif-qureshi/Compute_Torrent.git
cd ~/Compute_Torrent
git lfs install
git lfs pull

# Verify the wheel is ~89 MB (not 133 bytes)
ls -lh 08-provider-node/06-petals-runtime/bitsandbytes-0.41.1-py3-none-any.whl

# Python virtual environment for Provider App
python3 -m venv ~/ct-venv
source ~/ct-venv/bin/activate
pip install --upgrade pip
pip install -r 08-provider-node/05-desktop-app-shell/requirements.txt

# Node packages for WebTorrent / libp2p sync
cd ~/Compute_Torrent/08-provider-node/04-webtorrent-sync
npm install
```

### Block 3 — Reboot (Applies Docker Group Permissions)
```bash
sudo reboot
```

### Block 4 — Pre-Build the CPU Petals Docker Image Once
Wait ~30 seconds after reboot, reconnect with **EC2 Instance Connect**, and run:
```bash
cd ~/Compute_Torrent/08-provider-node/05-desktop-app-shell
~/ct-venv/bin/python -c "from pathlib import Path; from petals_control import PetalsControl; c = PetalsControl(Path.home() / '.local/share/ComputeTorrent'); img = c.install_runtime('cpu'); print('RUNTIME_OK:', img[:16])"
```
Wait ~3–5 minutes until you see **`RUNTIME_OK: sha256:...`**.
*(Doing this before cloning means every cloned device will already have the CPU Petals Docker image pre-built!)*

---

## Part 3: Clone Device 1 into Device 2 & Device 3 (Golden AMI Method)

Instead of repeating Part 2 for every device, snapshot Device 1 once and launch as many devices as you want in 1 minute.

> **Best Practice:** Create the AMI **before enrolling Device 1** so cloned devices don't copy Device 1's saved Node ID. *(If Device 1 was already enrolled, see the 1-command reset below.)*

1. **Stop Device 1 first** (cleaner snapshot):
   - **EC2 → Instances** → tick `ComputeTorrent-Device-1` → **Instance state → Stop instance**.
2. **Create AMI Image:**
   - Tick `ComputeTorrent-Device-1` → click **`Actions`** *(next to Launch instances)* → **Image and templates → Create image**.
   - **Image name:** `computetorrent-provider-gui-v1`
   - Click **Create image**.
3. **Wait for AMI:**
   - Left sidebar → **Images → AMIs** → wait ~3–5 minutes until Status is **`Available`**.
4. **Launch 2 More Devices at Once:**
   - Tick `computetorrent-provider-gui-v1` → click **Launch instance from AMI**.
   - Right-hand **Summary** box → set **Number of instances** to **`2`** (for Device 2 & Device 3).
   - **Name:** `ComputeTorrent-Device-Clone` *(rename them `Device-2` and `Device-3` afterwards in the Instances list)*.
   - **Instance type:** `m7i-flex.large`
   - **Key pair:** Select your same key pair (`ct-key`).
   - **Network settings:** Switch to **Select existing security group** → **`computetorrent-provider-sg`**.
   - Click **Launch instance**.
5. **Start Device 1 Again:**
   - Go back to **EC2 → Instances** → tick `ComputeTorrent-Device-1` → **Instance state → Start instance**.

### If Device 1 Was Already Enrolled Before Cloning
Run this on **Device 2** and **Device 3** (NOT Device 1) so each clone gets its own unique Node ID:
```bash
python3 - << 'EOF'
import json, pathlib
p = pathlib.Path.home() / ".local/share/ComputeTorrent/seeder-settings.json"
if p.is_file():
    d = json.loads(p.read_text())
    d.pop("node_id", None)
    d.pop("access_token", None)
    d["recent_work"] = []
    d["auto_install_updates"] = False
    p.write_text(json.dumps(d, indent=2))
print("NODE_ID_RESET_OK")
EOF
rm -rf ~/.local/share/ComputeTorrent/petals/* ~/.local/share/ComputeTorrent/libp2p.log
```

---

## Part 4: Connect All Devices to Your Live Server (Zero-Lag Method)

Running multiple Windows Remote Desktop (`mstsc`) sessions to AWS is slow and laggy. Instead, run the provider headlessly inside `xvfb-run` — all devices still appear live in your **ComputeTorrent Web Dashboard**!

### Option A — Use the Local AWS Fleet Portal (Recommended)
If you have `tools/aws_fleet_portal.py` in your local ComputeTorrent repo:

1. Put your AWS `.pem` key at `C:\Users\<YourUser>\.ssh\ct-key.pem` (and lock permissions in PowerShell):
   ```powershell
   icacls "$env:USERPROFILE\.ssh\ct-key.pem" /inheritance:r /grant:r "$($env:USERNAME):(R)"
   ```
2. Run `tools\Start-AWS-Fleet-Portal.bat` (or `python tools\aws_fleet_portal.py --open`).
3. Open **http://127.0.0.1:8787** in your browser.
4. Click **Edit IP** on each card to enter your EC2 Public IPv4 addresses.
5. Set **Live Coordinator WebSocket URL** (e.g. `ws://<YOUR_SERVER_IP>:8001/ws/seeder`).
6. Paste your **Enrollment Code** (memory-only, never saved to disk) and click **`Connect / Enroll All Devices`**.
7. Watch all 3 devices turn green (**`● Connected & Running`**) and appear as **Eligible** on your live ComputeTorrent Dashboard (`http://<YOUR_SERVER_IP>:3000`)!

**What the devices rent out:** pressing Connect here confirms the limits saved on each device, because a device without a screen cannot show the confirmation window. The log on each card shows them as `RENT_CONFIRMED`, and `RENT_CHECK` when a job starts. Without saved limits, a device rents 2 CPU cores and up to 8 GB RAM. To change that, stop the provider and edit `cpu_limit` and `memory_limit_gb` in `~/.local/share/ComputeTorrent/seeder-settings.json` on the device.

**Devices in another AWS account:** save that account's key next to the first one as `ct-key-2.pem` (any name like `ct-key*.pem`, at most five keys). The portal tries each key. Add the devices with **+ Add Device**.

**Updating:** the update button stops the provider, updates the code and the Docker image together, and starts the provider again if it was running. After updating this file itself, close and reopen the portal.

### Option B — Connect Manually via EC2 Terminal (No Local Portal Needed)
On each EC2 device, create `~/auto_connect_provider.py` and run it with your Coordinator URL and Enrollment Code:
```bash
cat << 'EOF' > ~/auto_connect_provider.py
import os, sys
sys.path.insert(0, os.path.expanduser("~/Compute_Torrent/08-provider-node/05-desktop-app-shell"))
import production_seeder

# Nobody can press Confirm here, so starting this script confirms the saved limits.
def confirm(app, limits, on_confirm, on_cancel):
    print("RENT_CONFIRMED", limits.text, *limits.notes, sep=" | ", flush=True)
    on_confirm()

production_seeder.ui.confirm_sharing = confirm
production_seeder.ui.rent_warning = lambda app, text: print("RENT_CHECK", text, flush=True)

app = production_seeder.ComputeTorrentSeeder()
app.orchestrator_url = os.environ.get("CT_COORDINATOR_URL", "ws://<YOUR_SERVER_IP>:8001/ws/seeder")
app.auto_install_updates = False
code = os.environ.get("CT_ENROLL_CODE", "").strip()

tries = [0]
def _auto():
    tries[0] += 1
    if not app.profile.get("docker_ok") and tries[0] < 6:
        app.after(1500, _auto)
        return
    if hasattr(app, "server_entry"):
        app.server_entry.delete(0, "end")
        app.server_entry.insert(0, app.orchestrator_url)
    if code and hasattr(app, "enrollment_entry"):
        app.enrollment_entry.delete(0, "end")
        app.enrollment_entry.insert(0, code)
    app.start_connection()
    if app.connection_thread is None:
        print("AUTO_CONNECT_FAILED", app.connection_error.cget("text"), flush=True)

app.after(2000, _auto)
app.mainloop()
EOF

export LOCALAPPDATA="$HOME/.local/share"
export CT_COORDINATOR_URL="ws://<YOUR_SERVER_IP>:8001/ws/seeder"
export CT_ENROLL_CODE="<YOUR_ENROLLMENT_CODE>"   # Needed only on first enrollment
cd ~/Compute_Torrent/08-provider-node/05-desktop-app-shell
nohup xvfb-run -a ~/ct-venv/bin/python -u ~/auto_connect_provider.py > /tmp/provider.log 2>&1 < /dev/null &
```

Check logs anytime with:
```bash
tail -f /tmp/provider.log
```

---

## Part 5: Daily Stop / Start Workflow (Save Your Credits!)

### When You Finish Testing
1. Stop the providers (click **Stop All Providers** in `http://127.0.0.1:8787`, or run `pkill -f auto_connect_provider.py`).
2. In **AWS Console → EC2 → Instances**, tick all provider `m7i-flex.large` instances → **Instance state → Stop instance**.
   *(Never click Terminate unless you want to permanently delete them!)*

### Next Time You Want to Test (~1 Minute)
1. In **AWS Console → EC2 → Instances**, tick all provider instances → **Instance state → Start instance**.
2. Copy their new **Public IPv4 addresses** (AWS assigns new public IPs after every Stop/Start).
3. Update the IPs via **Edit IP** in `http://127.0.0.1:8787` and click **`Connect / Enroll All Devices`**.
   *(No enrollment code needed again — all devices remember their credentials!)*

---

## Quick Troubleshooting

| Error / Issue | Cause | Fix |
| :--- | :--- | :--- |
| `g4dn.xlarge` greyed out (*not eligible under Free Plan*) | AWS Free Plan blocks GPU instances | Use Ubuntu 24.04 + `m7i-flex.large` (CPU, 8 GB RAM) |
| *The specified image is not eligible for Free Tier* | Picked Ubuntu Pro or Deep Learning AMI | Pick **Ubuntu Server 24.04 LTS** with the **`Free tier eligible`** badge |
| Port range `31330 - 31331` rejected | Spaces around dash | Enter **`31330-31331`** with no spaces |
| `Wheel 'bitsandbytes' ... is invalid` during Docker build | `git-lfs` wasn't installed when cloning | Run `sudo apt install -y git-lfs && cd ~/Compute_Torrent && git lfs install && git lfs pull` |
| `error: externally-managed-environment` on `pip install` | Ubuntu 24.04 PEP 668 | Install `python3-full python3-venv` and install inside `~/ct-venv` |
| Node connects but shows **`Not eligible`** | Connected before Docker check finished (`docker_ok: False`) | Wait 3–5 seconds after launch and restart the provider |
| `Install failed: 'powershell.exe'` in GUI | Windows auto-updater triggered on Linux | Uncheck **Auto-update** (on Linux, update with `git pull` + rebuild runtime) |
| XRDP `login failed for user ubuntu` on cloned AMI | AWS `cloud-init` locks `ubuntu` password on new AMI launches | Run `sudo passwd ubuntu` via EC2 Instance Connect / SSH |
| Windows SSH `Permissions for '.pem' are too open` | Windows NTFS ACL on key file | Run `icacls "<path-to-key.pem>" /inheritance:r /grant:r "$($env:USERNAME):(R)"` |
