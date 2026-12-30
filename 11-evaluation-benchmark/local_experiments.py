"""Experiments on real Petals servers on this one computer.

Real: the servers, the coordinator's planners, the client, recovery, and every
second reported. Not real: the model (small and random), the distances
(slow_link.py) and the memory limits. Use this to check that a mechanism
works and which way it moves the numbers. For the report's own tables use
run_live_experiments.py on the AWS providers.

    python local_experiments.py planners|network|users|recovery
"""
import argparse
import json
from pathlib import Path
import statistics
import sys
import time

from local_swarm import JOB, REPO, RUNTIME, LocalSwarm
from slow_link import SlowLinks

sys.path[:0] = [str(REPO / "orchestrator" / "app"), str(RUNTIME)]
LABEL = "real Petals servers on one computer; small random model; emulated distances"


def spread(values):
    return dict(mean=statistics.mean(values), std=statistics.stdev(values) if len(values) > 1 else 0.0, runs=len(values))


def timings(run):
    if run["status"] != "completed":
        raise RuntimeError(f"{run.get('error')}\n{run['log'][-3000:]}")
    m = run["metrics"]
    first, total, count = m["prefill_latency_seconds"], m["distributed_generation_seconds"], m["generated_tokens"]
    return dict(per_token=total / count, first_token=first, remaining_token=(total - first) / max(1, count - 1))


def repeat(swarm, plan, times, **options):
    runs = [swarm.generate(plan, **options) for _ in range(times)]
    rows = [timings(r) for r in runs]
    return {k: spread([r[k] for r in rows]) for k in rows[0]}, runs[-1]


def show(title, columns, rows):
    print(f"\n{title}\n({LABEL}; milliseconds, mean ± std)\n")
    print("| " + " | ".join(columns) + " | Per token | First token | Remaining token |")
    print("|" + "---|" * (len(columns) + 3))
    for names, values in rows:
        cells = [f"{1000 * values[k]['mean']:.1f} ± {1000 * values[k]['std']:.1f}"
                 for k in ("per_token", "first_token", "remaining_token")]
        print("| " + " | ".join(map(str, names)) + " | " + " | ".join(cells) + " |", flush=True)


def planners(args):
    """The coordinator's three planners choose layers; the same servers then run each choice."""
    import distributed
    from capacity_probe import measure
    from sun_runtime import record_calibration
    # Name: one-way delay to the coordinator, and how many layers fit.
    where = {"far": (.060, 8), "middle": (.020, 4), "near-1": (.004, 3), "near-2": (.004, 3), "near-3": (.004, 3)}
    links = SlowLinks(lambda a, b: where[b if a == "client" else a][0] if "client" in (a, b) else .02)
    with LocalSwarm({n: (0, 1) for n in where}, layers=8, hidden=256, links=links) as swarm:
        spec = dict(model_id=str(swarm.model), revision="main", layers=8, hidden_size=256, min_peers=1, max_peers=5,
                    max_new_tokens=args.tokens)
        native = measure(dict(spec=spec, device="cpu", cpu_limit=1, memory_gb=4))
        peers = {}
        for name, (_, fits) in where.items():
            room = fits * (native["block_bytes"] + native["cache_bytes_per_block"]) + native["reserve_bytes"] + 1
            peers[name] = dict(state="idle", busy=False, client_ip=name, server_host="here", network_mode="LAN", profile=dict(
                petals_enabled=True, docker_ok=True, petals_protocol_version=1, petals_network_revision=2,
                petals_capacity_protocol=2, petals_runtime_digest="local", free_ram_gb=8, memory_limit_gb=8, disk_free_gb=50,
                gpu_free_mib=0, petals_capacity={**native, "available_bytes": room, "capacity_layers": fits}))
        calibration, rows, report = {}, [], {}
        for planner in ("baseline", "petals", "sun"):
            note, started = {}, time.perf_counter()
            plan = distributed.placement(spec, peers, calibration=calibration, policy=planner, diagnostics=note)
            planning = time.perf_counter() - started
            for stage in plan:
                if swarm.hosts[stage["node_id"]] != (stage["start"], stage["end"]):
                    swarm.kill(stage["node_id"])
                    swarm.start(stage["node_id"], (stage["start"], stage["end"]))
            for stage in plan:
                swarm.wait(stage["node_id"])
            route = swarm.plan(*((s["node_id"], s["start"], s["end"]) for s in plan))
            values, last = repeat(swarm, route, args.repeats, tokens=args.tokens)
            if planner == "baseline":  # It uses everyone, so it measures every link.
                calibration = record_calibration(dict(id=JOB, status="completed", spec=spec, plan=route,
                                                      metrics=last["metrics"]), peers, distributed.native_capacity)
            text = ", ".join(f"{s['node_id']} {s['start']}-{s['end'] - 1}" for s in plan)
            rows.append(((planner, text, f"{1000 * planning:.1f}"), values))
            report[planner] = dict(values, plan=text, planning_seconds=planning,
                                   predicted_per_token=note.get("estimated_per_token_seconds") if planner == "sun" else None)
    show("Planners", ("Planner", "Layers", "Planning"), rows)
    base = report["baseline"]["per_token"]["mean"]
    for planner in ("petals", "sun"):
        print(f"{planner}: {100 * (1 - report[planner]['per_token']['mean'] / base):.0f}% less time per token than baseline")
    return report


def network(args):
    """The Petals paper's three networks, with each way of compressing hidden states."""
    rows, report, prompt = [], {}, " ".join(f"t{3 + i % 60}" for i in range(200))
    speed = dict(delay=0.0)
    links = SlowLinks(lambda a, b: speed["delay"], megabits=1000)
    with LocalSwarm({"a": (0, 2), "b": (2, 4)}, hidden=1024, links=links) as swarm:
        plan = swarm.plan(("a", 0, 2), ("b", 2, 4))
        for name, rtt, megabits in (("1 Gbit/s, 5 ms", .005, 1000), ("100 Mbit/s, 5 ms", .005, 100),
                                    ("100 Mbit/s, 100 ms", .1, 100)):
            speed["delay"], links.rate = rtt / 2, megabits * 125_000
            for transfer in ("none", "float16", "8bit"):
                values, _ = repeat(swarm, plan, args.repeats, tokens=args.tokens, prompt=prompt, transfer=transfer)
                rows.append(((name, transfer), values))
                report[f"{name} / {transfer}"] = values
    show("Networks (200-token prompt)", ("Network", "Compression"), rows)
    return report


def users(args):
    """Several people at once: everyone on one route, or shared over two copies."""
    rows, report = [], {}
    links = SlowLinks(lambda a, b: .01)
    hosts = {"a": (0, 2), "b": (2, 4), "a2": (0, 2), "b2": (2, 4)}
    with LocalSwarm(hosts, hidden=1024, links=links) as swarm:
        routes = [swarm.plan(("a", 0, 2), ("b", 2, 4)), swarm.plan(("a2", 0, 2), ("b2", 2, 4))]
        for count in args.users:
            for name, choices in (("one route", routes[:1]), ("two routes", routes)):
                if count == 1 and len(choices) > 1:
                    continue
                jobs = [swarm.launch(choices[i % len(choices)], tokens=args.tokens, job_id=f"{i + 1:032x}")
                        for i in range(count)]
                runs = [timings(swarm.result(*job)) for job in jobs]
                values = {k: spread([r[k] for r in runs]) for k in runs[0]}
                rows.append(((count, name), values))
                report[f"{count} / {name}"] = values
    show("Users at the same time (every user's client runs here too and shares the CPU)", ("Users", "Routes"), rows)
    return report


def recovery(args):
    """Seconds without a new token after a provider is killed; a loaded copy exists."""
    report = {"failed stage only": [], "restart from generated tokens": []}
    links = SlowLinks(lambda a, b: .01)
    hosts = {"a": (0, 2), "b": (2, 4)} | {f"copy{i}": (2, 4) for i in range(2 * args.repeats)}
    with LocalSwarm(hosts, hidden=256, links=links) as swarm:
        def count():
            return swarm.progress().get("generated_tokens") or 0

        def until(check, what):
            end = time.monotonic() + 60
            while not check():
                if time.monotonic() > end:
                    raise RuntimeError(what)
                time.sleep(.005)
        victim, plain = "b", None
        for i in range(2 * args.repeats):
            method = list(report)[i % 2]
            plan = swarm.plan(("a", 0, 2), (victim, 2, 4))
            if plain is None:
                plain = swarm.generate(plan, tokens=args.tokens)["result"]
            spare = f"copy{i}"
            proc, path = swarm.launch(plan, tokens=args.tokens)
            until(lambda: count() >= 8, "generation never started")
            dead = swarm.peers[victim]
            swarm.kill(victim)
            lost = time.monotonic()
            # The coordinator notices a closed connection within its 2 s poll.
            time.sleep(1)
            if i % 2 == 0:
                known = count()
                note = path.with_name(f"{JOB}.replacement.json")
                note.with_suffix(".tmp").write_text(json.dumps({dead: dict(node_id=spare, peer_id=swarm.peers[spare])}))
                note.with_suffix(".tmp").replace(note)
            else:
                tokens = swarm.progress()["generated_token_ids"]
                known = len(tokens)
                proc.kill()
                proc.wait()
                proc, path = swarm.launch(swarm.plan(("a", 0, 2), (spare, 2, 4)), tokens=args.tokens,
                                          resume_from_token_ids=tokens)
            until(lambda: count() > known, "generation did not continue")
            report[method].append(time.monotonic() - lost)
            result = swarm.result(proc, path)
            if result.get("result") != plain:
                raise RuntimeError(f"{method}: text changed or run failed: {result.get('error')}")
            victim = spare
    print(f"\nRecovery\n({LABEL}; the text was the same every time)\n\n| Method | Seconds until the next token |\n|---|---|")
    for method, seconds in report.items():
        s = spread(seconds)
        print(f"| {method} | {s['mean']:.2f} ± {s['std']:.2f} ({s['runs']} runs) |")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("experiment", choices=["planners", "network", "users", "recovery"])
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--tokens", type=int, default=32)
    parser.add_argument("--users", type=int, nargs="+", default=[1, 2, 4])
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = dict(experiment=args.experiment, measurement_kind=LABEL, results=globals()[args.experiment](args))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
