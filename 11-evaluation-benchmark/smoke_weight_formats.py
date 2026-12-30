"""Real Petals servers with smaller weights: size, speed probe and output.

On a CPU this compares float32 with bfloat16. With a CUDA GPU, set CT_DEVICE=cuda
to add float16, int8 and nf4, which need bitsandbytes and a GPU.
"""
import os
import sys

from local_swarm import LocalSwarm, RUNTIME

DEVICE = os.getenv("CT_DEVICE", "cpu")
FORMATS = ["float32", "bfloat16"] + (["float16", "int8", "nf4"] if DEVICE == "cuda" else [])

if __name__ == "__main__":
    sys.path.insert(0, str(RUNTIME))
    from capacity_probe import measure
    with LocalSwarm({f: (0, 4) for f in FORMATS}, device=DEVICE,
                    server_options={f: dict(weights=f) for f in FORMATS}) as swarm:
        sizes = {}
        for name in FORMATS:
            record = measure(dict(spec=dict(model_id=str(swarm.model), revision="main", weights=name),
                                  device=DEVICE, cpu_limit=1, memory_gb=2))
            sizes[name] = record["block_bytes"], record["cache_bytes_per_block"]
            outcome = swarm.generate(swarm.plan((name, 0, 4)))
            assert outcome["status"] == "completed", outcome["log"][-3000:]
            loaded = [line for line in swarm.procs[name].lines if "Model weights are loaded in" in line]
            print("OK", name, "block/cache bytes", sizes[name], "|", loaded[0].strip()[-30:], "|", outcome["result"], flush=True)
        assert sizes["bfloat16"][0] * 2 - sizes["float32"][0] in (-1, 0, 1), sizes
    print("PASS on", DEVICE)
