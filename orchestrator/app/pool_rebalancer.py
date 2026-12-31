"""What a warm pool should do when a provider joins (Petals section 3.3, appendix D).

Decisions only; distributed.py carries them out. Two rules:
* a newcomer adds a copy of the layers that are served slowest, at once and
  without disturbing anyone;
* an idle pool moves to Sun's new placement only if that is predicted to be at
  least 20% faster, because every moved provider has to load layers again.
"""
import importlib.util
from pathlib import Path
import sys

from sun_optimizer import Infeasible
from sun_runtime import (CalibrationUnavailable, hosting_from_plan, pool_route, prepare_sun_servers, sun_plan)

MOVE_GAIN = 0.20  # Petals, appendix D.


def _layer_planner():
    if "layer_planner" in sys.modules:
        return sys.modules["layer_planner"]
    path = next(p / "05-allocator-churn" / "layer_planner.py" for p in Path(__file__).resolve().parents
                if (p / "05-allocator-churn" / "layer_planner.py").is_file())
    spec = importlib.util.spec_from_file_location("layer_planner", path)
    module = sys.modules["layer_planner"] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def unloaded_peers(pool, peers):
    """Peers as they would look with this pool's layers unloaded."""
    out = {}
    for node, info in peers.items():
        stage = pool.stages.get(node)
        if stage is None:
            out[node] = info
            continue
        profile = dict(info.get("profile") or {})
        record = profile.get("petals_capacity") or {}
        loaded = (stage.end - stage.start) * float(record.get("block_bytes") or 0)
        if stage.device == "cuda":
            free = float(profile.get("gpu_free_mib") or 0) + loaded / 2**20
            # The owner may rent out only part of the GPU.
            profile["gpu_free_mib"] = min(free, float(profile.get("gpu_usable_mib") or free))
        else:
            profile["free_ram_gb"] = float(profile.get("free_ram_gb") or 0) + loaded / 2**30
        out[node] = {**info, "profile": profile, **(
            {} if info.get("state") in {"paused", "offline"} else {"busy": False, "state": "idle"})}
    return out


def server_model(spec, node, peers, capacity_fn, native_fn, calibration):
    """The newcomer as Sun sees it, or None before anything was measured."""
    try:
        servers = prepare_sun_servers(spec, peers, capacity_fn, native_fn, calibration)[0]
    except (CalibrationUnavailable, Infeasible):
        return None
    return next((s for s in servers if s.node_id == node), None)


def join_range(pool, native):
    """The (start, end) a newcomer should load, or None if it has no room."""
    room = float(native["available_bytes"]) - float(native["reserve_bytes"])
    per_block = float(native["block_bytes"]) + max(1, pool.target_requests) * float(native["cache_bytes_per_block"])
    width = min(pool.layers, int(native["capacity_layers"]), int(room // per_block))
    if width < 1:
        return None
    # The same unit for every host: blocks per second for one block.
    known = [1 / s.decode_seconds for s in pool.servers.values()]
    usual = sum(known) / len(known) if known else 1.0
    speed = [0.0] * pool.layers
    for stage in pool.live_stages():
        model = pool.servers.get(stage.node_id)
        for block in range(stage.start, stage.end):
            speed[block] += 1 / model.decode_seconds if model else usual
    return _layer_planner().choose_underprovisioned_interval(pool.layers, speed, width)


def better_placement(spec, pool, peers, capacity_fn, native_fn, calibration):
    """(hosting, decision) when an idle pool should be rearranged, otherwise None."""
    peers = unloaded_peers(pool, peers)
    try:
        measured = prepare_sun_servers(spec, peers, capacity_fn, native_fn, calibration)[0]
        plan, decision = sun_plan(spec, peers, capacity_fn, native_fn, calibration,
                                  target_requests=pool.target_requests, persistent=True)
    except (CalibrationUnavailable, Infeasible):
        return None
    hosting = hosting_from_plan(plan, decision, {n: capacity_fn(spec, i)[1] for n, i in peers.items()})
    if pool.matches_plan(hosting):
        return None
    try:
        current = pool_route(spec, pool, measured)
    except Infeasible:
        current = None
    now = current[3]["estimated_per_token_seconds"] if current else None
    new = decision["estimated_per_token_seconds"]
    if str(pool.algorithm or "").startswith("sun"):
        if now is None or not _layer_planner().should_rebalance(1 / now, 1 / new, min_improvement_ratio=MOVE_GAIN):
            return None
    # A pool that began before anything was measured always moves to Sun's plan.
    decision["pool_before_estimated_per_token_seconds"] = now
    return hosting, decision, measured
