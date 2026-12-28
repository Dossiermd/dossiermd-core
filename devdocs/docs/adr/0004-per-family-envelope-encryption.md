---
title: "ADR-0004: Per-family data keys wrapped by a master key"
sidebar_label: "0004: Per-family envelope keys"
sidebar_position: 4
sidebar_custom_props:
  area: "Encryption and privacy"
description: "Why each family has its own data key, stored only wrapped by a master key held by a pluggable KMS."
---

# ADR-0004: Per-family data keys wrapped by a master key

- **Status:** Accepted (the server-wrapped key and `rotate-dek` superseded by [ADR-0089](/adr/0089-members-devices-hold-every-key))
- **Date:** 2026-06-29
- **Deciders:** Project maintainers

## Context

DossierMD stores conditions, medications, lab results, documents and notes. Disk or database
encryption alone protects against a stolen disk, but not against a database dump, a leaked
backup or a query that crosses tenants: anything that can read the database reads plaintext.
The project wanted medical fields to be ciphertext in the database itself, with a key
structure that would also support key rotation, a hosted service, and restoring a backup on a
different server.

The first commit's `app/security/envelope.py` describes the structure that was chosen:
"KMS master key --wraps--> family DEK --encrypts--> Tier 1/2 fields", with each family having
its own 32-byte data-encryption key that is stored only in wrapped form.

## Options considered

### Database or disk encryption only

Transparent encryption at the storage layer needs no application code. It does nothing
against an attacker who can query the database, read a dump, or exploit an access-control
bug, and it gives no per-tenant separation.

### One application-wide data key

Field-level encryption under a single key protects dumps, but a single leaked key exposes
every family, rotating it means re-encrypting everything, and a backup of one family can
only be restored where that same key exists.

### A key per family, wrapped by a master key (chosen)

Envelope encryption: each family's data key (DEK) encrypts its fields, and a master key held
by a key-management component wraps the DEKs. A leaked DEK exposes one family. The master
key can be rotated by re-wrapping DEKs without touching any field. A family can be given a
fresh DEK on its own. The master key can move into a separate service or a hardware-backed
KMS without changing calling code.

### A key per record or per user

Finer-grained keys narrow exposure further, but a household shares data, and every read
across records would need many key operations. Per-record separation was later achieved
cryptographically without more stored keys, by deriving a subkey per record from the family
DEK ([ADR-0025](/adr/0025-envelope-v2-and-encrypted-vectors)).

## Decision

We encrypt every Tier-1 and Tier-2 field ([ADR-0006](/adr/0006-data-tiers-and-processing-opt-out))
with AES-256-GCM under a **per-family 256-bit data-encryption key**, generated with
`os.urandom(32)` when the family is created.

The DEK is stored only wrapped, in the `family_keys` table, and in two ways:

- **`wrapped_dek`:** wrapped by the master key through the `KMS` interface, with the
  associated data `family:<family_id>`, so a wrapped DEK copied to another family's row will
  not unwrap. The `local` backend wraps with AES-256-GCM (`nonce || ciphertext`) under a
  32-byte master key from `DM_MASTER_KEY`, and refuses any other key length.
- **`recovery_wrapped_dek`:** wrapped a second time under a key derived from the family's
  recovery phrase ([ADR-0010](/adr/0010-recovery-phrase-for-backups)).

The application never unwraps a DEK except through the crypto boundary
([ADR-0008](/adr/0008-one-audited-plaintext-boundary)).

## Consequences

- **A database dump holds no usable key.** Without the master key, wrapped DEKs and field
  ciphertext are useless. Tier-0 columns (dates, types, ids) remain readable by design.
- **One family's exposure is contained.** A leaked DEK decrypts that family only. The operator
  can rotate it with `dossiermd rotate-dek --family <id>`, which re-encrypts that family's
  fields under a new DEK and issues a new recovery phrase.
- **Master-key rotation is cheap.** `dossiermd rewrap-master` re-wraps every DEK (and the
  other KMS-wrapped secrets) under a new master key. No field is re-encrypted.
- **The KMS is a seam.** The interface has grown three backends: `local` (key in process
  memory), `service` (an in-deployment key service that holds the key so the API and worker
  processes don't; Docker Compose runs this) and `vault` (HashiCorp Vault transit)
  ([ADR-0032](/adr/0032-kms-sidecar)).
- **Every decryption needs the family's key.** Work across families opens one key per family.
  Writers take a per-family lock so that a rotation never interleaves with a write.
- **The server holds the keys.** Envelope encryption protects data at rest from anyone without
  the master key. It does not hide data from the running server, which must unwrap DEKs to do
  its job. That is a separate decision: [ADR-0005](/adr/0005-server-held-keys-not-end-to-end).
- **Revisit if** a family needs keys that the server cannot unwrap. The storage shape
  (opaque ciphertext, a wrapped DEK) would not change, but the custody would.

## Where it lives

- [`app/security/envelope.py`](gh:app/security/envelope.py): `generate_dek` and
  `FamilyCipher`
- [`app/security/kms.py`](gh:app/security/kms.py): the `KMS` interface and the `LocalKMS`,
  `VaultKMS` and `ServiceKMS` backends
- [`app/security/boundary.py`](gh:app/security/boundary.py): opening a family
  and the `family:<id>` associated data
- [`app/models/family_key.py`](gh:app/models/family_key.py): the stored, wrapped keys
- [`app/security/rotation.py`](gh:app/security/rotation.py): DEK rotation and master-key
  re-wrap
- [`tests/test_crypto.py`](gh:tests/test_crypto.py): round trips, the wrong-family refusal and
  the 256-bit key check
