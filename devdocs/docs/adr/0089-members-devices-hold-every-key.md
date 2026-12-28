---
title: "ADR-0089: Members' devices hold every family's keys"
sidebar_label: "0089: Devices hold every key"
sidebar_position: 89
sidebar_custom_props:
  area: "Encryption and privacy"
description: "Why the older custody, where the server kept each family's key wrapped under the master key, was removed together with the older password sign-in."
---

# ADR-0089: Members' devices hold every family's keys

- **Status:** Accepted
- **Date:** 2026-12-28
- **Deciders:** Project maintainers

## Context

[ADR-0059](/adr/0059-tno-zero-standing-key) added a custody mode in which a family's keys are held
by its members' devices and reach the server only with their requests. It kept the older custody of
[ADR-0004](/adr/0004-per-family-envelope-encryption) beside it, where the server stores each
family's key wrapped under the installation's master key, and it kept the older sign-in, where the
server receives the password. A setting, `DM_TNO_MODE`, chose between them.

Production, staging and every shipped configuration already refused the older mode, so no public
release creates a family under it. What remained was cost and risk. Opening a family, creating
one, inviting, moving out, sharing, backing up and rotating keys each held two branches. The key
service could still be started in a mode that unwraps any family's key, so one wrong setting would
have undone the protection for every family.

## Options considered

### Keep both and convert older families

A conversion needs the member's device to make new keys and the server to encrypt every record
again. Nobody keeps real records under the older custody, so the conversion would have no users.

### Keep the older custody for development and tests

The tests would go on proving the behaviour of a mode that nobody runs.

### Remove the older custody and the older sign-in

One hierarchy, one way to sign in, and a key service that has no code path for a family's key.

## Decision

Every family's keys are made on the owner's device. `DM_TNO_MODE` is gone, and a value left in
`.env` is ignored.

- The columns that held a server-wrapped key, `family_keys.wrapped_dek`,
  `family_keys.custody_mode` and `break_glass_grants.wrapped_vault_bundle`, are dropped. The
  migration stops, and changes nothing, if it finds a family under the older custody.
- The key service refuses every wrap or unwrap for a family key and has no setting that allows
  one. A request for one is an alarm by itself, `kms.family_key_request`: no part of the
  application asks, so whoever does is using the application's credentials outside it. This one
  rule replaces the canary families, and the limits on how many families one caller may open,
  of [ADR-0032](/adr/0032-kms-sidecar).
- `dossiermd rotate-dek` and `dossiermd create-canary` are gone. An owner
  [changes the family's keys](../explanation/security/encryption-model.md#changing-the-keys) in the
  app. `dossiermd rewrap-master` stays for the secrets the server does keep: authenticator-app
  secrets, Email in address tokens and connector credentials.
- The recovery phrase has one format. Its wrapping key is derived with Argon2id at 19,456 KiB of
  memory, 2 passes and 1 lane. The phrase is checked on the person's device, and the server route
  that checked it is gone.
- Restore reads one backup format, `dossiermd.backup.v3`. A `v2` file held a key made for the
  older custody.
- Every account signs in without sending its password. The routes that took a password, or stored
  a hash of one, for a patient account are removed. Operator accounts keep theirs.

## Consequences

What becomes better:

- No setting, and no mistake in a branch, can give the server a standing copy of a family's key.
- There is less to review in the code that opens a family, creates one or backs one up.

Limits we accept:

- **Work without a member present cannot read.** Commands that open a family's records need the
  recovery phrase, and scheduled work can only add records or wait for a member.
- **The operator cannot change a family's keys.** Only an owner can, on a device that holds them.
- **An installation that still holds a family under the older custody cannot upgrade in place.**
  Export its archive with the release that created it, then import the archive into a new family.

The limits that ADR-0059 lists still stand: a compromised API can read what a signed-in member's
request opens, and the default recovery escrow is a standing key for standard records.

## Where it lives

- [`app/security/boundary.py`](gh:app/security/boundary.py#open_family_cipher): the one path to
  plaintext, which needs the keys a request carries
- [`app/security/rotation.py`](gh:app/security/rotation.py#build_tno_family_key): the stored form
  of a family's keys
- [`app/security/opaque.py`](gh:app/security/opaque.py#derive_recovery_key): the recovery phrase's
  key and wrap
- [`kms/main.py`](gh:kms/main.py): the refusal and its log line
- [`app/services/secops/detectors/exfil.py`](gh:app/services/secops/detectors/exfil.py): the alarm
- [`migrations/versions/0028_drop_server_held_keys.py`](gh:migrations/versions/0028_drop_server_held_keys.py):
  the dropped columns and the check before them
- [`tests/test_kms_tripwires.py`](gh:tests/test_kms_tripwires.py): the refusal and the alarm
