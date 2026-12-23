---
title: "Configure your installation"
sidebar_label: "Configure"
sidebar_position: 2
description: "The settings a self-hoster changes, grouped by task, and how Docker Compose applies them."
---

# Configure your installation

This guide covers the settings you are likely to change, grouped by what you want to do. Every
setting is an environment variable that starts with `DM_`. The complete list, with types and
defaults, is in [Configuration settings](../../reference/configuration.md). The source of truth is
[`app/config.py`](gh:app/config.py).

## How DossierMD reads settings

DossierMD reads settings from the process environment, then from a `.env` file in its working
directory. Names are not case-sensitive. Most list values, such as `DM_BROWSER_USER_ORIGINS`, are
JSON: `["https://app.example.com"]`. A few, such as `DM_TRUSTED_PROXY_PEERS`, are comma-separated;
the reference says which.

With Docker Compose, three things decide what a container sees:

1. `.env` in the repository folder. The `api` and `worker` services load it whole.
2. The `environment:` block of each service in the Compose file: on a server
   [`compose.selfhost.yml`](gh:compose.selfhost.yml), in development
   [`docker-compose.yml`](gh:docker-compose.yml). It wins over `.env`.
3. Your own override file, which wins over both. In development, Compose reads
   `docker-compose.override.yml` beside the main file by itself. On a server, name it in `.env`
   after the main file: `COMPOSE_FILE=compose.selfhost.yml:compose.override.yml`.

The Compose file fixes some values on purpose. It points the API and the worker at the `db`,
`redis`, `kms` and parser-runner containers, sets the key-service backend, and blanks
`DM_MASTER_KEY` on the API and the worker so that only the `kms` container holds it. On a server,
it also fixes the production values (`DM_ENVIRONMENT`, `DM_SESSION_MODE`, the cookie and proxy
rules) and builds every address from `DM_APP_HOST` and `DM_ADMIN_HOST`. Setting these in `.env`
has no effect: `DM_DATABASE_URL`, `DM_REDIS_URL`, `DM_KMS_BACKEND`, `DM_KMS_SERVICE_URL`,
`DM_PARSER_RUNNER_URL`, `DM_DB_POOL_SIZE` and `DM_DB_MAX_OVERFLOW`. To change one, override it
per service:

```yaml
# compose.override.yml
services:
  api:
    environment:
      DM_DB_POOL_SIZE: "20"
```

After you change `.env` or an override, run `docker compose up -d --wait`. Compose recreates the
containers whose configuration changed.

## Production or development

`DM_ENVIRONMENT` is `development` (the default), `staging` or `production`. In `staging` and
`production`, the API and the worker check the configuration at start-up and refuse to run with
an insecure default. The check is `validate_for_production` in
[`app/config.py`](gh:app/config.py#Settings.validate_for_production). It lists every problem at once, under
`Insecure production configuration:`.

In every environment, development included, they also refuse the published `DM_JWT_SECRET`
(`dev-only-change-me`), an empty one or one with less than 32 bytes of entropy, and a degenerate master key (fewer than 8 different byte
values, such as all zeros). The `kms` container refuses the degenerate key too. The check is
[`validate_startup_secrets`](gh:app/config.py#validate_startup_secrets).

Use `production` for any installation that holds real data. The settings in
[Install DossierMD on a server](install-on-a-server.md#2-write-the-production-settings) pass the
check.

## Secrets

| Setting | What it is | Requirement in production |
| --- | --- | --- |
| `DM_MASTER_KEY` | The master key. It wraps the authenticator-app secrets, Email-in tokens and connector credentials, the data key of a family created under `compat`, and the key service derives the sign-in keys from it. | 32 bytes, base64 or hex. Read only by the `kms` container under Compose. |
| `DM_JWT_SECRET` | Signs the access tokens of both login realms. | At least 32 bytes of randomness. |
| `DM_KMS_SERVICE_TOKEN` | The API's credential for the key service. | At least 32 characters, not the `dev-only` default. |
| `DM_KMS_WORKER_TOKEN` | The worker's credential for the key service. | At least 32 characters, different from the API's token. |
| `DM_KMS_PROBE_TOKEN` | The API's readiness-check credential. It can only wrap a block of zeros. | At least 32 characters, different from both other tokens. |
| `DM_AI_SERVICE_TOKEN` | The API's and the worker's credential for the AI service. | At least 32 characters. |
| `DM_PARSER_RUNNER_TOKEN` | The API's and the worker's credential for the parser runner. | At least 32 characters. |

Generate the tokens and the JWT secret with
`python3 -c "import secrets;print(secrets.token_urlsafe(48))"`. [Keep the master key in the KMS
sidecar](run-the-kms-sidecar.md) explains the three key-service tokens.

## Key custody

| Setting | Notes |
| --- | --- |
| `DM_TNO_MODE` | `enforce`, the value `.env.example` and `docker-compose.yml` set and production requires: each new family gets no key the server can open on its own, and its members' apps send keys with their requests. `compat`, the code's default, is for tests and for an installation that still holds families created before this mode. Set the same value on `api`, `worker` and `kms`. |
| `DM_RECOVERY_HSM_TOKEN`, `DM_RECOVERY_HSM_SEED` | Turn on the optional 72-hour recovery service, which keeps an escrow copy of each family's standard keys and releases it after a 72-hour notice. It stays off until both are set and real email works. The seed opens every escrow copy: keep it offline and never change it while recoveries are pending. |

The full rules, including the reverse-proxy route the recovery service needs, are in the
[configuration reference](../../reference/configuration.md#key-management) and its
[recovery service sections](../../reference/configuration.md#72-hour-recovery-service). What each
custody mode protects is in [the encryption
model](../../explanation/security/encryption-model.md#zero-standing-key-families).

## Public addresses

The browser, passkeys and email links all depend on the exact addresses people use.

| Setting | Set it to |
| --- | --- |
| `DM_WEB_BASE_URL` | The web app's address, such as `https://app.example.com`. Invitation, share, password-reset and sign-in links are built from it. Required outside development. |
| `DM_BROWSER_USER_ORIGINS` | A JSON list of the exact origins people open the web app from. |
| `DM_BROWSER_ADMIN_ORIGINS` | A JSON list with exactly one entry: the operator console's origin. |
| `DM_ADMIN_CONSOLE_ORIGIN` | That same console origin. It is also the console's passkey identity. |
| `DM_WEBAUTHN_RP_ID` | The host that patient passkeys are bound to, such as `app.example.com`. |
| `DM_WEBAUTHN_ORIGINS` | Comma-separated origins that patient passkeys are used from. |
| `DM_CORS_ORIGINS` | A JSON list of origins allowed to call the API from another origin. |
| `DM_BROWSER_COOKIE_MODE` | `secure` for HTTPS. `loopback` works only in development on `localhost`. |

An origin is a scheme, a host and an optional port, with no path and no trailing slash:
`https://app.example.com`. The patient and operator origins must be different.

:::warning[Passkeys are bound to their host]
A passkey only works for the `DM_WEBAUTHN_RP_ID` it was created under. If you rename the host
later, every patient passkey stops working and people must add new ones. The same holds for the
operator console's origin.
:::

## Sessions and sign-in tokens

| Setting | Notes |
| --- | --- |
| `DM_SESSION_MODE` | `enforce` serves server-side sessions, which the web app and the operator console need to sign in. Once any session exists, you cannot go back to `prepare`: the API refuses to start. |
| `DM_AUTH_DEPLOYMENT_EPOCH` | A random UUID for this installation. Set it once and never change it. |
| `DM_AUTH_REGION` | A short name for this installation, such as `home`. Not `development`. |
| `DM_AUTH_USER_ISSUER`, `DM_AUTH_ADMIN_ISSUER` | Two different HTTPS addresses that identify who issued a token, such as your web app's and your console's. |
| `DM_AUTH_USER_AUDIENCE`, `DM_AUTH_ADMIN_AUDIENCE` | Two different names, such as `dossiermd:home:user` and `dossiermd:home:admin`. |

Production requires all six `DM_AUTH_*` values to be set explicitly. The session lifetimes
(`DM_SESSION_IDLE_TTL_SECONDS` and the others) have safe defaults. [Authentication, sessions and
account recovery](../../explanation/security/authentication-and-sessions.md) explains the model.

## Behind a reverse proxy

`DM_CLIENT_IP_MODE` decides where the API takes the client's address from. It matters for rate
limits and for the sign-in alerts that show where a sign-in came from. Production requires an
explicit value.

| Value | Use it when |
| --- | --- |
| `direct` | Browsers connect to the API's port with nothing in between. Forwarding headers are ignored. |
| `caddy` | A proxy you run forwards to the API. Also set `DM_TRUSTED_PROXY_PEERS`. |
| `unverified_proxy` | Something sits in front that you cannot verify. The API records no client address. |

`DM_TRUSTED_PROXY_PEERS` lists who may set `X-Forwarded-For`. Use `service:<name>` for a Compose
service, such as `service:edge`, or exact IP addresses and narrow ranges. Whole private ranges such
as `10.0.0.0/8` are refused. Make the API's port reachable only by the proxy.

## Email

| Setting | Notes |
| --- | --- |
| `DM_EMAIL_BACKEND` | `console` prints each email to the API log. `smtp` sends it. Production requires you to choose one explicitly. |
| `DM_EMAIL_FROM` | The sender address. |
| `DM_SMTP_HOST`, `DM_SMTP_PORT`, `DM_SMTP_USERNAME`, `DM_SMTP_PASSWORD` | Your SMTP account. The default port is 587. |
| `DM_SMTP_USE_TLS` | Keep `true`. |
| `DM_EMAIL_VERIFICATION` | `true` (the default) confirms an email address with a six-digit code before the account exists. |

SMTP mail needs Redis as well as your mail account, because Redis holds the sending limits. While
Redis is down no mail goes out, and signing up, resetting a password and sending or checking an
email code answer `503`. They work again as soon as Redis is back.

With `DM_EMAIL_VERIFICATION=true`, production requires SMTP. If your server cannot send mail, set
it to `false` together with `DM_SIGNUP_MODE=invite`: production refuses verification off while
sign-up is open, because anyone could then sign up with any address without proving it. Sign-up
is then instant for the people you invite, and the register form will tell anyone whether an
address already has an account.

## The terms new accounts accept

Every new login confirms that the person is 18 or over, accepts your terms and privacy policy, and
consents to processing of health data. The controller defaults to DossierMD and the two links are
empty, so the sign-up form and Settings show no link until you set them. Point them at your own:

| Setting | Notes |
| --- | --- |
| `DM_ACCOUNT_POLICY_CONTROLLER` | The name of whoever is responsible for the data: you. |
| `DM_ACCOUNT_TERMS_URL`, `DM_ACCOUNT_PRIVACY_URL` | Your documents. Empty shows no link. |
| `DM_ACCOUNT_TERMS_VERSION`, `DM_ACCOUNT_PRIVACY_VERSION`, `DM_ACCOUNT_HEALTH_CONSENT_VERSION` | Up to 20 characters each. Change the version whenever the wording or the linked text changes. |

DossierMD records the version and the exact wording each account accepted.

## Who can create an account

By default anyone who can reach your server can sign up and create their own family on it. Once
your own accounts exist, close sign-up:

```ini
DM_SIGNUP_MODE=invite
```

The sign-up form then says that accounts are by invitation only, and the server refuses any new
account outside an invitation, including a sign-up whose emailed code was sent before you closed
it. Invitations to your family keep working. Do this on any installation that the internet can
reach.

## Database and schema

| Setting | Notes |
| --- | --- |
| `DM_AUTO_CREATE_SCHEMA` | `true` runs the migrations when the API starts. Production requires `false`: run `python -m app.cli migrate` yourself, as in [Upgrade to a new release](upgrade.md). |
| `DM_DB_SSL` | For a managed PostgreSQL outside Compose: `require`, or `verify-full` with the provider's CA. Empty means no TLS. |

The Compose database uses the user `dossiermd` and the password in `DM_POSTGRES_PASSWORD`, which
`scripts/make_env.py` generates; Compose refuses to start without it. The database is reachable
only on an internal Docker network that the API and the worker join. Postgres reads the password
only when it first creates the database: to change it later, run `ALTER USER` as well.

## Where file contents are stored

Uploaded files and photos are always stored encrypted. `DM_BLOB_BACKEND` decides where the
ciphertext goes:

| Value | Where | Also set |
| --- | --- | --- |
| `db` (default) | In PostgreSQL, so a database dump includes it. | Nothing. |
| `fs` | Files under a directory. | `DM_BLOB_FS_ROOT`. Under Compose it must be a volume mounted into both `api` and `worker` and writable by the container user (uid 10001), because their root filesystems are read-only. |
| `s3` | An S3-compatible bucket. | `DM_BLOB_S3_BUCKET`, `DM_BLOB_S3_ENDPOINT_URL`, `DM_BLOB_S3_REGION`, `DM_BLOB_S3_ACCESS_KEY`, `DM_BLOB_S3_SECRET_KEY`. |

A change applies to new files. Existing files stay where they were written, so keep the earlier
store available and its settings in place. The erasure ledger does move with the setting: stop
`api` and `worker`, copy the `erasure-ledger/` and `erasure-ledger-index/` folders from the earlier
store (with `db`, from `DM_ERASURE_LEDGER_DIR`) to the new one, then change the setting. Without
them the API refuses to start.

`DM_MAX_UPLOAD_MB` (default 25) caps an upload. The parser runner reads at most 25 MB of one
document whatever this says.

## Limits per family

`DM_DEFAULT_MEMBER_SEATS`, `DM_DEFAULT_USER_SEATS` and `DM_DEFAULT_STORAGE_MB` cap people, logins
and storage for each new family. Empty means unlimited, which is the self-hosting default.
Existing families keep the limits they were created with.

## Optional features

| Setting | What it turns on |
| --- | --- |
| `DM_ARCHIVE_IMPORT_ENABLED` | People can import a portable archive from the app. Off by default. The `import-archive` command works either way. |
| `DM_MEASUREMENT_COMPACTION` | `on` packs device readings older than `DM_MEASUREMENT_COMPACT_AFTER_DAYS` (30) into encrypted day chunks, which saves a lot of space for wearable and CGM history. `.env.example` sets `on`. Use `shadow` for one night first on an existing large installation. |
| `DM_WITHINGS_CLIENT_ID`, `DM_OURA_CLIENT_ID` and the other connector pairs | Each health-device connection stays off until you register an app with that vendor and set its client id and secret. |

Features inside the apps, such as the assistant, Email in or the hub builder, are switched on and
off in the operator console under **Feature flags**. Most flags start on. Features that are not
ready for launch, or that open a new way for data to come in or go out, such as Email in and the
hub builder, start off ([ADR-0034](/adr/0034-new-features-ship-switched-off)).

Separate guides cover [the AI features](enable-ai-features.md), [malware
scanning](enable-malware-scanning.md), [Email in](enable-email-in.md) and [the KMS
sidecar](run-the-kms-sidecar.md).

## Audit log retention

The nightly prune keeps routine audit rows for `DM_AUDIT_RETENTION_DAYS_ROUTINE` (90) days,
standard rows for `DM_AUDIT_RETENTION_DAYS` (365) and security rows, such as sign-ins and sharing
changes, for `DM_AUDIT_RETENTION_DAYS_SECURITY` (730). Set a window to `0` to keep that class
forever.
