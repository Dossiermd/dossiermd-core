---
title: "Troubleshooting"
sidebar_label: "Troubleshooting"
sidebar_position: 13
description: "The messages a self-hosted DossierMD shows when something is wrong, what each one means and how to fix it."
---

# Troubleshooting

This page lists the problems self-hosters meet most often, with the exact message DossierMD
shows and the fix. Most messages appear in a service's log. Read one with:

```bash
docker compose logs api
```

Use `worker`, `kms`, `ai` or `clamav` in place of `api` for the other services.

Once the API starts, `docker compose exec api python -m app.cli doctor` checks the settings,
database, storage, proxy and HTTPS address in one go and says what to fix for each failure. If Caddy
signs its own certificates, [give the check its root
certificate](install-on-a-server.md#4-start-dossiermd) first, or the HTTPS checks fail.

## The API does not start

### `Insecure development configuration:`

In every environment, development included, the API and the worker refuse two published or
unsafe secrets. The message lists both problems if both apply.

| Line starts with | Fix |
| --- | --- |
| `DM_JWT_SECRET must be set to a strong random value` | `DM_JWT_SECRET` is empty or still `dev-only-change-me`, which anyone can read in the source. Set it to the output of `python3 -c "import secrets;print(secrets.token_urlsafe(48))"`. |
| `DM_MASTER_KEY is a degenerate key` | The key has fewer than 8 different byte values, such as 32 zero bytes. The `kms` container refuses it too, with the same words. Move your data to a new key. See [Rotate the master key](rotate-the-master-key.md#if-the-old-key-is-degenerate). |

### `Insecure production configuration:`

With `DM_ENVIRONMENT=production` or `staging`, the API and the worker check the configuration at
start-up and stop if anything is unsafe. These checks include the two above. The message lists
every problem at once, one per line. Fix all of them, then run `docker compose up -d`. The common
lines:

| Line starts with | Fix |
| --- | --- |
| `DM_JWT_SECRET must be set` or `DM_JWT_SECRET is too weak` | Set `DM_JWT_SECRET` to the output of `python3 -c "import secrets;print(secrets.token_urlsafe(48))"`. |
| `DM_KMS_SERVICE_TOKEN is the published development default` | Set the three `DM_KMS_*_TOKEN` values. See [Keep the master key in the KMS sidecar](run-the-kms-sidecar.md). |
| `DM_MASTER_KEY must NOT be set on the app` | The API can see the master key. Under Compose this happens only if an override puts it back. Remove it from the `api` and `worker` services. |
| `DM_AUTO_CREATE_SCHEMA must be false` | Set it to `false` and run migrations yourself. See [Upgrade to a new release](upgrade.md#5-migrate-the-database). |
| `DM_WEB_BASE_URL must be set` | Set it to the web app's address, such as `https://app.example.com`. |
| `DM_WEB_BASE_URL must be an https:// address` or `DM_PUBLIC_BASE_URL must be an https:// address` | Use the `https://` address people open. Links in email carry tokens, so they never go over plain HTTP. |
| `DM_CORS_ORIGINS must list only https:// origins` | List only your HTTPS origins, such as `["https://app.example.com","https://admin.example.com:7402"]`. Remove the `localhost` development defaults. |
| `DM_ADMIN_CONSOLE_ORIGIN is not a usable operator console origin` | Set it to the operator console's own `https://` origin, with a DNS name and no path, different from the patient app's. |
| `DM_EMAIL_VERIFICATION is on but no mail transport is configured` | Configure SMTP, or set `DM_EMAIL_VERIFICATION=false` with `DM_SIGNUP_MODE=invite`. |
| `DM_EMAIL_VERIFICATION=false with DM_SIGNUP_MODE=open` | Configure SMTP and keep verification on, or set `DM_SIGNUP_MODE=invite`. |
| `DM_EMAIL_BACKEND must be selected explicitly` | Set `DM_EMAIL_BACKEND=smtp` or `DM_EMAIL_BACKEND=console`. |
| `DM_CLIENT_IP_MODE must be selected explicitly` | Set `direct`, or `caddy` with `DM_TRUSTED_PROXY_PEERS`. See [Configure your installation](configure.md#behind-a-reverse-proxy). |
| `DM_BROWSER_USER_ORIGINS requires explicit nonempty HTTPS origins` | Set it, and `DM_BROWSER_ADMIN_ORIGINS`, to HTTPS origins. |
| `DM_AUTH_` | Set all six `DM_AUTH_*` values. The epoch must be a random UUID, the region must not be `development`, and the two issuers and the two audiences must differ. |
| `DM_MASTER_KEY is a degenerate key` | See [Rotate the master key](rotate-the-master-key.md#if-the-old-key-is-degenerate). |
| `DM_WEBAUTHN_RP_ID must be your registrable domain` | Set it to your host, not `localhost`. |
| `DM_WEBAUTHN_ORIGINS must list only your public origins` | Set it to your HTTPS origins, not `localhost`. |
| `DM_KMS_BACKEND=local keeps the master key in application memory` | Use the key service, which Compose does by default, or accept the risk with `DM_ALLOW_LOCAL_KMS_IN_PROD=true`. |

[Install DossierMD on a server](install-on-a-server.md#2-write-the-production-settings) has a set
of production settings that passes every check.

### `DM_KMS_PROBE_TOKEN must be at least 32 ASCII characters`

The API needs its own readiness-check token for the key service. Set `DM_KMS_PROBE_TOKEN` to a
new random value, different from the other two tokens.

### `Loopback cookies require development and loopback origins.`

`DM_BROWSER_COOKIE_MODE=loopback` comes from `.env.example` and only works in development, on
`localhost` addresses. On a server, set `DM_BROWSER_COOKIE_MODE=secure`.

### `Patient and operator browser origins must be separate.`

An origin appears in both `DM_BROWSER_USER_ORIGINS` and `DM_BROWSER_ADMIN_ORIGINS`. The web app
and the console need different origins.

### `Browser origins must be exact scheme://host[:port] origins.`

An origin has a path, a trailing slash, a wildcard or a space. Write it as
`https://app.example.com`.

### `prepare cannot serve enforced authentication state`

`DM_SESSION_MODE` was changed back to `prepare` after people signed in with `enforce`. That change
cannot be undone. Set `DM_SESSION_MODE=enforce` again.

### `DM_TRUSTED_PROXY_PEERS is required for the proxy profile.`

`DM_CLIENT_IP_MODE=caddy` needs `DM_TRUSTED_PROXY_PEERS`, such as `service:edge`. The reverse
error means you set trusted peers with a mode that doesn't use them. An error that proxy peers must
not cover a whole range means a value such as `10.0.0.0/8` is too wide: name the proxy itself.

### The Compose file is rejected

Docker Compose older than 2.20 does not understand `required: false` on a dependency and rejects
the whole file. `compose.selfhost.yml` needs 2.24 or later. Check with `docker compose version` and update Docker.

## The key service

### `kms` exits, or `/readyz` answers `kms unavailable`

Read `docker compose logs kms`. The common messages:

| Message | Fix |
| --- | --- |
| `DM_MASTER_KEY is required` | Set `DM_MASTER_KEY` in `.env`. |
| `DM_MASTER_KEY must decode (base64 or hex) to exactly 32 bytes` | The key is damaged or incomplete. Restore it from your copy. |
| `DM_KMS_SERVICE_TOKEN must be at least 32 characters` | Set a longer token. |
| `DM_KMS_WORKER_TOKEN must differ from DM_KMS_SERVICE_TOKEN` | Use three different tokens. |
| `a KMS token is the published development default; set real tokens` | Set the three `DM_KMS_*_TOKEN` values for production. |

:::danger[Do not generate a new master key to make the error go away]
If `DM_MASTER_KEY` was lost or changed, a new key cannot read the existing data. Put back the key
that was in use. If it is gone, see [Back up and restore](back-up-and-restore.md).
:::

### `DM_MASTER_KEY is not set`

You run the API outside Compose with `DM_KMS_BACKEND=local`, and the key is missing from its
environment. Set it, or run the API under Compose.

## The worker

### The worker has stopped on a new installation

On a new database, the worker can start before the API has created the tables, and stop. Start it
again once `api` is healthy:

```bash
docker compose up -d worker
```

In production, `compose.selfhost.yml` runs the migrations in its `migrate` service before the API
starts, and this does not happen. If `migrate` failed, read `docker compose logs migrate`.

### `restore replay is incomplete; run reapply-erasures before serving`

A database or family restore did not finish replaying recorded erasures. The worker and the API
refuse to serve until it does. Check what is pending, then finish it:

```bash
docker compose run --rm worker python -m app.cli restore-status
docker compose run --rm worker python -m app.cli reapply-erasures
```

## Signing up and signing in

### The sign-up code never arrives

With `DM_EMAIL_BACKEND=console`, DossierMD prints every email to the API log instead of sending
it. Find the code with:

```bash
docker compose logs api | grep "DossierMD code"
```

With `smtp`, check the `DM_SMTP_*` settings, and look in the API log for a failed send.
`docker compose exec api python -m app.cli doctor --send-to you@example.com` sends a test
message with them.

### "This setup link has expired or was already used."

A first-owner link from `bootstrap-owner` works once, for an hour, and stops working once any
account owns a family. If no owner exists yet, run `docker compose exec api python -m app.cli
bootstrap-owner` again for a new link. Otherwise the owner invites you.

### Sign-up or sign-in fails with `session_not_enabled`

Sign-up and sign-in fail in the web app, and the API's answer, visible in the browser's network
panel, carries the code `session_not_enabled`. The API answers this way when
`DM_SESSION_MODE=prepare`. The web app and the console
sign in through server-side browser sessions, which only `enforce` serves. Set
`DM_SESSION_MODE=enforce` and run `docker compose up -d`.

### Sign-in fails with `csrf_failed`

The browser's origin is not in `DM_BROWSER_USER_ORIGINS` (or `DM_BROWSER_ADMIN_ORIGINS` for the
console). Open the app at exactly the address listed there. On your own computer that is
`http://localhost:7401`. The development setup does not work from another device on your network,
because loopback cookies work only on `localhost`.

### "Disallowed CORS origin"

A page on an origin that is not in `DM_CORS_ORIGINS` called the API directly. Add that origin, or
serve the app and the API from one origin, as the install guide does.

### Passkeys stopped working

Passkeys are bound to `DM_WEBAUTHN_RP_ID`, and the console's passkeys to its origin. If either
changed, existing passkeys no longer match. Put the old value back, or ask people to add new
passkeys.

## Files

### "Document processing is unavailable. Please try again."

Uploading documents, importing health-data files and GPS routes, filing emailed attachments and
voice logging use an isolated parser runner. `compose.selfhost.yml` starts it as the
`parser-runner` service: check that it is running and healthy with `docker compose ps
parser-runner`, and read `docker compose logs parser-runner`. The development file,
`docker-compose.yml`, does not start one, so there these actions answer with this message. Meal
photos also go through the runner, and are refused as unreadable. The rest of the app works.

### Files stay on "Checking file…"

Malware scanning is on and the scan has not run. Check that `clamav` and `worker` are running and
healthy. Files stored before scanning was turned on need
`docker compose exec worker python -m app.cli rescan --all`. See [Turn on malware
scanning](enable-malware-scanning.md).

## Operator commands

### `error: --recovery-code is required`

`export` or `archive` was run for a
[zero-standing-key family](../../explanation/security/encryption-model.md#zero-standing-key-families).
The server holds no key for it. Add `--recovery-code '<24 words>'` with that family's recovery
phrase, or have a member download the archive from **Your data** in the app.

The commands that take no recovery phrase, such as `reindex`, `compact`, `import-archive` and
`rotate-dek`, cannot open such a family.
### `the enrollment file's directory must be private to this user`

`create-admin` and the other operator commands refuse to write a code into a shared directory such
as `/tmp`. Make a private one first: `docker compose exec worker sh -c 'mkdir -p -m 700 /tmp/operator'`.

### `the enrollment file already exists; choose a new path`

The command never overwrites a file. Delete the old file or use a new name.

### `error: backup restore failed.`

`restore` needs an isolated restore runner, which the Compose containers do not provide. See
[Back up and restore](back-up-and-restore.md#restore-a-family-from-an-encrypted-backup). The same
message also covers a damaged backup, a backup over the size limits, and a wrong recovery phrase:
any wrong phrase for a zero-standing-key family, which has no checksum, and one that passes the
checksum for a legacy family.

### `that doesn't look like a valid recovery phrase`

A word of a legacy family's recovery phrase is mistyped, missing or out of order. Check it
against your copy.

## Checking health

`/readyz` answers `{"status":"ready","redis":"ok"}` when the API can serve. `"redis":"degraded"`
means the API is serving but Redis does not answer. When the API cannot serve, it answers 503 with
one of these reasons:

| Reason | Meaning |
| --- | --- |
| `database busy` | The API could not get a database connection in time. |
| `restore replay incomplete` | A restore has not finished. See above. |
| `kms unavailable` | The key service cannot be reached or refused the readiness wrap. |

On your own computer, check it with `curl http://localhost:7400/readyz`. The code is in
[`app/api/health.py`](gh:app/api/health.py#readyz).

## Related

- [Monitor your installation](monitor-your-install.md): what to watch so that you see a problem before the people using it do
- [Release notes](/release-notes): the steps each release needs. A server that refuses to start after an upgrade usually needs one of them.
