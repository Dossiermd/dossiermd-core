---
title: "ADR-0007: AES-256-GCM with associated data binding each ciphertext to its context"
sidebar_label: "0007: AES-GCM with context binding"
sidebar_position: 7
sidebar_custom_props:
  area: "Encryption and privacy"
description: "Why fields are encrypted with AES-256-GCM and bound to their family and record through the associated data."
---

# ADR-0007: AES-256-GCM with associated data binding each ciphertext to its context

- **Status:** Accepted
- **Date:** 2026-06-29
- **Deciders:** Project maintainers

## Context

Field-level encryption with per-family keys ([ADR-0004](/adr/0004-per-family-envelope-encryption))
needs a cipher, and it needs an answer to an attack that encryption alone does not stop:
**moving ciphertext**. Someone who can write to the database, or a bug that copies the wrong
column, could take a valid encrypted blob from one row and put it in another. With a plain
cipher the blob would decrypt in its new place, and the application would show one person's
diagnosis on another person's record, or one family's data in another family.

The first commit's `FamilyCipher` encrypted with AES-256-GCM and documented the defence: "The
family id is mixed into the GCM additional authenticated data, so ciphertext from one family
cannot be silently relocated into another family's row." The record model added its own
context, `record:<id>`, "to defend against blob swap".

## Options considered

### AES-256-GCM with associated data (chosen)

An authenticated cipher in the `cryptography` package, hardware-accelerated on common CPUs,
with a 128-bit tag that detects any change to the ciphertext. Its associated data (AAD) is
authenticated but not stored in the blob, so the decrypting code must supply the same context
string the encrypting code used, or decryption fails.

### AES-GCM without associated data

The same cipher with no context. It detects tampering but not relocation: a blob moved intact
to another row authenticates.

### ChaCha20-Poly1305, XChaCha20, or AES-GCM-SIV

Also authenticated ciphers with AAD. XChaCha20's 192-bit nonce and GCM-SIV's resistance to
nonce reuse are real advantages at high message counts. AES-256-GCM is the common
choice with wide library and hardware support, and the nonce-count concern was later
addressed by per-record subkeys instead
([ADR-0025](/adr/0025-envelope-v2-and-encrypted-vectors)).

### Encrypt whole rows or whole documents

Fewer, larger ciphertexts, but every partial read decrypts everything, and Tier-0 columns
([ADR-0006](/adr/0006-data-tiers-and-processing-opt-out)) would have to live outside the blob
anyway.

## Decision

We encrypt every Tier-1 and Tier-2 field with **AES-256-GCM**, a fresh random **96-bit nonce**
per encryption and the default **128-bit tag**, and we bind each ciphertext to where it
belongs through the associated data:

- **Field encryption:** the AAD is `<family_id>|<context>`. The family id is always present.
  The context names the exact owner of the field, for example `record:<id>` for a medical
  record, `measurement_chunk:<id>` for a packed measurement day, and
  `chunk_vector:<parent_id>:<chunk_index>` for an encrypted embedding.
- **Key wrapping:** the master key wraps a family DEK with the AAD `family:<family_id>`, and
  the recovery wrap uses `recovery:family:<family_id>`. Other KMS-wrapped secrets use their own
  prefixes, such as `totp:<user_id>`.

The stored blob is the nonce followed by the ciphertext and tag. Since 2026-07-06 a one-byte
version prefix comes first, so the format can change without re-encrypting old data
([ADR-0025](/adr/0025-envelope-v2-and-encrypted-vectors)).

## Consequences

- **Relocation fails loudly.** A blob moved to another family, another record or another field
  slot raises `InvalidTag` instead of decrypting. A decryption failure that was not expected
  also raises a security signal.
- **Record ids must survive every round trip.** Because the AAD names the record id, restoring
  a backup must keep the original ids, or the restored fields would not decrypt. Encrypted
  backup restore preserves ids for exactly this reason
  ([ADR-0022](/adr/0022-zip-backup-format-v2)).
- **Every model must supply the right context.** Each encrypted model has an `aad_context()`,
  and the read and write paths must call it the same way. A wrong context is a bug that shows
  up as unreadable data rather than as a leak.
- **Copying data between families is a re-encryption.** A blob cannot be shared as-is.
  Cross-family features decrypt under the source family's key and write a new ciphertext with
  the new row's context: a move-out re-encrypts under the new family's DEK, and record sharing
  encrypts the copy under a per-share content key wrapped for each family.
- **Random nonces have a budget.** With 96-bit random nonces, NIST guidance limits how many
  encryptions one key may perform. Under a single family DEK this was a theoretical concern for
  large families; per-record subkeys removed it.
- **Revisit if** a change in cryptographic guidance moves away from AES-GCM. The version byte
  makes that a local change.

## Where it lives

- [`app/security/envelope.py`](gh:app/security/envelope.py#FamilyCipher.encrypt): `encrypt`, `decrypt`
  and `_aad`
- [`app/security/kms.py`](gh:app/security/kms.py#LocalKMS): `LocalKMS` key wrapping with AAD
- [`app/security/opaque.py`](gh:app/security/opaque.py#seal_recovery_v4): the recovery-wrap AAD
- [`app/models/record.py`](gh:app/models/record.py): `aad_context()` for medical records
- [`app/models/embedding.py`](gh:app/models/embedding.py): `vector_context` for embeddings
- [`tests/test_crypto.py`](gh:tests/test_crypto.py): wrong-context and wrong-family refusals,
  random nonces
