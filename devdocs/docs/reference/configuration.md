---
title: "Configuration settings"
sidebar_label: "Configuration"
sidebar_position: 1
description: "Every DM_* setting read by the API, the worker and the sidecars, with its type, default and effect."
---

# Configuration settings

This page lists every setting a self-hoster can set: the `DM_*` settings of the API and worker (the `Settings` class in [`app/config.py`](gh:app/config.py#L112)), the settings read by the key service, AI sidecar, parser runner and restore runner, and the build-time variables of the web app and operator console. For how to choose values for a real installation, see [Configure your installation](../how-to/self-hosting/configure.md). The template with comments is [`.env.example`](gh:.env.example). The [Config lab](../playground/config-lab.mdx) builds a `.env` from a few questions and checks one against the start-up rules.

## How settings are read

- The API and worker read each setting from an environment variable of the same name, or from a `.env` file in the working directory. The environment wins. Names are not case-sensitive.
- Booleans accept `true` and `false`. Durations are in the unit the name says (`_SECONDS`, `_MS`, `_DAYS`).
- List settings take a JSON array, for example `DM_CORS_ORIGINS=["https://app.example.com"]`, unless the table says comma-separated.
- With Docker Compose, the `api` and `worker` containers read `.env` and then get some values forced by [`docker-compose.yml`](gh:docker-compose.yml). The sidecars do not read `.env` directly; Compose passes them selected values. See [Services, ports and networks](./services-and-ports.md).
- An invalid value stops the process at startup. The error names the setting but never echoes its value.

### Startup checks

`DM_ENVIRONMENT` is `development`, `test`, `staging` or `production`; any other value refuses to start, so a typo such as `prod` cannot skip the checks. In `staging` and `production`, [`validate_for_production`](gh:app/config.py#L1191-L1560) runs at API and worker startup and refuses to start on any insecure value. Rows below that say **Startup check** describe what it requires. A few checks run only when `DM_ENVIRONMENT=production`; those rows say so.

Some checks run in every environment: [`validate_startup_secrets`](gh:app/config.py#L1163-L1189) refuses an empty `DM_JWT_SECRET`, the published default or one with less than 32 bytes of entropy, and a degenerate `DM_MASTER_KEY` (the `kms` container refuses that key too); browser origins must be exact `scheme://host[:port]` values, the patient and operator origin lists must not overlap, `DM_TRUSTED_PROXY_PEERS` must match `DM_CLIENT_IP_MODE`, and `DM_MEASUREMENT_COMPACT_AFTER_DAYS` must be at least 7. With `DM_KMS_BACKEND=service` the API also checks `DM_KMS_PROBE_TOKEN` at startup in every environment.

## Required secrets

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_MASTER_KEY` | secret | empty | The 32-byte master key, as base64 or hex. It wraps the server's own secrets and each legacy family's data key, and the sign-in keys derive from it unless `DM_KHS_SEED` is set; it does not open a zero-standing-key family. Generate it with `python -m app.cli gen-key`. Required by the `local` key backend and by the `kms` container. **Startup check:** with `DM_KMS_BACKEND=local` it must decode to exactly 32 bytes; with `service` it must not be set on the API or worker. In every environment, the API, the worker and the key service refuse a key with fewer than 8 distinct byte values, such as all zeros. |
| `DM_KHS_SEED` | secret | empty | Optional, 32 random bytes as base64 or hex: the seed the OPAQUE sign-in keys, the server's signing key and the public vault key check derive from. Empty means `DM_MASTER_KEY`. Read only where the master key is: the `kms` container, or the API and worker with `DM_KMS_BACKEND=local`. Pin it before [rotating the master key](../how-to/self-hosting/rotate-the-master-key.md). **Startup check:** with `service` it must not be set on the API or worker. |
| `DM_JWT_SECRET` | secret | `dev-only-change-me` | Signs access tokens for both the patient and operator realms. **Startup check:** in every environment, development included, it must not be empty or the published default. In `staging` and `production` it must also carry at least 32 bytes of entropy, for example `python -c "import secrets; print(secrets.token_urlsafe(48))"`. |
| `DM_KMS_SERVICE_TOKEN` | secret | empty | The API's credential for the key service. Required with `DM_KMS_BACKEND=service`. **Startup check:** at least 32 characters, not the published development default. |
| `DM_KMS_WORKER_TOKEN` | secret | empty | The worker's credential for the key service, different from the API's. Read only by the `kms` container; Compose passes it to the worker as its `DM_KMS_SERVICE_TOKEN`. |
| `DM_KMS_PROBE_TOKEN` | secret | empty | The API's separate credential for its readiness probe. The key service lets it wrap 32 zero bytes and nothing else. Required with `service`, checked at API startup in every environment: at least 32 ASCII characters and different from `DM_KMS_SERVICE_TOKEN`. The key service also requires it to differ from the worker's token. |
| `DM_AI_SERVICE_TOKEN` | secret | empty | The credential the API and the worker present to the AI service, which refuses every call but `/health` without it. The AI service reads the same variable and refuses to start without one of at least 32 characters. **Startup check:** in `staging` and `production`, at least 32 characters whenever `DM_AI_SERVICE_URL` is set. |

[`scripts/make_env.py`](gh:scripts/make_env.py) creates a `.env` from `.env.example` with all six generated. By default it also sets `DM_ENVIRONMENT=production`, `DM_AUTO_CREATE_SCHEMA=false` and `DM_BROWSER_COOKIE_MODE=secure`, so the production start-up checks run, and asks for the server's names, its data controller, its terms links and SMTP (or takes them as flags, listed by `--help`); `--dev` keeps the development values for a stack on your own computer. The Compose file has no fallback for the three key-service tokens or the AI service token: Docker Compose refuses to start until `.env` sets them.

## Installation

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_ENVIRONMENT` | string | `development` | `development`, `test`, `staging` or `production` (case and spaces ignored; anything else refuses to start). Selects the startup checks above; also read by the `kms` container. |
| `DM_DEPLOYMENT_KIND` | `self_hosted` \| `hosted` | `self_hosted` | Leave `self_hosted`. `hosted` turns on additional checks for the project's hosted service. |
| `DM_DEPLOYMENT_REGION` | string | empty | Your own short name (at most 64 characters) for where this installation keeps its data. Optional; it becomes part of the Email in processing statement. |
| `DM_APP_NAME` | string | `DossierMD` | The title of the API's OpenAPI schema. |
| `DM_DEBUG` | bool | `false` | Not read by the application. |
| `DM_DEVELOPMENT_DOCS` | bool | `false` | Development only: registers the API documentation routes with FastAPI. A middleware in `app/main.py` refuses `/docs`, `/redoc` and `/openapi.json` with 404 in every environment, so this has no visible effect. **Startup check:** must be `false` outside development. |
| `DM_SQL_ECHO` | bool | `false` | Logs every SQL statement with its parameters, which include ciphertext, password hashes and health data. Local debugging only. **Startup check:** must be `false`. |
| `DM_API_WORKERS` | int | `2` | Number of uvicorn worker processes in the API image. Read by the image's start command, not by `Settings`. Database connections scale with it. Compose sets `2` in `docker-compose.yml`, so a value in `.env` has no effect. |
| `DM_EXTENSIONS` | comma-separated | empty | Python modules to load as extensions, by module name. An extension can add API routes, background jobs, database tables, feature flags and its own start-up checks. Only the modules named here are imported; an installed package that is not named is never loaded. Empty means none, which is what a self-hosted installation runs. Whatever is named runs with the same access as the server itself, so name only code you trust. The API and the worker log the loaded set when they start. **Startup check:** each name must be importable and built for this server's extension interface version, in every environment. |

## Database

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_DATABASE_URL` | string | `postgresql+asyncpg://dossiermd@localhost:5432/dossiermd` | SQLAlchemy URL of the PostgreSQL database (the default carries no password: set the whole URL when you run without Compose). Compose sets it to the `db` container, with the password from `DM_POSTGRES_PASSWORD` (a Compose-only setting; Compose refuses to start without it). Production refuses the development password. |
| `DM_AUTO_CREATE_SCHEMA` | bool | `true` | Runs the migrations (core, then each extension) at startup. Development only; in production run migrations yourself. **Startup check:** must be `false`. |
| `DM_DB_ROLE` | string | `api` | Labels the process (`api` or `worker`) for observability. Compose sets it per container. |
| `DM_DB_POOL_SIZE` | int | `10` | Connections kept in this process's pool. The API and worker each have their own pool; keep the total under PostgreSQL's `max_connections`. |
| `DM_DB_MAX_OVERFLOW` | int | `10` | Extra connections allowed above the pool size. |
| `DM_DB_POOL_TIMEOUT` | float | `30.0` | Seconds to wait for a free pooled connection. |
| `DM_DB_LOCK_TIMEOUT_MS` | int | `10000` | Aborts a statement that waits longer than this for a lock. `0` waits forever. |
| `DM_DB_IDLE_IN_TXN_TIMEOUT_MS` | int | `900000` | Ends a session left idle inside a transaction after this long. `0` never does. |
| `DM_DB_SSL` | string | empty | TLS mode passed to asyncpg: `disable`, `allow`, `prefer`, `require`, `verify-ca` or `verify-full`. Empty means no TLS. Use `require` or `verify-full` for a managed database. |

## Redis

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_REDIS_URL` | string | `redis://localhost:6379/0` | Redis for the job queue, live updates and rate limits. **Startup check:** must not be empty, and the API refuses to start if Redis cannot be reached. In `development` the API instead runs background jobs inline and keeps retrying Redis. |
| `DM_REDIS_MAX_CONNECTIONS` | int | `50` | Cap on the shared Redis connection pool in each process. |

## URLs, origins and client addresses

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_WEB_BASE_URL` | string | empty | Base URL of the web app. Invitation, share, report, password-reset and intake links, and the health-provider OAuth redirect, are built from it. **Startup check:** this or `DM_PUBLIC_BASE_URL` must be set, and in `production` and `staging` each one that is set must be an `https://` address. In development an empty value falls back to `http://localhost:7401`. |
| `DM_PUBLIC_BASE_URL` | string | empty | Fallback for `DM_WEB_BASE_URL`. |
| `DM_SHARE_LINK_DEFAULT_DAYS` | int | `14` | Not currently read by the application. |
| `DM_CORS_ORIGINS` | list | `["http://localhost:7401", "http://127.0.0.1:7401", "http://localhost:7402", "http://127.0.0.1:7402"]` | Browser origins allowed to call the API cross-origin. **Startup check:** `production` and `staging` refuse `*` and any origin that is not `https://`, because the API allows credentials cross-origin. |
| `DM_CLIENT_IP_MODE` | string | unset | How the API learns a client's address, for rate limits and sign-in alerts. `direct`: the TCP peer, ignoring forwarding headers. `caddy`: the single `X-Forwarded-For` value, accepted only from a peer in `DM_TRUSTED_PROXY_PEERS`; the API port must then be reachable only through that proxy. `unverified_proxy`: no address is used, so there are no per-network rate-limit buckets. `app_platform`: like `caddy`, behind a trusted edge whose own ingress also sets a client-IP header, named in `DM_CLIENT_IP_HEADER`; when that header is present it must name the same address. One further value is reserved and refused. Unset means `direct` in development. **Startup check:** must be set explicitly in production and staging. Compose takes the API's value from `.env` only, with no default, and sets `unverified_proxy` on the worker. |
| `DM_CLIENT_IP_HEADER` | string | empty | `app_platform` only: the name of the client-IP header the edge's ingress sets, such as `x-edge-client-ip`. A request that carries it must hold one value naming the `X-Forwarded-For` address, or no address is used. Empty: no second check. **Startup check:** one header name, and only with `app_platform`. |
| `DM_TRUSTED_PROXY_PEERS` | comma-separated | empty | The reverse proxies trusted to forward addresses: IP addresses, canonical CIDRs, or `service:<name>` for a service name resolved through DNS (a single label, or a name ending in `.internal`). Required with `caddy`, refused with `direct` or `unverified_proxy`, checked in every environment. Ranges covering a whole private or default network are refused. |
| `DM_TRUST_PROXY_HEADERS` | bool | `false` | Deprecated. **Startup check:** `true` conflicts with `direct` and needs an explicit `DM_CLIENT_IP_MODE`. Remove it. |
| `DM_MIN_CLIENT_VERSION_WEB` | string | empty | The lowest web app version the API serves, such as `1.4.0`. A web app that states a lower version gets HTTP 426 `client_upgrade_required` on every request and shows "Update required" with a reload prompt. Empty means no minimum. **Startup check:** must be empty or a version of one to four numeric parts, in every environment. See [Set a minimum app version](../how-to/self-hosting/set-a-minimum-app-version.md). |
| `DM_MIN_CLIENT_VERSION_ANDROID` | string | empty | The same for the Android app, which shows a link to Google Play. |
| `DM_MIN_CLIENT_VERSION_IOS` | string | empty | The same for the iOS app. |

## Sign-in, sessions and passkeys

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_JWT_ALGORITHM` | string | `HS256` | Signing algorithm for access tokens. |
| `DM_ACCESS_TOKEN_TTL_SECONDS` | int | `900` | Patient access-token lifetime. **Startup check:** positive, at most 900. |
| `DM_REFRESH_TOKEN_TTL_SECONDS` | int | `2592000` (30 days) | Patient refresh-token lifetime. **Startup check:** positive. |
| `DM_SESSION_IDLE_TTL_SECONDS` | int | `2592000` (30 days) | A patient session ends after this long unused. **Startup check:** positive, not above the absolute lifetime. |
| `DM_SESSION_ABSOLUTE_TTL_SECONDS` | int | `7776000` (90 days) | A patient session ends this long after sign-in, whatever its use. **Startup check:** positive. |
| `DM_ADMIN_ACCESS_TOKEN_TTL_SECONDS` | int | `300` | Operator access-token lifetime. **Startup check:** positive, at most 300. |
| `DM_ADMIN_SESSION_IDLE_TTL_SECONDS` | int | `1800` | Operator session idle limit. **Startup check:** positive, at most 1800, not above the absolute limit. |
| `DM_ADMIN_SESSION_ABSOLUTE_TTL_SECONDS` | int | `28800` (8 hours) | Operator session absolute limit. **Startup check:** positive, at most 28800. |
| `DM_SESSION_MODE` | `prepare` \| `enforce` | `prepare` | Whether sign-in uses server-side session records. The web app and the operator console always sign in through the browser cookie transport, which answers `503 session_not_enabled` unless this is `enforce`, so a browser cannot sign in under `prepare`. `.env.example` and the Compose fallback set `enforce`, and production and staging refuse to start with `prepare`. Under `enforce`, a browser that tries the native token transport to sign in gets `426 client_upgrade_required`. `enforce` is a one-way floor: once the database holds a server-side session, or `DM_LEGACY_ISSUANCE_CUTOFF` is set, the API refuses to start in `prepare`. See [Authentication, sessions and account recovery](../explanation/security/authentication-and-sessions.md). |
| `DM_AUTH_DEPLOYMENT_EPOCH` | UUID | `00000000-0000-0000-0000-000000000001` | A stable identifier of this installation, bound into session tokens and other signed records. **Startup check:** set explicitly to a real UUID; keep it the same across upgrades. |
| `DM_AUTH_REGION` | string | `development` | A namespace for this installation, bound into sessions. **Startup check:** set explicitly; lowercase letters, digits and hyphens, up to 32 characters, not `development`. |
| `DM_AUTH_USER_ISSUER` | string | `http://localhost:7400` | Token issuer for the patient realm. **Startup check:** an exact HTTPS URL with no credentials, query, fragment or wildcard. |
| `DM_AUTH_ADMIN_ISSUER` | string | `http://localhost:7402` | Token issuer for the operator realm. Same check, and it must differ from the patient issuer. |
| `DM_AUTH_USER_AUDIENCE` | string | `dossiermd:development:user` | Token audience for the patient realm. **Startup check:** set explicitly, not the default, no spaces or wildcards. |
| `DM_AUTH_ADMIN_AUDIENCE` | string | `dossiermd:development:admin` | Token audience for the operator realm. Same check, and it must differ from the patient audience. |
| `DM_BROWSER_USER_ORIGINS` | list | `["http://localhost:7401", "http://127.0.0.1:7401"]` | Exact origins of the patient web app, for browser sessions. **Startup check:** set explicitly, all HTTPS. |
| `DM_BROWSER_ADMIN_ORIGINS` | list | `["http://localhost:7402"]` | The operator console's origin, as a one-item list equal to `DM_ADMIN_CONSOLE_ORIGIN`. **Startup check:** set explicitly, HTTPS. |
| `DM_BROWSER_COOKIE_MODE` | `secure` \| `loopback` | `secure` | `secure` sets `Secure`, `__Host-` session cookies. `loopback` is for HTTP development and is refused unless `DM_ENVIRONMENT=development` and every browser origin is a loopback address. |
| `DM_ADMIN_CONSOLE_ORIGIN` | string | `http://localhost:7402` | The operator console's origin. Operator passkeys are bound to its host. It must be HTTPS (plain HTTP only for `localhost` in development), a hostname rather than an IP address, written without a default port, equal to `DM_BROWSER_ADMIN_ORIGINS`, and not a patient origin or one of `DM_WEBAUTHN_ORIGINS`. Outside local development its host must differ from `DM_WEBAUTHN_RP_ID`. In `production` and `staging` these rules are checked at startup, unless it is empty: an empty value means no console, and operator sign-in always refuses. Elsewhere they are checked when an operator signs in: if one fails, operator sign-in answers `503 operator_signin_unavailable`. |
| `DM_ADMIN_WEBAUTHN_RP_ID` | string | empty | Override for the operator passkey relying-party ID. If set, it must equal the console origin's host. |
| `DM_ADMIN_WEBAUTHN_ORIGINS` | list | `[]` | Override for the operator passkey origins. If set, it must be exactly `[DM_ADMIN_CONSOLE_ORIGIN]`. |
| `DM_ADMIN_PRIVATE` | bool | `false` | A console mode used by the project's hosted service. Leave `false`. |
| `DM_WEBAUTHN_RP_ID` | string | `localhost` | The patient passkey relying party: your registrable domain, without scheme or port. Passkeys are bound to it, so changing it later invalidates them. **Startup check (production):** not `localhost`. |
| `DM_WEBAUTHN_RP_NAME` | string | `DossierMD` | The name shown in passkey prompts. |
| `DM_WEBAUTHN_ORIGINS` | comma-separated | `http://localhost:7401,http://localhost:7400` | Origins allowed in patient passkey ceremonies. Android app origins use the form `android:apk-key-hash:<hash>`. **Startup check (production):** public HTTPS origins only. |
| `DM_PASSWORD_HIBP_ENABLED` | bool | `false` | Also checks new passwords against the Have I Been Pwned range API. The built-in list of common and breached passwords is always checked. |
| `DM_SUPERUSER_EMAILS` | comma-separated | empty | Legacy. A login with one of these emails gets the patient `is_superuser` flag once a code has verified its address, even with `DM_EMAIL_VERIFICATION=false`. The operator console does not use it. |

### Upgrading sessions from older releases

These three settings open a bounded window in which refresh tokens issued by a release before server-side sessions can be exchanged for a session. Leave them empty on a new installation.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_LEGACY_ISSUANCE_CUTOFF` | datetime with timezone | empty | Legacy refresh tokens issued at or after this time are refused. |
| `DM_LEGACY_REFRESH_UNTIL` | datetime with timezone | empty | End of the exchange window. Requires the cutoff, and must fall after it by at most 30 days. |
| `DM_LEGACY_REGIONAL_KEYS_ATTESTED` | bool | `false` | The operator's confirmation that the signing configuration is the one that issued the legacy tokens. The window opens only when this is `true`. |

## Key management

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_KMS_BACKEND` | `local` \| `service` \| `vault` | `local` | Where the master key lives. `local`: in the API and worker processes. `service`: in the separate key service; `docker-compose.yml` sets this on the API and worker, and a `local` or `vault` installation overrides it in `docker-compose.override.yml`. `vault`: in a HashiCorp Vault transit engine. `local` and `service` share one wrap format, so switching between them needs no re-wrap; Vault wraps use a different format. **Startup check:** any other value is refused, and `local` is refused unless `DM_ALLOW_LOCAL_KMS_IN_PROD=true`. See [Keep the master key in the KMS sidecar](../how-to/self-hosting/run-the-kms-sidecar.md). |
| `DM_ALLOW_LOCAL_KMS_IN_PROD` | bool | `false` | Accepts the `local` backend in production. Reasonable for a single-household installation where the operator is the data subject. |
| `DM_TNO_MODE` | `compat` \| `enforce` | `compat` | The key custody mode. `enforce`: the key service refuses to wrap or unwrap a family's key, and the API refuses the older paths that relied on it, so a family's keys reach the server only on its own members' requests. `compat`: families created before this mode keep working through the key service. The code's default is `compat`; `.env.example` and `docker-compose.yml` set `enforce`. Set the same value on the API, the worker and the key service. **Startup check:** must be `enforce`, and `DM_KMS_BACKEND=local` is then refused unless `DM_ALLOW_LOCAL_KMS_IN_PROD=true`. See [ADR-0059](/adr/0059-tno-zero-standing-key). |
| `DM_KMS_SERVICE_URL` | string | `http://kms:8002` | URL of the key service. **Startup check (with `service`):** set, and on a private network: a hostname with dots must end in `.internal`. |
| `DM_KMS_SERVICE_TIMEOUT_SECONDS` | float | `5.0` | Timeout for one key-service call. |
| `DM_VAULT_ADDR` | string | empty | Vault address. **Startup check (with `vault`):** set, and `https://`. |
| `DM_VAULT_TOKEN` | secret | empty | A static Vault token. Use AppRole instead where you can. |
| `DM_VAULT_ROLE_ID`, `DM_VAULT_SECRET_ID` | secret | empty | AppRole credentials. **Startup check:** either these or `DM_VAULT_TOKEN`. |
| `DM_VAULT_NAMESPACE` | string | empty | Vault Enterprise or HCP namespace. |
| `DM_VAULT_TRANSIT_MOUNT` | string | `transit` | Mount path of the transit engine. |
| `DM_VAULT_TRANSIT_KEY` | string | `dossiermd-dek` | Transit key name. Create it with `derived=true`, so each family's context is bound into its wrap. On a key without derivation Vault rejects every wrap and unwrap, so the mistake shows on first use. |
| `DM_VAULT_TIMEOUT_SECONDS` | float | `5.0` | Timeout for one Vault call. |

For the key hierarchy these settings protect, see [The encryption model](../explanation/security/encryption-model.md).

### Key service sidecar

Read by the `kms` container ([`kms/main.py`](gh:kms/main.py)). It refuses to start on any invalid value.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_MASTER_KEY` | secret | none | The master key, base64 or hex, 32 bytes. Required. |
| `DM_KHS_SEED` | secret | empty | The seed the OPAQUE sign-in keys, the server's signing key and the public vault key check derive from, base64 or hex, 32 random bytes. Empty means `DM_MASTER_KEY`. Set it to the current master key before [rotating the master key](../how-to/self-hosting/rotate-the-master-key.md); `rewrap-master` refuses otherwise. |
| `DM_KMS_SERVICE_TOKEN` | secret | none | The API's token, at least 32 characters. Required. |
| `DM_KMS_WORKER_TOKEN` | secret | empty | The worker's token, at least 32 characters and different from the API's. Without it, one token serves every caller and the service cannot tell the API from the worker. |
| `DM_KMS_PROBE_TOKEN` | secret | none | The readiness-probe token, at least 32 ASCII characters, different from the other two. Required. |
| `DM_ENVIRONMENT` | string | empty | In `production` or `staging`, the published development tokens are refused. |
| `DM_KMS_RATE_LIMIT_PER_MIN` | int | `6000` | Global ceiling on calls per rolling minute, 601 to 6000. Of that, 540 are reserved for non-patient work (authenticator-app secrets, Email in addresses and the security sensors), 60 for the readiness probe, and one family may use at most 600. A refused call is a retryable `503 kms_busy`. |
| `DM_KMS_API_SPREAD_ALERT` | int | `100` | Logs a `kms.alert` when the API unwraps keys for more than this many distinct families in one window. `0` turns it off. |
| `DM_KMS_API_SPREAD_LIMIT` | int | `0` | Refuses unwraps for new families beyond this many in one window. `0` turns it off. Needs `DM_KMS_WORKER_TOKEN`, so the worker's nightly jobs are not throttled. It is one counter for all users; set it well above your busiest window. |
| `DM_KMS_SPREAD_WINDOW_SECONDS` | int | `600` | The window for the two spread settings. |
| `DM_KMS_CANARY_FAMILIES` | comma-separated | empty | Family ids created with `python -m app.cli create-canary`. Any unwrap of one logs `kms.alert canary`. Keep the list secret. |

| `DM_TNO_MODE` | `compat` \| `enforce` | `compat` | With `enforce`, a wrap or unwrap in the `family` namespace is refused with `403`. Authenticator-app secrets, Email in address tokens and connector credentials are not family keys and are still served. The worker's ticket keys are given to the worker's own token only, so `enforce` needs `DM_KMS_WORKER_TOKEN` for background work on these families. |

Compose blanks the master key, the worker token and the spread, rate and canary settings on the API and worker, so those processes never hold them.

### 72-hour recovery service

An optional separate service ([`recovery_hsm/main.py`](gh:recovery_hsm/main.py)) that holds a recovery copy of a family's standard keys and releases it only after a waiting period it times itself, having emailed the owner a cancel link. It is off until the API has a token for it and outgoing email is real (`DM_EMAIL_BACKEND=smtp` with `DM_SMTP_HOST`).

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_RECOVERY_HSM_URL` | string | empty | URL of the recovery service. `docker-compose.yml` sets `http://recovery-hsm:8003` on the API and worker. |
| `DM_RECOVERY_HSM_TOKEN` | secret | empty | Shared secret with the recovery service. Empty leaves 72-hour recovery and escrowed emergency access off. **Startup check:** when set, at least 32 characters and not the published development value. |

### Recovery service sidecar

Read by the `recovery-hsm` container. It refuses to start on an invalid value.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_RECOVERY_HSM_SEED` | secret | none | 32 bytes, base64 or hex. The service derives its key pair from it, so whoever holds it can open every escrowed bundle. Keep a copy offline and do not change it while holds or sealed grants exist. Compose has no default for it: 72-hour recovery stays off until you set it. Compose blanks this setting on the API and worker. |
| `DM_RECOVERY_HSM_TOKEN` | secret | none | The token the API and worker present, at least 32 characters. Required. The published development value is refused in `production` and `staging`. |
| `DM_RECOVERY_HSM_DB_PATH` | string | `/data/recovery-hsm.sqlite3` | The service's own SQLite file of holds and their timers. Must be a file on persistent storage in `production` and `staging`. |
| `DM_ENVIRONMENT` | string | empty | In `production` or `staging` the service refuses to start a hold when it cannot send the first warning email, and answers `503`. |
| `DM_WEB_BASE_URL` | string | empty | The web app's address, used to build the cancel link in the warning email. |
| `DM_SMTP_HOST`, `DM_SMTP_PORT`, `DM_SMTP_USE_TLS`, `DM_SMTP_USERNAME`, `DM_SMTP_PASSWORD`, `DM_EMAIL_FROM` | | | The same mail settings as the API, read from the same `.env`. The service sends its warnings itself, over its own connection, so a compromised API cannot suppress them. |

The cancel link opens the web app, which posts to `/recovery-hsm/public/…` on the same origin. Your reverse proxy must pass that prefix, and only that prefix, to the recovery service with `/recovery-hsm` removed. The `edge` container in `docker-compose.yml` does this already, and so does the Vite development server of its `dev` profile.

## Email

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_EMAIL_BACKEND` | `console` \| `smtp` | `console` | `console` prints each message, with its links, to the server log. `smtp` sends real mail through `DM_SMTP_*`. **Startup check (production):** must be set explicitly; `console` logs a warning. |
| `DM_EMAIL_FROM` | string | `no-reply@dossiermd.local` | Sender address. |
| `DM_EMAIL_VERIFICATION` | bool | `true` | New accounts and email changes must confirm a six-digit code sent to the address first. Turning it off restores instant sign-up, and with it a way to test whether an address has an account. **Startup check:** when on, `DM_EMAIL_BACKEND=smtp` and `DM_SMTP_HOST` must be set; when off, `DM_SIGNUP_MODE` must be `invite`. |
| `DM_SMTP_HOST` | string | empty | SMTP server. |
| `DM_SMTP_PORT` | int | `587` | SMTP port. |
| `DM_SMTP_USERNAME`, `DM_SMTP_PASSWORD` | string | empty | SMTP credentials. |
| `DM_SMTP_USE_TLS` | bool | `true` | Uses STARTTLS. |

## New-account policy

What every new login confirms before its account is created ([`app/services/account_acceptance.py`](gh:app/services/account_acceptance.py)). A self-hoster is the data controller of their own installation and sets their own. The two links are empty by default: the sign-up form then shows no link.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_ACCOUNT_POLICY_CONTROLLER` | string | `the operator of this server` | The data controller named on the sign-up form. |
| `DM_ACCOUNT_TERMS_URL` | string | empty | Link to your terms. Empty shows no link. |
| `DM_ACCOUNT_PRIVACY_URL` | string | empty | Link to your privacy policy. Empty shows no link. |
| `DM_ACCOUNT_TERMS_VERSION` | string, 1–20 characters | `2026-10-03` | Version of the terms. Change it when the terms change; sign-ups that confirmed an older version are refused. |
| `DM_ACCOUNT_PRIVACY_VERSION` | string, 1–20 characters | `2026-10-19` | Version of the privacy policy. |
| `DM_ACCOUNT_HEALTH_CONSENT_VERSION` | string, 1–20 characters | `2026-10-03` | Version of the health-data consent wording. |
| `DM_SIGNUP_MODE` | `open` or `invite` | `open` | Who may create a new account with its own family. `open`: anyone who can reach the server. `invite`: only people a member invites; the sign-up form says so instead of showing its fields. |

## Files and uploads

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_BLOB_BACKEND` | `db` \| `fs` \| `s3` | `db` | Where encrypted document, photo and route files are stored. `db` keeps them in PostgreSQL. `fs` writes them under `DM_BLOB_FS_ROOT`. `s3` uses an S3-compatible bucket. Every backend stores only ciphertext. **Startup check:** `fs` needs `DM_BLOB_FS_ROOT`; `s3` needs `DM_BLOB_S3_BUCKET`. |
| `DM_BLOB_FS_ROOT` | string | empty | Directory for the `fs` backend. Include it in filesystem backups. |
| `DM_BLOB_S3_BUCKET` | string | empty | Bucket for the `s3` backend. Requires the `s3` extra (`boto3`). |
| `DM_BLOB_S3_ENDPOINT_URL`, `DM_BLOB_S3_REGION` | string | empty | Endpoint and region, for a provider other than AWS. |
| `DM_BLOB_S3_ACCESS_KEY`, `DM_BLOB_S3_SECRET_KEY` | string | empty | Bucket credentials. Read from the environment only, never stored in the database. |
| `DM_BLOB_COMPRESSION` | bool | `true` | Compresses large files before encryption on new writes. Reads work either way. Turn it off on a CPU-constrained host. |
| `DM_MAX_UPLOAD_MB` | int | `25` | Largest uploaded document. |
| `DM_MAX_ZIP_FILES` | int | `200` | Most files unpacked from an uploaded ZIP. |
| `DM_MAX_UNPACKED_MB` | int | `100` | Most bytes unpacked from an uploaded ZIP. |

## Document parsing

Uploaded documents are parsed in a separate runner that holds no keys and no database access. See [Uploaded files, parsing and malware scanning](../explanation/security/files-and-scanning.md).

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_PARSER_SANDBOX` | bool | `true` | Uses the parser runner. `false` turns document parsing off; there is no in-process fallback. Email in's message splitting and calendar-invite parsing normally run in a separate child process; with `false` they run inside the calling API or worker process. |
| `DM_PARSER_SANDBOX_TIMEOUT_SECONDS` | float | `120.0` | Wall-clock limit for one parse job on the runner; values above 120 count as 120. Also the limit for Email in's message-splitting child process, without that cap. |
| `DM_PARSER_RUNNER_URL` | string | empty | Base URL of the parser runner. Empty means there is no runner to call, so text extraction, OCR and the other parser jobs answer a retryable `503 parser_unavailable`. `compose.selfhost.yml` sets `http://parser-runner:8004`, its sidecar; `docker-compose.yml` starts no runner. A self-hosted server may use plain `http` here, because the address must be private; the hosted service requires `https`. |
| `DM_PARSER_RUNNER_TOKEN` | secret | empty | Shared secret with the parser runner. |

| `DM_MAIL_SPLIT_URL` | string | empty | Base URL of a separate mail-splitting service. When set, the API and worker send Email in message splitting and calendar-invite parsing to its `/mail-split` endpoint and no longer run them in a local child process. A failure is not retried locally. The repository contains the service's application ([`mail_split_service.py`](gh:app/services/inbound_mail/mail_split_service.py)) but no container or Compose service that runs it. |
| `DM_MAIL_SPLIT_TOKEN` | secret | empty | Shared secret with that service, at least 32 bytes. |

The parser runner itself ([`parser_runner/main.py`](gh:parser_runner/main.py)) reads `DM_PARSER_RUNNER_TOKEN` (the same secret) and `DM_PARSER_RUNTIME`: `container` (the default) starts a fresh container for each job from `DM_PARSER_IMAGE`, given as an immutable `repository@sha256:…` digest or a local `sha256:…` image id; `process` runs each job as a child process inside the runner's own container, the way `compose.selfhost.yml` runs it ([ADR-0068](/adr/0068-single-machine-parser-sidecar)).

## Malware scanning

Stored uploads are scanned in the background after they are stored. An unreachable scanner leaves a file pending and the scan is retried; a scan that hits a scanner limit blocks the file. Email in always fails closed when a scanner is configured. See [Turn on malware scanning](../how-to/self-hosting/enable-malware-scanning.md).

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_CLAMAV_HOST` | string | empty | Host of a ClamAV daemon. Empty turns scanning off: uploads are stored as `not_scanned`. With Compose, `clamav`. |
| `DM_CLAMAV_PORT` | int | `3310` | ClamAV port. |
| `DM_MALWARE_SCAN_TIMEOUT` | float | `30.0` | Seconds allowed for one scan. |
| `DM_MALWARE_SCAN_FAIL_CLOSED` | bool | `false` | Not read on any scanning path a self-hosted installation uses: the background scan, the scan of files read during the request and Email in each follow fixed rules. The project's hosted service requires it `true`. |
| `DM_MALWARE_WARM_CONNECT_TIMEOUT` | float | `1.0` | How long to wait for the scanner to accept a connection. A background scan treats a slower connect as an outage and retries. Files read during the request follow the rule in [files read during the request](../explanation/security/files-and-scanning.md#files-read-during-the-request). |
| `DM_SCAN_SWEEP_STALE_SECONDS` | int | `120` | A file still pending after this long is queued for a scan again. |
| `DM_SCAN_STUCK_ALARM_SECONDS` | int | `21600` (6 hours) | A file still pending after this long raises an error in the log. |

## AI features

Settings the API and worker read. See [Turn on the AI features](../how-to/self-hosting/enable-ai-features.md) and [AI features and where data goes](../explanation/security/ai-and-data-egress.md).

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_AI_EXTERNAL_ENABLED` | bool | `false` | Allows medical content to go to an AI service or provider whose address is outside the deployment. When off, such calls are refused. The `ai` container reads it too, for the providers it calls with its own defaults. An address that is link-local (cloud metadata), reserved or otherwise not public is never a provider, IPv4-mapped IPv6 forms included. |
| `DM_AI_SERVICE_URL` | string | empty | URL of the AI sidecar. Compose sets `http://ai:8001`. |
| `DM_EMBEDDING_BACKEND` | `local-stub` \| `remote` | `local-stub` | `local-stub` uses a deterministic placeholder embedder with no model. `remote` uses the AI sidecar. Compose sets `remote`. |
| `DM_EMBEDDING_DIM` | int | `384` | Embedding vector size. Must match the embedding model. |
| `DM_EMBEDDING_MODEL` | string | empty | A name for the embedding model, stamped on index entries so a model change is detected. Empty means `default`. |
| `DM_AI_RECORD_EXPLANATION_ALLOWED_ORIGINS` | comma-separated | empty | Origins the API may call for record explanations. Generation is off unless the origin of `DM_AI_SERVICE_URL` is listed. Compose fills it from `DM_AI_RECORD_SIDECAR_ORIGINS`. |
| `DM_AI_REQUEST_TIMEOUT` | float | `30.0` | Timeout for a chat call. |
| `DM_AI_MAX_TOKENS` | int | `512` | Cap on generated tokens per chat call. |
| `DM_AI_RATE_PER_MINUTE` | int | `20` | Per-user limit on chat, transcription and voice calls per minute. Not enforced when Redis is down. |
| `DM_AI_RATE_PER_DAY` | int | `300` | The same limit per day. |
| `DM_AI_OCR_MODEL` | string | empty | Vision model name passed to the sidecar's OCR router for scanned documents. |
| `DM_AI_OCR_TIMEOUT` | float | `600.0` | Timeout for OCR of one document. |
| `DM_AI_EXTRACT_TIMEOUT` | float | `300.0` | Timeout for the language-model reading of a document's text. |
| `DM_AI_TRANSCRIBE_TIMEOUT` | float | `60.0` | Timeout for speech-to-text of one clip. |
| `DM_AI_VOICE_TIMEOUT` | float | `15.0` | Timeout for the language-model fallback that parses a voice entry. |
| `DM_AI_VISION_TIMEOUT` | float | `120.0` | Timeout for estimating a meal from a photo. |

### AI sidecar

Read by the `ai` container ([`ai/main.py`](gh:ai/main.py)). The `ai` service has no `env_file`. Compose fixes the embedding, chat and speech-model values in `docker-compose.yml`, and passes only `DM_AI_VISION_MODEL`, `DM_AI_CHAT_ALLOWED_HOSTS`, `DM_AI_OCR_BASE_URL`, `DM_AI_OCR_MODEL`, `DM_AI_EXTERNAL_ENABLED`, `DM_AI_SERVICE_TOKEN` and the two record-explanation values from `.env`. Set any other value in the `ai` service's `environment` block, for example in `docker-compose.override.yml`.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_AI_SERVICE_TOKEN` | secret | empty | The token the API and the worker must present on every call but `/health`. Required: the service refuses to start without one of at least 32 characters. |
| `DM_AI_EMBED_MODEL` | string | `sentence-transformers/all-MiniLM-L6-v2` | Embedding model. Also a build argument: the image downloads it at build time. |
| `DM_AI_EMBED_REVISION` | string | a pinned commit | The Hugging Face commit of the embedding model. A build argument that the image also keeps as its value, so the model it loads is the one it downloaded. |
| `DM_AI_CHAT_PROVIDER` | `extractive` \| `openai` | `extractive` | `extractive` answers from retrieved text without a model. `openai` calls an OpenAI-compatible endpoint. Compose sets `openai`. |
| `DM_AI_CHAT_BASE_URL` | string | `http://localhost:11434/v1` | The OpenAI-compatible endpoint (Ollama, LM Studio, vLLM, …). Compose sets `http://ollama:11434/v1`. |
| `DM_AI_CHAT_MODEL` | string | `llama3.1` | Chat model. Compose sets `llama3.2:3b`. |
| `DM_AI_CHAT_API_KEY` | secret | empty | API key for the chat provider. Sent only to the host of `DM_AI_CHAT_BASE_URL` or a host in `DM_AI_CHAT_ALLOWED_HOSTS`. |
| `DM_AI_CHAT_ALLOWED_HOSTS` | comma-separated | empty | Extra hostnames the key may be sent to, for when a provider is chosen in the operator console. Hostnames only, no scheme or port. |
| `DM_AI_EXTERNAL_ENABLED` | bool | `false` | The same switch as the API's. The sidecar resolves every provider it calls once and connects only to those addresses: a public one only when this is `true`, and never a link-local (cloud metadata), reserved or other non-public one, IPv4-mapped IPv6 forms included. |
| `DM_AI_VISION_MODEL` | string | empty | Vision model for meal photos. Empty turns the photo tier off and the apps hide the camera. Also read by `ollama-pull`. |
| `DM_AI_WHISPER_MODEL` | string | `large-v3-turbo` | Speech-to-text model. Smaller models (`small`, `base`, `tiny`) use less memory. Compose fixes it to `large-v3-turbo` in `docker-compose.yml`, so a value in `.env` has no effect. Also a build argument. |
| `DM_AI_WHISPER_REVISION`, `DM_AI_WHISPER_MODEL_FALLBACK`, `DM_AI_WHISPER_FALLBACK_REVISION` | string | pinned in `ai/Dockerfile` | The speech model's Hugging Face commit, and a smaller second model (`small`) with its own commit, all downloaded at build time. Build arguments that the image also keeps as values; the sidecar loads the fallback's commit when `DM_AI_WHISPER_MODEL` names the fallback. |
| `DM_AI_WHISPER_COMPUTE` | string | `int8` | Compute type for the speech model. |
| `DM_AI_WHISPER_WARM` | bool | `1` | Loads the speech model at startup. `0`, `false` or `no` skips it, saving memory on a server that never transcribes. |
| `DM_AI_WHISPER_PROMPT` | string | a list of health terms | Vocabulary hint passed to the speech model. |
| `DM_AI_OCR_BASE_URL`, `DM_AI_OCR_MODEL` | string | empty | OpenAI-compatible vision endpoint and model for OCR of document pages. Empty turns the OCR tier off. |
| `DM_AI_OCR_TIMEOUT` | float | `600` | Timeout for the OCR provider call. |
| `DM_AI_OCR_MAX_PAGES` | int | `8` | Most pages sent for OCR per document. |
| `DM_AI_EXTRACT_TIMEOUT` | float | `300` | Timeout for document extraction. |
| `DM_AI_RECORD_EXPLANATION_ALLOWED_ORIGINS` | comma-separated | empty | Provider origins the sidecar may use for record explanations. Compose fills it from `DM_AI_RECORD_PROVIDER_ORIGINS`. |
| `DM_AI_RECORD_EXPLANATION_PROFILE` | JSON | empty | The measured model profile for record explanations. Empty means basic explanations only. |

## Search

The global search builds a short-lived index of a family's decrypted searchable text in the API process's memory, never in Redis.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_SEARCH_CACHE_TTL_SECONDS` | int | `90` | How long a family's index is kept. |
| `DM_SEARCH_CACHE_MAX_FAMILIES` | int | `8` | Most families with an index held at once. |
| `DM_SEARCH_CACHE_MAX_ROWS` | int | `20000` | Most rows in one family's index. |
| `DM_SEARCH_CACHE_PER_TYPE_LIMIT` | int | `2500` | Most rows of one type in one index. |
| `DM_SEARCH_CACHE_MAX_HAYSTACK_BYTES` | int | `4194304` (4 MiB) | Most text held for one family. |
| `DM_SEARCH_FIELD_CAP` | int | `4096` | Most bytes of one field that are indexed. |
| `DM_SEARCH_DOC_TEXT_CAP` | int | `4096` | Most bytes of a document's extracted text that are indexed. `0` keeps document text out of memory. |
| `DM_SEARCH_CACHE_MAX_DOC_BODIES` | int | `300` | Most document texts decrypted for one index build. |
| `DM_SEARCH_CACHE_MAX_CONCURRENT_BUILDS` | int | `4` | Most index builds at once. |

Beyond these bounds a family falls back to a slower, truncated per-query scan.

## Measurements

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_MEASUREMENT_COMPACTION` | `off` \| `shadow` \| `on` | `off` | Nightly packing of old device and health-app readings into encrypted day chunks. `on` packs them and deletes the packed rows. `shadow` runs the whole pipeline but commits only audit entries. `.env.example` sets `on`. |
| `DM_MEASUREMENT_COMPACT_AFTER_DAYS` | int | `30` | Only readings older than this many days are packed. At least 7. |
| `DM_MEASUREMENT_COMPACT_MAX_GROUPS` | int | `500` | Most series-days packed per family per run. |
| `DM_MEASUREMENT_EXPLODE_CAP` | int | `500000` | Most readings expanded from chunks for one request. |
| `DM_ROLLUP_DEFAULT_WINDOW_DAYS` | int | `1825` | Window of the daily and hourly rollup endpoint when no dates are given. |
| `DM_ROLLUP_MAX_DAYS` | int | `3660` | Widest window one rollup request may ask for. |
| `DM_ROLLUP_MAX_ROWS` | int | `20000` | Most rollup rows in one response. |
| `DM_ROLLUP_BACKFILL` | `on` \| `off` | `on` | Nightly rebuild of missing or outdated rollups, for restored, imported or older families. Leave it on: until a family's rollups are complete, long chart windows fall back to 30 days of raw readings. |
| `DM_ROLLUP_BACKFILL_MAX_FAMILIES` | int | `50` | Most families rebuilt per night. |
| `DM_ROLLUP_BACKFILL_PACE_MS` | int | `50` | Pause between rebuild windows. |
| `DM_HUB_DECRYPT_BUDGET` | int | `200000` | Most rows one condition-hub request may decrypt. A tile that needs more asks for a shorter window. |

See [How measurements are stored and charted](../explanation/design/measurements.md).

## Backup and restore

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_ARCHIVE_IMPORT_ENABLED` | bool | `false` | Allows importing a portable archive from the apps. The CLI `import-archive` works either way. |
| `DM_MAX_ARCHIVE_MB` | int | `1024` | Largest file inside an imported archive. The uploaded archive, and everything it decompresses to, may be up to 12 times this. |
| `DM_ARCHIVE_DICOM_PREVIEWS_MAX` | int | `2000` | Most DICOM slices pre-rendered for one archive's offline viewer. |
| `DM_ERASURE_LEDGER_DIR` | string | `/var/lib/dossiermd/erasure-ledger` | Directory of the erasure ledger mirror when `DM_BLOB_BACKEND=db`. Mount it as its own volume and never roll it back with the database. |
| `DM_RESTORE_RUNNER_IMAGE` | string | empty | The restore-runner image, as an immutable `repository@sha256:…` digest or a local `sha256:…` image id. Read by `python -m app.cli restore`, not by `Settings`. Tags are refused. |
| `DM_RESTORE_RUNNER_SOCKET` | string | empty | The Unix socket of the Compose restore runner ([ADR-0072](/adr/0072-compose-restore-runner)). When set, `python -m app.cli restore` checks the backup through the `restore-runner` service on this socket instead of starting a container itself, and `DM_RESTORE_RUNNER_IMAGE` is not read. The `restore` Compose service sets it. Read by the CLI, not by `Settings`. |
| `DM_RESTORE_SPOOL_DIR` | string | `/var/lib/dossiermd/restore` | Working directory for a restore, owned by the operator with mode 0700. Restore reserves 10 GiB in it before it starts. Read by the CLI, not by `Settings`. |

See [Back up and restore](../how-to/self-hosting/back-up-and-restore.md) and [Backup, archive and export formats](./file-formats.md).

## Whole-installation backups

A nightly worker job can dump the whole database and copy every stored file into a private S3-compatible bucket, encrypted so that only an offline custody private key can read it ([`app/backup/regional.py`](gh:app/backup/regional.py)). It is off until the bucket, both credentials and the custody public key are set. The worker never holds anything that can decrypt the backups. Restore with `python -m app.cli regional-restore`.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_REGIONAL_BACKUP_BUCKET` | string | empty | The bucket. |
| `DM_REGIONAL_BACKUP_ENDPOINT_URL`, `DM_REGIONAL_BACKUP_REGION` | string | empty | Endpoint and region of the bucket. |
| `DM_REGIONAL_BACKUP_ACCESS_KEY`, `DM_REGIONAL_BACKUP_SECRET_KEY` | string, secret | empty | Bucket credentials. |
| `DM_REGIONAL_BACKUP_CUSTODY_PUBLIC_KEY` | string | empty | An RSA public key of at least 3072 bits, in PEM (real newlines or `\n`). A malformed key turns the backups off and logs one error. |
| `DM_REGIONAL_BACKUP_HEARTBEAT_URL` | secret | empty | An `https://` URL pinged after a backup set is written and expired sets are removed cleanly, for a dead-man check. A malformed URL turns the backups off and logs one error. |
| `DM_BACKUP_MAX_DAYS` | int | `35` | Each backup set expires this many days after it was made, and the nightly job deletes expired sets. The newest set is never deleted. |

## Audit log and alerts

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_AUDIT_RETENTION_DAYS` | int | `365` | Retention of standard audit entries. `0` keeps them indefinitely, here and in the next two rows. An instance setting in the operator console overrides all three. |
| `DM_AUDIT_RETENTION_DAYS_ROUTINE` | int | `90` | Retention of high-volume routine entries (reads, key unwraps and public-API requests). |
| `DM_AUDIT_RETENTION_DAYS_SECURITY` | int | `730` | Retention of security entries (sign-in and authentication, recovery, sharing and capability links, membership, operator actions and feature-flag changes). |
| `DM_AUDIT_SINK_S3_BUCKET` | string | empty | Turns on an off-database copy of the audit log in this bucket, which must have Object Lock enabled. Requires `boto3`. |
| `DM_AUDIT_SINK_S3_ENDPOINT_URL`, `DM_AUDIT_SINK_S3_REGION` | string | empty | Endpoint and region of that bucket. |
| `DM_AUDIT_SINK_S3_ACCESS_KEY`, `DM_AUDIT_SINK_S3_SECRET_KEY` | string, secret | empty | Its credentials. |
| `DM_AUDIT_SINK_OBJECT_LOCK_DAYS` | int | `400` | Object Lock retention of each copied entry. |
| `DM_SECURITY_ALERT_WEBHOOK_URL` | secret | empty | A Slack-compatible webhook for operator security alerts. |
| `DM_SECURITY_ALERT_EMAIL` | string | empty | One mailbox for operator security alerts. |

Every alert is also written to the audit log.

## Security operations

The security operations console collects privacy-preserving security signals and runs detection rules. It is off by default; when off, it collects nothing.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_SECOPS_ENABLED` | bool | `false` | Turns security operations on. |
| `DM_SECOPS_FEEDS` | comma-separated | empty | Threat feeds to pull: `feodo`, `drop`, `tor`. `feodo` and `drop` require `tor` beside them, so a Tor exit is never tagged as a threat. Check each feed's licence first. |
| `DM_SECOPS_ALERT_EMAILS` | comma-separated | empty | Extra alert recipients beyond operators with the `admin` role or higher. |
| `DM_SECOPS_WEBHOOK_URL` | secret | empty | A signed off-host alert webhook. **Startup check:** `https://` with a host and no credentials. |
| `DM_SECOPS_WEBHOOK_SECRET` | secret | empty | Signs each webhook alert. **Startup check:** at least 32 bytes when the URL is set. |
| `DM_SECOPS_HEARTBEAT_URL` | secret | empty | A dead-man URL pinged after each detection run. **Startup check:** `https://`. |
| `DM_SECOPS_BACKUP_ROLE` | string | empty | The database role that takes your scheduled dump. Inside its window, its dump raises no alert. Use a dedicated role, never the application's. |
| `DM_SECOPS_BACKUP_WINDOW` | string | empty | That window, `HH:MM-HH:MM` in UTC. |
| `DM_SECOPS_DB_EXPECTED_APPS` | comma-separated | empty | Extra database application names the connection sensor expects. |

### Outbound connection guard

A check inside the API process on the hosts it resolves and connects to. The worker does not install it. It runs in the same process it watches, so it catches a mistake or an unexpected library call; it does not stop someone who can run code in that process. Limit outbound traffic at the network as well.

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_EGRESS_ALLOWLIST_MODE` | `off` \| `log` \| `enforce` | `off` | `log` writes a `security.unexpected_egress` log line for a host outside the allowlist. `enforce` also refuses the lookup or connection. Loopback and private addresses and the Compose service names are always allowed, as are the hosts on the one outside-host list the tripwire also reads ([`outbound_hosts.py`](gh:app/security/outbound_hosts.py)): the built-in provider hosts and every host your settings name, such as the database, mail relay, IMAP server, storage, key service, recovery service, parser and malware scanner. For a bucket with no endpoint set, only the bucket's own AWS names are allowed, never the shared `s3.amazonaws.com` endpoints. |
| `DM_EGRESS_ALLOWED_HOSTS` | comma-separated | empty | More hosts to allow: any public host the API calls that is neither built in nor named by another setting. They are added to the same list, so the tripwire does not report them either. An entry `*.example.com` allows every subdomain in this check. |

`DM_EGRESS_EXTRA_HOSTS` is read straight from the environment and adds hosts in the same way.

## Health integrations

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_LIBREVIEW_ENABLED` | bool | `false` | Server-side LibreView glucose pull. It stores each user's LibreView password on the server and calls an unofficial API. The phone apps pull LibreView on the device instead. |
| `DM_WITHINGS_CLIENT_ID`, `DM_WITHINGS_CLIENT_SECRET` | string | empty | Withings OAuth app. The connector is off until both are set. |
| `DM_OURA_CLIENT_ID`, `DM_OURA_CLIENT_SECRET` | string | empty | Oura OAuth app. |
| `DM_FITBIT_CLIENT_ID`, `DM_FITBIT_CLIENT_SECRET` | string | empty | Fitbit OAuth app. The connector uses Fitbit's legacy Web API, which Fitbit turned off on 30 October 2026. |
| `DM_DEXCOM_CLIENT_ID`, `DM_DEXCOM_CLIENT_SECRET` | string | empty | Dexcom OAuth app. |
| `DM_DEXCOM_USE_SANDBOX` | bool | `false` | Uses Dexcom's sandbox host. |
| `DM_STRAVA_CLIENT_ID`, `DM_STRAVA_CLIENT_SECRET` | string | empty | Strava OAuth app (workouts and routes). The Strava connector is switched off by default, so these have no effect unless `DM_ENABLE_SWITCHED_OFF_CONNECTORS` lists `strava`. |
| `DM_ENABLE_SWITCHED_OFF_CONNECTORS` | comma-separated | empty | Connectors switched off in code that this server turns back on, for example `strava`. A listed connector comes back only while its own client id and secret are set; without them it stays off. It is then offered like any other connector, through its `integration_<key>` flag. Today only Strava is switched off. |
| `DM_POLAR_CLIENT_ID`, `DM_POLAR_CLIENT_SECRET` | string | empty | Polar AccessLink OAuth app. Offered to people only when the `integration_polar` flag is on in the operator console. |
| `DM_WEATHER_SYNC_ENABLED` | bool | `false` | Fetches weather for the pattern finder. It sends each opted-in person's coarse location cell to the weather provider. |
| `DM_WEATHER_API_URL` | string | `https://api.open-meteo.com/v1/forecast` | Weather provider endpoint. |

Each connector pulls a person's own data into DossierMD; no health data is sent out. Each connector also has an operator feature flag. The OAuth redirect is built from `DM_WEB_BASE_URL`.

### Running Strava with your own Strava app

Strava's limits apply to each Strava app, not to each person, so they are why the connector is switched off by default. If you register your own app at Strava and turn the connector back on with `DM_ENABLE_SWITCHED_OFF_CONNECTORS=strava`, these limits apply to your app:

- About 1,000 read requests a day, shared by every person on your server who connects Strava. The server syncs each connection every 15 minutes, which is at least 96 requests a day per connection, so about ten connections use up the allowance.
- Up to ten athletes can connect before Strava's own app review. Connecting more needs Strava to review and approve your app.

The connector is marked Beta in the apps. In your Strava app settings, set the authorization callback domain to the host of `DM_WEB_BASE_URL`.

## Reference catalogues

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_OFF_SYNC_ENABLED` | bool | `false` | A daily job that downloads the Open Food Facts change files and updates the local food catalogue. Turn it on after the first bulk import. |
| `DM_OFF_DELTA_INDEX_URL` | string | the Open Food Facts delta index | Index of daily change files. |
| `DM_OFF_DUMP_URL` | string | the Open Food Facts CSV export | Default source for an Open Food Facts import started from the operator console. |
| `DM_USDA_DUMP_URLS` | list | the Foundation and SR Legacy releases | Default sources for a USDA FoodData Central import from the console. |
| `DM_ICD10_CODES_URL` | string | the current CMS ICD-10-CM release | Source for ICD-10-CM codes. A server that has never imported them imports from here once by itself. Empty turns that off. |
| `DM_CATALOG_RELEASE_CHECK_ENABLED` | bool | `true` | A daily job (04:10) that asks the publisher of each catalogue this server has imported (CMS and CDC for ICD-10-CM, USDA, Open Food Facts) whether a newer release exists, and emails operators once about each new one. It never imports. `false` turns it off: no request, no email. |

Lookups are always served from the local catalogues. A catalogue that was never imported is never checked. [Outbound connections from the server](../explanation/architecture/outbound-connections.mdx) lists every request the server can make.

## Email in

Forwarded email lands in a person's Inbox. It stays off until the address domain and the complete processor policy are set, the `email_in` flag is on, and the account owner consents. See [Accept forwarded email](../how-to/self-hosting/enable-email-in.md).

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_INBOUND_ADDRESS_DOMAIN` | string | empty | The domain of every forwarding address. For IMAP, your mailbox's domain. |
| `DM_INBOUND_LOCAL_PREFIX` | string | empty | Goes in front of each address, for example `health+` for plus-addressing on one mailbox. |
| `DM_INBOUND_MAX_MB` | int | `35` | Largest raw message accepted. |
| `DM_INBOUND_IMAP_HOST` | string | empty | IMAPS server the worker polls. Host, user and password must all be set. |
| `DM_INBOUND_IMAP_PORT` | int | `993` | IMAPS port. |
| `DM_INBOUND_IMAP_USER`, `DM_INBOUND_IMAP_PASSWORD` | string, secret | empty | Mailbox credentials. Use an app password. |
| `DM_INBOUND_IMAP_FOLDER` | string | `INBOX` | Folder to poll. |
| `DM_INBOUND_IMAP_AFTER` | string | `delete` | What to do with a received message: `delete` (needs UIDPLUS) or `move:<folder>` (needs MOVE). **Startup check:** one of those two forms. |
| `DM_INBOUND_PROCESSOR_ID` | string | empty | Who receives the mail before DossierMD, as shown to the person (for example your own mail host). |
| `DM_INBOUND_PROCESSING_REGION` | string | empty | Where that processor handles it. |
| `DM_INBOUND_PROVIDER_RETENTION_DAYS` | int | empty | How long that processor keeps its own copy. Required. |
| `DM_INBOUND_PROCESSOR_POLICY_VERSION` | string | empty | A version for the disclosure. Change it when the wording or the processor changes. |
| `DM_INBOUND_PROCESSOR_ROUTE_ID` | string | empty | `imap:<id>` or `cli:<id>`, naming your route. |
| `DM_INBOUND_PROCESSOR_PRIVACY_URL` | string | empty | An `https://` link to your published privacy policy for this processing. |
| `DM_INBOUND_PROCESSOR_DISCLOSURE` | string | empty | The disclosure text people see before they turn Email in on, up to 2000 characters. Required for a self-hosted installation. |

The processor policy is offered only when every one of these values is valid. A missing value is treated as "off", never as consent. Mail can also be fed from a mail server's pipe with `python -m app.cli ingest-mail`.

## Public API

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_API_RATE_PER_MINUTE` | int | `60` | Requests per minute for one personal access token on `/api/v1`. Not enforced when Redis is down. |
| `DM_API_RATE_PER_DAY` | int | `5000` | Requests per day for one token. |
| `DM_API_TOKEN_MAX_PER_USER` | int | `20` | Most live personal access tokens per login. |

See [The public API and MCP servers](../explanation/architecture/public-api-and-mcp.md).

## Quotas and demo

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `DM_DEFAULT_MEMBER_SEATS` | int | unlimited | People allowed in each new family. Existing families keep what they were created with. |
| `DM_DEFAULT_USER_SEATS` | int | unlimited | Logins allowed in each new family. |
| `DM_DEFAULT_STORAGE_MB` | int | unlimited | Storage allowed for each new family. |

## Web app and console build variables

Read by the Vite builds of the web app ([`web/`](gh:web/)) and the operator console ([`admin/`](gh:admin/)), at build time or by the dev server.

| Variable | Used by | Default | Description |
| --- | --- | --- | --- |
| `VITE_API_URL` | web, admin | `/api` | Base URL the browser calls for the API. |
| `VITE_BROWSER_CREDENTIALS` | web, admin | `same-origin` | Fetch credentials mode for browser sessions: `same-origin` or `include`. Use `include` only when the API is on another origin. |
| `DM_API_PROXY_TARGET` | web, admin dev servers | `http://localhost:7400` | Where the Vite dev server proxies `/api`. Compose sets `http://api:8000`. |
| `VITE_WHISPER_MODEL_URL` | web | empty | A path or URL on the web app's own origin that serves the speech model weights for on-device transcription in the browser. Empty, or a URL on any other origin, turns that tier off; the AI sidecar still transcribes. |
| `DM_APP_VERSION` | web | the `version` in `web/package.json` | The version the web app states to the API in `X-Client-Version`, such as `v1.6.0`. The release build sets it to the newest release tag. `DM_MIN_CLIENT_VERSION_WEB` is compared with it. |
| `VITE_WHISPER_MODEL_ID` | web | `onnx-community/whisper-large-v3-turbo` | The model id loaded from that origin. |
| `VITE_DEVELOPMENT_DOCS` | web dev server | unset | `true` shows the API reference page in development. The API itself does not serve `/docs` or `/openapi.json` in any environment. |

## Production Compose file variables

Read by [`compose.selfhost.yml`](gh:compose.selfhost.yml) itself, from `.env`, not by the application.

| Variable | Default | Description |
| --- | --- | --- |
| `DM_APP_HOST` | none, required | The web app's host name, such as `app.example.com`. Compose derives the public URL, the allowed origins and the passkey settings from it, and the edge gets a certificate for it. The edge reads it as `DM_APP_ADDRESS`. |
| `DM_ADMIN_HOST` | none, required | The operator console's host name, such as `admin.example.com`. The console is at `https://<DM_ADMIN_HOST>:7402`. The edge reads that name and port as `DM_ADMIN_ADDRESS`. |
| `DM_ADMIN_BIND` | `127.0.0.1` | The host address the edge publishes the operator console's port, 7402, on. By default only the server itself can open it, for example through an SSH tunnel. Set a home network or VPN address to open it there. `0.0.0.0` opens it to the internet on a server with a public address; we advise against that. |
| `DM_EDGE_BIND` | `0.0.0.0` | The host address the edge publishes ports 80 and 443 on. Set `127.0.0.1` to keep the installation on this machine, or a VPN address. |
| `DM_EDGE_GLOBAL_OPTIONS` | empty | Text placed in the global options block of the edge's Caddyfile. `local_certs` makes Caddy issue certificates from its own local authority instead of a public one. |
| `DM_IMAGE_API`, `DM_IMAGE_EDGE`, `DM_IMAGE_KMS`, `DM_IMAGE_AI`, `DM_IMAGE_RECOVERY_HSM`, `DM_IMAGE_PARSER_SIDECAR`, `DM_IMAGE_RESTORE_RUNNER` | a local build | The image each service runs, such as a published release image. Each one left empty is built from the checkout. `DM_IMAGE_API` also runs the worker, the migration job and the `restore` job. |

## Not covered

These settings exist for the project's hosted service. Leave them unset when self-hosting:

- `DM_INBOUND_WEBHOOK_MAX_MB` and three settings for the webhook's credentials and source-address allowlist, a second way to receive Email in

## Related pages

- [Configure your installation](../how-to/self-hosting/configure.md)
- [Services, ports and networks](./services-and-ports.md)
- [Operator command line](./cli.md)
