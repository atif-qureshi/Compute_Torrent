"""Persistent Model Pool Manager for Phase 2 shared Petals inference.

Manages long-lived model-serving pools identified deterministically by
(model_id, revision) and a shared DHT prefix (`ct-pool-<hash16>`).
Tracks active session references, hosted peer stages, container health,
idle expiration, and safe reconfiguration without ever terminating a pool
while active inference sessions depend on it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import re
import threading
import time
from typing import Any, Dict, Iterable, Optional, Set, Tuple


def pool_hash(model_id: str, revision: str) -> str:
    """Return a deterministic 16-char hex digest for (model_id, revision)."""
    payload = f"{model_id}@{revision}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def shared_dht_prefix(model_id: str, revision: str) -> str:
    """Return the shared Petals DHT prefix for a persistent model pool."""
    return "ct-pool-" + pool_hash(model_id, revision)


def is_pool_prefix(prefix: Any) -> bool:
    return isinstance(prefix, str) and bool(re.fullmatch(r"ct-pool-[a-f0-9]{16}", prefix))


@dataclass
class PoolStage:
    node_id: str
    start: int
    end: int
    device: str
    peer_id: Optional[str] = None
    transport: str = "direct"
    status: str = "initializing"  # initializing | serving | failed | stopped
    container_id: Optional[str] = None
    relay_lease: Optional[Dict[str, Any]] = None
    route_verified: bool = False
    # Job whose petals_start launched this container. The provider keeps
    # reporting that job ID, so later requests must match on it, not their own.
    started_by: Optional[str] = None
    # Failed only because its connection to the coordinator broke; the layers may still be served.
    link_lost: bool = False


@dataclass
class ModelPool:
    pool_id: str
    model_id: str
    revision: str
    dht_prefix: str
    layers: int
    stages: Dict[str, PoolStage] = field(default_factory=dict)
    active_sessions: Set[str] = field(default_factory=set)
    state: str = "initializing"  # initializing | ready | degraded | stopped
    created_at: float = field(default_factory=time.time)
    last_used_at: float = field(default_factory=time.time)
    target_requests: int = 1
    retired_nodes: Set[str] = field(default_factory=set)
    # Sun Server models as measured before the blocks were loaded. Free memory
    # reported afterwards already excludes them and would undercount capacity.
    servers: Dict[str, Any] = field(default_factory=dict)
    algorithm: Optional[str] = None
    policy: str = "auto"  # The planner that arranged it; experiments compare them.
    # What a background load needs to know: the resolved model and bootstrap.
    spec: Dict[str, Any] = field(default_factory=dict)
    health: Dict[str, Any] = field(default_factory=dict)

    def live_stages(self, *, serving_only: bool = False) -> list[PoolStage]:
        """Stages a route may use, replicas included."""
        return [st for st in self.stages.values()
                if (st.status == "serving" and st.peer_id if serving_only else st.status not in {"failed", "stopped"})]

    def covers(self, stages: Iterable[PoolStage]) -> bool:
        """True when the ranges together span every layer (overlaps allowed)."""
        boundary = 0
        for st in sorted(stages, key=lambda s: s.start):
            if st.start > boundary:
                return False
            boundary = max(boundary, st.end)
        return boundary >= self.layers

    def recompute_state(self) -> str:
        """A pool is usable while some set of its stages covers the model.

        Losing a replica therefore no longer degrades it, and a replica that is
        still downloading no longer delays the requests that do not need it.
        """
        if self.state != "stopped":
            self.state = ("ready" if self.covers(self.live_stages(serving_only=True))
                          else "initializing" if self.covers(self.live_stages()) else "degraded")
        return self.state

    def matches_plan(self, plan: Iterable[dict]) -> bool:
        plan_map = {
            s["node_id"]: (int(s["start"]), int(s["end"]), str(s.get("device", "cpu")))
            for s in plan
        }
        if set(plan_map.keys()) != set(self.stages.keys()):
            return False
        for node_id, (start, end, device) in plan_map.items():
            st = self.stages[node_id]
            if (st.start, st.end, st.device) != (start, end, device):
                return False
        return True

    def is_healthy(self) -> bool:
        return (
            self.state == "ready"
            and bool(self.stages)
            and self.covers(self.live_stages(serving_only=True))
        )

    def snapshot(self) -> Dict[str, Any]:
        return {
            "pool_id": self.pool_id,
            "model_id": self.model_id,
            "revision": self.revision,
            "dht_prefix": self.dht_prefix,
            "layers": self.layers,
            "state": self.state,
            "active_sessions": sorted(self.active_sessions),
            "active_session_count": len(self.active_sessions),
            "created_at": self.created_at,
            "last_used_at": self.last_used_at,
            "target_requests": self.target_requests,
            "stages": {
                nid: {
                    "node_id": st.node_id,
                    "start": st.start,
                    "end": st.end,
                    "device": st.device,
                    "peer_id": st.peer_id,
                    "transport": st.transport,
                    "status": st.status,
                    "container_id": st.container_id,
                }
                for nid, st in self.stages.items()
            },
        }


class ModelPoolManager:
    """Thread-safe lifecycle manager for persistent Petals model pools."""

    def __init__(self, *, idle_ttl_seconds: float = 300.0) -> None:
        self.idle_ttl_seconds = max(1.0, float(idle_ttl_seconds))
        self._lock = threading.RLock()
        self._pools: Dict[str, ModelPool] = {}
        self._peer_to_pool: Dict[str, str] = {}

    def get(self, pool_id: str) -> Optional[ModelPool]:
        with self._lock:
            return self._pools.get(pool_id)

    def get_by_model(self, model_id: str, revision: str) -> Optional[ModelPool]:
        return self.get(pool_hash(model_id, revision))

    def has_active_pool(self, pool_id: str) -> bool:
        with self._lock:
            pool = self._pools.get(pool_id)
            return pool is not None and pool.state in {"initializing", "ready"}

    def pool_for_peer(self, node_id: str) -> Optional[ModelPool]:
        with self._lock:
            pid = self._peer_to_pool.get(node_id)
            return self._pools.get(pid) if pid else None

    def get_or_create_pool(
        self,
        *,
        model_id: str,
        revision: str,
        layers: int,
        plan: list[dict],
        target_requests: int = 1,
        now: Optional[float] = None,
    ) -> Tuple[ModelPool, bool]:
        """Return (pool, reused) atomically.

        If a healthy/initializing pool for (model_id, revision) already matches
        `plan`, it is reused without duplicate container creation.
        Reconfiguration is permitted ONLY when active_sessions is empty.
        """
        now = time.time() if now is None else now
        pid = pool_hash(model_id, revision)
        prefix = shared_dht_prefix(model_id, revision)
        with self._lock:
            existing = self._pools.get(pid)
            carryover_stages: Dict[str, PoolStage] = {}
            retired_nodes: Set[str] = set()
            if existing is not None and existing.state != "stopped":
                if existing.matches_plan(plan) and existing.state in {"initializing", "ready"}:
                    existing.last_used_at = now
                    return existing, True
                if existing.active_sessions:
                    raise RuntimeError(
                        f"Cannot reconfigure persistent pool {pid} while "
                        f"{len(existing.active_sessions)} active session(s) depend on it"
                    )
                carryover_stages = dict(existing.stages)
                retired_nodes = set(existing.stages.keys())
                # Idle mismatch -> retire old peer mappings before replacing.
                for nid in list(existing.stages.keys()):
                    if self._peer_to_pool.get(nid) == pid:
                        self._peer_to_pool.pop(nid, None)

            # Prevent duplicate container creation on a peer already serving another active pool.
            for stage in plan:
                nid = stage["node_id"]
                other_pid = self._peer_to_pool.get(nid)
                if other_pid and other_pid != pid:
                    other = self._pools.get(other_pid)
                    if other and other.state != "stopped" and other.active_sessions:
                        raise RuntimeError(
                            f"Peer {nid} is actively serving pool {other_pid} and cannot host a duplicate container"
                        )
                    if other:
                        retired_nodes.add(nid)

            stages: Dict[str, PoolStage] = {}
            for s in plan:
                nid = s["node_id"]
                st_start = int(s["start"])
                st_end = int(s["end"])
                st_dev = str(s.get("device", "cpu"))
                prev = carryover_stages.get(nid)
                if (
                    prev is not None
                    and prev.status == "serving"
                    and prev.peer_id
                    and (prev.start, prev.end, prev.device) == (st_start, st_end, st_dev)
                ):
                    stages[nid] = PoolStage(
                        node_id=nid,
                        start=st_start,
                        end=st_end,
                        device=st_dev,
                        peer_id=prev.peer_id,
                        transport=prev.transport,
                        status="serving",
                        container_id=prev.container_id,
                        relay_lease=prev.relay_lease,
                        route_verified=prev.route_verified,
                        started_by=prev.started_by,
                    )
                    retired_nodes.discard(nid)
                else:
                    stages[nid] = PoolStage(
                        node_id=nid,
                        start=st_start,
                        end=st_end,
                        device=st_dev,
                    )
            pool = ModelPool(
                pool_id=pid,
                model_id=model_id,
                revision=revision,
                dht_prefix=prefix,
                layers=int(layers),
                stages=stages,
                created_at=now,
                last_used_at=now,
                target_requests=max(1, int(target_requests)),
                retired_nodes=retired_nodes,
            )
            pool.recompute_state()
            self._pools[pid] = pool
            for nid in stages:
                self._peer_to_pool[nid] = pid
            return pool, False

    def mark_stage_serving(
        self,
        pool_id: str,
        node_id: str,
        *,
        peer_id: str,
        transport: str = "direct",
        container_id: Optional[str] = None,
        relay_lease: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Update stage readiness; returns True once serving stages cover the model."""
        with self._lock:
            pool = self._pools.get(pool_id)
            if pool is None or node_id not in pool.stages:
                return False
            st = pool.stages[node_id]
            st.peer_id = peer_id
            st.transport = transport
            st.status, st.link_lost = "serving", False
            if container_id:
                st.container_id = container_id
            if relay_lease:
                st.relay_lease = dict(relay_lease)
            return pool.recompute_state() == "ready"

    def drop_stage(self, pool_id: str, node_id: str) -> Optional[PoolStage]:
        """Forget one stage, for example a replica whose provider left."""
        with self._lock:
            pool = self._pools.get(pool_id)
            stage = pool.stages.pop(node_id, None) if pool else None
            if stage is not None:
                if self._peer_to_pool.get(node_id) == pool_id:
                    self._peer_to_pool.pop(node_id, None)
                pool.recompute_state()
            return stage

    def mark_peer_disconnected(self, node_id: str) -> Optional[ModelPool]:
        """Fail the stage on node_id; the pool degrades only if layers are lost."""
        with self._lock:
            pid = self._peer_to_pool.get(node_id)
            if not pid:
                return None
            pool = self._pools.get(pid)
            if pool is None:
                return None
            if node_id in pool.stages:
                pool.stages[node_id].status = "failed"
            pool.recompute_state()
            return pool

    def add_replica_stage(
        self,
        pool_id: str,
        node_id: str,
        start: int,
        end: int,
        *,
        device: str = "cpu",
        peer_id: Optional[str] = None,
        transport: str = "direct",
    ) -> PoolStage:
        """Register an additional replica stage inside an existing pool."""
        with self._lock:
            pool = self._pools.get(pool_id)
            if pool is None or pool.state == "stopped":
                raise RuntimeError(f"Pool {pool_id} is not active")
            other_pid = self._peer_to_pool.get(node_id)
            if other_pid and other_pid != pool_id:
                other = self._pools.get(other_pid)
                if other and other.state != "stopped" and other.active_sessions:
                    raise RuntimeError(f"Peer {node_id} is serving active pool {other_pid}")
            st = PoolStage(
                node_id=node_id,
                start=int(start),
                end=int(end),
                device=device,
                peer_id=peer_id,
                transport=transport,
                status="serving" if peer_id else "initializing",
            )
            pool.stages[node_id] = st
            self._peer_to_pool[node_id] = pool_id
            pool.recompute_state()
            return st

    def replace_failed_stage(
        self,
        pool_id: str,
        failed_node_id: str,
        replacement_node_id: str,
        start: int,
        end: int,
        *,
        device: str = "cpu",
        peer_id: Optional[str] = None,
        transport: str = "direct",
    ) -> ModelPool:
        """Atomically replace a failed stage while preserving healthy stages and active sessions."""
        with self._lock:
            pool = self._pools.get(pool_id)
            if pool is None or pool.state == "stopped":
                raise RuntimeError(f"Pool {pool_id} is not active")
            other_pid = self._peer_to_pool.get(replacement_node_id)
            if other_pid and other_pid != pool_id:
                other = self._pools.get(other_pid)
                if other and other.state != "stopped" and other.active_sessions:
                    raise RuntimeError(f"Peer {replacement_node_id} is serving active pool {other_pid}")
            pool.stages.pop(failed_node_id, None)
            if self._peer_to_pool.get(failed_node_id) == pool_id:
                self._peer_to_pool.pop(failed_node_id, None)
            pool.stages[replacement_node_id] = PoolStage(
                node_id=replacement_node_id,
                start=int(start),
                end=int(end),
                device=device,
                peer_id=peer_id,
                transport=transport,
                status="serving" if peer_id else "initializing",
            )
            self._peer_to_pool[replacement_node_id] = pool_id
            pool.recompute_state()
            return pool

    def allowed_peer_ids(self, pool_id: str) -> list[str]:
        """Return all healthy serving peer_ids (including replicas) for Petals failover."""
        with self._lock:
            pool = self._pools.get(pool_id)
            if pool is None:
                return []
            return [
                st.peer_id
                for st in pool.stages.values()
                if st.status == "serving" and st.peer_id
            ]

    def reconcile_after_restart(self, active_job_ids: Set[str]) -> list[str]:
        """Drop stale session references after coordinator restart; return retired pool_ids."""
        with self._lock:
            retired: list[str] = []
            for pid, pool in list(self._pools.items()):
                pool.active_sessions &= set(active_job_ids)
                if not pool.active_sessions and pool.state != "ready":
                    self.remove_pool(pid)
                    retired.append(pid)
            return retired

    def acquire_session(self, pool_id: str, request_id: str, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            pool = self._pools.get(pool_id)
            if pool is None or pool.state == "stopped":
                raise RuntimeError(f"Persistent pool {pool_id} is not available")
            pool.active_sessions.add(request_id)
            pool.last_used_at = now

    def release_session(self, pool_id: str, request_id: str, now: Optional[float] = None) -> int:
        now = time.time() if now is None else now
        with self._lock:
            pool = self._pools.get(pool_id)
            if pool is None:
                return 0
            pool.active_sessions.discard(request_id)
            pool.last_used_at = now
            return len(pool.active_sessions)

    def expired_idle_pools(self, now: Optional[float] = None) -> list[ModelPool]:
        """Return idle pools eligible for cleanup (never returns pools with active sessions)."""
        now = time.time() if now is None else now
        with self._lock:
            expired: list[ModelPool] = []
            for pool in self._pools.values():
                if pool.state == "stopped":
                    continue
                if pool.active_sessions:
                    continue
                if pool.state == "degraded" or (now - pool.last_used_at) >= self.idle_ttl_seconds:
                    expired.append(pool)
            return expired

    def remove_pool(self, pool_id: str) -> Optional[ModelPool]:
        """Retire a pool ONLY if it has zero active sessions."""
        with self._lock:
            pool = self._pools.get(pool_id)
            if pool is None:
                return None
            if pool.active_sessions:
                raise RuntimeError(
                    f"Refusing to terminate persistent pool {pool_id}: "
                    f"{len(pool.active_sessions)} active session(s) remain"
                )
            pool.state = "stopped"
            for nid in list(pool.stages.keys()):
                if self._peer_to_pool.get(nid) == pool_id:
                    self._peer_to_pool.pop(nid, None)
            self._pools.pop(pool_id, None)
            return pool

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "idle_ttl_seconds": self.idle_ttl_seconds,
                "pool_count": len(self._pools),
                "pools": {pid: pool.snapshot() for pid, pool in self._pools.items()},
            }
