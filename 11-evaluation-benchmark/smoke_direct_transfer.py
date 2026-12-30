"""Providers passing outputs straight to each other, on real local Petals servers.

Distances are emulated (slow_link.py): the providers are close to each other and
far from the coordinator, the case where this should help. Checks the text is
the same and reports tokens per second both ways.
"""
import json
import statistics
import sys

from local_swarm import LocalSwarm
from slow_link import SlowLinks

FAR, NEAR = .040, .002  # One-way seconds.


def main():
    links = SlowLinks(lambda a, b: FAR if "client" in (a, b) else NEAR)
    with LocalSwarm({"a": (0, 1), "b": (1, 2), "c": (2, 4)}, links=links) as swarm:
        plan = swarm.plan(("a", 0, 1), ("b", 1, 2), ("c", 2, 4))
        runs = {name: swarm.generate(plan, tokens=33, **extra) for name, extra in dict(
            through_coordinator={}, direct=dict(direct_transfer=True)).items()}
        relayed = [{**stage, "transport": "wss"} for stage in plan]
        runs["direct_behind_relay"] = swarm.generate(relayed, tokens=33, direct_transfer=True)
    for name, run in runs.items():
        if run["status"] != "completed":
            print("FAIL", name, run.get("error"), run["log"][-3000:])
            return 1
        rows = run["metrics"]["stage_rpc_timings"]
        steps = {p: round(1000 * statistics.median(r["seconds"] for r in rows if r["phase"] == p), 1)
                 for p in ("decode", "decode_direct") if any(r["phase"] == p for r in rows)}
        print(name, json.dumps(dict(tokens_per_second=run["metrics"]["throughput_tokens_per_sec"], stage_ms=steps,
                                    direct_calls=run["metrics"]["direct_transfer_calls"])))
    good = (len({r["result"] for r in runs.values()}) == 1 and ("a", "b") in links.seen and ("b", "c") in links.seen
            and runs["direct"]["metrics"]["direct_transfer_calls"] == 48
            and runs["direct_behind_relay"]["metrics"]["direct_transfer_calls"] == 0
            and runs["direct"]["metrics"]["throughput_tokens_per_sec"]
            > 1.2 * runs["through_coordinator"]["metrics"]["throughput_tokens_per_sec"])
    print("PASS" if good else "FAIL", "links used:", sorted(links.seen))
    return not good


if __name__ == "__main__":
    sys.exit(main())
