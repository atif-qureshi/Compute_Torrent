---
name: mirror-sync
description: Make the duplicated folders identical again (Website and 01-submitter-portal, 08-provider-node and desktop). Use after editing a file in any of them, when the drift check fails, or when asked to sync the portals or the desktop copy.
---

1. Look first: `python tools/sync_mirrors.py --check`. It changes nothing.
2. No `CONFLICT` lines: run `python tools/sync_mirrors.py`. Each file is copied from the side that was edited since the last commit.
3. With `CONFLICT` lines nothing is copied. Show the user `git diff --no-index <first> <second>` for each one. Merge by hand when both sides have something the other lacks. Use `--from <folder>` only when that side is right for every conflict listed; it discards the other version.
4. Check the web apps if one of their files changed: `powershell -NoProfile -ExecutionPolicy Bypass -File tools\run_all_checks.ps1 -Only mirrors,web`.

Files that differ on purpose are listed in `PAIRS` in `tools/sync_mirrors.py`. Add a path there only when the user agrees that it should differ. `legacy/backend/`, `legacy/frontend/`, `legacy/INSTALLER-PACKAGE/` and `legacy/ComputeTorrent-Provider-Node/` are archived copies and are not synced.
