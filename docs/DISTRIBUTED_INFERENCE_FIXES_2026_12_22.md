# ComputeTorrent Distributed Inference & Provider Auto-Update Engineering Report

**Date:** 2026-12-22  
**Target Workload:** `HuggingFaceTB/SmolLM-1.7B` (Revision `d7449ff7241c863f3e8accc475155f0f97afa011`, 24 Transformer layers, 2 safetensors shards totaling `6.38 GB`)  
**Deployment Topology:** Coordinator, Petals DHT/WSS Gateway, Submitter Portal, and Database hosted on AWS EC2 (`3.107.53.87`, Caddy TLS/WSS ingress); remote Windows provider nodes running the packaged `ComputeTorrent_Seeder.exe` desktop app.  
**Latest Commit on `origin/main`:** `f84fb7f` (plus doc update)

---

## 1. Executive Summary

This document records all root causes diagnosed, code fixes implemented, tests added, provider desktop releases published, and AWS EC2 operational changes performed to make distributed multi-provider inference (`SmolLM-1.7B`) reliable across WAN/WSS-relayed Windows provider PCs and an AWS-hosted coordinator.

### High-Level Outcomes
1. **Accurate per-layer weight accounting & truthful UI telemetry:** Eliminated double-counting on providers straddling multi-shard safetensors files (`12.76 GB` displayed vs `6.38 GB` actual checkpoint) and removed misleading local "Docker Desktop Disk R/W" copy for AWS-hosted runs.
2. **Reliable Provider Auto-Update (`v2026.12.22-autoupdate1` → `autoupdate3`):** Built and deployed an end-to-end auto-update channel with SHA-256 verification, HTTP Range resume, safe PyInstaller binary swap/rollback, live WebSocket push notifications, and atomic EC2 release publishing.
3. **True partial-layer downloading on both Providers and AWS Gateway:** Providers download and load only their assigned Transformer layers (`~1.5–2.75 GiB` per node instead of full `6.38 GB`), and the AWS EC2 Petals gateway downloads only non-layer embedding/norm weights (`384.0 MiB` instead of `6.38 GB`).
4. **Persistent cached-layer affinity across runs and server restarts:** Orchestrator reuses the last verified serving split for the same provider set from SQLite history, preventing unnecessary multi-GB re-downloads caused by micro-benchmark jitter or container restarts.
5. **AWS WAN / WSS Relay stability & DHT reliability:** Resolved WSS `1009 (message too big)` frame limits, `max_streams=16` exhaustion, Petals `/routes/probe` failures, `20s` DHT record expiry during CPU inference, and WAN RPC timeouts.
6. **AWS EC2 Disk Recovery & Benchmark Lockout:** Freed `11+ GB` on EC2 (now `14 GB` free / `53%` used), disabled single-node coordinator benchmarking across UI, orchestrator, and gateway so EC2 never re-downloads full `6.38 GB` checkpoints or swaps on its `1.9 GiB` RAM, and verified full **32/32 token** end-to-end distributed generation across all 3 remote Windows providers.

---

## 2. Detailed Issues, Root Causes & Fixes

### 2.1 Double-Counted Provider Targets & Misleading UI Copy (`f1b2578`)
- **Problem:**
  - `SmolLM-1.7B` total model weight size was `6.38 GB`, yet three providers displayed targets summing to `12.76 GB` (Provider 2 with layers `14–18` straddled both shards and displayed the full `6.38 GB`).
  - Runs could remain stuck in `Preparing layers` / `connecting` at `0 B` with no timeout or actionable failure reason.
  - The run UI displayed a local-only note mentioning "Docker Desktop Disk R/W stats" even though the coordinator/gateway ran on AWS.
- **Root Cause:**
  - `stage_shard_info()` summed whole safetensors shard file sizes for every shard touched by a stage rather than inspecting tensor byte ranges for the assigned layers.
  - Bootstrap probing and connecting lacked hard timeouts and did not surface `connect_step` progress; stale `layer_progress` persisted across runs.
  - Coordinator `lan_ip` rewrite could clobber public AWS IPs; gateway advertised private Docker bridge IPs in `bootstrap`.
- **Fixes:**
  - `orchestrator/app/shard_metadata.py`: Added HTTP Range safetensors header inspection (`_fetch_safetensors_header`, `compute_layer_bytes_from_headers`) to compute exact `assigned_layer_bytes` (`download_mode: "layer_slice"`) while retaining `whole_shard_bytes` for fallback reporting.
  - `08-provider-node/06-petals-runtime/gateway.py`: Filtered private/Docker bridge IPs from `bootstrap` when `PETALS_ADVERTISE_HOST` is public.
  - `08-provider-node/06-petals-runtime/bootstrap_probe.py`, `route_selection.py`, `worker.py`: Added hard timeouts (`asyncio.wait_for`, threaded `direct_probe_timeout`) and live `connect_step` updates.
  - `08-provider-node/06-petals-runtime/layer_server.py`: Recorded `mode: "whole_shard"` and `fallback_reason` in `slice_progress.json` when Range prefetch falls back.
  - `08-provider-node/05-desktop-app-shell/petals_control.py`: Reported truthful `connecting` state (`downloaded_bytes: None`, `percent: None`) and aligned numerator/denominator for `layer_slice` vs `whole_shard`.
  - `orchestrator/app/distributed.py` & `main_production.py`: Restricted `lan_ip` rewrite to loopback/private IPs only, filtered `layer_progress` by `job_id`, cleared stale progress on `None`, and added `COMPUTETORRENT_CONNECT_TIMEOUT_SECONDS` (default `120s`) with actionable error details.
  - `01-submitter-portal/` & `Website/` (`RunDetail.tsx`, `lib/portal.ts`, `DiagnosticBanner.tsx`): Separated `Total checkpoint weight size` from per-provider `assigned layers` / `whole shards` and replaced the Docker Desktop disk stats note with accurate runtime cache wording.

---

### 2.2 Reliable Provider Auto-Update System (`2ca75ea`)
- **Problem:** Remote provider PCs running the packaged Windows `.exe` (`ComputeTorrent_Seeder.exe`) were stuck on older builds (`2026.12.21-llama-capacity2`), causing runtime mismatches and requiring manual reinstalls on every PC.
- **Fixes:**
  - `orchestrator/app/main_production.py`:
    - Added `_read_provider_update_manifest()` serving `/api/provider-update/manifest` and `/api/provider-update/download` with `Cache-Control: no-store`.
    - Included `latest_provider_update` in `register_ack` and added live WebSocket push (`provider_update_available`) on heartbeat whenever `manifest.json` SHA-256 changes.
  - `08-provider-node/05-desktop-app-shell/provider_update.py`:
    - Implemented version + running-binary SHA-256 comparison (`is_update_available`) to handle same-day hotfixes without update loops.
    - Added chunked downloads with HTTP Range resume, 4 retries, and verified cache reuse (`stage_update`).
    - Implemented safe Windows PyInstaller one-file replacement (`restart_with_update`) that waits for both child and parent bootloader PIDs, preserves a `.bak` backup with automatic rollback on failure, and logs to `update.log`.
  - `08-provider-node/05-desktop-app-shell/production_seeder.py`:
    - Added update alert banner, persisted `auto_install_updates` setting (default `True`), instant update detection via `register_ack` + `provider_update_available` + 3-minute polling timer, and clean `close_application(for_update=True)`.
  - `08-provider-node/05-desktop-app-shell/publish_update.ps1`:
    - Added a one-command build and atomic EC2 upload script (`.new` → `mv -f`) with guard against overwriting the `ComputeTorrent-Provider-Installer.zip` directory.
- **Verified Live:** All 3 active provider PCs automatically detected, downloaded, replaced, and restarted cleanly across `v2026.12.22-autoupdate1`, `autoupdate2`, and `autoupdate3`.

---

### 2.3 Local Layer-Slice Loading Bug & `/routes/probe` Fix (`3358451`)
- **Problem:**
  - Providers failed during layer loading with `AssertionError: self_attn.q_proj.weight not in state dict`.
  - Gateway `/routes/probe` failed with `HTTP 500: P2PDaemonError: failed to connect to bootstrap peers`, and the UI only showed generic `HTTP Error 500`.
- **Root Cause:**
  - `_local_load_state_dict` in `layer_server.py` returned full tensor keys (`model.layers.18.self_attn.q_proj.weight`) instead of stripping `block_prefix` (`model.layers.18.`) as Petals expects.
  - `probe_route()` in `gateway.py` started a full DHT node instead of `dht_mode="client"` and had insufficient retry/timeout margin over WAN WSS relays.
- **Fixes:**
  - `08-provider-node/06-petals-runtime/layer_server.py`: Stripped `block_prefix` (with regex fallback for `layers|h|block|blocks.<idx>.`) inside `_local_load_state_dict`.
  - `08-provider-node/06-petals-runtime/gateway.py`: Updated `probe_route()` to use `dht_mode="client"`, increased retries (4 attempts, 2s backoff) and `relay_call` timeout (`90s`), and cleaned stale `processes[job_id]` / `.result.json` on retry to prevent HTTP `409`.
  - `orchestrator/app/distributed.py`: Surfaced JSON `detail` from gateway `HTTPError` responses, raised `/routes/probe` timeout to `95s`, and reused fresh valid `native_capacity` records (`< 1h`) in `profile_capacity()`.

---

### 2.4 AWS EC2 Disk Exhaustion & Client-Side Non-Layer Range Prefetch (`c2e234b`)
- **Problem:**
  - EC2 hit `[Errno 28] No space left on device` (`972 KB` free on the 28 GB root volume) because `generate_job.py` downloaded the entire `6.38 GB` `SmolLM-1.7B` checkpoint into EC2's Hugging Face cache even though the coordinator client only needs embeddings (`embed_tokens`) and final norm (`norm`) — all 24 Transformer layers run on provider PCs.
- **Fixes:**
  - `08-provider-node/06-petals-runtime/generate_job.py`: Implemented `prefetch_client_non_layer_weights()`, which inspects `model.safetensors.index.json` + safetensors headers and fetches **only** non-layer tensors via HTTP Range into `/cache/ct-client/`.
  - **Impact:** Reduced EC2 client download from **`6.38 GB` → `384.0 MiB`** (~94% reduction, verified live: `Ready non-layer weights for HuggingFaceTB/SmolLM-1.7B: 384.0 MiB (2 tensors)`).
  - **EC2 Disk Cleanup:** Deleted obsolete full-shard caches on EC2 (`SmolLM-1.7B` 6.3 GB, `bloom-560m` 1.1 GB, `bloomz-560m` 1.1 GB) and pruned unused Docker build cache (`3.03 GB`), bringing EC2 root disk from **86% used (`4.1 GB` free)** down to **49% used (`15 GB` free)**.

---

### 2.5 WSS Relay Framing, 20-Second DHT Expiry & WAN Inference Timeouts (`bd59864`)
- **Problem:**
  - During inference, WSS relay connections closed with `ConnectionClosedError: received 1009 (message too big)`.
  - Even after fixing EC2's relay frame size, Provider 1 (`seeder-c5b542bf`, layers `0–10`) opened `rpc_inference`, ran for ~20s, closed, and then **all blocks `0–10` vanished from the DHT** (`0 {} ... 10 {}`), leaving the retry loop stuck in `connecting_layers` for 10 minutes with no logged error.
- **Root Causes:**
  1. `relay_transport.py` used `CHUNK = 65536`, `FRAME = 65541`, and `max_streams = 16`, tripping Caddy/WS frame limits and stream caps on provider PCs.
  2. `layer_server.py` passed `update_period=10` without `expiration=...`; Petals computes `expiration = max(2 * update_period, 3) = 20 seconds`. On a CPU node running 11 float32 layers (~18–25s prefill) with all CPU cores saturated, DHT records expired before re-announcement, and `ModuleAnnouncerThread` attempted cross-provider `_ping_next_servers()` to EC2-only loopback relay ports with no exception recovery.
  3. `generate_job.py` used Petals defaults `connect_timeout=5`, `ping_timeout=2`, `use_server_to_server=True` (unusable across WSS relay loopback listeners), and `request_timeout=60`, while swallowing `make_sequence()` exceptions in `connecting_layers`.
  4. `gateway.py` opened job logs with `"w"`, wiping Attempt 1's traceback on recovery retries.
- **Fixes:**
  - `08-provider-node/06-petals-runtime/relay_transport.py`: Set `CHUNK = 16384`, `FRAME = 4 * 1024 * 1024`, `max_streams = 64`, `byte_limit = 4 * 2**30`, graceful `RESET` on stream overflow, and `[RELAY]` close logging.
  - `08-provider-node/06-petals-runtime/layer_server.py`:
    - Raised DHT TTL from `20s` to `300s` (`update_period=20, expiration=300`) and RPC timeouts (`request_timeout=300, step_timeout=300`).
    - Skipped cross-provider `_ping_next_servers()` when `transport == "wss"`.
    - Wrapped `ModuleAnnouncerThread.run()` in resilient retry handling so transient errors never permanently kill DHT announcements.
    - Capped CPU `torch.set_num_threads` to leave a core responsive for `p2pd`, DHT announcements, and WSS heartbeats.
  - `08-provider-node/06-petals-runtime/generate_job.py`: Set `connect_timeout=30`, `ping_timeout=10`, `request_timeout=300`, `max_retries=4`, `ban_timeout=5`, `use_server_to_server=False`; logged `connecting_layers` exceptions and per-stage inference timings with `flush=True`; reduced blind connect timeout from `600s` to `180s`.
  - `08-provider-node/06-petals-runtime/gateway.py`: Switched job log file to append mode (`"a"`) with attempt headers.
  - `08-provider-node/05-desktop-app-shell/petals_control.py`: Bind-mounted `relay_transport.py` alongside `layer_server.py` and bumped `PROVIDER_BUILD` to `2026.12.22-autoupdate3`.

---

### 2.6 Persistent Cached-Layer Affinity Across Restarts (`cf64a36`, `79f3a0e`)
- **Problem:** After restarting `orchestrator` on EC2, `profile_capacity` ran fresh micro-benchmarks where a different provider scored slightly higher, causing all 3 providers to rotate layer ranges (`0354: 0–9`, `39f0: 10–16`, `c5b5: 17–23`) and re-download weights from `0%` despite already having `c5b5: 0–10`, `0354: 11–16`, `39f0: 17–23` cached on disk.
- **Fixes:**
  - `orchestrator/app/distributed.py`: Added `cached_affinity_placement(spec, peers, past_jobs)` to inspect persistent SQLite job history (`store.all()`), locate the newest job for the exact `(model_id, revision)` where all stages reached `serving` (ignoring cancelled/partial runs), verify the same eligible provider set still meets layer capacity, and reuse that exact `(start, end)` split (`allocation_basis: "cached_layer_affinity"`).
  - Passed `past_jobs=store.all()` into `placement()` in both `run()` and `_try_dispatch_job()`.

---

### 2.7 Disable Single-Node Coordinator Benchmark & Prevent EC2 Swap Stall (`f84fb7f`)
- **Problem:** After all `32/32` distributed tokens completed cleanly on live run `3b77ad6951d9473a84a7edd662ed0bbd`, the run entered `Measuring performance` (`benchmarking`) and stalled because `benchmark: true` caused the EC2 gateway (only `1.9 GiB` RAM + `4 GiB` swap) to re-download the full `6.38 GB` model and thrash swap running a single-node CPU baseline.
- **Fixes:**
  - `01-submitter-portal/` & `Website/` (`pages/inference.tsx`, `lib/recipe.ts`, `components/RunDetail.tsx`): Removed the user-facing "Compare with a local CPU baseline" checkbox and locked `benchmark: false` across new runs, recipe validation, and Playground submissions.
  - `orchestrator/app/distributed.py` & `08-provider-node/06-petals-runtime/generate_job.py`: Enforced `benchmark = False` by default unless explicitly opted in via operator env `COMPUTETORRENT_ALLOW_COORDINATOR_BENCHMARK=1`.
  - Deployed updated `orchestrator`, `portal`, `website`, and `petals` on EC2 and deleted the `6.3 GB` benchmark download cache (restoring `14 GB` free / `53%` disk usage).

---

## 3. Live End-to-End Verification & Hardware Findings

### Verified Distributed Run (`3b77ad6951d9473a84a7edd662ed0bbd`)
- **Model:** `HuggingFaceTB/SmolLM-1.7B@d7449ff7241c863f3e8accc475155f0f97afa011` (`float32`, 24 layers across 3 remote Windows PCs via AWS EC2 WSS relay)
- **Cache Hit & Startup:** `13.97s` model load time (`100%` cached layers via `cached_layer_affinity`, `384 MiB` client non-layer cache on EC2)
- **Generated Output (`32/32` tokens):**
  > *"Imagine a computer as a busy person at a restaurant. If the restaurant has too many customers, the server can't handle them all. So, the computer shares"*
- **Measured Metrics:**
  - Finite logits: `100.0%` · Perplexity: `2.517` · Token confidence: `45.99%`
  - Prefill latency (24 layers on CPU + WAN): `99.41s`
  - Per-stage steady-state decode latency:
    - `seeder-c5b542bf` (`i5-4590`, Layers `0–10`, `2.75 GiB`): `~0.48s / tok`
    - `seeder-0354b6c4` (`i5-4460`, Layers `11–16`, `1.50 GiB`): `~0.48–0.52s / tok`
    - `seeder-39f0d71f` (`i5-6300U`, Layers `17–23`, `1.75 GiB`): `~1.03s / tok`
    - Combined decode speed: `~2.0s / tok` (`~0.5 tok/s` decode; `0.18 tok/s` overall including prefill)

### Provider GPU / CUDA Hardware Verification
- `seeder-0354b6c4` (`i5-4460`): `AMD Radeon R7 200 Series` (`2048 MiB`) + `Intel HD Graphics 4600` (`1024 MiB`) → `CUDA: False`
- `seeder-c5b542bf` (`i5-4590`): `AMD Radeon R7 200 Series` (`2048 MiB`) + `Intel HD Graphics 4600` (`1024 MiB`) → `CUDA: False`
- `seeder-39f0d71f` (`i5-6300U`): `Intel HD Graphics 520` (`1024 MiB`) → `CUDA: False`
- **Conclusion:** CUDA requires an NVIDIA GPU (GTX/RTX with ≥4 GB VRAM + Docker GPU runtime). Legacy 2 GB AMD Radeon R7 200 Series and Intel HD integrated graphics are accurately detected by the provider app and cleanly run in CPU mode.

---

## 4. Provider Desktop Releases Published to EC2

| Release Version | Key Changes | Rollout Status |
|---|---|---|
| `2026.12.22-autoupdate1` | Auto-update engine, truthful `connecting` progress, exact `layer_slice` accounting | Published & auto-installed on all 3 active PCs |
| `2026.12.22-autoupdate2` | Local safetensors `block_prefix` stripping fix (`_local_load_state_dict`) | Published & auto-installed on all 3 active PCs |
| `2026.12.22-autoupdate3` | `relay_transport.py` (`16 KiB` / `4 MiB` / `64` streams, bind-mounted), `layer_server.py` (`expiration=300`, resilient announcer, WSS ping skip, CPU thread cap) | Published (`SHA256: 62f5678a...`) & verified auto-downloaded (`200 OK` × 3) |

---

## 5. Automated Test Verification

All **11 regression and unit tests** pass (`py -m unittest`):

- **`12-testing-validation/test_smollm_accounting_and_connecting.py` (8 tests):**
  1. `test_smollm_three_provider_split_avoids_double_counting_straddling_shards`
  2. `test_whole_shard_fallback_reports_truthful_mode_when_headers_unavailable`
  3. `test_petals_control_connecting_does_not_fabricate_zero_byte_download_and_tracks_fallback`
  4. `test_bootstrap_probe_times_out_cleanly_instead_of_hanging_in_connecting`
  5. `test_ui_copy_has_no_local_docker_desktop_disk_stats_note`
  6. `test_local_slice_hook_strips_block_prefix_for_petals_state_dict`
  7. `test_client_non_layer_range_prefetch_downloads_only_embeddings_and_head`
  8. `test_cached_affinity_placement_reuses_last_serving_split_and_skips_cancelled`
- **`12-testing-validation/test_provider_auto_update.py` (3 tests):**
  9. `test_version_and_sha_detection_handles_same_day_tags_hotfixes_and_no_loops`
  10. `test_stage_update_supports_http_range_resume_and_reuses_verified_cache`
  11. `test_evaluate_manifest_and_one_shot_notice`

---

## 6. Commit History (`origin/main`)

| Commit | Summary |
|---|---|
| `f1b2578` | Model stuck and size issue (per-layer shard accounting, AWS connecting timeouts, UI copy) |
| `2ca75ea` | Provider app auto-update system + EC2 publish pipeline + unit tests |
| `3358451` | Local safetensors `block_prefix` stripping, cache-stable placement, and WSS `/routes/probe` fix |
| `c2e234b` | Client-side non-layer HTTP Range prefetch (`384 MiB` vs `6.38 GB`) on gateway `generate_job.py` |
| `bd59864` | Petals DHT `300s` expiry, resilient announcer, WSS relay limits (`16 KiB`/`4 MiB`/`64` streams), WAN timeouts, `autoupdate3` |
| `cf64a36` | Persistent `cached_layer_affinity` placement across restarts + regression test |
| `79f3a0e` | Pass `past_jobs=store.all()` into `_try_dispatch_job` placement |
| `34a4a15` | Add missing `import time` in `gateway.py` and initial engineering summary doc |
| `f84fb7f` | Disable coordinator single-node benchmark by default in UI, orchestrator, and gateway |
