"""How many requests to place blocks for: Sun et al. section 3.3.1.

|R| is the mean plus one standard deviation of the number of requests that
arrive during one session, measured from this model's own request history.
Bound (19) is applied afterwards by sun_optimizer.suggest_request_target.
"""
import math
import statistics

# Long enough for a stable deviation, short enough to follow a change in use.
WINDOWS = 30
MIN_WINDOWS = 3


def _number(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def session_seconds(jobs):
    """Typical time one request holds its KV cache, from completed runs."""
    durations = []
    for job in jobs:
        metrics = job.get("metrics") or {}
        if job.get("status") == "completed" and _number(metrics.get("distributed_generation_seconds")):
            load = metrics.get("model_load_seconds")
            durations.append(metrics["distributed_generation_seconds"] + (load if _number(load) else 0))
    return statistics.median(durations[-WINDOWS:]) if durations else None


def estimate_arrivals(jobs, model_id, revision, now):
    """Arrivals per session-long window, newest last, or why that is unknown."""
    wanted = [j for j in jobs if isinstance(j, dict) and _number(j.get("created_at")) and j["created_at"] <= now
              and (j.get("spec") or {}).get("model_id") == model_id
              # A request that failed before resolving "main" still arrived.
              and (j.get("spec") or {}).get("revision") in {revision, "main", None}]
    wanted.sort(key=lambda j: j["created_at"])
    duration = session_seconds(wanted)
    if duration is None:
        return dict(source="no_completed_session_yet", counts=None)
    duration = max(1.0, duration)
    # Start at the first known arrival: earlier silence was never observed.
    observed = now - wanted[0]["created_at"]
    windows = min(WINDOWS, int(observed // duration))
    if windows < MIN_WINDOWS:
        return dict(source="history_shorter_than_three_sessions", counts=None, session_seconds=round(duration, 3))
    counts = [0] * windows
    for job in wanted:
        index = int((now - job["created_at"]) // duration)
        if index < windows:
            counts[windows - 1 - index] += 1
    mean, deviation = statistics.mean(counts), statistics.pstdev(counts)
    return dict(source="observed_arrivals", counts=counts, session_seconds=round(duration, 3), windows=windows,
                mean=round(mean, 4), standard_deviation=round(deviation, 4),
                mean_plus_deviation=max(1, math.ceil(mean + deviation)))
