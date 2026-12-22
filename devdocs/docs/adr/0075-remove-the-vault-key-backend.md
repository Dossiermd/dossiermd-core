---
title: "ADR-0075: Remove the HashiCorp Vault key backend"
sidebar_label: "0075: Remove the Vault key backend"
sidebar_position: 75
sidebar_custom_props:
  area: "Encryption and privacy"
description: "The master key lives in the key service or, outside Compose, in the API process. The HashiCorp Vault backend is gone, because production could not run on it."
---

# ADR-0075: Remove the HashiCorp Vault key backend

- **Status:** Accepted
- **Date:** 2026-12-22
- **Deciders:** Project maintainers

## Context

[ADR-0032](/adr/0032-kms-sidecar) kept HashiCorp Vault's transit engine as a third place for the
master key. [ADR-0059](/adr/0059-tno-zero-standing-key) then moved families' keys onto their
members' devices. The keys behind sign-in and the worker's job tickets now come from the key
service, and Vault's transit engine cannot provide them, so production refused to start on `vault`.
Only a development installation could still use it.

The backend also promised more than it checked. A wrapped key is bound to its family only when the
transit key was created with `derived=true`. On any other key, Vault ignores the binding without an
error, and nothing in the application noticed.

## Options considered

### Keep it for development installations

This needs a startup check on the transit key, and a second wrap format that no production
installation ever exercises.

### Make it work in production

Vault would hold a master key that no longer opens families' data, and the key service would still
have to run beside it for sign-in.

### Remove it

Less key-handling code, and one wrap format everywhere. An operator who already runs Vault cannot
use it for this.

## Decision

We will remove the `vault` value of `DM_KMS_BACKEND` and the `DM_VAULT_*` settings. `service` and
`local` stay, and share one wrap format. This replaces the part of ADR-0032 that kept Vault as an
option; the rest of that record stands.

## Consequences

- A development installation on Vault must run `rewrap-master` before it upgrades. Afterwards
  nothing can open its keys.
- **Revisit if** operators ask for an external key store. It would have to serve the sign-in keys
  too, not only wrap and unwrap.

## Where it lives

- [app/security/kms.py](gh:app/security/kms.py): the `KMS` interface, `LocalKMS` and `ServiceKMS`
- [app/config.py](gh:app/config.py): `kms_backend` and the production refusals
