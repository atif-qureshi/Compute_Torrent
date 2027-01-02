---
name: fleet-manage
description: Show, update, reconnect or stop all AWS provider devices in parallel over SSH. Use when asked about provider devices or the fleet, when devices do not connect, or after a change in 08-provider-node.
---

Devices are listed in `tools/aws_fleet_devices.json` (not in git; format in `aws_fleet_devices.example.json`). Keys are `~/.ssh/ct-key*.pem`.

- `python tools/fleet_manage.py status` changes nothing. It shows the commit, the real CPU and RAM limits of a running job (Docker's record and the kernel's), and problems such as a failed `RENT_CHECK` or a missing connection.
- `update` resets each device to `origin/main`, rebuilds the Petals runtime (up to 15 minutes) and reconnects it. Local edits on a device are lost.
- `connect --coordinator wss://.../ws/seeder` changes the coordinator address. A device gets a new identity when the address changes, so it needs a join code: the user sets `COMPUTETORRENT_JOIN_CODE` in their own terminal. Never ask for it in chat.
- `stop` ends the provider program.

`update`, `connect` and `stop` need `--yes`. Run them without it first to list the affected devices, and confirm with the user. Limit them with `--only <id or name>`; try one device before the whole fleet.

`Permission denied (publickey)` means that the device does not have the matching public key; only the user can add it in the AWS console. Runtime code on a device comes partly from its checkout and partly from its Docker image, so never update just one of them.
