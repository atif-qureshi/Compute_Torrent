"""Turn the raw jobs of run_live_experiments.py into all-runs.csv and route_proof.json.

Checks what the benchmark claims: every run finished, on the expected kind of device, over
the planned route. A run that did not is kept in the table and named at the end.
"""
import argparse
import csv
import json
from pathlib import Path
import sys

COLUMNS = ("experiment", "network", "planner", "repeat", "job_id", "status", "algorithm", "providers", "devices", "layers",
           "generated_tokens", "prefill_latency_seconds", "distributed_generation_seconds", "throughput_tokens_per_sec",
           "latency_per_token_ms", "model_load_seconds", "total_seconds", "planner_seconds", "activation_bytes_sent",
           "activation_bytes_received", "recoveries", "route_matched", "error")


def row(entry):
    job = entry["job"]
    metrics, optimizer, plan = job.get("metrics") or {}, job.get("optimizer") or {}, job.get("plan") or []
    proof = job.get("route_proof") or metrics.get("route_proof") or {}
    return {**{k: metrics.get(k) for k in COLUMNS}, "experiment": entry["experiment"], "network": entry["network"],
            "planner": entry["labels"].get("planner", "baseline" if entry["experiment"] == "warm-up" else ""),
            "repeat": entry["labels"].get("repeat", ""), "job_id": job.get("id"), "status": job.get("status"),
            "algorithm": optimizer.get("algorithm"), "planner_seconds": optimizer.get("planner_seconds"), "providers": len(plan),
            "devices": "+".join(sorted({s.get("device") or "?" for s in plan})),
            "layers": " ".join(f"{s['node_id']}:{s['start']}-{s['end'] - 1}" for s in plan),
            "recoveries": len(job.get("recovery_events") or []), "route_matched": proof.get("all_stages_matched"),
            "error": job.get("error")}


def problems(rows, device, repeats):
    for r in rows:
        name = f"{r['experiment']} {r['planner']} {r['repeat']}".strip()
        if r["status"] != "completed":
            yield f"{name}: {r['status']} ({r['error']})"
        elif r["devices"] != device:
            yield f"{name}: ran on {r['devices'] or 'unknown devices'}, not {device}"
        elif r["route_matched"] is not True:
            yield f"{name}: the route that ran does not match the plan"
    measured = [r for r in rows if r["experiment"] != "warm-up"]
    for planner in sorted({r["planner"] for r in measured}):
        good = sum(r["planner"] == planner and r["status"] == "completed" for r in measured)
        if good < repeats:
            yield f"{planner}: {good} of {repeats} repeats completed"
    if not measured:
        yield "no measured runs"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("raw", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--device", choices=["cpu", "cuda"], required=True)
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    entries = [json.loads(line) for line in args.raw.read_text(encoding="utf-8").splitlines() if line.strip()]
    rows = [row(e) for e in entries]
    with (args.folder / "all-runs.csv").open("w", newline="", encoding="utf-8") as out:
        writer = csv.DictWriter(out, COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    (args.folder / "route_proof.json").write_text(json.dumps(
        {e["job"]["id"]: e["job"].get("route_proof") or (e["job"].get("metrics") or {}).get("route_proof") for e in entries}, indent=2), encoding="utf-8")
    found = list(problems(rows, args.device, args.repeats))
    for text in found:
        print("PROBLEM " + text)
    print(f"{len(rows)} run(s) in all-runs.csv, {len(found)} problem(s)")
    return int(bool(found))


if __name__ == "__main__":
    sys.exit(main())
