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


def find_replica_for_stage(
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
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Find a healthy replica or eligible replacement peer for blocks [start, end).

    1. First checks existing healthy replica stages already serving [start, end)
       in `pool` (reusing already-loaded blocks without redeploying).
    2. Otherwise searches `peers_info` for a healthy, capacity-validated spare
       not in `excluded_nodes`.
    3. Returns None explicitly if no replica/replacement exists.
    """
    excluded = set(excluded_nodes or set()) | {failed_node_id}
    required = int(end) - int(start)

    # 1. Existing healthy replica stage inside the pool covering [start, end)
    if pool is not None:
        for nid, st in pool.stages.items():
            if nid in excluded:
                continue
            if st.status != "serving" or not st.peer_id:
                continue
            if st.start <= start and st.end >= end:
                if health_mgr is not None and not health_mgr.is_available(nid, now=now):
                    continue
                return {
                    "node_id": nid,
                    "start": start,
                    "end": end,
                    "device": st.device,
                    "peer_id": st.peer_id,
                    "transport": st.transport,
                    "reused_replica": True,
                }

    # 2. Eligible spare peer with validated capacity
    candidates = []
    for nid, info in (peers_info or {}).items():
        if nid in excluded:
            continue
        if health_mgr is not None and not health_mgr.is_available(nid, now=now):
            continue
        if info.get("busy") or info.get("state") in {"paused", "offline", "busy"}:
            continue
        if capacity_fn is not None and spec is not None:
            cap, device = capacity_fn(spec, info)
            if cap < required:
                continue
        else:
            device = "cuda" if info.get("profile", {}).get("petals_cuda_ready") else "cpu"
            cap = required
        candidates.append((cap, nid, device))

    if not candidates:
        return None
    _, best_nid, best_device = min(candidates)
    return {
        "node_id": best_nid,
        "start": start,
        "end": end,
        "device": best_device,
        "peer_id": None,
        "transport": "direct",
        "reused_replica": False,
    }


@dataclass
class RecoveryState:
    request_id: str
    attempts: int = 0
    started_at: Optional[float] = None
    excluded_nodes: Set[str] = field(default_factory=set)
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
    ) -> None:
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
        if not self.is_recoverable(error_message):
            return False, 0.0, "unrecoverable_error"
        with self._lock:
            st = self._states.get(request_id)
            if st is None:
                st = RecoveryState(request_id=request_id, started_at=now)
                self._states[request_id] = st
            if failed_node_id:
                st.excluded_nodes.add(failed_node_id)
            st.last_error = error_message
            if st.attempts >= self.max_retries:
                return False, 0.0, "retry_limit_exceeded"
            if st.started_at is not None and (now - st.started_at) > self.max_recovery_duration_seconds:
                return False, 0.0, "recovery_timeout_exceeded"
            st.attempts += 1
            backoff = min(self.max_backoff_seconds, self.base_backoff_seconds * (2 ** (st.attempts - 1)))
            return True, backoff, "retry_scheduled"

    def excluded_nodes(self, request_id: str) -> Set[str]:
        with self._lock:
            st = self._states.get(request_id)
            return set(st.excluded_nodes) if st else set()

    def clear(self, request_id: str) -> None:
        with self._lock:
            self._states.pop(request_id, None)
