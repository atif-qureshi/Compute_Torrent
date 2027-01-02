# ComputeTorrent

ComputeTorrent is a distributed peer-to-peer LLM inference platform that pools volunteer and cloud CPU/GPU hardware into a unified compute network. It combines a FastAPI coordinator, a Dockerized Petals + Sun et al. layer-splitting runtime, sandboxed GGUF inference, Next.js user and operator web apps, and a signed desktop/headless provider agent.

## Key Capabilities & Implementations

### 1. Distributed Layer-Split LLM Inference (Model Studio)
- **Heterogeneous CPU & GPU Sharding:** Splits consecutive Transformer layers across connected CPU and NVIDIA CUDA GPU providers (BLOOM, Llama-2/3, SmolLM, TinyLlama, OpenLLaMA, and compatible Hugging Face architectures) using HTTP Range per-layer slicing and `.safetensors`-only checkpoint enforcement.
- **Precision & Transfer Optimization:** Supports `float32` and `bfloat16` on CPU; `float32`, `bfloat16`, `float16`, `int8`, and `nf4` on CUDA GPUs; plus configurable hidden-state transfer compression (`none`, `float16`, `8bit`) and direct/relay libp2p transport.
- **Research-Grade Planners:** Implements the original Petals greedy placement & routing baseline alongside Sun et al. (arXiv:2512.21884) CG-BP block placement, WS-RR waiting-aware request routing (Eq. 20), arrival-rate estimation (`|R| = mean + std`), and live capacity/link calibration.
- **Ephemeral & Persistent Pools:** Runs isolated per-job containers (`ephemeral` mode) or shared warm model pools (`persistent` mode) with concurrent request admission, KV-cache reservation, and Petals ≥20% gain pool rebalancing.
- **Fault Tolerance & Recovery:** `StageRunner` replays buffered stage inputs to replacement nodes (Petals Algorithm 1), the coordinator builds single-node or multi-node replacement chains (`fault_tolerance.py`, Algorithm 3), and interrupted jobs resume from saved checkpoints after coordinator restarts.
- **Automatic Capacity Sizing & Live Telemetry:** Automatically computes official model hardware requirements (RAM, VRAM, CPU, GPU, min/max providers) alongside live network provider sizing, streams granular execution sub-statuses (`stage_detail`), and records `route_proof` verification receipts.

### 2. Sandboxed GGUF Inference & P2P File Transfer
- **Isolated Execution:** Runs `llama.cpp` (CPU & CUDA, digest-pinned images) inside network-disabled, resource-limited Docker containers with SHA-256 weight verification.
- **P2P Distribution:** Transfers prompts and model artifacts via private WebTorrent with a libp2p discovery and relay overlay (`07-network-layer`).
- **Verification Engine:** Independent prompt slicing, multi-owner replica agreement (requiring ≥2 distinct provider owners for verified status), private known-answer canary jobs, and challenged Merkle-proof output receipts.

### 3. Web Platform & Operator Console
- **User Website (`:3001`) & Submitter Portal (`:3000`):** Full account lifecycle (registration, SMTP email verification & password reset, RBAC, profile avatars, sealed node API tokens), Download Hub, Private Models, Model Studio wizard with Capacity Check & Layer Pipeline Visualizer, Deployments, Compute Nodes, Monitoring, Task History, and Credits.
- **Admin Dashboard (`:3002`):** Real-time WebSocket fleet telemetry, Device Management, AWS EC2 Fleet operations, Tasks & Execution inspection, Analytics, Live Logs, and System Health/Controls.

### 4. Provider Node & Cloud/GPU Fleet
- **Desktop Provider App:** Cross-platform CustomTkinter application (`08-provider-node/05-desktop-app-shell/`) with Windows PyInstaller + Inno Setup packaging (`build_installer.ps1`) and Ed25519 cryptographically signed auto-updates (`sign_provider_release.py`, `publish_update.ps1`).
- **Verified Rent Limits:** Providers explicitly review and confirm rented CPU cores, RAM, and GPU VRAM via a confirmation modal; `rent_limits.py` verifies live Docker cgroups (`NanoCpus`, `Memory`, `--memory-swap`) and caps process VRAM before serving.
- **Cloud & Headless Providers:** Supports automated Linux/AWS EC2 systemd provider nodes (`docs/AWS-PROVIDER-DEVICES-GUIDE.md`) and headless Kaggle T4×2 GPU notebooks (`tools/kaggle/`).

### 5. Security, Performance & Automated Verification
- **Hardened Auth & Containers:** Separate User and Admin JWT signing secrets, `request.scope["path"]` auth enforcement, atomic token consumption, PBKDF2-HMAC-SHA256 (600k iterations), per-IP/per-user rate limits and quotas, `no-new-privileges`, `cap_drop: [ALL]`, non-root containers, and digest-pinned base images.
- **Testing & CI:** Automated pre-push gate (`tools/run_all_checks.ps1` / `tools/run_all_checks.py`), GitHub Actions CI (`.github/workflows/ci.yml`), 36+ unit and integration test suites (`12-testing-validation/`), Next.js web contract tests (`web_contract.mjs`), mirror parity checks (`tools/sync_mirrors.py`), and benchmarking/simulation runners (`11-evaluation-benchmark/`).

---

## Quick Start

### Prerequisites
- Docker Desktop (or Docker Engine + Compose v2 on Linux/AWS)
- Python 3.10+ and Node.js 22+ (for local development, tests, and desktop provider)

### 1. Configure Environment
Copy `.env.example` to `.env` and set private values for all secrets (`POSTGRES_PASSWORD`, `COMPUTETORRENT_API_TOKEN`, `COMPUTETORRENT_SESSION_SECRET`, `COMPUTETORRENT_ADMIN_PASSWORD`, SMTP credentials, etc.):

```powershell
Copy-Item .env.example .env
```

### 2. Start the 7-Container Stack
Run the Windows helper script (or `docker compose -f docker-compose.local.yml up -d --build`):

```powershell
.\scripts\Start-ComputeTorrent.ps1 -WithPetals
```

Default local endpoints:
- **User Website:** `http://localhost:3001`
- **Submitter Portal:** `http://localhost:3000`
- **Admin Dashboard:** `http://localhost:3002`
- **Coordinator API:** `http://localhost:8001`

### 3. Connect Compute Providers
- **From source (Windows/Linux):**
  ```powershell
  python desktop/main.py
  ```
- **Windows installer:**
  ```powershell
  powershell -NoProfile -ExecutionPolicy Bypass -File 08-provider-node\05-desktop-app-shell\build_installer.ps1
  ```
- **Cloud / Kaggle GPU T4×2:** See [tools/kaggle/README.md](tools/kaggle/README.md) and [docs/AWS-PROVIDER-DEVICES-GUIDE.md](docs/AWS-PROVIDER-DEVICES-GUIDE.md).

### 4. Register a GGUF Model (Optional)
```powershell
python orchestrator/app/register_model.py qwen-small D:\models\model.gguf --label "Qwen small"
```

### 5. Run Verification Checks
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\run_all_checks.ps1
```

---

## Repository Structure

```text
Compute_Torrent/
├── docker-compose.local.yml          # 7-container stack (postgres, orchestrator, petals, swarm, website, portal, admin)
├── .env.example                      # Safe environment variable template
│
├── orchestrator/                     # Core Coordinator Backend (FastAPI + PostgreSQL + WebSocket, :8001)
│   ├── Dockerfile / requirements.txt
│   └── app/                          # APIs, auth, Petals/Sun planners, pools, scheduler, fault tolerance, sizing
│
├── 08-provider-node/                 # Canonical Provider Node & Distributed Petals Runtime
│   ├── 01-hardware-profiling/        # Host CPU/RAM/GPU telemetry
│   ├── 02-networking-client/         # Coordinator connectivity helpers
│   ├── 03-docker-sandbox/            # Container isolation helpers
│   ├── 04-webtorrent-sync/           # P2P shard sync helper (Node.js)
│   ├── 05-desktop-app-shell/         # CustomTkinter Provider App, rent limits, signed auto-updater & installer scripts
│   └── 06-petals-runtime/            # Dockerized Petals Gateway, generate_job, layer_server, relay & CUDA runtime
│
├── Website/                          # Main User Website & Model Studio (Next.js, :3001)
├── 01-submitter-portal/              # Mirrored Submitter Portal (Next.js, :3000 — synced via tools/sync_mirrors.py)
├── admin-dashboard/                  # Operator Admin Console (Next.js, :3002)
│
├── 04-task-slicer-scheduler/         # Prompt chunking & scheduling metadata
├── 05-allocator-churn/               # Standalone Petals block-interval & rebalance helpers (layer_planner.py)
├── 06-verification-engine/           # Hash, replica agreement, canary & Merkle transcript receipt verification
├── 07-network-layer/                 # WebTorrent transfer + libp2p discovery/relay service (swarm)
│
├── 11-evaluation-benchmark/          # Paper experiments, planner simulators, CSV exporters & E2E smoke tests
├── 12-testing-validation/            # 36+ automated Python unit/integration tests & web contract tests
├── tools/                            # Fleet management, CI checks, mirror sync, secret scan & Kaggle GPU provider
├── scripts/                          # Local Windows/PowerShell launchers & example recipes
├── infrastructure/                   # Local infrastructure & network helper scripts
├── desktop/                          # Standalone desktop provider mirror (synced with 08-provider-node/)
├── docs/                             # Architecture, security, paper mappings, guides, reports & module specs
└── legacy/                           # Preserved archived prototype & packaging directories
```

---

## Documentation

- [Setup & Operations Guide](docs/guides/IMPLEMENTATION-SETUP.md)
- [Security & Secret Rotation Guide](docs/SECURITY-SETUP.md)
- [Petals Paper Implementation Mapping](docs/PETALS-PAPER-IMPLEMENTATION.md)
- [Sun et al. Optimization Details](docs/sun-optimization.md)
- [AWS EC2 Provider Fleet Guide](docs/AWS-PROVIDER-DEVICES-GUIDE.md)
- [Benchmark Comparison Report](docs/comparing%20Benchmark.md)
- [Kaggle Free GPU Provider Guide](tools/kaggle/README.md)
