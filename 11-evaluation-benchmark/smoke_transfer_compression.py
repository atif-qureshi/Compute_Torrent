"""Real Petals servers: bytes on the wire and output for each transfer format.

Every provider runs one codec; "old" is a provider app without compression, and
"bf16" checks a CPU provider with bfloat16 weights. About 40 seconds on a CPU.
"""
from local_swarm import LocalSwarm

CASES = {"none": {}, "float16": {"transfer": "float16"}, "8bit": {"transfer": "8bit"},
         "bf16": {"transfer": "8bit", "weights": "bfloat16"}}

PROMPT = " ".join(f"t{3 + i % 60}" for i in range(80))  # The prompt is where compression pays.

if __name__ == "__main__":
    with LocalSwarm({n: (0, 4) for n in CASES}, hidden=1024, server_options=CASES) as swarm:
        runs = {}
        for name, mode in (("none", "none"), ("float16", "float16"), ("8bit", "8bit"), ("bf16", "8bit"), ("none", "8bit")):
            outcome = swarm.generate(swarm.plan((name, 0, 4)), transfer=mode, tokens=4, prompt=PROMPT)
            assert outcome["status"] == "completed", outcome["log"][-3000:]
            m = outcome["metrics"]
            label = name if (name, mode) != ("none", "8bit") else "old provider, new coordinator"
            runs[label] = m["activation_bytes_sent"], m["activation_bytes_received"]
            print("OK", label, "sent/received", runs[label], "of", m["activation_bytes_as_float32"] // 2,
                  "|", outcome["result"], flush=True)
            assert m["transfer_compression"] == mode, outcome["log"][-2000:]
        full = runs["none"][0]
        for name, factor in (("float16", 2), ("8bit", 3), ("bf16", 3)):
            for size in runs[name]:
                assert full / size > factor * 0.99, runs
        assert runs["old provider, new coordinator"][1] == runs["none"][1]
    print("PASS")
