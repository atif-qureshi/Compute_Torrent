# 11 — Evaluation and Benchmark

## Purpose
Produce the evidence for the research questions: single node vs P2P with 1, 2, 4, or N nodes, plus verification and incentive effects.

## Research questions mapped to experiments
| RQ | Experiments |
|---|---|
| RQ1 verification and incentives | E4 detection of cheaters, E5 credit behavior |
| RQ2 versioning and performance | E1 speedup, E2 overhead, E3 churn, E6 version consistency |

## Experiments
| ID | Name | What changes | Measured |
|---|---|---|---|
| E1 | Scaling | node count 1, 2, 4, N | completion time, speedup, efficiency |
| E2 | Overhead | payload size, network delay/bandwidth limits | communication overhead, transfer time |
| E3 | Churn | workers killed at random times | recovery time, success rate, extra work |
| E4 | Cheating | fraction of cheating workers, collusion | detection rate, false positives, VSR |
| E5 | Incentives | honest vs cheating workers | credit and trust trajectories |
| E6 | Versioning | mixed worker versions | forced re-downloads, consistency |
| E7 | Verification cost | sampling rates of L2/L3 | V_i share of total time |

## Formulas (from the proposal)
- T_P2P = max over i of (P_i + D_i + V_i)
- Speedup S = T_single / T_P2P
- Parallel efficiency E = S / N
- VSR = results passing canary / returned results x 100
- RSR = successfully reassembled tasks / completed tasks x 100
- Communication overhead = extra time or bytes due to P2P transfer

## Method
1. Fix controlled variables: model, dataset, hardware settings, decoding.
2. Single-node baseline measured first, same workload, same machine type.
3. Each configuration repeated several times (at least 5; more if variance is high).
4. Report mean, standard deviation, confidence interval; use a suitable statistical test for baseline vs P2P comparison.
5. Simulated network conditions (latency, bandwidth limits) with a controlled tool or the simulator.
6. Save raw data (CSV) plus environment description (hardware, versions).

## Harness (components)
| Component | Job |
|---|---|
| Workload generator | prepares prompt sets by size and sequence length |
| Runner | executes a configuration N times, collects timing from DB metrics |
| Fault injector | kills/slows workers, adds delay, simulates cheaters (shared with 12) |
| Analyzer | tables, charts, statistics |
| Reporter | exports result tables for the thesis |

## Inputs / Outputs
| In | Out |
|---|---|
| orchestrator metrics (chunk_metrics, task_metrics) | raw CSV, summary tables, charts |
| experiment configuration files | reproducible runs |

## Dependencies
- Needs: 02, 04, 08, 03 metrics; uses 06, 09, 10 for E4-E7.
- Tech: Python, pandas-style analysis, plotting library, statistics package.

## Deliverable: Controlled Single-Node vs Multi-Node P2P benchmark dataset (as promised in the proposal).

## Build steps
1. Metrics capture checked on tiny runs.
2. Runner + baseline run.
3. E1 and E2, then E3.
4. E4 to E7.
5. Charts and tables for report.

## Acceptance checks
- Any experiment can be re-run from a config file and gives similar results.
- Raw data includes P_i, D_i, V_i per chunk.
- Honest limitations (small scale, CPU-first) written beside the results.

## Out of scope
Large-scale live-network tests, long-running soak tests.

## Scripts for the paper comparisons
Three kinds of numbers exist. Never mix them in one table, and put only the first kind in the thesis result rows.

| Script | Kind of number |
|---|---|
| `run_live_experiments.py` | **Measured** on the real coordinator and providers |
| `local_experiments.py` | Measured on real Petals servers, but all on one computer with a tiny random model and emulated distances. Shows that a method works and in which direction it moves, not how fast ComputeTorrent is |
| `simulate_planners.py` | **Simulation** of the setup in Sun et al. (BLOOM-176B on A100s). No model runs |

Run on the coordinator, from the repository folder:

```bash
# T3: baseline, original Petals and Sun in turns; mean and standard deviation
python 11-evaluation-benchmark/run_live_experiments.py planners --network "AWS, no limit" --repeats 5
# T2: set the limit on every provider (docs/comparing Benchmark.md, 4.3), then
python 11-evaluation-benchmark/run_live_experiments.py planners --network "100 Mbit/s, 100 ms" --repeats 5
# T4: people asking at the same time (sharing needs COMPUTETORRENT_EXECUTION_MODE=persistent)
python 11-evaluation-benchmark/run_live_experiments.py users --users 1 2 4 8
# T5: the script says which provider to switch off
python 11-evaluation-benchmark/run_live_experiments.py recovery --tokens 128 --repeats 3
```

The local ones need the pinned Petals runtime:

```bash
python 11-evaluation-benchmark/local_experiments.py planners   # or network, users, recovery
python 11-evaluation-benchmark/simulate_planners.py --fixed-delay none
```

`simulate_planners.py --fixed-delay paper` adds the constants in the simulator that Sun et al. published: 250 s of
start-up for each Petals request but 60 s for each of theirs. Those constants cause a large part of the first-token gain
there, so report the comparison without them as well.
