"""Kill the provider of one stage mid-answer, on real local Petals servers.

Checks that only that stage is replayed, on the replacement, and that the text
is the same as without the failure. The replacement is announced through the
gateway's file, as the coordinator does. Times are for a tiny model on one
computer: they show the mechanism, not real recovery times.
"""
import json
import os
import signal
import sys
import time

from local_swarm import JOB, LocalSwarm

TOKENS = 40


def wait_tokens(swarm, proc, count, seconds=90):
    end = time.monotonic() + seconds
    while time.monotonic() < end and proc.poll() is None:
        if swarm.progress().get("generated_tokens", 0) >= count:
            return
        time.sleep(.01)
    raise RuntimeError(f"never reached {count} tokens: {swarm.progress()}")


def replace(swarm, old_peer, name):
    path = swarm.root / f"{JOB}.replacement.json"
    path.with_suffix(".tmp").write_text(json.dumps({old_peer: dict(node_id=name, peer_id=swarm.peers[name])}))
    path.with_suffix(".tmp").replace(path)


def share(swarm, old_peer, *parts):
    """Several providers take over, each for its own layers."""
    path = swarm.root / f"{JOB}.replacement.json"
    known = json.loads(path.read_text()) if path.exists() else {}
    known[old_peer] = [dict(node_id=n, peer_id=swarm.peers[n], start=a, end=b) for n, a, b in parts]
    path.with_suffix(".tmp").write_text(json.dumps(known))
    path.with_suffix(".tmp").replace(path)


def shared():
    """Algorithm 3 of the Petals paper: two providers replace one, then one of them dies as well."""
    hosts = {"a": (0, 2), "b": (2, 4), "left": (2, 3), "right": (3, 4), "right2": (3, 4)}
    with LocalSwarm(hosts, hidden=256) as swarm:
        plan = swarm.plan(("a", 0, 2), ("b", 2, 4))
        whole = swarm.generate(plan, tokens=TOKENS, direct_transfer=True)
        assert whole["status"] == "completed", whole
        proc, path = swarm.launch(plan, tokens=TOKENS, direct_transfer=True)
        wait_tokens(swarm, proc, 5)
        swarm.kill("b")
        share(swarm, swarm.peers["b"], ("left", 2, 3), ("right", 3, 4))
        wait_tokens(swarm, proc, 15)
        swarm.kill("right")
        share(swarm, swarm.peers["right"], ("right2", 3, 4))
        outcome = swarm.result(proc, path)
        metrics = outcome.get("metrics") or {}
        events = metrics.get("stage_recoveries") or []
        good = (outcome["status"] == "completed" and outcome["result"] == whole["result"]
                and [(e["stage_index"], e["from_node"], e["to_node"]) for e in events]
                == [(1, "b", "left"), (2, "b", "right"), (2, "right", "right2")]
                and metrics["route_proof"]["all_stages_matched"] and metrics["route_proof"]["actual_stage_count"] == 3)
        print(("PASS " if good else "FAIL ") + "two providers replace one", json.dumps(events))
        if not good:
            print(outcome.get("error"), outcome.get("log", "")[-3000:])
        return not good


def main():
    if sys.argv[1:] == ["shared"]:
        return shared()
    hosts = {"a": (0, 2), "b": (2, 4), "spare": (2, 4), "spare2": (2, 4)}
    failures = []
    with LocalSwarm(hosts, hidden=256) as swarm:
        plan = swarm.plan(("a", 0, 2), ("b", 2, 4))
        whole = swarm.generate(plan, tokens=TOKENS, direct_transfer=True)
        assert whole["status"] == "completed", whole

        def check(title, outcome, moved_to):
            metrics = outcome.get("metrics") or {}
            events = metrics.get("stage_recoveries") or []
            good = (outcome["status"] == "completed" and outcome["result"] == whole["result"]
                    and [e["stage_index"] for e in events] == [1] and events[0]["to_node"] == moved_to
                    and metrics["route_proof"]["all_stages_matched"])
            recovery_rows = {t["node_id"] for t in metrics.get("stage_rpc_timings", []) if t["phase"] == "recovery"}
            good = good and recovery_rows == {moved_to}
            print(("PASS " if good else "FAIL ") + title, json.dumps(events))
            if not good:
                failures.append(title)
                print(outcome.get("error"), outcome.get("log", "")[-3000:])

        # 1. The provider dies; a loaded copy takes over.
        proc, path = swarm.launch(plan, tokens=TOKENS, direct_transfer=True)
        wait_tokens(swarm, proc, 5)
        dead = swarm.peers["b"]
        swarm.kill("b")
        time.sleep(1)
        replace(swarm, dead, "spare")
        check("provider killed", swarm.result(proc, path), "spare")

        # 2. The provider goes silent (no reset arrives): do not wait for a timeout.
        plan = swarm.plan(("a", 0, 2), ("spare", 2, 4))
        proc, path = swarm.launch(plan, tokens=TOKENS, direct_transfer=True)
        wait_tokens(swarm, proc, 5)
        os.killpg(swarm.procs["spare"].pid, signal.SIGSTOP)
        time.sleep(1)
        replace(swarm, swarm.peers["spare"], "spare2")
        check("provider silent", swarm.result(proc, path), "spare2")
    return bool(failures)


if __name__ == "__main__":
    sys.exit(main())
