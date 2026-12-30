"""Run tools/kaggle/headless_provider.py against the real Petals gateway and relay.

Real: provider agent, worker, layer server, gateway, WSS relay, distributed
generation. Stand-ins: the coordinator websocket (this script), a self-signed
TLS front, and a tiny random BLOOM checkpoint. CPU only, no internet needed.
CT_PROVIDERS=2 runs two providers with one block each.

Run as root in a disposable Linux environment that has the pinned runtime
(tools/kaggle/setup.sh) plus `cryptography`. It creates /app and /state links.
"""
import asyncio
import json
import os
from pathlib import Path
import signal
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request

import websockets

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(Path(__file__).parent), str(REPO / "08-provider-node" / "06-petals-runtime")]
from smoke_pinned_petals_relay import tls_fixture  # noqa: E402

TOKEN = "smoke-token"
JOB = "1" * 32
COUNT = int(os.getenv("CT_PROVIDERS") or 1)
NODES = [f"seeder-smoke-{i}" for i in range(COUNT)]
SPAN = 2 // COUNT


def tiny_bloom(path):
    import torch
    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import Whitespace
    from transformers import BloomConfig, BloomForCausalLM, PreTrainedTokenizerFast
    from petals.utils.auto_config import AutoDistributedConfig
    torch.manual_seed(123)
    model = BloomForCausalLM(BloomConfig(hidden_size=64, n_layer=2, n_head=4, vocab_size=64,
                                         bos_token_id=1, eos_token_id=2, pad_token_id=0))
    model.save_pretrained(path, safe_serialization=False)
    tokenizer = Tokenizer(WordLevel({f"t{i}": i for i in range(64)}, unk_token="t0"))
    tokenizer.pre_tokenizer = Whitespace()
    PreTrainedTokenizerFast(tokenizer_object=tokenizer, unk_token="t0", bos_token="t1",
                            eos_token="t2", pad_token="t0").save_pretrained(path)
    prefix = AutoDistributedConfig.from_pretrained(str(path)).block_prefix
    weights = model.state_dict()
    weights.update({prefix + key[len("transformer.h"):]: value
                    for key, value in list(weights.items()) if key.startswith("transformer.h.")})
    torch.save(weights, path / "pytorch_model.bin")


def gateway(path, body=None):
    request = urllib.request.Request("http://127.0.0.1:8002" + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=100) as response:
        return json.loads(response.read())


async def forward(reader, writer):
    async def pipe(source, sink):
        try:
            while data := await source.read(65536):
                sink.write(data)
                await sink.drain()
        finally:
            sink.close()
    upstream_reader, upstream_writer = await asyncio.open_connection("127.0.0.1", 8003)
    await asyncio.gather(pipe(reader, upstream_writer), pipe(upstream_reader, writer), return_exceptions=True)


async def main():
    root = Path(tempfile.mkdtemp(prefix="ct-kaggle-smoke-"))
    model = root / "tiny-bloom"
    tiny_bloom(model)
    server_tls, _ = tls_fixture(root)
    os.environ.update(SSL_CERT_FILE=str(root / "cert.pem"), HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                      HF_HOME=str(root / "hf"), PETALS_CACHE=str(root / "petals"))
    spec = {"model_id": str(model), "revision": "main"}
    inboxes = {node: asyncio.Queue() for node in NODES}
    sockets, profiles, registered = {}, {}, asyncio.Event()

    async def coordinator(socket, path):
        assert path == "/ws/seeder"
        node = socket.request_headers["Authorization"].removeprefix("Bearer secret-")
        hello = json.loads(await socket.recv())
        assert hello["type"] == "register" and hello["node_id"] == node, hello
        sockets[node], profiles[node] = socket, hello["profile"]
        await socket.send(json.dumps({"type": "register_ack", "node_id": node}))
        if len(sockets) == COUNT:
            registered.set()
        async for raw in socket:
            await inboxes[node].put(json.loads(raw))

    async def send(node, message):
        await sockets[node].send(json.dumps(message))

    async def until(node, check, seconds, what):
        deadline = time.monotonic() + seconds
        while True:
            message = await asyncio.wait_for(inboxes[node].get(), max(0.1, deadline - time.monotonic()))
            if check(message):
                print("OK", node, what, flush=True)
                return message

    def petals(message):
        state = message.get("profile", {}).get("petals", {})
        assert state.get("status") != "failed", state
        return state

    front = await asyncio.start_server(forward, "127.0.0.1", 9443, ssl=server_tls)
    work = root / "work"
    work.mkdir()
    url = "wss://localhost:9444/ws/seeder"
    for index, node in enumerate(NODES):
        (work / f"gpu{index}").mkdir()
        (work / f"gpu{index}" / "node.json").write_text(
            json.dumps({"url": url, "node_id": node, "access_token": "secret-" + node}))
    Path("/app").is_symlink() and Path("/app").unlink()
    Path("/app").symlink_to(REPO / "08-provider-node" / "06-petals-runtime")
    gateway_log = (root / "gateway.log").open("w")
    gateway_proc = subprocess.Popen([sys.executable, "/app/gateway.py"], stdout=gateway_log, stderr=gateway_log, start_new_session=True,
        env={**os.environ, "COMPUTETORRENT_API_TOKEN": TOKEN, "PETALS_ADVERTISE_HOST": "127.0.0.1",
             "PETALS_JOB_DIR": str(root / "jobs"), "PETALS_IDENTITY_PATH": str(root / "dht.key"),
             "PETALS_RELAY_PUBLIC_URL": "wss://localhost:9443/ws/petals-relay"})
    provider = None
    try:
        async with websockets.serve(coordinator, "127.0.0.1", 9444, ssl=server_tls, max_size=2**24):
            for _ in range(60):
                try:
                    health = await asyncio.to_thread(gateway, "/health")
                    break
                except OSError:
                    await asyncio.sleep(1)
            assert gateway_proc.poll() is None, "Gateway exited; is one already running?"
            assert health["relay_enabled"], health
            provider = subprocess.Popen([sys.executable, str(REPO / "tools" / "kaggle" / "headless_provider.py")],
                env={**os.environ, "CT_COORDINATOR_URL": url, "CT_ENROLLMENT_TOKEN": "unused",
                     "CT_WORK_DIR": str(work), "CT_PROVIDERS": str(COUNT)})
            await asyncio.wait_for(registered.wait(), 60)
            print("OK registered", COUNT, flush=True)
            plan, leases, states = [], {}, {}
            for index, node in enumerate(NODES):
                await send(node, {"type": "petals_capacity", "job_id": JOB, "spec": spec,
                                  "device": "cuda" if profiles[node]["CUDA"] else "cpu"})
                result = await until(node, lambda m: m["type"] == "petals_capacity_result", 120, "capacity probe")
                assert result["measurement"]["capacity_layers"] == 2, result
                device = result["measurement"]["device"]
                plan.append({"node_id": node, "start": index * SPAN, "end": (index + 1) * SPAN, "device": device})
            for stage in plan:
                node = stage["node_id"]
                leases[node] = await asyncio.to_thread(gateway, "/routes", {"job_id": JOB, "node_id": node})
                await send(node, {"type": "petals_start", "job_id": JOB, "spec": spec, "prefix": "ct-" + JOB,
                                  "stage": stage, "bootstrap": health["bootstrap"], "relay": leases[node],
                                  "network_policy": "auto"})
            for stage in plan:
                node = stage["node_id"]
                beat = await until(node, lambda m: m["type"] == "heartbeat" and petals(m).get("status") == "serving",
                                   240, f"serving blocks {stage['start']}-{stage['end']}")
                states[node] = beat["profile"]["petals"]
                assert states[node]["transport"] == "wss", states[node]
                stage["peer_id"] = states[node]["peer_id"]
                proof = await asyncio.to_thread(gateway, "/routes/probe",
                                                {"id": leases[node]["id"], "peer_id": stage["peer_id"]})
                assert proof["status"] == "verified", proof
                print("OK", node, "relay probe", proof["probe_mode"], flush=True)
            await asyncio.to_thread(gateway, "/jobs", {"id": JOB, "bootstrap": health["bootstrap"],
                "prefix": "ct-" + JOB, "spec": {**spec, "prompt": "t1 t5 t9", "max_new_tokens": 3, "benchmark": False},
                "plan": plan})
            for _ in range(180):
                outcome = await asyncio.to_thread(gateway, "/jobs/" + JOB)
                if outcome.get("status") in {"completed", "failed"}:
                    break
                await asyncio.sleep(1)
            print("JOB RESULT", outcome.get("status"), outcome.get("result"), "providers",
                  outcome.get("metrics", {}).get("provider_count"))
            assert outcome.get("status") == "completed", outcome.get("gateway_log_tail")
            for node in NODES:
                while not inboxes[node].empty():
                    inboxes[node].get_nowait()
                await send(node, {"type": "petals_stop", "job_id": JOB})
                await until(node, lambda m: m["type"] == "heartbeat" and petals(m).get("status") == "idle", 90,
                            "released")
    finally:
        for proc in (provider, gateway_proc):
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(30)
                except subprocess.TimeoutExpired:
                    proc.kill()
        try:
            os.killpg(gateway_proc.pid, signal.SIGKILL)  # p2pd shares the gateway's group.
        except ProcessLookupError:
            pass
        front.close()
        print("logs in", root)


if __name__ == "__main__":
    asyncio.run(main())
