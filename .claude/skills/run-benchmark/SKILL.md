---
name: run-benchmark
description: Run the standard planner benchmark on live providers and collect its results - Track A on CPUs, Track B on GPUs, 1 warm-up and 5 repeats. Use when asked to benchmark, compare planners, or produce measurements for the paper.
---

Needs a running coordinator with connected providers. Runs use the providers for several minutes.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\run_benchmark.ps1 -Track A -Network "AWS, no limit"
```

- `-Url` for another coordinator, `-Model`, `-Repeats`, `-Tokens`, `-PingHosts` and `-Iperf3Hosts` (needs `iperf3 -s` on the other side).
- CPU, RAM, GPU and network over time: run `tools/ct-monitor.sh > <device>.csv` on each Linux machine during the benchmark and add the files to the result folder.

Results are in `runtime/benchmarks/<time>-track-<A|B>/`: `summary.txt` (tables), `all-runs.csv`, `route_proof.json`, `runs.jsonl` and the network measurements.

Report only measured numbers. `PROBLEM` lines mean that runs failed, used the wrong kind of device, or took another route than planned; say so next to the numbers, and do not drop those runs silently. The planners alternate so that a slow network hits all of them alike; do not run them one after another instead. `-Network` is only a label. Limits are set on the providers with `tc`, see `docs/comparing Benchmark.md`.
