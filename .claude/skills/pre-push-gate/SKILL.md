---
name: pre-push-gate
description: Run everything that must pass before a push - secret scan, mirror drift, Python syntax, all tests, npm audit, and type check, build and contract tests of the web apps. Use before committing or pushing, or when asked to verify the whole repository.
---

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\run_all_checks.ps1
```

- One step: `-Only tests`. Without the slow ones: `-Skip web,audit`. Another Python: `-Python <path>`.
- `SKIP` is not a pass: those tests need the Docker image `computetorrent-petals-gateway:local`. Start Docker, or say in the report that they did not run.
- A failure that only appears when everything runs together can be a timing problem. Run that one file alone before deciding, and report both results.
- The secret scan prints places, never values. For a real finding: remove it, and tell the user to replace the secret, because the git history keeps it.

`-InstallHook` makes git run the fast checks before every push. Install it only when the user asks. The same checks run on GitHub in `.github/workflows/ci.yml`. Never push without being asked.
