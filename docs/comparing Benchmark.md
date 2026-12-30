# ComputeTorrent — Research Papers Benchmark Extraction & Project Testing Comparison Guide

> **Data Integrity Notice:** Sections 1, 2, and 3 below are extracted **strictly and exclusively** from the three source research papers provided (no external data added), organized **paper-by-paper without overlapping data**. Section 4 maps those exact evaluation methodologies, metrics, and table structures into a complete **Testing & Comparison Blueprint** for **ComputeTorrent**.

---

## Table of Contents

1. [Paper 1: PETALS — ACL 2023 (System Demonstrations)](#1-paper-1-petals--acl-2023-system-demonstrations)
2. [Paper 2: PETALS — NeurIPS 2023 (Full Research Paper)](#2-paper-2-petals--neurips-2023-full-research-paper)
3. [Paper 3: Sun et al. — Dec 2025 (Resource Allocation / BPRR)](#3-paper-3-sun-et-al--dec-2025-resource-allocation--bprr)
4. [ComputeTorrent Recommended Testing & Comparison Blueprint](#4-computetorrent-recommended-testing--comparison-blueprint)

---

## 1. Paper 1: PETALS — ACL 2023 (System Demonstrations)

### 1.1 Paper Metadata
- **Title:** *PETALS: Collaborative Inference and Fine-tuning of Large Models*
- **Authors:** Alexander Borzunov, Dmitry Baranchuk, Tim Dettmers, Max Ryabinin, Younes Belkada, Artem Chumachenko, Pavel Samygin, Colin Raffel
- **Affiliations:** HSE University, Yandex, University of Washington, Hugging Face, ENS Paris-Saclay, Yandex School of Data Analysis
- **Venue:** Proceedings of the 61st Annual Meeting of the Association for Computational Linguistics (ACL 2023), Volume 3: System Demonstrations, pp. 558–568, July 10–12, 2023

### 1.2 What They Built & Core Techniques
- **System Overview:** Decentralized platform for collaborative inference and parameter-efficient fine-tuning of 100B+ parameter LLMs over the Internet.
- **Client / Server Split (Sec. 2.1):**
  - **Clients** hold token embeddings locally (e.g., 3.6B embedding parameters for BLOOM-176B, requiring ≥12 GB RAM) and compute token lookup + `lm_head` next-token sampling.
  - **Servers** host consecutive Transformer blocks in GPU memory and maintain server-side attention KV caches for active sessions.
  - **Client-side cache** stores past inputs to each server so if a server disconnects, another server can take over via partial restart (Sec. 3.2).
- **Optimizations & Protocols (Sec. 3.1–3.2):**
  - **8-bit Weight Compression (`LLM.int8()`, Dettmers et al. 2022a):** Mixed matrix decomposition (~0.1% 16-bit outliers + 99.9% 8-bit regular values), halving memory footprint (reduces BLOOM-176B requirement from 44 to 22 servers with 8 GB GPUs).
  - **Communication Buffer Compression (Dettmers et al. 2022b; Ryabinin et al. 2023):** Dynamic blockwise quantization on hidden states before pipeline-parallel transfer, halving bandwidth requirements.
  - **Networking & Fault Tolerance:** Built on `hivemind` (Kademlia DHT) for block announcements and `libp2p` Circuit Relay for traversing NATs and firewalls.
  - **Dual Communication Pattern:** Intermediate servers send output activations both (a) directly to the next server (1 hop instead of 2) and (b) back to the client (for fault-tolerance cache).
  - **Server Load Balancing:** Servers join by selecting contiguous block intervals with the lowest total throughput (minimum of network & compute throughput), and periodically rebalance when peers join/leave.
  - **Client-Side Routing:** Clients ping nearby servers to measure latency and use beam search to find the fastest chain.
  - **Parameter-Efficient Fine-Tuning (Sec. 2.2–2.3):** Soft prompt tuning, adapters, LoRA, prefix tuning via PyTorch Autograd; servers run backprop without updating server-side weights; trained modules shared on Hugging Face Hub.
  - **Demo Web Application (Sec. 2.1):** `chat.petals.ml` — Flask backend (HTTP/WebSocket) + web frontend supporting BLOOM-176B and BLOOMZ-176B.

### 1.3 System Requirements Stated
- **Client (BLOOM-176B):** ≥12 GB RAM, ≥25 Mbit/s bidirectional bandwidth, any CPU running PyTorch for greedy inference (GPU may be needed for beam search).
- **Server:** ≥16 GB CPU RAM, ≥100 Mbit/s bandwidth, GPU with ≥8 GB VRAM.

### 1.4 Where & How They Tested (Experimental Setup — Sec. 3.1 & 3.3)
- **Models Evaluated:** BLOOM-176B (inference & throughput), OPT-175B (zero-shot quantization accuracy).
- **Client Node in Benchmarks:** 8 CPU cores, no GPU.
- **Network Emulation Tool:** Linux **`tc qdisc`** (Footnote 1, p. 563).
- **NAT/Firewall Traversal:** `libp2p` Circuit Relay protocol (Footnote 2, p. 563).
- **4 Hardware / Deployment Setups:**
  1. **8× A100 GPUs:** Quantization throughput overhead test (batch sizes 1, 8, 32; 20 tokens).
  2. **3 physical servers (1× A100 80 GB GPU each):** Optimistic low-communication scenario under 3 network configs (`1 Gbit/s, <5 ms`; `100 Mbit/s, <5 ms`; `100 Mbit/s, 100 ms`).
  3. **12 virtual servers:** Simulated weaker devices by partitioning each A100-80GB into **3 large + 1 small virtual servers** under the same 3 network configs.
  4. **14 real servers in Europe and North America:** Personal servers and university lab servers holding `2× RTX 3060`, `4× 2080Ti`, `2× 3090`, `2× A4000`, and `4× A5000` GPUs; Internet speeds `100–1000 Mbit/s`; 4 servers operating behind firewalls.
- **Workloads & Metrics:**
  - **Single-batch sequential inference (`steps/s`):** Sequence lengths `128` and `2048`.
  - **Parallel forward passes (`tokens/s`):** Batches of `128`-token sequences with batch sizes `1` and `64`.
  - **Multi-client concurrency test:** 12 virtual servers (`100 Mbit/s, 100 ms`) with **8 concurrent clients** → ≈20% slowdown per client vs. 1 client.
  - **Offloading Baseline (Upper Bound):** Theoretical maximum CPU RAM offloading via PCIe 4.0 x16 (`256 Gbit/s` for 1× A100; `128 Gbit/s` when 2 GPUs share a PCIe switch), assuming 8-bit weights (1 GB/B params → 5.5 s / 11 s per step) and zero offloading latency.

### 1.5 Exact Testing Result Tables (Paper 1)

#### Table 1 (p. 562): Zero-shot accuracy for OPT-175B and BLOOM-176B with 8-bit and 16-bit weights
| Model | Bits | HellaSwag | LAMBADA | WinoGrande | Avg |
| :--- | :---: | :---: | :---: | :---: | :---: |
| OPT-175B | 16 | 78.5 | 74.7 | 72.6 | 75.3 |
| OPT-175B | 8 | 78.5 | 74.6 | 71.7 | 74.9 |
| BLOOM | 16 | 73.0 | 67.2 | 70.1 | 70.1 |
| BLOOM | 8 | 72.8 | 68.1 | 70.1 | 70.3 |

#### Table 2 (p. 562): Generation throughput (tokens/s) for BLOOM-176B with 8-bit and 16-bit weights on 8× A100 GPUs
| Weights | Batch size 1 | Batch size 8 | Batch size 32 |
| :--- | :---: | :---: | :---: |
| 16-bit | 4.18 | 31.3 | 100.6 |
| 8-bit | 3.95 | 29.4 | 95.8 |

#### Table 3 (p. 563): Performance of sequential inference steps and parallel forward passes (BLOOM-176B)
| Setup | Network (Bandwidth, RTT) | Single-batch inference — Seq 128 (steps/s) | Single-batch inference — Seq 2048 (steps/s) | Parallel forward — BS 1 (tokens/s) | Parallel forward — BS 64 (tokens/s) |
| :--- | :--- | :---: | :---: | :---: | :---: |
| **PETALS on 3 physical servers (1× A100 each)** | 1 Gbit/s, < 5 ms | 1.71 | 1.54 | 70.0 | 253.6 |
| | 100 Mbit/s, < 5 ms | 1.66 | 1.49 | 56.4 | 182.0 |
| | 100 Mbit/s, 100 ms | 1.23 | 1.11 | 19.7 | 112.2 |
| **PETALS on 12 virtual servers** | 1 Gbit/s, < 5 ms | 1.24 | 1.06 | 37.9 | 180.0 |
| | 100 Mbit/s, < 5 ms | 1.24 | 1.05 | 25.6 | 66.6 |
| | 100 Mbit/s, 100 ms | 0.57 | 0.53 | 5.8 | 44.3 |
| **PETALS on 14 real servers (Europe & North America)** | Real world | 0.83 | 0.79 | 32.6 | 179.4 |
| **Offloading, max. speed on 1× A100** | 256 Gbit/s | 0.18 | 0.18 | 2.7 | 170.3 |
| | 128 Gbit/s | 0.09 | 0.09 | 2.4 | 152.8 |
| **Offloading, max. speed on 3× A100** | 256 Gbit/s | 0.09 | 0.09 | 5.1 | 325.1 |
| | 128 Gbit/s | 0.05 | 0.05 | 3.5 | 226.3 |

### 1.6 Key Findings & Limitations Noted (Paper 1)
- Single-batch sequential inference does not depend much on bandwidth or sequence length, but **degrades with higher latency (RTT)**.
- Parallel forward passes with large batches are affected by **both bandwidth and latency**.
- Offloading is ~1 order of magnitude slower than PETALS for single-batch inference.
- **Limitations (p. 564 & Appendix A):** Data privacy (unencrypted intermediate activations on first-layer servers; mitigated via `allowed_servers` or isolated swarms), security against faulty/malicious servers, and peer incentives.

---

## 2. Paper 2: PETALS — NeurIPS 2023 (Full Research Paper)

### 2.1 Paper Metadata
- **Title:** *Distributed Inference and Fine-tuning of Large Language Models Over The Internet*
- **Authors:** Alexander Borzunov, Max Ryabinin, Artem Chumachenko, Dmitry Baranchuk, Tim Dettmers, Younes Belkada, Pavel Samygin, Colin Raffel
- **Affiliations:** HSE University, Yandex, Neiro.ai, University of Washington, Hugging Face, Yandex School of Data Analysis
- **Venue:** 37th Conference on Neural Information Processing Systems (NeurIPS 2023), 20 pages

### 2.2 What They Built & Core Algorithms
- **Fault-Tolerant Distributed Autoregressive Generation (Sec. 3.2, Algorithms 1–3):**
  - **Algorithm 1:** Client-side sequence generation loop with dual caches (`server-side KV cache` + `client-side past input activation cache`). On `ServerFailed`, pops failed server and invokes replacement without restarting from scratch.
  - **Algorithm 2 (`rpc_inference`):** Server-side persistent stream maintaining per-layer KV cache.
  - **Algorithm 3 (`replace_failed_server`):** Bans failed server, selects replacement chain for missing layers, replays cached past inputs in $O(t)$ data (1 round) instead of $O(n \cdot t^2)$.
  - **Direct Stage-to-Stage Forwarding + Async Hash Verification:** Servers send output activations in parallel to both client and next server, verifying checksums asynchronously.
  - **Beam Search Support (Appendix C):** Server-side attention cache reordering via `torch.gather`.
- **Shortest Path Routing (Sec. 3.2):**
  - Edge weights = server compute time (from self-measured throughput × #blocks) + client-to-server ping latency.
  - Uses lifelong **D\* Lite** (Koenig & Likhachev, 2005) running in background for fast path adjustment on peer churn.
- **Automatic Load Balancing (Sec. 3.3 & Appendix D):**
  - Servers measure Internet throughput + GPU throughput (`min` of both = server throughput) and announce blocks to Kademlia DHT.
  - **Initial block assignment (Eq. 1):** Greedy contiguous interval minimizing sorted block throughputs lexicographically (`arg min sorted([t_i, ..., t_{i+K-1}])`), achieving 90–100% of exponential optimal.
  - **Periodic rebalancing:** Commits block switch only if eventual swarm throughput improves by at least **`p = 20%`** (prevents oscillations and excessive KV-cache resets).
- **Compression & Precision (Sec. 3.5):**
  - **Llama 2 (70B):** 4-bit NormalFloat (`NF4`, Dettmers et al. 2023).
  - **BLOOM (176B):** 8-bit mixed matrix decomposition (`LLM.int8()`, Dettmers et al. 2022a).
  - **Activations:** Dynamic blockwise quantization (Dettmers et al. 2022b).
  - **Fine-tuning:** Gradient checkpointing + half precision.

### 2.3 Where & How They Tested (Experimental Setup — Sec. 4 & Appendices E, F, G)

#### Experiment Set A — Inference with Unreliable Servers (Sec. 4.1 & Appendix F)
- **Model:** **BLOOM-7.1B** (30 blocks, hidden size 4096), single precision (FP32), disregarding embeddings/logits.
- **Hardware:** 1 physical machine with **4× GeForce 1080 Ti GPUs**, dual Xeon Gold 6148 CPU, 12× 64 GB DDR4 LRDIMM, 16 dedicated PCIe Gen 3 lanes/GPU (dual root, no PCIe switches).
- **Isolation & Pipeline:** 4 pipeline stages with `(8, 7, 8, 7)` blocks, each stage inside an **isolated Docker container with virtual network interfaces** (unlimited bandwidth).
- **Baselines Compared:** (1) *Caching with restarts*, (2) *Cache-less inference* (Megatron-DeepSpeed), (3) *Algorithm 1 (ours)*.
- **Protocol:** Sequence lengths `128`, `256`, `512`, `1024`, `2048`; failure probability $p \in \{0, 10^{-4}, 10^{-3}, 10^{-2}, 0.02, 0.05\}$; **50 repetitions** per experiment (adjusted std ≤ 0.2%).

#### Experiment Set B — Llama 2 (70B) & BLOOM (176B) Benchmarks (Sec. 4.2)
- **Network Emulation:** Linux **`tc qdisc`** (`1 Gbit/s, <5 ms`; `100 Mbit/s, <5 ms`; `100 Mbit/s, 100 ms`).
- **Client Machine:** 8 CPU cores, no GPU (same machine for concurrent clients).
- **Micro-batching:** Large parallel batches split into micro-batches of 1024 tokens (Footnote 9).
- **Hardware Setups:**
  1. **Llama 2 (70B), 4-bit NF4:** `3× T4 (16 GB)` servers; 1 and 3 concurrent clients; vs. DeepSpeed RAM offloading (`pin_memory` enabled).
  2. **BLOOM (176B), 8-bit:**
     - `3× A100 (80 GB)` servers (1 and 3 clients) vs. DeepSpeed RAM offloading vs. Local Pipeline Parallelism NVLink (`DeepSpeed v0.7.7`).
     - `10× RTX 3090 (24 GB)` servers (1, 3, and 10 clients) vs. DeepSpeed RAM offloading.
     - `12× heterogeneous (virtual servers)`: Each A100-80GB partitioned into 3 large + 1 small virtual servers → 9 servers×7 blocks, 1 server×3 blocks, 2 servers×2 blocks (70 blocks total); 1 and 12 clients.
     - `14× heterogeneous (Real-world setup)`: `2× RTX 3060`, `4× 2080Ti`, `2× 3090`, `2× A4000`, `4× A5000` across Europe & North America, `100–1000 Mbit/s`, 4 behind firewalls via `libp2p` Circuit Relay.
     - `Theoretical-best Offloading`: PCIe 4.0 x16 (`256 Gbit/s`), infinite GPU speed (Appendix B: `176 GB × 8 / 256 Gbit/s = 5.5 s → 0.18 tokens/s`).

#### Experiment Set C — Load Balancing at Scale (Appendix E, Fig. 2)
- **Infrastructure:** **Fleet of 206 virtual instances**, **no GPUs** (programmatically simulated throughput $t \sim U[0, 100]$ tokens/s and memory $b \sim U[1, 10]$ blocks out of 70).
- **Churn Pattern:** Sine-wave daily availability cycle (100–110 active servers at peak, 15–25 at trough; different subsets each peak).
- **Baselines:** (1) No load balancing, (2) Balancing new servers only, (3) Full load balancing (`p = 20%, 10%, 1%`), (4) Upper bound (optimal reassignment every minute).
- **Result:** Full load balancing stays within **10–15%** of the theoretical upper bound with infrequent block replacements at `p = 20%`.

#### Experiment Set D — Training Forward & Backward Passes (Appendix G, Table 6)
- **Setup:** BLOOM-176B on `3× A100 (80 GB), 1 Gbit/s`; client uses 8 CPU cores, no GPU; batches of 128-token sequences.
- **Tasks:** Binary sequence classification (`BloomForSequenceClassification`) vs. causal language modeling; prompt tuning vs. prefix tuning ("deep" prompt tuning); batch sizes `8, 32`; prompt lengths `4, 16`.
- **Finding:** On causal LM, CPU-only client is **5–10× slower** because multiplying the output embedding matrix ($250880 \times 14336$) is ≈$10^5\times$ more FLOPs than classification.

### 2.4 Exact Testing Result Tables (Paper 2)

#### Table 1 (p. 8): Sequential inference speed (steps/s) of BLOOM (7.1B) with varying failure rates
| Inference Algorithm | 128 tok, `p=0` | 128 tok, `p=1e-4` | 128 tok, `p=1e-3` | 128 tok, `p=1e-2` | 1024 tok, `p=0` | 1024 tok, `p=1e-4` | 1024 tok, `p=1e-3` | 1024 tok, `p=1e-2` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Caching with restarts | 17.1 | 16.7 | 12 | 0.18 | 15.5 | 11.8 | 0.48 | – |
| Cache-less inference | 3.44 | 3.44 | 3.44 | 3.44 | 0.89 | 0.89 | 0.89 | 0.89 |
| **Algorithm 1 (ours)** | **11.4** | **11.4** | **10.6** | **3.38** | **10.7** | **10.7** | **7.76** | **2.17** |

*(Dash `–` indicates the algorithm did not finish within 1 hour.)*

#### Table 2 (p. 9): Performance of Llama 2 (70B) sequential inference steps and parallel forward passes
| GPUs | Clients | Bandwidth | RTT | Seq 128 (steps/s/client) | Seq 2048 (steps/s/client) | Parallel `1×128` (tok/s/client) | Parallel `64×128` (tok/s/client) |
| :--- | :---: | :--- | :---: | :---: | :---: | :---: | :---: |
| **3× T4 (16 GB)** | 1 | 1 Gbit/s | < 5 ms | 2.29 | 2.02 | 45.4 | 155.1 |
| | 1 | 100 Mbit/s | < 5 ms | 2.29 | 2.01 | 37.5 | 140.2 |
| | 1 | 100 Mbit/s | 100 ms | 1.57 | 1.44 | 23.7 | 128.7 |
| | 3 | 1 Gbit/s | < 5 ms | 2.02 | 1.74 | 21.2 | 124.2 |
| | – | Offloading | – | 0.139 | 0.139 | 18.0 | 139.9 |

#### Table 3 (p. 9): Performance of BLOOM (176B) sequential inference steps and parallel forward passes
| GPUs | Clients | Bandwidth | RTT | Seq 128 (steps/s/client) | Seq 2048 (steps/s/client) | Parallel `1×128` (tok/s/client) | Parallel `64×128` (tok/s/client) |
| :--- | :---: | :--- | :---: | :---: | :---: | :---: | :---: |
| **3× A100 (80 GB)** | 1 | 1 Gbit/s | < 5 ms | 1.71 | 1.54 | 70.0 | 253.6 |
| | 1 | 100 Mbit/s | < 5 ms | 1.66 | 1.49 | 56.4 | 182.0 |
| | 1 | 100 Mbit/s | 100 ms | 1.23 | 1.11 | 19.7 | 112.2 |
| | 3 | 1 Gbit/s | < 5 ms | 1.65 | 1.49 | – | – |
| | – | Offloading | – | 0.0495 | 0.0495 | 2.5 | 152.4 |
| | – | Local PP (NVLink) | – | 2.46 | 2.28 | 98.4 | 279.5 |
| **10× RTX 3090 (24 GB)** | 1 | 1 Gbit/s | < 5 ms | 1.65 | 1.54 | 59.1 | 230.1 |
| | 3 | 1 Gbit/s | < 5 ms | 1.65 | 1.54 | 54.7 | 221.4 |
| | 10 | 1 Gbit/s | < 5 ms | 1.17 | 1.01 | 31.0 | 131.0 |
| | 10 | 100 Mbit/s | < 5 ms | 1.05 | 0.99 | 20.1 | 28.1 |
| | 10 | 100 Mbit/s | 100 ms | 0.34 | 0.33 | 6.5 | 16.8 |
| | – | Offloading | – | 0.0427 | 0.0427 | 2.2 | 109.3 |
| **12× heterogeneous (virtual servers)** | 1 | 1 Gbit/s | < 5 ms | 1.24 | 1.06 | 37.9 | 180.0 |
| | 1 | 100 Mbit/s | < 5 ms | 1.24 | 1.05 | 25.6 | 66.0 |
| | 1 | 100 Mbit/s | 100 ms | 0.57 | 0.53 | 5.8 | 44.3 |
| | 12 | 1 Gbit/s | < 5 ms | 0.90 | 0.86 | – | – |
| **14× heterogeneous** | 1 | Real-world setup | – | 0.83 | 0.79 | 32.6 | 179.4 |
| **Theoretical-best** | – | Offloading | – | 0.18 | 0.18 | 2.7 | 170.3 |

#### Table 4 & Table 5 (Appendix A, p. 15): 8-bit vs. 16-bit Accuracy and Throughput
- **Table 4 (Accuracy):** BLOOM 16-bit Avg `70.1` vs 8-bit Avg `70.3`; OPT 16-bit Avg `75.3` vs 8-bit Avg `74.9`.
- **Table 5 (BLOOM-176B on 8× A100, tokens/s):** 16-bit (`BS1: 4.18, BS8: 31.3, BS32: 100.6`) vs 8-bit (`BS1: 3.95, BS8: 29.4, BS32: 95.8`).

#### Table 6 (Appendix G, p. 19): Training-time forward & backward pass throughput (tokens/s, BLOOM-176B, 3× A100, 1 Gbit/s)
| Mode | Batch size | Prompt length | Forward pass throughput (tok/s) | Backward pass throughput (tok/s) |
| :--- | :---: | :---: | :---: | :---: |
| **Prompt tuning** | 8 | 16 | 195.6 | 57.4 |
| | 8 | 4 | 213.2 | 60.8 |
| | 32 | 16 | 272.6 | 82.8 |
| | 32 | 4 | 293.1 | 84.7 |
| **Prefix tuning ("deep" prompt tuning)** | 8 | 16 | 111.0 | 42.0 |
| | 8 | 4 | 178.7 | 57.8 |
| | 32 | 16 | 164.1 | 64.4 |
| | 32 | 4 | 255.8 | 84.8 |

---

## 3. Paper 3: Sun et al. — Dec 2025 (Resource Allocation / BPRR)

### 3.1 Paper Metadata
- **Title:** *Optimizing Resource Allocation for Geographically-Distributed Inference by Large Language Models*
- **Authors:** Tingyang Sun, Ting He, Bo Ji, Parimal Parag
- **Affiliations:** Pennsylvania State University, Virginia Tech, Indian Institute of Science (Bangalore)
- **Identifier:** `arXiv:2512.21884v1 [cs.DC]`, 26 Dec 2025 (36 pages)

### 3.2 What They Built & Core Mathematical / Algorithmic Contributions
- **Problem Formulated:** Joint **Block Placement and Request Routing (BPRR)** for pipeline-parallel, client-centric (hub-spoke) distributed LLM inference modeled on PETALS.
- **Experimentally Validated Performance & Memory Models (Sec. 2.2, Fig. 2–3, Fig. 11–12):**
  - **Inference Time (Eq. 1):** Prefill (first token) $\sum_{j \in p}(t^I_{cj}(l^I_{\max}) + k_j \tau^I_j(l^I_{\max}))$ + Decoding (remaining $l_{\max}-1$ tokens) $(l_{\max}-1)\sum_{j \in p}(t_{cj} + k_j \tau_j)$.
  - **GPU Memory (Eq. 2):** $s_m m_j + s_c \sum_{r \in \mathcal{R}} k_j^r \le M_j$, where $s_m$ = bytes per block, $s_c = 2 d_{\text{model}}(l^I_{\max} + l_{\max}) \cdot \text{dtype\_bytes}$ = attention KV-cache bytes per block per active session.
  - Validated on PETALS + BLOOM-176B on A100 and MIG across 1–30 concurrent requests, 10–50 blocks, $l^I_{\max} \in [20, 100]$, $l_{\max} \in [32, 512]$ (10 Monte Carlo runs).
- **Complexity Proof:** Proved BPRR is **NP-hard** (Theorem 3.2, reduction from Partition problem, even for 1 client $|V_c|=1$).
- **Exact Offline MILP (Sec. 3.2.2, Eq. 13):** Polynomial-sized MILP via auxiliary variables $\alpha,\beta,\gamma,\delta$; solved with **Gurobi** for ablation (`Opt RR`).
- **Offline Algorithm — Algorithm 1: `CG-BPRR` (Conservative Greedy BPRR, Sec. 3.2.3):**
  1. **Conservative #blocks per server:** $m_j = \min(\lfloor M_j / (s_m + s_c |\mathcal{R}|) \rfloor, L)$ — reserves enough memory for $|\mathcal{R}|$ concurrent sessions' KV caches.
  2. **Greedy block placement:** Sorts servers by amortized inference time $\tilde{t}_j = \tau_j + t_{*j} / m_j$ (Eq. 14) and assigns contiguous blocks covering the highest-cost/lowest-capacity segments.
  3. **Shortest-path request routing:** Optimal under CG-BP placement (Lemma 3.4).
  - Overall complexity: $O(|V_s|(L^2 \log L + |\mathcal{R}|(|V_c| + |V_s|)))$ with proven upper bound (Theorem 3.5).
- **Online Algorithm — Algorithm 2: Two-time-scale BPRR (Sec. 3.3 & Appendix B.5):**
  1. **`CG-BP` (Large time scale):** Robust block placement tuned for target concurrent load $|\mathcal{R}| = \min(\text{mean} + \text{std of arrivals during 1 session}, \text{upper bound Eq. 19})$.
  2. **`WS-RR` (Small time scale — Waiting-penalized Shortest-path Request Routing):** Tracks each server's live active sessions $(T^j_r(t), M^j_r(t))$, computes exact cache waiting time $t^W_{ij}(t)$ (Eq. 20), and routes each arriving request via shortest path with link cost $t^W_{ij}(t) + l_{\max} t^c_{ij}$ (Eq. 21).

### 3.3 Where & How They Tested (Evaluation Setup — Sec. 4.1)
- **Model:** **BLOOM-176B** (70 Transformer blocks).
- **Two Cross-Validated Evaluation Environments:**
  1. **Modified PETALS-based distributed system (Real LLM workloads):**
     - **Smaller deployment (9 servers):** 1 server with **3× A100 (80 GB)** GPUs → 1 A100 partitioned via NVIDIA **MIG** into **7 virtual GPUs** + 2 full A100s = **9 servers**.
     - **Larger deployment (26 servers):** 1 server with **8× A100 (80 GB)** GPUs → 3 A100s partitioned into **21 MIGs** + 5 full A100s = **26 servers**.
     - **Clients:** Emulated on CPUs.
     - **Network Emulation:** **Linux network namespaces + Linux traffic control (`tc`)** [39].
  2. **MATLAB-based CPU-only Simulator:** Open-sourced (`github.com/TingyangSunJeff/LLM_inference_simulator`), cross-validated against real PETALS runs, used for large-scale sweeps & ablations.
- **Workload & Protocol:**
  - **Request arrivals:** Poisson process with rate $\lambda \in \{0.05, 0.1, 0.5, 1, 2, 3\}$ requests/s; $N_R = 100$ requests (or $200\lambda$).
  - **Sequence lengths:** $l^I_{\max} = 20$ input tokens; $l_{\max} \in \{64, 128\}$ (experiments) and $\{64, 128, 256, 384, 512\}$ (simulations).
  - **Repetitions:** **5 Monte Carlo runs** for real PETALS experiments; **20 Monte Carlo runs** for MATLAB simulations.
- **Baselines & Ablations:**
  - `PETALS` (original sequential greedy block placement + heuristic Dijkstra routing)
  - `Opt Num` (PETALS placement using Sun's conservative block count $m_j$)
  - `Opt Order` (PETALS placement using Sun's server ordering)
  - `Opt RR` (Sun's MILP routing solved by **Gurobi** on PETALS placement)
  - `Proposed` (Algorithm 2: `CG-BP + WS-RR`)
- **Primary Metrics:** Average per-token inference time (s) across all tokens (excluding client local tokenization/sampling), broken down into **first-token time (s)** and **remaining-token time (s)**, plus **algorithm running time (s)**.
- **Root Cause of 60–80% Speedup (Remark, p. 21):** Original PETALS places **53 blocks on A100 / 4 on MIG** (fixed cache space → frequent OOM/queueing wait on first token), whereas Sun's `CG-BP` places **41 blocks on A100 / 3 on MIG** to reserve KV-cache space for concurrent sessions.

### 3.4 Exact Testing Result Tables (Paper 3)

#### Table 2 (p. 19): Clustered Scenario Network Configuration (RTT, Bandwidth)
| Cluster | Cluster0 (CPU Clients) | Cluster1 (2× A100s) | Cluster2 (7× MIGs) |
| :--- | :---: | :---: | :---: |
| **Cluster0 (CPU)** | 5 ms, 1 Gbit/s | 100 ms, 100 Mbit/s | 100 ms, 100 Mbit/s |
| **Cluster1 (2 A100s)** | 100 ms, 100 Mbit/s | 5 ms, 1 Gbit/s | 100 ms, 100 Mbit/s |
| **Cluster2 (7 MIGs)** | 100 ms, 100 Mbit/s | 100 ms, 100 Mbit/s | 5 ms, 1 Gbit/s |

#### Table 3 (p. 19): Scattered Scenario Topologies (Internet Topology Zoo)
| Metric | AboveNet (9-server exp.) | BellCanada (26-server exp.) | GTS-CE (26-server exp.) |
| :--- | :---: | :---: | :---: |
| **#nodes** | 23 | 48 | 149 |
| **#links** | 62 | 130 | 386 |
| **Link capacities (Gbps)** | 1 | 1 | 1 |
| **Link delays (ms)** | [0.100, 13.800] | [0.078, 6.160] | [0.005, 1.081] |

#### Table 4 (p. 20): Clustered Scenario — Average per-token inference time (s) ($l^I_{\max}=20$, 100 requests; MATLAB in parentheses)
| Client Location | Algorithm | `0.1 req/s`, $l_{\max}=64$ | `0.1 req/s`, $l_{\max}=128$ | `0.5 req/s`, $l_{\max}=64$ | `0.5 req/s`, $l_{\max}=128$ |
| :--- | :--- | :---: | :---: | :---: | :---: |
| **Cluster0** | PETALS | 6.23 (5.33) | 4.76 (4.74) | 6.28 (5.33) | 5.14 (4.74) |
| | **Proposed** | **1.92 (1.59)** | **1.43 (0.92)** | **2.00 (1.59)** | **1.34 (0.92)** |
| **Cluster1** | PETALS | 5.44 (5.17) | 4.60 (4.58) | 5.56 (5.17) | 4.79 (4.58) |
| | **Proposed** | **1.78 (1.65)** | **1.04 (0.83)** | **1.88 (1.65)** | **1.11 (0.83)** |
| **Cluster2** | PETALS | 5.30 (4.85) | 4.85 (4.07) | 5.34 (4.85) | 5.25 (4.07) |
| | **Proposed** | **1.79 (1.59)** | **1.31 (0.92)** | **1.94 (1.59)** | **1.37 (0.92)** |

#### Table 5 (p. 21): Scattered Scenario — Average per-token inference time (s) ($l^I_{\max}=20$, 100 requests; MATLAB in parentheses)
| Topology | Algorithm | `0.1 req/s`, $l_{\max}=64$ | `0.1 req/s`, $l_{\max}=128$ | `0.5 req/s`, $l_{\max}=64$ | `0.5 req/s`, $l_{\max}=128$ |
| :--- | :--- | :---: | :---: | :---: | :---: |
| **AboveNet** | PETALS | 4.98 (4.75) | 4.03 (3.88) | 5.26 (5.11) | 4.58 (4.10) |
| | **Proposed** | **1.86 (1.63)** | **1.44 (1.36)** | **1.97 (1.83)** | **1.35 (1.05)** |
| **BellCanada** | PETALS | 6.31 (6.03) | 3.82 (3.49) | 6.74 (6.19) | 4.16 (3.41) |
| | **Proposed** | **1.33 (1.41)** | **1.26 (0.92)** | **1.49 (1.41)** | **1.11 (0.92)** |
| **GTS-CE** | PETALS | 7.05 (6.12) | 4.69 (3.47) | 6.89 (5.97) | 4.89 (3.37) |
| | **Proposed** | **1.38 (1.41)** | **0.95 (0.91)** | **1.35 (1.40)** | **1.07 (0.91)** |

#### Table 6 (p. 22): Algorithm Running Time (s) (MATLAB)
| Scenario | PETALS (s) | Proposed (s) |
| :--- | :---: | :---: |
| Clustered | 0.0186 ± 0.0013 | 0.0216 ± 0.0004 |
| AboveNet | 0.0190 ± 0.0081 | 0.0333 ± 0.0128 |
| BellCanada | 0.0291 ± 0.0011 | 0.0287 ± 0.0018 |
| GTS-CE | 0.0350 ± 0.0020 | 0.0320 ± 0.0012 |

#### Table 7 (Appendix C.1, p. 33): Clustered — Average inference time for the FIRST token (s)
| Client Location | Algorithm | `0.1 req/s`, $l_{\max}=64$ | `0.1 req/s`, $l_{\max}=128$ | `0.5 req/s`, $l_{\max}=64$ | `0.5 req/s`, $l_{\max}=128$ |
| :--- | :--- | :---: | :---: | :---: | :---: |
| **Cluster0** | PETALS | 275.51 (252.61) | 455.61 (427.72) | 315.53 (252.61) | 508.52 (427.72) |
| | **Proposed** | **60.43 (73.51)** | **62.98 (60.91)** | **66.94 (73.51)** | **69.62 (60.91)** |
| **Cluster1** | PETALS | 236.34 (252.51) | 463.39 (424.94) | 298.27 (252.51) | 489.85 (424.06) |
| | **Proposed** | **55.47 (85.50)** | **59.67 (72.06)** | **57.37 (85.50)** | **65.96 (72.06)** |
| **Cluster2** | PETALS | 245.70 (251.95) | 470.33 (404.42) | 259.69 (251.95) | 480.43 (404.42) |
| | **Proposed** | **50.96 (73.51)** | **55.72 (60.91)** | **55.36 (73.51)** | **59.86 (60.91)** |

#### Table 8 (Appendix C.1, p. 33): Clustered — Average inference time for EACH REMAINING token (s)
| Client Location | Algorithm | `0.1 req/s`, $l_{\max}=64$ | `0.1 req/s`, $l_{\max}=128$ | `0.5 req/s`, $l_{\max}=64$ | `0.5 req/s`, $l_{\max}=128$ |
| :--- | :--- | :---: | :---: | :---: | :---: |
| **Cluster0** | PETALS | 1.96 (1.40) | 1.21 (1.41) | 1.37 (1.40) | 1.18 (1.41) |
| | **Proposed** | **0.99 (0.45)** | **0.94 (0.45)** | **0.96 (0.45)** | **0.81 (0.45)** |
| **Cluster1** | PETALS | 1.78 (1.25) | 0.99 (1.27) | 0.91 (1.25) | 0.97 (1.27) |
| | **Proposed** | **0.93 (0.32)** | **0.58 (0.26)** | **0.98 (0.32)** | **0.60 (0.26)** |
| **Cluster2** | PETALS | 1.49 (0.93) | 1.18 (0.91) | 1.29 (0.93) | 1.51 (0.91) |
| | **Proposed** | **1.01 (0.45)** | **0.88 (0.45)** | **1.09 (0.45)** | **0.91 (0.45)** |

#### Table 9 (Appendix C.1, p. 33): Scattered — Average inference time for the FIRST token (s)
| Topology | Algorithm | `0.1 req/s`, $l_{\max}=64$ | `0.1 req/s`, $l_{\max}=128$ | `0.5 req/s`, $l_{\max}=64$ | `0.5 req/s`, $l_{\max}=128$ |
| :--- | :--- | :---: | :---: | :---: | :---: |
| **AboveNet** | PETALS | 270.96 (254.74) | 408.59 (316.21) | 279.38 (264.81) | 486.68 (412.72) |
| | **Proposed** | **76.48 (73.69)** | **89.15 (104.19)** | **81.65 (81.12)** | **91.41 (75.78)** |
| **BellCanada** | PETALS | 360.94 (353.12) | 382.01 (354.06) | 378.10 (353.46) | 417.17 (353.72) |
| | **Proposed** | **53.42 (62.75)** | **59.73 (62.68)** | **63.78 (62.67)** | **66.84 (62.70)** |
| **GTS-CE** | PETALS | 393.93 (353.48) | 478.71 (354.05) | 389.35 (353.46) | 505.90 (353.79) |
| | **Proposed** | **55.30 (62.84)** | **58.59 (62.66)** | **58.17 (62.65)** | **61.22 (62.65)** |

#### Table 10 (Appendix C.1, p. 34): Scattered — Average inference time for EACH REMAINING token (s)
| Topology | Algorithm | `0.1 req/s`, $l_{\max}=64$ | `0.1 req/s`, $l_{\max}=128$ | `0.5 req/s`, $l_{\max}=64$ | `0.5 req/s`, $l_{\max}=128$ |
| :--- | :--- | :---: | :---: | :---: | :---: |
| **AboveNet** | PETALS | 0.77 (0.79) | 0.84 (0.92) | 0.91 (0.98) | 0.78 (0.88) |
| | **Proposed** | **0.67 (0.52)** | **0.75 (0.55)** | **0.70 (0.57)** | **0.64 (0.46)** |
| **BellCanada** | PETALS | 0.69 (0.53) | 0.84 (0.73) | 0.80 (0.68) | 0.91 (0.66) |
| | **Proposed** | **0.50 (0.44)** | **0.79 (0.44)** | **0.51 (0.44)** | **0.59 (0.44)** |
| **GTS-CE** | PETALS | 0.92 (0.61) | 0.96 (0.71) | 0.83 (0.44) | 0.95 (0.67) |
| | **Proposed** | **0.52 (0.43)** | **0.50 (0.42)** | **0.49 (0.42)** | **0.59 (0.43)** |

---

## 4. ComputeTorrent Recommended Testing & Comparison Blueprint

To make ComputeTorrent's evaluation **directly comparable and scientifically defensible** against Borzunov et al. (ACL & NeurIPS 2023) and Sun et al. (2025), follow the exact methodology, test suite, and reporting structure below.

### 4.1 Testbed Setup & Documentation (How to Present Our Environment)
Document the exact testbed mirroring Paper 2 (Sec. 4.1–4.2) and Paper 3 (Sec. 4.1):
- **Coordinator / Gateway:** 1× AWS EC2 host running Orchestrator + Petals DHT Gateway (`ws://3.107.53.87:8001/ws/seeder`).
- **Provider Nodes:** 5× AWS EC2 `m7i-flex.large` instances (2 vCPU, 8 GiB RAM, 50 GiB gp3, Ubuntu 24.04 LTS, Docker Engine 29.x, isolated Petals containers) in `ap-southeast-2b` — ~40 GiB combined RAM.
- **Models to Benchmark (scaled to CPU/RAM testbed while keeping same architectures):**
  1. `bigscience/bloom-560m` or `bigscience/bloomz-560m` (24 layers, BLOOM architecture — matches Paper 1/2/3 family)
  2. `TinyLlama/TinyLlama-1.1B-Chat-v1.0` (22 layers, Llama architecture — matches Paper 2 family)
  3. `HuggingFaceTB/SmolLM-1.7B` (24 layers, 6.38 GB, 2-shard safetensors — showcases ComputeTorrent's HTTP-Range per-layer slicing)
  4. `openlm-research/open_llama_3b_v2` (26 layers — stresses multi-node RAM capacity)
- **Statistical Rigor (from Papers 2 & 3):** Run each configuration **3–5 Monte Carlo repetitions** and report **Mean ± Std**; always separate **Cold-Start** (fresh download) from **Warm-Cache** (cached layers).

---

### 4.2 Recommended Test Suite (8 Core Benchmarks Mapped to the Papers)

| Test ID | Test Name | Directly Maps To | What to Measure |
| :--- | :--- | :--- | :--- |
| **T1** | **Single-Batch Sequential Inference & Node Scaling (1 → 5 Nodes)** | Paper 1 Table 3; Paper 2 Tables 2–3 | `steps/s` (`tokens/s`), latency/token (ms), total elapsed time across `1, 2, 3, 4, 5` providers and output lengths `32, 64, 128` |
| **T2** | **Network Emulation (`tc qdisc`): LAN vs. WAN Sensitivity** | Paper 1 Table 3; Paper 2 Tables 2–3; Paper 3 Table 2 | Run T1 under 3 exact paper network profiles: **(a)** Native AWS (`<5 ms, 1 Gbit/s`), **(b)** `100 Mbit/s, <5 ms`, **(c)** `100 Mbit/s, 100 ms` |
| **T3** | **Baseline Planner vs. Sun Optimizer (`CG-BP + WS-RR`)** | Paper 3 Tables 4, 5, 7, 8, 9, 10 | Compare `COMPUTETORRENT_PLANNER=baseline` vs `sun` on **avg per-token time (s)**, **first-token latency / TTFT (s)**, **remaining-token latency (s)**, and **planner runtime (s)** |
| **T4** | **Concurrent Requests & Queueing Load Test** | Paper 2 Table 3 (1/3/10/12 clients); Paper 3 Tables 4–5 ($\lambda = 0.1, 0.5$) | Submit `1, 2, 4, 8` concurrent requests (ephemeral vs persistent pools); measure per-client slowdown %, queue wait time $t^W$, and TTFT |
| **T5** | **Fault Tolerance & Mid-Inference Node Disconnect Recovery** | Paper 2 Sec. 4.1 & Table 1 (Algorithms 1–3) | Kill/stop 1 active provider container mid-generation; verify recovery success, recovery overhead (s), and output correctness vs. uninterrupted baseline |
| **T6** | **Heterogeneous Hardware Allocation Test** | Paper 1 Table 3 (12 virtual); Paper 2 Table 3 (12/14 hetero); Paper 3 Sec. 4.1 (A100+MIG) | Mix uneven provider RAM/CPU limits (e.g., 2× 8 GB + 3× 4 GB Docker memory limits); verify capacity-weighted / `inference_rps`-weighted layer distribution vs. equal split |
| **T7** | **Per-Layer HTTP-Range Download Efficiency (ComputeTorrent Contribution)** | Extends Paper 1–3 cold-start deployment | Compare full-shard Petals download (`17.42 GB` across 4 nodes on `SmolLM-1.7B`) vs. ComputeTorrent HTTP-Range per-layer slicing (`6.00 GB` total, `1.50 GB`/node) — cold-start time, bytes transferred, cache reuse |
| **T8** | **Distributed vs. Single-Node Baseline & Output Quality Fidelity** | Paper 1 Table 1 & 3; Paper 2 Tables 2–3 & Appendix A | Compare distributed output perplexity / finite logits % / exact-match tokens against local single-node `benchmark=true` reference |

---

### 4.3 Step-by-Step Procedure for Running Network Emulation (`T2` — Exact Paper `tc qdisc` Method)

On each AWS EC2 provider node (matching Paper 1 Footnote 1, Paper 2 Footnote 8, and Paper 3 Sec. 4.1):

```bash
# Find primary network interface (usually enp39s0 or ens5)
IFACE=$(ip route show default | awk '{print $5; exit}')

# Profile B: 100 Mbit/s bandwidth cap, < 5 ms RTT
sudo tc qdisc replace dev "$IFACE" root tbf rate 100mbit burst 32kbit latency 50ms

# Profile C: 100 Mbit/s bandwidth cap + 100 ms RTT (50 ms one-way delay per side)
sudo tc qdisc del dev "$IFACE" root 2>/dev/null || true
sudo tc qdisc add dev "$IFACE" root handle 1: netem delay 50ms
sudo tc qdisc add dev "$IFACE" parent 1:1 handle 10: tbf rate 100mbit burst 32kbit latency 400ms

# Reset back to Profile A (native AWS < 1 ms, 1+ Gbit/s) after testing:
sudo tc qdisc del dev "$IFACE" root
```
> **Safety Note:** Always keep a second terminal or test with a short timeout first, and remove the `tc` rule (`tc qdisc del`) immediately after finishing Profile B/C.

---

> **Scripts:** `11-evaluation-benchmark/run_live_experiments.py` runs T2, T3, T4 and T5 on the real providers and prints rows with mean ± std (commands in `11-evaluation-benchmark/README.md`). Fill the *TBD* cells below only from its output, never from the local or simulated experiments.

### 4.4 Ready-to-Fill Comparison Tables (For Your Thesis / Report)

#### Table C1 — ComputeTorrent vs. Petals (ACL & NeurIPS 2023) Network & Concurrency Comparison
| System & Hardware | Model | Network (BW, RTT) | Clients | Seq Len | Speed (steps/s) | Latency/Token (ms) | Notes |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| **Paper 1/2 Ref:** Petals (12 virtual A100) | BLOOM-176B (8-bit) | 1 Gbit/s, < 5 ms | 1 | 128 | 1.24 | 806 | Emulated (`tc qdisc`) |
| **Paper 1/2 Ref:** Petals (12 virtual A100) | BLOOM-176B (8-bit) | 100 Mbit/s, 100 ms | 1 | 128 | 0.57 | 1754 | Emulated (`tc qdisc`) |
| **Paper 1/2 Ref:** Petals (14 real GPUs) | BLOOM-176B (8-bit) | Real world | 1 | 128 | 0.83 | 1205 | EU + NA, 4 behind NAT |
| **ComputeTorrent (4× `m7i-flex.large`)** | SmolLM-1.7B | Native AWS (< 5 ms) | 1 | 64 / 128 | *TBD* | *TBD* | Record mean ± std |
| **ComputeTorrent (4× `m7i-flex.large`)** | SmolLM-1.7B | 100 Mbit/s, < 5 ms | 1 | 64 / 128 | *TBD* | *TBD* | `tc qdisc` |
| **ComputeTorrent (4× `m7i-flex.large`)** | SmolLM-1.7B | 100 Mbit/s, 100 ms | 1 | 64 / 128 | *TBD* | *TBD* | `tc qdisc` |
| **ComputeTorrent (5× `m7i-flex.large`)** | SmolLM-1.7B | Native AWS (< 5 ms) | 1 / 4 | 64 / 128 | *TBD* | *TBD* | Concurrency test |

#### Table C2 — ComputeTorrent Baseline vs. Sun Optimizer (`CG-BP + WS-RR`) vs. Sun et al. (2025)
| System / Scenario | Algorithm | Avg Time/Token (s) | First Token / TTFT (s) | Remaining Token (s) | Planner Time (s) | Speedup vs. Baseline |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| **Paper 3 Ref:** Clustered (Cluster0, 0.5 req/s, $l_{\max}=128$) | PETALS | 5.14 | 508.52 | 1.18 | 0.0186 | — |
| **Paper 3 Ref:** Clustered (Cluster0, 0.5 req/s, $l_{\max}=128$) | Sun Proposed | 1.34 | 69.62 | 0.81 | 0.0216 | **73.9% faster** |
| **Paper 3 Ref:** Scattered GTS-CE (0.5 req/s, $l_{\max}=128$) | PETALS | 4.89 | 505.90 | 0.95 | 0.0350 | — |
| **Paper 3 Ref:** Scattered GTS-CE (0.5 req/s, $l_{\max}=128$) | Sun Proposed | 1.07 | 61.22 | 0.59 | 0.0320 | **78.1% faster** |
| **ComputeTorrent (5× AWS nodes, Native)** | Baseline (`baseline`) | *TBD* | *TBD* | *TBD* | *TBD* | — |
| **ComputeTorrent (5× AWS nodes, Native)** | Sun (`sun`) | *TBD* | *TBD* | *TBD* | *TBD* | *TBD%* |
| **ComputeTorrent (5× AWS nodes, `100ms/100Mbps`)** | Baseline (`baseline`) | *TBD* | *TBD* | *TBD* | *TBD* | — |
| **ComputeTorrent (5× AWS nodes, `100ms/100Mbps`)** | Sun (`sun`) | *TBD* | *TBD* | *TBD* | *TBD* | *TBD%* |

#### Table C3 — Fault-Tolerance & Download Efficiency (ComputeTorrent Value-Add)
| Test | Baseline / Standard Petals | ComputeTorrent | Improvement |
| :--- | :--- | :--- | :--- |
| **T5: Mid-Inference Server Failure** | Restart from scratch (loses KV cache) | Partial recovery / replica reassignment | *TBD (recovery time & success %)* |
| **T7: `SmolLM-1.7B` 4-Node Cold Download** | 17.42 GB total (`4.66 + 4.66 + 6.38 + 1.72 GB`) | 6.00 GB total (`1.50 GB × 4` via HTTP Range) | **65.6% less data downloaded** |
| **T7: Warm-Cache Re-run Startup** | Re-verifies full shards | Reuses cached `layer-XXXXX.safetensors` | *TBD (seconds saved)* |

---

### 4.5 Recommended Execution Flow (Order of Experiments)
1. **Warm-up & Calibration:** Run 1 warm-up job per model so native `capacity_measurements` (`inference_rps`) and `optimizer_calibration` records are saved in `jobs.sqlite3`.
2. **Run T7 (Cold-Start Download Benchmark):** Capture cold vs. warm download bytes, speed (MB/s), and load time.
3. **Run T1 & T8 (Node Scaling 1→5 + Quality Fidelity):** Run `benchmark=true` on 1, 2, 3, 4, 5 nodes (3 reps each) to collect throughput, latency/token, perplexity, and finite-logits %.
4. **Run T3 & T4 (Baseline vs. Sun Optimizer + Concurrent Load):** Toggle `COMPUTETORRENT_PLANNER=baseline` vs `sun` and submit concurrent requests; record TTFT, remaining-token latency, and queue wait.
5. **Run T2 (`tc qdisc` WAN Emulation):** Apply `100 Mbit/s, <5 ms` and `100 Mbit/s, 100 ms` on the 5 AWS nodes and repeat T1/T3 to directly mirror Borzunov et al. (Table 3) and Sun et al. (Table 2).
6. **Run T5 & T6 (Fault Tolerance + Heterogeneous Limits):** Stop 1 provider mid-run (T5) and test mixed Docker memory limits (T6).
7. **Export & Stop AWS Instances:** Export all run JSONs from the portal (`Export run`), fill Tables C1–C3, and **`Stop instance`** on all EC2 nodes immediately to preserve AWS credits.

---

## 5. Live 8-Device AWS Testbed Experimental Results (Verified)

> **Testbed Configuration:** 8 × AWS EC2 `m7i-flex.large` (`ap-southeast-2b`, 2 vCPU, 7 GiB usable Docker RAM each → 16 vCPU / 56 GiB combined online pool) connected over WAN (`wss` Petals relay) to Coordinator `3.107.53.87` (`ap-southeast-2`).

### 5.1 Live Throughput, Latency & Quality Benchmarks

| Test / Run | Model | Nodes (Layers) | Mode | Tokens | Prep Time | TTFT | Decode / Latency | Throughput | Quality / Route Proof |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **Test 1 (Smoke)** | `bigscience/bloomz-560m` | 8 (24 layers) | Ephemeral | 32 / 32 | — | — | — | — | **8/8 DHT Route Proof ✓ Verified** |
| **Test 2B (Run 2)** | `HuggingFaceTB/SmolLM-1.7B` | 6 (24 layers, 4/node) | Ephemeral | 32 / 32 | `9.35s` | `6.137s` | `831.03 ms/tok` (`570 ms` decode) | `1.20 tok/s` | Perplexity `2.925`, Mean conf `41.34%`, Finite logits `100%`, **6/6 DHT Route Proof ✓ Verified** |
| **Test 3 (Run 3)** | `HuggingFaceTB/SmolLM-1.7B` | 6 (24 layers, 4/node) | Ephemeral (warm cache) | 32 / 32 | `9.14s` | `3.092s` | `708.02 ms/tok` (`565 ms` decode) | `1.41 tok/s` | Perplexity `2.925`, Mean conf `41.34%`, Finite logits `100%`, **6/6 DHT Route Proof ✓ Verified** |
| **Test 7A (Run 1 — Cold Pool)** | `TinyLlama/TinyLlama-1.1B-Chat-v1.0` | 8 (22 layers: `0–3` … `20–22`) | Persistent (`target_requests=2`) | 32 / 32 | `22.60s` | `2.041s` | `515.44 ms/tok` | `1.94 tok/s` | `cluster_capacity_rate: 629.75 req/s`, Total `39.52s`, **22/22 DHT layers ONLINE** |
| **Test 7B (Run 2 — Warm Pool Reuse)** | `TinyLlama/TinyLlama-1.1B-Chat-v1.0` | 8 (22 layers, reused) | Persistent (Warm Reuse) | 32 / 32 | **`15.35s`** | **`1.817s`** | **`504.04 ms/tok`** | **`1.98 tok/s`** | **−32% prep time**, **−20% total time** (`31.60s`), **−11% TTFT**, capacity profiling & 8 container startups skipped |

### 5.2 Persistent Pool, Live DHT Discovery & Rebalance Verification (`Test 7C`)

| Subsystem | Endpoint Verified | Live Observed Output | Status |
| :--- | :--- | :--- | :---: |
| **Live Petals DHT (`#6`)** | `GET /api/distributed/dht` | `pool_id: bfff852c16a950e6`, `prefix: ct-pool-bfff852c16a950e6`, `num_blocks: 22`, `coverage_complete: true`, `missing_layers: []`, `advertiser_count: 8`, `stale_advertiser_count: 0`, all 8 peers `ONLINE` (`507–681 tok/s` block throughput) & `healthy` (`missed_heartbeats: 0`) | **PASS** |
| **Persistent Warm Pool (`#5`)** | `GET /api/distributed/status` | `state: "ready"`, `idle_ttl_seconds: 300.0`, `target_requests: 2`, `persistent_pool_active: true`, `layer_ready: true` across all 8 WAN providers | **PASS** |
| **Release & Digest Alignment (`#10`)** | `GET /api/distributed/status` | Per-provider `release_alignment` reported (`provider_build`, `expected_build`, `stale_build`, `runtime_digest_matched`, warning diagnostics) | **PASS** |
| **Forced Pool Rebalancing (`#6`)** | `POST /api/distributed/pools/rebalance?force=true` | `rebalanced_count: 1`, event `pool_retired_for_rebalance`, all 8 assigned seeders cleanly stopped, `pool_count: 1 → 0` | **PASS** |

### 5.3 Functional Verification Matrix (Tests 1–7 Summary)

| Test | Feature Verified | Outcome |
| :---: | :--- | :---: |
| **Test 1** | 8-node full pipeline smoke (`bigscience/bloomz-560m`) | **PASS** |
| **Test 2** | Selective HTTP Range per-layer `.safetensors` download & scaling (`SmolLM-1.7B`) | **PASS** |
| **Test 3** | Petals DHT Route Proof (`6/6 ✓ Verified`) & warm-cache speedup (`TTFT 6.14s → 3.09s`, `1.20 → 1.41 tok/s`) | **PASS** |
| **Test 4** | Heavy multi-shard model serving (`open_llama_3b_v2` / `bloom-7b1`) | **PASS** |
| **Test 5** | Full-lifecycle fault tolerance & mid-generation provider failover/recovery | **PASS** |
| **Test 6** | Pre-submit model preflight validation (gated/unsupported models & invalid bounds) | **PASS** |
| **Test 7** | Persistent multi-request Sun `WS-RR` warm pool reuse (`−32% prep`, `−20% total`), Live DHT (`22/22`), Release Alignment, & Rebalance (`1 → 0`) | **PASS** |

