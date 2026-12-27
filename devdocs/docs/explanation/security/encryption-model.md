---
title: "The encryption model"
sidebar_label: "Encryption model"
sidebar_position: 2
description: "How DossierMD encrypts health data at rest: the key hierarchy, the algorithms, context binding, the single plaintext boundary, key rotation and what stays in plaintext."
---

# The encryption model

This page describes how DossierMD encrypts health data at rest, which keys exist, where each one lives and what the design does not protect against. It is written for security engineers and auditors who want to check the claims against the code.

:::warning[The server decrypts; how long it can depends on the custody mode]
DossierMD encrypts data on the server. It is not end-to-end encrypted and it is not zero-knowledge: the server decrypts data to show it to you, to search it, to build reports and to run the optional AI features. What changes between the two custody modes is whether the server keeps a key between requests.

- A family created while the server runs `DM_TNO_MODE=enforce` (the **zero-standing-key** custody mode, `tno_v3`) has no key stored on the server that opens its data. The server decrypts only while a key is in reach: during a member's request, a token's use, a background job's ticket or a recovery. See [Zero-standing-key families](#zero-standing-key-families) and [ADR-0059](/adr/0059-tno-zero-standing-key).
- A family created under `compat` (the **legacy** mode, `legacy_kms`) has its key wrapped by the master key, so whoever controls the master key and the database can decrypt it at any time. See [Why the server holds the keys](#why-the-server-holds-the-keys) and [ADR-0005](/adr/0005-server-held-keys-not-end-to-end).

The custody mode belongs to the family and never changes; no command converts a legacy family. `.env.example` and `docker-compose.yml` set `enforce`, and production startup requires it, but the code's default is `compat` ([`DM_TNO_MODE`](../../reference/configuration.md#key-management)).
:::

## The key hierarchy

This section describes a legacy family. A zero-standing-key family has a different hierarchy, described [below](#zero-standing-key-families); the subkeys, context binding and envelope rules apply to both.

Every family (the unit of tenancy, see [Families, people and logins](../design/family-model.md)) has its own data-encryption key. A single master key protects all of the family keys. Field data is never encrypted under the master key directly.

The diagram shows each key. An arrow points from a key to what it wraps, derives or encrypts.

```mermaid
flowchart TB
  MK["Master key (32 bytes)"]
  PH["Recovery phrase (24 words)"]
  RK["Recovery key (Argon2id)"]
  DEK["Family DEK (32 bytes)"]:::focus
  SUB["Per-record subkey (HKDF-SHA256)"]
  FLD["Encrypted field or file"]
  CEK["Per-share CEK"]
  SEC["TOTP secrets and Email-in tokens"]
  MK -->|wraps| DEK
  MK -->|wraps| SEC
  PH -->|derives| RK
  RK -->|wraps| DEK
  DEK -->|derives| SUB
  SUB -->|"AES-256-GCM"| FLD
  DEK -->|wraps| CEK
```

In words:

- The **master key** is 32 bytes (AES-256). It wraps each family's DEK, and it also wraps a few per-login secrets that are not family data: TOTP secrets and Email-in address tokens. It is never stored in the database.
- Each family's **data-encryption key (DEK)** is 32 random bytes from `os.urandom` ([`generate_dek`](gh:app/security/envelope.py#generate_dek)). It is stored only in wrapped form, in the `family_keys` table, and it is wrapped **twice**: once by the master key (the everyday path) and once by a key derived from the family's recovery phrase (the path that restores backups on another server and authenticates an owner's account recovery).
- Each encrypted field is sealed under a **per-record subkey** derived from the DEK. The subkey is not stored; it is derived again on every read.
- Sharing a record with a connected family uses a random per-share **content-encryption key (CEK)**. The shared copy is encrypted under the CEK, and the CEK is stored twice, encrypted under the owner family's DEK and under the recipient family's DEK, so no family ever uses another family's DEK ([`app/services/sharing.py`](gh:app/services/sharing.py)).

In a legacy family a login's password is not part of this hierarchy. Changing or resetting a password re-keys nothing, and cracking a password hash does not decrypt any data. It would let someone sign in, which is a different problem (see [Authentication, sessions and account recovery](authentication-and-sessions.md)).

## Zero-standing-key families

In a family in the `tno_v3` custody mode the server stores no key, wrapped or otherwise, that it can open on its own ([ADR-0059](/adr/0059-tno-zero-standing-key)). The family has:

- **`DK_Standard`**, which encrypts ordinary Tier 1 content, and **`DK_Private`**, which encrypts the content of items marked "Keep private" ([`app/security/envelope.py`](gh:app/security/envelope.py)).
- **Two X-Wing key pairs** (`Pub_Vault` and `Pub_Vault_Private`). The public halves are stored, so the server can encrypt new data for the family without being able to read it; the private halves travel with the family keys.
- For each person with a login, a copy of these keys encrypted to that login's own key pair ([`FamilyMemberKey`](gh:app/models/family_key.py)). The login's private key is in turn wrapped under a key the person's app derives from their password during an OPAQUE sign-in, so the server never sees the password or that key (see [Authentication, sessions and account recovery](authentication-and-sessions.md)).
- A copy wrapped under the family's **recovery phrase** (Argon2id, time cost 2, 19 MiB, parallelism 1; AAD `dm-recovery-v4:<family-id>`). The phrase opens both keys, `DK_Private` included ([`wrap_recovery_v4`](gh:app/security/opaque.py#wrap_recovery_v4)).

Each key opens the data of one family only. The key service refuses to wrap or unwrap any family key while `DM_TNO_MODE=enforce` ([`kms/main.py`](gh:kms/main.py#classify_aad)), and the API refuses to open a legacy family's master-key wrap in that mode, apart from an operator's recovery command ([`app/security/boundary.py`](gh:app/security/boundary.py#_acquire_family_cipher)).

### How a key reaches the server

- **A member's request.** The app seals `DK_Standard` to a server key that changes every hour and sends it in an `X-Vault-Grant` header. The grant is bound to that session's bearer token, the method, the path and the time, and is refused more than 90 seconds from the server's clock ([`app/security/vault_grant.py`](gh:app/security/vault_grant.py#DEFAULT_GRANT_MAX_SKEW_SECONDS)). Without one, a request that needs data answers `428` (`vault_locked`, `vault_grant_stale`, `vault_key_epoch_mismatch`). `DK_Private` is sent only when the server answers `428 vault_private_key_required`; the server decides when to ask for it. A device that holds no `DK_Private`, as after a 72-hour recovery, says so in the grant: lists then leave private entries out and the answer carries `X-Vault-Private-Omitted: 1`, so the app can say that something is missing. A single private entry, and an export, still answer `428`.
- **A token.** A personal access token or an assistant connector token carries its own wrapped copy of `DK_Standard`, and of the seed that opens readings added with no key present. Only the token opens it. The app sends both keys once, when you create the token. It never carries `DK_Private`.
- **A background job.** A job queued by a request receives a ticket sealed to the worker, holding the keys it needs, valid for at most 30 minutes ([`VAULT_TICKET_TTL_SECONDS`](gh:app/security/worker_ticket.py#VAULT_TICKET_TTL_SECONDS)). Only an export ticket or a key-change ticket may hold `DK_Private` ([the check](gh:app/security/worker_ticket.py#seal_vault_ticket)). A scheduled job that finds no ticket skips the family and counts it.
- **A recovery.** The recovery phrase, or the [72-hour recovery escrow](authentication-and-sessions.md) where an installation runs it.

While a key is in reach, the server can read whatever that key opens: the protection is that it holds nothing between those moments, not that it is blind during them.

### Checking the keys it is handed

The server stores a commitment to each family key for the current key epoch: an HMAC over the family id and epoch, under a key derived from that family key ([`app/security/key_commitment.py`](gh:app/security/key_commitment.py)). Whatever brings it a key (a grant, a token, a job ticket, a restore), the server checks the key against the commitment before it uses it. A key that does not match is refused with `403 vault_keys_unrecognised` and raises a security alert. The commitments are stored when the keys are made: the device that creates a family's keys at sign-up sends both commitments with the sign-up, which is refused without them, and the server computes them itself wherever it holds the keys (a family it creates, a key rotation, a restore). A family whose commitments are missing may read but cannot write (`409 vault_keys_not_recorded`), so no data is ever stored under keys the family has not committed to. A database writer who replaces the commitments together with the keys is not stopped by this check.

A write that started under one key epoch cannot be saved after the family moves to a newer one: the check before each commit reads the family's epoch again and refuses with `428 vault_key_epoch_mismatch` ([`app/security/boundary.py`](gh:app/security/boundary.py)).

### Writing without a key

Email in, health connectors, intake forms, profile mirroring and write-only access tokens add data with no key present. They encrypt each batch to `Pub_Vault` (envelope version 3, one X-Wing encapsulation per batch). The server cannot read a batch it wrote this way. The next request that carries a key folds the pending batches into ordinary rows. A family can hold at most 2,000 pending batches, and 200 from senders outside it.

### Changing the keys

When someone who held the keys has left, an owner can change them ([ADR-0078](/adr/0078-an-owner-changes-the-family-keys)). The feature flag `family_key_change` controls it, and it is on by default. The owner's device makes the new keys and a new recovery phrase, and seals the keys to every member who holds the current ones. A worker job then re-encrypts the family in one transaction ([`app/services/key_change.py`](gh:app/services/key_change.py)). It receives the current and the new keys in two single-use tickets. If anything fails, the family keeps its old keys.

A stored file is not encrypted again: only its file key is wrapped under the new key. Someone who unwrapped that file key before the change, and has the stored file, can still open it.

### Limits of this mode

- **Keys can be generated on the server.** When the server itself creates a family (`POST /units`, a move-out, re-provisioning a survivor after an erasure), it generates the keys with `os.urandom`, writes them and discards them ([`build_tno_family_key`](gh:app/security/rotation.py#build_tno_family_key)).
- **Only an owner can change the keys.** `rotate-dek` refuses a `tno_v3` family ([`app/security/rotation.py`](gh:app/security/rotation.py#rotate_family_dek)). Removing a member does not revoke the keys that member's devices already hold; see [Changing the keys](#changing-the-keys).
- **The apps trust the server's keys on first use.** The server keys the apps check against are not pinned yet.
- **Metadata stays readable.** See [What is encrypted, and what is not](#what-is-encrypted-and-what-is-not).
- **The phone apps cannot create such an account** or complete the password-confirmed forms yet.

## Algorithms and parameters

The table describes a legacy family, apart from the field and subkey rows, which apply to both.

| Purpose | Algorithm | Parameters | Code |
| --- | --- | --- | --- |
| Field and file encryption | AES-256-GCM | 96-bit random nonce, 128-bit tag | [`FamilyCipher.encrypt`](gh:app/security/envelope.py#FamilyCipher.encrypt) |
| Per-record subkey | HKDF-SHA256 | 32-byte output, no salt, `info` = `dossiermd/envelope/v2\|` + AAD | [`FamilyCipher._subkey`](gh:app/security/envelope.py#FamilyCipher._subkey) |
| Wrapping a DEK under the master key | AES-256-GCM | 96-bit random nonce, AAD `family:<id>` | [`LocalKMS`](gh:app/security/kms.py#LocalKMS) |
| Recovery key from the phrase | Argon2id | time cost 3, 64 MiB memory, parallelism 4, 32-byte output, 16-byte random salt | [`_KDF_PROFILES`](gh:app/security/recovery.py#_KDF_PROFILES) |
| Wrapping a DEK under the recovery key | AES-256-GCM | 96-bit random nonce, AAD `recovery:family:<id>` | [`app/security/recovery.py`](gh:app/security/recovery.py) |
| Recovery phrase | BIP39 mnemonic (legacy and reissued); a 64-word list (made on the device at zero-standing-key sign-up) | 24 words: 256 bits of entropy, checksummed; or 144 bits | [`generate_recovery_code`](gh:app/security/recovery.py#generate_recovery_code) |
| Optional archive passphrase | Argon2id + AES-256-GCM | same Argon2id profile; 1 MiB frames, each authenticated with its index and a final-frame flag | [`app/export/archive_crypto.py`](gh:app/export/archive_crypto.py) |
| Passwords | Argon2id | `argon2-cffi` defaults | [`app/security/passwords.py`](gh:app/security/passwords.py) |

All symmetric encryption uses the `cryptography` package's `AESGCM`. Every key in the hierarchy is 256 bits. A BIP39 recovery phrase carries 256 bits of entropy too; the phrase made on the device at zero-standing-key sign-up carries 144 bits, which with Argon2id in front is still far beyond guessing.

### Nonces

Every field, file and key wrap draws a fresh 12-byte nonce from `os.urandom`. The optional archive passphrase is the exception: each frame's nonce is a 4-byte random prefix, chosen once per file, followed by the frame's 8-byte counter, under a key derived for that file from a fresh salt. Random 96-bit nonces have a limit on how many messages one key may safely seal. Envelope version 2 removes that concern in practice: because each record and field context has its own derived subkey, the nonce budget is counted per subkey, not across a family's whole history.

## Context binding with associated data

AES-GCM authenticates **additional authenticated data (AAD)** alongside the ciphertext. DossierMD uses it to bind each ciphertext to the place it belongs.

- **A wrapped DEK** is bound to `family:<family-id>`. A wrapped key copied from one family's row into another's fails to unwrap.
- **A field** is bound to `<family-id>|<context>`, where the context names the table, the row and the column: `record:<id>|title_ciphertext` for a medical record's title, `measurement:<id>|value_ciphertext`, `labresult:<id>|data_ciphertext` and so on. One builder makes every context, [`field_aad`](gh:app/security/field_aad.py), and each model passes its column to it through an `aad_context(column)` method, for example [`MedicalRecord.aad_context`](gh:app/models/record.py). The apps' copies of the builder are twins of it, pinned by shared vectors ([ADR-0067](/adr/0067-column-bound-field-context)).
- **A search vector** is bound to `chunk_vector:<parent-id>:<chunk-index>`, which differs from the chunk text's own context, so a vector cannot be swapped for a text blob or reordered ([`vector_context`](gh:app/models/embedding.py#vector_context)).
- **A recovery wrap** is bound to `recovery:family:<family-id>`.

With envelope version 2 the AAD is also part of the HKDF `info`, so the context selects the key as well as being authenticated. A blob moved to another row or another family fails twice: the derived subkey is wrong, and the AAD does not match. The context also names the column, so a blob moved between two fields of the same row fails in the same way. You can try each case in the [Encryption lab](../../playground/encryption-lab.mdx).

The practical consequence: **if you copy ciphertext from one row to another, it does not decrypt.** It also means row ids must survive a backup and restore unchanged, which is why the restore path preserves them (see [Backups, restore and erasure](backup-and-erasure-safeguards.md)).

## Envelope formats

Each field blob starts with a version byte, so the format can change without re-encrypting everything at once.

| Version | Layout | Key |
| --- | --- | --- |
| Legacy (no version byte) | `nonce(12) ‖ ciphertext+tag` | the DEK directly |
| 1 | `0x01 ‖ nonce(12) ‖ ciphertext+tag` | the DEK directly |
| 2 (legacy families) | `0x02 ‖ nonce(12) ‖ ciphertext+tag` | the HKDF per-record subkey of the DEK |
| `0x21` (zero-standing-key families) | `0x21 ‖ slot(1) ‖ key epoch(2) ‖ nonce(12) ‖ ciphertext+tag` | the HKDF per-record subkey of the standard key (slot `0x01`) or the private key (slot `0x02`) |
| `0x03` (zero-standing-key families, keyless writers) | `0x03 ‖ slot(1) ‖ batch id(16) ‖ nonce(12) ‖ ciphertext+tag` | the HKDF per-record subkey of a one-time batch key, itself encapsulated to the family's X-Wing public key in `vault_batches` |

A legacy family's new writes always use version 2 ([`ENVELOPE_VERSION`](gh:app/security/envelope.py#ENVELOPE_VERSION)). A zero-standing-key family's writes use `0x21`. The slot and the key epoch are part of both the HKDF `info` and the AAD, so a blob cannot be relabelled as the other key's or as an older epoch's. A writer that holds no family key, such as Email in or a connector sync, uses `0x03`: it can add rows that only a holder of the family's keys can read back. For the first three rows, reads accept all three. The decryptor tries the versioned framing first and, if GCM authentication fails, falls back to the legacy framing. This is safe because a mis-framed blob fails authentication with probability close to 1 (the tag-forgery bound), and because the versions use different keys: changing the version byte selects a different key, and the blob then fails to authenticate. A downgrade by flipping that byte is not possible. Rotating a family's DEK rewrites old blobs as version 2. [ADR-0025](/adr/0025-envelope-v2-and-encrypted-vectors) records the change.

Wrapped DEKs have their own formats. The local and sidecar backends both produce `nonce(12) ‖ AES-256-GCM(dek)`, byte for byte, so moving between them needs no migration. The recovery wrap is `version(1) ‖ nonce(12) ‖ ciphertext`, where the version byte selects the Argon2id profile, so the key-derivation parameters can be strengthened later as a new version without breaking old wraps.

## Where the master key lives

The application never handles the master key through anything except the `KMS` interface in [`app/security/kms.py`](gh:app/security/kms.py), which offers only "wrap" and "unwrap". The backend is chosen by `DM_KMS_BACKEND`:

| Backend | Where the master key is | Notes |
| --- | --- | --- |
| `service` | in the separate `kms` container ([`kms/main.py`](gh:kms/main.py)) | The default in `docker-compose.yml`. The API and worker hold only a token that lets them ask for wraps and unwraps. |
| `local` | in the memory of the API and worker processes, read from `DM_MASTER_KEY` | For running outside Compose. Production startup refuses it unless `DM_ALLOW_LOCAL_KMS_IN_PROD=true`. |

`docker-compose.yml` sets `DM_KMS_BACKEND=service` and blanks `DM_MASTER_KEY` on the API and worker whatever `.env` says, so in a Compose install only the `kms` container holds the key. That container has no database, no parsers, no outbound network and no published port, and it sits on an internal network that only the API and worker join. The AI containers, which see decrypted text, cannot reach it. With the sidecar backend, production startup also refuses a `DM_MASTER_KEY` set on the API or worker, because a key in that environment would defeat the separation.

The point of the sidecar is to limit what a compromise of the API yields. An attacker who runs code in the API gets a token that can request unwraps, not the master key itself, and the sidecar counts and alerts on unusual unwrap patterns. [Threat model and design limits](threat-model.md) states exactly what that does and does not buy. Running the sidecar is covered in [Keep the master key in the KMS sidecar](../../how-to/self-hosting/run-the-kms-sidecar.md), and the decision in [ADR-0032](/adr/0032-kms-sidecar), [ADR-0059](/adr/0059-tno-zero-standing-key), [ADR-0060](/adr/0060-tno-metadata-and-connector-limits).

## The single plaintext boundary

There is one sanctioned way to get plaintext family data: [`open_family_cipher`](gh:app/security/boundary.py#open_family_cipher) in `app/security/boundary.py` ([ADR-0008](/adr/0008-one-audited-plaintext-boundary)). It is an async context manager that:

1. takes the family's crypto lock (exclusive for a write, shared for a read),
2. reads the family's wrapped DEK,
3. asks the KMS to unwrap it, bound to `family:<id>` (for a zero-standing-key family, it opens the key the request, token or ticket supplied instead, and answers `428 vault_locked` when there is none),
4. writes a `key_unwrap` audit row naming the principal and the family,
5. hands back a short-lived `FamilyCipher`,
6. overwrites the DEK buffer with zeros when the block ends.

The sequence below shows a read of a legacy family through the boundary.

```mermaid
sequenceDiagram
  participant R as API route or job
  participant B as open_family_cipher
  participant D as PostgreSQL
  participant K as Key service
  R->>B: open(family, principal, reason)
  B->>D: take family crypto lock
  B->>D: read wrapped DEK
  B->>K: unwrap(wrapped DEK, family AAD)
  K-->>B: DEK
  B->>D: write key_unwrap audit row
  B-->>R: FamilyCipher
  R->>R: decrypt fields with their context
  R->>B: leave the block
  B->>B: zero the DEK buffer
```

Some details that matter for review:

- **Every unwrap is attributed.** The principal is either a user (from an authenticated session) or a named worker, such as `measurement-compaction`, `malware-scan`, `document-parser` or `cli` ([`app/security/principal.py`](gh:app/security/principal.py)). There is no ambient "the application can read everything" identity.
- **The audit row joins the caller's database transaction.** Within one authenticated request, repeated unwraps of the same family by the same actor fold into one row that carries the count, so the log records how many unwraps happened without one row per call ([`app/audit/log.py`](gh:app/audit/log.py)). The nightly measurement compactor is the one caller that commits its audit row in a separate session before it decrypts anything.
- **The audit row does not keep the caller's reason.** Every caller passes a `reason` string, but the audit writer stores only a fixed reason or the unwrap count, so no free text written by code reaches the log. The row records who, which family and when (and, for a request, the client address and label), not why.
- **Read leases cannot encrypt.** A cipher opened with `for_write=False` refuses to encrypt. Readers of one family run together; a writer, a DEK rotation, compaction, a restore or an erasure waits for them ([ADR-0054](/adr/0054-shared-crypto-read-locks), [`app/security/locks.py`](gh:app/security/locks.py)).
- **A cipher cannot outlive its transaction.** Commit, rollback or closing the session invalidates the lease even if Python code still holds a reference. A cipher from another family or another session is refused.
- **Zeroing is best effort.** The DEK is held in a `bytearray` so the long-lived copy can be overwritten. Python cannot promise that no other copy exists: OpenSSL keeps its own copy inside each `AESGCM` object, and derived subkeys are short-lived immutable `bytes`.

### Key handling outside the boundary

"One sanctioned way to plaintext" is a rule about reading family data. A few key-management paths handle key material directly, and a reviewer should know where they are:

- **Shared records.** The per-share CEK is itself decrypted inside `open_family_cipher` (under the owner's or the recipient's DEK). The code then builds a separate cipher from the CEK to read or write the shared copy, outside that block ([`app/services/sharing.py`](gh:app/services/sharing.py)). Each read writes a `share_read` audit row as well as the `key_unwrap` row.
- **Master-key rotation.** `rewrap-master` asks the old and the new key to unwrap and wrap each family DEK directly, through the `KMS` interface. It decrypts no field and writes no `key_unwrap` rows ([`app/security/rotation.py`](gh:app/security/rotation.py)).
- **DEK rotation.** The old DEK is opened through `open_family_cipher`; the new DEK is generated and used as a write-only cipher inside the same transaction.
- **Recovery-phrase operations.** Provisioning, phrase reissue, phrase verification, owner account recovery and backup restore derive the recovery key and wrap or unwrap the DEK directly in [`app/security/boundary.py`](gh:app/security/boundary.py) and [`app/security/recovery.py`](gh:app/security/recovery.py). None of them decrypts a field. Reissue and restore write a `key_rewrap_recovery` audit row.
- **Per-login secrets.** TOTP secrets and Email-in address tokens are wrapped and unwrapped with the master key through the `KMS` interface, bound to `totp:<user-id>` and `inbound_address:<address-id>`. They are not family data and do not use a family DEK. The key service still serves these in `enforce` mode, along with health-connector credentials, so a connector can fetch new readings with no member present.

## What is encrypted, and what is not

DossierMD classifies every stored field into a tier ([`app/security/tiers.py`](gh:app/security/tiers.py)). Tier 1 (medical) and Tier 2 (private) are encrypted under the family key (in a zero-standing-key family, `DK_Standard` and `DK_Private` respectively). Tier 0 (operational) is stored in plaintext, so the server can list, sort, filter and schedule without a key. The tiers and the processing opt-out are explained in [Data tiers and the processing opt-out](data-tiers.md). [The life of a reading](life-of-a-reading.mdx) follows one measurement through every step, from the phone to a backup and an export.

The Tier 0 columns are chosen to be low-sensitivity, but they are not nothing. In plaintext, the database holds:

- each person's display name, relationship label, sex, year or date of birth, date of death and blood group (a profile photo is encrypted),
- the family's name,
- each login's email address, display name, country, timezone and, if the person opts in to weather features, a coarse location cell (about 55 km),
- for medical records: the record type (condition, medication, allergy and so on), its dates, the coding system name and whether it is marked hereditary; the title, body, code and details are encrypted,
- for measurements: the metric type, the custom metric name, the unit, the source app and the time of each reading; the values and notes are encrypted (after compaction, older readings' individual times move inside the ciphertext too, see [ADR-0026](/adr/0026-measurement-compaction)),
- for documents: the file name, display name, content type, size, document type, date, folder tags and the name of the group (collection) a file was uploaded in; the file and its extracted text are encrypted,
- for medications and supplements: kind, frequency, dose schedule, ingredient class, active state and dates; the name and dose are encrypted,
- for lab results: the panel type, the analyte code (for example `hba1c`) and the collection date; the panel name, value, unit and reference range are encrypted,
- for calendar events: the event type and times; the title, notes and location are encrypted,
- the privacy flags themselves, and the audit log.

A zero-standing-key family moves a few of these out of plaintext ([`app/security/tno_metadata.py`](gh:app/security/tno_metadata.py)). A person's display name and a document's file name are stored encrypted, with a placeholder in the plaintext column. The lab panel type, the analyte code, the vaccine code, the questionnaire key and the custom metric name are stored as a keyed hash (HMAC under `DK_Standard`), which lets the server match equal values without reading them. The rest of the list stays plaintext, including each login's display name and email address, the family's name, the relationship label, sex, dates of birth and death, blood group, the measurement metric type and source app, record types, dates, units, sizes and which rows relate to which ([ADR-0060](/adr/0060-tno-metadata-and-connector-limits)).

Some plaintext columns exist for this custody mode. Each reading a login writes records that login (`Measurement.written_by_user_id`), so that an upload without keys is matched only against readings the same login wrote and their mirrored copies ([`find_keyless_duplicate`](gh:app/services/measurement.py)). It is empty for readings from workers, connectors and copies mirrored from another family (until that login re-imports the reading with keys), it is not in family backups, and it is cleared when the login is erased. The recovery service's id for a pending escrow reset (`PasswordResetHold.hsm_hold_id`) and the hold ends the server still owes that service (`User.pending_hsm_cancels`: hold id, operation, a reason chosen by the server, attempt count and next attempt time) are plaintext as well; they hold no key, token or share ([`app/services/recovery_hold_cancels.py`](gh:app/services/recovery_hold_cancels.py)).

:::note
In a legacy family, file names and custom metric names are user-chosen text in plaintext. A document called `hiv-test-results.pdf` reveals its subject to anyone who can read the database. The [Data tier reference](../../reference/data-tiers.md) lists the Tier 0 columns per domain.
:::

Files can live outside PostgreSQL (`DM_BLOB_BACKEND=fs` or `s3`). The blob store holds the same ciphertext the database column would hold; it neither encrypts nor decrypts ([`app/services/blobstore.py`](gh:app/services/blobstore.py)).

## Search over encrypted data

DossierMD does not use searchable or deterministic encryption. Search works by decrypting inside the boundary.

- **The retrieval index for the assistant (RAG)** stores each chunk's text and its embedding vector, both AES-256-GCM encrypted under the family DEK. There is no plaintext vector column and no approximate-nearest-neighbour index. A query decrypts the family's candidate vectors inside the boundary and ranks them by cosine distance in memory ([`app/rag/retrieval.py`](gh:app/rag/retrieval.py), [`app/models/embedding.py`](gh:app/models/embedding.py)). A database dump therefore yields no vectors that could be inverted or matched against a dictionary. The cost is linear scanning per family, which is a few milliseconds at family scale.
- **In-app search** builds a per-family index of decrypted short fields, held in the memory of the API process only, never in Redis, with a short time-to-live and a byte budget ([`app/services/search_index.py`](gh:app/services/search_index.py)). Building it goes through the boundary and is audited.

Both exclude private items. See [Data tiers and the processing opt-out](data-tiers.md).

## Key rotation

There are two separate rotations, for two different events. Both are operator CLI commands, and both apply only to legacy families: a zero-standing-key family has no master-key wrap to rotate, and `rotate-dek` refuses it ([Operator command line](../../reference/cli.md)). The key service derives the OPAQUE sign-in keys and its signing key from `DM_KHS_SEED`, which is the master key unless it is set, so `rewrap-master` refuses on an installation with zero-standing-key families until that seed is pinned (see [Rotate the master key](../../how-to/self-hosting/rotate-the-master-key.md)).

**Rotating the master key** (`python -m app.cli rewrap-master --new-key …`) unwraps every family DEK, TOTP secret and Email-in address token with the old master key and wraps it again with the new one ([`rewrap_all`](gh:app/security/rotation.py#rewrap_all)). The DEKs do not change, so no field is re-encrypted. Each family commits separately and a re-run skips families already on the new key; the operator stops traffic and workers first, keeps both keys until the command finishes, then installs the new key and restarts. It is cheap, and it is what you do if the master key may have leaked or on a schedule. The recovery wraps do not involve the master key, so recovery phrases keep working. See [Rotate the master key](../../how-to/self-hosting/rotate-the-master-key.md).

**Rotating a family's DEK** (`python -m app.cli rotate-dek --family <id>`) creates a new DEK and re-encrypts every Tier 1 and Tier 2 field and file of that family under it, re-wraps the family's share CEKs, drops the family's search chunks, issues a new recovery phrase and increments `key_version` ([`rotate_family_dek`](gh:app/security/rotation.py#rotate_family_dek)). It runs in one transaction: a failure rolls back and leaves the family readable under the old key. After a successful commit, file-store copies encrypted under the old key are deleted, and the old recovery phrase no longer opens the live data. Run `reindex --family <id> --full` afterwards to rebuild search. This is the response to a suspected DEK leak or to a member with access to the recovery phrase leaving the family. See [Rotate a family's data key](../../how-to/self-hosting/rotate-a-family-key.md).

:::note
A family backup carries the recovery wrap that was current when the backup was made. Reissuing the phrase or rotating the DEK changes the server's copy, not backups you already hold, so an older backup still opens with the phrase that was current at the time.
:::

## Why the server holds the keys

This section describes the legacy custody mode, and the reasoning that still applies to a zero-standing-key family while it holds a key.

A server cannot index, search, summarise or build a report from data it cannot read. Zero-knowledge encryption and server-side processing of the same data are mutually exclusive. DossierMD chose server-side processing and put its effort into making each decryption narrow, attributed and auditable, rather than making the host blind ([ADR-0005](/adr/0005-server-held-keys-not-end-to-end)).

What this means in practice:

- **The operator can read a legacy family's data.** Whoever runs the server controls the master key and the database, and can run `python -m app.cli export`. For a zero-standing-key family that command refuses to run without the family's recovery phrase (`--recovery-code`); the operator reads its data only while a key is in reach, as described above. For a self-hoster, that is you. For a hosted service, it is the provider. The operator console is a separate application with its own accounts and it receives no family keys, but shell access to the server is a different thing (see [What an operator can see and do](operator-access.md)).
- **An attacker who becomes the server can read what the server can read.** The key sidecar raises the cost and the noise of doing so at scale. It does not prevent it.
- **Encryption at rest protects against copies of storage.** A database dump, a disk image or a stolen backup file does not reveal Tier 1 or Tier 2 content without the master key or the recovery phrase. For a zero-standing-key family the master key does not help: only the recovery phrase, a member's password and device, or the recovery escrow with its seed open it.
- **In a legacy family, private items are a processing rule, not a separate key.** Tier 2 items are encrypted under the same family DEK as Tier 1. The "Keep private" flag keeps them away from automated processing and outward sharing; it does not hide them from the server or from the family's own members. In a zero-standing-key family they have their own key, `DK_Private`.

## Where it lives

- [`app/security/boundary.py`](gh:app/security/boundary.py): `open_family_cipher`, family key provisioning, recovery re-wrap and phrase reissue
- [`app/security/grant_context.py`](gh:app/security/grant_context.py), [`app/security/vault_grant.py`](gh:app/security/vault_grant.py), [`app/security/worker_ticket.py`](gh:app/security/worker_ticket.py): how a zero-standing-key family's keys reach a request or a job
- [`app/security/envelope.py`](gh:app/security/envelope.py): `FamilyCipher` and the envelope versions
- [`app/security/kms.py`](gh:app/security/kms.py): the `local`, `service` and `vault` backends
- [`app/security/recovery.py`](gh:app/security/recovery.py): the recovery phrase and its wrap
- [`app/security/rotation.py`](gh:app/security/rotation.py): master-key rewrap and DEK rotation
- [`app/security/tiers.py`](gh:app/security/tiers.py): the tier definitions
- [`kms/`](gh:kms/): the key sidecar
- [`tests/test_crypto.py`](gh:tests/test_crypto.py), [`tests/test_rag_encrypted_embeddings.py`](gh:tests/test_rag_encrypted_embeddings.py), [`tests/test_rotation_rewrap.py`](gh:tests/test_rotation_rewrap.py): tests that pin the model
- Decisions: [ADR-0004](/adr/0004-per-family-envelope-encryption), [ADR-0007](/adr/0007-aes-gcm-with-context-binding), [ADR-0008](/adr/0008-one-audited-plaintext-boundary), [ADR-0025](/adr/0025-envelope-v2-and-encrypted-vectors), [ADR-0032](/adr/0032-kms-sidecar), [ADR-0059](/adr/0059-tno-zero-standing-key), [ADR-0060](/adr/0060-tno-metadata-and-connector-limits)
