---
name: deploy-coordinator
description: Deploy the coordinator and web apps to the AWS server, check that they are healthy, or roll back. Use when asked to deploy, update the server, check whether production is up, or undo a deployment.
---

Needs the server address (`ubuntu@<ip>`) and its SSH key. Ask for the address if the user did not give it.

**Check, changes nothing:**

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\deploy_coordinator.ps1 -Ec2Host ubuntu@<ip> -CheckOnly -MinSeeders <expected providers>
```

It checks ports 8001, 3000, 3001 and 3002, the database, the number of connected providers, and that a forged `Host` header opens nothing.

**Deploy:** this interrupts running answers and changes production, so confirm with the user in chat first, naming the server and the commit. Then:

1. It deploys `origin/main`. Make sure the intended commit is pushed. Never push without being asked.
2. Run `tools\run_all_checks.ps1` and stop if anything fails.
3. Compare `.env.example` with what the server has: a new required variable must be in the server's `.env` before the deployment. Tell the user which ones; do not read or print the server's `.env`.
4. Run the script without `-CheckOnly`, and with `-Yes` once the user has confirmed. Only services with changed files are rebuilt. If the build or the check fails, the script returns to the old commit by itself and exits with an error.

**Roll back:** the same command with `-Rollback`, after confirming. It returns to the commit before the last deployment. The database is not rolled back.

Report the printed OK/FAIL lines. Do not call a deployment successful when any line says FAIL.
