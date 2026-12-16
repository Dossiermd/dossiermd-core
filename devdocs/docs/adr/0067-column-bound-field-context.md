---
title: "ADR-0067: An encrypted field's associated data names its column"
sidebar_label: "0067: Column-bound field context"
sidebar_position: 67
sidebar_custom_props:
  area: "Encryption and privacy"
description: "Every encrypted field is bound to its table, row and column, so a blob moved between two columns of one row fails to decrypt. One builder makes the context on the server and on each app."
---

# ADR-0067: An encrypted field's associated data names its column

- **Status:** Accepted
- **Date:** 2026-12-14
- **Deciders:** Project maintainers

## Context

[ADR-0007](/adr/0007-aes-gcm-with-context-binding) binds each encrypted field to its family
and its row through the AES-GCM associated data: `<family_id>|record:<id>` for a medical
record. The context named the row but not the column, so every encrypted column of one row
shared it. A party who can write the database could swap two ciphertexts within one row, for
example a record's title and its body, or a measurement's value and its notes, and both would
still decrypt. ADR-0007 listed "another field slot" among the moves that fail; for two columns
of the same row that was not true. The encryption lab on this site showed the swap succeeding.

Since envelope version 2 ([ADR-0025](/adr/0025-envelope-v2-and-encrypted-vectors)) the
associated data is also part of the HKDF `info` that derives each field's subkey, so whatever
the context names selects the key as well as being authenticated.

The project has no production data yet, so the format can change without carrying old
ciphertext forward.

## Options considered

### Name the column in every field's context (chosen)

The context becomes `label:row_id|column`, for example `record:<id>|title_ciphertext`. One
builder makes it, and each model's `aad_context(column)` passes the column it is writing or
reading. A swapped blob then fails exactly like a blob moved to another row.

### Keep the row context and add a per-column key

A separate HKDF step per column gives the same separation, but adds a second mechanism beside
the associated data that every client twin would have to copy.

### Keep the row context, and treat the swap as accepted residue

Cheapest, but it leaves a write-access attacker able to show one field's text in another's
place without any failure, which the encryption model claims to prevent.

## Decision

We bind every field encrypted under a family key to its **table label, row id and column
name**. The context is `label:row_id|column`; the cipher adds the family id (and, for
envelope `0x21` and `0x03`, the header) in front as before. One builder makes it:
`app/security/field_aad.py` on the server, with twins `fieldContext` in the web, Android and
iOS `TnoCrypto` files, all pinned by the `field_context` vectors in
`tests/fixtures/tno_crypto_vectors_v1.json`, which also carry a swapped blob each client must
refuse. The builder refuses a label or column that is not a plain lower-case identifier and a
row id containing `|`, so two different triples cannot produce the same context.

The few contexts that were already column-specific keep their own label and gain the column
too (`workout_route:<id>|route_ciphertext`, `member-photo:<id>|photo_ciphertext`,
`file_dek:<id>|wrapped_file_dek`). Search chunk text is bound to its parent's label and the
`chunk_ciphertext` column; search vectors keep `chunk_vector:<parent>:<index>`. Envelopes that
are not family fields (key wraps, the recovery wrap, journal prose, outward seals, the regional
backup stream) are unchanged.

There is no compatibility path: ciphertext written before this change no longer decrypts.

## Consequences

- **A column swap fails loudly.** It raises `InvalidTag`, and an unexpected failure raises the
  same security signal as any other.
- **Every read and write names its column.** `aad_context()` without a column no longer exists,
  so a missed call site is a type error rather than unreadable data. Code that loops over a
  model's encrypted columns (DEK rotation, the batch fold, the privacy toggles) passes each
  column in turn.
- **Old data does not open.** Databases written before the change must be recreated, and
  encrypted backups made before it cannot be restored by later versions. The portable archive,
  which carries plaintext, is unaffected. Frozen test fixtures that held ciphertext were
  re-encrypted under the new contexts.
- **The offline viewer is unaffected.** It reads the portable archive's plaintext data shards
  and holds no family key.
- **Revisit if** a column is renamed: the rename is a re-encryption, because the old name is part
  of every existing blob's context.

## Where it lives

- [`app/security/field_aad.py`](gh:app/security/field_aad.py): `field_aad`, `field_context_str`
- Each model's `aad_context(column)`, for example
  [`app/models/record.py`](gh:app/models/record.py)
- [`app/security/rotation.py`](gh:app/security/rotation.py): DEK rotation passes each field's
  column
- [`web/src/lib/tnoCrypto.ts`](gh:web/src/lib/tnoCrypto.ts),
  [`TnoCrypto.kt`](gh:android/app/src/main/java/com/dossiermd/security/TnoCrypto.kt),
  [`TnoCrypto.swift`](gh:ios/DossierMD/Security/TnoCrypto.swift): `fieldContext`
- [`tests/fixtures/tno_crypto_vectors_v1.json`](gh:tests/fixtures/tno_crypto_vectors_v1.json):
  `field_context`, checked by `tests/test_tno_crypto.py` and each client's twin test
