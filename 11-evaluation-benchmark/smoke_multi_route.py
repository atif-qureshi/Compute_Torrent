"""Real Petals check: requests keep to their own route when copies of layers exist.

Three real servers host overlapping blocks. Four different routes, including
ones that use only part of a server's range, must each reach exactly the planned
servers and give the same text. Takes about 30 seconds on a CPU.
"""
from local_swarm import LocalSwarm

ROUTES = ([("c", 0, 4)], [("a", 0, 3), ("b", 3, 4)], [("a", 0, 1), ("b", 1, 4)], [("c", 0, 2), ("b", 2, 4)])

if __name__ == "__main__":
    with LocalSwarm(dict(a=(0, 3), b=(1, 4), c=(0, 4))) as swarm:
        texts = set()
        for route in ROUTES:
            outcome = swarm.generate(swarm.plan(*route))
            assert outcome["status"] == "completed", outcome["log"][-3000:]
            assert outcome["route_proof"]["all_stages_matched"], outcome["route_proof"]
            texts.add(outcome["result"])
            print("OK", route, outcome["result"], flush=True)
        assert len(texts) == 1, texts
    print("PASS: 4 routes, same text, every stage on its planned server")
