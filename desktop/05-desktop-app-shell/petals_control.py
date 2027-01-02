"""Desktop-owned Petals containers. Only local, operator-built runtime images."""
import ipaddress
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import time
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

sys.path.append(str(Path(__file__).resolve().parent))  # Tools and tests load this file by its path.
import rent_limits  # noqa: E402

CPU_IMAGE = "computetorrent-petals:local"
CUDA_IMAGE = "computetorrent-petals:cuda-local"
NETWORK_REVISION = 2
PROVIDER_BUILD = "2026.12.31-newdesign1"
DIGEST_LABEL = "computetorrent.runtime.digest"
RUNTIME_DIR = (Path(__file__).resolve().parents[1] / "06-petals-runtime" if not getattr(sys, "frozen", False)
               else Path(sys._MEIPASS) / "petals-runtime")
if not RUNTIME_DIR.is_dir() and not getattr(sys, "frozen", False):
    # The compatibility desktop tree shares the canonical runtime recipe.
    RUNTIME_DIR = Path(__file__).resolve().parents[2] / "08-provider-node" / "06-petals-runtime"


def provider_identity():
    return {"petals_network_revision": NETWORK_REVISION, "petals_provider_build": PROVIDER_BUILD,
            "petals_relay_protocol": 1, "petals_capacity_protocol": 2,
            "petals_weight_formats": {"cpu": ["float32", "bfloat16"],
                                      "cuda": ["float32", "bfloat16", "float16", "int8", "nf4"]}}


@lru_cache(maxsize=2)
def runtime_digest(device="cpu"):
    """Identify immutable bundled runtime sources once per application process."""
    if device not in {"cpu", "cuda"}:
        raise ValueError("Choose CPU or CUDA runtime")
    names = ["Dockerfile" if device == "cpu" else "Dockerfile.cuda", "requirements-petals.txt"]
    names += sorted(path.name for path in RUNTIME_DIR.glob("*.py"))
    if "worker.py" not in names:
        raise RuntimeError("Bundled Petals worker is missing; reinstall the latest provider app")
    digest = hashlib.sha256()
    for name in names:
        path = RUNTIME_DIR / name
        if not path.is_file():
            raise RuntimeError("Bundled Petals runtime recipe is missing; reinstall the latest provider app")
        digest.update(name.encode("utf-8") + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def command(args, timeout=20):
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout or "Docker command failed")[-700:])
    return result.stdout.strip()


def compute_stage_progress(
    *,
    phase: str,
    downloaded_bytes: int,
    expected_bytes: int,
    weights_bytes: int = 0,
    cached_bytes: int = 0,
    speed_bps: int = 0,
    expected_shards=None,
    sharded: bool = False,
    log_tail=None,
    job_id=None,
    download_mode=None,
    assigned_layer_bytes=None,
    whole_shard_bytes=None,
    fallback_reason=None,
):
    """Build backward-compatible per-stage download progress from actual bytes."""
    total = int(expected_bytes) if int(expected_bytes or 0) > 0 else int(weights_bytes or 0)
    dl = max(0, int(downloaded_bytes or 0))
    cached = max(0, min(dl, int(cached_bytes or 0)))
    if phase == "serving":
        pct = 100
        if total > 0 and dl < total:
            dl = total
    elif total > 0:
        pct = min(99, max(0, int((dl * 100) / total))) if dl > 0 else 0
    else:
        pct = None
    from_cache = bool(total > 0 and cached >= total)
    payload = {
        "phase": phase,
        "downloaded_bytes": dl,
        "total_bytes": total or None,
        "percent": pct,
        "speed_bps": max(0, int(speed_bps or 0)),
        "log_tail": list(log_tail or []),
        "updated_at": int(time.time()),
    }
    if job_id:
        payload["job_id"] = job_id
    if download_mode:
        payload["download_mode"] = download_mode
    if isinstance(assigned_layer_bytes, int) and assigned_layer_bytes > 0:
        payload["assigned_layer_bytes"] = assigned_layer_bytes
    if isinstance(whole_shard_bytes, int) and whole_shard_bytes > 0:
        payload["whole_shard_bytes"] = whole_shard_bytes
    if fallback_reason:
        payload["fallback_reason"] = str(fallback_reason)[:300]
    if expected_shards:
        payload["expected_shards"] = list(expected_shards)
    if sharded:
        payload["sharded"] = True
    if cached > 0 or from_cache:
        payload["cached_bytes"] = cached
        payload["from_cache"] = from_cache
    return payload


def _write_lease(path: Path) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(str(time.time()), encoding="utf-8")
    tmp.replace(path)


class PetalsControl:
    def __init__(self, root, host_port=31330):
        self.root = Path(root) / "petals"
        self.root.mkdir(parents=True, exist_ok=True)
        self.host_port = int(host_port)
        if not 1024 <= self.host_port <= 65535:
            raise ValueError("Petals host port must be between 1024 and 65535")
        self.job_id = None
        self.pool_id = None
        self.persistent = False
        self.pool_spec = None
        self.container = None
        self.phase = "idle"
        self.failure_status = None
        self.assignment = {}
        self._dl_probe = {}
        self.capacity_job_id = None
        self.gpu_limit_mib = None  # None: no limit was chosen. 0: the GPU is not rented.
        self.rent = None  # Result of checking the running container against the rented limits.

    def _validated_image_id(self, device):
        expected = runtime_digest(device)
        image = CPU_IMAGE if device == "cpu" else CUDA_IMAGE
        try:
            info = json.loads(command(["docker", "image", "inspect", image, "--format", "{{json .}}"], timeout=3))
            labels = info.get("Config", {}).get("Labels") or {}
            if labels.get(DIGEST_LABEL) == expected and info.get("Id"):
                return info["Id"]
        except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired):
            pass
        return None

    def capabilities(self):
        result = {**provider_identity(), "petals_image_ready": False, "petals_cuda_ready": False}
        for device, flag, key in (("cpu", "petals_image_ready", "petals_runtime_digest"),
                                  ("cuda", "petals_cuda_ready", "petals_cuda_runtime_digest")):
            try:
                result[key] = runtime_digest(device)
                result[flag] = bool(self._validated_image_id(device))
            except RuntimeError:
                pass
        return result

    def install_runtime(self, device="cpu", progress=None):
        if device not in {"cpu", "cuda"}:
            raise ValueError("Choose CPU or CUDA runtime")
        dockerfile = RUNTIME_DIR / ("Dockerfile" if device == "cpu" else "Dockerfile.cuda")
        image = CPU_IMAGE if device == "cpu" else CUDA_IMAGE
        if not dockerfile.is_file():
            raise RuntimeError("Bundled Petals runtime recipe is missing; reinstall the latest provider app")
        digest = runtime_digest(device)
        if progress:
            progress(f"Building the {device.upper()} Petals runtime; Docker is downloading dependencies")
        result = subprocess.run(["docker", "build", "--progress=plain", "--label", f"{DIGEST_LABEL}={digest}",
            "-f", str(dockerfile), "-t", image, str(RUNTIME_DIR)],
            capture_output=True, text=True, timeout=3600,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            raise RuntimeError((result.stderr or result.stdout or "Docker image build failed")[-1200:])
        image_id = self._validated_image_id(device)
        if not image_id:
            raise RuntimeError("Petals runtime build did not produce the expected source revision")
        return image_id

    def measure_capacity(self, data, cpu_limit, memory_gb):
        job_id = data.get("job_id", "")
        if not re.fullmatch(r"[a-f0-9]{32}", job_id):
            raise ValueError("Invalid capacity-probe job")
        device = data.get("device", "cpu")
        if device not in {"cpu", "cuda"}:
            raise ValueError("Invalid capacity-probe device")
        self._require_rented(device)
        image = self._validated_image_id(device) or self.install_runtime(device)
        folder = self.root / job_id
        folder.mkdir(exist_ok=True)
        (folder / "capacity-request.json").write_text(json.dumps({
            "spec": data["spec"], "device": device, "cpu_limit": cpu_limit, "memory_gb": memory_gb,
            **self._vram_request(device)}))
        self.capacity_job_id = job_id
        _write_lease(folder / "capacity-lease")
        name = "ct-capacity-" + job_id[:12] + "-" + hashlib.sha256(str(self.root).encode()).hexdigest()[:8]
        args = ["docker", "run", "--rm", "--name", name, "--memory", f"{memory_gb}g", "--memory-swap", f"{memory_gb}g",
                "--cpus", str(cpu_limit), "--pids-limit", "256", "--init",
                "--security-opt", "no-new-privileges", "--cap-drop", "ALL", "--cap-add", "DAC_OVERRIDE", "-e", f"OMP_NUM_THREADS={cpu_limit}",
                "--mount", f"type=bind,source={folder.resolve()},target=/state",
                "-v", "computetorrent-petals-cache:/cache",
                "-v", f"{str((RUNTIME_DIR / 'layer_server.py').resolve())}:/app/layer_server.py:ro",
                "-v", f"{str((RUNTIME_DIR / 'relay_transport.py').resolve())}:/app/relay_transport.py:ro"]
        if device == "cuda":
            args += ["--gpus", "device=0"]
        args += ["--entrypoint", "python", image, "/app/capacity_probe.py"]
        try:
            output = command(args, timeout=3600)
            record = next(line[12:] for line in reversed(output.splitlines()) if line.startswith("CT_CAPACITY "))
            return json.loads(record)
        finally:
            self.capacity_job_id = None
            try:
                command(["docker", "rm", "-f", name], timeout=15)
            except Exception:
                pass

    def _require_rented(self, device):
        if device == "cuda" and self.gpu_limit_mib == 0:
            raise RuntimeError("The GPU of this provider is not rented out")

    def _vram_request(self, device):
        return {"vram_limit_mib": self.gpu_limit_mib} if device == "cuda" and self.gpu_limit_mib else {}

    def _verify_rent(self, cpu_limit, memory_gb, device):
        """Stop the new container unless it has exactly the limits the user confirmed."""
        self.rent = None
        gpu = self.gpu_limit_mib if device == "cuda" else 0
        try:
            checked = rent_limits.check_container(command, self.container, cpu_limit, memory_gb, device == "cuda")
        except rent_limits.RentMismatch as exc:
            self._reject_rent(exc)
            raise
        self.rent = {"ok": True, **checked, "gpu_mib": gpu or 0, "gpu_checked": not gpu,
                     "text": "Verified: " + rent_limits.limits_text(cpu_limit, memory_gb)
                     + (". The GPU memory limit is checked while the model loads." if gpu else "")}

    def _reject_rent(self, error):
        self.rent = {"ok": False, "text": str(error)}
        try:
            command(["docker", "rm", "-f", self.container], timeout=15)
        except Exception:
            pass

    def _check_vram(self, folder, serving):
        """The GPU memory cap is applied by the layer server, so it is proved after the start."""
        rent = self.rent
        if not rent or not rent["ok"] or rent["gpu_checked"]:
            return
        try:
            record = json.loads((folder / "vram.json").read_text())
        except (OSError, ValueError):
            record = {} if not serving else {"limit_mib": None}
        if rent_limits.check_vram(record, rent["gpu_mib"]):
            rent.update(gpu_checked=True, text="Verified: " + rent_limits.limits_text(
                rent["cpu"], rent["ram_gb"], rent["gpu_mib"]))

    def usage(self):
        """What the running job uses right now, or None when nothing runs."""
        container, rent = self.container, self.rent
        if not container or not rent or not rent["ok"]:
            return None
        try:
            result = rent_limits.parse_stats(command(
                ["docker", "stats", "--no-stream", "--format", "{{json .}}", container], timeout=10))
        except Exception:
            return None
        if rent["gpu_mib"]:
            folder = self.root / (f"pool-{self.pool_id}" if self.persistent and self.pool_id else str(self.job_id))
            try:
                result["gpu_mib"] = int(json.loads((folder / "vram.json").read_text())["used_mib"])
            except (OSError, ValueError, KeyError, TypeError):
                pass
        return result

    def _is_container_running(self):
        if not self.container:
            return False
        try:
            running = command(["docker", "inspect", self.container, "--format", "{{.State.Running}}"], timeout=4)
            return running.lower() == "true"
        except Exception:
            return False

    def ensure_pool(self, data, coordinator_url, cpu_limit, memory_gb):
        """Idempotently ensure a persistent model-pool container is running."""
        pool_id = data.get("pool_id", "")
        if not re.fullmatch(r"[a-f0-9]{16}", pool_id):
            raise ValueError("Invalid persistent pool ID")
        spec, stage = data.get("spec", {}), data.get("stage", {})
        expected_prefix = "ct-pool-" + pool_id
        if data.get("prefix") != expected_prefix:
            raise ValueError("Invalid persistent pool DHT namespace")
        pool_sig = (
            pool_id,
            spec.get("model_id"),
            spec.get("revision"),
            stage.get("start"),
            stage.get("end"),
            stage.get("device"),
            expected_prefix,
        )
        if (
            self.persistent
            and self.pool_spec == pool_sig
            and self.failure_status is None
            and self._is_container_running()
        ):
            folder = self.root / f"pool-{pool_id}"
            if folder.is_dir():
                _write_lease(folder / "lease")
            return {"status": "reused", "pool_id": pool_id, "container": self.container}
        self.stop(force=True)
        self.job_id = data.get("job_id") or ("pool-" + pool_id)
        self.pool_id = pool_id
        self.persistent = True
        self.pool_spec = pool_sig
        self.phase = "preparing_runtime"
        self.assignment = {key: stage.get(key) for key in ("start", "end")}
        try:
            self._start(data, coordinator_url, cpu_limit, memory_gb, persistent=True, pool_id=pool_id)
        except Exception as exc:
            self.fail_job(self.job_id, str(exc))
            raise
        return {"status": "started", "pool_id": pool_id, "container": self.container}

    def start(self, data, coordinator_url, cpu_limit, memory_gb):
        if data.get("persistent"):
            return self.ensure_pool(data, coordinator_url, cpu_limit, memory_gb)
        job_id = data.get("job_id", "")
        if not re.fullmatch(r"[a-f0-9]{32}", job_id):
            raise ValueError("Invalid layer job ID")
        self.stop(force=True)
        self.job_id = job_id
        self.pool_id = None
        self.persistent = False
        self.pool_spec = None
        self.phase = "preparing_runtime"
        self.assignment = {key: data.get("stage", {}).get(key) for key in ("start", "end")}
        try:
            self._start(data, coordinator_url, cpu_limit, memory_gb)
        except Exception as exc:
            self.fail_job(job_id, str(exc))
            raise

    def _start(self, data, coordinator_url, cpu_limit, memory_gb, *, persistent=False, pool_id=None):
        job_id = data["job_id"]
        spec, stage = data.get("spec", {}), data.get("stage", {})
        if not spec.get("model_id"):
            raise ValueError("model_id is required")
        if stage.get("device") not in {"cpu", "cuda"} or not 0 <= stage.get("start", -1) < stage.get("end", -1):
            raise ValueError("Invalid block assignment")
        self._require_rented(stage["device"])
        expected_prefix = ("ct-pool-" + pool_id) if persistent else ("ct-" + job_id)
        if data.get("prefix") != expected_prefix:
            raise ValueError("Invalid job namespace")
        if not isinstance(data.get("bootstrap"), list) or not data["bootstrap"]:
            raise ValueError("Missing DHT bootstrap")
        node_suffix = hashlib.sha256(stage["node_id"].encode()).hexdigest()[:8]
        if persistent:
            self.container = "ct-pool-" + pool_id[:10] + "-" + node_suffix
            folder = self.root / f"pool-{pool_id}"
        else:
            self.container = "ct-layer-" + job_id[:10] + "-" + node_suffix
            folder = self.root / job_id
        folder.mkdir(exist_ok=True)
        for stale_file in ("status.json", "status.tmp", "slice_progress.json", "vram.json"):
            try:
                (folder / stale_file).unlink()
            except OSError:
                pass
        parsed_coordinator = urlsplit(coordinator_url)
        coordinator_host = parsed_coordinator.hostname
        coordinator_ip = None
        try:
            coordinator_ip = ipaddress.ip_address(socket.gethostbyname(coordinator_host))
        except (OSError, ValueError):
            pass
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect((coordinator_host, parsed_coordinator.port or (443 if parsed_coordinator.scheme == "wss" else 80)))
            address = route.getsockname()[0]
        same_host = bool(coordinator_ip and (coordinator_ip.is_loopback or str(coordinator_ip) == address))
        # Docker Desktop publishes the host port. Loopback is fine only when
        # all peers use the coordinator's host networking path.
        if ipaddress.ip_address(address).is_loopback:
            advertised_address = None
            if same_host:
                for peer in data.get("bootstrap", []):
                    match = re.match(r"^/ip4/([^/]+)/tcp/", peer)
                    if not match:
                        continue
                    try:
                        candidate = ipaddress.IPv4Address(match.group(1))
                    except ValueError:
                        continue
                    if not (candidate.is_loopback or candidate.is_unspecified or candidate.is_multicast):
                        advertised_address = str(candidate)
                        break
            address = advertised_address or socket.gethostbyname(socket.gethostname())
        bootstrap = []
        # host.docker.internal resolves to the local Windows host from inside
        # Docker Desktop. Add it only on the coordinator PC itself; on a remote
        # volunteer PC it would point back to that volunteer and break DHT join.
        is_lan = False
        if coordinator_ip:
            is_lan = coordinator_ip.is_private or coordinator_ip.is_loopback
        else:
            try:
                resolved = socket.gethostbyname(coordinator_host)
                is_lan = ipaddress.ip_address(resolved).is_private or ipaddress.ip_address(resolved).is_loopback
            except Exception:
                pass

        if not same_host:
            dht_target_ip = None
            for b_peer in data.get("bootstrap", []):
                match = re.search(r"/(?:ip4|dns4)/([^/]+)/tcp/31331", b_peer)
                if match:
                    dht_target_ip = match.group(1)
                    break
            target_to_check = dht_target_ip or (str(coordinator_ip) if coordinator_ip and not coordinator_ip.is_loopback else coordinator_host)
            if target_to_check and is_lan:
                try:
                    with socket.create_connection((target_to_check, 31331), timeout=5):
                        pass
                except OSError as exc:
                    if not data.get("relay"):
                        raise RuntimeError(
                            f"Cannot reach coordinator DHT bootstrap at {target_to_check}:31331. "
                            "Check the LAN firewall or configure the authenticated WSS relay."
                        ) from exc
        for peer in data.get("bootstrap", []):
            if not same_host:
                peer = re.sub(r"^/dns4/host\.docker\.internal(?=/tcp/)", f"/ip4/{coordinator_ip}", peer)
            if same_host and "/tcp/31331" in peer:
                internal_peer = re.sub(r"^/ip4/[^/]+/tcp/31331", "/dns4/host.docker.internal/tcp/31331", peer)
                if internal_peer not in bootstrap:
                    bootstrap.append(internal_peer)
            if peer not in bootstrap:
                bootstrap.append(peer)

        advertise = [f"/ip4/{address}/tcp/{self.host_port}"]
        if same_host:
            advertise.append(f"/dns4/host.docker.internal/tcp/{self.host_port}")
        data = {**data, "bootstrap": bootstrap, "advertise_maddrs": advertise,
                "advertise_host": address, "advertise_port": self.host_port,
                "network_revision": NETWORK_REVISION, "runtime_digest": runtime_digest(stage["device"]),
                **self._vram_request(stage["device"])}
        (folder / "request.json").write_text(json.dumps(data))
        _write_lease(folder / "lease")
        target_image = self._validated_image_id(stage["device"])
        if not target_image:
            target_image = self.install_runtime(stage["device"])
        self.phase = "starting_container"
        try:
            command(["docker", "rm", "-f", self.container], timeout=10)
        except Exception:
            pass
        args = ["docker", "run", "-d", "--name", self.container,
                "--label", "computetorrent.role=layer-provider", "--memory", f"{memory_gb}g", "--memory-swap", f"{memory_gb}g",
                "--cpus", str(cpu_limit), "--pids-limit", "256", "--shm-size", "1g",
                "--init", "--security-opt", "no-new-privileges", "--cap-drop", "ALL", "--cap-add", "DAC_OVERRIDE",
                "-e", f"OMP_NUM_THREADS={cpu_limit}", "-p", f"{self.host_port}:31330", "--dns", "8.8.8.8", "--dns", "1.1.1.1",
                "--mount", f"type=bind,source={folder.resolve()},target=/state",
                "-v", "computetorrent-petals-cache:/cache",
                "-v", f"{str((RUNTIME_DIR / 'layer_server.py').resolve())}:/app/layer_server.py:ro",
                "-v", f"{str((RUNTIME_DIR / 'relay_transport.py').resolve())}:/app/relay_transport.py:ro",
                "-v", f"{str((RUNTIME_DIR / 'worker.py').resolve())}:/app/worker.py:ro"]
        if same_host:
            args += ["--add-host", "host.docker.internal:host-gateway"]
        if stage["device"] == "cuda":
            args += ["--gpus", "device=0"]
        args += [target_image, "python", "/app/worker.py"]
        # Building a first runtime can take an hour; start the worker with a fresh lease.
        _write_lease(folder / "lease")
        command(args, timeout=60)
        self._verify_rent(cpu_limit, memory_gb, stage["device"])
        self.phase = "loading_model"

    def fail_job(self, job_id, error):
        """Keep launch failures visible until the coordinator acknowledges or retries."""
        self.job_id = job_id
        self.phase = "failed"
        self.failure_status = {"job_id": job_id, "status": "failed", "error": str(error)[:1000], **self.assignment}
        if isinstance(job_id, str) and re.fullmatch(r"[a-f0-9]{32}", job_id):
            try:
                folder = self.root / job_id
                folder.mkdir(exist_ok=True)
                (folder / "status.json").write_text(json.dumps(self.failure_status), encoding="utf-8")
            except OSError:
                pass  # Preserve the original error in heartbeats even if disk writes fail.

    def status(self, renew=True):
        capacity_job = self.capacity_job_id
        if capacity_job:
            if renew:
                _write_lease(self.root / capacity_job / "capacity-lease")
            return {"job_id": capacity_job, "status": "profiling_capacity"}
        if not self.job_id:
            return {"status": "idle"}
        if self.failure_status:
            return dict(self.failure_status)
        folder = self.root / (f"pool-{self.pool_id}" if self.persistent and self.pool_id else self.job_id)
        if renew:
            _write_lease(folder / "lease")
        if self.phase in {"preparing_runtime", "starting_container"}:
            return {"job_id": self.job_id, "status": self.phase, **self.assignment}
        result = {"job_id": self.job_id, "status": "starting"}
        try:
            path = folder / "status.json"
            if path.exists():
                result = json.loads(path.read_text())
            running = command(["docker", "inspect", self.container, "--format", "{{.State.Running}}"])
            if running.lower() != "true":
                if result.get("error") and "inspect provider layer log" not in result["error"]:
                    result["status"] = "failed"
                    return result
                oom = command(["docker", "inspect", self.container, "--format", "{{.State.OOMKilled}}"], timeout=8)
                if oom.lower() == "true":
                    result.update(status="failed", error="Provider Docker memory limit exceeded (OOM). Reduce assigned layers or increase the provider RAM limit.")
                    return result
                tail = command(["docker", "logs", "--tail", "80", self.container], timeout=8)
                (folder / "container.log").write_text(tail[-16000:], encoding="utf-8")
                last = tail.strip().splitlines()[-1] if tail.strip() else "No stderr retained"
                result.update(status="failed", error="Petals layer container stopped: " + last[-1200:])
            self._check_vram(folder, result.get("status") == "serving")
        except rent_limits.RentMismatch as exc:
            self._reject_rent(exc)
            self.fail_job(self.job_id, str(exc))
            return dict(self.failure_status)
        except Exception as exc:
            result.update(status="failed", error=result.get("error") or str(exc)[:1000])
            return result
        log_tail = []
        layer_log_file = folder / "layer.log"
        if layer_log_file.is_file():
            try:
                log_tail = [ln[-260:] for ln in layer_log_file.read_text(errors="replace").splitlines() if ln.strip()][-35:]
            except OSError:
                log_tail = []
        status_name = result.get("status")
        if status_name in {"connecting", "loading", "starting", "serving"}:
            weights_bytes = 0
            expected_bytes = 0
            assigned_layer_bytes = None
            whole_shard_bytes = 0
            download_mode = None
            expected_shards = []
            expected_shard_sizes = {}
            sharded = False
            model_id = None
            req_file = folder / "request.json"
            if req_file.is_file():
                try:
                    req_data = json.loads(req_file.read_text(encoding="utf-8"))
                    spec = req_data.get("spec") or {}
                    stage_data = req_data.get("stage") or {}
                    model_id = spec.get("model_id")
                    weights_bytes = int(spec.get("weights_bytes") or 0)
                    expected_bytes = int(stage_data.get("expected_bytes") or 0)
                    raw_assigned = stage_data.get("assigned_layer_bytes")
                    if isinstance(raw_assigned, int) and raw_assigned > 0:
                        assigned_layer_bytes = raw_assigned
                    whole_shard_bytes = int(stage_data.get("whole_shard_bytes") or 0)
                    download_mode = stage_data.get("download_mode")
                    raw_shards = stage_data.get("expected_shards")
                    if isinstance(raw_shards, list):
                        expected_shards = [str(s) for s in raw_shards if isinstance(s, str) and s]
                    raw_sizes = stage_data.get("expected_shard_sizes")
                    if isinstance(raw_sizes, dict):
                        expected_shard_sizes = {str(k): int(v) for k, v in raw_sizes.items() if isinstance(k, str) and int(v or 0) > 0}
                    sharded = bool(stage_data.get("sharded"))
                except Exception:
                    pass
            if status_name == "connecting":
                target_bytes = (
                    assigned_layer_bytes
                    if download_mode == "layer_slice" and assigned_layer_bytes
                    else (expected_bytes or whole_shard_bytes or weights_bytes or None)
                )
                connecting_payload = {
                    "job_id": self.job_id,
                    "phase": "connecting",
                    "downloaded_bytes": None,
                    "total_bytes": target_bytes,
                    "percent": None,
                    "speed_bps": 0,
                    "log_tail": log_tail,
                    "updated_at": int(time.time()),
                }
                if download_mode:
                    connecting_payload["download_mode"] = download_mode
                if assigned_layer_bytes:
                    connecting_payload["assigned_layer_bytes"] = assigned_layer_bytes
                if whole_shard_bytes:
                    connecting_payload["whole_shard_bytes"] = whole_shard_bytes
                if result.get("connect_step"):
                    connecting_payload["connect_step"] = result["connect_step"]
                result["progress"] = connecting_payload
                return result
            slice_progress_file = folder / "slice_progress.json"
            slice_data = None
            slice_fallback_reason = None
            if slice_progress_file.is_file():
                try:
                    candidate = json.loads(slice_progress_file.read_text(encoding="utf-8"))
                    if isinstance(candidate, dict) and candidate.get("job_id") == self.job_id:
                        if candidate.get("mode") == "whole_shard":
                            download_mode = "whole_shard"
                            slice_fallback_reason = candidate.get("fallback_reason")
                            if whole_shard_bytes > 0:
                                expected_bytes = whole_shard_bytes
                        elif int(candidate.get("total_bytes") or 0) > 0:
                            slice_data = candidate
                except Exception:
                    slice_data = None
            if slice_data is not None:
                slice_files = slice_data.get("layer_files")
                slice_total = int(slice_data.get("total_bytes") or 0)
                result["progress"] = compute_stage_progress(
                    phase=status_name,
                    downloaded_bytes=int(slice_data.get("downloaded_bytes") or 0),
                    expected_bytes=slice_total,
                    weights_bytes=weights_bytes,
                    cached_bytes=int(slice_data.get("cached_bytes") or 0),
                    speed_bps=int(slice_data.get("speed_bps") or 0),
                    expected_shards=slice_files if isinstance(slice_files, list) else expected_shards,
                    sharded=True,
                    log_tail=log_tail,
                    job_id=self.job_id,
                    download_mode="layer_slice",
                    assigned_layer_bytes=slice_total,
                    whole_shard_bytes=whole_shard_bytes or None,
                )
            else:
                probe = self._dl_probe if isinstance(getattr(self, "_dl_probe", None), dict) and self._dl_probe.get("job_id") == self.job_id else {
                    "job_id": self.job_id, "ts": 0.0, "bytes": 0, "speed_bps": 0, "cached_bytes": None
                }
                now_mono = time.monotonic()
                should_probe = (status_name in {"loading", "starting"} and now_mono - probe.get("ts", 0.0) >= 6.0) or (
                    status_name == "serving" and probe.get("cached_bytes") is None
                )
                effective_expected = (
                    whole_shard_bytes
                    if download_mode == "whole_shard" and whole_shard_bytes > 0
                    else (assigned_layer_bytes if download_mode == "layer_slice" and assigned_layer_bytes else expected_bytes)
                )
                if model_id and self.container and should_probe:
                    slug = "models--" + str(model_id).replace("/", "--")
                    if expected_shards:
                        # Measure only the assigned shard files (following HF symlinks to blobs)
                        # and fall back to checking partial .incomplete blobs belonging to the repo.
                        py_probe = (
                            "import pathlib; "
                            f"s={slug!r}; names={expected_shards!r}; seen=set(); total=0; "
                            "for r in ('/cache/huggingface/hub','/cache/petals'):\n"
                            "  sn=pathlib.Path(r)/s/'snapshots'\n"
                            "  if sn.is_dir():\n"
                            "    for name in names:\n"
                            "      for f in sn.glob('*/'+name):\n"
                            "        try:\n"
                            "          rp=str(f.resolve())\n"
                            "          if rp not in seen:\n"
                            "            seen.add(rp); total+=f.stat().st_size\n"
                            "        except OSError: pass\n"
                            "if total==0:\n"
                            "  for r in ('/cache/huggingface/hub','/cache/petals'):\n"
                            "    bd=pathlib.Path(r)/s/'blobs'\n"
                            "    if bd.is_dir():\n"
                            "      for f in bd.iterdir():\n"
                            "        try:\n"
                            "          if f.is_file(): total+=f.stat().st_size\n"
                            "        except OSError: pass\n"
                            "print(total)"
                        )
                    else:
                        py_probe = (
                            "import pathlib; "
                            f"s={slug!r}; "
                            "print(sum(f.stat().st_size for r in ('/cache/petals','/cache/huggingface/hub') "
                            "for d in [pathlib.Path(r)/s/'blobs'] if d.is_dir() "
                            "for f in d.iterdir() if f.is_file()))"
                        )
                    try:
                        out = command(["docker", "exec", self.container, "python", "-c", py_probe], timeout=4)
                        new_bytes = int((out or "0").strip().splitlines()[-1])
                        if effective_expected > 0 and expected_shards:
                            new_bytes = min(new_bytes, effective_expected)
                        initial_cached = probe.get("cached_bytes")
                        if initial_cached is None:
                            initial_cached = new_bytes
                        dt = max(now_mono - probe["ts"], 1.0) if probe.get("ts") else 0.0
                        speed_bps = max(0, int((new_bytes - probe.get("bytes", 0)) / dt)) if dt > 0 and probe.get("ts") else 0
                        probe = {
                            "job_id": self.job_id,
                            "ts": now_mono,
                            "bytes": new_bytes,
                            "speed_bps": speed_bps,
                            "cached_bytes": initial_cached,
                        }
                        self._dl_probe = probe
                    except Exception:
                        probe["ts"] = now_mono
                        self._dl_probe = probe
                dl_bytes = int(probe.get("bytes") or 0)
                cached_bytes = int(probe.get("cached_bytes") or 0)
                result["progress"] = compute_stage_progress(
                    phase=status_name,
                    downloaded_bytes=dl_bytes,
                    expected_bytes=effective_expected,
                    weights_bytes=weights_bytes,
                    cached_bytes=cached_bytes,
                    speed_bps=int(probe.get("speed_bps") or 0),
                    expected_shards=expected_shards,
                    sharded=sharded,
                    log_tail=log_tail,
                    job_id=self.job_id,
                    download_mode=download_mode or "whole_shard",
                    assigned_layer_bytes=assigned_layer_bytes,
                    whole_shard_bytes=whole_shard_bytes or None,
                    fallback_reason=slice_fallback_reason,
                )
        elif log_tail:
            result["progress"] = {
                "phase": status_name,
                "percent": 100 if status_name == "serving" else None,
                "log_tail": log_tail,
                "updated_at": int(time.time()),
            }
        return result

    def stop(self, job_id=None, *, pool_id=None, force=False):
        if self.persistent and not force:
            if pool_id is not None:
                if self.pool_id != pool_id:
                    return
            elif job_id is not None:
                # Individual request completion must never kill a shared persistent pool.
                return
        elif job_id and self.job_id != job_id:
            return
        if self.container:
            try:
                state_folder = f"pool-{self.pool_id}" if self.persistent and self.pool_id else self.job_id
                if state_folder:
                    log = command(["docker", "logs", "--tail", "80", self.container], timeout=8)
                    (self.root / state_folder / "container.log").write_text(log[-16000:], encoding="utf-8")
            except Exception:
                pass
            try:
                command(["docker", "rm", "-f", self.container], timeout=15)
            except Exception:
                pass
        self.container = self.job_id = None
        if self.rent and self.rent["ok"]:
            self.rent = None  # Keep a failed check visible until the next job.
        self.pool_id = None
        self.persistent = False
        self.pool_spec = None
        self.phase = "idle"
        self.failure_status = None
        self.assignment = {}
        self._dl_probe = {}
