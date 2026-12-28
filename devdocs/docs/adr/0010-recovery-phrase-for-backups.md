---
title: "ADR-0010: Each family has a recovery phrase that can restore its backups"
sidebar_label: "0010: Recovery phrase"
sidebar_position: 10
sidebar_custom_props:
  area: "Encryption and privacy"
description: "Why each family has a recovery phrase that restores its encrypted backups on any server, and what it can and cannot do."
---

# ADR-0010: Each family has a recovery phrase that can restore its backups

- **Status:** Accepted (the key derivation, the wrap under a master key and the check on the server superseded by [ADR-0089](/adr/0089-members-devices-hold-every-key))
- **Date:** 2026-06-29
- **Deciders:** Project maintainers

## Context

With envelope encryption ([ADR-0004](/adr/0004-per-family-envelope-encryption)), a family's
data key is wrapped by the deployment's master key. That creates two problems the first
commit's `app/security/recovery.py` names directly: backups become fragile ("lose the master
key → data is unrecoverable"), and an encrypted backup can only be restored where the same
master key exists. A self-hoster moving to a new server, or recovering from a lost disk, would
need the old master key as well as the backup.

The design principles also asked that an everyday user never meet cryptography to get started
([ADR-0012](/adr/0012-progressive-disclosure-one-core)). Whatever closed this gap had to look to
them like "save this phrase", not like key management.

## Options considered

### Back up the master key with the data

Simple, but a backup file then carries everything needed to decrypt it, and every family on the
server shares that one secret.

### Wrap the key under the user's password

Familiar, but a forgotten password would then lose data, a password reset would have to
re-key, and passwords are low-entropy secrets that are usually reused.

### A second wrap under a high-entropy phrase the user keeps (chosen)

Keep the master-key wrap for normal operation, and wrap the **same** DEK a second time under a
key derived from a random phrase shown to the user once. A backup carries that second wrap,
so the phrase restores it on any server.

## Decision

At family creation we generate a **recovery phrase** and store a second wrapping of the
family's DEK under a key derived from it:

- **The phrase** is a BIP39 English mnemonic. It started at 15 words (160 bits of entropy) and
  became **24 words (256 bits)** on 2026-07-07, so that it matches the 256-bit keys elsewhere in
  the hierarchy. The checksum catches transcription errors. Input is normalised to lowercase
  words separated by single spaces.
- **The wrapping key** is derived with **Argon2id** (time cost 3, 64 MiB memory, parallelism 4,
  32-byte output) and a random 16-byte salt.
- **The wrap** is AES-256-GCM with the AAD `recovery:family:<family_id>`, stored as
  `version || nonce || ciphertext` in `family_keys.recovery_wrapped_dek`, with the salt beside
  it. The version byte selects the Argon2id profile, so the cost can rise later without
  re-wrapping old data. The legacy unversioned framing still reads.
- **The phrase itself is never stored.** It is returned once and the client shows it to the
  owner. The server keeps only the salt and the wrapped DEK.

What the phrase can do:

- **Restore an encrypted backup on any instance.** The backup carries the recovery-wrapped DEK
  and ciphertext. Restore derives the key from the phrase, unwraps the DEK and re-wraps it under
  the new instance's master key (`rewrap_from_recovery`, audited as `key_rewrap_recovery`). An
  operator runs the restore; hosted users cannot upload a backup themselves.
- **Reset the owner's password as a last resort** (`POST /auth/recover-account`, added
  2026-07-11), when the owner has lost both their password and access to their email. The
  phrase must match a family the account owns, the account must be the phrase's recorded holder,
  and the phrase must not have been shown to anyone else. The reset leaves the DEK and data
  untouched, signs out every session, revokes the account's personal access tokens and
  passkeys, emails the owner a notice, and issues no session: the owner signs in again with
  the new password and any authenticator-app factor still enrolled.

What it cannot do: sign anyone in by itself, reset a non-owner's password, or be recovered by
the operator or support if it is lost.

## Consequences

- **Backups are portable.** An encrypted backup restores onto a fresh server with a different
  master key ([ADR-0022](/adr/0022-zip-backup-format-v2)). Without the phrase the backup is
  inert.
- **Losing both secrets loses the data.** If the master key is lost and nobody has the phrase,
  nothing can decrypt the family. A forgotten password alone loses nothing, because email reset
  does not touch keys.
- **The phrase is as sensitive as the data.** Anyone holding the phrase and a backup file can
  decrypt that backup. Guesses are expensive (Argon2id) and the recovery endpoint is rate
  limited with uniform errors.
- **Reissuing has limits.** An owner or admin can reissue the phrase after re-authenticating;
  the old phrase stops unwrapping the live key. Older backups still carry the old wrap, so the
  old phrase still opens them. Responding to a leaked phrase therefore means rotating the
  family's DEK (`dossiermd rotate-dek`), which also issues a new phrase, and treating old backups
  as exposed.
- **A phrase shown to someone else stops resetting the owner's password.** When an admin
  reissues it, or a move-out returned it to another login, `recovery_phrase_disclosed` is set and
  account recovery refuses that phrase until the owner reissues one. Backup restore still accepts
  it.
- **Users must keep it.** The clients ask the user to save the phrase and can check it with
  `POST /units/{family_id}/recovery-phrase/verify`. Many users will not keep it, and for them a
  lost master key is permanent.
- **Revisit if** an optional outer passphrase on archives, or a stronger Argon2id profile,
  becomes the default. Both fit the existing version byte.

## Where it lives

- [`app/security/recovery.py`](gh:app/security/recovery.py): the phrase, and its wrap
  prepared before any lock is taken
- [`app/security/boundary.py`](gh:app/security/boundary.py): `reissue_recovery_phrase`
- [`app/models/family_key.py`](gh:app/models/family_key.py): `recovery_salt`,
  `recovery_wrapped_dek`, `recovery_holder_user_id` and `recovery_phrase_disclosed`
- [`app/api/auth.py`](gh:app/api/auth.py): `recover_account`
- [`app/backup/archive.py`](gh:app/backup/archive.py): backups carry the recovery-wrapped DEK
- [`tests/test_recovery.py`](gh:tests/test_recovery.py): round trip, wrong phrase, family
  binding and the 24-word length
