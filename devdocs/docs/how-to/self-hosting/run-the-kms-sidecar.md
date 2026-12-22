---
title: "Keep the master key in the KMS sidecar"
sidebar_label: "KMS sidecar"
sidebar_position: 9
description: "Check that the master key lives only in the kms container, give the key service its three tokens, and choose another backend when you need one."
---

# Keep the master key in the KMS sidecar

DossierMD can keep the master key in a small, separate key service, the `kms` container, instead
of in the API. The API and the worker then hold only tokens that let them ask the key service for
an operation. If the API is compromised, the attacker gets the ability to
ask, which the key service limits and logs, not the key itself.

What they can ask for depends on `DM_TNO_MODE`. With `enforce`, which `.env.example` sets and
production requires, the key service refuses to wrap or unwrap any family's data key. It still
wraps the server's own secrets (authenticator-app secrets, Email in address tokens, connector
credentials), takes part in every sign-in, and issues the short-lived keys that
[zero-standing-key families'](../../explanation/security/encryption-model.md#zero-standing-key-families)
apps and background jobs seal family keys to. With `compat` it also wraps and unwraps each legacy
family's data key.

Docker Compose already runs this setup. This guide checks that it is in place, gives the key
service real tokens for production, and shows the other backends.
[ADR-0032](/adr/0032-kms-sidecar) records the decision, and [Sidecars and isolated
runners](../../explanation/architecture/sidecars.md) explains the design.

## How Compose sets it up

[`docker-compose.yml`](gh:docker-compose.yml) does three things, whatever `.env` says:

- The `kms` container reads `DM_MASTER_KEY` from `.env`. It is the only container that has it.
- The `api` and `worker` services run with `DM_KMS_BACKEND=service` and an empty
  `DM_MASTER_KEY`. In production, the API refuses to start if it can see the master key while it
  uses the key service.
- The `kms` container sits on its own internal network, `kms_internal`, which only the API and the
  worker join. It has no published port and no internet access. The AI containers, which see
  decrypted text, cannot reach it.

The API and the worker present different tokens. The key service can then cap the API, which faces
the internet, without slowing the worker's nightly jobs, which touch every family.

## Give the key service real tokens

On your own computer the three tokens can stay empty, and Compose uses published development
values. In `staging` or `production`, both the API and the key service refuse to start with them.

1. Generate three different values:

   ```bash
   python3 -c "import secrets;print(secrets.token_urlsafe(48))"
   ```

   Run the command three times.

2. In `.env`, set:

   ```ini
   DM_KMS_SERVICE_TOKEN=<value 1>
   DM_KMS_WORKER_TOKEN=<value 2>
   DM_KMS_PROBE_TOKEN=<value 3>
   ```

   | Token | Held by | Lets it |
   | --- | --- | --- |
   | `DM_KMS_SERVICE_TOKEN` | API | Make key-service requests, within the API's limits |
   | `DM_KMS_WORKER_TOKEN` | Worker | Make key-service requests for background jobs. Only this token is given the keys that open job tickets, so without it no background job can open a zero-standing-key family |
   | `DM_KMS_PROBE_TOKEN` | API only | Wrap 32 zero bytes, for the readiness check, and nothing else |

   Each token must be at least 32 characters and different from the other two. Never derive one
   from another.

3. Apply the change:

   ```bash
   docker compose up -d
   ```

## Check that the key is only in the key service

1. Check the key service:

   ```bash
   docker compose ps kms
   ```

   The row shows `(healthy)`.

2. Check that the API cannot see the key:

   ```bash
   docker compose exec api sh -c 'test -z "$DM_MASTER_KEY" && echo "no master key here"'
   ```

   You see `no master key here`.

3. Check that the API can use the key service:

   ```bash
   curl -fsS http://localhost:7400/readyz
   ```

   You see `{"status":"ready","redis":"ok"}`. The readiness check makes one real wrap through the key service.
   On a server where the API has no published port, use `https://app.example.com/api/readyz`.

If the `kms` container exits, the API and the worker still start, because Compose treats it as an
optional dependency. Sign-in then fails, as does every request that needs the key service, and
`/readyz` answers `kms unavailable`. Run
`docker compose logs kms` to see why. The common reasons are a missing or malformed
`DM_MASTER_KEY` and a token that is too short or still the development default.

## Run maintenance from the worker

The key service caps how many different legacy families the API may open in one window, if you
set `DM_KMS_API_SPREAD_LIMIT`. A command that opens every legacy family, such as `rewrap-master`,
can hit that cap from the API container. Run such commands from the worker:

```bash
docker compose exec worker python -m app.cli <command>
```

## Alerts the key service raises

The key service logs `kms.alert` lines that an attacker in the API cannot switch off:

| Setting (on `kms` only) | Effect |
| --- | --- |
| `DM_KMS_API_SPREAD_ALERT` | Log an alert when the API opens more than this many different families in one window. |
| `DM_KMS_API_SPREAD_LIMIT` | Refuse new families for the rest of the window beyond this many. Off by default. Set it well above your busiest window. |
| `DM_KMS_SPREAD_WINDOW_SECONDS` | The window length. |
| `DM_KMS_CANARY_FAMILIES` | Family ids whose every unwrap logs an alert. |

The defaults are in the [configuration reference](../../reference/configuration.md#key-service-sidecar).

The spread settings and the canaries watch unwraps of family keys. With `DM_TNO_MODE=enforce` the
key service refuses those requests before it counts them, so these four settings report nothing.

A canary family is a decoy that no real person uses. Create one with
`docker compose exec worker python -m app.cli create-canary`, add its id to
`DM_KMS_CANARY_FAMILIES` and run `docker compose up -d`. Keep the list secret: anyone who knows it
knows which family to avoid. Compose blanks these settings on the API and the worker, so only the
key service can read them.

## Use another backend

The key service is the right choice for every Compose installation. Two other backends exist.

| Backend | The key lives in | Use when |
| --- | --- | --- |
| `service` | The `kms` container | Every Docker Compose installation (the default). |
| `local` | The API and worker processes | You run the API outside Compose, for example with `uvicorn` on your machine. |
| `vault` | HashiCorp Vault's transit engine | You already run Vault, and you start a new installation on it. |

To use `vault`, or to stay on `local` under Compose, create an override file ([Configure your
installation](configure.md#how-dossiermd-reads-settings) explains how Compose reads one) that
keeps the `kms` container from starting and sets the backend on both services:

```yaml
services:
  kms:
    profiles: ["kms"]
  api:
    environment:
      DM_KMS_BACKEND: vault
  worker:
    environment:
      DM_KMS_BACKEND: vault
```

For `vault`, set `DM_VAULT_ADDR` (it must use `https://`) and either `DM_VAULT_ROLE_ID` with
`DM_VAULT_SECRET_ID` or `DM_VAULT_TOKEN` in `.env`. The transit key must be created with
`derived=true`, so that each family's wrapped key is bound to that family.

:::warning[Vault wraps keys in a different format]
Keys wrapped by Vault are stored in a different format from keys wrapped by `service` or `local`.
`rewrap-master` re-wraps only into the `local`/`service` format, so there is no command that moves
an existing installation onto Vault. Choose Vault before the first family signs up.
:::

Only the `service` backend keeps the keys behind sign-in and behind zero-standing-key families'
grants out of the API. With `local` or `vault`, the API and the worker derive them in their own
process from `DM_MASTER_KEY` ([`app/security/khs_client.py`](gh:app/security/khs_client.py)).

For `local`, set `DM_KMS_BACKEND: local` and `DM_MASTER_KEY: ${DM_MASTER_KEY}` on both services,
and, in production, `DM_ALLOW_LOCAL_KMS_IN_PROD=true` in `.env`.

:::warning[With `local`, the API holds the master key]
The API is the process that receives uploads and talks to the internet. With `local`, a flaw that
lets an attacker run code in it reaches the master key, and the key service's alerts no longer
apply. Production refuses `local` unless you accept that risk with `DM_ALLOW_LOCAL_KMS_IN_PROD`.
:::

Moving from `local` to `service` needs no data migration, because both wrap keys in the same
format. Add the three tokens and run `docker compose up -d`.
