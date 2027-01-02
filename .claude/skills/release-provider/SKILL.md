---
name: release-provider
description: Build, sign and publish a new Windows provider app, which connected providers then install by themselves. Use when asked to release, build or publish the provider EXE or an auto-update.
---

Publishing runs new code on every provider's computer. Confirm version and server with the user in chat before it.

1. `08-provider-node/05-desktop-app-shell/release_key.py` must hold a public key. If it is empty, the user creates the key once in their own terminal, as it asks for a password:
   `python 08-provider-node/05-desktop-app-shell/sign_provider_release.py new-key --key D:\keys\computetorrent-release.pem`
   Then copy `release_key.py` to the desktop folder (skill `mirror-sync`) and have both committed. Never read, copy or move the private key, and never ask for its password.
2. Choose a version `YYYY.M.D-name`, not older than `PROVIDER_BUILD` in `petals_control.py`. Apps compare versions by date.
3. Build without publishing. The user runs this, because it asks for the key's password:
   `powershell -NoProfile -ExecutionPolicy Bypass -File tools\release_provider.ps1 -Version <version> -SigningKey <path> -BuildOnly`
4. Publish: the same with `-Ec2Host ubuntu@<ip>` instead of `-BuildOnly`. The script compares the server's manifest with the local build at the end.
5. The version bump changes both `petals_control.py` files. They should be committed.

A change in `08-provider-node/06-petals-runtime/` changes the runtime digest: every provider rebuilds its Docker image after the update, which takes a while on slow connections.
