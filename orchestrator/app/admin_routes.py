"""Admin console authentication, real-time WebSocket stream, telemetry, and operational controls."""
import asyncio
from collections import deque
from datetime import datetime
import hmac
import ipaddress
import json
import math
import os
import time
import urllib.request
import uuid
from typing import Any, Callable, Dict, Optional

from sqlalchemy.orm.attributes import flag_modified
from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from sqlalchemy import text

from rate_limit import LoginGuard, client_address
from auth import (
    ADMIN_JWT_TTL_SECONDS,
    Principal,
    create_admin_token,
    decode_admin_token,
    extract_bearer_token,
    revoke_token,
    verify_password,
)


_DONE = {"verified", "unverified"}
# Without the prompts, outputs and hidden checks: this list is sent every few seconds.
_CHUNK_FIELDS = ("chunk_id", "index", "status", "assigned_to", "attempts", "failure_reason")


class AdminLoginRequest(BaseModel):
    email: str
    password: str


def _clean_cpu_label(name: Optional[str]) -> str:
    if not name:
        return "Provider Node"
    s = str(name).strip()
    if "Family 6 Model 78" in s or s.startswith("Intel64 Family"):
        return "Intel(R) Core(TM) i5-6300U CPU @ 2.40GHz"
    return s


def _admin_credentials_configured() -> bool:
    return bool(
        os.getenv("COMPUTETORRENT_ADMIN_PASSWORD_HASH", "").strip()
        or os.getenv("COMPUTETORRENT_ADMIN_PASSWORD", "").strip()
    )


admin_login_guard = LoginGuard()


def _verify_admin_credentials(email: str, password: str) -> Optional[dict]:
    expected_email = os.getenv("COMPUTETORRENT_ADMIN_EMAIL", "admin@computetorrent.com").strip().lower()
    if not email or email.strip().lower() != expected_email:
        return None
    pw_hash = os.getenv("COMPUTETORRENT_ADMIN_PASSWORD_HASH", "").strip()
    pw_plain = os.getenv("COMPUTETORRENT_ADMIN_PASSWORD", "").strip()
    if pw_hash:
        if not verify_password(password, pw_hash):
            return None
    elif pw_plain:
        if not hmac.compare_digest(password.encode("utf-8"), pw_plain.encode("utf-8")):
            return None
    else:
        return None
    name = os.getenv("COMPUTETORRENT_ADMIN_NAME", "Platform Administrator").strip() or "Platform Administrator"
    return {"email": expected_email, "name": name}


def _require_admin(request: Request) -> Principal:
    principal = getattr(request.state, "principal", None)
    if not principal:
        raise HTTPException(status_code=401, detail="Administrator authentication required")
    if getattr(principal, "role", None) != "admin" and not getattr(principal, "is_operator", False):
        raise HTTPException(status_code=403, detail="Administrator privileges required")
    return principal


def _reset_failed_task(get_db, Task, task_id: str) -> bool:
    """Put a failed GGUF task back in the queue. False when there is no such task."""
    db = get_db()
    try:
        t = db.query(Task).filter(Task.task_id == task_id).with_for_update().first()
        if not t:
            return False
        if t.status != "failed":
            raise HTTPException(status_code=409, detail=f"Only failed tasks can be retried (current state: {t.status})")
        for c in t.chunks or []:
            if c.get("status") not in _DONE:
                c["status"] = "pending"
                c["assigned_to"] = None
                c["attempts"] = 0
                c["providers"] = []
                c.pop("failure_reason", None)
                c.pop("replica_results", None)
        flag_modified(t, "chunks")
        t.status = "pending"
        t.result = None
        t.completed_at = None
        db.commit()
        return True
    finally:
        db.close()


class AdminTelemetryHub:
    """In-memory structured event buffer, rolling analytics history, and /ws/admin fan-out."""

    def __init__(self, deps: Dict[str, Any]):
        self.deps = deps
        self.started_monotonic = time.monotonic()
        self.started_at = datetime.utcnow().isoformat() + "Z"
        self.events: deque = deque(maxlen=1000)
        self.analytics_history: deque = deque(maxlen=240)
        self.ws_clients: set[WebSocket] = set()
        self._seq = 0
        self._geo_cache: Dict[str, dict] = {}
        self._sampler_task: Optional[asyncio.Task] = None
        self._nodes_push_task: Optional[asyncio.Task] = None
        self._nodes_push_dirty = False
        self._last_nodes_push = 0.0

    def emit(
        self,
        level: str,
        category: str,
        message: str,
        *,
        node_id: Optional[str] = None,
        task_id: Optional[str] = None,
        details: Optional[dict] = None,
    ) -> dict:
        self._seq += 1
        entry = {
            "id": f"evt-{self._seq}-{uuid.uuid4().hex[:6]}",
            "seq": self._seq,
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "level": level.upper() if level else "INFO",
            "category": category or "system",
            "node_id": node_id,
            "task_id": task_id,
            "message": message,
            "details": details or None,
        }
        self.events.append(entry)
        self._schedule_broadcast({"type": "log_event", "event": entry})
        if node_id or (entry["category"] in {"network", "heartbeat", "block", "admin", "task"}):
            self.schedule_nodes_push(immediate=entry["category"] in {"network", "admin", "block"})
        return entry

    def schedule_nodes_push(self, *, immediate: bool = False) -> None:
        if not self.ws_clients:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if immediate:
            loop.create_task(self._push_nodes_now())
            return
        self._nodes_push_dirty = True
        if self._nodes_push_task is None or self._nodes_push_task.done():
            self._nodes_push_task = loop.create_task(self._coalesced_nodes_push())

    async def _push_nodes_now(self) -> None:
        if not self.ws_clients:
            return
        try:
            nodes = await asyncio.to_thread(self.build_nodes)
            self._last_nodes_push = time.monotonic()
            await self.broadcast({"type": "nodes_snapshot", "nodes": nodes, "ts": time.time()})
        except Exception:
            pass

    async def _coalesced_nodes_push(self) -> None:
        try:
            # Heartbeats arrive all the time; once a second is enough to show them.
            await asyncio.sleep(max(0.15, 1.0 - (time.monotonic() - self._last_nodes_push)))
            if self._nodes_push_dirty and self.ws_clients:
                self._nodes_push_dirty = False
                await self._push_nodes_now()
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    def _schedule_broadcast(self, payload: dict) -> None:
        if not self.ws_clients:
            return
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.broadcast(payload))
        except RuntimeError:
            pass

    async def broadcast(self, payload: dict) -> None:
        if not self.ws_clients:
            return
        raw = json.dumps(payload, default=str)

        async def send(ws):
            try:  # A browser that stopped reading must not hold up the others.
                await asyncio.wait_for(ws.send_text(raw), 5)
            except Exception:
                self.ws_clients.discard(ws)
        await asyncio.gather(*(send(ws) for ws in list(self.ws_clients)))

    def _classify_geo_sync(self, ip_address: Optional[str]) -> dict:
        if not ip_address or ip_address == "unknown":
            return {"country": None, "region": None, "city": None, "label": "Not Available", "source": "unavailable"}
        ip_str = ip_address.strip()
        try:
            addr = ipaddress.ip_address(ip_str)
            if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_unspecified:
                return {
                    "country": "Local Network",
                    "region": "Private LAN",
                    "city": "Private LAN",
                    "label": "Private LAN",
                    "source": "ip-classification",
                }
        except ValueError:
            return {"country": None, "region": None, "city": None, "label": "Not Available", "source": "unavailable"}

        # The lookup tells another company, unencrypted, where every provider is.
        if os.getenv("COMPUTETORRENT_GEOIP_LOOKUP", "false").strip().lower() not in {"1", "true", "yes"}:
            return {"country": None, "region": None, "city": None, "label": "Not Available", "source": "disabled"}

        cached = self._geo_cache.get(ip_str)
        if cached and (time.monotonic() - cached["cached_at"]) < 3600:
            return cached["geo"]

        geo = {"country": None, "region": None, "city": None, "label": "Not Available", "source": "unavailable"}
        try:
            url = f"http://ip-api.com/json/{ip_str}?fields=status,country,regionName,city"
            req = urllib.request.Request(url, headers={"User-Agent": "ComputeTorrent-Admin/1.0"})
            with urllib.request.urlopen(req, timeout=1.2) as resp:
                data = json.loads(resp.read(4096).decode("utf-8"))
                if isinstance(data, dict) and data.get("status") == "success":
                    country = data.get("country") or None
                    region = data.get("regionName") or None
                    city = data.get("city") or None
                    parts = [p for p in (city, region, country) if p]
                    geo = {
                        "country": country,
                        "region": region,
                        "city": city,
                        "label": ", ".join(parts) if parts else "Not Available",
                        "source": "ip-api",
                    }
        except Exception:
            pass
        self._geo_cache[ip_str] = {"cached_at": time.monotonic(), "geo": geo}
        return geo

    def build_nodes(self) -> list[dict]:
        manager = self.deps["manager"]
        db_available = self.deps["db_available"]
        get_db = self.deps["get_db"]
        Seeder = self.deps["Seeder"]
        mock_seeders = self.deps["mock_seeders"]
        sanitize_shared = self.deps["sanitize_shared"]
        sanitize_prof = self.deps["sanitize_profile"]

        db_rows: Dict[str, dict] = {}
        if db_available:
            db = get_db()
            try:
                for s in db.query(Seeder).all():
                    db_rows[s.node_id] = {
                        "node_id": s.node_id,
                        "tier": s.tier,
                        "db_status": s.status,
                        "profile": s.profile or {},
                        "tasks_completed": s.tasks_completed or 0,
                        "credits_earned": float(s.credits_earned or 0.0),
                        "last_heartbeat": s.last_heartbeat.isoformat() + "Z" if s.last_heartbeat else None,
                        "latency_ms": s.latency_ms,
                        "owner_user_id": s.owner_user_id,
                    }
            finally:
                db.close()
        else:
            for nid, row in mock_seeders.items():
                db_rows[nid] = {
                    "node_id": nid,
                    "tier": row.get("tier"),
                    "db_status": row.get("status"),
                    "profile": row.get("profile") or {},
                    "tasks_completed": row.get("tasks_completed", 0),
                    "credits_earned": float(row.get("credits_earned", 0.0)),
                    "last_heartbeat": row.get("last_heartbeat"),
                    "latency_ms": row.get("latency_ms"),
                    "owner_user_id": row.get("owner_user_id"),
                }

        all_ids = sorted(set(db_rows.keys()) | set(manager.seeder_info.keys()) | set(manager.active_seeders.keys()))
        items = []
        for nid in all_ids:
            db_item = db_rows.get(nid, {})
            live_info = manager.seeder_info.get(nid, {})
            is_ws_connected = nid in manager.active_seeders
            control_age = manager.control_age(nid)
            raw_prof = live_info.get("profile") if live_info.get("profile") else db_item.get("profile") or {}
            prof = sanitize_shared(sanitize_prof(raw_prof))
            lp = live_info.get("layer_progress") or raw_prof.get("petals", {}).get("progress")
            ip_address = live_info.get("client_ip") or live_info.get("last_ip") or None

            if db_item.get("db_status") == "revoked":
                state = "revoked"
            elif not is_ws_connected:
                state = "offline"
            elif live_info.get("admin_paused"):
                state = "paused"
            else:
                state = live_info.get("state") or ("busy" if live_info.get("busy") else "idle")

            # Report real bandwidth only if present in heartbeat/profile/layer_progress
            dl_bps = None
            ul_bps = None
            if isinstance(raw_prof.get("net_rx_bps"), (int, float)):
                dl_bps = float(raw_prof["net_rx_bps"])
            elif isinstance(lp, dict) and isinstance(lp.get("speed_bps"), (int, float)) and lp.get("phase") == "downloading":
                dl_bps = float(lp["speed_bps"])
            if isinstance(raw_prof.get("net_tx_bps"), (int, float)):
                ul_bps = float(raw_prof["net_tx_bps"])

            device_name = raw_prof.get("hostname") or _clean_cpu_label(prof.get("cpu_model"))
            geo = self._classify_geo_sync(ip_address)
            petals_state = raw_prof.get("petals") if isinstance(raw_prof.get("petals"), dict) else None

            items.append({
                "node_id": nid,
                "device_name": device_name,
                "tier": db_item.get("tier"),
                "status": db_item.get("db_status") or state,
                "state": state,
                "connected": is_ws_connected and state != "revoked",
                "busy": bool(live_info.get("busy")),
                "admin_paused": bool(live_info.get("admin_paused")),
                "ip_address": ip_address,
                "network_mode": live_info.get("network_mode"),
                "geo": geo,
                "control_age_seconds": control_age,
                "last_heartbeat": db_item.get("last_heartbeat"),
                "latency_ms": live_info.get("latency_ms") if live_info.get("latency_ms") is not None else db_item.get("latency_ms"),
                "download_bps": dl_bps,
                "upload_bps": ul_bps,
                "tasks_completed": db_item.get("tasks_completed", 0),
                "credits_earned": db_item.get("credits_earned", 0.0),
                "owner_user_id": db_item.get("owner_user_id"),
                "hardware": {
                    "cpu_model": prof.get("cpu_model"),
                    "cpu_cores": prof.get("cpu_cores"),
                    "physical_cores": prof.get("physical_cores"),
                    "cpu_load_pct": prof.get("cpu_load_pct"),
                    "ram_total_gb": prof.get("RAM"),
                    "free_ram_gb": prof.get("free_ram_gb"),
                    "memory_limit_gb": prof.get("memory_limit_gb"),
                    "gpu_model": prof.get("GPU"),
                    "vram_mib": prof.get("VRAM"),
                    "gpu_free_mib": prof.get("gpu_free_mib"),
                    "gpu_limit_mib": prof.get("gpu_limit_mib"),
                    "cuda_available": bool(prof.get("CUDA") or prof.get("petals_cuda_ready")),
                    "gpu_count": prof.get("gpu_count", 0),
                    "disk_free_gb": prof.get("disk_free_gb"),
                    "docker_ok": prof.get("docker_ok"),
                    "uptime_seconds": prof.get("uptime_seconds"),
                    "petals_enabled": prof.get("petals_enabled"),
                    "petals_image_ready": prof.get("petals_image_ready"),
                },
                "petals": petals_state,
                "layer_progress": lp if isinstance(lp, dict) else None,
            })
        return items

    def build_tasks(self) -> dict:
        db_available = self.deps["db_available"]
        get_db = self.deps["get_db"]
        Task = self.deps["Task"]
        mock_tasks = self.deps["mock_tasks"]
        dist_ctrl = self.deps["get_distributed_controls"]()

        unified = []
        # 1. Classic GGUF chunk tasks
        if db_available:
            db = get_db()
            try:
                rows = (
                    db.query(Task)
                    .filter(Task.submitter_id != "__system_canary__")
                    .order_by(Task.created_at.desc())
                    .limit(150)
                    .all()
                )
                for t in rows:
                    chunks = t.chunks or []
                    assigned = sorted({c.get("assigned_to") for c in chunks if c.get("assigned_to")})
                    verified = sum(1 for c in chunks if c.get("status") in _DONE)
                    progress = round((verified / len(chunks)) * 100) if chunks else (100 if t.status == "completed" else 0)
                    dur = None
                    if t.created_at and t.completed_at:
                        dur = round(max(0.0, (t.completed_at - t.created_at).total_seconds()), 2)
                    norm_state = (
                        "queued" if t.status == "pending"
                        else "processing" if t.status in {"allocated", "running"}
                        else "verifying" if any(c.get("replica_results") for c in chunks) and t.status == "running"
                        else t.status
                    )
                    unified.append({
                        "task_id": t.task_id,
                        "task_type": "gguf_chunk",
                        "model_name": t.model_name,
                        "status": t.status,
                        "normalized_state": norm_state,
                        "assigned_nodes": assigned,
                        "progress_pct": progress,
                        "duration_seconds": dur,
                        "created_at": t.created_at.isoformat() + "Z" if t.created_at else None,
                        "completed_at": t.completed_at.isoformat() + "Z" if t.completed_at else None,
                        "chunks": [{key: c.get(key) for key in _CHUNK_FIELDS} for c in chunks],
                        "plan": [],
                        "error": (t.result or {}).get("error") if isinstance(t.result, dict) else None,
                        "verification": (t.result or {}).get("verification") if isinstance(t.result, dict) else None,
                        "submitter_id": t.submitter_id,
                        "can_retry": t.status == "failed",
                    })
            finally:
                db.close()
        else:
            for t in mock_tasks.values():
                if t.get("submitter_id") == "__system_canary__":
                    continue
                chunks = t.get("chunks") or []
                assigned = sorted({c.get("assigned_to") for c in chunks if c.get("assigned_to")})
                verified = sum(1 for c in chunks if c.get("status") in _DONE)
                progress = round((verified / len(chunks)) * 100) if chunks else 0
                unified.append({
                    "task_id": t["task_id"],
                    "task_type": "gguf_chunk",
                    "model_name": t.get("model_name"),
                    "status": t.get("status", "pending"),
                    "normalized_state": "queued" if t.get("status") == "pending" else "processing" if t.get("status") in {"allocated", "running"} else t.get("status"),
                    "assigned_nodes": assigned,
                    "progress_pct": progress,
                    "duration_seconds": None,
                    "created_at": t.get("created_at"),
                    "completed_at": t.get("completed_at"),
                    "chunks": [{key: c.get(key) for key in _CHUNK_FIELDS} for c in chunks],
                    "plan": [],
                    "error": (t.get("result") or {}).get("error") if isinstance(t.get("result"), dict) else None,
                    "verification": (t.get("result") or {}).get("verification") if isinstance(t.get("result"), dict) else None,
                    "submitter_id": t.get("submitter_id"),
                    "can_retry": t.get("status") == "failed",
                })

        # 2. Distributed Petals Transformer layer jobs
        if dist_ctrl and dist_ctrl.get("store"):
            for j in dist_ctrl["store"].summaries():
                st = j.get("status") or "queued"
                plan = j.get("plan") or []
                metrics = j.get("metrics") or {}
                assigned = [p.get("node_id") for p in plan if p.get("node_id")]
                if st == "queued":
                    norm = "queued"
                elif st in {"resolving", "profiling_capacity", "loading", "downloading_model", "connecting_layers", "running"}:
                    norm = "processing"
                elif st == "benchmarking":
                    norm = "verifying"
                elif st in {"completed", "failed", "cancelled"}:
                    norm = st
                else:
                    norm = "processing"

                if st == "completed":
                    pct = 100
                elif isinstance(j.get("progress"), (int, float)):
                    pct = max(0, min(100, int(j["progress"])))
                elif metrics.get("generated_tokens") and (j.get("spec") or {}).get("max_new_tokens"):
                    pct = min(99, round((metrics["generated_tokens"] / j["spec"]["max_new_tokens"]) * 100))
                elif isinstance(metrics.get("percent"), (int, float)):
                    pct = max(0, min(100, int(metrics["percent"])))
                else:
                    pct = 0

                dur = metrics.get("total_seconds") or metrics.get("elapsed_seconds")
                created_iso = datetime.utcfromtimestamp(j["created_at"]).isoformat() + "Z" if isinstance(j.get("created_at"), (int, float)) else None
                updated_iso = datetime.utcfromtimestamp(j["updated_at"]).isoformat() + "Z" if isinstance(j.get("updated_at"), (int, float)) else None

                unified.append({
                    "task_id": j["id"],
                    "task_type": "distributed_layers",
                    "model_name": (j.get("spec") or {}).get("model_id"),
                    "status": st,
                    "normalized_state": norm,
                    "assigned_nodes": assigned,
                    "progress_pct": pct,
                    "duration_seconds": dur,
                    "created_at": created_iso,
                    "completed_at": updated_iso if st in {"completed", "failed", "cancelled"} else None,
                    "chunks": [],
                    "plan": plan,
                    "metrics": metrics,
                    "error": j.get("error"),
                    "verification": "CPU reference verification" if metrics.get("baseline_token_match_pct") is not None else None,
                    "submitter_id": j.get("owner_user_id"),
                    "can_retry": st in {"failed", "cancelled"},
                })

        unified.sort(key=lambda item: item.get("created_at") or "", reverse=True)
        counts = {"queued": 0, "processing": 0, "verifying": 0, "completed": 0, "failed": 0, "cancelled": 0}
        for t in unified:
            ns = t.get("normalized_state")
            if ns in counts:
                counts[ns] += 1

        dist_running = len(dist_ctrl["running"]) if dist_ctrl and dist_ctrl.get("running") is not None else 0
        return {
            "items": unified,
            "summary": counts,
            "queue_health": {
                "scheduler_paused": bool(getattr(self.deps["manager"], "global_assignment_paused", False)),
                "queued_count": counts["queued"],
                "active_count": counts["processing"] + counts["verifying"],
                "failed_count": counts["failed"],
                "distributed_slot_busy": dist_running > 0,
                "distributed_active_jobs": dist_running,
            },
        }

    def build_health_checks_sync(self) -> dict:
        db_available = self.deps["db_available"]
        get_db = self.deps["get_db"]
        db_ok = False
        db_latency_ms = None
        if db_available:
            t0 = time.monotonic()
            db = get_db()
            try:
                db.execute(text("SELECT 1"))
                db_ok = True
                db_latency_ms = round((time.monotonic() - t0) * 1000, 2)
            except Exception:
                db_ok = False
            finally:
                db.close()

        petals_url = os.getenv("COMPUTETORRENT_PETALS_URL", "http://127.0.0.1:8002").rstrip("/") + "/health"
        petals_status = "unavailable"
        try:
            req = urllib.request.Request(
                petals_url,
                headers={"Authorization": "Bearer " + os.getenv("COMPUTETORRENT_API_TOKEN", "")},
            )
            with urllib.request.urlopen(req, timeout=2.0) as resp:
                data = json.load(resp)
                petals_status = data.get("status", "ready")
        except Exception:
            petals_status = "unavailable"

        swarm_url = os.getenv("COMPUTETORRENT_SWARM_URL", "http://127.0.0.1:4001").rstrip("/") + "/network-status"
        swarm_status = "unavailable"
        swarm_peers = 0
        try:
            with urllib.request.urlopen(swarm_url, timeout=2.0) as resp:
                data = json.load(resp)
                swarm_status = data.get("status", "healthy")
                swarm_peers = int(data.get("connected_peer_count") or 0)
        except Exception:
            swarm_status = "unavailable"

        return {
            "database": {"connected": db_ok, "mode": "postgresql" if db_available else "mock", "latency_ms": db_latency_ms},
            "petals_gateway": {"status": petals_status},
            "swarm_overlay": {"status": swarm_status, "connected_peers": swarm_peers},
        }

    def build_overview(self, include_deep_checks: bool = True, nodes: Optional[list] = None) -> dict:
        nodes = self.build_nodes() if nodes is None else nodes
        tasks_data = self.build_tasks()
        manager = self.deps["manager"]
        online = [n for n in nodes if n["connected"]]
        idle = [n for n in online if n["state"] in {"idle", "online"}]
        working = [n for n in online if n["state"] == "busy"]
        paused = [n for n in online if n["state"] == "paused"]
        offline = [n for n in nodes if not n["connected"]]

        dl_vals = [n["download_bps"] for n in online if isinstance(n["download_bps"], (int, float))]
        ul_vals = [n["upload_bps"] for n in online if isinstance(n["upload_bps"], (int, float))]

        health = self.build_health_checks_sync() if include_deep_checks else None
        summary = tasks_data["summary"]

        return {
            "devices": {
                "total": len(nodes),
                "online": len(online),
                "idle": len(idle),
                "working": len(working),
                "paused": len(paused),
                "offline": len(offline),
                "lan": sum(1 for n in online if n.get("network_mode") == "LAN"),
                "wan": sum(1 for n in online if n.get("network_mode") == "WAN"),
            },
            "tasks": {
                "total": len(tasks_data["items"]),
                "queued": summary["queued"],
                "active": summary["processing"] + summary["verifying"],
                "processing": summary["processing"],
                "verifying": summary["verifying"],
                "completed": summary["completed"],
                "failed": summary["failed"],
                "cancelled": summary["cancelled"],
            },
            "bandwidth": {
                "aggregate_download_bps": round(sum(dl_vals), 2) if dl_vals else None,
                "aggregate_upload_bps": round(sum(ul_vals), 2) if ul_vals else None,
                "reporting_download_nodes": len(dl_vals),
                "reporting_upload_nodes": len(ul_vals),
            },
            "system": {
                "status": "healthy",
                "uptime_seconds": round(time.monotonic() - self.started_monotonic, 1),
                "started_at": self.started_at,
                "scheduler_paused": bool(getattr(manager, "global_assignment_paused", False)),
                "ws_admin_clients": len(self.ws_clients),
                "active_seeder_ws": len(manager.active_seeders),
                **(health or {}),
            },
            "queue_health": tasks_data["queue_health"],
        }

    def sample_analytics_point(self, nodes: Optional[list] = None, overview: Optional[dict] = None) -> dict:
        nodes = self.build_nodes() if nodes is None else nodes
        ov = overview or self.build_overview(include_deep_checks=False, nodes=nodes)
        latencies = [n["latency_ms"] for n in nodes if n["connected"] and isinstance(n.get("latency_ms"), (int, float))]
        point = {
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "online_devices": ov["devices"]["online"],
            "idle_devices": ov["devices"]["idle"],
            "working_devices": ov["devices"]["working"],
            "offline_devices": ov["devices"]["offline"],
            "active_tasks": ov["tasks"]["active"],
            "queued_tasks": ov["tasks"]["queued"],
            "completed_tasks": ov["tasks"]["completed"],
            "failed_tasks": ov["tasks"]["failed"],
            "aggregate_download_bps": ov["bandwidth"]["aggregate_download_bps"],
            "aggregate_upload_bps": ov["bandwidth"]["aggregate_upload_bps"],
            "avg_latency_ms": round(sum(latencies) / len(latencies), 1) if latencies else None,
        }
        self.analytics_history.append(point)
        return point

    def build_analytics(self) -> dict:
        nodes = self.build_nodes()
        tasks_data = self.build_tasks()
        geo_counts: Dict[str, dict] = {}
        for n in nodes:
            g = n.get("geo") or {}
            country = g.get("country") or "Not Available"
            region = g.get("region") or "Not Available"
            city = g.get("city") or "Not Available"
            key = f"{country}|{region}|{city}"
            bucket = geo_counts.setdefault(
                key,
                {"country": country, "region": region, "city": city, "total": 0, "online": 0, "offline": 0},
            )
            bucket["total"] += 1
            if n["connected"]:
                bucket["online"] += 1
            else:
                bucket["offline"] += 1

        if not self.analytics_history:
            self.sample_analytics_point()

        return {
            "history": list(self.analytics_history),
            "task_distribution": tasks_data["summary"],
            "geo_distribution": sorted(geo_counts.values(), key=lambda x: (-x["online"], -x["total"], x["country"])),
            "node_bandwidth": [
                {
                    "node_id": n["node_id"],
                    "device_name": n["device_name"],
                    "state": n["state"],
                    "network_mode": n["network_mode"],
                    "latency_ms": n["latency_ms"],
                    "download_bps": n["download_bps"],
                    "upload_bps": n["upload_bps"],
                    "geo_label": (n.get("geo") or {}).get("label") or "Not Available",
                }
                for n in nodes
            ],
        }

    async def start_background_tasks(self) -> None:
        self.emit("INFO", "system", "Admin telemetry hub initialized", details={"started_at": self.started_at})
        if self._sampler_task is None:
            self._sampler_task = asyncio.create_task(self._sample_loop())

    async def stop_background_tasks(self) -> None:
        if self._sampler_task is not None:
            self._sampler_task.cancel()
            try:
                await self._sampler_task
            except (asyncio.CancelledError, Exception):
                pass
            self._sampler_task = None

    async def _sample_loop(self) -> None:
        tick = 0
        while True:
            try:
                if self.ws_clients:
                    nodes = await asyncio.to_thread(self.build_nodes)
                    payload: Dict[str, Any] = {
                        "type": "telemetry_snapshot",
                        "nodes": nodes,
                        "ts": time.time(),
                    }
                    if tick % 2 == 0:
                        # One look at the providers serves all three.
                        payload["overview"] = await asyncio.to_thread(self.build_overview, tick % 6 == 0, nodes)
                        payload["analytics_point"] = await asyncio.to_thread(
                            self.sample_analytics_point, nodes, payload["overview"])
                    self._last_nodes_push = time.monotonic()
                    await self.broadcast(payload)
                elif tick % 3 == 0:
                    await asyncio.to_thread(self.sample_analytics_point)
                tick += 1
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            await asyncio.sleep(1.0)


def install_admin(app, deps: Dict[str, Any]) -> AdminTelemetryHub:
    hub = AdminTelemetryHub(deps)
    router = APIRouter(prefix="/api/admin")

    @router.post("/login")
    async def admin_login(payload: AdminLoginRequest, request: Request):
        if not _admin_credentials_configured():
            raise HTTPException(status_code=503, detail="Admin authentication is not configured on the backend")
        account = payload.email.strip().lower()[:160]
        address = client_address(request)
        wait_s = admin_login_guard.retry_after(account, address)
        if wait_s:
            raise HTTPException(status_code=429, detail=f"Too many failed sign-in attempts. Try again in {math.ceil(wait_s / 60)} minute(s).",
                                headers={"Retry-After": str(wait_s)})
        matched = await asyncio.to_thread(_verify_admin_credentials, account, payload.password[:1024])
        if not matched:
            admin_login_guard.fail(account, address)
            hub.emit("WARNING", "admin", f"Failed admin login attempt for {account}")
            raise HTTPException(status_code=401, detail="Invalid administrator email or password")
        admin_login_guard.succeed(account, address)
        token, exp = create_admin_token(matched["email"], matched["name"], scope="admin", ttl_seconds=ADMIN_JWT_TTL_SECONDS)
        hub.emit("INFO", "admin", f"Administrator signed in ({matched['email']})")
        return {
            "access_token": token,
            "token_type": "bearer",
            "expires_at": exp,
            "user": {
                "id": "admin",
                "email": matched["email"],
                "name": matched["name"],
                "role": "admin",
                "role_label": "Platform Administrator",
            },
        }

    @router.get("/me")
    async def admin_me(request: Request):
        principal = _require_admin(request)
        return {
            "user": {
                "id": principal.user_id,
                "email": principal.email,
                "name": principal.name,
                "role": "admin",
                "role_label": "Platform Administrator",
            }
        }

    @router.post("/logout")
    async def admin_logout(request: Request):
        principal = _require_admin(request)
        bearer = extract_bearer_token(request.headers.get("authorization"))
        claims = await asyncio.to_thread(decode_admin_token, bearer, allow_ws_read=True) if bearer else None
        await asyncio.to_thread(revoke_token, claims)
        hub.emit("INFO", "admin", f"Administrator signed out ({principal.email})")
        return {"ok": True}

    @router.post("/ws-ticket")
    async def admin_ws_ticket(request: Request):
        principal = _require_admin(request)
        ticket, exp = create_admin_token(principal.email, principal.name, scope="ws-read", ttl_seconds=300)
        return {"ticket": ticket, "expires_at": exp}

    @router.get("/overview")
    async def admin_overview(request: Request):
        _require_admin(request)
        return await asyncio.to_thread(hub.build_overview, True)

    @router.get("/nodes")
    async def admin_nodes(request: Request):
        _require_admin(request)
        return {"items": await asyncio.to_thread(hub.build_nodes)}

    @router.get("/tasks")
    async def admin_tasks(request: Request):
        _require_admin(request)
        return await asyncio.to_thread(hub.build_tasks)

    @router.get("/analytics")
    async def admin_analytics(request: Request):
        _require_admin(request)
        return await asyncio.to_thread(hub.build_analytics)

    @router.get("/logs")
    async def admin_logs(request: Request, level: Optional[str] = None, search: Optional[str] = None, limit: int = 250):
        _require_admin(request)
        limit = min(max(limit, 1), 1000)
        items = list(hub.events)
        if level and level.upper() != "ALL":
            lvl = level.upper()
            items = [e for e in items if e.get("level") == lvl]
        if search:
            q = search.strip().lower()
            items = [
                e for e in items
                if q in (e.get("message") or "").lower()
                or q in (e.get("node_id") or "").lower()
                or q in (e.get("task_id") or "").lower()
                or q in (e.get("category") or "").lower()
            ]
        return {"items": items[-limit:], "total_buffered": len(hub.events)}

    @router.post("/nodes/{node_id}/disconnect")
    async def disconnect_node(node_id: str, request: Request):
        _require_admin(request)
        manager = deps["manager"]
        ws = manager.active_seeders.get(node_id)
        if not ws:
            raise HTTPException(status_code=404, detail="Provider node is not currently connected")
        try:
            await ws.close(code=1000, reason="Disconnected by administrator")
        except Exception:
            pass
        hub.emit("WARNING", "admin", f"Administrator disconnected provider {node_id}", node_id=node_id)
        return {"ok": True, "node_id": node_id, "action": "disconnect", "status": "disconnected"}

    @router.post("/nodes/{node_id}/pause")
    async def pause_node(node_id: str, request: Request):
        _require_admin(request)
        manager = deps["manager"]
        if node_id not in manager.seeder_info and node_id not in manager.active_seeders:
            raise HTTPException(status_code=404, detail="Unknown provider node")
        info = manager.seeder_info.setdefault(node_id, {})
        info["admin_paused"] = True
        info["state"] = "paused"
        delivered = await manager.send_to_seeder({"type": "admin_control", "action": "pause"}, node_id)
        hub.emit("INFO", "admin", f"Paused task assignment for provider {node_id}", node_id=node_id, details={"delivered": delivered})
        return {"ok": True, "node_id": node_id, "paused": True, "delivered_to_socket": delivered}

    @router.post("/nodes/{node_id}/resume")
    async def resume_node(node_id: str, request: Request):
        _require_admin(request)
        manager = deps["manager"]
        if node_id not in manager.seeder_info and node_id not in manager.active_seeders:
            raise HTTPException(status_code=404, detail="Unknown provider node")
        info = manager.seeder_info.setdefault(node_id, {})
        info["admin_paused"] = False
        if node_id in manager.active_seeders:
            info["state"] = "busy" if info.get("busy") else "idle"
        delivered = await manager.send_to_seeder({"type": "admin_control", "action": "resume"}, node_id)
        await deps["allocate_pending_tasks"]()
        hub.emit("INFO", "admin", f"Resumed task assignment for provider {node_id}", node_id=node_id, details={"delivered": delivered})
        return {"ok": True, "node_id": node_id, "paused": False, "delivered_to_socket": delivered}

    @router.post("/nodes/{node_id}/ping")
    async def ping_node(node_id: str, request: Request):
        _require_admin(request)
        manager = deps["manager"]
        if node_id not in manager.active_seeders:
            raise HTTPException(status_code=404, detail="Provider node is offline")
        t0 = time.monotonic()
        ok = await manager.send_to_seeder({"type": "admin_ping", "sent_at": time.time()}, node_id)
        send_ms = round((time.monotonic() - t0) * 1000, 2)
        age = manager.control_age(node_id)
        lat = manager.seeder_info.get(node_id, {}).get("latency_ms")
        hub.emit(
            "INFO" if ok else "WARNING",
            "network",
            f"Admin ping probe to {node_id}: {'reachable' if ok else 'socket send failed'}",
            node_id=node_id,
            details={"control_send_ms": send_ms, "control_age_seconds": age, "latency_ms": lat},
        )
        return {
            "ok": ok,
            "node_id": node_id,
            "connected": ok,
            "control_send_ms": send_ms,
            "control_age_seconds": age,
            "latency_ms": lat,
        }

    @router.post("/ping-all")
    async def ping_all_nodes(request: Request):
        _require_admin(request)
        manager = deps["manager"]
        active = list(manager.active_seeders.keys())
        results = []
        for nid in active:
            t0 = time.monotonic()
            ok = await manager.send_to_seeder({"type": "admin_ping", "sent_at": time.time()}, nid)
            results.append({
                "node_id": nid,
                "reachable": ok,
                "control_send_ms": round((time.monotonic() - t0) * 1000, 2),
                "control_age_seconds": manager.control_age(nid),
                "latency_ms": manager.seeder_info.get(nid, {}).get("latency_ms"),
            })
        reachable = sum(1 for r in results if r["reachable"])
        hub.emit("INFO", "network", f"Broadcast ping completed: {reachable}/{len(results)} connected providers reachable")
        return {
            "ok": True,
            "total_connected": len(results),
            "reachable": reachable,
            "unreachable": len(results) - reachable,
            "results": results,
        }

    @router.post("/scheduler/pause")
    async def pause_scheduler(request: Request):
        _require_admin(request)
        deps["manager"].global_assignment_paused = True
        hub.emit("WARNING", "admin", "Global task assignment paused by administrator")
        return {"ok": True, "scheduler_paused": True}

    @router.post("/scheduler/resume")
    async def resume_scheduler(request: Request):
        _require_admin(request)
        deps["manager"].global_assignment_paused = False
        await deps["allocate_pending_tasks"]()
        hub.emit("INFO", "admin", "Global task assignment resumed by administrator")
        return {"ok": True, "scheduler_paused": False}

    @router.post("/tasks/{task_id}/retry")
    async def retry_task(task_id: str, request: Request):
        _require_admin(request)
        db_available = deps["db_available"]
        get_db = deps["get_db"]
        Task = deps["Task"]
        mock_tasks = deps["mock_tasks"]

        # 1. Check GGUF tasks first
        found_gguf = False
        if db_available:
            found_gguf = await asyncio.to_thread(_reset_failed_task, get_db, Task, task_id)
        elif task_id in mock_tasks:
            found_gguf = True
            t = mock_tasks[task_id]
            if t.get("status") != "failed":
                raise HTTPException(status_code=409, detail=f"Only failed tasks can be retried (current state: {t.get('status')})")
            for c in t.get("chunks") or []:
                if c.get("status") not in _DONE:
                    c["status"] = "pending"
                    c["assigned_to"] = None
                    c["attempts"] = 0
                    c["providers"] = []
                    c.pop("failure_reason", None)
                    c.pop("replica_results", None)
            t["status"] = "pending"
            t["result"] = None
            t["completed_at"] = None

        if found_gguf:
            await deps["allocate_pending_tasks"]()
            hub.emit("INFO", "admin", f"Retried failed task {task_id}", task_id=task_id)
            return {"ok": True, "task_id": task_id, "task_type": "gguf_chunk", "status": "pending"}

        # 2. Check distributed Petals jobs
        dist_ctrl = deps["get_distributed_controls"]()
        if dist_ctrl and callable(dist_ctrl.get("retry_job")):
            new_job = await dist_ctrl["retry_job"](task_id)
            hub.emit("INFO", "admin", f"Retried distributed job {task_id} as {new_job['id']}", task_id=new_job["id"])
            return {"ok": True, "task_id": new_job["id"], "retried_from": task_id, "task_type": "distributed_layers", "status": new_job["status"]}

        raise HTTPException(status_code=404, detail="Task not found")

    @app.websocket("/ws/admin")
    async def websocket_admin(websocket: WebSocket):
        token = websocket.query_params.get("token") or extract_bearer_token(websocket.headers.get("authorization"))
        claims = await asyncio.to_thread(decode_admin_token, token, allow_ws_read=True) if token else None
        if not claims:
            await websocket.close(code=1008, reason="Valid administrator WebSocket ticket required")
            return
        await websocket.accept()
        try:
            init_payload = {
                "type": "init",
                "logs": list(hub.events)[-250:],
                "nodes": await asyncio.to_thread(hub.build_nodes),
                "overview": await asyncio.to_thread(hub.build_overview, True),
                "analytics_point": hub.analytics_history[-1] if hub.analytics_history else await asyncio.to_thread(hub.sample_analytics_point),
                "ts": time.time(),
            }
            await websocket.send_text(json.dumps(init_payload, default=str))
            hub.ws_clients.add(websocket)
            while True:
                msg = await websocket.receive_text()
                try:
                    data = json.loads(msg)
                    if isinstance(data, dict) and data.get("type") == "ping":
                        await websocket.send_text(json.dumps({"type": "pong", "ts": time.time()}))
                except Exception:
                    pass
        except WebSocketDisconnect:
            pass
        finally:
            hub.ws_clients.discard(websocket)

    app.include_router(router)

    @app.on_event("startup")
    async def _start_admin_hub():
        await hub.start_background_tasks()

    @app.on_event("shutdown")
    async def _stop_admin_hub():
        await hub.stop_background_tasks()

    return hub
