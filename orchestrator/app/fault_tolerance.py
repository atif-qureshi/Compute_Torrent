"""Research-based fault tolerance & failure recovery for ComputeTorrent.

Combines:
- Petals (Borzunov et al., NeurIPS 2023, Sec. 3.2 / Alg. 1 & 3) replica-aware
  server replacement and client-side activation recovery concepts.
- Heartbeat-based failure detection (healthy -> suspected -> unavailable -> recovering)
  so a single delayed heartbeat never falsely triggers failover.
- Controlled exponential-backoff retry policy with excluded-peer tracking and
  recoverable vs. unrecoverable error classification.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import threading
import time
from typing import Any, Callable, Dict, Iterable, Optional, Set


VALID_HEALTH_STATES = {"healthy", "suspected", "unavailable", "recovering"}


@dataclass
class PeerHealthRecord:
    node_id: str
    state: str = "healthy"
    last_heartbeat_at: float = 0.0
    missed_heartbeats: int = 0
    suspected_at: Optional[float] = None
    unavailable_at: Optional[float] = None
    last_reason: Optional[str] = None


class FailureDetectionManager:
    """Thread-safe heartbeat and disconnect monitor for provider peers."""

    def __init__(
        self,
        *,
        heartbeat_interval_seconds: float = 5.0,
        suspect_timeout_seconds: float = 12.0,
        unavailable_timeout_seconds: float = 30.0,
        recovering_grace_seconds: float = 10.0,
    ) -> None:
        if suspect_timeout_seconds <= 0 or unavailable_timeout_seconds < suspect_timeout_seconds:
            raise ValueError("unavailable_timeout_seconds must be >= suspect_timeout_seconds > 0")
        self.heartbeat_interval_seconds = float(heartbeat_interval_seconds)
        self.suspect_timeout_seconds = float(suspect_timeout_seconds)
        self.unavailable_timeout_seconds = float(unavailable_timeout_seconds)
        self.recovering_grace_seconds = float(recovering_grace_seconds)
        self._lock = threading.RLock()
        self._peers: Dict[str, PeerHealthRecord] = {}

    def record_heartbeat(self, node_id: str, now: Optional[float] = None) -> PeerHealthRecord:
        now = time.time() if now is None else now
        with self._lock:
            rec = self._peers.get(node_id)
            if rec is None:
                rec = PeerHealthRecord(node_id=node_id, state="healthy", last_heartbeat_at=now)
                self._peers[node_id] = rec
                return rec
            prev_state = rec.state
            rec.last_heartbeat_at = now
            rec.missed_heartbeats = 0
            rec.suspected_at = None
            if prev_state in {"unavailable", "recovering"}:
                # Transition through recovering before returning to healthy, or
                # promote to healthy once recovering grace period has elapsed.
                if prev_state == "unavailable":
                    rec.state = "recovering"
                    rec.unavailable_at = None
                    rec.last_reason = "reconnected"
                elif rec.last_reason == "reconnected" and (now - rec.last_heartbeat_at) >= 0:
                    rec.state = "healthy"
                    rec.last_reason = None
            else:
                rec.state = "healthy"
                rec.last_reason = None
            return rec

    def confirm_recovered(self, node_id: str, now: Optional[float] = None) -> PeerHealthRecord:
        now = time.time() if now is None else now
        with self._lock:
            rec = self._peers.setdefault(node_id, PeerHealthRecord(node_id=node_id, last_heartbeat_at=now))
            rec.state = "healthy"
            rec.last_heartbeat_at = now
            rec.missed_heartbeats = 0
            rec.suspected_at = None
            rec.unavailable_at = None
            rec.last_reason = None
            return rec

    def record_disconnect(self, node_id: str, reason: str = "disconnected", now: Optional[float] = None) -> PeerHealthRecord:
        now = time.time() if now is None else now
        with self._lock:
            rec = self._peers.setdefault(node_id, PeerHealthRecord(node_id=node_id, last_heartbeat_at=now))
            rec.state = "unavailable"
            rec.unavailable_at = now
            rec.last_reason = reason
            return rec

    def evaluate_peer(self, node_id: str, now: Optional[float] = None) -> str:
        """Evaluate peer health from heartbeat age without false-positive single-delay failures."""
        now = time.time() if now is None else now
        with self._lock:
            rec = self._peers.get(node_id)
            if rec is None:
                return "unavailable"
            if rec.state == "unavailable":
                return "unavailable"
            age = max(0.0, now - rec.last_heartbeat_at)
            if age >= self.unavailable_timeout_seconds:
                rec.state = "unavailable"
                rec.unavailable_at = rec.unavailable_at or now
                rec.last_reason = rec.last_reason or "heartbeat_timeout"
            elif age >= self.suspect_timeout_seconds:
                if rec.state == "healthy":
                    rec.suspected_at = now
                rec.state = "suspected"
                rec.missed_heartbeats = max(1, int(age // max(1.0, self.heartbeat_interval_seconds)))
                rec.last_reason = rec.last_reason or "delayed_heartbeat"
            elif rec.state == "recovering":
                return "recovering"
            else:
                rec.state = "healthy"
            return rec.state

    def is_available(self, node_id: str, now: Optional[float] = None) -> bool:
        return self.evaluate_peer(node_id, now=now) in {"healthy", "recovering"}

    def unavailable_peers(self, now: Optional[float] = None) -> list[str]:
        now = time.time() if now is None else now
        with self._lock:
            return [nid for nid in list(self._peers) if self.evaluate_peer(nid, now=now) == "unavailable"]

    def snapshot(self, now: Optional[float] = None) -> Dict[str, Any]:
        now = time.time() if now is None else now
        with self._lock:
            out: Dict[str, Any] = {}
            for nid in list(self._peers):
                state = self.evaluate_peer(nid, now=now)
                rec = self._peers[nid]
                out[nid] = {
                    "state": state,
                    "last_heartbeat_at": rec.last_heartbeat_at,
                    "missed_heartbeats": rec.missed_heartbeats,
                    "last_reason": rec.last_reason,
                }
            return out


def find_replacement_chain(
    pool,
    failed_node_id: str,
    start: int,
    end: int,
    *,
    peers_info: Dict[str, dict],
    health_mgr: Optional[FailureDetectionManager] = None,
    capacity_fn: Optional[Callable[[dict, dict], tuple[int, str]]] = None,
    spec: Optional[dict] = None,
    excluded_nodes: Optional[Set[str]] = None,
    loaded: Optional[Dict[str, dict]] = None,
    movable: Optional[Dict[str, dict]] = None,
    cost_fn: Optional[Callable[[str, int], Optional[float]]] = None,
    max_stages: Optional[int] = None,
    now: Optional[float] = None,
) -> Optional[list[Dict[str, Any]]]:
    """The best providers to take over blocks [start, end) (Petals, algorithm 3).

    One provider or several in a row, each serving the next part of the range.
    Preferred, in this order: loading as few blocks as possible (a loaded copy
    continues at once), not taking an idle copy away from other layers, the
    lowest expected time, the fewest providers, the smallest sufficient spare.

    `loaded` are parts this recovery already started, `movable` idle pool
    copies as they would look unloaded. `cost_fn` gives the seconds for some
    blocks on a node, None when unmeasured, infinity when it has no cache left.
    Returns None when the range cannot be covered.
    """
    start, end = int(start), int(end)
    excluded = set(excluded_nodes or ()) | {failed_node_id}
    healthy = lambda nid: health_mgr is None or health_mgr.is_available(nid, now=now)
    hosts: Dict[str, dict] = {}  # node -> the blocks it serves already
    for nid, st in (pool.stages.items() if pool is not None else ()):
        if st.status == "serving" and st.peer_id and nid not in excluded and healthy(nid):
            hosts[nid] = dict(start=st.start, end=st.end, device=st.device, peer_id=st.peer_id,
                              transport=st.transport, reused_replica=True)
    for nid, st in (loaded or {}).items():
        if nid not in excluded and healthy(nid):
            hosts[nid] = {**st, "reused_replica": False}
    hosts = {n: h for n, h in hosts.items() if h["start"] < end and h["end"] > start}
    in_pool = {st.node_id for st in pool.live_stages()} if pool is not None else set()
    spares = []
    for source, moving in ((peers_info, False), (movable or {}, True)):
        for nid, info in (source or {}).items():
            if nid in excluded or nid in hosts and not moving or not healthy(nid) or nid in in_pool and not moving:
                continue
            if info.get("busy") or info.get("state") in {"paused", "offline", "busy"}:
                continue
            if capacity_fn is not None and spec is not None:
                cap, device = capacity_fn(spec, info)
            else:
                cap, device = end - start, "cuda" if info.get("profile", {}).get("petals_cuda_ready") else "cpu"
            if cap > 0:
                spares.append((nid, int(cap), device, moving))
    # The search is exponential in the number of candidates: keep the best ones.
    hosts = dict(sorted(hosts.items(), key=lambda h: (-(min(h[1]["end"], end) - max(h[1]["start"], start)), h[0]))[:8])
    spares.sort(key=lambda s: (s[3], -min(s[1], end - start), s[1], s[0]))
    spares = spares[:8]
    measured = cost_fn is not None and all(cost_fn(n, 1) is not None for n in [*hosts, *(s[0] for s in spares)])

    def seconds(nid, blocks):
        value = cost_fn(nid, blocks) if cost_fn is not None else None
        return value if value == float("inf") or measured else 1.0

    edges = [(nid, h["start"], h["end"], None, h["device"], False) for nid, h in hosts.items()]
    edges += [(nid, start, end, cap, device, moving) for nid, cap, device, moving in spares]
    cuts = {h["start"] for h in hosts.values()} | {end}
    best = {(start, frozenset()): ((0, 0, 0.0, 0, 0, ()), ())}
    for position in range(start, end):
        for (at, used), (score, chain) in list(best.items()):
            if at != position or (max_stages is not None and len(chain) >= max_stages):
                continue
            for nid, low, high, cap, device, moving in edges:
                if nid in used or not low <= at < high:
                    continue
                reach = min(high, end) if cap is None else min(at + cap, end)
                for stop in {reach} | {c for c in cuts if at < c < reach}:
                    time_needed = seconds(nid, stop - at)
                    if time_needed == float("inf"):
                        continue
                    new_score = (score[0] + (stop - at if cap is not None else 0), score[1] + int(moving),
                                 score[2] + time_needed, score[3] + 1, score[4] + (cap or 0), score[5] + (nid,))
                    key = (stop, used | {nid})
                    if key not in best or new_score < best[key][0]:
                        part = {"node_id": nid, "start": at, "end": stop, "device": device,
                                "peer_id": None, "transport": "direct", "reused_replica": False}
                        if cap is None:
                            part.update({k: hosts[nid][k] for k in ("peer_id", "transport", "reused_replica")})
                        best[key] = (new_score, chain + (part,))
    complete = [value for (at, _), value in best.items() if at == end]
    return [dict(part) for part in min(complete, key=lambda v: v[0])[1]] if complete else None


def find_replica_for_stage(pool, failed_node_id, start, end, **options) -> Optional[Dict[str, Any]]:
    """One provider for all of [start, end), or None."""
    chain = find_replacement_chain(pool, failed_node_id, start, end, max_stages=1, **options)
    return chain[0] if chain else None


@dataclass
class RecoveryState:
    request_id: str
    attempts: int = 0
    started_at: Optional[float] = None
    excluded_nodes: Set[str] = field(default_factory=set)
    failures: Dict[str, int] = field(default_factory=dict)
    banned_until: Dict[str, float] = field(default_factory=dict)
    last_error: Optional[str] = None


class RecoveryPolicy:
    """Controlled exponential-backoff retry policy with failure classification."""

    _UNRECOVERABLE_MARKERS = (
        "invalid json",
        "invalid xml",
        "unsupported pilot model",
        "exceeds the small-model limit",
        "cancelled",
        "stopped by operator",
        "out of memory",
        "out-of-memory",
        "oom",
        "sigkill",
        "exit code -9",
        "exit code 137",
        "runtime exited or restarted",
        "runtime exited unexpectedly",
    )

    def __init__(
        self,
        *,
        max_retries: int = 3,
        base_backoff_seconds: float = 0.5,
        max_backoff_seconds: float = 8.0,
        max_recovery_duration_seconds: float = 600.0,
        ban_seconds: float = 60.0,
    ) -> None:
        self.ban_seconds = max(0.0, float(ban_seconds))
        self.max_retries = max(0, int(max_retries))
        self.base_backoff_seconds = max(0.0, float(base_backoff_seconds))
        self.max_backoff_seconds = max(self.base_backoff_seconds, float(max_backoff_seconds))
        self.max_recovery_duration_seconds = max(1.0, float(max_recovery_duration_seconds))
        self._lock = threading.RLock()
        self._states: Dict[str, RecoveryState] = {}

    def is_recoverable(self, error_message: str) -> bool:
        msg = (error_message or "").lower()
        return not any(marker in msg for marker in self._UNRECOVERABLE_MARKERS)

    def begin_attempt(
        self,
        request_id: str,
        *,
        failed_node_id: Optional[str] = None,
        error_message: str = "",
        now: Optional[float] = None,
    ) -> tuple[bool, float, str]:
        """Record a failure and decide whether to retry.

        Returns (should_retry, backoff_seconds, reason).
        """
        now = time.time() if now is None else now
        # Those errors are final for the request. On a named provider (say, it ran
        # out of memory) they only mean that this provider must be replaced.
        if not failed_node_id and not self.is_recoverable(error_message):
            return False, 0.0, "unrecoverable_error"
        with self._lock:
            st = self._states.get(request_id)
            if st is None:
                st = RecoveryState(request_id=request_id, started_at=now)
                self._states[request_id] = st
            if failed_node_id:
                st.excluded_nodes.add(failed_node_id)
                # Like Petals' ban: temporary, and twice as long after each failure.
                count = st.failures[failed_node_id] = st.failures.get(failed_node_id, 0) + 1
                st.banned_until[failed_node_id] = now + self.ban_seconds * 2 ** min(count - 1, 6)
            st.last_error = error_message
            st.started_at = now if st.started_at is None else st.started_at
            if st.attempts >= self.max_retries:
                return False, 0.0, "retry_limit_exceeded"
            if st.started_at is not None and (now - st.started_at) > self.max_recovery_duration_seconds:
                return False, 0.0, "recovery_timeout_exceeded"
            st.attempts += 1
            backoff = min(self.max_backoff_seconds, self.base_backoff_seconds * (2 ** (st.attempts - 1)))
            return True, backoff, "retry_scheduled"

    def excluded_nodes(self, request_id: str, now: Optional[float] = None) -> Set[str]:
        """Providers this request must not use. With `now`, only while their ban lasts."""
        with self._lock:
            st = self._states.get(request_id)
            if st is None:
                return set()
            return {n for n in st.excluded_nodes if now is None or st.banned_until.get(n, 0) > now}

    def recovered(self, request_id: str) -> None:
        """A replacement took over, so the retry limits start anew.

        They stop a request that cannot recover. A long answer may lose many
        providers one after another and survive each loss (Petals, section 3.2).
        """
        with self._lock:
            st = self._states.get(request_id)
            if st is not None:
                st.attempts, st.started_at = 0, None

    def clear(self, request_id: str) -> None:
        with self._lock:
            self._states.pop(request_id, None)
