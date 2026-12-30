"""SIMULATION: Sun's plan, Petals' original plan and our baseline under load.

Nothing here runs a model. Servers, model and delays are the ones Sun et al.
use for their BLOOM-176B clustered scenario (Table 2), taken from their
published simulator (github.com/TingyangSunJeff/LLM_inference_simulator, MIT);
placement and routing are this project's own planner code. Never copy these
numbers into a table of measured runs.

Their simulator also adds a fixed start-up time to every request: 250 s for
Petals but 60 s for the proposed method. `--fixed-delay paper` keeps that, which
is needed to reproduce their tables; `none` (default) leaves it out, so that
only the planners differ.
"""
import argparse
import json
import math
from pathlib import Path
import random
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orchestrator" / "app"))
import petals_placement as petals
from distributed import baseline_placement
from sun_optimizer import Infeasible, Placement, Server, Session, cache_wait, cg_block_placement, shortest_route

LAYERS, MODEL_WIDTH, INPUT = 70, 14336, 20
BLOCK = round(2466437120 * 4.25 / 8 * 1.01)
PETALS_CACHE = 2 * MODEL_WIDTH * 4096 * 2       # What Petals sets aside per block.
KINDS = dict(  # memory, seconds per block (decode, prefill), forward and network requests/s
    A100=(86.13e9, 3.2197e-3, (.0743 * INPUT + 32.99) / 1e3, 20829.4, 3020.4),
    MIG=(9.1e9, 16.2488e-3, (.1041 * INPUT + 206.35) / 1e3, 2757.7, 3138.1))
CLUSTERS = {"cluster0": dict(A100=.1, MIG=.1), "cluster1": dict(A100=.005, MIG=.1), "cluster2": dict(A100=.1, MIG=.005)}
SESSION_START, DECODE_EXTRA, PREFILL_EXTRA = .070, .100, (.7049 * INPUT + 67) / 1e3
FIXED = dict(petals=250.0, baseline=250.0, sun=60.0)
# Their simulated results for the same scenario (Tables 4, 7 and 8, in parentheses).
PAPER = {("cluster0", .1, 128): dict(petals=(4.74, 427.72, 1.41), sun=(.92, 60.91, .45)),
         ("cluster0", .1, 64): dict(petals=(5.33, 252.61, 1.40), sun=(1.59, 73.51, .45)),
         ("cluster1", .1, 128): dict(petals=(4.58, 424.94, 1.27), sun=(.83, 72.06, .26)),
         ("cluster2", .1, 128): dict(petals=(4.07, 404.42, .91), sun=(.92, 60.91, .45))}


def retry_wait(seconds):
    """Petals retries after 1, 2, 4, ... 60 s, so a request starts a little late."""
    total, step = 0.0, 1.0
    while total < seconds:
        total, step = total + step, min(60.0, step * 2)
    return total


def scenario(client, output, rng):
    kinds = {f"a100-{i}": "A100" for i in range(2)} | {f"mig-{i}": "MIG" for i in range(7)}
    order = list(kinds)
    rng.shuffle(order)
    cache, servers = 2 * MODEL_WIDTH * (INPUT + output) * 2, {}
    for name in order:
        memory, decode, prefill, _, _ = KINDS[kinds[name]]
        rtt = CLUSTERS[client][kinds[name]]
        servers[name] = Server(name, int(memory), BLOCK, cache, decode, {"c": rtt + DECODE_EXTRA}, None,
                               prefill_seconds=prefill, prefill_latency={"c": rtt + PREFILL_EXTRA})
    return kinds, servers


def plan_sun(client, kinds, servers, rate, output):
    # |R| as in section 4.1: arrivals during one session, plus one deviation.
    alone = cg_block_placement(list(servers.values()), LAYERS, 1, ["c"])
    quick = shortest_route(list(servers.values()), alone, LAYERS, "c", output, include_prefill=True)
    mean = rate * (SESSION_START + output * quick.per_token_seconds)
    room = sum(s.memory_bytes for s in servers.values()) - BLOCK * (LAYERS + len(servers))
    bound = math.floor(room / (next(iter(servers.values())).cache_bytes * (LAYERS + len(servers))))
    target = max(1, min(round(mean + math.sqrt(mean)), bound))
    while True:
        try:
            placement = cg_block_placement(list(servers.values()), LAYERS, target, ["c"])
            break
        except Infeasible:
            target -= 1

    def choose(sessions, now):
        path = shortest_route(list(servers.values()), placement, LAYERS, "c", output, sessions=sessions, now=now,
                              waiting=True, include_prefill=True)
        return [(s.node_id, s.start, s.end) for s in path.stages]
    return placement, choose, dict(target_requests=target)


def plan_petals(client, kinds, servers, rate, output):
    reserve = 2 * 2**30
    hosts = []
    for name, server in servers.items():
        width = min(LAYERS, int((server.memory_bytes - reserve) // (BLOCK + PETALS_CACHE)))
        forward, network = KINDS[kinds[name]][3:]
        hosts.append((name, width, min(forward / ((1 + width) / 2), network)))
    spans = petals.place(LAYERS, hosts)
    placement = [Placement(n, a, b, 0, 0) for n, (a, b) in spans.items()]
    rtt = {n: CLUSTERS[client][kinds[n]] for n in servers}
    held = {p.node_id: p for p in placement}

    def choose(sessions, now):
        def free(name, blocks):
            slots = (held[name].end - held[name].start) * PETALS_CACHE // servers[name].cache_bytes
            used = sum(s.blocks for s in sessions.get(name, ()) if s.finish_at > now)
            return slots - used >= held[name].end - held[name].start
        return petals.route(LAYERS, spans, {n: s.decode_seconds for n, s in servers.items()}, rtt, free,
                            lambda a, b: .005 if kinds[a] == kinds[b] else .1)
    return placement, choose, {}


def plan_baseline(client, kinds, servers, rate, output):
    """This project's planner from before Sun: one split, weighted by speed."""
    now, peers = time.time(), {}
    spec = dict(model_id="simulated", revision="a" * 40, layers=LAYERS, hidden_size=MODEL_WIDTH, min_peers=1, max_peers=8)
    for name, s in servers.items():
        peers[name] = dict(state="idle", profile=dict(petals_enabled=True, docker_ok=True, petals_protocol_version=1,
            petals_network_revision=2, petals_capacity_protocol=2, free_ram_gb=s.memory_bytes / 2**30,
            memory_limit_gb=s.memory_bytes / 2**30, disk_free_gb=999, gpu_free_mib=0, petals_capacity=dict(
                model_id=spec["model_id"], revision=spec["revision"], device="cpu", dtype="float32", quant_type="none",
                block_bytes=s.block_bytes, cache_bytes_per_block=s.cache_bytes, available_bytes=s.memory_bytes,
                reserve_bytes=0, capacity_layers=s.capacity(LAYERS, 1), inference_rps=1 / s.decode_seconds,
                measured_at=now, source="petals-native-v1", architecture_layers=LAYERS,
                architecture_hidden_size=MODEL_WIDTH, attention_heads=112, kv_groups=1, kv_heads=112, head_dim=128)))
    plan = baseline_placement(spec, peers)
    chain = [(p["node_id"], p["start"], p["end"]) for p in plan]
    return [Placement(n, a, b, 0, 0) for n, a, b in chain], lambda sessions, now: chain, {}


PLANNERS = dict(petals=plan_petals, baseline=plan_baseline, sun=plan_sun)


def simulate(planner, client, rate, output, requests, seed, fixed):
    rng = random.Random(seed)
    kinds, servers = scenario(client, output, rng)
    started = time.perf_counter()
    placement, choose, note = PLANNERS[planner](client, kinds, servers, rate, output)
    planning = time.perf_counter() - started
    held, active, now, rows, routing = {p.node_id: p for p in placement}, {}, 0.0, [], 0.0
    memory = dict(servers)
    if planner == "petals":  # Its cache is a fixed part of memory, whatever is left over.
        for name, p in held.items():
            width = p.end - p.start
            memory[name] = Server(name, width * (BLOCK + PETALS_CACHE), BLOCK, servers[name].cache_bytes, 1, {"c": 0})
    for number in range(requests):
        now += rng.expovariate(rate) if number else 0
        active = {n: [s for s in v if s.finish_at > now] for n, v in active.items()}
        clock = time.perf_counter()
        chain = choose(active, now)
        routing += time.perf_counter() - clock
        wait = max(cache_wait(memory[n], held[n], b - a, active.get(n, ()), now) for n, a, b in chain)
        first = sum(servers[n].prefill_latency["c"] + (b - a) * servers[n].prefill_seconds for n, a, b in chain)
        each = sum(servers[n].latency["c"] + (b - a) * servers[n].decode_seconds for n, a, b in chain)
        start = retry_wait(wait) + SESSION_START + (FIXED[planner] if fixed else 0)
        total = start + first + (output - 1) * each
        for n, a, b in chain:
            active.setdefault(n, []).append(Session(str(number), b - a, now + total))
        rows.append((total / output, start + first, each, retry_wait(wait)))
    average = [statistics.mean(column) for column in zip(*rows)]
    return dict(per_token=average[0], first_token=average[1], remaining_token=average[2], waiting=average[3],
                planner_seconds=planning + routing / requests,
                blocks={k: next((p.end - p.start for p in placement if kinds[p.node_id] == k), 0) for k in KINDS}, **note)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--clients", nargs="+", choices=CLUSTERS, default=list(CLUSTERS))
    parser.add_argument("--rates", type=float, nargs="+", default=[.1, .5])
    parser.add_argument("--tokens", type=int, nargs="+", default=[64, 128])
    parser.add_argument("--requests", type=int, default=100)
    parser.add_argument("--runs", type=int, default=20)
    parser.add_argument("--fixed-delay", choices=["none", "paper"], default="none")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    results = []
    print("SIMULATED, not measured. Seconds, mean (std) over", args.runs, "runs; fixed start-up delay:", args.fixed_delay)
    print("| Client | req/s | Tokens | Planner | Per token | First token | Remaining token | Waiting | Planning | Paper's simulator |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for client in args.clients:
        for rate in args.rates:
            for output in args.tokens:
                for planner in PLANNERS:
                    runs = [simulate(planner, client, rate, output, args.requests, seed, args.fixed_delay == "paper")
                            for seed in range(args.runs)]
                    mean = {k: statistics.mean(r[k] for r in runs) for k in
                            ("per_token", "first_token", "remaining_token", "waiting", "planner_seconds")}
                    std = statistics.pstdev(r["per_token"] for r in runs)
                    paper = PAPER.get((client, rate, output), {}).get(planner) if args.fixed_delay == "paper" else None
                    print(f"| {client} | {rate} | {output} | {planner} | {mean['per_token']:.2f} ({std:.2f}) | "
                          f"{mean['first_token']:.1f} | {mean['remaining_token']:.2f} | {mean['waiting']:.1f} | "
                          f"{mean['planner_seconds']:.4f} | {' / '.join(map(str, paper)) if paper else ''} |", flush=True)
                    results.append(dict(measurement_kind="simulation", client=client, rate=rate, tokens=output, planner=planner,
                                        fixed_delay=args.fixed_delay, runs=runs, mean=mean, std_per_token=std))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(results, indent=1))


if __name__ == "__main__":
    main()
