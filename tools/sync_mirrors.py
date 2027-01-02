"""Keep the folders that exist twice identical.

    python tools/sync_mirrors.py --check            report differences, change nothing
    python tools/sync_mirrors.py                    copy each file from the side that was edited
    python tools/sync_mirrors.py --from Website     for files where that is not clear

"Edited" means different from the last commit. When both sides were edited, or the last
commit already differed, nobody can tell which version is right: nothing at all is copied,
and the files are listed.
"""
import argparse
from fnmatch import fnmatch
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
DESKTOP_ONLY_RELEASE_FILES = ("README.md", "build_installer.ps1", "publish_update.ps1", "sign_provider_release.py",
                              "provider-setup.iss", "assets/*")
# (first folder, second folder, paths that differ on purpose)
PAIRS = [
    ("Website", "01-submitter-portal", 
     # next-env.d.ts is written by every build.
     ("README.md", "DESIGN_AUDIT.md", "ComputeTorrent-Provider-Installer*", ".env*", "next-env.d.ts")),
    ("08-provider-node/01-hardware-profiling", "desktop/01-hardware-profiling", ("README.md",)),
    ("08-provider-node/02-networking-client", "desktop/02-networking-client", ()),
    ("08-provider-node/03-docker-sandbox", "desktop/03-docker-sandbox", ()),
    ("08-provider-node/04-webtorrent-sync", "desktop/04-webtorrent-sync", ()),
    ("08-provider-node/05-desktop-app-shell", "desktop/05-desktop-app-shell", DESKTOP_ONLY_RELEASE_FILES),
    ("Website/lib/safeNext.ts", "admin-dashboard/lib/safeNext.ts", ()),
    ("Website/next.config.js", "admin-dashboard/next.config.js", ()),
]
OWN_NAME = {"package.json", "package-lock.json"}  # Equal apart from the name of the package.


def git(*arguments, root=ROOT):
    return subprocess.run(["git", *arguments], cwd=root, capture_output=True, check=False)


def files(folder, ignored, root=ROOT):
    """Paths below `folder` that git tracks or would track. A file is its own folder ''."""
    if (root / folder).is_file():
        return {""}
    listed = git("ls-files", "-co", "--exclude-standard", "-z", "--", folder, root=root).stdout.decode().split("\0")
    found = {name[len(folder) + 1:] for name in listed if name and (root / name).is_file()}
    return {name for name in found if not any(fnmatch(name, pattern) for pattern in ignored)}


def normal(data, name):
    """Line endings and the package's own name do not count as a difference."""
    if data is None or b"\0" in data[:8000]:
        return data
    data = data.replace(b"\r\n", b"\n")
    if name in OWN_NAME:
        content = json.loads(data)
        content.pop("name", None), content.pop("description", None)
        content.get("packages", {}).get("", {}).pop("name", None)
        return json.dumps(content).encode()
    return data


def differences(pairs=PAIRS, root=ROOT):
    """Yield (first path, second path, edited side): 1, 2, or 0 when that is not clear."""
    for first, second, ignored in pairs:
        for name in sorted(files(first, ignored, root) | files(second, ignored, root)):
            paths = [f"{folder}/{name}" if name else folder for folder in (first, second)]
            now = [normal((root / p).read_bytes(), name) if (root / p).is_file() else None for p in paths]
            if now[0] == now[1] or name.endswith(".tsbuildinfo"):
                continue
            before = []
            for path in paths:
                shown = git("show", f"HEAD:{path}", root=root)
                before.append(normal(shown.stdout, name) if shown.returncode == 0 else None)
            edited = [now[i] != before[i] for i in (0, 1)]
            clear = edited[0] != edited[1] and before[0] == before[1]
            yield paths[0], paths[1], (1 if edited[0] else 2) if clear else 0


def copy(source, target, name, root=ROOT):
    source, target = root / source, root / target
    if not source.is_file():
        target.unlink()
        return
    data = source.read_bytes()
    if name in OWN_NAME and target.is_file():
        content, own = json.loads(data), json.loads(target.read_bytes())
        for key in ("name", "description"):
            if key in own:
                content[key] = own[key]
        if "" in content.get("packages", {}):
            content["packages"][""]["name"] = own["packages"][""]["name"]
        data = (json.dumps(content, indent=2, ensure_ascii=False) + "\n").encode()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def main(arguments=None, pairs=PAIRS, root=ROOT):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="change nothing; exit 1 when something differs")
    parser.add_argument("--from", dest="source", help="the folder that is right where both sides changed")
    args = parser.parse_args(arguments)
    found = list(differences(pairs, root))
    if not found:
        print("Mirrors are identical.")
        return 0
    source = args.source.rstrip("/\\").replace("\\", "/") if args.source else None
    plan, unclear = [], []
    for first, second, side in found:
        if source and not side:
            side = 1 if (first + "/").startswith(source + "/") else 2 if (second + "/").startswith(source + "/") else 0
        (plan if side else unclear).append((first, second, side))
    for first, second, side in plan:
        print("edited:  " + (f"{first} -> {second}" if side == 1 else f"{second} -> {first}"))
    for first, second, _ in unclear:
        print(f"CONFLICT {first} <> {second}")
    if args.check:
        return 1
    if unclear:
        print("\nNothing was copied. Merge the conflicts by hand, or name the right side with --from.")
        return 2
    for first, second, side in plan:
        pair = (first, second) if side == 1 else (second, first)
        copy(*pair, Path(first).name, root)
    print(f"Copied {len(plan)} file(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
