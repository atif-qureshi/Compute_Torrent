"""Phase-2-compatible concurrent request scheduler & KV-cache reservation engine.

Integrates Sun et al. Algorithm 2 (CG-BP + WS-RR) and OnlineAllocator into the
live coordinator without modifying existing optimization kernels.

- Phase 1 (execution_mode="ephemeral", default): each job launches ephemeral
  per-job Petals containers; peers hosting an active job cannot host a second
  ephemeral container simultaneously, so conflicting requests are queued and
  dispatched as soon as reservations release. Disjoint peer sets can run
  concurrently.
- Phase 2 (execution_mode="persistent"): multiple concurrent requests share
  already-placed persistent model blocks up to each peer's real VRAM/KV-cache
  budget via OnlineAllocator.admit() and WS-RR cache_wait() (Eq. 20).
"""
from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, replace
import os
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

from sun_optimizer import (
    Infeasible,
    OnlineAllocator,
    Route,
    Server,
    Session,
    Stage,
    cache_wait,
    shortest_route,
)


@dataclass
class ActiveReservation:
    request_id: str
    pool_key: Tuple[str, str]
    nodes: Tuple[str, ...]
    route: Optional[Route]
    started_at: float
    finish_at: float
    cache_bytes_by_node: Dict[str, int]


class RequestScheduler:
    """Single-coordinator authoritative scheduler with atomic reservations and queue."""

    def __init__(
        self,
        *,
        execution_mode: Optional[str] = None,
        max_queue_size: int = 128,
    ) -> None:
        mode = (execution_mode or os.getenv("COMPUTETORRENT_EXECUTION_MODE", "ephemeral")).strip().lower()
        if mode not in {"ephemeral", "persistent"}:
            raise ValueError("execution_mode must be 'ephemeral' or 'persistent'")
        self.execution_mode = mode
        self.max_queue_size = max(1, int(max_queue_size))
        self._lock = threading.RLock()
        self._allocators: Dict[Tuple[str, str], OnlineAllocator] = {}
        self._active: Dict[str, ActiveReservation] = {}
        self._queue: deque[Dict[str, Any]] = deque()
        self._queued_ids: set[str] = set()
        self._wake_event: Optional[asyncio.Event] = None

    def _event(self) -> asyncio.Event:
        if self._wake_event is None:
            self._wake_event = asyncio.Event()
        return self._wake_event

    def notify(self) -> None:
        if self._wake_event is not None:
            self._wake_event.set()

    def active_nodes(self) -> set[str]:
        with self._lock:
            nodes: set[str] = set()
            for res in self._active.values():
                nodes.update(res.nodes)
            return nodes

    def active_sessions_for_pool(self, pool_key: Tuple[str, str]) -> Dict[str, list[Session]]:
        """Return live KV-cache Session records by node_id for WS-RR Eq. 20 routing."""
        with self._lock:
            alloc = self._allocators.get(pool_key)
            if alloc is None:
                return {}
            return self._sessions(alloc, time.time())

    @staticmethod
    def _sessions(alloc: OnlineAllocator, now: float) -> Dict[str, list[Session]]:
        """Live sessions by node, with an honest end time for overdue ones.

        A request running past its predicted end still holds its cache. Taken
        literally, Eq. 20 would then see a wait of zero and keep choosing that
        full provider. Expect it to need as long again as it is already late.
        """
        sessions: Dict[str, list[Session]] = {}
        with alloc._lock:
            for record in alloc.active.values():
                late = now - record["finish_at"]
                finish_at = now + max(1.0, late) if late >= 0 else record["finish_at"]
                for st in record["route"].stages:
                    sessions.setdefault(st.node_id, []).append(
                        Session(record["id"], st.end - st.start, finish_at))
        return sessions

    def is_active_or_queued(self, request_id: str) -> bool:
        with self._lock:
            return request_id in self._active or request_id in self._queued_ids

    def get_or_create_allocator(
        self,
        pool_key: Tuple[str, str],
        servers: list[Server],
        layers: int,
        target_requests: int = 1,
        clients: Optional[Tuple[str, ...]] = None,
        hosting: Optional[list] = None,
    ) -> OnlineAllocator:
        with self._lock:
            existing = self._allocators.get(pool_key)
            if hosting is not None:
                if existing is not None and existing.layers == layers:
                    existing.follow_hosts(servers, hosting)
                    return existing
                alloc = OnlineAllocator(servers, layers, clients=clients, placement=hosting)
                self._allocators[pool_key] = alloc
                return alloc
            if existing is not None:
                # Reconfigure only when no live KV sessions exist on this pool.
                if not existing.active and (
                    {s.node_id for s in existing.servers} != {s.node_id for s in servers}
                    or existing.layers != layers
                ):
                    existing.reconfigure(servers, target_requests=target_requests, clients=clients)
                return existing
            alloc = OnlineAllocator(servers, layers, target_requests=target_requests, clients=clients)
            self._allocators[pool_key] = alloc
            return alloc

    def try_reserve(
        self,
        *,
        request_id: str,
        pool_key: Tuple[str, str],
        plan: list[dict],
        servers: Optional[list[Server]] = None,
        layers: Optional[int] = None,
        client: str = "coordinator",
        output_tokens: int = 32,
        target_requests: int = 1,
        now: Optional[float] = None,
        hosting: Optional[list] = None,
    ) -> Tuple[bool, Optional[Route], float]:
        """Atomically verify capacity & reserve KV-cache/peer slots for a request.

        `hosting` lists every range the pool really hosts, replicas included;
        `plan` is the one route through it that this request will use.
        Returns (admitted, route_or_none, estimated_wait_seconds).
        """
        now = time.time() if now is None else now
        with self._lock:
            if request_id in self._active:
                raise ValueError(f"Duplicate reservation for active request {request_id}")

            candidate_nodes = tuple(stage["node_id"] for stage in plan)

            # Phase 1 ephemeral exclusivity: an ephemeral worker container owns its peer
            # until the job completes or fails.
            if self.execution_mode == "ephemeral":
                busy_nodes = self.active_nodes()
                overlap = [n for n in candidate_nodes if n in busy_nodes]
                if overlap:
                    est_wait = self._estimate_wait_for_nodes(overlap, now)
                    return False, None, est_wait

            # Phase 2 / Sun OnlineAllocator real KV-cache reservation when Server models exist
            route: Optional[Route] = None
            cache_by_node: Dict[str, int] = {}
            finish_at = now + max(1.0, float(output_tokens) * 0.25)

            if servers and layers:
                alloc = self.get_or_create_allocator(
                    pool_key,
                    servers,
                    layers,
                    target_requests=max(1, int(target_requests)),
                    clients=(client,),
                    hosting=hosting,
                )
                if hosting is None and not alloc.active and len(alloc.placement) != len(plan):
                    alloc.reconfigure(servers, target_requests=max(1, int(target_requests)), clients=(client,))
                # Reserve the exact stages in `plan` inside OnlineAllocator under its lock
                # so dispatched stages and KV-cache reservations can never diverge.
                with alloc._lock:
                    if request_id in alloc.active:
                        raise ValueError("Duplicate active request")
                    by_id = {s.node_id: s for s in alloc.servers}
                    hosts = {p.node_id: p for p in alloc.placement}
                    sessions = self._sessions(alloc, now)
                    stages = []
                    max_wait = 0.0
                    total_inf = 0.0
                    for st in plan:
                        nid = st["node_id"]
                        srv = by_id.get(nid)
                        host = hosts.get(nid)
                        if srv is None or host is None:
                            # Fall back to OnlineAllocator's own route if plan references a node outside placement
                            stages = []
                            break
                        blocks = int(st["end"]) - int(st["start"])
                        inf = srv.edge_seconds(client, blocks, max(1, int(output_tokens)))
                        wait = cache_wait(srv, host, blocks, sessions.get(nid, ()), now)
                        if wait > 0:
                            max_wait = max(max_wait, wait)
                        total_inf += inf
                        stages.append(Stage(nid, int(st["start"]), int(st["end"]), host.start, host.end, inf, wait))
                    if stages:
                        route = Route(
                            tuple(stages),
                            total_inf,
                            max_wait,
                            max_wait + max(1, int(output_tokens)) * total_inf,
                            max_wait + max(1, int(output_tokens)) * total_inf,
                            any(s.end - s.start < s.host_end - s.host_start for s in stages),
                        )
                        if route.wait_seconds > 0:
                            admitted = False
                        else:
                            admitted = True
                            for st in route.stages:
                                srv = by_id[st.node_id]
                                used = sum(
                                    (s.end - s.start) * srv.cache_bytes
                                    for r in alloc.active.values()
                                    for s in r["route"].stages
                                    if s.node_id == st.node_id
                                )
                                host_blocks = hosts[st.node_id].end - hosts[st.node_id].start
                                required = host_blocks * srv.block_bytes + used + (st.end - st.start) * srv.cache_bytes
                                if required > srv.memory_bytes:
                                    admitted = False
                                    break
                            if admitted:
                                alloc.active[request_id] = dict(
                                    id=request_id,
                                    route=route,
                                    finish_at=now + route.completion_estimate_seconds,
                                )
                    else:
                        route, admitted = alloc.admit(request_id, client, max(1, int(output_tokens)), now)
                if not admitted:
                    est_wait = route.wait_seconds if route and route.wait_seconds > 0 else self._estimate_wait_for_nodes(candidate_nodes, now)
                    return False, route, est_wait
                by_id = {s.node_id: s for s in servers}
                for st in route.stages:
                    srv = by_id.get(st.node_id)
                    if srv is not None:
                        cache_by_node[st.node_id] = (st.end - st.start) * srv.cache_bytes
                finish_at = now + max(0.1, route.completion_estimate_seconds)
            else:
                # Baseline / cold-start path without Server calibration: still enforce
                # single-assignment exclusivity and track active node reservations.
                for stage in plan:
                    nid = stage["node_id"]
                    cache_by_node[nid] = 0

            self._active[request_id] = ActiveReservation(
                request_id=request_id,
                pool_key=pool_key,
                nodes=candidate_nodes,
                route=route,
                started_at=now,
                finish_at=finish_at,
                cache_bytes_by_node=cache_by_node,
            )
            return True, route, 0.0

    def _estimate_wait_for_nodes(self, nodes: Any, now: float) -> float:
        target = set(nodes)
        waits = [
            max(0.1, res.finish_at - now)
            for res in self._active.values()
            if target.intersection(res.nodes)
        ]
        return round(min(waits), 2) if waits else 1.0

    def release(self, request_id: str) -> None:
        """Release all reservations held by request_id and wake queued waiters."""
        with self._lock:
            res = self._active.pop(request_id, None)
            if res is not None:
                alloc = self._allocators.get(res.pool_key)
                if alloc is not None:
                    alloc.complete(request_id)
        self.notify()

    def reassign(self, request_id: str, from_node: str, to_node: str, chain: Optional[list[dict]] = None) -> None:
        """Move a live reservation after a stage recovered on another provider.

        `chain` lists the parts (node_id, start, end) when several share it.
        """
        if chain and len(chain) > 1:
            return self._reassign_to_chain(request_id, from_node, chain)
        with self._lock:
            res = self._active.get(request_id)
            if res is None:
                return
            res.nodes = tuple(to_node if n == from_node else n for n in res.nodes)
            if from_node in res.cache_bytes_by_node:
                res.cache_bytes_by_node[to_node] = res.cache_bytes_by_node.pop(from_node)
            if res.route is not None:
                res.route = replace(res.route, stages=tuple(
                    replace(st, node_id=to_node) if st.node_id == from_node else st for st in res.route.stages))
                alloc = self._allocators.get(res.pool_key)
                if alloc is not None:
                    with alloc._lock:
                        if request_id in alloc.active:
                            alloc.active[request_id]["route"] = res.route

    def _reassign_to_chain(self, request_id: str, from_node: str, chain: list[dict]) -> None:
        with self._lock:
            res = self._active.get(request_id)
            if res is None:
                return
            names = [part["node_id"] for part in chain]
            res.nodes = tuple(new for n in res.nodes for new in (names if n == from_node else [n]))
            total = sum(part["end"] - part["start"] for part in chain)
            held = res.cache_bytes_by_node.pop(from_node, None)
            if held is not None:
                for part in chain:
                    res.cache_bytes_by_node[part["node_id"]] = held * (part["end"] - part["start"]) // total
            if res.route is None:
                return
            stages = []
            for st in res.route.stages:
                stages += [st] if st.node_id != from_node else [
                    replace(st, node_id=part["node_id"], start=part["start"], end=part["end"],
                            host_start=part["start"], host_end=part["end"]) for part in chain]
            res.route = replace(res.route, stages=tuple(stages))
            alloc = self._allocators.get(res.pool_key)
            if alloc is not None:
                with alloc._lock:
                    if request_id in alloc.active:
                        alloc.active[request_id]["route"] = res.route

    def affected_requests_for_node(self, node_id: str) -> list[str]:
        """Return only active request IDs that depend on `node_id` (unaffected sessions excluded)."""
        with self._lock:
            return [
                req_id
                for req_id, res in self._active.items()
                if node_id in res.nodes
            ]

    def reconcile_stale_reservations(self, active_job_ids: set[str]) -> list[str]:
        """Release any stale KV-cache reservations not in `active_job_ids` (e.g. after restart)."""
        released: list[str] = []
        with self._lock:
            stale = [req_id for req_id in list(self._active) if req_id not in active_job_ids]
        for req_id in stale:
            self.release(req_id)
            released.append(req_id)
        return released

    def enqueue(self, item: Dict[str, Any]) -> int:
        """Append a request to the wait queue; returns 1-based queue position."""
        req_id = item["job"]["id"]
        with self._lock:
            if req_id in self._active or req_id in self._queued_ids:
                raise ValueError(f"Request {req_id} is already active or queued")
            if len(self._queue) >= self.max_queue_size:
                raise RuntimeError("Request queue is full; try again shortly")
            self._queue.append(item)
            self._queued_ids.add(req_id)
            pos = len(self._queue)
        self.notify()
        return pos

    def cancel_queued(self, request_id: str) -> Optional[Dict[str, Any]]:
        """Remove a queued request before dispatch, returning its entry if found."""
        with self._lock:
            if request_id not in self._queued_ids:
                return None
            removed = None
            kept: deque[Dict[str, Any]] = deque()
            while self._queue:
                entry = self._queue.popleft()
                if entry["job"]["id"] == request_id and removed is None:
                    removed = entry
                else:
                    kept.append(entry)
            self._queue = kept
            self._queued_ids.discard(request_id)
            return removed

    def pop_queued(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            if not self._queue:
                return None
            entry = self._queue.popleft()
            self._queued_ids.discard(entry["job"]["id"])
            return entry

    def requeue_front(self, item: Dict[str, Any]) -> None:
        req_id = item["job"]["id"]
        with self._lock:
            if req_id not in self._queued_ids and req_id not in self._active:
                self._queue.appendleft(item)
                self._queued_ids.add(req_id)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "execution_mode": self.execution_mode,
                "active_count": len(self._active),
                "queued_count": len(self._queue),
                "active_requests": [
                    {
                        "request_id": res.request_id,
                        "nodes": list(res.nodes),
                        "started_at": res.started_at,
                        "finish_at": res.finish_at,
                        "reserved_cache_bytes": dict(res.cache_bytes_by_node),
                    }
                    for res in self._active.values()
                ],
                "queued_request_ids": [entry["job"]["id"] for entry in self._queue],
            }
