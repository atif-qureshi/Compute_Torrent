# Security setup for the operator

These steps need secrets or server access, so the code cannot do them for you.

## 1. Replace the secrets that were committed

`PROJECT-PROGRESS-REPORT.md` contained real values until January 2027. They are still in the git
history, so treat them as public. Put new random values in `.env` on every computer that used them:
`COMPUTETORRENT_API_TOKEN`, `COMPUTETORRENT_SEEDER_ENROLLMENT_TOKEN`, `COMPUTETORRENT_PORTAL_PASSWORD`
and `COMPUTETORRENT_SESSION_SECRET`. This makes one value:

```powershell
python -c "import secrets; print(secrets.token_hex(32))"
```

`POSTGRES_PASSWORD` is stored inside the existing database. Change it there first, then in `.env`:

```powershell
docker exec -it computetorrent-postgres psql -U postgres -c "\password postgres"
```

Connected providers keep working after a new join code; only new ones need it.

Admin sessions have their own signing key. Leave `COMPUTETORRENT_ADMIN_JWT_SECRET` empty to let the
coordinator make one and keep it in PostgreSQL. If you set it, do not reuse another value from `.env`,
and do not give it to the web portals.

Set `COMPUTETORRENT_COOKIE_SECURE=true` as soon as users open the websites over https, and not before:
browsers do not send such cookies over http.

## 2. Website address and email

Set `PUBLIC_WEB_URL` to the address that users open. Otherwise reset links point to `localhost`.
Without `SMTP_HOST` no email is sent.

## 3. Signed provider updates

Create the key once. It asks for a password. Keep the file outside the repository and back it up.

```powershell
python 08-provider-node/05-desktop-app-shell/sign_provider_release.py new-key --key D:\keys\computetorrent-release.pem
```

Commit the changed `release_key.py`, copy it to `desktop/05-desktop-app-shell/`, and publish with
`publish_update.ps1 -SigningKey D:\keys\computetorrent-release.pem`. A build without a key installs no
updates. Older apps still install this first release; from then on they require a signature. A
signature is valid for 90 days, so sign again if a release stays current for longer.

## 4. TLS for the coordinator

The app refuses public `ws://` addresses, because join codes, credentials and prompts would be
readable on the way. One exception remains for the current server: `PLAINTEXT_COORDINATORS` in
`production_seeder.py`. To remove it, point a domain name at the server, open ports 80 and 443, and
run a TLS proxy such as Caddy with this configuration:

```
coordinator.example {
    reverse_proxy 127.0.0.1:8001
}
```

Then set `COMPUTETORRENT_COORDINATOR_WS_URL=wss://coordinator.example/ws/seeder`, use the same
address in the apps and the fleet portal, and empty `PLAINTEXT_COORDINATORS`.
