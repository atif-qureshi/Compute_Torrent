"""What this computer rents out: the chosen limits, and proof that a job got exactly those.

The limits are maximums. Docker enforces CPU and RAM. Docker cannot limit GPU
memory, so the layer server caps its own PyTorch allocations and reports the cap.
"""
from dataclasses import dataclass
import json
import re

MIN_RAM_GB = 2
# CUDA itself needs memory that PyTorch cannot cap. model_adapter.py sets the same
# amount aside, so model plus CUDA stay within the rented GPU memory.
CUDA_OVERHEAD_MIB = 512
MIN_GPU_MIB = 2048 + CUDA_OVERHEAD_MIB  # The coordinator needs 2 GiB for layers.


class RentMismatch(RuntimeError):
    """The running container does not have the limits the user confirmed."""


@dataclass(frozen=True)
class RentLimits:
    cpu: int
    ram_gb: int
    gpu_mib: int = 0  # 0: the GPU is not rented.
    notes: tuple = ()  # Changes the user has to know about before confirming.

    @property
    def text(self):
        return limits_text(self.cpu, self.ram_gb, self.gpu_mib)


def limits_text(cpu, ram_gb, gpu_mib=0):
    text = f"{cpu} CPU core{'' if cpu == 1 else 's'}, {ram_gb} GB RAM"
    return text + (f", {gb(gpu_mib)} GB GPU memory" if gpu_mib else "")


def gb(mib):
    return f"{mib / 1024:.1f}".removesuffix(".0")


def rentable_gpu(profile):
    """The NVIDIA GPU that jobs run on (Docker device 0), or None."""
    if not profile.get("CUDA"):
        return None
    telemetry = [d for d in profile.get("gpu_telemetry") or [] if d.get("vendor") == "NVIDIA"]
    devices = telemetry or [d for d in profile.get("gpu_devices") or [] if d.get("vendor") == "NVIDIA"]
    if not devices or int(devices[0].get("vram_mib") or 0) < MIN_GPU_MIB:
        return None
    return devices[0]


def choose(profile, cpu, ram_gb, share_gpu=False, gpu_gb=None):
    """Turn what the user typed into limits this computer can really give."""
    try:
        cpu, ram_gb = int(cpu), int(ram_gb)
    except (TypeError, ValueError):
        raise ValueError("CPU and RAM limits must be whole numbers") from None
    notes = []
    cores, ram = max(1, int(profile["cpu_cores"])), max(MIN_RAM_GB, int(profile["RAM"]))
    source = "this computer has"
    # Docker Desktop runs in a virtual machine that is often smaller than the computer.
    if profile.get("docker_cpus") and int(profile["docker_cpus"]) < cores:
        cores, source = max(1, int(profile["docker_cpus"])), "Docker on this computer can use"
    if not 1 <= cpu <= cores:
        cpu = min(max(cpu, 1), cores)
        notes.append(f"CPU changed to {cpu}: {source} {cores} core{'' if cores == 1 else 's'}.")
    source = "this computer has"
    docker_ram = int(float(profile.get("docker_memory_gb") or 0))
    if docker_ram and docker_ram < ram:
        ram, source = max(MIN_RAM_GB, docker_ram), "Docker on this computer can use"
    if not MIN_RAM_GB <= ram_gb <= ram:
        small = ram_gb < MIN_RAM_GB
        ram_gb = min(max(ram_gb, MIN_RAM_GB), ram)
        notes.append(f"RAM changed to {ram_gb} GB: " + (
            f"a model needs at least {MIN_RAM_GB} GB." if small else f"{source} {ram} GB."))
    gpu_mib, gpu = 0, rentable_gpu(profile)
    if share_gpu and gpu:
        total = int(gpu["vram_mib"])
        try:
            wanted = float(str(gpu_gb).strip()) * 1024
            if not 0 < wanted < float("inf"):
                raise ValueError
        except ValueError:
            raise ValueError("GPU memory must be a number of GB, for example 4 or 5.5") from None
        # The screen shows one decimal, so the number shown for the whole GPU means all of it.
        gpu_mib = total if gb(wanted) == gb(total) else min(max(int(wanted), MIN_GPU_MIB), total)
        if int(wanted) < MIN_GPU_MIB:
            notes.append(f"GPU memory changed to {gb(gpu_mib)} GB: a model needs at least that much.")
        elif gb(wanted) != gb(gpu_mib):
            notes.append(f"GPU memory changed to {gb(gpu_mib)} GB: this GPU has {gb(total)} GB.")
    return RentLimits(cpu, ram_gb, gpu_mib, tuple(notes))


def warnings(profile, limits):
    """Things worth knowing that do not change the limits."""
    out = []
    free = profile.get("free_ram_gb")
    if free is not None and float(free) < limits.ram_gb:
        out.append(f"Only {free} GB of RAM is free right now. Close other programs to make the rest available.")
    if int(profile["cpu_cores"]) - limits.cpu < 1 or int(profile["RAM"]) - limits.ram_gb < 2:
        out.append("Little is left for your own programs, so this computer may feel slow during a job.")
    return out


def shared_profile(profile, gpu_mib):
    """The profile to report: the coordinator must only plan with what is rented.

    gpu_mib None means that nobody chose a GPU limit in this session.
    """
    out = dict(profile)
    if gpu_mib is None:
        return out
    gpu = rentable_gpu(profile)
    usable = max(0, gpu_mib - CUDA_OVERHEAD_MIB)
    out.update(gpu_limit_mib=gpu_mib, gpu_usable_mib=usable)
    if not gpu_mib or not gpu:
        out.update(CUDA=False, petals_cuda_ready=False, gpu_free_mib=0)
        return out
    free = gpu.get("free_mib", profile.get("gpu_free_mib") or 0)
    out["gpu_free_mib"] = min(int(free), usable)
    # "CUDA" admits llama.cpp batch tasks, whose GPU memory cannot be capped.
    out["CUDA"] = whole_gpu(profile, gpu_mib)
    return out


def whole_gpu(profile, gpu_mib):
    gpu = rentable_gpu(profile)
    return bool(gpu and (gpu_mib is None or gpu_mib >= int(gpu["vram_mib"])))


def docker_totals(output):
    """(CPUs, GB) that Docker itself can use, from docker info --format '{{.NCPU}} {{.MemTotal}}'."""
    cpus, memory = output.split()[-2:]
    return int(cpus), int(memory) / 2**30


def _cgroup_limits(output):
    """(cores, bytes) from the container's own cgroup files; None where there is no limit."""
    words = output.split()
    if len(words) != 3:
        return None
    quota, period, memory = words
    cores = None if quota in {"max", "-1"} else int(quota) / int(period)
    return cores, None if memory == "max" else int(memory)


# cgroup v2 first, then v1. Both print: quota period memory.
CGROUP_COMMAND = ("cd /sys/fs/cgroup; if [ -f cpu.max ]; then cat cpu.max memory.max; "
                  "else cat cpu/cpu.cfs_quota_us cpu/cpu.cfs_period_us memory/memory.limit_in_bytes; fi")


def check_container(command, container, cpu, ram_gb, use_gpu):
    """Compare a running container with the confirmed limits, or raise RentMismatch.

    Reads Docker's record of the container and the limits the kernel applies inside it.
    """
    try:
        host = json.loads(command(["docker", "inspect", container, "--format", "{{json .HostConfig}}"], timeout=10))
        docker_ram = docker_totals(command(
            ["docker", "info", "--format", "{{.NCPU}} {{.MemTotal}}"], timeout=10))[1]
        found = [("Docker", (host.get("NanoCpus") or 0) / 1e9, host.get("Memory") or 0)]
        requests = host.get("DeviceRequests") or []
    except Exception as exc:
        raise RentMismatch(f"Could not read the job's limits from Docker, so the job was stopped: {str(exc)[-300:]}") from exc
    try:
        inside = _cgroup_limits(command(["docker", "exec", container, "sh", "-c", CGROUP_COMMAND], timeout=10))
    except Exception:
        inside = None  # For example no shell; Docker's own record was still checked.
    if inside:
        found.append(("The job's container", inside[0] or 0, inside[1] or 0))
    for source, cores, memory in found:
        if abs(cores - cpu) > 0.01:
            raise RentMismatch(f"You rented {cpu} CPU cores, but {source} reports "
                               f"{f'{cores:g}' if cores else 'no limit'}. The job was stopped.")
        # The kernel rounds the limit down to a memory page.
        if abs(memory - ram_gb * 2**30) > 2**16:
            given = f"{memory / 2**30:.1f} GB" if 0 < memory < 2**50 else "no limit"
            raise RentMismatch(f"You rented {ram_gb} GB RAM, but {source} reports {given}. The job was stopped.")
    if docker_ram < ram_gb:
        raise RentMismatch(f"You rented {ram_gb} GB RAM, but Docker on this computer can only use {docker_ram:.1f} GB. "
                           "The job was stopped. Disconnect and choose less RAM, or give Docker more memory.")
    gpus = [d for r in requests for d in (r.get("DeviceIDs") or ["all"])]
    if gpus != (["0"] if use_gpu else []):
        raise RentMismatch("The job's container has a different GPU than you rented. The job was stopped.")
    return {"cpu": cpu, "ram_gb": ram_gb, "checked_inside": bool(inside)}


def check_vram(record, gpu_mib):
    """True once the layer server proved its GPU memory cap; raises if the cap is another one."""
    if not record:
        return False
    if record.get("limit_mib") != gpu_mib or record.get("enforced") is not True:
        raise RentMismatch(f"You rented {gb(gpu_mib)} GB GPU memory, but the job did not apply that limit. "
                           "The job was stopped.")
    return True


_UNITS = {"B": 1, "KIB": 2**10, "MIB": 2**20, "GIB": 2**30, "TIB": 2**40, "KB": 1e3, "MB": 1e6, "GB": 1e9}


def parse_stats(line):
    """Live usage from one line of docker stats --format '{{json .}}'."""
    stats = json.loads(line)
    amount, unit = re.match(r"\s*([\d.]+)\s*([A-Za-z]+)", stats["MemUsage"]).groups()
    return {"cpu_cores": round(float(stats["CPUPerc"].rstrip("%")) / 100, 2),
            "ram_gb": round(float(amount) * _UNITS[unit.upper()] / 2**30, 2)}
