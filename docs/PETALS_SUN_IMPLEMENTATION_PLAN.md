# Petals inference + Sun resource optimization: implementation plan

## Maqsad

ComputeTorrent mein Petals-style distributed inference rakhni hai: model ke transformer blocks ko multiple providers par host karna, aur input/output embeddings aur generation coordinator/client side par rakhna. Sun et al. ke paper se block placement aur request routing ko optimize karne ka algorithm lena hai. Provider ki CPU, RAM, GPU/VRAM, measured compute speed aur network path ko planning inputs banana hai.

Yeh plan implementation ki current state aur baqi kaam ko alag rakhta hai. Kisi paper ka algorithm source mein maujood hone ka matlab yeh nahi ke uski tamam assumptions, guarantees, ya fault-tolerance production mein verify ho chuki hain.

## Abhi repo mein kya maujood hai

### Petals runtime

- Provider runtime upstream Petals block server aur client components use karta hai.
- Petals/Hivemind DHT model aur revision ke namespace mein blocks advertise/discover karta hai.
- Provider layer capacity memory aur native probe se estimate hoti hai; coordinator contiguous layer ranges ka plan banata hai.
- Run ke liye selected providers se Petals serving processes start kiye jaate hain.
- Runtime configuration aur architecture support abhi Petals ke supported model implementations tak mehdood hai. Form mein model register ho jana runtime compatibility ka proof nahi.

### Provider discovery ke do levels

1. **Coordinator control plane:** provider app enrollment ke baad WebSocket/heartbeat se coordinator ko apni identity, status aur hardware profile report karti hai. Coordinator online/eligible providers ka current snapshot rakhta hai.
2. **Petals model data plane:** selected providers model-specific Petals DHT mein blocks advertise karte hain. Petals client DHT se matching blocks dhoondh kar inference route banata hai.

Is waqt first level coordinator-led hai. Doosra level Petals DHT hai. Dono ko ek hi discovery system samajhna nahi chahiye. Current orchestration provider candidates aur proposed ranges pehle choose karti hai; DHT uske baad actual Petals blocks ki availability/route dekhta hai.

### Sun optimizer

- `sun_optimizer.py` mein block placement, shortest-route aur request capacity logic maujood hai.
- `sun_runtime.py` measured server data ko Sun model mein convert karta hai.
- Coordinator `auto` policy mein Sun planner try karta hai. Fresh compatible native capacity ya activation-path calibration missing ho to baseline placement par fallback karta hai.
- `request_scheduler.py` mein persistent execution mode aur `OnlineAllocator`-based concurrent admission/reservation logic maujood hai. Magar default mode `ephemeral` hai; source inspection se persistent mode ka deployment aur end-to-end verification confirm nahi hota.
- `sun_runtime.py` ka bridge `target_requests=1` use karta hai aur khud usay persistent multi-request Algorithm 2 deployment nahi kehta. Isliye persistent scheduler support aur Sun paper ka full online placement algorithm alag cheezein hain.
- Paper ka performance guarantee is implementation par automatically apply nahi hota; model assumptions, objective, inputs aur algorithm details ko match aur prove karna baqi hai.

## Baqi implementation

### 1. Provider capacity measurement ko reliable banana

**Kaam**

- Probe aur coordinator ke model-ID comparison mein source identifier fix source code mein maujood hai; updated provider image aur coordinator process tak deploy/rebuild karna baqi hai.
- CPU RAM, container memory cap, GPU free VRAM, dtype/quantization, weights-per-block, KV-cache-per-block aur measured block throughput record karna.
- Invalid, stale, cross-model ya device-mismatched measurement ko reject karte waqt exact reason surface karna.
- Provider ke runtime image digest aur measurement protocol version ko record ke saath bind karna.

**Complete jab**

- Same model/revision ke liye CPU aur CUDA probes repeatable records dein.
- Bad ID, stale timestamp, wrong device aur malformed fields par explicit diagnostic aaye.
- Valid record coordinator se pass ho kar layer capacity/optimizer input mein dikhe.

### 2. Model architecture adapter interface

**Kaam**

Generic config reading ko explicit architecture adapters ke registry mein badalna. Har adapter define kare:

- architecture/model type validation;
- transformer block path aur total layer count;
- embeddings, final norm aur LM head ki location;
- per-block weight key mapping/loading;
- block forward interface aur KV-cache layout;
- supported dtype/quantization aur tokenizer/chat-template constraints.

Pehla target Llama-family ka ek public, un-gated checkpoint hona chahiye. Phi-2 aur Qwen ko Llama adapter mein force na karein. Har architecture alag adapter aur conformance evidence maange.

**Complete jab**

- Preflight architecture ko capacity probe se pehle validate kare.
- Unsupported architectures provider resources use karne se pehle clear error dein.
- Supported model ka single-node reference output aur split-node output agreed tolerance/decoding rules mein match kare.

### 3. Model weight sharding aur layer sharding ko alag handle karna

**Kaam**

- Hugging Face `model.safetensors.index.json` ya PyTorch index se file-to-tensor mapping read karna.
- Single-file checkpoints ke liye safe offline conversion path dena, agar transfer/storage ke liye file shards chahiye.
- Layer assignment ko tensor-file shard boundaries se independent rakhna; ek file mein multiple blocks ho sakte hain aur ek block kayi files mein ho sakta hai.
- Providers ko sirf assigned blocks ke required tensors download/materialize karne dena, agar adapter aur artifact index isay support karein.

**Complete jab**

- Sharded aur unsharded checkpoint ek hi block/layer plan produce kar sakein.
- Provider ka actual downloaded/loaded range assignment ke saath match kare.
- Checkpoint index, missing shard, hash mismatch aur access/gated model par safe diagnostic mile.

### 4. Sun optimizer inputs: compute, memory aur network

**Kaam**

- Per-provider measured block decode/prefill times aur capacity ko model/revision/device ke mutabiq calibrate karna.
- Provider-to-coordinator activation RPC latency aur throughput ko direct/WSS path ke mutabiq measure karna; ping-only latency ko activation cost na samajhna.
- Client-centric routing topology (ya supported direct provider-provider links) ko clearly encode karna.
- Concurrent requests, prompt length, output-token target, KV cache, queue/wait time aur provider memory budget ko optimizer inputs banana.
- Missing ya stale calibration par transparent baseline fallback, ya `sun` strict mode mein clear precondition error dena.

**Complete jab**

- Har optimizer input ke paas source, timestamp, model/revision aur transport identity ho.
- Measured/predicted inference time ko real stage timings se compare kiya ja sake.
- Calibration na hone par diagnostics mein fallback reason aur selected algorithm dikhai de.

### 5. Sun placement/routing ko multi-request online planner tak le jana

**Kaam**

- Persistent scheduler aur `OnlineAllocator` code pehle se hai; pehle runtime deployment mode aur real concurrent path verify karna.
- Sun placement call mein real concurrent target/session count use ho raha hai ya nahi verify karna; current `sun_plan` default `target_requests=1` rakhta hai.
- Existing KV-cache reservations aur new-request admission/wait estimates Sun-selected placement ke saath jointly account ho rahe hain ya nahi verify karna.
- Paper ka two-timescale placement/rebalancing deployed hai ya nahi verify karna; missing ho to slower placement/rebalance aur faster request routing integrate karna.
- Planner decisions ko versioned plan ke taur par persist karna, taake provider dispatch, portal display aur metrics same plan dekhein.
- Paper ki exact algorithm assumptions se jo implementation extensions alag hain unhein document karna; unke liye paper ka guarantee claim na karna.

**Complete jab**

- Ek se zyada concurrent request ki placement, admission, wait aur release lifecycle reproducible ho.
- Rebalance active session ko todhe baghair apply ho, ya explicit drain/restart policy ho.
- Simulated small cases ka exact reference/MILP result se comparison ho aur real workload benchmark ho.

### 6. Discovery, availability aur layer rebalancing

**Kaam**

- Control-plane provider presence (enrollment, heartbeat, eligibility) aur DHT block presence ko separately track karna.
- Petals DHT discovery pehle se maujood hai; har model/revision block range ke advertisers/replicas aur last-seen/health ko diagnostics mein expose karna verify/add karna.
- Missing layer range, stale advertisement, duplicate providers aur insufficient coverage par plan ko reject/repair karna.
- Provider join/leave, runtime restart aur model-pool change par re-planning/rebalancing behavior ko source se trace aur live failure scenario mein verify karna.
- Private DHT bootstrap/identity lifecycle aur trusted peers ke boundaries ko documented rakhna.

**Complete jab**

- Portal/admin diagnostics model ke har range ke liye expected/observed advertisers aur health show kare.
- Ek provider kill/disconnect karke missing-block detection aur replacement path capture ho.
- Wrong model revision ke blocks sahi model route mein kabhi count na hon.

### 7. Petals session failure recovery

**Kaam**

- Mid-generation provider failure detect karna aur failure ko DHT stale advertisement se alag karna.
- Petals route-selection/recovery code maujood hai, lekin active KV session migration supported hai ya nahi iski end-to-end verification baqi hai. Unsupported case mein explicit restart/failure dikhana.
- Retry limits, timeout, duplicate request idempotency aur cancellation/cleanup define karna.
- KV cache, token history aur provider resource reservations ko recovery ke baad consistent rakhna.

**Complete jab**

- Controlled failure tests mein provider stop, route loss, retry, cancellation aur resource cleanup verify hon.
- Agar model/runtime cache restore nahi kar sakta, UI exact limitation aur next action bataye; fake resume status na dikhaye.

### 8. Observability aur layer proof

**Kaam**

- Har run mein requested model/revision, candidate providers, raw capacity inputs, optimizer input snapshot, baseline/Sun decision, selected route aur actual Petals route save karna.
- Planned vs actually served layer ranges compare karna.
- Per-stage timings (prefill/decode), bytes, transport, provider errors aur token totals persist karna.
- `Nodes & layers` view mein Petals ke actual DHT-selected route ki per-range evidence available hai ya nahi verify karna; na ho to planned ranges se alag actual-route evidence add karna.

**Complete jab**

- Ek run khol kar har stage ke liye “planned provider/range” aur “observed provider/range” verify ho.
- Actual route absent ho to UI usay explicitly unavailable kahe.
- Metrics se baseline vs Sun plan ki apples-to-apples comparison ho.

### 9. Model compatibility aur user-facing preflight

**Kaam**

- Model submit karte waqt architecture, revision access, checkpoint structure, adapter availability, dtype aur provider hardware fit check karna.
- Gated/private HF repo ke auth requirements clear dikhana.
- “Sharded checkpoint” ko “distributed layer inference” ka proof na batana.
- Preflight response mein supported/unsupported reason aur minimum estimated resources dena.

**Complete jab**

- Known unsupported model run submit hone se pehle reject ho.
- Supported model ke liye required providers/capacity aur estimated layers-per-node dikh sake.

### 10. Release aur deployed-version alignment

**Kaam**

- Coordinator aur provider release ke build IDs, Petals runtime digests, capacity protocol version aur optimizer schema versions expose karna.
- Provider update package mein current capacity probe aur Petals runtime source bundle shamil hona verify karna.
- Old provider runtime ko coordinator par stale/incompatible mark karna, aur rebuild/reinstall instructions dena.
- Signed installer/update channel banana; current app installer digitally signed na ho to release process mein signing add karna.

**Complete jab**

- Installed provider version/digest portal/admin se nazar aaye.
- Stale protocol version ko explicit compatibility error mile.
- Release artifact checksum, manifest aur source build ID ek doosre se match karein.

## Recommended delivery phases

### Phase A — current failure aur single-model correctness

Canonical model ID fix provider + coordinator tak deploy karein; ek un-gated Llama architecture adapter select karein; native CPU/GPU capacity probe aur one-node generation validate karein.

**Implementation status (2026-12-21):** Coordinator preflight and Petals runtime adapters now cover BLOOM and Llama config/block layouts. Public `openlm-research/open_llama_3b_v2` is in the model catalogue. Its config preflight and CPU native capacity measurement both passed in the rebuilt Petals image (26 layers, 3200 hidden size, 11 layers measured for the 6 GiB test limit). Invalid capacity records now report the exact mismatch. Capacity protocol is version 2; the provider release build ID is `2026.12.21-llama-capacity2`. The Windows installer ZIP and coordinator image were built locally. This validates architecture/configuration and per-node capacity, but does not yet prove generation across multiple real providers; that remains Phase B. New provider installer still must be published to the release/download channel and installed on remote provider computers before those nodes report protocol 2.

### Phase B — true multi-provider layer split

Do ya zyada providers par distinct contiguous ranges load hon; Petals DHT route se full output bane; plan aur observed route portal mein compare ho.

### Phase C — Sun measured optimization

Fresh compute/memory/network calibration collect ho; `auto` vs baseline decision diagnostics persist ho; real measured end-to-end timing par optimizer evaluate ho.

### Phase D — concurrent requests aur rebalancing

Persistent scheduler code maujood hai, magar default execution mode `ephemeral` hai. Persistent mode ko deliberately enable karke multi-request KV-memory admission, rebalancing aur failure behavior end-to-end verify karna.

### Phase E — broader architecture catalogue

Har architecture adapter ko conformance, resource-probe aur multi-provider validation ke baad catalogue mein enable karein. “Any model” claim sirf us waqt karein jab adapter contract aur validation actually generic coverage de.

## Success criteria for the requested outcome

User ka desired demo tab complete maana ja sakta hai jab:

1. Non-TinyLlama, sharded Hugging Face Llama-family model preflight pass kare.
2. At least do alag providers ke CPU/GPU/RAM measurements optimizer mein use hon.
3. Layer view mein har provider ko alag actual range mile; koi node full model copy karke inference ka credit na le.
4. Petals DHT mein matching model revision ke required blocks discover hon.
5. Sun plan aur baseline plan ke predicted plus measured inference times record hon.
6. Ek provider disconnect test ka result honest ho: alternate route/cache recovery, ya explicit failed/restart-required outcome.
7. Run diagnostics se paper-derived algorithm, adaptation aur any fallback clearly identify ho.

## Scope boundary

“Kisi bhi size ka model” ka matlab yeh nahi ke available providers zaroor usay chala lenge. Model layers supported hon, aggregate capacity aur per-node memory limits pass hon, providers ka network route usable ho, aur required checkpoint/auth access available ho. Is architecture ka kaam compatible models ko available distributed resources mein place/rout karna hai; hardware capacity create karna nahi.
