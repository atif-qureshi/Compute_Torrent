"""Authenticated local Petals DHT and bounded inference-process supervisor."""
import asyncio
import hmac
import ipaddress
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(os.getenv("PETALS_JOB_DIR", "/jobs"))
ROOT.mkdir(parents=True, exist_ok=True)
TOKEN = os.environ["COMPUTETORRENT_API_TOKEN"]
LOCK = threading.Lock()
MAX_CONCURRENT_JOBS = max(1, int(os.getenv("PETALS_MAX_CONCURRENT_JOBS", "4")))
processes = {}
bootstrap = []
dht = None
relay_broker = None
relay_loop = None


def relay_call(coroutine, timeout=90):
    if relay_loop is None:
        raise RuntimeError("Petals relay is not configured")
    return asyncio.run_coroutine_threadsafe(coroutine, relay_loop).result(timeout=timeout)


def start_relay(endpoint=None):
    global relay_broker, relay_loop
    from relay_transport import Broker, serve_broker, relay_url
    if endpoint is None:
        endpoint = os.getenv("PETALS_RELAY_PUBLIC_URL", "").strip()
    if not endpoint:
        return
    try:
        endpoint = relay_url(endpoint)
    except Exception:
        return
    if relay_broker is not None:
        return  # Existing routes retain their own origin; never mutate global trust.
    relay_broker = Broker(endpoint)
    relay_loop = asyncio.new_event_loop()
    ready = threading.Event()
    failure = []
    def run():
        asyncio.set_event_loop(relay_loop)
        try:
            relay_loop.run_until_complete(serve_broker(relay_broker))
            ready.set()
            relay_loop.run_forever()
        except Exception as exc:
            failure.append(exc)
            ready.set()
    threading.Thread(target=run, daemon=True).start()
    if not ready.wait(15) or failure:
        raise RuntimeError("Petals relay listener could not start")


async def _verify_relay_tcp(port: int, timeout: float = 6.0) -> bool:
    """Confirm end-to-end TCP reachability through the WSS relay to the worker's port 31330."""
    writer = None
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), timeout)
        # Wait briefly to ensure the remote Mux did not immediately RESET (which happens if 127.0.0.1:31330 refused).
        try:
            peek = await asyncio.wait_for(reader.read(16), 0.35)
            if peek == b"":
                return False
        except asyncio.TimeoutError:
            # Open idle TCP socket waiting for libp2p multistream-select -> port 31330 accepted!
            pass
        return True
    except Exception:
        return False
    finally:
        if writer is not None:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass


async def probe_route(route_id, peer_id):
    from hivemind.p2p import P2P
    route = relay_broker.leases.get(route_id)
    if not route or route["mux"] is None or route["mux"].closed:
        raise ValueError("Provider relay is not connected")
    port = route["listener"].sockets[0].getsockname()[1]
    last_exc = None
    for attempt in range(2):
        if route["mux"] is None or route["mux"].closed:
            raise ValueError("Provider relay disconnected during probe")
        peer = None
        try:
            peer = await P2P.create(
                initial_peers=[f"/ip4/127.0.0.1/tcp/{port}/p2p/{peer_id}"],
                no_listen=True, dht_mode="client", use_relay=False, use_auto_relay=False,
                auto_nat=False, nat_port_map=False, startup_timeout=12,
            )
            if not any(str(p.peer_id) == peer_id for p in await peer.list_peers()):
                raise ValueError("Worker runtime identity mismatch")
            return {"status": "verified", "peer_id": peer_id, "route": "wss", "probe_mode": "p2p"}
        except Exception as exc:
            last_exc = exc
            print(
                f"[PROBE] attempt {attempt + 1}/2 failed for node={route.get('node_id')} "
                f"port={port} peer={peer_id}: {exc}",
                flush=True,
            )
            if attempt < 1:
                await asyncio.sleep(1.5)
        finally:
            if peer is not None:
                await peer.shutdown()
    # If the temporary client-to-client p2pd bootstrap flaked, verify live end-to-end TCP
    # reachability through the active WSS mux to the worker's libp2p listener (port 31330).
    if route["mux"] is not None and not route["mux"].closed and await _verify_relay_tcp(port):
        print(
            f"[PROBE] p2p bootstrap flaked for node={route.get('node_id')} port={port}, "
            "but live WSS mux + TCP handshake to worker port 31330 succeeded; accepting route",
            flush=True,
        )
        return {"status": "verified", "peer_id": peer_id, "route": "wss", "probe_mode": "tcp_fallback"}
    raise RuntimeError(f"{last_exc} (node={route.get('node_id')}, port={port})")



def summarize_dht_module_infos(module_infos, num_blocks, *, stale_after_seconds=120.0, now=None):
    """Build structured per-layer and per-peer DHT discovery diagnostics."""
    now = time.time() if now is None else float(now)
    num_blocks = max(0, int(num_blocks))
    layers_out = []
    by_peer = {}
    missing_layers = []

    for idx in range(num_blocks):
        info = module_infos[idx] if idx < len(module_infos) else None
        servers = getattr(info, "servers", None) if info is not None else None
        if servers is None and isinstance(info, dict):
            servers = info.get("servers")
        layer_peers = []
        for peer_id, srv in (servers or {}).items():
            pid = str(peer_id)
            if isinstance(srv, dict):
                state = str(srv.get("state", "unknown"))
                throughput = srv.get("throughput")
                last_seen = srv.get("last_seen_at") or srv.get("expiration_time")
            else:
                raw_state = getattr(srv, "state", "unknown")
                state = getattr(raw_state, "name", str(raw_state))
                throughput = getattr(srv, "throughput", None)
                last_seen = getattr(srv, "last_seen_at", None)
            stale = False
            if isinstance(last_seen, (int, float)):
                stale = (now - float(last_seen)) > float(stale_after_seconds)
            if state.lower() in {"offline", "broken"}:
                stale = True
            entry = {
                "peer_id": pid,
                "state": state,
                "throughput": round(float(throughput), 4) if isinstance(throughput, (int, float)) else None,
                "last_seen_at": float(last_seen) if isinstance(last_seen, (int, float)) else None,
                "stale": stale,
            }
            layer_peers.append(entry)
            agg = by_peer.setdefault(
                pid,
                {
                    "peer_id": pid,
                    "layers": [],
                    "state": state,
                    "throughput": entry["throughput"],
                    "last_seen_at": entry["last_seen_at"],
                    "stale": stale,
                },
            )
            agg["layers"].append(idx)
            if stale:
                agg["stale"] = True
        healthy_count = sum(1 for p in layer_peers if not p["stale"])
        if healthy_count == 0:
            missing_layers.append(idx)
        layers_out.append({
            "layer": idx,
            "advertiser_count": len(layer_peers),
            "healthy_advertiser_count": healthy_count,
            "peers": layer_peers,
        })

    advertisers = []
    for agg in by_peer.values():
        sorted_layers = sorted(set(agg["layers"]))
        ranges = []
        for layer_i in sorted_layers:
            if ranges and ranges[-1][1] == layer_i:
                ranges[-1][1] = layer_i + 1
            else:
                ranges.append([layer_i, layer_i + 1])
        advertisers.append({
            "peer_id": agg["peer_id"],
            "layer_count": len(sorted_layers),
            "ranges": ranges,
            "state": agg["state"],
            "throughput": agg["throughput"],
            "last_seen_at": agg["last_seen_at"],
            "stale": agg["stale"],
        })
    advertisers.sort(key=lambda a: (a["ranges"][0][0] if a["ranges"] else 10**9, a["peer_id"]))
    return {
        "inspected_at": now,
        "num_blocks": num_blocks,
        "coverage_complete": num_blocks > 0 and not missing_layers,
        "missing_layers": missing_layers,
        "advertiser_count": len(advertisers),
        "stale_advertiser_count": sum(1 for a in advertisers if a["stale"]),
        "advertisers": advertisers,
        "layers": layers_out,
    }


def inspect_dht_prefix(prefix, num_blocks):
    """Query live Petals DHT for all block advertisers under `prefix`."""
    if dht is None or not dht.is_alive():
        raise RuntimeError("Petals DHT is not ready")
    from petals.utils.dht import get_remote_module_infos

    uids = [f"{prefix}.{i}" for i in range(int(num_blocks))]
    infos = get_remote_module_infos(dht, uids, latest=True)
    summary = summarize_dht_module_infos(infos, int(num_blocks))
    summary["prefix"] = prefix
    return summary


def prune_job_files(folder, running, *, max_age=None, max_bytes=None, now=None):
    """Delete files of finished jobs: old ones, then the oldest until the rest fits.

    The coordinator has saved the results long before; these copies are for looking
    at logs, and for a coordinator that restarts while an answer is being finished.
    """
    now = time.time() if now is None else now
    max_age = float(os.getenv("PETALS_JOB_FILES_HOURS", "72")) * 3600 if max_age is None else max_age
    max_bytes = float(os.getenv("PETALS_JOB_FILES_MB", "500")) * 1024 ** 2 if max_bytes is None else max_bytes
    jobs = {}
    for path in Path(folder).iterdir():
        match = re.match(r"([a-f0-9]{32})\.", path.name)
        if match and path.is_file():
            stat = path.stat()
            used, size, files = jobs.get(match[1], (0, 0, []))
            jobs[match[1]] = max(used, stat.st_mtime), size + stat.st_size, files + [path]
    total, deleted = sum(size for _, size, _ in jobs.values()), []
    for job_id, (used, size, files) in sorted(jobs.items(), key=lambda item: item[1][0]):
        if job_id in running or (now - used < max_age and total <= max_bytes):
            continue
        for path in files:
            path.unlink(missing_ok=True)
        total -= size
        deleted.append(job_id)
    return deleted


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.handle_request()

    def do_POST(self):
        self.handle_request()

    def handle_request(self):
        if not TOKEN or not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + TOKEN):
            return self.reply(401, {"detail": "Authentication required"})
        try:
            if self.command == "GET" and self.path == "/health":
                alive = dht is not None and dht.is_alive()
                return self.reply(200 if alive else 503, {
                    "status": "ready" if alive else "unavailable", "bootstrap": bootstrap if alive else [],
                    "network_revision": 2,
                    "relay_enabled": bool(relay_broker is not None and relay_loop and relay_loop.is_running()),
                })
            if self.command == "GET" and self.path.startswith("/jobs/"):
                id = self.path.split("/")[-1]
                if not re.fullmatch(r"[a-f0-9]{32}", id):
                    return self.reply(400, {"detail": "Invalid job ID"})
                def tail_job_log(job_id: str, limit: int = 50):
                    log_file = ROOT / (job_id + ".log")
                    if not log_file.is_file():
                        return []
                    try:
                        lines = [ln for ln in log_file.read_text(errors="replace").splitlines() if ln.strip()]
                        return [ln[-280:] for ln in lines[-limit:]]
                    except Exception:
                        return []

                output = ROOT / (id + ".result.json")
                if output.exists():
                    payload = json.loads(output.read_text())
                    if isinstance(payload, dict) and not payload.get("gateway_log_tail"):
                        payload["gateway_log_tail"] = tail_job_log(id)
                    return self.reply(200, payload)
                exit_code = None
                with LOCK:
                    proc = processes.get(id)
                    if proc and proc.poll() is None:
                        progress = ROOT / (id + ".progress.json")
                        payload = json.loads(progress.read_text()) if progress.exists() else {"status": "running"}
                        if isinstance(payload, dict):
                            payload["gateway_log_tail"] = tail_job_log(id)
                        return self.reply(200, payload)
                    if proc is not None and proc.poll() is not None:
                        exit_code = proc.returncode
                        processes.pop(id, None)
                if exit_code in (-9, 137):
                    err_msg = (
                        f"Gateway inference process was killed by OS Out-Of-Memory (SIGKILL, exit code {exit_code}). "
                        "Increase coordinator RAM/swap or use a smaller model; see gateway job log."
                    )
                elif exit_code is not None:
                    err_msg = f"Runtime exited unexpectedly (exit code {exit_code}) before producing a result; see gateway job log"
                else:
                    err_msg = "Runtime exited or restarted before producing a result; see gateway job log"
                failed_payload = {"status": "failed", "error": err_msg, "gateway_log_tail": tail_job_log(id)}
                if exit_code is not None:
                    try:
                        output.write_text(json.dumps(failed_payload))
                    except Exception:
                        pass
                return self.reply(200, failed_payload)
            length = int(self.headers.get("Content-Length", 0))
            if self.command != "POST" or not 0 < length <= 131072:
                return self.reply(400, {"detail": "Invalid request"})
            data = json.loads(self.rfile.read(length))
            if self.path.startswith("/routes"):
                if self.path == "/routes" and re.fullmatch(r"[a-f0-9]{32}", data.get("job_id", "")):
                    pub_url = data.get("public_url") or os.getenv("PETALS_RELAY_PUBLIC_URL", "").strip()
                    if not pub_url:
                        return self.reply(503, {"detail": "No relay origin configured for this assignment"})
                    from relay_transport import relay_url
                    pub_url = relay_url(pub_url)
                    with LOCK:
                        if relay_broker is None:
                            start_relay(pub_url)
                    if relay_broker is None:
                        return self.reply(503, {"detail": "Petals relay is disabled"})
                    node = data.get("node_id", "")
                    if not isinstance(node, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", node):
                        return self.reply(400, {"detail": "Invalid provider identity"})
                    return self.reply(201, relay_call(relay_broker.create(data["job_id"], node, public_url=pub_url)))
                if relay_broker is None:
                    return self.reply(503, {"detail": "Petals relay is disabled"})
                if self.path == "/routes/revoke":
                    relay_call(relay_broker.revoke(data.get("id", "")))
                    return self.reply(200, {"status": "revoked"})
                if self.path == "/routes/probe" and re.fullmatch(r"[A-Za-z0-9]{16,128}", data.get("peer_id", "")):
                    return self.reply(200, relay_call(probe_route(data.get("id"), data["peer_id"])))
                return self.reply(400, {"detail": "Invalid route request"})
            if self.path == "/dht/inspect":
                prefix = str(data.get("prefix") or "").strip()
                num_blocks = int(data.get("num_blocks") or 0)
                if not re.fullmatch(r"ct-(?:pool-)?[a-f0-9]{16,32}", prefix) or not 1 <= num_blocks <= 256:
                    return self.reply(400, {"detail": "Valid DHT prefix and num_blocks (1-256) are required"})
                return self.reply(200, inspect_dht_prefix(prefix, num_blocks))
            if self.path == "/cancel":
                target_id = data.get("id")
                with LOCK:
                    proc = processes.pop(target_id, None)
                    if proc and proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
                return self.reply(200, {"status": "stopped"})
            if self.path == "/jobs/replace":
                # One provider, or the chain of providers that share the lost layers.
                job_id, failed, stages = data.get("id", ""), data.get("failed_peer_id", ""), data.get("stages")
                single = stages is None
                stages = [data.get("stage") or {}] if single else stages
                peer = r"[A-Za-z0-9]{16,128}"
                if (not re.fullmatch(r"[a-f0-9]{32}", job_id) or not re.fullmatch(peer, str(failed))
                        or not isinstance(stages, list) or not 1 <= len(stages) <= 32
                        or not all(isinstance(s, dict) and re.fullmatch(peer, str(s.get("peer_id", ""))) for s in stages)
                        or not (single or all(type(s.get("start")) is int and type(s.get("end")) is int
                                              and 0 <= s["start"] < s["end"] for s in stages)
                                and all(a["end"] == b["start"] for a, b in zip(stages, stages[1:])))):
                    return self.reply(400, {"detail": "Invalid replacement"})
                with LOCK:
                    if (ROOT / (job_id + ".result.json")).exists():
                        return self.reply(200, {"status": "finished"})
                    proc = processes.get(job_id)
                    if proc is None or proc.poll() is not None:
                        return self.reply(200, {"status": "not_running"})
                    path = ROOT / (job_id + ".replacement.json")
                    known = json.loads(path.read_text()) if path.exists() else {}
                    fields = ("node_id", "peer_id", "device", "transport") + (() if single else ("start", "end"))
                    chosen = [{key: s[key] for key in fields if key in s} for s in stages]
                    known[failed] = chosen[0] if single else chosen
                    temporary = path.with_suffix(".tmp")
                    temporary.write_text(json.dumps(known))
                    temporary.replace(path)
                return self.reply(200, {"status": "accepted"})
            if self.path != "/jobs" or not re.fullmatch(r"[a-f0-9]{32}", data.get("id", "")):
                return self.reply(400, {"detail": "Invalid job"})
            job_id = data["id"]
            with LOCK:
                for k in [jid for jid, p in processes.items() if p.poll() is not None]:
                    processes.pop(k, None)
                if job_id in processes:
                    old_proc = processes[job_id]
                    if old_proc.poll() is not None or (ROOT / (job_id + ".result.json")).exists():
                        if old_proc.poll() is None:
                            old_proc.terminate()
                        processes.pop(job_id, None)
                    else:
                        return self.reply(409, {"detail": "Job is already running on gateway"})
                (ROOT / (job_id + ".result.json")).unlink(missing_ok=True)
                (ROOT / (job_id + ".replacement.json")).unlink(missing_ok=True)
                if len(processes) >= MAX_CONCURRENT_JOBS:
                    return self.reply(409, {"detail": "Gateway concurrency limit reached"})
                try:
                    prune_job_files(ROOT, {job_id, *processes})
                except (OSError, ValueError) as exc:
                    print(f"[WARN] Could not clean up old job files: {exc}", flush=True)
                # The inference child runs in this container. Connect it to the
                # local DHT listener; Docker Desktop may not hairpin via the
                # coordinator's published LAN address.
                data["bootstrap"] = [re.sub(r"^/ip4/[^/]+/tcp/31331", "/ip4/127.0.0.1/tcp/31331", peer)
                                     for peer in bootstrap]
                request = ROOT / (job_id + ".request.json")
                request.write_text(json.dumps(data))
                (ROOT / (job_id + ".progress.json")).write_text(json.dumps({"status": "downloading_model", "progress": 0, "stage_detail": "Starting gateway runtime…"}))
                with (ROOT / (job_id + ".log")).open("a") as log:
                    log.write(f"\n=== Gateway attempt started at {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
                    log.flush()
                    processes[job_id] = subprocess.Popen([sys.executable, "/app/generate_job.py", str(request)], stdout=log, stderr=log)
            return self.reply(202, {"status": "running"})
        except Exception as exc:
            print(f"[ERROR] Gateway {self.command} {self.path} failed: {type(exc).__name__}: {exc}", flush=True)
            traceback.print_exc()
            return self.reply(500, {"detail": f"{type(exc).__name__}: {exc}"[:500]})


def main():
    global bootstrap, dht
    import hivemind
    host = os.environ["PETALS_ADVERTISE_HOST"]
    is_ipv4 = bool(re.fullmatch(r"[0-9.]+", host))
    is_dns = bool(re.fullmatch(r"[A-Za-z0-9.-]+", host))
    if not (is_ipv4 or is_dns):
        raise ValueError("PETALS_ADVERTISE_HOST must be a valid IPv4 address or hostname")
    proto = "/ip4" if is_ipv4 else "/dns4"
    announce = [f"{proto}/{host}/tcp/31331"]
    # The gateway's own reachability helper must bootstrap without Docker
    # Desktop hairpinning through its published host address.
    if host != "127.0.0.1":
        announce.append("/ip4/127.0.0.1/tcp/31331")
    identity = Path(os.getenv("PETALS_IDENTITY_PATH", "/cache/petals/dht-identity.key"))
    identity.parent.mkdir(parents=True, exist_ok=True)
    dht = hivemind.DHT(initial_peers=[], host_maddrs=["/ip4/0.0.0.0/tcp/31331"],
                       announce_maddrs=announce, identity_path=str(identity),
                       use_auto_relay=True, use_relay=True, auto_nat=True, nat_port_map=False, start=True)
    from petals.server.reachability import ReachabilityProtocol
    try:
        reachability = ReachabilityProtocol.attach_to_dht(dht, await_ready=False)
    except Exception as e:
        print(f"[WARN] ReachabilityProtocol attach warning: {e}", flush=True)
    advertised_is_private = False
    if is_ipv4:
        try:
            advertised_is_private = ipaddress.IPv4Address(host).is_private or ipaddress.IPv4Address(host).is_loopback
        except ValueError:
            advertised_is_private = False

    def _keep_bootstrap_maddr(maddr_str: str) -> bool:
        if host == "127.0.0.1":
            return True
        if maddr_str.startswith("/ip4/127."):
            return False
        # When advertising a public IP or DNS name (e.g., AWS EC2/ECS), drop
        # internal Docker bridge / VPC private IPs so remote providers do not
        # stall trying to dial unreachable container addresses.
        if not advertised_is_private:
            match = re.match(r"^/ip4/([^/]+)/", maddr_str)
            if match:
                try:
                    addr = ipaddress.IPv4Address(match.group(1))
                    if addr.is_private or addr.is_loopback or addr.is_link_local:
                        return False
                except ValueError:
                    pass
        return True

    bootstrap = [str(a) for a in dht.get_visible_maddrs() if _keep_bootstrap_maddr(str(a))]
    advertised_bootstrap = announce[0] + "/p2p/" + str(dht.peer_id)
    if advertised_bootstrap not in bootstrap:
        bootstrap.insert(0, advertised_bootstrap)
    print(f"[INFO] Petals Gateway DHT ready on {advertised_bootstrap}", flush=True)
    start_relay()
    print("[INFO] HTTP API server listening on 0.0.0.0:8002", flush=True)
    try:
        ThreadingHTTPServer(("0.0.0.0", 8002), Handler).serve_forever()
    finally:
        with LOCK:
            for proc in processes.values():
                if proc.poll() is None:
                    proc.terminate()
            processes.clear()
        if relay_broker is not None:
            relay_call(relay_broker.close())
            relay_loop.call_soon_threadsafe(relay_loop.stop)
        dht.shutdown()


if __name__ == "__main__":
    main()
