"""A real Petals swarm on this one computer: real servers, DHT and generation.

Only the model is a stand-in (a small random BLOOM), so timings say nothing
about real providers. Needs the pinned runtime (tools/kaggle/setup.sh); no root,
Docker or internet. Used by the smoke tests of single features.
"""
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

REPO = Path(__file__).resolve().parents[1]
RUNTIME = REPO / "08-provider-node" / "06-petals-runtime"
JOB = "1" * 32
SERVER = """
import json, sys
sys.path.insert(0, sys.argv[2])
import layer_server
layer_server._write_progress = lambda *a, **k: None
layer_server.serve(json.loads(open(sys.argv[1]).read()))
"""


def tiny_bloom(path, layers=4, hidden=64):
    import torch
    from safetensors.torch import save_file
    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import Whitespace
    from transformers import BloomConfig, BloomForCausalLM, PreTrainedTokenizerFast
    from petals.utils.auto_config import AutoDistributedConfig
    torch.manual_seed(123)
    model = BloomForCausalLM(BloomConfig(hidden_size=hidden, n_layer=layers, n_head=4, vocab_size=64,
                                         bos_token_id=1, eos_token_id=2, pad_token_id=0))
    model.config.save_pretrained(path)
    tokenizer = Tokenizer(WordLevel({f"t{i}": i for i in range(64)}, unk_token="t0"))
    tokenizer.pre_tokenizer = Whitespace()
    # No end token: a random model would otherwise stop at a random length.
    PreTrainedTokenizerFast(tokenizer_object=tokenizer, unk_token="t0", bos_token="t1",
                            pad_token="t0").save_pretrained(path)
    prefix = AutoDistributedConfig.from_pretrained(str(path)).block_prefix
    weights = model.state_dict()
    weights.update({prefix + key[len("transformer.h"):]: value
                    for key, value in list(weights.items()) if key.startswith("transformer.h.")})
    # The runtime refuses pickle files. Tied weights must not share memory here.
    save_file({key: value.clone().contiguous() for key, value in weights.items()}, path / "model.safetensors",
              metadata={"format": "pt"})


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class LocalSwarm:
    """`hosts` maps a provider name to the (start, end) blocks it loads."""

    def __init__(self, hosts, layers=4, hidden=64, server_options=None, device="cpu", links=None):
        self.root = Path(tempfile.mkdtemp(prefix="ct-swarm-"))
        self.layers, self.hosts, self.options = layers, dict(hosts), server_options or {}
        self.model, self.hidden = self.root / "model", hidden
        self.device, self.links = device, links  # links: a slow_link.SlowLinks
        self.procs, self.peers, self.prefix = {}, {}, "ct-" + JOB
        self.env = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HOME": str(self.root / "hf"),
                    "PETALS_CACHE": str(self.root / "petals"), "OMP_NUM_THREADS": "1"}

    def __enter__(self):
        import hivemind
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))  # A timeout must not leave servers behind.
        tiny_bloom(self.model, self.layers, self.hidden)
        port = free_port()
        self.dht = hivemind.DHT(host_maddrs=[f"/ip4/127.0.0.1/tcp/{port}"], start=True,
                                use_relay=False, use_auto_relay=False, auto_nat=False, nat_port_map=False)
        self.bootstrap = [f"/ip4/127.0.0.1/tcp/{port}/p2p/{self.dht.peer_id}"]
        try:
            for name in self.hosts:
                self.start(name)
            for name in self.hosts:
                self.wait(name)
        except BaseException:
            self.__exit__()
            raise
        return self

    def start(self, name, blocks=None):
        self.hosts[name] = blocks or self.hosts[name]
        start, end = self.hosts[name]
        port = free_port()
        public = self.links.expose(name, port) if self.links else port
        options = {**self.options.get("*", {}), **self.options.get(name, {})}
        spec = dict(model_id=str(self.model), revision="main", weights=options.pop("weights", "float32"))
        request = dict(job_id=JOB, spec=spec, prefix=self.prefix,
                       stage=dict(node_id=name, start=start, end=end, device=self.device), bootstrap=self.bootstrap,
                       listen_port=port, advertise_maddrs=[f"/ip4/127.0.0.1/tcp/{public}"], transport="direct",
                       **options)
        path = self.root / f"{name}.json"
        path.write_text(json.dumps(request))
        proc = subprocess.Popen([sys.executable, "-c", SERVER, str(path), str(RUNTIME)], env=self.env, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        if self.links:
            self.links.names[proc.pid] = name
        self.procs[name], ready = proc, threading.Event()
        proc.ready, proc.lines = ready, []

        def read():
            for line in proc.stdout:
                proc.lines.append(line)
                if line.startswith("CT_STATUS "):
                    state = json.loads(line[10:])
                    self.peers[name] = state.get("peer_id") or self.peers.get(name)
                    if state.get("status") == "serving":
                        ready.set()
            ready.set()
        threading.Thread(target=read, daemon=True).start()

    def wait(self, name, seconds=120):
        proc = self.procs[name]
        if not proc.ready.wait(seconds) or proc.poll() is not None:
            raise RuntimeError(f"{name} did not start:\n" + "".join(proc.lines[-30:]))

    def kill(self, name):
        """Like pulling the plug: no goodbye to anyone."""
        os.killpg(self.procs.pop(name).pid, signal.SIGKILL)

    def plan(self, *stages):
        return [dict(node_id=n, start=a, end=b, device=self.device, transport="direct", peer_id=self.peers[n])
                for n, a, b in stages]

    def launch(self, plan, prompt="t1 t5 t9", tokens=6, job_id=JOB, **extra):
        """Run generate_job.py exactly as the gateway does; returns (process, request path)."""
        path = self.root / f"{job_id}.request.json"
        for old in self.root.glob(f"{job_id}.*"):
            old.unlink()
        path.write_text(json.dumps(dict(id=job_id, prefix=self.prefix, bootstrap=self.bootstrap, plan=plan,
            spec=dict(model_id=str(self.model), revision="main", prompt=prompt, max_new_tokens=tokens,
                      benchmark=False), **extra)))
        log = (self.root / f"{job_id}.log").open("w")
        return subprocess.Popen([sys.executable, str(RUNTIME / "generate_job.py"), str(path)],
                                env=self.env, stdout=log, stderr=log), path

    def result(self, proc, path, seconds=180):
        proc.wait(seconds)
        name = path.name.split(".")[0]
        outcome = json.loads((self.root / f"{name}.result.json").read_text())
        outcome["log"] = (self.root / f"{name}.log").read_text()
        return outcome

    def generate(self, plan, **options):
        return self.result(*self.launch(plan, **options))

    def progress(self, job_id=JOB):
        try:
            return json.loads((self.root / f"{job_id}.progress.json").read_text())
        except (OSError, ValueError):
            return {}

    def __exit__(self, *_):
        for name in list(self.procs):
            try:
                self.kill(name)
            except ProcessLookupError:
                pass
        self.dht.shutdown()
