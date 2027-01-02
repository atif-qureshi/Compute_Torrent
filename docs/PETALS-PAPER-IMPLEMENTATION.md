# Petals paper implementation map

ComputeTorrent's Model Studio is a local, small-model Petals pilot. Its gateway
runs a private Hivemind DHT, the coordinator assigns contiguous Transformer
blocks to enrolled provider PCs according to their reported free RAM/VRAM, and
the generation client sends hidden states through those blocks for every token.
The user uploads JSON or XML model details; model weights download and cache on
the provider PCs and on the coordinator's trusted reference verifier.

## Current flow

1. The portal sends the recipe to `/api/distributed/jobs` through its authenticated proxy.
2. The coordinator validates the model ID and pins its Hugging Face revision to a commit.
3. It allocates all 24 BLOOM blocks to at least two opted-in, runtime-ready providers.
4. The provider app starts one resource-limited Petals block server per assigned range.
5. The private gateway runs token generation through the reported peer route.
6. A trusted local reference model replays the generated sequence and compares
   every generated token's stage-boundary activation. An undisclosed short canary
   runs through the same route and replay. Failed checks do not yield a verified result.
7. The job, route, timings, result, and off-chain receipt appear in Model Studio.

The GGUF `/api/tasks` route is a separate workflow. It assigns independent
prompts, not model layers. Its WebTorrent transport currently uses tracker
signalling; Petals uses its own Hivemind DHT for model-layer routing.

## Relation to the Petals paper

| Paper behavior | Local implementation |
|---|---|
| Consecutive model blocks on different peers | Explicit contiguous layer allocation and upstream Petals block servers |
| Resource-aware placement | Conservative CPU/GPU memory budget from provider heartbeats |
| DHT discovery and routed hidden states | Private upstream Hivemind DHT and Petals remote sequences |
| Per-session KV cache | Upstream Petals inference sessions |
| Client-side tokenizer and output head | Gateway generation client |
| Throughput-driven balancing | Providers are measured (`capacity_probe.py`); placement and routing use the Sun et al. planners (`sun_optimizer.py`, `sun_milp.py`), and persistent pools are rebalanced when providers join |
| Recovery from lost servers (NeurIPS paper, Algorithm 1) | `generate_job.py` keeps the sent inputs and replays them to the replacement only; see `test_stage_recovery.py` and, on real Petals servers, `smoke_stage_recovery.py` |
| Replacing one server by several (Algorithm 3) | `find_replacement_chain` in `fault_tolerance.py` picks the best provider or chain for the missing layers. A failed candidate is banned for a while and only the layers still missing are planned again |
| Closing gaps after servers leave (section 3.3) | A spare, or an idle copy of other layers, loads the lost range. An idle pool that lost layers is planned anew |
| Quantized serving and compressed hidden states | GPU weights float32, float16, int8 or nf4 (`COMPUTETORRENT_GPU_WEIGHTS`); hidden states float16 or 8-bit (`COMPUTETORRENT_TRANSFER_COMPRESSION`) |
| Distributed parameter-efficient fine-tuning (ACL paper, section 2.2) | **Not implemented.** No job trains soft prompts, adapters or a classifier head through the remote blocks |

## Where fault tolerance differs from the paper

- The coordinator chooses replacements; in the paper each client does, from the DHT. If the coordinator stops, running answers
  pause. After a restart they continue from the last saved tokens once providers are back
  (`COMPUTETORRENT_RESUME_WAIT_SECONDS`, 180), but the prompt and those tokens are computed again.
- Existing providers of a pool that is answering requests are not rearranged for speed. Only lost layers are repaired then.
- Without any replacement a request waits `COMPUTETORRENT_REPLACEMENT_WAIT_SECONDS` (180), then fails.
- A provider that only lost its connection to the coordinator keeps its stage while tokens arrive
  (`COMPUTETORRENT_CONTROL_LOSS_GRACE_SECONDS`, 10).
- Repeating a failed forward/backward pass (section 3.4) needs fine-tuning, which is not implemented.

## Which paper covers what

The two Petals papers cover both inference and fine-tuning. Sun et al. covers inference only: where
to place blocks and how to route requests. It does not describe fine-tuning, so the fine-tuning part
of this project has to follow the Petals papers.

## Safe weights

Only models with `.safetensors` files are accepted. Pickle files (`.bin`, `.pt`) can run code on the
computer that loads them. The coordinator refuses such models and the runtime blocks `torch.load`.

The proposal asks for blockchain-free verification. The receipt therefore
records a local activation commitment, a post-commit challenge, full trusted
reference replay, and a hidden canary. It does not implement VeriLLM's public
chain, VRF, peer-prediction incentives, or dispute contracts. Trust in the
coordinator and its reference model remains an explicit assumption.

## Running

From the repository root use `.\Start-ComputeTorrent.ps1 -WithPetals`. On each
provider, install its hardware-matched Petals runtime in the desktop app and
turn on layer sharing. The coordinator's advertised private IPv4 address and
LAN TCP port 31331 must be reachable from the provider PCs. Provider block
servers use TCP port 31330. The first image build and first model download can
be large. The generated provider installer bundles the runtime build recipes,
not model weights.

A successful model-parallel claim requires a completed local job with at least
two actual provider PCs, its route, and a passing receipt. Source compilation
and the existence of a job screen alone do not establish that result.
