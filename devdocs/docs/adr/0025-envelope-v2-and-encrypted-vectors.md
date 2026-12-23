---
title: "ADR-0025: Envelope v2 with per-record subkeys, and RAG vectors are encrypted too"
sidebar_label: "0025: Envelope v2, encrypted vectors"
sidebar_position: 25
sidebar_custom_props:
  area: "Encryption and privacy"
description: "Why envelope version 2 derives a subkey per record, and why retrieval vectors are encrypted and ranked in memory."
---

# ADR-0025: Envelope v2 with per-record subkeys, and RAG vectors are encrypted too

- **Status:** Accepted
- **Date:** 2026-07-07
- **Deciders:** Project maintainers

## Context

By July 2026 two weaknesses had become clear in how ciphertext is produced and what sits beside
it. Neither concerned future quantum attacks, because the at-rest cryptography is all symmetric
(AES-256):

- **One key for every field of a family.** Every Tier-1 field of a family was encrypted
  directly under the family DEK with a random 96-bit nonce
  ([ADR-0007](/adr/0007-aes-gcm-with-context-binding)). NIST SP 800-38D limits how many
  encryptions one key may perform with random nonces, and a family with years of minute-level
  device data writes a great many fields. Relocation was already caught by the associated data,
  but a single key meant one budget and one point of separation for the whole family.
- **Plaintext vectors beside encrypted text.** The retrieval-augmented assistant stored each
  chunk's text encrypted, but its embedding as a plaintext pgvector column with an HNSW index.
  An embedding can be inverted or matched back to its text, and with the built-in hash-based
  stub embedder the vector was a dictionary-exact copy of the Tier-1 content. A database dump therefore leaked what the encryption
  was meant to protect.

The day before, the envelope had gained a one-byte version prefix
(version 1, DEK used directly), so a change of scheme could be made without re-encrypting
existing data.

## Options considered

### For field encryption

- **Keep v1 and rotate DEKs more often.** Resets the nonce budget, but rotation re-encrypts
  everything and is an operator action, not a property of the scheme.
- **Switch to a cipher with larger nonces (XChaCha20-Poly1305, AES-GCM-SIV).** Solves the budget,
  but changes primitive and library support for every client that might one day read the format.
- **Derive a subkey per record from the DEK (chosen).** Keeps AES-256-GCM and the stored DEK,
  and gives each record context its own key.

### For embeddings

- **Keep the plaintext index.** Fast approximate search, and a key-free copy of medical content.
- **An encrypted approximate-nearest-neighbour index.** The scale answer, but complex, and not
  needed at family scale.
- **Encrypt vectors and rank them in memory (chosen).** A family's chunk count is in the
  thousands, so an exhaustive scan inside the crypto boundary takes milliseconds.

## Decision

**Envelope version 2.** Every new write derives a **per-record subkey**:
HKDF-SHA256 keyed by the family DEK, no salt, 32-byte output, with
`info = "dossiermd/envelope/v2|" + <family_id>|<context>`. The field is encrypted with
AES-256-GCM under that subkey, with the same associated data as before, and stored as
`0x02 || nonce(12) || ciphertext`. Reads accept all three framings: v2 (subkey), v1 (DEK
directly) and the original unversioned blobs. A wrong guess at the framing fails GCM
authentication, and the versions use different keys, so flipping the version byte cannot
downgrade a blob.

**Embeddings are encrypted.** Each chunk's vector is packed as float32 and encrypted under the
family DEK with the associated data `chunk_vector:<parent_id>:<chunk_index>`, distinct from the
chunk text's context so a vector cannot be swapped for text or reordered. There is no plaintext
vector column and no ANN index. Retrieval loads the family's candidate chunks (filtered by
embedder, Tier-2 exclusion and person), decrypts and ranks them by cosine distance in memory
inside the boundary, and audits the query as `rag_query`. Migration 0100 dropped the plaintext
column and its indexes and emptied the chunk tables; a reindex rebuilds them.

## Consequences

- **Domain separation is cryptographic.** A blob written for one record can only be read with
  that record's subkey, so a moved blob fails even before the associated-data check.
- **The nonce budget is per record and field context**, not per family, so the random-nonce
  limit is not a concern at any realistic scale.
- **No big-bang migration.** Old blobs keep reading. DEK rotation re-encrypts them to v2 over
  time.
- **A database dump yields neither text nor vectors** for the assistant's index.
- **Retrieval costs grow with the family.** Every query decrypts every candidate vector. This
  is fine for thousands of chunks and would not be for millions. An encrypted ANN index is the
  recorded path if it is ever needed.
- **The pgvector extension is now vestigial** for this purpose. The image and the extension
  remain ([ADR-0002](/adr/0002-postgres-redis-and-a-worker)).
- **After the migration the assistant knew nothing** until each family was re-indexed, by the
  nightly job or `dossiermd reindex --family <id> --full`.
- **Revisit if** families grow to sizes where an exhaustive scan is too slow, or if guidance
  moves away from AES-GCM. The version byte makes the second a local change.

## Where it lives

- [`app/security/envelope.py`](gh:app/security/envelope.py#ENVELOPE_VERSION): `ENVELOPE_VERSION`
  and the HKDF label
- [`app/security/envelope.py`](gh:app/security/envelope.py#FamilyCipher.encrypt): `encrypt`,
  the dual-read `decrypt` and `_subkey`
- [`app/models/embedding.py`](gh:app/models/embedding.py): encrypted embedding columns and
  `vector_context`
- [`app/rag/retrieval.py`](gh:app/rag/retrieval.py) and
  [`app/rag/vecmath.py`](gh:app/rag/vecmath.py): in-memory ranking inside the boundary
- [`migrations/versions/0001_core_baseline.py`](gh:migrations/versions/0001_core_baseline.py): the encrypted vector columns (migration 0100 is squashed into the core baseline)
- [`tests/test_scaling_crypto.py`](gh:tests/test_scaling_crypto.py#test_envelope_new_write_is_versioned_and_roundtrips): envelope
  versions, subkeys and legacy reads
- [`tests/test_rag_encrypted_embeddings.py`](gh:tests/test_rag_encrypted_embeddings.py):
  encrypted embeddings and ranking
