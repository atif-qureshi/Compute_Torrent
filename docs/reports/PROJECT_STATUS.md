# ComputeTorrent — Project Status & Admin Dashboard Architecture

**Last Updated:** 2026-12-13  
**Status:** Implementing & Verifying Dedicated Admin Dashboard (`admin-dashboard`)

---

## 1. Existing Architecture Summary (Verified from Repository)

ComputeTorrent is a distributed volunteer-computing platform built around a Python FastAPI coordinator, PostgreSQL persistence, a WebTorrent/libp2p network overlay, a Petals distributed Transformer gateway, a Windows desktop provider application, and Next.js web applications.

### Existing Services & Compose Layout

- **Canonical Root Compose File:** `docker-compose.local.yml` (the active stack started by `Start-ComputeTorrent.ps1` and `Run-All.bat`; `docker/docker-compose.yml` is a separate legacy Compose file for the copied `backend/` and `frontend/` directories).
- **Docker Bridge Network:** `computetorrent`
- **Existing Services & Host Port Mappings (`docker-compose.local.yml`):**

| Service | Container Name | Source Path | Container Port | Host Port | Notes |
|---|---|---|---|---|---|
| `postgres` | `computetorrent-postgres` | `postgres:18-alpine` | `5432` | internal (`computetorrent` net) | Persistent volume `postgres_data_v18` |
| `orchestrator` | `computetorrent-orchestrator` | `./orchestrator` | `8001` | `${COMPUTETORRENT_BIND_IP:-127.0.0.1}:8001` | FastAPI REST + `/ws/seeder` + `/ws/petals-relay` |
| `swarm` | `computetorrent-swarm` | `./07-network-layer` | `4001`, `9100` | `127.0.0.1:4001`, `${COMPUTETORRENT_LIBP2P_BIND_IP:-127.0.0.1}:9100` | WebTorrent + libp2p overlay |
| `petals` | `computetorrent-petals` | `./08-provider-node/06-petals-runtime` | `8002`, `8003`, `31331` | `127.0.0.1:8002`, `127.0.0.1:8003`, `${COMPUTETORRENT_BIND_IP:-127.0.0.1}:31331` | Petals coordinator gateway |
| `portal` | `computetorrent-portal` | `./01-submitter-portal` | `3000` | `${COMPUTETORRENT_PORTAL_BIND_IP:-0.0.0.0}:3000` | Next.js 14 Submitter Portal |
| `website` | `computetorrent-website` | `./Website` | `3000` | `${COMPUTETORRENT_WEBSITE_BIND_IP:-0.0.0.0}:3001` | Next.js 14 Website & Auth Hub (occupies host port **3001**) |
| `admin-dashboard` *(new)* | `computetorrent-admin` | `./admin-dashboard` | `3002` | `${COMPUTETORRENT_ADMIN_BIND_IP:-0.0.0.0}:${COMPUTETORRENT_ADMIN_PORT:-3002}` | Standalone Admin Dashboard (`image: admin-dashboard`) |

> **Port Decision:** Host port `3001` is already bound by the existing `website` service in `docker-compose.local.yml`. To avoid breaking any existing service or port mapping, the `admin-dashboard` service uses dedicated unused host port **`3002`** (configurable via `COMPUTETORRENT_ADMIN_PORT`).

---

## 2. Tech Stack & Design System

- **Backend Orchestrator (`orchestrator/app/`):** Python 3.10, FastAPI, Uvicorn, SQLAlchemy, PostgreSQL, SQLite (`jobs.sqlite3` for Petals distributed jobs), PBKDF2-SHA256 & HMAC-SHA256 HS256 JWTs (`auth.py`).
- **Web Portals (`01-submitter-portal/`, `Website/`, `admin-dashboard/`):** Next.js `14.2.35`, React `18.2.0`, TypeScript `5.2.2`.
- **Design System (`01-submitter-portal/styles/globals.css`):**
  - Typography: `Manrope` (headings) & `DM Sans` (body), monospace `ui-monospace, SFMono-Regular, Consolas`.
  - Light/Dark theme CSS variables: `--bg: #f6f7f9`, `--surface: #fff`, `--subtle: #f9fafb`, `--ink: #202532`, `--muted: #697386`, `--border: #e5e8ee`, `--accent: #5750d5`, `--accent-soft: #eeedff`, `--green: #13775e`, `--red: #b13e42`.
  - UI Conventions: fixed `236px` sidebar, `66px` topbar with sync status + profile popover, 4-column `.metrics` KPI grid with top accent rule, `.panel` sections with `.toolbar` (search + filter), `.table-wrap` tables, `.pagination`, native `<dialog class="dialog">` modals, `.badge` status pills, `.resource-bar` & `.layer-bar`.

---

## 3. Backend APIs & WebSocket Surface

### Existing Orchestrator Endpoints Used
- `GET /api/health` — Backend health, database status, active seeder count
- `GET /api/network` — Swarm overlay status, LAN/WAN provider counts, host LAN detection
- `GET /api/seeders` — Registered/active seeder metadata and sanitized hardware profiles
- `DELETE /api/seeders/{node_id}/credential` — Credential revocation
- `GET /api/tasks`, `GET /api/tasks/{task_id}` — GGUF chunk tasks
- `GET /api/distributed/status`, `GET /api/distributed/jobs`, `GET /api/distributed/jobs/{id}` — Petals gateway, provider readiness, distributed Transformer jobs
- `WS /ws/seeder` — Provider WebSocket lifecycle (`auth_challenge`, `register`, `heartbeat`, `status_update`, `result_submit`, `petals_capacity_result`)

### Admin Backend Extensions (`orchestrator/app/admin_routes.py`)
- `POST /api/admin/login` — Validates `email` & `password` against `COMPUTETORRENT_ADMIN_EMAIL` and `COMPUTETORRENT_ADMIN_PASSWORD` / `COMPUTETORRENT_ADMIN_PASSWORD_HASH`; issues admin HS256 JWT (`role: "admin"`).
- `GET /api/admin/me` — Validates active admin JWT & revocation status.
- `POST /api/admin/logout` — Revokes active admin JWT (`jti`) server-side.
- `POST /api/admin/ws-ticket` — Issues short-lived (5 min) WebSocket-only ticket for `/ws/admin`.
- `GET /api/admin/overview` — Live device counts (`total`, `online`, `idle`, `working`, `paused`, `offline`), unified task/job state counts, aggregate reported bandwidth, backend start time & uptime, DB latency, Petals/Swarm health, global scheduler state.
- `GET /api/admin/nodes` — Full operational node view (hardware specs, connection IP, LAN/WAN mode, geographic classification/lookup, control heartbeat age, latency, reported bandwidth or `null`, paused state).
- `GET /api/admin/tasks` — Unified view across GGUF tasks and Petals distributed Transformer layer jobs with stage breakdown, layer ranges (`start`–`end`), progress, duration, and retry eligibility.
- `GET /api/admin/analytics` — Real rolling time-series snapshots (device/task/bandwidth/latency history), task status distribution, geographic node breakdown, and per-node bandwidth/latency.
- `GET /api/admin/logs` — Filtered live backend event buffer (`INFO`, `WARNING`, `ERROR`, `DEBUG`).
- `POST /api/admin/nodes/{node_id}/disconnect` — Disconnects active provider WebSocket.
- `POST /api/admin/nodes/{node_id}/pause` & `POST /api/admin/nodes/{node_id}/resume` — Pauses/resumes task & layer assignment for a specific node.
- `POST /api/admin/nodes/{node_id}/ping` & `POST /api/admin/ping-all` — Sends WebSocket control ping and checks socket reachability/heartbeat age.
- `POST /api/admin/scheduler/pause` & `POST /api/admin/scheduler/resume` — Global task assignment pause/resume toggle.
- `POST /api/admin/tasks/{task_id}/retry` — Retries failed GGUF task chunks or re-submits failed/cancelled Petals distributed jobs when gateway capacity allows.
- `WS /ws/admin` — Authenticated real-time stream pushing structured backend events (`connection`, `heartbeat`, `task`, `block`, `verification`, `network`, `system`, `admin`) and periodic telemetry snapshots (`telemetry_snapshot`).

### Unsupported / Partial Telemetry Notes
- **Per-NIC OS network upload/download counters (`net_tx_bps`, `net_rx_bps`)**: Current desktop provider builds report model-layer download `speed_bps` during Petals weight preparation (`layer_progress.speed_bps`), not continuous OS NIC tx/rx byte counters. Where OS-level upload/download speed is not reported by connected providers, the Admin Dashboard displays `N/A` rather than fabricating numbers.
- **Geographic IP lookup for private/LAN IPs**: Providers on private RFC1918/loopback addresses are honestly labeled `Private LAN` (`Local Network`). Public WAN client IPs use cached GeoIP lookup if outbound lookup succeeds, otherwise `Not Available`.

---

## 4. Admin Dashboard Security & Configuration

- **Initial Admin Account Setup (Environment Variables Only):**
  - `COMPUTETORRENT_ADMIN_EMAIL` (default `admin@computetorrent.com`)
  - `COMPUTETORRENT_ADMIN_PASSWORD` or `COMPUTETORRENT_ADMIN_PASSWORD_HASH` (configured in root `.env`, validated exclusively on the backend `orchestrator` container)
  - `COMPUTETORRENT_ADMIN_SESSION_SECRET` (signs `HttpOnly`, `SameSite=Lax` cookie `ct_admin_session` in `admin-dashboard`)
  - `COMPUTETORRENT_COOKIE_SECURE` (`false` for HTTP local/LAN, `true` behind HTTPS/TLS ingress)
- **Route Protection:**
  - Unauthenticated `/` redirects to `/login`; authenticated `/` redirects to `/dashboard`.
  - All dashboard routes (`/dashboard`, `/devices`, `/tasks`, `/logs`, `/analytics`, `/system`) and BFF routes (`/api/admin/*`) enforce server-side session & backend admin JWT verification.
  - Credentials and bearer tokens are never embedded in client-side frontend code or stored in `localStorage`.

---

## 5. Deployment, Local Access & AWS EC2 Security Group

- **Docker Image Name:** `admin-dashboard`
- **Dedicated Host Port:** `3002` (container port `3002`)
- **Local Access URL:** `http://localhost:3002` (or `http://127.0.0.1:3002`)
- **Build & Start Commands:**
  ```powershell
  docker compose -f docker-compose.local.yml build admin-dashboard orchestrator
  docker compose -f docker-compose.local.yml up -d
  ```
  *(Use `docker compose -f docker-compose.local.yml --profile petals up -d --build` when starting with Petals gateway; note `petals` service runs in the stack).*
- **AWS EC2 Security Group Inbound Rules (for remote deployment):**
  - `TCP 3002`: Allow **Admin Dashboard** (`admin-dashboard`) from trusted admin CIDR / VPN IP only (strongly recommended to restrict to operator IP/CIDR or put behind an HTTPS ALB/Nginx TLS proxy).
  - `TCP 8001`: Allow **Orchestrator REST & WebSocket (`/ws/admin`, `/ws/seeder`)** from trusted provider/browser origins or reverse-proxy behind TLS (`443` -> `3002` & `8001` so `wss://` works cleanly).
  - Keep `5432` (PostgreSQL), `4001` (Swarm internal API), `8002`/`8003` (Petals internal) closed to public inbound traffic (`127.0.0.1` / Docker bridge only).

---

## 6. Implementation & Verification Checklist

- [x] Stage 1: Repository inspection & `PROJECT_STATUS.md` creation
- [ ] Stage 2: Backend admin authentication, event ring buffer, `/ws/admin`, and operational controls (`orchestrator/app/`)
- [ ] Stage 3: Standalone Next.js `admin-dashboard` application, design system, auth & BFF routes
- [ ] Stage 4: Dashboard modules (Overview, Devices, Tasks, Live Logs, Analytics & Geo, System Health & Controls)
- [ ] Stage 5: Optimized `admin-dashboard/Dockerfile` & `docker-compose.local.yml` integration
- [ ] Stage 6: Build `admin-dashboard` image, start containers, and run end-to-end verification (auth, WS, APIs, controls, compatibility)
