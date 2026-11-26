# ComputeTorrent Website

Unified Public Landing Page, Role-Based Authentication, Gated Download Hub, Private Model Registry, and Multi-Tenant Web Portal for ComputeTorrent.

## Structure
- `pages/index.tsx` — Public Landing Page (`/`) with Hero, Live Public Telemetry, Key Features, Role Overview, and Access Flow.
- `pages/register.tsx` — Role-based registration (`Model Requester`, `Worker Node`, `Full Node`).
- `pages/login.tsx` — Account login (with optional local operator fallback).
- `pages/hub.tsx` — Post-login gated Access & Download Hub (Desktop Installer download, dynamic pre-configured `docker-compose.yml` + `docker run` snippet with personal Node API Token, and Portal launch).
- `pages/workspace.tsx` — Isolated account overview inside the Web Portal.
- `pages/models.tsx` — Tenant-isolated Private Model Registry (`.gguf` upload or Hugging Face / custom config).
- `pages/inference.tsx`, `deployments.tsx`, `nodes.tsx`, `monitoring.tsx`, `history.tsx`, `credits.tsx`, `settings.tsx`, `help.tsx` — Integrated Portal views matching the existing design system (`styles/globals.css`).
- `pages/api/` — Session management, JWT auth proxy, multipart model upload, gated desktop & Docker Compose downloads, and coordinator proxy.

## Running Standalone
```bash
npm install
npm run dev
```

Set environment variables matching the root `.env`:
- `COMPUTETORRENT_ORCHESTRATOR_API_URL=http://127.0.0.1:8001/api`
- `COMPUTETORRENT_SESSION_SECRET=<64+ char secret>`
- `COMPUTETORRENT_JWT_SECRET=<same secret as orchestrator>`
- `COMPUTETORRENT_API_TOKEN=<optional operator token>`

See `DESIGN_AUDIT.md` for the full extracted design system tokens.
