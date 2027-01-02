"""Work on all provider devices at once. Devices: tools/aws_fleet_devices.json.

    python tools/fleet_manage.py status
    python tools/fleet_manage.py update --yes         pull main, rebuild the runtime, reconnect
    python tools/fleet_manage.py connect --yes --coordinator wss://coordinator.example/ws/seeder
    python tools/fleet_manage.py stop --yes --only device-1 device-2

Uses the SSH code of aws_fleet_portal.py, so keys and remembered device identities are the
same. The join code for new devices is read from COMPUTETORRENT_JOIN_CODE, never from the
command line, where other programs could see it. Exit code 1 when any device has a problem.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
import re
import sys
import time

import aws_fleet_portal as portal

LIMITS_SCRIPT = r"""
c=$(docker ps -q --filter label=computetorrent.role=layer-provider | head -1)
[ -n "$c" ] || { echo NO_CONTAINER; exit 0; }
docker inspect "$c" --format 'HOST {{.HostConfig.NanoCpus}} {{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}'
docker exec "$c" sh -c 'echo CGROUP $(cat /sys/fs/cgroup/cpu.max 2>/dev/null || echo none) $(cat /sys/fs/cgroup/memory.max 2>/dev/null || echo none)'
"""


def container_limits(device):
    """(text, problem) for the running job container, from Docker and from inside it."""
    ok, out, err = portal.run_ssh_script(device["ip"], device.get("user", "ubuntu"), LIMITS_SCRIPT, timeout=30)
    if not ok:
        return "", "limits not readable: " + (err or out).strip()[:120]
    if "NO_CONTAINER" in out:
        return "no job running", ""
    host = re.search(r"^HOST (\d+) (\d+) (-?\d+)", out, re.M)
    if not host or not int(host[1]) or not int(host[2]):
        return "", "the job container has no CPU or RAM limit"
    cpus, memory, swap = int(host[1]) / 1e9, int(host[2]), int(host[3])
    text = f"{cpus:g} CPU, {memory / 2 ** 30:g} GB"
    inside = re.search(r"^CGROUP (\S+) (\S+) (\d+)", out, re.M)
    if inside and inside[1] != "max":
        if abs(int(inside[1]) / int(inside[2]) - cpus) > .01 or abs(int(inside[3]) - memory) > 2 ** 16:
            return text, "the kernel applies other limits than Docker reports"
    return text, "" if swap in (memory, 0) else "the job can use swap beyond its RAM limit; update this device"


def inspect(device, status=None):
    status = status or portal.probe_device(device)
    problems = [status[key] for key in ("error", "action_error") if status.get(key)]
    log = status.get("log_tail") or ""
    limits = ""
    if status.get("reachable"):
        if not status.get("running"):
            problems.append("the provider program is not running")
        elif "STATUS state=" in log and "STATUS state=Registered" not in log[log.rindex("STATUS state="):]:
            problems.append("not connected: " + log[log.rindex("STATUS state="):].splitlines()[0][:120])
        checks = re.findall(r"^RENT_CHECK (.+)$", log, re.M)
        if checks and not checks[-1].startswith("Verified"):
            problems.append("RENT_CHECK " + checks[-1][:160])
        limits, problem = container_limits(device)
        problems += [problem] if problem else []
    return dict(name=device["name"], commit=status.get("git_commit") or "-", node=(status.get("node_id") or "-")[:20],
                coordinator=status.get("orchestrator_url") or "-", limits=limits or "-", problems=problems)


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["status", "update", "connect", "stop"])
    parser.add_argument("--coordinator", default="", help="connect: the new ws:// or wss:// address; default: the saved one")
    parser.add_argument("--only", nargs="+", default=[], help="ids or names of devices")
    parser.add_argument("--yes", action="store_true", help="required for everything that changes a device")
    args = parser.parse_args(arguments)
    if args.coordinator and not re.fullmatch(r"wss?://[\w.:-]+(/[\w./-]*)?", args.coordinator):
        parser.error("--coordinator must be a ws:// or wss:// address")
    devices = [d for d in portal.load_devices() if not args.only or d["id"] in args.only or d["name"] in args.only]
    if not devices:
        parser.error("No such device in " + portal.DEVICES_FILE.name)
    if args.action != "status" and not args.yes:
        print(f"Would {args.action}: " + ", ".join(f"{d['name']} ({d['ip']})" for d in devices) + "\nAdd --yes to do it.")
        return 2

    def work(device):
        status = None
        if args.action == "update":
            status = portal.update_device_runtime(device)
            if args.coordinator and not status.get("action_error"):
                status = portal.start_device_provider(device, args.coordinator, os.getenv("COMPUTETORRENT_JOIN_CODE", ""))
        elif args.action == "connect":
            status = portal.start_device_provider(device, args.coordinator, os.getenv("COMPUTETORRENT_JOIN_CODE", ""))
        elif args.action == "stop":
            status = portal.stop_device_provider(device)
            return dict(inspect(device, {**status, "reachable": False}), problems=[e for e in [status.get("action_error")] if e])
        if status is not None and not status.get("action_error"):
            time.sleep(10)  # Time to connect and to print its state.
            status = None
        return inspect(device, status)
    with ThreadPoolExecutor(min(16, len(devices))) as pool:
        results = list(pool.map(work, devices))
    width = max(len(r["name"]) for r in results)
    for r in results:
        print(f"{'PROBLEM' if r['problems'] else 'OK':8}{r['name']:{width}}  commit {r['commit']:10} {r['limits']:20} {r['coordinator']}")
        for problem in r["problems"]:
            print(f"{'':8}{'':{width}}  {problem}")
    return int(any(r["problems"] for r in results))


if __name__ == "__main__":
    sys.exit(main())
