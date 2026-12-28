---
title: "ADR-0032: The master key can live in a separate key service"
sidebar_label: "0032: KMS sidecar"
sidebar_position: 32
sidebar_custom_props:
  area: "Encryption and privacy"
description: Why the KMS master key can be held by a separate key service instead of the application process.
---

# ADR-0032: The master key can live in a separate key service

- **Status:** Accepted (unwrapping family keys, the family limits and the canaries superseded by [ADR-0089](/adr/0089-members-devices-hold-every-key))
- **Date:** 2026-07-29
- **Deciders:** Project maintainers

## Context

Every family's data key (DEK) is wrapped by one master key
([ADR-0004](/adr/0004-per-family-envelope-encryption)). Whoever holds the master key can
unwrap every family's DEK. With the original `local` backend, `LocalKMS` built an AES-GCM
object from `DM_MASTER_KEY` when the process started and held it for the life of the
process.

That process is the API. It also parses files that any user can upload (PDFs, images,
office documents, zips), holds a live database session, and carries every other
credential in the environment. Document parsers are historically a rich source of
remote-code-execution bugs. So the shortest path from "ordinary user" to "every family's
data, for ever" was one parser bug: compromise the API, read the master key from memory
or from `/proc/self/environ`, and walk away with the root of the whole system.

Two independent changes break that chain. One moves parsing out of the API into a process
with no keys ([ADR-0047](/adr/0047-restricted-parser-runner) records its later form). This
record is the other: move the key out.

## Options considered

### Keep the key in the API process (`local`)

No extra component. Any compromise of the API is a permanent compromise of every family.
It stays available for running the app outside Docker Compose.

### HashiCorp Vault Transit (`vault`)

A mature product built for this. It needs persistent storage, an unseal procedure and a
private network to the app. Many small and hosted deployments don't have those, and
reaching Vault over the public internet would put a network hop on every crypto-boundary
open. Its wrap format also differs from `LocalKMS`, and `rewrap-master` always wraps into the
`LocalKMS` format, so an existing installation cannot be moved onto Vault. We support it as a
backend for operators who already run Vault and choose it before the first family.

### A small key service inside the deployment (`service`)

A separate container that holds the master key and does nothing but wrap and unwrap. The
API holds only a token that lets it ask. No new infrastructure, and it uses the same wrap
format as `LocalKMS`.

## Decision

We added `DM_KMS_BACKEND=service` and the key service in `kms/`, and Docker Compose uses it
by default.

- **The key lives only in the `kms` container.** The API and worker get
  `DM_KMS_SERVICE_URL` (`http://kms:8002`) and a service token. Compose sets
  `DM_MASTER_KEY` to empty on both, and production startup refuses to run in `service` mode
  if `DM_MASTER_KEY` is present on the app, or if the service URL looks public.
- **Deliberately minimal.** The service has `/wrap`, `/unwrap`, `/health` and `/tripwires`.
  It has no database, no parsers, no ML libraries, no outbound network (its Compose network
  is `internal: true`), no published port, a read-only root filesystem, no Linux
  capabilities, and one worker. Request bodies over 4 KiB are refused.
- **Wire-compatible with `LocalKMS`.** The wrap format is the same
  (`nonce(12) || AES-256-GCM(dek, aad)`), so switching an existing install from `local` to
  `service` needs no re-wrap. A test checks both directions.
- **Detection lives in the key service**, where an attacker in the API can't edit the logs.
  The API and worker can present different tokens; the service counts how many distinct
  families each caller unwraps in a window and can alert or, opt-in, refuse; unwrapping a
  canary family raises an alert. Calls are admitted against fixed per-credential budgets,
  and a refusal is a retryable 503, never a 401 or 403.

## Consequences

- A remote-code-execution bug in the API now yields a token that can ask for unwraps, which
  are rate-limited and logged elsewhere, instead of the master key. An attacker can still
  read the DEKs unwrapped during their window, so this narrows a compromise; it does not
  make one harmless.
- The operator can still decrypt everything, because the deployment holds the keys
  ([ADR-0005](/adr/0005-server-held-keys-not-end-to-end)). The key service changes where the
  key sits, not who controls it.
- Every crypto-boundary open now includes a network call to the service. It is on a private
  network in the same deployment, so the hop is short, but it is not free.
- The key service is now on the critical path. If it is down, nothing can be decrypted, so
  it has a health check and the API's readiness probe has its own credential.
- More configuration: separate service, worker and probe tokens, and rate limits that must
  suit the installation's size. Development defaults are refused in production.
- Master-key rotation is unchanged: `python -m app.cli rewrap-master` re-wraps every DEK
  under a new key. In `service` mode the new key is then installed on the key service, the
  only component that holds it.
- **Revisit if** a deployment target offers a managed key service the app can reach
  privately. A new backend can sit beside the existing three.

## Where it lives

- [kms/main.py](gh:kms/main.py) and [kms/budgets.py](gh:kms/budgets.py): the key service and
  its admission budgets
- [kms/Dockerfile](gh:kms/Dockerfile): its image
- [app/security/kms.py](gh:app/security/kms.py): `LocalKMS`, `VaultKMS` and `ServiceKMS`
- [app/config.py](gh:app/config.py): `kms_backend` and the production refusals
- [docker-compose.yml](gh:docker-compose.yml): the `kms` service and its internal network
- [tests/test_kms_service_mode.py](gh:tests/test_kms_service_mode.py) and
  [kms/test_budgets.py](gh:kms/test_budgets.py)
- [Keep the master key in the KMS sidecar](../how-to/self-hosting/run-the-kms-sidecar.md)
  and [Sidecars and isolated runners](../explanation/architecture/sidecars.md)
