"""Everything that must pass before a push. Exit code 0 means all passed.

    python tools/run_all_checks.py                  all
    python tools/run_all_checks.py --only tests     one step; see STEPS
    python tools/run_all_checks.py --skip web       without the slow web builds

The Python needs orchestrator/requirements.txt, 12-testing-validation/requirements.txt and
the desktop app's requirements. Tests that need the Petals runtime run in its Docker image
when that exists, and are reported as skipped otherwise. Skipped is not passed.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "12-testing-validation"
WEB_APPS = ("Website", "01-submitter-portal", "admin-dashboard")
NODE_PACKAGES = (*WEB_APPS, "07-network-layer", "08-provider-node/04-webtorrent-sync")
PETALS_IMAGE = os.getenv("COMPUTETORRENT_TEST_PETALS_IMAGE", "computetorrent-petals-gateway:local")
# Entirely, or for this one test, in the Petals image: they import hivemind.
IN_PETALS = {"test_stage_recovery.py": None, "test_transfer_compression.py": None, "test_live_telemetry_and_network.py":
             "LiveTelemetryAndAccuracyTests.test_generate_job_streams_tokens_and_computes_real_accuracy_metrics"}
NPM = shutil.which("npm") or "npm"
NPX = shutil.which("npx") or "npx"


def run(command, cwd=ROOT, timeout=900):
    environment = {**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", "NEXT_TELEMETRY_DISABLED": "1", "CI": "1"}
    try:
        done = subprocess.run([str(c) for c in command], cwd=cwd, env=environment, capture_output=True, timeout=timeout)
        return done.returncode, (done.stdout + done.stderr).decode("utf-8", "replace")
    except subprocess.TimeoutExpired as exc:
        return 124, ((exc.stdout or b"") + (exc.stderr or b"")).decode("utf-8", "replace") + f"\nstopped after {timeout} s"
    except OSError as exc:
        return 127, str(exc)


def tail(text, lines=25):
    return "\n".join(text.strip().splitlines()[-lines:])


def step_secrets():
    yield "secret scan", *run([sys.executable, "tools/secret_scan.py"])


def step_mirrors():
    yield "mirror drift", *run([sys.executable, "tools/sync_mirrors.py", "--check"])


def step_syntax():
    listed = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "*.py"], cwd=ROOT, capture_output=True, text=True).stdout
    problems = []
    for name in filter(lambda n: (ROOT / n).is_file(), listed.splitlines()):
        try:
            compile((ROOT / name).read_text(encoding="utf-8-sig"), name, "exec")
        except (SyntaxError, ValueError) as exc:
            problems.append(f"{name}: {exc}")
    yield f"python syntax ({len(listed.splitlines())} files)", int(bool(problems)), "\n".join(problems)


def petals_command(file, test):
    return ["docker", "run", "--rm", "--init", "--entrypoint", "python", "-v", f"{ROOT.as_posix()}:/repo:ro", "-e",
            "PYTHONDONTWRITEBYTECODE=1", "-w", "/repo/12-testing-validation", PETALS_IMAGE, file, *([test] if test else [])]


def step_tests():
    image = run(["docker", "image", "inspect", PETALS_IMAGE], timeout=30)[0] == 0

    def one(path):
        problems, output = [], ""
        if path.name not in IN_PETALS or IN_PETALS[path.name]:
            code, output = run([sys.executable, "-W", "ignore", path.name], cwd=TESTS, timeout=300)
            # Without the Petals runtime exactly the listed test may fail, and nothing else.
            needs_petals = IN_PETALS.get(path.name)
            failed = set(re.findall(r"^(?:ERROR|FAIL): (\w+)", output, re.M))
            if code and not (needs_petals and failed == {needs_petals.split(".")[-1]}):
                problems.append(output)
        if path.name in IN_PETALS:
            if not image:
                return path.name, None, f"needs the Docker image {PETALS_IMAGE}"
            code, output = run(petals_command(path.name, IN_PETALS[path.name]), timeout=300)
            # The interpreter of this image can crash after the last test, while it exits.
            if code and not re.search(r"^OK\b", output, re.M):
                problems.append(output)
        return path.name, int(bool(problems)), "\n".join(problems) or output
    # Several tests measure time, so this leaves most of the processor idle.
    with ThreadPoolExecutor(max(1, min(3, (os.cpu_count() or 2) // 2))) as pool:
        yield from pool.map(one, sorted(TESTS.glob("test_*.py")))


def step_audit():
    for folder in NODE_PACKAGES:
        yield f"npm audit {folder}", *run([NPM, "audit", "--audit-level=moderate"], ROOT / folder, 120)


def step_web():
    def one(folder):
        where = ROOT / folder
        if not (where / "node_modules/next").is_dir():
            code, output = run([NPM, "ci", "--no-audit", "--no-fund"], where)
            if code:
                return f"npm ci {folder}", code, output
        for command in ([NPX, "tsc", "--noEmit"], [NPM, "run", "build"]):
            code, output = run(command, where)
            if code:
                return f"{' '.join(Path(c).stem for c in command)} {folder}", code, output
        return f"tsc and build {folder}", 0, ""
    with ThreadPoolExecutor(3) as pool:
        yield from pool.map(one, WEB_APPS)
    yield "web apps against a fake coordinator", *run(["node", "12-testing-validation/web_contract.mjs", *WEB_APPS], timeout=240)


STEPS = {"secrets": step_secrets, "mirrors": step_mirrors, "syntax": step_syntax, "tests": step_tests, "audit": step_audit, "web": step_web}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", nargs="+", choices=STEPS, default=list(STEPS))
    parser.add_argument("--skip", nargs="+", choices=STEPS, default=[])
    args = parser.parse_args()
    started, counts, failures = time.monotonic(), {"PASS": 0, "FAIL": 0, "SKIP": 0}, []
    for name in STEPS:
        if name not in args.only or name in args.skip:
            continue
        for title, code, output in STEPS[name]():
            result = "SKIP" if code is None else "FAIL" if code else "PASS"
            counts[result] += 1
            print(f"{result}  {title}" + (f"  ({output})" if code is None else ""), flush=True)
            if code:
                failures.append((title, output))
    for title, output in failures:
        print(f"\n===== {title}\n{tail(output)}")
    print(f"\n{counts['PASS']} passed, {counts['FAIL']} failed, {counts['SKIP']} skipped in {time.monotonic() - started:.0f} s")
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
