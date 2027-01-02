"""Headless ComputeTorrent layer providers for a Linux GPU notebook (Kaggle).

The desktop app runs each Petals worker inside Docker. Notebooks have no Docker,
so this agent runs the same 06-petals-runtime/worker.py as a plain process. It
speaks the same /ws/seeder protocol and only makes outbound connections: the
coordinator over wss://, and layer traffic over its authenticated WSS relay.

One provider is started per GPU, each with its own node identity. The runtime
hardcodes its state folder and port, so every provider runs a private copy of it
with those values rewritten. The repository files are not changed.

Environment: CT_COORDINATOR_URL, CT_ENROLLMENT_TOKEN, and optionally
CT_PROVIDERS (default: one per GPU) and CT_MAX_MINUTES.
"""
import asyncio
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit, urlunsplit

import psutil
import websockets

REPO = Path(__file__).resolve().parents[2]
RUNTIME = REPO / "08-provider-node" / "06-petals-runtime"
sys.path.insert(0, str(REPO / "08-provider-node" / "05-desktop-app-shell"))
from petals_control import NETWORK_REVISION, provider_identity, runtime_digest  # noqa: E402

WORK = Path(os.getenv("CT_WORK_DIR", "/tmp/computetorrent"))
BASE_PORT = 31330
USER_AGENT = "ComputeTorrent-Provider/1.0"


def log(text):
    print(f"[ct-kaggle {time.strftime('%H:%M:%S')}] {text}", flush=True)


def fix_gpu_probe(text):
    """tensor_parallel rejects torch.device("cuda") without an index, so every GPU probe fails.

    Patches only the private copy, so the reported runtime digest stays that of the repository.
    """
    if 'torch.device("cuda:0"' in text:
        return text  # The repository copy already has the fix.
    if text.count("torch.device(device)") != 2:
        raise RuntimeError("capacity_probe.py changed; update fix_gpu_probe in headless_provider.py")
    return text.replace("torch.device(device)", 'torch.device("cuda:0" if device == "cuda" else "cpu")')


def private_runtime(slot, port):
    """Copy the runtime so this provider has its own state folder and Petals port."""
    app, state = slot / "app", slot / "state"
    app.mkdir(parents=True, exist_ok=True)
    state.mkdir(exist_ok=True)
    changes = {"/state/": f"{state}/", '"/app/': f'"{app}/', "31330": str(port),
               "/cache/ct-layers": str(WORK / "cache" / "ct-layers")}
    required = {"worker.py": ["/state/", '"/app/'], "layer_server.py": ["/state/", "31330"],
                "capacity_probe.py": ["/state/"], "relay_transport.py": ["31330"]}
    for source in RUNTIME.glob("*.py"):
        text = source.read_text(encoding="utf-8")
        missing = [old for old in required.get(source.name, []) if old not in text]
        if missing:
            raise RuntimeError(f"{source.name} changed and no longer contains {missing}; update headless_provider.py")
        for old, new in changes.items():
            text = text.replace(old, new)
        if source.name == "capacity_probe.py":
            text = fix_gpu_probe(text)
        (app / source.name).write_text(text, encoding="utf-8")
    return app, state


def read_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def gpu_list():
    """Query the GPUs without holding any of their memory in this process."""
    try:
        lines = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=15, check=True).stdout.splitlines()
        return [(name, int(total), int(free)) for name, total, free in
                ([part.strip() for part in line.split(",")] for line in lines)]
    except (OSError, subprocess.SubprocessError, ValueError):
        return []


def cpu_model():
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return "Kaggle CPU"


class Layers:
    """One Petals worker process, matching PetalsControl's start/stop/status rules."""

    def __init__(self, index):
        self.index, self.port = index, BASE_PORT + 2 * index
        self.proc = None
        self.job_id = self.pool_id = self.signature = None
        self.assignment, self.error = {}, None
        self.app, self.folder = private_runtime(WORK / f"gpu{index}", self.port)

    def env(self):
        return {**os.environ, "CUDA_VISIBLE_DEVICES": str(self.index), "PYTHONUNBUFFERED": "1",
                "HF_HOME": str(WORK / "cache" / "huggingface"),
                "PETALS_CACHE": str(WORK / "cache" / "petals"), "HF_HUB_DISABLE_XET": "1"}

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self, data):
        stage, job_id = data.get("stage", {}), data.get("job_id") or "pool-" + data.get("pool_id", "")
        pool_id = data.get("pool_id") if data.get("persistent") else None
        signature = (pool_id, data.get("spec", {}).get("model_id"), data.get("spec", {}).get("revision"),
                     stage.get("start"), stage.get("end"), stage.get("device"))
        if pool_id and signature == self.signature and self.running():
            return
        self.stop(force=True)
        self.job_id, self.pool_id, self.signature = job_id, pool_id, signature
        self.assignment = {key: stage.get(key) for key in ("start", "end")}
        if not data.get("relay"):
            raise RuntimeError("Coordinator sent no WSS relay lease. A notebook cannot accept incoming "
                               "connections, so set PETALS_RELAY_PUBLIC_URL on the coordinator.")
        for stale in ("status.json", "status.tmp", "slice_progress.json", "layer.log"):
            (self.folder / stale).unlink(missing_ok=True)
        # worker.py replaces these addresses and the bootstrap with the relay's own.
        request = {**data, "network_policy": "relay", "advertise_maddrs": [f"/ip4/127.0.0.1/tcp/{self.port}"],
                   "advertise_port": self.port, "network_revision": NETWORK_REVISION,
                   "runtime_digest": runtime_digest(stage["device"])}
        (self.folder / "request.json").write_text(json.dumps(request))
        self.renew()
        self.proc = subprocess.Popen([sys.executable, str(self.app / "worker.py")], env=self.env(),
                                     start_new_session=True)

    def renew(self):
        if self.job_id:
            (self.folder / "lease").write_text(str(time.time()))

    def fail(self, job_id, error):
        self.job_id, self.error = job_id, str(error)[:1000]

    def stop(self, job_id=None, pool_id=None, force=False):
        if not force:
            if self.pool_id and pool_id != self.pool_id:
                return  # A finished request must not kill a shared persistent pool.
            if not self.pool_id and job_id and job_id != self.job_id:
                return
        if self.running():
            self.proc.terminate()
            try:
                self.proc.wait(20)
            except subprocess.TimeoutExpired:
                pass
        if self.proc:
            # layer_server and p2pd share the worker's process group.
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.proc.wait()
        self.proc = self.job_id = self.pool_id = self.signature = self.error = None
        self.assignment = {}

    def status(self):
        if not self.job_id:
            return {"status": "idle"}
        if self.error:
            return {"job_id": self.job_id, "status": "failed", "error": self.error, **self.assignment}
        self.renew()
        result = read_json(self.folder / "status.json") or {"job_id": self.job_id, "status": "starting",
                                                          **self.assignment}
        if not self.running() and result.get("status") not in {"failed", "stopped"}:
            result.update(status="failed", error=f"Petals worker exited with code {self.proc.returncode}")
        progress = read_json(self.folder / "slice_progress.json")
        total, done = progress.get("total_bytes"), progress.get("downloaded_bytes", 0)
        if progress and result.get("status") in {"loading", "serving"}:
            percent = 100 if result["status"] == "serving" else min(99, int(done * 100 / total)) if total else None
            result["progress"] = {**progress, "phase": result["status"], "percent": percent}
        return result

    async def capacity(self, data, cpu_limit, memory_gb):
        (self.folder / "capacity-request.json").write_text(json.dumps({
            "spec": data["spec"], "device": data.get("device", "cpu"),
            "cpu_limit": cpu_limit, "memory_gb": memory_gb}))
        lease = self.folder / "capacity-lease"
        lease.write_text(str(time.time()))
        proc = await asyncio.create_subprocess_exec(
            sys.executable, str(self.app / "capacity_probe.py"), env=self.env(),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        reading = asyncio.ensure_future(proc.communicate())
        try:
            while not (await asyncio.wait([reading], timeout=10))[0]:
                lease.write_text(str(time.time()))
        finally:
            if proc.returncode is None:
                proc.kill()
        output = (await reading)[0].decode(errors="replace")
        for line in reversed(output.splitlines()):
            if line.startswith("CT_CAPACITY "):
                return json.loads(line[len("CT_CAPACITY "):])
        raise RuntimeError(output.strip()[-900:] or "Capacity probe produced no result")


class Provider:
    def __init__(self, url, enrollment_token, index=0, count=1):
        parsed = urlsplit(url)
        local = parsed.hostname in {"localhost", "127.0.0.1"}
        if parsed.path != "/ws/seeder" or parsed.scheme not in ({"ws", "wss"} if local else {"wss"}):
            raise ValueError("CT_COORDINATOR_URL must look like wss://your-domain/ws/seeder")
        self.url, self.enrollment_token = url, enrollment_token
        self.index = index
        self.layers = Layers(index)
        # Providers in one notebook share its CPU and RAM.
        self.cpu_limit = max(1, ((os.cpu_count() or 2) - 1) // count)
        self.memory_gb = max(1, (int(psutil.virtual_memory().total / 2**30) - 2) // count)
        self.busy_probe = False
        self.measurement = None
        self.socket = None

    def profile(self):
        gpus = gpu_list()
        gpu, total, free = gpus[self.index] if self.index < len(gpus) else (None, 0, 0)
        ram = psutil.virtual_memory()
        disk = shutil.disk_usage(WORK)
        profile = {
            # Same types as the desktop app: RAM in whole GB and VRAM in MB, both numbers.
            "operating_system": "Linux (Kaggle notebook)", "tier": 1 if total >= 8192 else 2,
            "GPU": gpu, "VRAM": total, "CUDA": bool(gpu), "gpu_count": int(bool(gpu)),
            "gpu_devices": [{"name": gpu, "vram_mib": total, "vendor": "NVIDIA"}] if gpu else [],
            "gpu_free_mib": free, "RAM": ram.total // 2**30, "cpu_model": cpu_model(),
            "cpu_cores": os.cpu_count(), "physical_cores": psutil.cpu_count(logical=False),
            "cpu_load_pct": psutil.cpu_percent(interval=None),
            "free_ram_gb": round(min(ram.available / 2**30, self.memory_gb), 1), "memory_limit_gb": self.memory_gb,
            "cpu_limit": self.cpu_limit, "disk_free_gb": round(disk.free / 2**30, 1),
            # The coordinator reads docker_ok as "can run the layer runtime".
            "docker_ok": True, "petals_enabled": True, "petals_protocol_version": 1,
            "petals_image_ready": True, "petals_cuda_ready": bool(gpu),
            "petals_runtime_digest": runtime_digest("cpu"), "petals_cuda_runtime_digest": runtime_digest("cuda"),
            **provider_identity(), "petals": self.layers.status(),
        }
        try:
            net = psutil.net_io_counters()
            now_mono = time.monotonic()
            prev = getattr(self, "_last_net_io", None)
            self._last_net_io = (now_mono, net.bytes_recv, net.bytes_sent)
            if prev is not None:
                dt = max(now_mono - prev[0], 0.1)
                profile["net_rx_bps"] = round(max(0.0, (net.bytes_recv - prev[1]) / dt), 1)
                profile["net_tx_bps"] = round(max(0.0, (net.bytes_sent - prev[2]) / dt), 1)
        except Exception:
            pass
        # The coordinator reads the capacity record from each heartbeat.
        if self.measurement:
            profile["petals_capacity"] = self.measurement
        return profile

    def identity(self):
        saved = WORK / f"gpu{self.index}" / "node.json"
        identity = read_json(saved)
        if identity.get("url") == self.url:
            return identity
        parsed = urlsplit(self.url)
        endpoint = urlunsplit(("https" if parsed.scheme == "wss" else "http", parsed.netloc,
                               "/api/seeders/enroll", "", ""))
        profile = self.profile()
        request = urllib.request.Request(endpoint, method="POST",
            data=json.dumps({"tier": profile["tier"], "profile": profile}).encode(),
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT,
                     "X-Enrollment-Token": self.enrollment_token})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                identity = {**json.loads(response.read(65536)), "url": self.url}
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                raise RuntimeError("Coordinator rejected CT_ENROLLMENT_TOKEN") from exc
            raise
        saved.touch(mode=0o600)
        saved.write_text(json.dumps(identity))
        return identity

    def log(self, text):
        log(f"GPU {self.index}: {text}")

    async def send(self, message):
        await self.socket.send(json.dumps(message))

    async def heartbeat(self, node_id):
        while True:
            profile = self.profile()
            active = profile["petals"].get("status") not in {"idle", "failed", "stopped", "cancelled"}
            await self.send({"type": "heartbeat", "node_id": node_id,
                             "state": "busy" if active or self.busy_probe else "idle", "profile": profile})
            await asyncio.sleep(10)

    async def handle(self, data):
        kind = data.get("type")
        if kind == "petals_capacity":
            self.busy_probe = True
            try:
                measurement = await self.layers.capacity(data, self.cpu_limit, self.memory_gb)
                self.measurement = measurement
                self.log(f"Capacity: {measurement['capacity_layers']} layers on {measurement['device']}")
                await self.send({"type": "petals_capacity_result", "job_id": data["job_id"],
                                 "measurement": measurement, "state": "idle"})
            except Exception as exc:
                self.log(f"Capacity probe failed: {exc}")
                await self.send({"type": "petals_capacity_result", "job_id": data["job_id"],
                                 "error": str(exc)[-1000:]})
            finally:
                self.busy_probe = False
        elif kind == "petals_start":
            stage = data.get("stage", {})
            self.log(f"Assigned layers {stage.get('start')}-{stage.get('end')} of {data.get('spec', {}).get('model_id')}")
            try:
                await asyncio.to_thread(self.layers.start, data)
            except Exception as exc:
                self.log(f"Could not start layers: {exc}")
                self.layers.fail(data.get("job_id"), exc)
        elif kind == "petals_stop":
            await asyncio.to_thread(self.layers.stop, data.get("job_id"), data.get("pool_id"),
                                    bool(data.get("force")))
        elif kind == "task_assign":
            await self.send({"type": "status_update", "state": "failed", "task_id": data.get("task_id"),
                             "chunk_id": data.get("chunk_id"), "reason": "This provider only serves model layers"})

    async def session(self):
        identity = await asyncio.to_thread(self.identity)
        node_id = identity["node_id"]
        headers = {"Authorization": f"Bearer {identity['access_token']}", "User-Agent": USER_AGENT}
        async with websockets.connect(self.url, extra_headers=headers, ping_interval=15, ping_timeout=35,
                                      max_size=100 * 1024 * 1024) as socket:
            self.socket = socket
            profile = self.profile()
            await self.send({"type": "register", "network_mode": "WAN", "node_id": node_id,
                             "tier": profile["tier"], "profile": profile})
            ack = json.loads(await asyncio.wait_for(socket.recv(), 15))
            if ack.get("type") != "register_ack" or ack.get("node_id") != node_id:
                raise RuntimeError("Coordinator did not accept this provider")
            self.log(f"Registered as {node_id} ({profile['GPU'] or 'no GPU'}, {profile['gpu_free_mib']} MiB free)")
            beat = asyncio.create_task(self.heartbeat(node_id))
            try:
                async for message in socket:
                    await self.handle(json.loads(message))
            finally:
                beat.cancel()
                await asyncio.gather(beat, return_exceptions=True)

    async def run(self):
        while True:
            try:
                await self.session()
                self.log("Coordinator closed the connection")
            except websockets.ConnectionClosed as exc:
                if exc.rcvd is not None and exc.rcvd.code == 1008:
                    raise RuntimeError("Coordinator rejected this provider") from exc
                self.log(f"Connection lost: {exc}")
            except (OSError, asyncio.TimeoutError, websockets.InvalidHandshake) as exc:
                self.log(f"Cannot connect: {exc}")
            await asyncio.sleep(10)


async def main():
    url, token = os.environ["CT_COORDINATOR_URL"], os.environ["CT_ENROLLMENT_TOKEN"]
    gpus = len(gpu_list())
    count = int(os.getenv("CT_PROVIDERS") or max(1, gpus))
    if count < 1 or (gpus and count > gpus):
        raise ValueError(f"CT_PROVIDERS={count}, but this machine has {gpus} GPU(s)")
    WORK.mkdir(parents=True, exist_ok=True)
    providers = [Provider(url, token, index, count) for index in range(count)]
    log(f"Starting {count} provider(s)")
    minutes = float(os.getenv("CT_MAX_MINUTES", "0"))
    task = asyncio.gather(*(provider.run() for provider in providers))
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, task.cancel)
    try:
        await asyncio.wait_for(task, minutes * 60 or None)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        log("Stopping")
    finally:
        for provider in providers:
            provider.layers.stop(force=True)


if __name__ == "__main__":
    asyncio.run(main())
