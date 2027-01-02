"""Look for secrets in everything git tracks or would add. Prints places, never values.

Also checks that no value of the local .env appears in those files.
"""
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
PATTERNS = {
    "private key": r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----",
    "AWS key": r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    "GitHub token": r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{30,})",
    "Hugging Face token": r"\bhf_[A-Za-z0-9]{25,}",
    "Google key": r"\bAIza[\w-]{35}|\bGOCSPX-[\w-]{20,}",
    "Slack token": r"\bxox[baprs]-[\w-]{10,}",
    "signed token": r"\beyJ[\w-]{15,}\.eyJ[\w-]{15,}\.[\w-]{20,}",
    "assigned secret": r"(?im)^\s*(?:export\s+)?[A-Z_]*(?:SECRET|PASSWORD|TOKEN|API_KEY)[A-Z_]*\s*[=:]\s*[\"']?[0-9a-f]{24,}[\"']?\s*$",
}
SKIPPED = re.compile(r"(package-lock\.json|\.(png|jpe?g|ico|gif|webp|woff2?|whl|exe|zip|pdf))$", re.I)


def env_secrets(root):
    found = {}
    path = root / ".env"
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines() if path.is_file() else []:
        name, _, value = line.partition("=")
        value = value.strip().strip("\"'")
        if re.search(r"SECRET|PASS|TOKEN|KEY", name) and len(value) >= 12 and not value.startswith("replace_with"):
            found[f"value of {name.strip()} from .env"] = value
    return found


def scan(root=ROOT):
    listed = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=root, capture_output=True, check=True)
    known, problems = env_secrets(root), []
    for name in filter(None, listed.stdout.decode().split("\0")):
        path = root / name
        if re.search(r"(^|/)\.env(\.(?!example)[^/]*)?$|\.(pem|key|p12|pfx)$", name):
            problems.append((name, 0, "a file that holds secrets"))
        if SKIPPED.search(name) or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for kind, pattern in PATTERNS.items():
            for match in re.finditer(pattern, text):
                problems.append((name, text.count("\n", 0, match.start()) + 1, kind))
        for kind, value in known.items():
            if value in text:
                problems.append((name, text.count("\n", 0, text.index(value)) + 1, kind))
    return problems


if __name__ == "__main__":
    results = scan()
    for file, line, kind in results:
        print(f"{file}:{line}: {kind}")
    print(f"{len(results)} possible secret(s)." if results else "No secrets found.")
    sys.exit(bool(results))
