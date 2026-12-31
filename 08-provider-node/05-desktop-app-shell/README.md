# ComputeTorrent provider desktop app

The Windows Python app connects a volunteer PC to the local coordinator, displays the detected hardware profile, and lets the provider cap CPU/RAM use and pause new assignments.

## Working MVP flow

1. The provider enters a coordinator WebSocket address and the operator's one-time network join code. Use `127.0.0.1` only on the coordinator PC; use its private LAN IP on another computer.
2. The app enrolls the PC and stores its own revocable provider credential under `%LOCALAPPDATA%\ComputeTorrent`. The shared enrollment code is memory-only and is not written into settings.
3. While connected, the app sends heartbeats, receives one assignment at a time, fetches the model/prompt payload over WebTorrent, validates hashes, and runs llama.cpp in a network-isolated Docker container.
4. It returns the result over the coordinator WebSocket, receives the verification verdict, and stores a short local contribution history.
5. Pausing stops new assignments; an already running task can finish. Closing the app closes its connection and stops its local libp2p peer process.

For layer inference on another PC, enter the coordinator's actual private IPv4 address. The app checks TCP 31331 before starting a layer worker and reports a specific firewall/network error if not reachable. It advertises only this PC's LAN address; Docker Desktop's `host.docker.internal` alias is used only when the provider runs on the coordinator PC itself.

For layer inference, install the CPU Petals runtime from the app (or the NVIDIA
runtime on a CUDA machine), then enable **Share model layers**. The app reports
CPU model and core counts, available RAM, display adapters, NVIDIA VRAM when
available, disk capacity, Docker readiness, and resource limits. When the
coordinator assigns a pinned BLOOM/BLOOMZ model and contiguous block range, the
app launches a resource-limited Docker container. Weights download and cache on
the provider PC. Keep the app open and allow private-LAN TCP traffic to the
coordinator on 8001/31331 and each provider on 31330. This path is managed in
the portal's Model Studio page and has separate job history from GGUF tasks.

The libp2p peer joins the LAN discovery/relay overlay for connectivity information. It does not transfer GGUF files; WebTorrent still uses configured tracker signalling. Petals uses a separate private Hivemind DHT to route model activations. Trackerless libp2p GGUF file transfer and full independent VeriLLM verification remain future work. See [implementation status](../../docs/IMPLEMENTATION-STATUS.md).

## Build and install locally

From PowerShell in this directory, run `.\build_installer.ps1`. The build machine needs Python, Node.js 22+, npm, and network access to install build dependencies. The generated archive contains the executable and install/uninstall scripts. Provider PCs need Docker Desktop installed and running; model weights must be supplied by the local network operator.

When Inno Setup 7 is installed on the build machine, the script also creates `dist/ComputeTorrent-Provider-Setup.exe`. Run this setup on each Windows provider PC. It installs to the current user's Programs folder, adds **ComputeTorrent Provider** to Start Menu search and Windows Installed Apps, offers an optional desktop shortcut, and supports uninstalling without removing model caches or node credentials. The provider's in-app update button continues replacing the installed EXE in the same directory.

The legacy coordinator update feed has been retired in source. The replacement updater requires a build-pinned HTTPS origin, an embedded signing public key, and signed Windows installer metadata. See [the security update audit](../../docs/security-update-audit.md) for release preparation and migration.

The local app is not a Windows service or tray app. Closing it stops contributions. Credits shown by the app are demonstration accounting with no monetary value.

## What you rent out

Before connecting, the app shows the CPU cores, RAM and GPU memory that jobs may
use and what is left for you. Nothing is shared until you confirm.

- The limits are maximums; a small model uses less.
- Docker enforces CPU and RAM. When a job starts, the app reads the limits back
  from Docker and from inside the container. If they differ, it stops the job and
  shows a warning.
- Docker cannot limit GPU memory. The layer runtime caps its own PyTorch memory,
  proves the cap by trying to exceed it, and the job is stopped if it did not.
  512 MiB of the rented GPU memory is set aside for CUDA itself, which PyTorch
  cannot cap. The GPU's speed is not limited.
- Batch tasks that need CUDA run only when the whole GPU is rented out, because
  their runtime has no GPU memory limit.
- Docker Desktop runs in a virtual machine that is often smaller than the
  computer. The confirmation offers no more than Docker can use.
