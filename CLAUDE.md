# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

ComputeTorrent runs LLM inference on volunteers' computers. A FastAPI coordinator plans and supervises the work, a Windows desktop app offers a computer's CPU/GPU, and Next.js portals submit prompts. It is also a research project: the layer-splitting path implements the two Petals papers (serving, recovery) and Sun et al., arXiv 2512.21884 (block placement, request routing).

## Commands

Development happens on Windows with PowerShell 5.1 (no `&&`). Python is 3.10, Node is 22.

```powershell
# Everything that must pass before a push: secrets, mirror drift, syntax, tests, npm audit, web builds
powershell -NoProfile -ExecutionPolicy Bypass -File tools\run_all_checks.ps1
# One step (secrets, mirrors, syntax, tests, audit, web), or all but the slow ones
powershell -NoProfile -ExecutionPolicy Bypass -File tools\run_all_checks.ps1 -Only tests
powershell -NoProfile -ExecutionPolicy Bypass -File tools\run_all_checks.ps1 -Skip web,audit

# Python packages for the tests (plus the CPU build of torch)
pip install -r orchestrator/requirements.txt -r 12-testing-validation/requirements.txt -r 08-provider-node/05-desktop-app-shell/requirements.txt

# One test file, one test. The files are unittest scripts; run them from their own folder.
cd 12-testing-validation
python test_sun_multi_route.py
python test_sun_multi_route.py MultiRouteTests.test_request_waits_for_a_provider_instead_of_failing

# The whole stack (needs .env, see .env.example). -WithPetals is for the layer-splitting path.
.\Start-ComputeTorrent.ps1 -WithPetals

# The provider app from source; its installer
python desktop\main.py
powershell -NoProfile -ExecutionPolicy Bypass -File 08-provider-node\05-desktop-app-shell\build_installer.ps1

# A web app (Website, 01-submitter-portal, admin-dashboard)
npm ci; npm run dev; npx tsc --noEmit; npm run build
```

Tests that import `hivemind` (`test_stage_recovery.py`, `test_transfer_compression.py`, one test in `test_live_telemetry_and_network.py`) run only in the Petals image, with the repository mounted:

```bash
docker run --rm --init --entrypoint python -v D:/ComputeTorrent/Compute_Torrent:/repo:ro -w /repo/12-testing-validation computetorrent-petals-gateway:local test_stage_recovery.py
# Real Petals servers on one computer: kills providers mid-answer and compares the text. ("shared": two replace one)
docker run --rm --init --entrypoint python -v D:/ComputeTorrent/Compute_Torrent:/repo:ro -w /repo/11-evaluation-benchmark computetorrent-petals-gateway:local smoke_stage_recovery.py shared
```

Deployment, the provider fleet, releases, benchmarks and mirror sync have skills in `.claude/skills/` and scripts in `tools/`. Use those instead of ad-hoc commands.

## Two separate inference paths

They share providers and accounts but no code, storage or scheduling:

| | GGUF tasks | Petals jobs ("Model Studio") |
|---|---|---|
| Unit of work | whole prompts, one provider each | consecutive Transformer layers of one model |
| API | `POST /api/tasks` in `main_production.py` | `POST /api/distributed/jobs` in `distributed.py` |
| State | PostgreSQL (`tasks.chunks` JSON) | SQLite (`jobs.sqlite3`, one JSON document per job) |
| Provider runs | llama.cpp container without network (`inference_runtime.py`) | Petals server container (`petals_control.py` → `06-petals-runtime/`) |
| Data path | prompts and weights over WebTorrent (`07-network-layer`) | hidden states over libp2p; weights from Hugging Face |
| Correctness | replica agreement: `verified` needs two providers of different owners, otherwise `unverified` and no credits | `route_proof`: the peers that ran match the plan |

## Life of a Petals job

1. `distributed.py` resolves the model to a commit, has providers measure it (`capacity_probe.py`) and plans under `dispatch_lock`: `placement()` → `sun_runtime.sun_plan()` → `sun_optimizer.py` (CG-BP, WS-RR). Without link measurements `auto` falls back to a memory-based split, and that run supplies the measurements. Nothing may `await` between planning and `scheduler.try_reserve`.
2. `run(job)` sends `petals_start` to each provider over its WebSocket and waits for `serving`.
3. The job goes to the **gateway** container (`06-petals-runtime/gateway.py`), which starts one `generate_job.py` process per job. That process is the Petals client: tokenizer, embeddings and LM head run there, on the coordinator's machine.
4. Progress and results go through files in the gateway's `/jobs`; `run()` polls them.

**Recovery** is split over both sides. `StageRunner` in `generate_job.py` keeps the inputs of every stage and replays them to a replacement only (Petals, Algorithm 1). The coordinator chooses the replacement, one provider or a chain of several (`fault_tolerance.find_replacement_chain`, Algorithm 3), loads it, and announces it via `/jobs/replace`. A lost control connection alone is not a failure while tokens keep arriving. After a coordinator restart `_continue_interrupted` resumes from the saved tokens.

**Execution mode** decides which parts of Sun et al. run at all. `ephemeral` (default): one container per job, so there is no waiting-aware routing and no spare replicas. `persistent`: shared warm pools (`model_pool_manager.py`), concurrent sessions, WS-RR with Eq. 20, and rebalancing (`pool_rebalancer.py`). `docs/PETALS-PAPER-IMPLEMENTATION.md` maps papers to code and lists the deviations; distributed fine-tuning is not implemented.

## Things that are easy to break

- **Mirrored folders.** `Website` = `01-submitter-portal`, and most of `08-provider-node` = `desktop`. Edit one, then run `python tools/sync_mirrors.py`. `backend/`, `frontend/`, `docker/`, `mock-server/`, `INSTALLER-PACKAGE/` and `ComputeTorrent-Provider-Node/` are old copies that the stack does not use. Do not fix things there, and do not delete them without asking.
- **The event loop.** Providers, portals and planning share one process. Plain database endpoints are `def`, so FastAPI runs them in a thread. In `async def` code use `asyncio.to_thread`, and in `distributed.py` `in_store`/`save_job`: one thread, so writes of a job stay in order.
- **`asyncio.to_thread` in `distributed.py` is patched by tests** to fake the gateway. Use it there only for gateway calls and model lookups; `in_store` and `run_in_executor` are for the rest.
- **Authentication.** The middleware reads `request.scope["path"]`, never `request.url`, which a forged `Host` header controls. New routes are protected unless they are added to `_PUBLIC_API_PATHS`. Handlers call `_current_principal` / `_principal`, which refuse when nobody is signed in. Users choose their own role, so a role never grants power over other users; check `is_operator`.
- **Three signing keys.** User JWTs (also known to the portals), admin JWTs (`COMPUTETORRENT_ADMIN_JWT_SECRET`, or a key kept in PostgreSQL; never for the portals), and the Ed25519 release key, whose private half stays with the operator.
- **`GET /api/distributed/jobs` is a short list** (`_SUMMARY_FIELDS`) with an ETag. Plans, timings, logs and results come from `GET /jobs/{id}`.
- **Gateway and job program ship together.** Compose mounts no source files. Rebuild the `petals` image after editing `06-petals-runtime/`.
- **Changing anything in `06-petals-runtime/` changes the runtime digest**, and every provider must rebuild its image (several GB). A provider container gets `layer_server.py`, `relay_transport.py` and `worker.py` mounted from the app but everything else from its image, so both must be updated together.
- **Pinned runtime.** The Petals image has old, fixed versions of torch, transformers and Petals. They have known vulnerabilities, which is why only `.safetensors` models are accepted (`model_adapter.py` blocks `torch.load`).
- **Provider limits are promises.** The owner confirms CPU, RAM and GPU limits; `rent_limits.py` checks the running container against them and stops the job on a mismatch. GPU memory is capped inside the process, since Docker cannot do it.
- **WebTorrent needs `secure: false`.** Version 3 otherwise opens with a handshake that version 2 peers in the field never answer.
- **Migrations.** There is no Alembic setup in use. New tables appear through `create_all`; new columns need an `ALTER TABLE ... IF NOT EXISTS` beside the existing ones in `main_production.py`. Tests use SQLite, production PostgreSQL.

## Tests

`test_sun_multi_route.Cluster` runs the real coordinator, scheduler and pools with fake providers and a fake gateway; extend it for anything about jobs, pools or recovery. `test_account_security.AccountTests` is the fixture for HTTP tests with a real database. `12-testing-validation/web_contract.mjs` runs the built web apps against a fake coordinator. `app_routes.all_routes` finds endpoint functions, as new FastAPI versions nest included routers.

Several tests measure time. If one fails only while the whole suite runs, run that file alone before drawing conclusions.
