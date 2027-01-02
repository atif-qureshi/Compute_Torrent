"""Experiments on the real coordinator and its real providers.

Every number comes from a completed job. Nothing is estimated: a run that
failed is listed as failed and left out of the averages.

    python run_live_experiments.py planners --network "AWS, no limit"
    python run_live_experiments.py users --users 1 2 4 --planner sun
    python run_live_experiments.py recovery --stop-command "ssh {node} docker ps -q --filter name=ct-layer | xargs docker kill"

`--network` is only a label. Set the limit itself on the providers with `tc`
first (docs/comparing Benchmark.md, 4.3), and run once per network. Without
--stop-command, `recovery` tells you which provider to switch off by hand.
Every raw job is appended to --output, prompts left out.
"""
import argparse
import json
from pathlib import Path
import shlex
import statistics
import subprocess
import threading
import time

from run_petals_experiment import local_token, request

FINAL = {"completed", "failed", "cancelled"}


class Coordinator:
    def __init__(self, args):
        self.args, self.token = args, local_token(args.env_file)
        self.lock = threading.Lock()

    def call(self, path, body=None):
        return request(self.args.url, self.token, path, body)

    def submit(self, planner):
        recipe = dict(model_id=self.args.model_id, revision=self.args.revision, prompt=self.args.prompt,
                      max_new_tokens=self.args.tokens, min_peers=self.args.min_peers, max_peers=self.args.max_peers,
                      benchmark=False, planner=planner)
        return self.call("/api/distributed/jobs", dict(format="json", content=json.dumps(recipe)))["id"]

    def job(self, job_id):
        return self.call("/api/distributed/jobs/" + job_id)

    def finish(self, job_id, watch=lambda job, seconds: None):
        started = time.monotonic()
        first_running = None
        while time.monotonic() - started < 3600:
            job = self.job(job_id)
            if first_running is None and (job.get("metrics") or {}).get("generated_tokens"):
                first_running = time.monotonic() - started
            watch(job, time.monotonic() - started)
            if job["status"] in FINAL:
                return job, first_running
            time.sleep(1)
        raise TimeoutError(f"Job {job_id} ran for more than an hour")

    def save(self, experiment, job, **labels):
        kept = {k: job.get(k) for k in ("id", "status", "error", "created_at", "updated_at", "plan", "metrics",
                                        "optimizer", "recovery_events", "route_proof")}
        kept["spec"] = {k: v for k, v in (job.get("spec") or {}).items() if k not in {"prompt", "shard_manifest"}}
        row = dict(experiment=experiment, measurement_kind="measured on live providers", network=self.args.network,
                   labels=labels, job=kept)
        with self.lock:
            self.args.output.parent.mkdir(parents=True, exist_ok=True)
            with self.args.output.open("a", encoding="utf-8") as out:
                out.write(json.dumps(row) + "\n")


def timings(job):
    """Seconds per token as in Sun et al.: everything, the first token, the others."""
    if job["status"] != "completed":
        return None
    m = job.get("metrics") or {}
    first, total, count = (m.get(k) for k in ("prefill_latency_seconds", "distributed_generation_seconds", "generated_tokens"))
    if not (first and total and count) or count < 2:
        return None
    return dict(per_token=total / count, first=first, remaining=(total - first) / (count - 1), speed=count / total,
                planning=(job.get("optimizer") or {}).get("planner_seconds"))


def cell(values, digits=3):
    values = [v for v in values if v is not None]
    if not values:
        return "not measured"
    if len(values) == 1:
        return f"{values[0]:.{digits}f} (1 run)"
    return f"{statistics.mean(values):.{digits}f} ± {statistics.stdev(values):.{digits}f}"


def table(title, columns, rows):
    print(f"\n{title}\n\n| " + " | ".join(columns) + " |\n|" + "---|" * len(columns))
    for row in rows:
        print("| " + " | ".join(map(str, row)) + " |")


def planners(coordinator, args):
    """Alternates the planners, so a slow hour on the network hits all of them alike."""
    found = {name: [] for name in args.planners}
    if "sun" in args.planners and not args.skip_warm_up:
        # Sun needs measured links; an ordinary run over all providers makes them.
        job, _ = coordinator.finish(coordinator.submit("baseline"))
        coordinator.save("warm-up", job)
        if job["status"] != "completed":
            raise RuntimeError(f"The warm-up run failed: {job.get('error')}")
    for repeat in range(args.repeats):
        order = args.planners[repeat % len(args.planners):] + args.planners[:repeat % len(args.planners)]
        for name in order:
            job, _ = coordinator.finish(coordinator.submit(name))
            coordinator.save("planners", job, planner=name, repeat=repeat)
            values = timings(job)
            used = (job.get("optimizer") or {}).get("algorithm")
            layers = ", ".join(f"{s['node_id']} {s['start']}-{s['end'] - 1}" for s in job.get("plan") or [])
            print(f"{name} {repeat + 1}/{args.repeats}: {job['status']} [{used}] {layers} {job.get('error') or ''}", flush=True)
            if values:
                found[name].append(values)
    base = [v["per_token"] for v in found.get("baseline", [])]
    rows = []
    for name, runs in found.items():
        mean = statistics.mean(v["per_token"] for v in runs) if runs else None
        change = (f"{100 * (1 - mean / statistics.mean(base)):+.0f}%" if mean and base and name != "baseline" else "")
        rows.append([args.network, name, len(runs)] + [cell([v[k] for v in runs], d) for k, d in
                    (("per_token", 3), ("first", 3), ("remaining", 3), ("planning", 4))] + [change])
    table("Planners (seconds, mean ± std)", ["Network", "Planner", "Runs", "Per token", "First token", "Remaining token",
                                            "Planning", "Less time than baseline"], rows)


def users(coordinator, args):
    rows = []
    for count in args.users:
        jobs, lock = [], threading.Lock()

        def one():
            started = time.monotonic()
            try:
                job, first = coordinator.finish(coordinator.submit(args.planner))
            except Exception as exc:
                job, first = dict(status="failed", error=str(exc)), None
            coordinator.save("users", job, users=count, first_token_after_seconds=first)
            with lock:
                jobs.append((job, first, time.monotonic() - started))
        started = time.monotonic()
        threads = [threading.Thread(target=one) for _ in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        # Windows clocks tick every 16 ms; a faster run would divide by zero below.
        wall = max(time.monotonic() - started, 1e-3)
        runs = [timings(job) for job, _, _ in jobs]
        runs = [r for r in runs if r]
        tokens = sum(job["metrics"]["generated_tokens"] for job, _, _ in jobs if job["status"] == "completed")
        rows.append([args.network, count, f"{len(runs)}/{count}", cell([r["speed"] for r in runs], 2),
                     cell([first for _, first, _ in jobs], 1), f"{tokens / wall:.2f}"])
    table("Users at the same time (mean ± std over users)", ["Network", "Users", "Completed", "Tokens/s for each user",
          "Seconds from sending to the first token (with waiting and loading)", "Tokens/s for all users together"], rows)


def recovery(coordinator, args):
    rows = []
    for repeat in range(args.repeats):
        state = dict(stopped=None, last=(0, 0.0), gap=0.0)

        def watch(job, seconds):
            count = (job.get("metrics") or {}).get("generated_tokens") or 0
            if state["stopped"] is None and job["status"] == "running" and count >= args.after_tokens:
                victim = job["plan"][args.stage]["node_id"]
                if args.stop_command:
                    subprocess.run(args.stop_command.format(node=shlex.quote(victim)), shell=True, check=True, timeout=60)
                else:
                    print(f"\a>>> Switch off provider {victim} NOW", flush=True)
                state.update(stopped=victim)
            if count != state["last"][0]:
                if state["stopped"]:
                    state["gap"] = max(state["gap"], seconds - state["last"][1])
                state["last"] = (count, seconds)
        job, _ = coordinator.finish(coordinator.submit(args.planner), watch)
        coordinator.save("recovery", job, stopped=state["stopped"], longest_gap_seconds=state["gap"])
        events = (job.get("metrics") or {}).get("stage_recoveries") or []
        restarts = [e for e in job.get("recovery_events") or [] if e.get("reason", "").startswith("mid_inference")]
        rows.append([repeat + 1, state["stopped"] or "nobody (too few tokens)", job["status"],
                     (restarts[-1].get("recovery_mode") if restarts else "no failure noticed"),
                     f"{events[-1]['recovery_seconds']:.1f}" if events else "not measured",
                     f"{state['gap']:.0f}" if state["gap"] else "not measured",
                     events[-1]["replayed_tokens"] if events else ""])
        if repeat + 1 < args.repeats:
            input("Start that provider again, wait until it is online, then press Enter. ")
    table("Provider lost while answering", ["Run", "Stopped", "Job", "Recovery", "Seconds the stage was down",
          "Longest pause seen by the user (s, ±1)", "Tokens replayed on that stage"], rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("experiment", choices=["planners", "users", "recovery"])
    parser.add_argument("--url", default="http://127.0.0.1:8001")
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--network", default="not limited", help="label for the tables")
    parser.add_argument("--model-id", default="bigscience/bloomz-560m")
    parser.add_argument("--revision", default="main")
    parser.add_argument("--prompt", default="Explain volunteer computing in one sentence.")
    parser.add_argument("--tokens", type=int, default=64)
    parser.add_argument("--min-peers", type=int, default=1)
    parser.add_argument("--max-peers", type=int, default=8)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--planners", nargs="+", choices=["baseline", "petals", "sun"], default=["baseline", "petals", "sun"])
    parser.add_argument("--planner", choices=["auto", "baseline", "petals", "sun"], default="auto")
    parser.add_argument("--skip-warm-up", action="store_true")
    parser.add_argument("--users", type=int, nargs="+", default=[1, 2, 4])
    parser.add_argument("--after-tokens", type=int, default=10)
    parser.add_argument("--stage", type=int, default=-1, help="which part of the route to stop")
    parser.add_argument("--stop-command", help="{node} becomes the provider's name")
    parser.add_argument("--output", type=Path, default=Path("runtime/benchmarks/live-experiments.jsonl"))
    args = parser.parse_args()
    coordinator = Coordinator(args)
    if coordinator.call("/api/distributed/status").get("status") != "ready":
        raise RuntimeError("The Petals gateway is not ready")
    globals()[args.experiment](coordinator, args)
    print(f"\nRaw jobs: {args.output}")


if __name__ == "__main__":
    main()
