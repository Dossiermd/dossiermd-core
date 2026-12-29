# Security architecture

## Reporting a vulnerability

Please report suspected vulnerabilities privately through
[GitHub's private vulnerability reporting](https://github.com/Dossiermd/dossiermd-core/security/advisories/new),
not in a public issue. What to include and what happens next:
`devdocs/docs/how-to/security/report-a-vulnerability.md`.

## Key hierarchy (envelope encryption)

```
Password (never leaves the device)              Recovery phrase (shown once, user-held)
    │  opens the login's own key pair               │  derives (Argon2id) + seals
    ▼                                               │
family_member_keys (one sealed copy per member)     │
    │  opens                                        │
    ▼                                               ▼
the family's keys: DK_Standard, DK_Private <── family_keys.recovery_wrapped_dek
    │  HKDF per row and column, then AES-256-GCM
    ▼
Tier 1 / Tier 2 fields         (medical_records.*_ciphertext, record_chunks.chunk_ciphertext)
```

A family's keys are made on a member's device and are held by its members. The server stores them
only in sealed form: one copy per member, one copy under the family's **recovery phrase** and,
unless the family turned it off, the 72-hour recovery escrow. **The server's master key never
wraps a family key.** It protects the server's own secrets (see below).

The phrase is not stored. A phrase made at sign-up is made on the device from a 64-word list and
carries 144 bits; a reissued one is a 24-word BIP39 mnemonic with 256 bits
(`app/security/recovery.py`), which the server makes and shows once. The recovery copy is what
makes account recovery and a portable backup and restore possible without the original server. See
`devdocs/docs/how-to/self-hosting/back-up-and-restore.md`.

- Keys that a request brings are opened only inside the **crypto boundary**
  (`app/security/boundary.py`) into a short-lived `FamilyCipher`, then dropped.
- GCM **additional authenticated data** binds ciphertext to its context: field
  encryption binds ciphertext to its table, row and column, `record:<id>|title_ciphertext` (one builder,
  `app/security/field_aad.py`; ADR-0067). A blob moved to another family, another row or
  another column of the same row fails to decrypt.
- **Stored exports are ciphertext too.** A finished archive or backup waiting for download,
  and an uploaded archive waiting to be imported (`export_jobs`), are sealed with a one-use
  key that is wrapped under the family's keys and bound to the family and the job, and opened through the
  boundary only for the download or the import. Erasing a family destroys the key they need;
  changing a family's keys retires them (refused at once; removed by the export prune that
  runs after the change commits). They are sealed in 1 MiB frames
  (`app/security/artifact_stream.py`) and nothing is released before the whole file is verified. See `devdocs/docs/how-to/self-hosting/back-up-and-restore.md`.

## Zero-Standing-Key Custody

No family has a standing decryption key in PostgreSQL or the KMS. There is no other custody mode
(ADR-0089):

- **Zero standing family DEKs:** no column holds a family key under the server's master key. The
  KMS refuses to wrap or unwrap in the `family:` namespace (403 `tno_enforce_forbids_family_dek`)
  and raises a critical alert each time it is asked, because no code asks. The KMS serves the
  other namespaces (`totp:` 2FA secrets, `inbound_address:` Email-in tokens, `integration_cred:`
  connector credentials, the secops sensor probe): they are not family keys, and sign-in, mail
  receipt and wearable sync need them.
  Worker ticket keys (`GET /worker-epochs`) are served to the worker's own KMS token only; the
  api (and the single shared token of an install without `DM_KMS_WORKER_TOKEN`) gets the public
  half (`/worker-epochs/public`). An install with one shared token therefore cannot run
  background work on a family's encrypted data.
- **Zero-knowledge authentication (`OPAQUE-P256-SHA256` + Argon2id):** Password registration,
  login, credential replacement, and step-up follow the structure of RFC 9807
  `OPAQUE-P256-SHA256` with client-side Argon2id (`m = 19,456 KiB, t = 2, p = 1`,
  `app/security/opaque.py`; NFKC-normalized passwords) and an optional 31-character Client
  Secret Key (`DM3-...`). Plaintext passwords never leave the client for zero-knowledge accounts.
  **Not a conformance claim:** the OPRF `Finalize` step deliberately uses the label
  `Finalize-OPRFV1-\x00-P256-SHA256` where RFC 9497 uses the literal `Finalize`
  (tracked as an issue). The protocol is therefore not byte-interoperable
  with other RFC 9807/9497 implementations and has not been verified against the RFCs' published
  test vectors; it is pinned by our own cross-platform vectors
  (`tests/fixtures/tno_crypto_vectors_v1.json`).
  The KMS evaluates the per-user OPRF (`/oprf/evaluate`) under its own rate-limit bucket without
  a variable-time fallback. Credential replacement and strict-mode toggles require proof of the
  current credential and bump `User.token_version`.
- **Hybrid post-quantum wrapping (`X-Wing` = `ML-KEM-768 + X25519`):** Per-user keypairs,
  per-member family key wraps (`family_member_keys`, signed by the member who shared the key;
  clients check the signature against the signer public key the server returns with the wrap
  (`signer_pub_user_sign`), so this catches a corrupted or mismatched wrap but is not an
  independent check of who the signer is — a server that controls the response can supply
  both key and signature. Clients also require the signer to be a listed member of the
  family, but that list comes from the same server answer, so a malicious server can present
  a wrap signed by any member key it lists, including one it added. Restricting which signers a
  client accepts, with a trust source the server cannot rewrite, is planned and tracked as an
  issue),
  one-way background ingest (`Envelope v3` `vault_batches` sealed to `Pub_Vault` /
  `Pub_Vault_Private` with zero read keys), and per-request `X-Vault-Grant` envelopes all use
  `X-Wing`. Clients CAN pin the issuer and recovery public keys (`shared/tno-pins.json`), but
  that file ships with every pin `null`: until the owner fills it in, a client trusts the keys
  it first sees and asks for confirmation when one changes (trust on first use). A first
  connection to a server that already presents an attacker's keys is not detected. Expired
  epochs are rejected.
- **A linked person's name crosses families once, sealed (ADR-0090):** offering or confirming a
  person link seals that one name to the other family's public vault key, with associated data
  that names the link and the column (`app/services/link_names.py`). The server can't open it
  afterwards without the reading family's keys. The other family's owners and admins see who is
  offered; its other members see the name once the link is confirmed. Offers are limited per
  family, and no route lists another family's people to choose from. The combined tree sends
  other families' sealed names as null.
- **Minimal-scope `X-Vault-Grant`:** Default interactive requests carry `DK_Standard` (`0x01`)
  only, bound to `kid || ts || SHA256(Bearer) || method || path` and checked against
  `FamilyKey.key_epoch`. `DK_Private` (`0x02`) and one-way ingest seeds are sent only on demand
  when the server responds with a typed `HTTP 428` retry code. Background phone uploads use the
  write-only ingest path with no key bundle attached, except rows that replace a stored one
  (below) and the first full year after a sign-in, whose `keep_stored` needs the keys to tell what is stored.
  A keyless write can only add: without a usable
  grant for that family an `overwrite` never deletes or replaces a stored reading. A reading
  already stored at the same person, metric, instant (for a day's running total, day) and writer is
  skipped (a changed value waits for a keyed sync); a custom series, whose name cannot be matched without keys, is refused with
  428 `vault_locked`, so a phone that holds the keys sends those rows and its day totals
  apart, with a grant, and one that does not keeps them until it does. Connector pulls follow the same rule: a keyless pull never replaces a stored
  reading. It treats a sample the connector has already recorded as unchanged, because without
  keys a provider's correction cannot be told from a repeat (`_persist_blind_tno_samples` in
  `app/services/connector_ingest.py`). A correction that only a background, keyless pull sees is
  therefore not applied until a pull carrying a member's key sees it; if no keyed pull covers that
  day again, it is never applied. That includes a night's figure, such as heart rate variability,
  that the provider reported before the night was over. For the same reason every pull for such a family leaves out a
  day's steps and calories until that day is over everywhere, at 16:00 UTC the next day. A keyless
  pull still sees the incoming readings in plain text
  while it encrypts them.
- **Graduation links (`Invitation.graduation_key`, `vault_batches.graduation_wrap`):** a link that
  hands a person their record carries `DK_Standard`, never `DK_Private` or an ingest seed. It also
  carries the seed of its own X-Wing key, made for that link. While the link is pending, a one-way
  batch written for that person is sealed to the link's key as well, so entries stored after the
  link was made move with the record. The public key is stored with a server MAC under a slot
  number no family key uses, and a key that fails it is not used (the entry is still stored). Only
  standard batches of that one person get the copy: never private, outsider or person-less ones.
  The copy wraps the batch's KEM secret with the family, slot and batch id as AAD, and opening it
  still checks the batch's `commit_tag`. Folding the batch deletes the copy. A family backup leaves
  it out; a whole-database installation backup holds it, as it holds every row. A cancelled,
  replaced, expired or accepted link gets no more, and `revoke-active-tno-window` ends pending
  links. Limit: whoever holds a pending link and also obtains the database rows, or a dump of
  them, can open everything `DK_Standard` opens for the whole family, and that person's later
  entries too.
- **A device that holds no `DK_Private`** says so with a flag inside the sealed grant. Lists then
  leave private entries out and the answer carries `X-Vault-Private-Omitted: 1`, while an export is
  refused rather than written with entries missing. The flag only narrows what an answer holds.
- **Key commitments (`family_keys.kc_std` / `kc_priv`):** each is
  HMAC-SHA256 under HKDF-SHA256(key, `dm-kc-v1|std` / `dm-kc-v1|priv`) over the family id and
  the epoch (`app/security/key_commitment.py`; vectors `tests/fixtures/key_commitments_v1.json`).
  The server checks every key bundle against them in one place (`ensure_vault_bundle_checked` in
  `app/security/grant_context.py`): `get_current_user` checks the `X-Vault-Grant` bundle right
  after sign-in, and `open_family_cipher` checks any bundle not yet checked, including ones the
  server installed itself (worker tickets, access tokens, restore).
  `resolve_vault_bundle_for_family` refuses a grant bundle that was not checked. It hands out a
  bundle the server installed itself before that bundle is checked, and a few readers use it
  directly without opening a cipher (export jobs, the search index, break-glass, unit
  metadata, outward sharing); such a bundle came from the server's own unwrap, not from a client.
  A key that fails its commitment answers 403 `vault_keys_unrecognised`; the refusal holds for
  the rest of the request. It raises the `vault.key_commitment_mismatch` security signal (rule
  `platform.key_integrity`) only from a cipher open, and only when the keys came from the server
  itself (a worker ticket, API key, MCP token or release) or from a signed-in member of that
  family, named in the signal. The sign-in check runs before any membership check, so it raises
  none. Nobody else (a public-link holder, a member naming another family) can raise the alert
  against a family; the request is still refused. On a request with no signed-in user (a public
  capability route) the sign-in check never runs, so an `X-Vault-Grant` is never used unchecked:
  a cipher open checks it (wrong keys answer 403 `vault_keys_unrecognised`, right keys are used),
  and where a handler only peeks for keys an unchecked grant reads as absent (`vault_locked`). A wrong epoch stays 428 `vault_key_epoch_mismatch`.
  **The commitments are stored when the keys are made, and nothing records them later.** A
  device that makes a family's keys at sign-up computes both commitments and sends them as
  `kc_std` / `kc_priv` in `POST /auth/opaque/register/finish`; sign-up refuses a request without
  both (422) and stores them with the family's keys (`provision_tno_family_key`). The device
  already chooses the family's keys, so this adds no trust. Where the server holds the keys it
  computes them itself: when it builds a family's keys, at rotation (for the new epoch), at
  restore and for a demo family. Clients compute them with the twins web `lib/keyCommitment.ts`
  ↔ Android `security/KeyCommitment.kt` ↔ iOS `Security/KeyCommitment.swift`. **A family whose
  commitments are missing may read but never write:** a write answers 409
  `vault_keys_not_recorded` and a keyed read does not fold pending batches. That state should not
  occur; it exists so that no data can ever be stored under keys the family never committed to.
  The server cannot check the commitments a device sends at sign-up against the keys (it never
  sees the keys; sign-up only requires the canonical unpadded base64url of 32 bytes), so a client
  that sends wrong ones locks its own new family: every keyed request answers 403
  `vault_keys_unrecognised`. Only the client's own family is affected. No operator command repairs
  either state yet.
  The vault seeds are not compared with the public vault
  keys: a wrong seed reads and writes nothing, and the comparison would let a database edit of
  `pub_vault` lock honest readers out. The demo family's server-derived bundle is not checked. A
  backup carries the commitments, and restore refuses one whose commitments do not match the keys
  its recovery phrase opens.
  **The gap that remains:** a database writer can replace the commitments together
  with the wraps. Rollback protection is the clients' job (they keep the highest epoch seen);
  client checking of the commitments is tracked as an issue.
- **Claiming a restored family.** A family restored from an encrypted backup has no logins. The
  operator's `claim-link` issues a one-time, 24-hour link (only its digest is stored); a signed-in
  person who also knows the family's recovery phrase can use it to become owner. The browser opens
  the family's keys with the phrase and writes the claimant's own wrap; the server checks a
  possession proof bound to its own challenge and the claimant's keys, and the wrap's signature.
  Neither the phrase nor the password reaches the server. The claim needs the same
  re-authentication as erasing a family, because it erases the claimant's current family in the
  same transaction, and it is refused for a family anyone has a login on.
- **Giving a family without an owner an owner.** A `super_admin` with a fresh passkey step-up, or
  the operator CLI `assign-owner`, can make an existing member the owner
  (`app/services/family_owner.py`). It is refused while the family has any owner, a deactivated one
  included, and for a member without a usable key wrap, so ownership never
  opens records the member could not open before. The operator gains no membership or key. It is
  audited, ends the member's sessions and is mailed to the family's logins.
- **Stale-epoch fence:** a write lease on a family records the epoch it opened at in
  `session.info`. A `before_commit` hook on every `Session` (`app/security/boundary.py`, skipped
  inside a savepoint) re-reads `family_keys.key_epoch` (`FOR SHARE` on PostgreSQL, so a rotation's
  uncommitted epoch change blocks the commit until it settles) and refuses the commit with 428
  `vault_key_epoch_mismatch` when the family has moved on, so no data is written under keys a
  rotation has retired. Checking at commit also catches Core `update()` writes. On SQLite
  (tests, single-user installs) there is no `FOR SHARE`; the single writer lock serialises the
  two. Proven on PostgreSQL by `tests/test_key_epoch_fence_pg.py`.
- **Owner-bound 72-hour recovery (`recovery-hsm` v4, default ON; opt-in Strict Mode):** Where the
  service runs, Tier-1 keys (`DK_Standard` + `Priv_Vault`) are escrowed by default to the
  isolated `recovery-hsm` service; `DK_Private`, `Priv_Vault_Private`, and `VK_Journal` are
  never escrowed. The client seals the owner's `user_id`, notification-email hash, and minimum
  delay inside the authenticated blob; `recovery-hsm` enforces the clock on its own persistent
  store, sends its own warning emails and checks its own cancel links (a random 256-bit token,
  stored hashed, posted to its `/public/` endpoints) independently of the API. Enabling
  **Strict Mode** deletes the recovery escrow and clears `recovery_wrapped_dek`.
  What that default costs and what the service guarantees:
  - **The escrow is a standing key for Tier-1 data.** Whoever holds `DM_RECOVERY_HSM_SEED` and
    a family's escrow blob can open `DK_Standard` without waiting. The delay and the warning
    protect against a compromised API or database, not against the recovery service's operator.
  - **No hold without a warning.** In production/staging, and on any stack whose seed and token
    are not the published development pair, the service sends the first warning
    BEFORE it writes a recovery or break-glass hold and answers 503
    `recovery_warning_undeliverable` when it cannot, so no hold exists that the owner was never
    told about and an unannounced request never supersedes an announced one. A failed day-1 or
    day-2 warning is retried on the next tick instead of being marked sent.
  - **A veto is final for the sealed grant.** After an owner vetoes an emergency-access
    request, the service refuses to time the same sealed Share B again (409
    `breakglass_grant_vetoed`); the owner must switch emergency access off and on, which seals
    a new one.
  - **Public endpoints.** Only `/public/holds/cancel` and `/public/breakglass/veto` are
    unauthenticated, and only that prefix is routed from the web origin
    (`/recovery-hsm/public/*`). Their limiter counts FAILED attempts only, so a shared proxy
    address cannot lock a valid link out. A valid link answers what it could still do:
    `cancelled`/`vetoed`, `already_released` when the keys had already gone out, or `superseded`
    when a newer request replaced the one it was for.
  - **Secrets.** The published development seed is refused in production/staging and beside any
    real token; Compose blanks the seed on the api and worker and gives them no fallback token,
    so the feature stays off until the operator sets `DM_RECOVERY_HSM_TOKEN`,
    `DM_RECOVERY_HSM_SEED` and SMTP.
- **Client-only diary prose (`0x04`, `VK_Journal`):** Claimed personal diary text is sealed on
  the client under `VK_Journal` with user- and date-bound AAD (`0x04`). The AAD stops a sealed
  text being moved to another author or day; it does not stop the server replaying an OLDER
  sealed text for the same author and day, which the client cannot detect. The family and the entry
  id are not in the AAD, because an import or a move changes both. The family and person whose
  journal it was written in stand inside the seal instead, before the words, where the server can
  neither read nor change them. The server rejects
  plaintext diary text and never receives `VK_Journal`; 72-hour recovery
  does not restore sealed diary prose. In a portable archive the server includes the sealed text
  only. The author's app opens it after the download and writes the words into the file on the
  device, and it makes a passphrase-protected archive there too. For an import the app opens a
  protected archive itself and takes the words out again before the upload, so neither the words
  nor the passphrase reaches the server. An app can only do that for the ZIP as DossierMD wrote
  it, so an app refuses an archive that another tool packed again.
  A file sent straight to the API is not changed. The archive's offline viewer still comes from the server: a
  compromised server could send a viewer that leaks what the opened file holds.
  **A journal shared with the family** is the author's own exception. Ordinary saves stay sealed. After
  the author confirms on a device, that device sends the words once more, readable, through one
  author-only route, and they are stored under the family's private-slot key, so the server sees
  them during those requests and an encrypted backup made meanwhile holds them. The device never does this because
  the server says a journal is shared: it needs the author's own confirmation, kept on the device
  and dropped when the journal is private again or the session ends. A device that confirmed once and
  has not yet seen that another device made the journal private can still be told by a compromised
  server that it is shared. A login has one journal key for all its families, so a compromised
  server could also give that device the author's sealed texts from another journal. The device
  sends only words whose seal names the family and person of the journal it shares. An entry from an
  import or a move, or from an older version of the app, stays sealed until its author changes the
  words, and the card says so when the journal is shared. A change of the mood alone sends the old seal back as it was. The
  place in the seal is the one the server named when the words were written. So this does not help
  against a server that lied at that moment about the family, the person or whether they have a login, or that replays an older text of the
  same journal and day. Making the journal private closes it at once, and the author's device then seals the
  words again, when it has the key; that can't take back what was read or backed up.
- **Honest compromise boundaries:**
  - *Database / S3 / backup theft:* A dump holds no conventional password hash and no
    KMS-wrapped family DEK. It does hold each login's OPAQUE record and
    wrapped vault keys: anyone who also has the key service's per-user OPRF key can test
    password guesses against them offline (each guess costs the client's Argon2id work). With the default recovery escrow it does hold
    the escrow blob, which the recovery service's seed opens. Much metadata is still plaintext
    (dates, record types, units, counts, sizes, relationships between rows), and some of it is
    clinically telling on its own: a person's `family_members.relationship_label`, `sex`,
    `birth_date`, `deceased_on` and `blood_type`; a reading's `measurements.metric_type` and
    `source_app` (which device or app recorded it, and so often which condition is being
    monitored); a dose's `DoseLog.kind` (insulin, medication); and the thresholds of a
    personal reference range (`metric_ranges` low/high/target); and the names a family gives
    its own quick-add foods, supplements and medications (`food_catalog_items.name`,
    `supplement_catalog_items.name`). Login display names
    (`users.display_name`), family names (`families.name`) and invitation addresses
    (`invitations.email`) are plaintext too. Each reading a login writes also records that
    login (`measurements.written_by_user_id`), stamped by the server from the
    signed-in login so that a keyless re-upload is matched only against readings the same login
    wrote. It is empty for readings written by workers and connectors, for copies mirrored from
    another family and for readings stored before that migration; it is left out of family
    backups, and it is cleared when that login is erased. Recovery-hold bookkeeping is plaintext
    as well: the recovery service's id for a pending escrow reset
    (`password_reset_holds.hsm_hold_id`) and the hold ends the API still owes
    that service (`users.pending_hsm_cancels`: hold id, `cancel` or
    `complete`, a reason chosen by the server, attempt count and next attempt time). Neither
    holds a key, token or share.
  - *API or worker RCE vs. dormant vaults & claimed diaries:* The KMS will not unwrap a
    family's key, so the API cannot fetch it on demand. Tier-1/2 content of a family
    is readable only while some key for it is in reach: a member's live request, a personal
    access token or AI-assistant connector token (each carries its own wrapped `DK_Standard`,
    opened when the token is used), a queued worker ticket (valid up to 30 minutes after the
    request that sealed it), or the recovery / break-glass escrow below. Tier-0 metadata is
    readable at any time. Two further exposures need no member key: (1) a connected cloud
    connector's OAuth tokens are stored KMS-wrapped, so the server can pull FRESH vendor data
    (new readings, workouts, sleep) from Oura, Polar, Withings and the rest at any time, without
    any member being present; and (2) connector readings stored before the dedup ledger stopped recording values
    carry a row id derived from an HMAC of their value under the connector's dedup key, which
    sits in those same server-unwrappable credentials, so whoever runs the API can still recover
    those older values by dictionary search over the small value range (the ledger's value tags
    were scrubbed; nothing value-derived is written since, and packed history
    loses the old ids when it is compacted; tracked as an issue). `0x04` claimed diary prose stays unreadable to the API,
    except the words of a journal its author shared with the family. A family with the default escrow is protected here by the
    recovery service's delay and warning, not by the absence of a key.
  - *API RCE vs. active sessions:* Requests arriving during a live API compromise carry
    ephemeral `X-Vault-Grant` keys (`DK_Standard`, plus `DK_Private` when requested) into API
    RAM for the duration of those requests. Reducing active-session exposure further (separate
    decrypt service, fixed-origin web bundle, per-branch keys) is tracked as future work.
  - *Hardware attestation & egress:* AMD SEV-SNP attestation is **not** shipped (it waits for a
    dedicated decrypt service); `app/security/egress_guard.py` (`DM_EGRESS_ALLOWLIST_MODE`
    `off`, `log` or `enforce`) is an in-process check that code in the same process can bypass,
    so outbound restrictions must be enforced at the network layer.
  - *Row-level security:* defence in depth only, and not in force in any shipped stack.
    The schema enables (never forces) a policy on the high-volume tenant tables listed in
    `TENANT_RLS_TABLES` (`app/security/rls.py`); the other `family_id` tables have no policy.
    It hides a row from a NON-owner database role unless its `family_id` is in the
    transaction's `app.allowed_family_ids`; with no list that role reads no row of those
    tables, and no setting turns the policy off. The table owner is never restricted, on purpose: it runs migrations and the
    regional backup's `pg_dump`, which fails outright on a forced policy. The api and worker
    connect as that owner everywhere today, so the policy restricts nobody
    until the restricted `dossiermd_runtime` role is deployed, and the application has not been
    verified under that role (worker scans across families and the grantee side of emergency
    access set no family list). A role that can run SQL of its own can also set the list itself:
    this guards against a query that forgot its family filter, not against injected SQL or
    in-process RCE. A PostgreSQL 16 test proves it.

## Device-sealed outward sharing

A recipient of a doctor report link, a document link, a scheduled report or a released
emergency copy has no account and carries no member's `X-Vault-Grant`, so the server cannot build that content when the recipient opens it. Instead a member's device
seals a copy while the member is present, and the server stores and serves ciphertext only
(ADR-0061). There is no other kind of link.

- **How a copy is made.** The device calls a `prepare` route (`app/api/outward.py`) carrying its
  grant. The server runs the same checks as every share (role, feature policy, the report review,
  Tier-2 rules, the document's scan state, the recent-auth `sharing` proof), assembles the report
  with the one builder (`assemble_report`, `include_tier2 = False` except for a private emergency
  grant), records every source it used in a Tier-0 manifest (`outward_sources`), reserves a blob
  with a 10-minute lease and returns the report to the device. The device seals it and `PUT`s the
  envelope; `activate` then mints the link's token, returned once and stored hashed. For a
  document the device downloads the file through the scan-gated route and seals its bytes. A
  prepare request whose grant carries `DK_Private` is refused (400 `grant_scope_too_wide`) except
  for a private emergency snapshot, which needs it.
- **What the server holds.** The envelope (`DMOS` v1: AES-256-GCM, the content key from
  HKDF-SHA256 over the link key and/or password root, with the purpose, key-mix flags and blob id
  in the `info` and the 40-byte header as AAD; `app/security/outward_seal.py`), its size and
  SHA-256, the Tier-0 manifest, the "as of" time, and for a password-protected copy the Argon2id
  salt and `SHA-256(auth)`. It also records, in plain text, the login that built the copy
  (`outward_blobs.built_by_user_id`), the person it is about (`subject_member_id`), the link,
  schedule run or grant it belongs to (`owner_id`), and whether it is a private emergency
  snapshot (`include_private`). It checks only the header on upload (magic, version, purpose,
  flags, blob id) and never opens an envelope.
- **What the server never holds.** The link key and the password. The link key is 32 random
  bytes carried in the URL fragment (`#token=…&k=…`), which browsers do not send; the activate
  route takes no email fields, so DossierMD never mails such a link
  and its key never passes through our mail service. The recipient's browser runs Argon2id
  (`m = 19,456 KiB, t = 2, p = 1`) on the password, derives `pw_root` (part of the content key)
  and `auth`, and sends only `auth` in `x-share-auth`; the server compares `SHA-256(auth)` with
  the stored verifier in constant time, and a missing, malformed or wrong proof counts against the
  link's existing password budget (12 a minute) and gets the same refusal as a wrong password.
  Sealed passwords are 12 characters from a 31-symbol alphabet (about 59 bits), generated on the
  device.
- **Scheduled reports.** The device generates the schedule's password, shows it once and sends
  the server only the Argon2id salt, the verifier and `pw_root` sealed under `DK_Standard`
  (`wrapped_schedule_key`), so any member device that may mint a report link can prepare runs
  without knowing the password. Each run is sealed with its own salt and blob id. A schedule keeps
  at most one prepared run; a device prepares what `GET /families/{id}/outward/pending` lists
  (web: tab visibility with an unlocked vault; Android: foreground and its periodic reminder
  worker; iOS: foreground only). The worker sends a
  run only if it is uploaded, activated, built within one cadence plus three days of its slot, and
  every manifest source is still eligible. **It never mails an unprepared run:** with none it
  records `not_prepared`, emails the schedule's creator and the family's owners and admins (no
  person, report or recipient named), retries each tick for 72 hours, then skips the occurrence
  (`skipped_not_prepared`). The recipient's email names neither the person nor the report.
  Changing the family's keys makes its schedules inactive with `reseal_required`: they send
  nothing until someone sets a new password from a device.
- **Emergency access.** The grant no longer carries family keys. The owner's device generates
  two 32-byte shares per key epoch; `K_emergency` is HKDF over both and seals only the emergency
  snapshot. Share A is wrapped to the contact family's vault key, Share B (inside the bound
  `DMBG` v5 frame) to the recovery service, and `K_emergency` under `DK_Standard` (or `DK_Private`
  for a private grant) so the owner's other devices can refresh the snapshot. On release
  (`_release_sealed`, `app/services/breakglass.py`) the server obtains Share B from the recovery
  service, rewraps it to the contact family's vault key and never unwraps Share A, so **it never
  holds both shares and cannot derive `K_emergency`**. The snapshot is **moved, not copied**: the
  blob becomes `released`, a token link is minted for it, and the grant's epoch is closed, so
  further uploads for that epoch answer 409 `emergency_rekey_required` until the owner's device
  sets a new epoch. The contact's device unwraps both shares, derives `K_emergency` and opens the
  page with it in the fragment. A grant with no keys yet releases with no shares and no snapshot,
  and the contact is told there is nothing to show. Snapshots are prepared by an owner or admin's
  device, and a private grant's only by its creator's device. A grant's keys, standard or private,
  are set only by its creator's device (403 `private_keys_creator_only` for anyone else), and a
  grant waiting for new keys is listed as pending only to its creator. Share B is bound to the
  creator's login and email address, so when the creator's address changes every sealed grant
  they created is marked as needing new keys (`mark_creator_grants_for_rekey`), and a request
  against such a grant, or against one whose creator's login is gone, is refused before it is
  recorded with the same 404 as an unavailable grant (`create_request`). The creator's device
  makes new keys on its next pass; a grant whose creator is gone is never rekeyed and must be
  switched off and created again. A device sets keys only after checking the recovery service's public key
  against its pin, so without a recovery service no grant can be armed.
- **Emergency keys follow an approval.** A device makes keys only against
  grant settings a person approved. When a person saves a grant, the device checks that the
  grant the server returned has the person, connection, delay and private flag they submitted,
  and that the contact key's family is the connection's other family; it then seals an approval
  record (those settings plus the SHA-256 of the contact's vault key) under the same family key
  that wraps `K_emergency` (AAD `dm-outward-eapproval-v1|{family_id}|{grant_id}`), with a
  sequence number one above any it has seen for the grant. The server
  stores it as `break_glass_grants.sealed_approval` (at most 1,024 bytes, required with every key
  epoch), returns it to the owner family only, never opens it, and drops it with the other key
  material when the grant is switched off; grants are not in backups. On the automatic
  `rekey_required` pass a device makes keys only if the approval opens and matches the grant and
  the fetched contact key; otherwise the grant waits for a person's review. Each family's
  **safety code** (six groups of five digits from SHA-256 over
  `dm-vault-safety-v1|{family_id}|` and its vault public key) is shown on its own emergency
  settings, and the contact's on the grant form and rows, so two families can compare them out
  of band.
- **Retirement.** Revoke, expiry, the 10-minute lease, schedule edits or pauses, switching a grant
  off, person erasure and family erasure retire the blob (database bytes cleared at once,
  offloaded bytes deleted by the `sweep_outward` cron, retried). When a source turns private or
  is deleted, `retire_source_egress` and the delete paths call `retire_sealed_for_sources`, and
  every copy whose manifest names it is retired; an edit or delete of a reading retires every copy
  that charted that series and was built after the reading. As a backstop, every public read and
  every scheduled send re-runs `sources_eligible` over the manifest (batched by kind, failing
  closed), and for a document re-reads the source file's scan status.
- **Public responses.** The envelope is served as `application/octet-stream`, `attachment`,
  `no-store`, after every live link check. The meta response says only `as_of`, the KDF
  salt and parameters, and whether a link key is needed; a sealed document's meta never carries
  its file name.

Accepted limitations:

- **Plaintext exists on the server during prepare.** The report is assembled in API memory during
  the member's signed-in request, as for any ordinary read. Moving assembly to the device is a
  deferred alternative (ADR-0061).
- **The server cannot malware-scan a sealed document.** A member's device could upload bytes of
  its choosing behind a DossierMD link. Bounds: an authenticated member, size and rate limits
  (30 prepares and 60 uploads per user per hour; 8 MiB for a report envelope, the upload limit
  plus 64 KiB for a document, 1 GiB of live sealed copies per family), the source document's scan
  status checked at prepare and at every view, and the recipient page's file-safety classifier,
  inert preview and download-only fallback.
- **The recipient page is served by the server.** A compromised server could serve a page that
  sends the decrypted copy or the link key elsewhere; a recipient cannot verify the build.
- **Keys in transit through a live request.** `wrapped_schedule_key` and `wrapped_emergency_key`
  are sealed under a family key, which the server holds in memory while a member's grant is in
  flight. An attacker inside the API during such a request could unwrap them, as they could read
  that request's data.
- **The contact family's vault key on first use.** The first save of a grant wraps Share A to
  the key returned by `GET …/break-glass-contacts/{connection_id}/key`. The server checks its own
  authenticity tag and passes through the contact owner's Ed25519 signature, but no route serves
  a trusted signing key, so no device verifies that signature. Comparing safety codes is how two
  families catch a substituted key; it is offered, never forced. A substituted key would let the
  server read Share A later; it would still need Share B from the recovery service.
- **Approval replay to a device that never saw the newer one.** Each approval carries a
  sequence number, and a device refuses an approval older than the highest it
  has sealed or accepted for that grant. A device that never saw the newer approval (a new
  device, or one signed out since) can still be handed an older one, and so follow settings the
  family once approved and has since changed. And like any value sealed under a family key, an
  attacker inside the API during a member's grant-carrying request could seal an approval of its
  own (see "Keys in transit" above).
- **Hub-scoped links are refused.** A condition hub cannot be sealed yet (409
  `sealed_hub_unavailable`), because its manifest would not record every tile's sources.
- **A copy is a snapshot.** It shows the data as of its build time, which the page states; later
  edits that leave every source eligible do not refresh or retire it. A released emergency copy,
  and anything a recipient saved, cannot be taken back.
- **Old open tabs.** A recipient page left open from a build before every link was sealed still
  sends a typed share password to a route that no longer exists. The route answers 404 and stores
  nothing, but reload the page before you enter a password.

## Data tiers

| Tier | Example | At rest | Background agents (RAG/cron) |
|------|---------|---------|------------------------------|
| 0 Operational | record type, dates | plaintext, indexable | may read |
| 1 Medical | conditions, meds, notes, labs, a person's name | encrypted (family DEK) | may read **under audited grant** |
| 2 Private | user-flagged `exclude_from_processing` | encrypted (family DEK) | **never** read / indexed |

## Erasure, retention and restore safeguards

Family, person and login erasure share `app/services/erasure/` and the row-deletion
core in `sweep.py`. **202 means accepted, not finished.** The synchronous family
cut destroys the server's sealed copies of the family's keys (`FamilyKey` and every member's
wrap), revokes memberships and all family capability-token rows, and marks the family pending.
Remaining ciphertext in the live database is unreadable. Active survivors with no
other memberships get a fresh personal family; closure deactivates the closing
login first so it is not re-provisioned. Password/TOTP re-authentication and typed
`DELETE` protect owner family erasure.

A shared-family subject can leave without an owner veto: `stays` is `everything`,
`placeholder`, `placeholder_hereditary` or `nothing`, with an optional copy made
synchronously before the cut. These choices leave different parts of the source
record intentionally retained; person erasure does **not** destroy the shared
family's key. The member list omits a pending person and well-formed requests
addressed by their member id return 404. Aggregate and resource-detail reads are not filtered
for pending people and may expose their source rows until the sweep finishes
(tracked as an issue). Do not claim person erasure makes all
shared-family data unreadable immediately.

Account closure ends access immediately (`is_active=False`, `token_version` bump,
PAT/device revocation), erases solely-used families and applies the subject's
shared-family choices. After child requests finish, it hard-deletes the login,
login-owned records and credentials. Older clients default to
leaving shared data in place; their last-owner closure promotes a remaining
membership, admin before member before viewer, oldest membership within its role.
The locked family classification prevents a re-authentication race; mismatch
returns 409 `membership_changed` and rolls back. Login closure has no public
status endpoint: **"Your account is closed. Deletion finishes within minutes."**
Completion email is best-effort and only attempted with configured email delivery;
console email is skipped, never used to log the closing address.

Workers resume the row sweep and durable outbox after crashes. Stored-file refs
are collected at **sweep time**, in the transaction deleting their rows, so
uploads that finish after acceptance are included. Blob deletion uses the stored
`backend` and `ref`; unavailable backends retry rather than silently succeeding.
Cancelling an external subscription treats only a missing or already-cancelled one as success.
Backoff starts at 1 minute, doubles to a 60-minute cap and stops after 12 failures
(for a request, 12 in a row that deleted nothing);
stale running heartbeats are reclaimed after 10 minutes. A running sweep refreshes its
heartbeat, and a worker whose request was reclaimed can no longer write to it. Stuck requests and side
effects are visible to admins for retry. Operator account erasure requires
`super_admin`, a reason and confirmation; operators receive no family key.

`erasure_requests` is a permanent queue/record of ids, timestamps, choices and row
counts. `target_*` names keep it outside the family sweep and patient archives.
The outbox, off-database mirror, logs and bounded `last_error` contain **no names,
emails or health content**; errors use the exception class plus a fixed message,
at most 200 characters. Audit actor UUIDs can outlive a deleted login until the
audit window expires; the erasure record survives audit pruning.

Backup restore checks the record and mirror **before writing** and
refuses an erased family, without an override. After **any database restore**, run
`python -m app.cli reapply-erasures` before opening traffic. Production startup
refuses unfinished reapply requests; missing or unverifiable history (the
append-only, hash-chained `erasure-ledger-index/` checked by one bounded startup pass
against an installation-local SQL cache) fences serving in every environment until the
worker or `reapply-erasures` replays it. A transient store outage refuses a start without a
durable fence; a re-sync is held to the highest page ever synced (a rolled-back store is
refused, never re-adopted); an emptied or truncated cache (TRUNCATE bumps the revision too)
is never trusted; and an empty store beside existing requests needs an explicit
`erasure-ledger-index --initialize`. Pages are hash-chained but not keyed: an attacker
with write access to both the store and the database could forge a consistent chain
(tracked as an issue). Never restore the current `erasure-ledger`
volume/blob prefix (including `erasure-ledger-index/`) together with Postgres. The mirror
is post-commit and retried: its write window is a known residual, not a guarantee
that an older backup is immediately undecipherable.

**Restore/replay fence.** Both restore formats commit a pending
`restore_replays` generation in the same transaction as the restored rows (ids and fixed
states only; installation state, never in a backup or archive). Until the erasure engine has
replayed the current ledger and verification commits `complete`, every ordinary transaction
refuses: authenticated requests get a JSON 503 `restore_replay_pending` (never 401/403, so no
client ends a session or drops its offline queue), public capability links
the generic 404, readiness 503 before any KMS probe, and the worker refuses to start. On
PostgreSQL the fence is a two-integer advisory lock `(7400, 2)`: ordinary transactions take
it shared on their own working connection (again after every commit); only the exclusive
coordinator (the singleton worker or the offline CLI) waits for it (bounded) and holds it
across its commits on one separate, size-one control connection. Concurrency fencing is PostgreSQL-only; SQLite
restore/replay is refused outside the test suite. Snapshot nuance: under the default
READ COMMITTED the marker read is a SEPARATE statement after the shared lock, so its snapshot
includes any restore that committed before the lock was granted; a single combined statement
would read a snapshot taken before the lock and could miss it while later statements saw the
restored rows. A REPEATABLE READ transaction (backup emission, measurement export) takes ONE
snapshot at its first statement, the try-lock: it may predate a restore that commits just
before the lock is granted, but then every read in that transaction predates it too — rows and
marker commit together, so it sees neither and serves only the pre-restore database. A raw database/PITR restore must run
`python -m app.cli reapply-erasures --restored-database` with ingress closed: a marker
inside the restored database cannot prove that the snapshot itself was replayed.

Family backup restore admits a detached, typed graph through
`app/backup/validation.py` before recovery unwrap or mutation. Its explicit
column/FK policy rejects installation authority (including supplied null login
links), foreign ownership/children, duplicate/destination IDs and unclassified
fields. The shared v1/v2/CLI apply core rechecks erasure and existence under the
family crypto lock, then reconstructs the prepared recovery envelope and applies
inside a savepoint without committing unrelated caller work. IDs/AAD and medical
ciphertext survive recovery under a different KMS master key. New backups omit
integration credentials; legacy bundles are discarded without decryption.
Restored integrations are disabled with newly encrypted empty credentials and
cannot sync until deliberately reconnected. Stored-file paths are normalized to
DB-backed ciphertext, never dereferenced on the destination. The operator reader inventories ZIP/ZIP64 before inflation, checks actual
streamed bytes and bounded JSON, and validates a reviewed schema in a credential-free
container before KDF/unwrap or destination writes. The parser runner's userns/cgroup runtime
primitives provide its separate fixed streaming profile; no in-process fallback
exists. The parent independently validates row fields and blob references, reserves
bounded ciphertext spool capacity, and applies only a complete admitted result.
Backup emission uses the same limits and a refreshed coherent snapshot. Actual
runtime isolation/resource proof and largest-family recovery
remain release gates; host tests alone do not establish them.

`DM_BACKUP_MAX_DAYS=35` bounds every operator backup. The nightly regional backup deletes its
own expired sets; whatever makes any other backup must enforce the same expiry. Old backups
carry pre-erasure keys until then.
`retention.py` runs daily at 04:50 for personal data outside family scopes;
`audit_retention.py` prunes routine/standard/security rows at **90/365/730 days**
by default (`exempt_security=False`). Each class is independent: standard 0 does
not disable routine pruning. Self-hosters can override audit windows; deployments
using defaults prune security logs older than **2 years**. With
`DM_DEPLOYMENT_KIND=hosted`, positive windows are floor-clamped before every bounded
deletion batch; a self-hosted install may set shorter windows. Zero retains indefinitely.
Manual retention changes/pruning remain closed pending verified operator MFA.
The audit writer keeps canonical UUID resources, bounded UUID evidence and fixed
reasons/count templates, never arbitrary patient text. All operator roles receive
generic actor labels and safe context, including for legacy rows.

Android/iOS wipe a vault whose family disappears from a successful live `/me`
membership read, and retry app-export cleanup; an offline device cannot learn of
remote erasure before reconnecting. Copies you downloaded, and emails already
sent, aren't affected. Already-decrypted recipient copies and other families'
independent records are outside automatic erasure. See
`devdocs/docs/how-to/self-hosting/back-up-and-restore.md` for restore operations. Mapper
drift tests guard family/person sweeps, file refs, capability cuts, retention and
backup/archive exclusions.

## The deliberate trade-off

A server **cannot** run RAG or agentic jobs over data it cannot read. True
zero-knowledge encryption and server-side AI over the *same* data are mutually
exclusive. We chose: keep the moment-of-decryption **narrow, per-family, and
audited** rather than make the host blind. Concretely:

- Decryption happens only via `open_family_cipher(...)`, which writes a
  `key_unwrap` audit row (actor, family, reason) every single time.
  `family_cipher_scope` is the same boundary: it opens one, or reuses a cipher the caller
  already opened for the same family, Session and root transaction. Write scopes acquire
  the family advisory transaction lock EXCLUSIVELY before selecting the current key;
  read-only scopes (`for_write=False`) take the same key in SHARED mode and cannot encrypt.
  Readers of one family therefore run together, while a writer, a key change, compaction,
  restore or a family cut still waits for every reader and makes new readers wait. A shared
  lock is never upgraded: a transaction that reads and then writes opens its write scope
  first (an upgrade attempt raises before PostgreSQL could deadlock two readers). Every scope closes its key buffer, and commit, rollback, Session close or
  rollback of the savepoint that created a lease invalidates it even while its Python
  context is still open. Multi-family writers acquire their complete sorted family set
  before any encrypted target row lock or mutation.
- Scanner, parser, embedding, model, vendor and recovery/password KDF preparation run
  outside family crypto locks. Orchestrators commit a coherent family-first read/audit,
  retain bounded preparation data, then reacquire locks and compare source/authority
  revisions before applying. Recovery phrases, salts and derived wrapping keys are prepared
  before locks; reading the current keys and sealing them stay inside them.
  Follow-up scan/parse/export work starts in a fresh Session only after its producer commits.
- Background work runs under **worker principals**, not an ambient "app reads
  everything" capability — see `app/security/principal.py`. The nightly
  measurement compactor (`Principal.worker("measurement-compaction")`)
  is a canonical example: it repacks device
  time-series through a fresh boundary for each group transaction, commits that group's
  `key_unwrap` through an independent audit Session *before* decrypting its
  data (so verification rollbacks can never erase the trail), only ever
  opens families that actually have candidate rows, and writes a
  `measurement_compact` summary row per family per run. No worker holds a family's key, so it
  runs inside a keyed `GET /measurements/daily` (`pack_on_read`), with the keys that request carries and only for a
  login that may write to the family. Its audit rows name the same `measurement-compaction`
  principal; no key leaves the request. Refill alerts work the same way inside a keyed
  `GET /families/{id}/supplements`, under the `supply-alerts` principal. The server keeps the alert
  (which item, low or out, and when), never the date an item is expected to run out. Its chunk rows keep
  the tiering discipline: Tier-0 is identity + time window + count only —
  **never** value aggregates (min/max/avg are PHI even in aggregate); the
  per-reading timestamps move *into* the ciphertext, a strict Tier-0 reduction
  vs per-row storage. Chunk rewrites and a key change are mutually excluded by
  a per-family advisory lock (`app/security/locks.py`) so ciphertext can never
  be committed under a retiring DEK.
- Users keep an escape hatch: Tier-2 `exclude_from_processing` records are never
  decrypted by any agent and never enter the vector store.

If a subset of data needs to be invisible even to the host, encrypt it
client-side as Tier 2 (the storage shape — opaque ciphertext — already supports
this; only the client-side key management remains to be added).

## Limiting what an application compromise yields

The tiers above protect data at rest. Remote code execution in the api is different: the
attacker becomes the api, which must decrypt to serve users. The goal there is that one
compromise yields neither the root key nor every family quickly or quietly
(`devdocs/docs/how-to/self-hosting/run-the-kms-sidecar.md`):

- **The master key is not in the api.** Every Docker Compose install runs
  `DM_KMS_BACKEND=service`: the `kms` component holds the key and the api holds a token that
  lets it ask for unwraps. Parsing runs in a secret-free sandbox child.
- **Family keys are refused and loud, bulk unwrapping is loud.** The kms refuses every request
  for a family's key and raises an alert for it, whoever asks. The api and worker present
  different kms tokens, and the kms counts the distinct 2FA secrets and Email-in addresses the
  api unwraps per window, each on its own, and alerts past a threshold. These run in the kms
  process, which the attacker does not control.
- **Fair, bounded admission.** The kms charges every authenticated call, under
  one lock, to rolling-minute pools derived from its credential and canonical AAD: 600 per
  family inside a 5,400 patient pool, 540 identity operations (60 per TOTP user, per inbound
  login and per inbound address) and 60 for a separate readiness-probe credential that can only
  wrap 32 zero bytes under `readyz`. One family cannot exhaust another's allowance or the reserve,
  and a refusal is a retryable 503 `kms_busy`, never a session rejection. A stolen service token
  is bounded globally, not made harmless. Bounds are per kms process (one instance only).
- **Hardened containers (Compose).** api, worker and kms run read-only, without Linux
  capabilities or privilege gain; the kms is on a network only api and worker can reach.
- **An exec tripwire.** The api and worker log `security.unexpected_exec` when they launch a
  process they never launch by design. It runs inside the process it watches, so it catches common
  payloads, not an attacker who has looked around.
- **A wider tripwire.** The same hook logs `security.tripwire` on four more signs of foreign code:
  a lookup, a connection or a datagram for a host the product does not use
  (`app/security/outbound_hosts.py` is the one list), code built from text, a native library from
  outside the interpreter's directories, and a read of a file that holds secrets. It records and
  never blocks. Its console rule starts in shadow, so nothing is mailed until it is promoted. It
  has the same limit as the exec tripwire.

### Keeping key service alarms visible

A key service alarm reaches a person by three paths: the kms log lines, the console (with its
mail and webhook), and the off-host alarm, a worker task that posts straight to the webhook. No
path survives every compromise: control of the api, the worker or the deployment itself can stop
some or all of them. What a self-hoster can do:

- **Forward the kms log lines off the host.** They are the only path a compromise of the api
  cannot stop. An unforwarded log line is a record, not an alarm.
- **Use the off-host alarm.** It exists only with `DM_KMS_BACKEND=service` and a usable webhook.
  It runs in the worker, so it stops when the worker stops, and Compose sets no `restart:`
  policy. Silence on the webhook proves nothing: the alarm posts only when a count rises.
- **Watch for a missing heartbeat.** With `DM_SECOPS_ENABLED` the product sends one; its
  absence is the outside sign that the alarm has stopped.
- **Treat the console as useful, not tamper-proof.** Anyone who can write to the database can
  change what it shows.

Exec and wider-tripwire alarms start inside the api or worker they report on, so they catch
common payloads, not an attacker already in that process. Once an alert has left the host it
stays out, whoever arrives later.

Gaps (an egress allowlist, per-request unwrap grants, the job queue as a way to make the worker
unwrap) are tracked as issues.

## Background jobs and queue isolation

ARQ job payloads and results use a shared JSON-only codec in both the API pool and worker.
Queued UUIDs are strings; the worker parses them back. Failed-job results retain only the
exception class, without its message. Legacy pickle payloads are rejected, never unpickled.
In self-host Compose, Postgres and Redis are on the internal `data_internal` network with
only API/worker access; the standalone KMS rehearsal additionally admits its operator.
Frontends, ClamAV, KMS and model services cannot reach that network. The queue still needs
trusted Redis access: JSON removes pickle code execution,
but a Redis writer could still submit a registered job.

## Cross-unit data flows preserve the per-family boundary

Two features copy data between units; **neither shares a key** — each copy is a
fresh encryption under the destination family's own DEK, AAD-bound to its new
row, and audited in that family:

- **Per-share CEK** (`app/services/sharing.py`) for *connections* — a payload is
  encrypted under a one-time CEK that is wrapped under each unit's DEK, so the
  recipient reads with *its own* key.
- **Profile mirroring** (`app/services/profile_sync.py`) for *co-owned units* — a
  reading the same person logs in one unit is re-encrypted under each other unit's
  DEK (they're all that one user's own units). No row is ever decryptable by a
  family whose key didn't encrypt it; `family = encryption boundary` (§"Key
  hierarchy") is never crossed.

## Admin console is a separate auth realm

Site administration authenticates against a **separate credential store**
(`admin_users`), not patient `User` accounts, and runs as a **separate frontend**
(`admin/`). The two realms are isolated three ways: distinct tables, distinct JWT
**realm** claim (`"admin"` vs `"user"` — a realm mismatch is rejected by
`decode_token`, so an admin token can't authenticate a patient request or vice
versa), and distinct dependencies (`require_admin` / `require_admin_role` vs the
patient `get_current_user`). Admin accounts have their own `token_version`
(deactivation / password change revokes live admin sessions), roles
(`super_admin > admin > support`) gate mutations, and all console actions are audited
as `ActorType.admin`. The legacy patient `User.is_superuser` flag no longer grants
console access. Operators sign in with a password plus a user-verified passkey, or
with a key on a phone they paired (ADR-0084, which says what that key may do); the only
issuer is that step. Provisioning and recovery are the audited CLI commands
`create-admin` (one-shot first operator), `issue-admin-enrollment` and `reset-admin-factor`,
which write a one-use enrollment code to a private file; there is no env bootstrap.
A signed-in operator changes their own password and adds or removes passkeys and phones in the
console, each behind a fresh step-up; a password change or a removal ends all of their sessions, and
the last passkey can't be removed.
The console is a smaller surface but a
real one — it can read instance-wide metadata (counts, the global audit log) and
toggle features; it does **not** get family DEKs, so it still cannot read Tier-1/2
PHI. Geolocation feature-targeting uses the user's **self-declared** `User.country`,
not IP inspection — no new location data is collected. The same self-declared field
also drives the **signup market gate** (the `Extension.signup_country_refusal` hook in
`app/extensions.py`), which lets an extension refuse *new* account creation from a country
the service doesn't operate in. With no extension, sign-up is open to every country. Country is now
required at account creation, pre-filled on the web form from the device's own
timezone/language — still no IP lookup, and the guess is shown and editable before it
is submitted. Because the field is self-declared, that gate is a **signpost, not a
fence**, and is documented as such rather than being relied on for enforcement.

## Security operations

`DM_SECOPS_ENABLED` turns on operator security monitoring: privacy-preserving signals, 48
reviewed detection rules, alerts pushed off the host, and human-led containment, reached through
the console's **Security** page and `python -m app.cli secops`. **It defaults to off.** Off, every
hook returns at once, the detection, notification and feed jobs stop at the flag, and no new
personal data is processed by secops. Three secops jobs keep running. The account-takeover rules
(see "Account takeover defences") read the audit log and write no secops row. The nightly `secops_prune` only
closes, deletes and clears, and retention must hold after a rollback. The off-host key service alarm
runs whenever a webhook is usable, and its payload holds counts and fixed names with no identifier
and no patient or staff data. One record outside secops is written whatever the switch says: the exec tripwire logs
`security.unexpected_exec` with the executable and up to 300 characters of the arguments of any
launch the process never makes by design; only its console signal waits for the switch. The wider
tripwire logs `security.tripwire` with a host and port, a file path, or a module name and the
label its code was compiled under, cut to the same length, and never the text of any code; its console signal waits for the switch too.

**What a signal row holds.** Everything in `secops_events` is a closed value or a keyed hash.

| Field | Holds |
|---|---|
| `kind`, `category`, `route_class`, `attrs` | Closed values only. `route_class` is one of seven classes with no clinical meaning (`auth`, `public_link`, `family_read`, `family_write`, `api_v1`, `admin`, `other`) |
| `user_id` | The account, when one exists |
| `subject_hash` | Keyed hash of the normalised email, only when no account exists. It never shares a row with `user_id` |
| `network_hash`, `coarse_hash` | Keyed hashes of the IPv4 /32 and /24, or the IPv6 /64 and /48. A mapped IPv4 address hashes as IPv4 |
| `token_hash` | Keyed hash of a token reference or device id |
| `target_hash` | Keyed hash of an allowlisted `family_id` path parameter. Never derived from a `/shared/*` path, which carries a capability |
| `threat_tag` | `feodo` or `drop`, never the address that matched |
| `admin_id` | The operator, on rows rediscovered from the audit log |

**What it never holds.** No raw IP address, email, URL, path, route template, query text, secret
or PHI, and no free-text field in any `secops_*` table: an alert carries closed multi-selects and a
strict ticket reference, because a note field invites pasted patient details. Probe paths are
classified in memory and dropped. A row saying that an account touched `/intimacy-log` would be
the plaintext discriminator the reproductive-privacy design refuses. The tables have no `family_id`
column and no foreign keys, stay outside family backup and the portable archive, and
`tests/test_secops_privacy.py` walks them. One column does hold raw family ids:
`secops_unwrap_hourly.scope_ref` records which family each account's decrypting requests opened,
per hour, for 30 days.

| Table | Kept |
|---|---|
| `secops_events` | 90 or 14 days by kind |
| `secops_alerts` | 730 days; entity identifiers cleared 90 days after closure |
| `secops_mutes`, `secops_blocks` | 730 days |
| `secops_unwrap_hourly` | 30 days |
| Redis HyperLogLog of accounts per network | One key per UTC day, expiring 8 days after that day starts, so an id leaves within 8 days |

With the switch on, `browser_refresh` also stamps the web device row on refresh, as native refresh
always has. That is the existing `user_devices` last-seen and `last_ip`, not a secops store, and
it stays on the row after the switch goes off.

**The hashes are not anonymisation.** Pseudonyms and row MACs come from `DM_JWT_SECRET` through
HKDF under their own salt (`dossiermd/secops/v1`), separate from the rate-limit key. They protect
only against someone reading the secops tables alone: anyone holding the app secret can recompute
them, and a reader of the whole database can link them without it. `user_devices.last_ip` holds the
raw address beside the account id, so joining it with `secops_events` on `user_id` maps a network
hash, and its coarse hash, to an address, and with it every other account's rows on that network.
Rotating the secret changes `key_id`: rows under the old key stop counting, and old blocks
and mutes read as not enforced, with no tamper alert.

**Threat feeds are matched locally, and no location is derived.** Feeds are off by default and
pull-only (`DM_SECOPS_FEEDS`): the worker fetches public lists through `validate_public_url` with
redirects off and a size cap, and no user data leaves the deployment. Each process holds the
ranges in memory and compares the client address at `emit()`, on account and operator kinds
only. A match on Feodo Tracker or Spamhaus DROP stores a tag on that row, never the address. There
is no geolocation, no ASN lookup and no "impossible travel"; `ato.network_spread` counts networks
new to the account instead.

**Tor is aggregate-only.** A Tor exit match adds to one count, `feed.tor_seen`, with no account,
network or tag on it, and never feeds `ato.threat_network_login`. The count is hourly and stamped at
the hour's start, and it is written only after every sign-in of its hour, in a transaction of its own,
so it holds no sub-hour time and no stored row ties it to a sign-in. It is an aggregate, not proof
against correlation: on a quiet install where one account signs in during an hour whose count is 1,
the count still points to that account. Someone using Tor to protect
reproductive-health use must not get a long-lived account-linked flag for protecting themselves.
An address on both Tor and a tag feed gets no tag, which is why `DM_SECOPS_FEEDS` refuses `feodo`
or `drop` without `tor`. The remaining gap: a list served from its last good copy can tag an exit
that joined Tor since that fetch, until the next good refresh.

**Detection reads no health data.** The tick reads signal rows, audit rows, Postgres catalogs and
the key service's alarm counts.
It never opens a family cipher, and `pg_stat_activity` query text is never selected. Decrypting
activity is counted from `key_unwrap` audit rows per actor and hour.

**Purpose-bound access.** Account-level detail is reached through an open or acknowledged alert
naming that entity, or by a step-up lookup with a closed reason, and with the switch off both
refuse. Each view writes `secops_entity_view`, email reveal is a separate audited click, and
`insider.entity_browse` watches the volume. An alert's own detail never lists a person's events:
for an account, subject, token or operator alert it lists none, and only the audited entity panel
shows them. Operators
cannot transition an alert about themselves.

**Containment is always a human decision.** There is no automatic response in v1. Blocks and their
lifts, account securing and token revocation are `admin` or above with a step-up of purpose
`security_response`; mutes take the same step-up and need `super_admin`. All of them are audited.
Blocks, lifts, account securing and token revocation are also available from the CLI, which relies
on shell access rather than step-up. Mutes are console-only. A receipt for an action on an existing
object names that object (the account, token, block, mute or alert), and an alert cited as the reason
must name the entity acted on.

- A **network block** answers JSON 503 `network_blocked` with `Retry-After` and `no-store`, never
  401 or 403, because a JSON 401/403 on refresh wipes a phone's offline vault and unsent queue for
  every patient behind that network. Blocks last 1 h, 24 h or 7 d, are never permanent, apply only
  to verified client identities, and carry a MAC.
- **Securing an account** revokes its sessions, PATs and passkeys and replaces the password hash
  with an unusable Argon2id string, so the mailbox reset is the way back. No key is wrapped under
  the password. Two-factor setup survives. A recovery phrase reissued since the alert
  no longer recovers the account, but it still opens a copied backup or database until an owner
  changes the family's keys (Security page). After that commit, it also ends what the
  account set up that works without a session: share links, intake links, connection codes, claim
  grants and break-glass grants are revoked, its pending invitations cancelled and its report
  schedules paused. Logins that joined through its invitations, unit connections, records already
  shared with another family and connected integrations stay. If that step fails for a family or a
  grant, the secure stands and the person gets a notice saying some of it may still work.
- The patient is told by a fixed email; a notice can fail, and the audit row is the record of
  last resort.

**Alerts leave the host when they fire.** Anything on the host can be rewritten by an attacker
with database write, so mail, a signed webhook and a heartbeat go off-host. Mail and webhook carry
severity, rule title and a console link: no account, network or token identifier. The key service
alarm posts to the same webhook and carries counts, fixed names and a random process id.

**What it cannot do.** An attacker with SQL write can blind this page: the defence is that alerts
and the heartbeat already left, and that blocks and mutes are MACed against a write-only edit. A
replay of an older MAC is not caught, and neither is a row ended by SQL alone, which silences or
refuses nobody. `SELECT`-based exfiltration by the app role shows only as a decoy touch, so it
catches a full dump, not a reader who knows which table the decoy is. The public source names no
decoy table: an extension registers it, and the core keeps only the generic mechanism. In-place
audit edits are invisible to the audit-delete sensor. Someone with shell and the app secrets can
do anything; CLI unwraps are recorded and that is all. "Keeping key service alarms visible" states the same
limit for the key service alarms. An IPv6 /64 block is easy to step around,
and a block is containment, not perimeter defence. The console's sensor list states each sensor's
limit.

## Responses are never cached (and the one token that rides a URL)

**Every response is `Cache-Control: no-store, private` + `Vary: Authorization` unless it is
on a short allowlist of genuinely non-PHI paths** (`/openapi.json`, the docs UIs, the
liveness probes). `SecurityHeadersMiddleware` stamps it, the list is an **allowlist** so a
new endpoint is no-store by default, and `setdefault` means a handler that has already
chosen its own policy keeps it.

This used to cover only the public share-link paths, on the reasoning that those hand
decrypted content to an anonymous browser. A later review showed the
reasoning was half-applied: an *authenticated* response carries exactly the same decrypted
content, and `/me`, `/members`, `/documents` and `/treatment-cycles` all came back with no
cache directive at all — so the browser wrote them to its disk cache and a shared cache was
free to apply heuristic freshness (RFC 9111 §4.2.2). A regimen name is a diagnosis; a copy
of one surviving in a cache file after logout is the exact failure the encryption model
exists to prevent. `private` is paired with `no-store` rather than used instead of it —
`private` only bars *shared* caches and still permits the browser copy, which is the one
that outlives the session on a shared machine.

**The SSE ticket in the query string is a considered exception, not an oversight.**
`GET /events?ticket=…` carries a one-use opaque capability as a URL parameter because
`EventSource` cannot set an `Authorization` header — there is no header-capable alternative
short of abandoning SSE for WebSockets. Query-string credentials are ordinarily wrong: they
reach access logs, `Referer` headers, and browser history. A logged ticket is still a
capability until it is spent, so the containment is (`app/services/sse_tickets.py`):
32 random bytes, stored only as a purpose hash; bound to the minting session, device, epoch,
browser context, region and deployment; admitted **at most once, within 60 seconds**, under
the same locks and live-session check as every request; authenticating nothing but this one
stream admission. An open stream re-checks the session and the CURRENT memberships before
every hint and on each heartbeat, so a removed family or an ended session stops hints
immediately. Every refusal is one fixed `401 sse_ticket_invalid` that never ends the session;
`?token=` and JWTs are refused outright. Responses carry `no-store`, `Referrer-Policy:
no-referrer` is global, the application and uvicorn log only route templates, and every edge
profile excludes Caddy's HTTP log namespace. **Do not widen this**: no other endpoint may
accept a credential in the query string, the ticket stays one-use with a short admission
window, and public ticket traffic needs deployed evidence that no URL is logged.

## AI assistants over MCP

The patient connector, a Model Context Protocol server, lets an AI assistant work with
DossierMD (`devdocs/docs/explanation/architecture/public-api-and-mcp.md`). It is off by default,
runs no model of its own, and is built on one small core (`app/mcp/`).

- **Its own realm.** The patient connector (`/api/v1/mcp`, `app/mcp_patient/`) takes only a
  patient's `dmc_` connector token or `dma_` OAuth access token. Those are refused on every other
  route, and a developer API token (`dmk_`) is refused here. `tests/test_mcp_realm_guard.py` fails
  if the connector imports admin or secops code, so a prompt injection planted in a patient's note
  cannot reach a tool that acts on the security console.
- **Where the data goes.** Everything the patient connector returns goes to the assistant's
  provider (Anthropic, OpenAI, …), on the patient's instruction. That is a user-directed
  disclosure: the consent page leads with the destination host, a
  client's self-declared name can't carry control or direction characters, and the name a
  connection's entries carry is frozen at consent.
- **Tier-2 holds.** Patient read tools are an allowlist over the private-filtered service reads
  the public API uses (`exclude_private=True`, `private_egress.source_predicate`): private rows
  are dropped in SQL before any limit, count, search hit or decryption. Cycle, journal, genetics,
  insurance, intake, inbox, support and document contents are not exposed at all. Every tool
  checks `public_api` and its own domain flag for the token's one family, and resolves a person
  only inside that family.
- **Untrusted text is fenced.** Every user- or attacker-written string (names, notes, titles,
  document names) reaches the model only
  between `<<<USER_TEXT_START>>>` and `<<<USER_TEXT_END>>>`, with any marker inside the text
  removed first (`app/mcp/shape.py fence`). The server's instructions say fenced text is data.
  This narrows prompt injection; it cannot guarantee a model obeys.
- **No write the user didn't see.** Patient writes (one reading, dose or event) use preview
  then confirm. The preview returns the normalised entry and an HMAC
  `preview_token` (key derived from `DM_JWT_SECRET`) over the credential, the
  tool, the entry and the `Idempotency-Key`, valid 10 minutes; a confirm whose entry differs, or
  comes late, writes nothing. A reused key with a different entry is refused. Only the connector
  can stamp `source = "assistant"` on an entry; every client-facing schema refuses it.
- **Revocation and audit.** Patient connections follow the PAT rule (the "Personal access
  tokens" and "AI-assistant connector tokens and OAuth" entries under "What is NOT yet
  implemented" below hold the detail): every path that revokes PATs disconnects
  every assistant of the login, and sign out everywhere does not. Tokens are stored as SHA-256
  digests. The patient side writes one `mcp_tool` row per tool or prompt call (the call's name
  and outcome, with the grant and token ids, never its arguments) besides the app's own service
  audit rows. The endpoint answers `Cache-Control: no-store`, refuses a browser `Origin` other
  than the app's own, cap
  the body at 256 KiB, and run a per-network budget before the credential is looked up. On the
  patient side the instance-wide budget counts only bearers that match no token, so a flood of
  bad tokens cannot refuse working ones, and an expired or revoked token still gets its 401
  with `WWW-Authenticate`; a connection's budgets are keyed on its grant (refreshing buys no
  more); every assistant into one family shares one 250/minute call budget and one 15/minute
  budget for `search` and prompt renders, which open the key up to ~16 times each, so the worst
  case (about 250 + 15 × 16 = 490 key unwraps a minute) stays under the family's 600/minute
  key-service share.

## AI / PHI egress

`DM_AI_EXTERNAL_ENABLED` is **false** by default. The shipped stack runs embeddings
and inference locally. Turning it on is a conscious
data-egress decision.

**Assistant chat checks the effective destinations.** Both `/assistant/chat` and
`/assistant/chat/stream` use the fail-closed classifier in `app/services/ai_egress.py`,
shared with meal-photo estimation and voice transcription. The API checks the sidecar
address and a console-saved forwarding `base_url` when present. Without a saved URL,
the sidecar uses its own `DM_AI_CHAT_BASE_URL`, chosen by the deployer; it must point
inside the deployment unless `DM_AI_EXTERNAL_ENABLED=true`. Deployment environment
values are trusted, and this API gate covers the console-set URL and sidecar address.
Every resolved address must be private/non-routable for a host to count as internal;
unresolved and mixed private/public hosts count as external. DNS verdicts expire after
60 seconds. When external AI is disabled, an external destination checked by this gate
receives no context and the API returns local grounded excerpts. Each external host permitted by this gate
gets a `rag_query` disclosure audit row committed before the call with fixed
bounded context; host, URL, credentials, question, history and excerpts are not retained.

**Only a `super_admin` may change `/admin/ai-settings`.** Supplied provider URLs must
use http/https, include a valid IDNA hostname and contain no username/password; invalid
URLs or external hosts with external AI disabled receive a plain 422 explanation. Settings-write
audits use the same fixed context policy. The connection test (`/admin/ai-settings/test`) takes the
same `super_admin` role, the same fresh step-up and the same URL checks as a save, refuses an external
provider while external AI is disabled, and sends only synthetic context.
The console keeps status visible and disables edits for other operators.

**Regimen reminders preserve "Keep private".** A private item's calendar title is
"Medication reminder" or "Supplement reminder", including after a rename, schedule edit,
direct calendar edit or privacy toggle. The PAT events API and search index exclude linked
private reminders before decryption; cached event matches must still exist in the caller's
family and be permissible.
The in-app calendar keeps the neutral event. Android/iOS Meds widget snapshots also use
neutral labels for private regimen items rather than copying the name.
Backup restore rewrites the reminder titles of private items inside its transaction, so
legacy private titles are neutral before the restored family becomes usable. It reads the
event title, never the private regimen payload.

**Voice transcription hints are validated server-side.** Web supplies only explicitly
non-private regimen names. `/voice/transcribe` accepts exact requested names from the
caller's active, non-private regimens, filtered in SQL before decryption. External,
unresolved or unknown AI service hosts receive no prompt, even with external AI enabled;
the shared fail-closed AI host classifier also gates transcription audio. Audio can
leave the deployment when the operator enables external AI. Android/iOS recognition
runs on-device and does not call this transcription proxy.

**Meal-photo estimation** (`app/api/nutrition_estimate.py`) is the one path that can send an
*image* rather than text, so it is gated more tightly than the rest:

- **Off by default, twice over.** There is no vision model in the shipped stack
  (`DM_AI_VISION_MODEL` is empty), so the capability probe reports `photo: false` and the
  clients hide the camera. The typed-description tier is a deterministic offline parser — no
  model, no network — and is what a default install actually uses.
- **The guard classifies the provider that is actually used.** `_photo_egress` resolves the
  effective chat `base_url`, requires it to be explicitly configured, and treats an empty,
  unknown or *unresolvable* host as EXTERNAL (it fails closed — unlike the older
  `_is_external_url`, which treats a DNS failure as "internal"). That URL is then sent to the
  sidecar per request, together with the addresses the guard checked (`pinned_addresses`). The
  sidecar connects only to those, with no second DNS lookup, so the value guarded is the value
  used. Chat and chat stream carry the same pins when an external provider is allowed.
- **Per-user consent.** Recorded on `users.ai_photo_consent_at`/`_version`, checked against the
  photo's uploader (`meal_photos.uploaded_by_user_id`) as well as the requester, and withdrawable.
  A photo with no recorded uploader (stored before this rule, restored from a backup, imported from
  an archive, or demo) is never sent to an external provider. Per user, not per unit: a family-scoped grant would let one
  member authorise transmitting photographs of every other member — including managed children
  with no login — to a third party. Each disclosure writes an
  `AuditAction.meal_photo_estimate_external` row retaining attribution and fixed
  bounded context, without provider text.
- **What leaves:** the sanitised JPEG and nothing else. No member name, no age or sex, no diary
  history, no goal, no other record context. Model-proposed food names are re-matched against
  the LOCAL catalog, which is what decides the nutrients.
- **What is stored:** always the sanitiser's output — EXIF (and therefore GPS) stripped,
  downscaled to ≤1024px, re-encoded JPEG, in a spawned secret-free child process that **fails
  closed** (a sandbox that cannot run refuses the upload rather than storing the original).
  Archive import runs the same scan + sanitise, so the invariant holds on both ingresses.
- **One deliberate deviation:** `GET /meal-photos/{id}` honours `If-None-Match`, so a repeat
  view inside the 5-minute private cache serves a 304 and writes no `meal_photo_read` row.
  Photo reads are therefore audited per fetch-of-bytes, not per glance — the trade for not
  opening the crypto boundary once per thumbnail per page load. The family- and member-scoped
  lookup still happens before the ETag comparison, so a 304 can never confirm a row the caller
  may not see.
**The chat credential is pinned to its provider.** The `ai/` sidecar is a *router*: seven
endpoints (`/chat`, `/chat/stream`, `/voice-intent`, `/extract-entities`, `/food-estimate`,
`/ocr`, `/explain-record`) accept an OpenAI-compatible `base_url` because the API passes the
operator's live provider setting per request. Record explanations also enforce the stricter
deployment-origin policy described below. The service is also
**unauthenticated** on its own network. `_chat_auth_headers` is therefore the single rule for
all seven: `DM_AI_CHAT_API_KEY` is attached only when the target **host** is the sidecar's own
`DM_AI_CHAT_BASE_URL` host, or one the operator named in `DM_AI_CHAT_ALLOWED_HOSTS`. Anything
else — an unparseable URL, an attacker-chosen host, or the OCR burst worker, which is a
different service that needs no chat key — gets no `Authorization` header. Without this,
anyone who could reach the sidecar could name their own host and be handed the key, which is
worse than the request abuse that same reachability already allows: a stolen credential
outlives the access that stole it. Keying on the host rather than on "did the caller pass a
`base_url`" is what lets one rule cover `/ocr` too, whose fallback target *is* the burst
worker. Pinned by `tests/test_ai_sidecar_credentials.py`, including a drift check that fails
if any call site builds the header inline again.

## Request body limits

The API counts received request-body bytes before passing them to its body parser. Every
POST/PUT/PATCH/DELETE uses the 8 MiB JSON cap unless its path is a registered upload route
(the handler's cap plus a 1 MiB multipart envelope), a public share/webhook/sender-confirmation
path (512 KiB), or the exact Postmark webhook (its own streaming cap). Content-Length can
reject early; missing, invalid or understated lengths and multipart Content-Type claims
do not bypass the counter. Cap selection uses the router's app-relative path, and upload
patterns accept a single trailing slash. Over-limit requests stop reading and return JSON
413/no-store before a response starts; a late read after headers only stops the body, without
starting a second response.

## Uploaded files are scanned after they are stored

Uploaded documents, collection slices and member photos are not scanned inside the request. They
are encrypted, stored and marked `pending` (when `DM_CLAMAV_HOST` is set; otherwise
`not_scanned`, as before). A worker job then decrypts them through the crypto boundary and streams
the plaintext to the local ClamAV daemon. **The window is explicit:** while a file is `pending`
it exists on the server, encrypted, but is never served. One gate, `app/services/scan_gate.py`,
refuses a non-`clean`/`not_scanned` file on every egress: download, preview, share links (a
public link answers the same 404 as an unknown one, so it never reveals scan state), text
extraction, OCR, RAG indexing, record explanations, the assistant and the portable archive. A
route test (`EGRESS_ROUTES`) and a call-site test enforce that no new reader skips it. A signature
hit deletes the bytes and clears the extracted text and search chunks, keeps a tombstone row, audits
the event and notifies the family. Backups still carry pending ciphertext (they never decrypt).

**Photos lose their metadata when they leave to a third party.** A document is
stored exactly as uploaded, so a phone photo keeps its EXIF (GPS, time, device). The copy a
device seals for a document or collection link (the file download with `for_sharing=true`) and the
public API download (`GET /api/v1/documents/{id}/content`,
personal API keys) pass the decrypted bytes through `app/services/image_sanitize.py`
`clean_image_for_egress`: the family-bound parser runner applies the EXIF orientation, then
re-encodes the image in the same format at the same pixel size with no EXIF/GPS, XMP, IPTC,
maker notes or comments (JPEG, PNG, WebP, GIF, BMP, TIFF), and the API re-walks the output's
structure (`parser_runner/file_previews.py` `metadata_free`) before serving it. A HEIC photo is
not decoded: `parser_runner/heif.py` copies the primary picture's coded data, unchanged, into a
new file with an allowlist of display properties, so EXIF, XMP, thumbnails, depth and gain maps,
other pictures and a motion photo's video stay behind, and the API accepts only a file that
rewrites to the same bytes. It runs after the reading transaction commits, never under a crypto
or egress lock. **It fails closed:** an image it cannot clean (AVIF, a HEIC with transparency or a
crop that keeps the hidden pixels, animated, over 20 MiB or 52 MP, undecodable, a timed-out or
misbehaving runner) is never served; both answer 409 `image_metadata_unremovable` (or the parser's
503 when the runner is busy or unavailable).
Non-images pass byte for byte. The person's own downloads, the portable archive and backups keep
the original. A new third-party egress of document bytes must call `clean_image_for_egress`.

**One documented exception to the gate:** a legacy file that `python -m app.cli rescan` moves back
to `pending` was already parsed before scanning existed. Its extracted text, search chunks and
record explanations stay live (searchable, readable by the assistant) until its verdict; the bytes
themselves are refused like any pending file. A block clears the text and chunks with the bytes.

**Private (`exclude_from_processing`) documents are decrypted by a worker to be scanned.** The
scan job runs as the audited worker principal `malware-scan` (a `key_unwrap` audit row per scan);
before this change a private document was scanned inside its uploader's own request. clamd is not
an agent: it receives the plaintext bytes over INSTREAM, returns a verdict and keeps nothing.
Nothing from a private document is extracted, parsed or indexed on that path.

Fail-open and fail-closed now mean something narrower. A scanner **outage** neither skips nor
rejects anything: the file stays `pending` and is retried by a sweep. Only a scan-**limit** verdict
(the file is too big or nested for clamd) follows `DM_MALWARE_SCAN_FAIL_CLOSED`: served as
`not_scanned` by default, blocked when true. Files that are parsed on the spot (measurement and
route imports, meal photos, the archive zip) are scanned only if the scanner is already warm.
Member photos are not re-encoded, a recorded gap (tracked as an issue).

## Email in (forwarded mail)

Forwarding is an inbound path for mail from anywhere. Possessing a login's forwarding address
grants no read access or clinical write: untrusted mail remains a held, unread Inbox item.
Automatic processing requires the confirmed-sender/DKIM policy below; filing requires its owner.

- **Processor consent precedes receiving and processing:** `inbound_mail/policy.py` resolves
  deployment residency and the configured processor/route/retention/disclosure; incomplete
  metadata means unavailable. `gate.py` checks current owner/family/role, flag, pending erasure
  and the address-bound receipt before display, receiving or queued/requeued work. Enable/rotate
  require explicit acceptance of the exact version AND fingerprint. Legacy receipts remain null;
  stale addresses are never unwrapped for display. A changed digest invalidates authority even
  if an operator accidentally reuses a version. Late denial persists `policy_paused` without
  completion notifications; policy recovery alone does not resume processing. Owned Inbox
  read/file/discard and sender revoke retain their normal permissions while receiving is off.
  Consent never bypasses private, sender, scanner or external-AI checks. Receipts and forwarding
  authority remain excluded from family backups, readable archives and the offline viewer.
- **Entry points:** the Postmark webhook (`POST /webhooks/inbound-mail/postmark`), outbound
  worker IMAPS polling, and `ingest-mail` CLI all feed `app/services/inbound_mail/receive.py`.
  Postmark uses constant-time basic-auth comparison (no HMAC is offered), an optional IP
  allowlist empty by default, a streaming body cap, and `no-store` responses. Unconfigured
  or off-for-everyone returns 404; bad credentials 401; enabled allowlist refusal 403;
  invalid JSON/object shape, missing, empty or non-string `RawEmail`, or invalid UTF-8 in `RawEmail`
  returns 400; oversized request bodies return 413. Malformed or empty recipient entries
  are skipped; a delivery with no usable recipient returns the same 200 drop response. Transient
  receive failures return a redacted 500 so delivery retries. Accepted, duplicate and
  deliberately dropped mail all return the same 200, without an address-existence signal
  or bounce. Recipients are resolved by SHA-256 token hash and current owner write access.
- **Proxy/IP facts:** `client_identity` is the sole patient request-identity policy.
  Direct installations ignore all forwarding assertions. Self-host Caddy trusts only
  configured exact peers, and the API rejects duplicate/list/malformed forwarding
  evidence. Uvicorn never rewrites the transport peer (`--no-proxy-headers`). Configured
  webhook allowlists cannot match unavailable identity.
- **Address-token exception to hashed capability storage:** lookup uses `token_hash`, but
  `InboundAddress.token_wrapped` retains a KMS-wrapped display copy, AAD `inbound_address:<id>`,
  like TOTP secrets. The 12-character ASCII token is NUL-padded to a fixed **32-byte frame**
  for the KMS wrap interface. Unwrap validates the frame/alphabet/length; master
  rewrap preserves it and propagates operational KMS failures. A database dump alone does
  not reveal the token. The address appears in mail headers and the sender's mailbox; it
  authorises inbound staging only, never reading or filing.
- **Sender trust:** `trust.py` verifies raw full-body DKIM itself (`dkimpy` + `dnspython`),
  never a provider verdict. One shared bounded stdlib From parser requires exactly one
  mailbox in one `From` header and rejects groups and malformed addr-specs; defects confined
  to the display name do not prevent trust. "Always accept" rechecks the raw `From` through
  that same parser. A confirmed trusted sender also needs `d=` equal to the `From`
  domain, or one a parent/subdomain of the other. Sibling subdomains are held; no public-suffix
  list is used. Signatures with `l=` cannot grant trust, and `From` must be signed. The first
  five signatures are checked independently, up to three attempts each with a 15-lookup
  message-wide DNS budget. dkimpy's own view of the headers must hold exactly the one `From` the
  trust check read, and any bare CR in the header block fails trust, so the two parsers cannot
  disagree about the sender. No email link is fetched, remote image loaded or HTML rendered.
  Optional appointment AI uses the existing document-AI egress gate.
- **Held/private processing:** sandbox structural mode (`include_data=False`) returns
  headers and part metadata only: `body_text == ""`, no body decoding/conversion or
  forward-block inspection, text extraction, OCR or AI. This applies to unknown/unverified
  held mail and subjects containing `#private` (checked on the complete decoded subject
  before display truncation). An undecodable subject also defaults to private; the sandbox
  split frame carries a required boolean `subject_undecodable` field. Acceptance never removes
  either privacy condition. Private filed documents carry `exclude_from_processing`, excluding
  parser/RAG/sharing/reports. Private `.ics`
  parts file as opaque documents without proposals or attachment-preview access.
  Filing with `private` set (or an already-private item) rejects appointment add/update
  choices with 422 "A private item can't add or change appointments." before any filing
  writes. Private documents can be filed with every proposal skipped. A private filing files
  documents only: any record entry (`new_appointments`, `claims`, `expenses`, `medications`)
  is refused 422 "A private item can't add or change records." before anything is written
 . Nothing derived from a private item spreads, and insurance rows have no Tier-2
  column. A private item's `can_add` is `[]`.
- **Filing into records:** filing can also add an appointment typed in, add or
  update an insurance claim or medical expense, and add or change a medication. No extraction,
  regex hint or AI was added: the user types each record into the canonical editor,
  prefilled only with the filing person, the email's date and the default linked file. The
  route stays gated by `email_in`; inside filing each kind is re-gated with the same evaluator
  as `require_flag` (`is_flag_enabled`, plan gating included): claims/expenses need
  `insurance`, medications need `medications`, appointments are core. A refused kind
  answers 422, never 404 (clients read it as "this email is gone") and never 401/403 (which
  end mobile sessions). Every record is for the filing person: a nested `member_id` must
  be absent or that person, an update may not carry one, and an update target must be in the
  path family and belong to that person (a claim/expense may instead be family-wide; a
  medication must be `kind="medication"`). A target that is missing, deleted, foreign or
  another person's gets the same per-kind 409, so there is no existence oracle;
  `policy_id`/`claim_id` references are family-scoped the same way. A claim/expense links
  only the filed email or a kept part being filed, never a caller-supplied `document_id`
 . Record writes are filing artifacts: any refusal writes none of them, and
  medication writes, which can still refuse, run before any document or blob is stored. The
  linked file is an ordinary document: unless private it is parsed and RAG-indexed like any
  upload, while claim/expense rows stay out of RAG (tracked as an issue).
- **Hostile input:** By default MIME splitting uses a spawned, resource-limited, scrubbed-env child
  (`app/services/mail_split_worker.py`) without config/DB/security/model imports; turning
  `DM_PARSER_SANDBOX` off turns splitting off (it fails closed, never parsing in process). Bounds
  cover depth 3, 20 attachments and unpacked bytes. The walk records at most 200 MIME leaves plus
  one `too_many_parts` marker; the rest are not listed. `.ics` invites are parsed in the same
  sandbox child, up to 1 MiB; a larger or failed calendar gives no proposals and is still filed as
  an attachment. Opaque subtrees, whole-raw fallbacks and
  attached `.eml`/`message/rfc822` leaves require a stdlib-only policy walk (at most 10 levels,
  100 parts, with a 4 KiB early executable-magic probe). Every nested attachment leaf
  is also decoded completely within a 50 MiB budget and checked by the whole loose-file
  policy, including PE targets beyond the prefix and every ZIP header name in
  prefixed/polyglot archives; over-budget or undecodable leaves cannot pass the walk.
  Raw headers are bounded before structured parsing: 64 KiB per message header block,
  32 KiB per folded field and 128 semicolons on Content-Type/Content-Disposition only
  (a conservative MIME-parameter count). These limits admit a 100-ID References field,
  40 Received hops, multiple DKIM signatures and continued RFC 2231 filenames.
  A blocked nested attachment, an incomplete parse or exceeded bounds drops the container as
  `blocked_container`; clean deep forwards remain supported. Executables, scripts, shortcuts,
  executing configuration, disk images,
  packages, macro-enabled Office, OneNote and active web attachments are dropped as `blocked_type`
  before other MIME rules, in both structural and full walks. The list includes `.wsc`, `.sct`,
  `.cab`, `.msu`, `.xla`, `.ppa`, `.iqy`, `.slk`, `.library-ms`, `.searchConnector-ms`, `.diagcab`,
  `.mde`, `.accde`, `.ade`, `.adp`, `.gadget`, `.xbap`, `.appref-ms`, `.hlp` and the Monad/PowerShell
  `.msh*`, `.ps1xml`, `.ps2*` and `.psc*` family. Legacy OLE (`.doc`/`.xls`/`.ppt`) macros are still
  left to ClamAV. The stdlib-only policy checks final
  effective sanitised names (including download and Windows trailing dot/space rules), declared
  types and executable signatures. Display, storage and policy share one filename sanitiser:
  RFC 2047 decoding runs only with at most 10 `=?` openers; names with more are treated
  literally. Policy computes the canonical name once. At each interpretation step it
  judges the stored name, the download-safe name and each one's browser RFC 2047 decoding,
  with Windows trailing dot/space variants. Download sanitisation removes quotes,
  backslashes and ASCII control characters (including DEL) before browser decoding. Cleaned decodings are
  followed to a fixpoint within the 200-character bound and 201 steps; failure to reach
  a fixpoint refuses the filename.
  More than 10 openers remaining in a canonical name yields `blocked_type` without decoding.
  Effective names are computed once per decoded member name, keeping work bounded.
  The ZIP checks share one stdlib-only signature sweep
  over every `PK\x01\x02` central and `PK\x03\x04` local header anywhere in the bytes,
  advancing one byte per hit. Incomplete fixed headers are skipped. A complete fixed header
  whose name extends past the bytes yields `blocked_container`; available bytes of an
  overrunning extra area are still inspected.
  Every header name is judged as both UTF-8 and cp437, regardless of encoding flags, and
  every Unicode Path extra (`0x7075`) is judged as UTF-8 regardless of its CRC.
  Executable effective names or `vbaProject.bin` yield `blocked_type`. Embedded web
  documents (`html`, `htm`, `xhtml`, `shtml`, `mht`, `mhtml`, `svg`, `svgz`) are allowed
  inside archives, including Office SVG images; loose attachments and unpacked members
  retain the full active-type policy. HTA remains executable. Otherwise more than
  131,070 hits or 16 MiB of fixed/name/extra header bytes yields `blocked_container`.
  Caps stop inspection before decoding beyond the budget, with or without a scanner.
  End records, counts, offsets, directory consistency and reader selection do not gate
  name inspection. Within these bounds, a corrupt or ambiguous archive with clean names
  remains kept.
  Prefixed/polyglot files and uncompressed stored-inner ZIP headers receive the same
  sweep; inspection never opens, decompresses or recursively parses archive members.
  Ordinary clinical, Office and ZIP64 files remain supported.
  Filing prepares files through the authenticated restricted runner: protection,
  decryption and single-layer ZIP expansion share one aggregate count/byte budget.
  It rechecks every prepared/decrypted file and unpacked member via `asyncio.to_thread`
  before storage. Unchanged message containers pass the isolated split; containers produced
  by unpacking or decryption are refused as unvalidated. Filing never parses message containers
  or performs its ZIP policy recheck on the API event loop.
  Non-private kept attachments pass the configured malware scanner before extraction; private
  attachments are scanned at preview/filing before serving/storing bytes. Email in always fails
  closed when ClamAV is configured, regardless of `DM_MALWARE_SCAN_FAIL_CLOSED`: connection,
  timeout and transport failures retry processing. Clamd must return exactly one complete
  `stream: OK` or `stream: <signature> FOUND` record; malformed, multiple, trailing or over-buffer
  replies are inconclusive, as are `Heuristics.Limits.Exceeded.* FOUND` scan-limit alerts.
  Before vouching for Email-in bytes, the scanner sends a non-medical canary: a gzip
  of 51 MiB of zeros (the 50 MiB file limit plus 1 MiB), requiring a complete limit-alert
  reply. The gzip is constructed once per process under a thread lock, off-loop.
  Verification is cached per daemon address in each process for one hour;
  coordination locks are scoped to the running event loop and daemon address.
  Unverified limits make every Email-in scan inconclusive; an ERROR log instructs operators
  to recreate the clamav service with the shipped override, and probes retry at most once
  per 60 seconds. Canary connection/timeouts are scanner-unavailable failures, never verified.
  Before clamd, the Email-in scanner consumes declared uncompressed sizes only from
  central-header hits corroborated by a local-header hit with a byte-identical name
  in the same bytes. The name hash set and central-size list share the sweep's existing
  hit/header-byte caps. Names remain judged on every hit, including uncorroborated ones.
  Any corroborated size over 50 MiB or their sum over 100 MiB
  is inconclusive. ZIP64 extras resolve uncompressed-size sentinels; a sentinel with no
  value is over the limit. Local headers supply names but never size declarations.
  Size guards run off the event loop only with a scanner configured, including before
  filing unpacks outer ZIPs. They do not depend on a readable archive or its end record.
  An inconclusive answer or size guard drops that part as
  `unscanned`, without extraction, invite parsing, preview or filing, while the email proceeds.
  At preview/filing either failure returns 503 `malware_scanner_unavailable`, leaving the item
  ready. Private mail with an inconclusive scan cannot be filed. Unconfigured ClamAV uses the
  house no-op scanner. Filing first locks the family and item, validates and decrypts
  raw mail, then commits its read audits and releases both locks. Splitting, preparation,
  rechecks and outer/prepared-file scans run unlocked under one 120-second deadline.
  Filing re-takes family → item locks, refreshes the key and compares the complete item
  state and DEK generation before opening any write cipher. A changed or missing item/key
  returns 409 without storing documents, collections or events. The final write transaction
  holds these locks through the caller's commit. Deadline expiry returns the same 503
  without storing documents, collections or events. Per-scan timeouts remain unchanged.
  Every inbound-address response reports `attachments_scanned` as whether
  a scanner is configured, rather than its current health. Direct uploads are scanned after storage (see
  "Uploaded files are scanned after they are stored"). Appointment AI treats delimited email text as untrusted data, ignores embedded
  instructions and claimed system/developer messages, and neutralises delimiter sequences inside
  the text; reference date and timezone stay outside the block. Scanner/extractor names are
  opaque and extension-preserving. Password-protection detection and upload preparation use
  the same family-bound restricted runner as document extraction. Held/private processing
  never probes or extracts attachments before its structural-only gates.
  Outlook `.msg` containers, compressed/encrypted nested payloads, local-only size
  declarations, uncorroborated central sizes and lying uncompressed sizes still rely on
  ClamAV. Plaintext local names are covered by the sweep.
- **New-table tiering:**

  | Table | Tier-0 | Tier-1 | Backup / portable archive |
  |---|---|---|---|
  | `inbound_addresses` | user, family, token hash, slug, enabled | — (token KMS-wrapped, not DEK-encrypted) | excluded capability |
  | `trusted_senders` | user, sender address, origin, confirmed_at, confirmation-token hash | — | user-scoped, not exported |
  | `inbound_messages` | status, trust, counts, timestamps, dedup hash, suggested person | raw email + summary, AAD `inbound:<id>`, in `ENCRYPTED_MODELS` | excluded staging; filed documents/collections/events ride archives |

  Trusted-sender addresses are Tier-0 personal data, like the login email. Inbox routes
  check both the path family and owning login; family/admin roles alone grant no access.
- **Abuse limits:** 50 messages/address/day via Redis (fail-open when unavailable), 200 open
  items/family and 100 per forwarding address via the database, 5 sender-confirmation
  emails/login/day, 20 trusted senders/login. Dedup keys on the Message-ID plus a hash of the raw
  bytes, so a forged message cannot suppress a later real one with the same Message-ID; a
  byte-identical redelivery is still dropped. Opening an attachment (which re-splits the stored
  email) is limited to 30 a minute per login and 60 per family (closed: 503 when the budget store
  is down), with at most two re-splits at once per API process.
  The CLI supplies no Redis client: its daily Redis limit is inactive; the pending cap remains.
  IMAP checks sizes before one-at-a-time download: oversized mail is Seen and left in place.
  Cleanup requires UIDPLUS for delete or MOVE for move; no mailbox-wide EXPUNGE or COPY+DELETE.
- **Audit/logs:** `key_unwrap` records the worker principal `inbound-mail`; actions include
  `inbound_received`, `inbound_filed`, `inbound_discarded`, `inbound_accepted`,
  `inbound_address_*`, `trusted_sender_*` (address/sender changes are security-class).
  A filing that adds records still writes exactly one `inbound_filed` row, whose reason counts
  `documents=N events=N claims=N expenses=N medications=N`; each record keeps its own canonical
  audit (`event_create`, `insurance_claim_create`/`_update`, `medical_expense_create`/`_update`,
  `supplement_create`/`_update`).
  Inbound logs contain ids, statuses, counts and exception classes, never addresses, subjects,
  display filenames or bodies, nor content-bearing tracebacks. Document-create audit reasons
  are fixed server messages with opaque UUID evidence. Sender-confirmation emails are spawned
  only after commit. The existing development console email backend prints confirmation links
  like reset links; use SMTP for real delivery.
- **Transactions/retention:** family crypto lock first, then user rows when needed, then
  inbound/item rows (processing: family → job claim → item). Receive holds the lock through
  the pending-cap check and commit; finalisation fences item/job changes, and document parsers
  refresh keys under the same lock. A new file is queued for deletion before it is written, and only the
  commit of its row takes it off the queue. Filing/discard/30-day expiry clears raw/summary
  pointers and queues the external encrypted file (`blob_deletes`) in one transaction; the
  worker deletes it after the commit and retries until it is gone. This holds for every file whose
  row is deleted or replaced.
  Dedup tombstones remain 30 more days. Account close disables the address and purges open
  shared-family mail to tombstones; sole-login families are erased after password/TOTP
  re-authentication as applicable. `POST /families/{id}/erase` collects inbound refs before
  SQL deletion and drains them post-commit. Previously taken backups age out by their policy.
- **Mail provider copies:** a mail provider that receives forwarded messages keeps its own
  copy under its own retention. Turning Email in off or dropping a webhook cannot prevent its
  receipt or delete that copy. Each installation states its own provider, policy and consent.

## Account takeover defences

**Rescue links ("this wasn't me").** `app/services/account_rescue.py`. The mail sent for a new
device, an email change or a held reset carries a link to `/secure-account#token=…`. The token
is 32 random bytes in the URL fragment, so it stays out of server logs and `Referer`, and only
its SHA-256 is stored (`account_rescue_links`). A link lives 72 hours, is single use and is
pruned 7 days after expiry. `POST /auth/rescue` admits 20 attempts an hour per network (the
`rescue` budget) and is `no-store`. The page acts only on a button press, so a mail scanner that
opens the link changes nothing.

`email_change` and `new_device` links run the secure steps: every session and PAT revoked, the
password replaced by a hash of a random secret so the known one dies, passkeys added since the
alert removed and TOTP cleared if it was enabled since then, any held reset deleted, pending
email challenges and mailed auth links retired, `account_rescued` audited. "Since the alert"
means since the earliest live `new_device` or `email_change` link at or before the redeemed one,
not a fixed clock, so a rescue redeemed days later still catches an attacker's passkey. A
recovery-phrase hold the login has is cleared when that family's key changed since the alert
(`clear_recovery_holder`, owners mailed the "replace your recovery phrase" notice): while signed
in as the owner an attacker could reissue the phrase, and that phrase would otherwise reset the
password after the rescue. Account recovery then stays off until an owner makes a new phrase in
Settings → Security. If the rescue removed a passkey or TOTP, the reset that follows is held 72
hours (see "Reset hold"), even when no passkey is left.

After the commit a rescue also ends what this login shared since the alert: document, report
(hub and emergency included) and form links, connection codes and requests, claim permissions,
invitations and emergency access grants are revoked, and scheduled report emails are paused.
`POST /auth/rescue` returns the counts as `shares_ended`; the sweep is best effort and says
`incomplete` when a step failed. It does not undo accepted connections, records already shared
to another family, or logins that already joined through an invitation.

An `email_change` link also restores the old address and marks it verified. A
`new_device` link restores the address it was mailed to when that has changed since: the
earliest live `email_change` link issued after it recorded that address (a later one holds an
attacker's own hop). Without this, an owner who redeemed the older new-device link left the
attacker's address in place, retired their own undo link and had the reset mailed to the
attacker. Passkeys and factors from before the alert stay, so a takeover cannot cost the owner
a credential they already had. After the commit a normal reset link goes to the (restored) address, and that
reset keeps its hold rule. A `reset_hold` link only cancels the hold.

`restore_email` sits in plaintext at rest, like `users.email`. An address stays reserved against
every other account while a live link can still restore it (register, pending signup, change
email, invitation account creation), and its old owner may still return to it. Redeeming a
securing link retires every link issued at or after it: a takeover can chain a second email
change, and the link for that hop lands in the attacker's mailbox. Older links stay live, so the
attacker can't use theirs to kill the owner's.

A rescue link proves an inbox and nothing more. Someone who reads the mailbox can sign the owner
out, and on an account with no second factor can then reset the password, which a reset link
already allowed. Mail subjects are "A password reset is waiting on your DossierMD account" and
"Your DossierMD password was reset".

**Passkey as a second factor.** A password alone used to sign in to a passkey-only account. Now,
when an account has a passkey and no TOTP and is not the demo, a correct password yields no
session: `/auth/opaque/login/finish` answers `PasskeyFactorChallengeOut{passkey_required, challenge}`, a signed
`passkey_factor` token with the `twofa` lifetime and jti rules, bound to `token_version`. It
appears only after a correct password, like the TOTP challenge, so it is no account oracle.
`POST /auth/passkey-factor/begin` and `/complete` run the assertion, limited to that user's
credentials, one attempt per ceremony. Failures count on the same ledger as a wrong TOTP code and
success runs the shared sign-in tail. A sign-in link only admits a password attempt, and accepting
an invitation with an existing account needs a signed-in session, so both pass through this gate.
Passkey sign-in is unchanged. Android and iOS reuse their step-up assertion adapter; a device that
can't do passkeys shows `PASSKEY_FACTOR_UNAVAILABLE`.

The same account must also present the passkey wherever a signed-in action re-checks the
password: adding or removing a passkey, minting a PAT, creating a family, move-out, leaving a
family, reissuing the recovery phrase and deleting a person. The client runs
`POST /auth/step-up/passkey/begin` with purpose `reauth` and sends the assertion with the
password; the password alone gets 400 `passkey_required`. A bulk-download or sharing receipt on
such an account comes from the passkey branch of `POST /auth/step-up`; its password branch is
refused the same way. Someone who lost every passkey resets (held 72 hours) or uses the recovery
phrase.

**Reset hold.** `app/services/password_reset_hold.py`. A reset link proves only the inbox, so every
reset made with one waits 72 hours. The reset stages the whole next credential in
`users.staged_credential` and changes nothing else: no credential write, session cut or passkey
removal. The route answers 202. A second reset swaps the staged credential and restarts the 72 hours, so the
password that will apply always gets the full notice (a late replacement cannot ride a hold about
to release; the cost is that someone with the inbox can push back the owner's own reset, which the
owner can cancel). The owner gets mail with a `reset_hold` link, a `security_reset_hold` bell
row and a banner on the Security page (`DELETE /auth/reset-hold`). Cancelling from a session needs
the current password or a passkey made before the reset was requested; a session alone, or a
newer passkey, is refused. The mailed `reset_hold` link still cancels. No cancel takes back keys a
72-hour recovery already released: `family_keys.recovery_released_at` records the release (with a
`recovery_keys_released` audit row), the owners see it on the Security page, and only a key change
clears it. A backup does not carry it, so a restored family starts without it. It cannot be
dismissed, because whoever finished the recovery could dismiss it.

**Export notice.** `security_alerts.notify_export_ordered`. When a full
copy of a family's data is ordered (`GET /export`, `GET /backup`, `GET /archive`, a
single-person archive slice included, and `POST /exports`), every owner login of that family
gets a user-scoped `security_export` bell row and a notice mail, the requester included. The
text is fixed: it names no person, no family and no kind of export. The bell rows commit with
the export, so an export whose rows cannot be written does not go out; the mail is best
effort after the commit. An inactive owner login gets neither, and a family with no person
gets the mail only (a bell row needs a person to hang on, and goes when that person is
erased). The notice can also go out for an
export that then fails after its commit. One unread row per owner, replaced on a later export. The mail is
sent at most once per owner, family, requesting login and UTC day (a fixed dedupe id, so a
repeat is neither sent nor charged again), so another login's first export that day is still
mailed. It is charged to its own `export_notice` allowance (10 a day per owner), never the
`security` one, so exports ordered from any number of logins cannot use up the mail the new
sign-in and reset alerts need. Downloading a prepared job (announced
when it was ordered) and the one-person measurements CSV send no notice. The demo account is
never told. This warns the owners of a stolen account; it does not stop the download, and a
compromised server can skip it.

The minute `release_password_reset_holds` cron applies exactly what a reset applies, then mails
the owner. It first rechecks the bindings: the user is active and not demo, and the credential and
email fingerprints still match. If one no longer matches, the row goes and nothing
applies. `password_reset_hold_cancelled` carries one fixed reason: `owner_cancelled`,
`rescue_link`, `password_changed`, `email_changed`, `account_recovered` or `binding_changed`.

Known residual: during a hold an attacker-added passkey still works for an owner who has lost
their own. A phrase-only reset cancels a hold and is immediate, with no cooling-off, because the
recovery phrase is not an inbox proof.

An account recovers with only its phrase through
`/auth/opaque/reset/start|finish` with `recovery_phrase` as the one authority. The same holder rule
applies: the phrase must open a family wrap the login is still the undisclosed
`recovery_holder_user_id` of, checked by unwrapping it on the server at start and rechecked (owner,
holder, undisclosed, same wrap) under the locks at finish. The phrase is never stored, but it does
reach the server, once (the finish never carries it), and for that moment the server can open
that family's key bundle. Every check runs at least three unwraps, so an unknown address and an
owner of up to three families take the same time. The reset applies at
once, cancels a pending hold, ends every session and mails the owner. An OPAQUE email change
sends a new OPAQUE record built for the new address with the re-authentication proof
(`opaque_rebind`); the record and the rewrapped user keys apply only when the email does, and a
credential change before the code is confirmed voids it.

**Audit evidence.** `AuditLog` carries `ip`, `client`, `subject_key` and `sink_pending`. The pure
ASGI `AuditContextMiddleware` (`app/audit/context.py`) observes each request once and
`record_audit` reads the result, so every row written during a request gets both. `ip` is set only
for a verified `client_identity`; behind an unverified proxy it stays null. `client` is a bounded
label from `derive_label`, never a raw user-agent. Worker and CLI rows leave both null.
`login_failed` and `password_reset_requested` are new, written once per admitted attempt and
committed in their own short transaction without changing the route's answer or timing shape. An
unknown address is `actor_type=system`, `actor_id="anonymous"`, and no email address reaches any
audit field. `subject_key` is an HMAC of the normalised address under the JWT secret, 32 hex
characters, written only on `login_failed`. The family and operator feeds use `AuditEntryOut`,
which has none of these fields. Backups and archives exclude `audit_logs`.

**Off-database copy.** `app/services/audit_sink.py`, optional, turned on by a bucket setting.
When enabled, `record_audit` marks each new row `sink_pending`; nothing is backfilled. The minute
`audit_sink_flush` cron copies up to 10 batches of 500 rows a run, oldest first, each as one NDJSON
object `audit/YYYY/MM/DD/<seq>-<sha256>.ndjson` written with S3 Object Lock in compliance mode
(400 days by default). The first line is `{"seq":n,"prev":"<sha256 of previous object>","count":k}`,
with `prev: ""` on the first object, and `audit_sink_chain` holds the last `seq` and hash. No SQL
transaction is open during the PUT. The run's Redis lock (120 seconds) holds a random token and is
released by a compare-and-delete, so a run that outlived it cannot free a later run's lock, and a
run starts a batch only while 80 seconds of the lock are left (a monotonic clock). Delivery is
at-least-once: a crash between the PUT and the commit sends the same rows again under a new object
with the same `seq`, so consumers dedupe on row `id` and follow `prev`. Rows carry `id, created_at, actor_type, actor_id, action, family_id,
resource, reason, ip, client, retention_class`, never `subject_key` or evidence ids. A failed PUT
leaves rows pending and counts `audit_sink_failed`. The prune keeps a pending row up to
`SINK_PENDING_GRACE_DAYS` (90) past its window, then it goes, copied or not. So someone holding the
database cannot rewrite what already left it, and they can still stop new rows from leaving.

**Detection.** `app/services/secops/audit_rules.py`, the minute `secops_audit_rules` cron, single
flight, with a 5-second statement limit per rule on PostgreSQL. A run that takes over 45 seconds
stops and leaves the rest to the next minute's. It runs whatever `DM_SECOPS_ENABLED` says, and no console mute, closure or alert cap applies to it.

| Rule | Fires on | Goes to |
|---|---|---|
| `account_failures` | 10 `login_failed` for one user in 15 minutes | operator, the account's owner |
| `ip_stuffing` | 20 distinct `subject_key` from one network in 10 minutes: IPv4 /32, IPv6 /64, the rate limiter's `network_bucket` | operator |
| `service_failures` | `count ≥ max(50, 5 × average per 10 min over the 24 hours before the window)` of `login_failed` in 10 minutes | operator |
| `reset_spike` | the same formula over `password_reset_requested` | operator |
| `sensitive_on_new_device` | any `security_hold_refused`, looking back 2 minutes | operator, the account's owner |

Group results are capped at 100; `ip_stuffing` reads at most 20,000 rows a window, newest first,
and groups them in Python. Rows have no `ip` under `client_ip_mode` `unverified_proxy`, so there
`ip_stuffing` never fires. An alert writes one `security_alert` row with reason
`rule=<id>`, and the operator gets one message for each rule that fired, with rule names and counts
only: the signed security operations webhook, and mail to `DM_SECOPS_ALERT_EMAILS`. The cool-down
is one alert per rule and key per hour in Redis, and no Redis means nothing is suppressed. The hour
starts when the alert is attempted, so a failed or refused delivery to the operator counts
`security_alert_failed` and is not retried. That mail has its own allowance (`takeover_alert`, 30 an
hour), so a long attack cannot use up the one the security operations digests need.
The owner's `account_failures` mail has its own cool-down of 24 hours per account: anyone who knows
an address can keep the failures going, and the operator still hears hourly.

**New-device hold.** `app/services/device_hold.py`. For the hour after a new-device alert a stolen
password should not be able to change the account's way back in. `require_settled_device` runs
straight after authentication on `POST /auth/change-email`, `/auth/2fa/setup`, `/auth/2fa/disable`,
`/auth/2fa/enable` (only when TOTP is already on, the recovery-code reissue),
`/auth/passkeys/register/begin`, `DELETE /auth/passkeys/{id}`, `POST /me/api-tokens` and
`POST /units/{id}/recovery-phrase` and `POST /auth/strict-tno`, and on signing out another device
(`POST /me/devices/{id}/revoke` for any device but the caller's own, and `/me/devices/revoke-all`),
so a stolen password can't sign the owner out before they answer the alert. Change-password
(`/auth/opaque/change-password/*`) is left out on purpose, so
an owner can always respond; it asks for the enrolled second factor instead (a TOTP code, or the
passkey on a passkey-only account), because an OPAQUE KE3 proves the password only. So do strict
mode, the email change and the recovery-phrase reissue. A refusal is 403 `{code:"security_hold",message,retry_after_seconds}` and the session keeps
working. One `security_hold_refused` row is written a minute per actor, since the check runs before
any rate limit.

The hold exempts a device that appeared within an hour of the account itself (the registering
install). A revoked device signing in again is new: `user_devices.reactivated_at` starts the hour,
`created_at` stays first-seen, and the registering-install exception no longer applies to it. Sign-out
revokes the calling device's row, so an ordinary sign-out and sign-in counts too. A sign-in with no
device id gets an "Unknown device" row in both session modes, so dropping the header doesn't skip the
hold. A token with no `did` at all is a legacy token and isn't held.

**Sharing step-up.** `require_sharing_auth` (`app/services/recent_auth.py`) asks for a live receipt
of purpose `sharing` before anything that hands authority outward: document, collection and
member report links, intake links, report schedules, record shares, invitations (create, graduation,
resend), connection codes, connection requests and connection accept, claim grants, break-glass grants
and link reissue, a schedule PATCH that changes `recipient_email`, a sharing-policy change that widens
it (each change audited `sharing_policy_update`, every owner gets a bell), and an edit that widens what
a scheduled report template sends (other people's schedules on it pause until their creator resumes
them). Revocation needs nothing. A
receipt comes from `POST /auth/step-up`, lasts 5 minutes, is reusable in that time, and is bound to the
purpose, family and session, so a bulk-download receipt does not satisfy sharing or the reverse.
Without one the route answers 428 and the client retries once with `X-Step-Up-Token`. The route's own
403/404 gates run first, and the proof runs before any Idempotency-Key reservation and never under a
family lock; mints with a preflight pass it as `preflight_then_prepare(prove=)`. None of these routes
exists under `/api/v1`, so a PAT cannot reach them. The gaps are tracked as issues.

**What people can see.** `GET /me/security-activity` returns a person's own rows by `actor_id`,
newest first by keyset on `(created_at, id)`, under `security_read` admission, from the closed list
`SECURITY_ACTIVITY_ACTIONS`, at most 100 a page, with the address and client. The list includes
outward shares (invitations, links, report schedules, record shares, connection requests and answers,
claim permissions, emergency access), so an owner can see what a takeover handed out. The shared demo
login always gets an empty list. No other surface shows those two fields. The creator of a link gets one `share_used` bell when it is opened: one unread row
per link (`uq_notifications_share_used_unread`), re-armed after 7 days, on content reads only, never
`/meta`, and a creator opening their own link rings it. It runs after the bytes have left, so a
failure counts `share_used_bell_failed` and never reaches the reader. `MeResponse.mfa_enrolled` drives
the prompt to add a passkey or authenticator app.

## Implementation status and known gaps

Each item below says what is built and names what is still open. Deferred work is tracked as
GitHub issues, which are the source of truth.

- **Changing a family's keys** is built (`rotate_tno_family_keys` in `app/security/rotation.py`):
  an owner starts it in the app, their device makes the new keys, and every field, document, photo
  and route is encrypted again or has its file key sealed again, whichever blob backend holds it.
  The owner gets a new recovery phrase. Field encryption uses **envelope 2.1**: each write derives
  an HKDF per-record subkey from the family key, bound to the key's slot and epoch (domain
  separation and a per-subkey nonce budget). The recovery phrase has an in-app **redemption path**: the
  phrase is checked on the device against the family's recovery wrap
  (`GET …/recovery-phrase/wrap`) and is never sent. The encrypted backup is downloadable from both clients.
  **Self-service account recovery is wired end-to-end**: `/auth/opaque/reset/start|finish` (web
  `/recover`) resets the credential of a user locked out of BOTH password and email with the
  phrase: it must unwrap a family wrap whose `FamilyKey.recovery_holder_user_id` names this login,
  be undisclosed, and the login must still own that family.
  The holder is Tier-0 policy metadata, never serialized or included in patient backups.
  Removal, leave, move-out, closure and owner demotion clear it inside the existing family-lock
  transaction, which also queues a generic replacement email to the remaining owners.
  Owner reissue names that owner; admin reissue clears any existing holder and notifies owners
  when one is cleared. Every path that hands its caller a phrase they
  hold re-authenticates first (password, plus TOTP or the passkey where the account has one):
  reissue, `POST /units` and self move-out. `POST /units` has no new-device hold. Discarded reprovisioning phrases and restored
  keys have no holder: an owner must reissue before using phrase account recovery.
  Backup restore still opens the family's keys with the phrase.
  Ownership transfer cannot assign
  a phrase the new owner never saw; a departed reissuer cannot revive the creator's old phrase.
  Recovery verifies before locking, then freezes the login's family lock set before its user
  row and rechecks authority and the exact recovery wrap. Negative verification takes no locks;
  contention during a candidate's lock returns the same 400. Reissue uses the same family lock.
  CLI restore and erasure drain committed notices before shutdown; restore explains that an owner must reissue for account recovery while backup recovery still works.
  `token_version` is bumped, and the owner is emailed a security notice. Reset and recovery return
  no session or device seeding;
  password sign-in with the new password still requires TOTP (or a 2FA recovery code) when enabled.
  On an account with no TOTP a passkey is the second factor at password sign-in, and passkey
  sign-in on its own stays a complete sign-in.
  Adding TOTP requires the current password. Adding or deleting a passkey requires the
  current password plus TOTP or a recovery code when TOTP is on, and is audited and emailed.
  Password reset and account recovery remove all passkeys (a held reset does so when it
  releases); password change and sign-out
  everywhere retain these explicitly managed credentials. A passkey registration authorized
  with a recovery code consumes it only in the successful completion transaction; cancellation
  or failed storage/verification leaves it available. Ceremony storage has bounded deadlines;
  verifier/Redis/database errors use fixed public restart copy and private class-only diagnostics.
  Passkey sign-in uses the same TOTP challenge step as password sign-in when enabled.
  Passkeys require user verification (options and both verifiers). Two-factor setup writes only
  a pending secret (ten minutes, same KMS wrap); enable promotes it. Each matched TOTP step is spent once in `totp_used_steps` with the change it authorises
  (sign-in, PAT, passkey, factor change, closure; a reuse is 400 `totp_used`), and enabling,
  reissuing recovery codes or disabling 2FA signs out every session in the same transaction,
  records a durable security notice and returns the caller's replacement session.
  Uniform errors, at least three unwraps per check and per-IP/per-email rate limits guard
  phrase guessing. The demo account is excluded. Still deferred: an optional archive outer-password
  (tracked as an issue).
- **Queued security emails hold no secret.** `email_outbox` stores a kind, the recipient address
  and display facts (a device label, the sign-in address line, a time), never a code, a link, a token
  or a text. The token of a "this wasn't me" link is made when the email leaves, and only its
  hash is stored; the link's 72 hours start then. Rows go when the email is settled, 23 hours after
  the first try, 72 hours after they were queued if none was made, or with the login (its erasure
  first tries each one that is due); they are in no backup or archive, and a restore deletes them. Emails that carry a code or a link somebody
  asked for are never queued.
- **Capability tokens are hashed at rest**, including **invitation tokens**
  (raw returned once on create/resend); Email-in address tokens retain the narrow
  KMS-wrapped display exception documented above. **JWT-secret strength** is enforced in production
  (≥256-bit). The **SSE credential** is a one-use, hash-stored,
  session-bound ticket (`POST /events/ticket`), not the access token. **RAG embeddings** are
  encrypted at rest, ranked in memory inside the boundary.
- **Token revocation**: `User.token_version` is embedded as a `tv` JWT
  claim and checked on every request; password change / reset / account-close bump it,
  invalidating all existing access + refresh tokens. **Per-device revocation is now
  layered on top**: every token-minting path resolves the calling install's
  `user_devices` row (client-minted `X-Device-Id`), tokens carry the device id as a
  `did` claim, and `/auth/refresh` rejects a revoked device — so one device can be
  signed out from Settings → Security (or `POST /auth/logout`) without killing the
  rest; a revoked device's access token ages out within its 15-minute TTL. A sign-in
  from an unknown device (or with no device id — absence can't dodge the alert)
  emails the account holder and drops a user-scoped `security` bell notification;
  passkey logins are audited/alerted identically to password logins. The
  refresh token is an opaque credential that rotates on every
  use, and presenting a spent one revokes its whole chain (`refresh_reuse`, audited, with an
  account notice). `/auth/refresh` checks the
  user (active) → `tv` → device → expiry, in that order, so a stale token from before a
  password change or a sign-out is `revoked`/`device_revoked` even when it has also
  expired, and an expired token never stamps its device. `refresh_expired` therefore
  means "otherwise valid", and it is the ONLY refusal on which the mobile clients keep
  client data: the offline snapshot and unsent queue are held for the same user's
  next sign-in; every other refusal wipes them. The one exception: a refresh token that is
  not a session credential at all, which only a phone from before server-side sessions holds,
  also gets `refresh_expired`, unchecked, because the server no longer reads such tokens.
- **Rate limiting / challenge lockout**: `AUTH_POLICIES` in `app/services/ratelimit.py`
  owns authentication admission. Login, factor and reauthentication failures share a
  first-failure-anchored 15-minute account ledger, with 2/10/30-second delays after
  5/10/20 failures; refused polls do not renew the window. Verified network admission
  precedes global admission and account lookup. Every new factor challenge carries a
  signed `jti`; a missing or expired `jti` is refused with a local 400. Atomic admission
  prevents concurrent checks overrunning five misses, and successful challenges are
  atomically single-use. Exhausted account/network/ceremony budgets answer 429;
  unavailable security storage answers 503 with `Retry-After: 5`. Admission and
  completion each have one one-second store deadline. Missing Redis configuration
  refuses staging/production startup; development tests must explicitly inject the
  in-memory admission policy. `redis=None` alone is never an authentication bypass.
  Failed verifies are audited; the fifth challenge miss triggers one best-effort security
  email. Confirmed completion precedes credential locks and session issuance. Under the
  credential lock, sign-in rechecks the password, factor secret and token version, then
  consumes only its still-present recovery hash. Another operation consuming a different
  recovery code does not expire the challenge; reuse of the same code is a local 400
  `invalid code`, never a session rejection. Unrelated general rate-limit callers retain
  their existing fail-open behavior.
  Per-IP refusals do not
  write verification audit rows. There is no general account
  lockout. Network limits consume the memoized identity via `network_rate_limit`;
  IPv4 /32 and IPv6 /64 networks (mapped IPv4 normalized) become opaque, versioned
  HMAC keys using a purpose-separated signing-secret derivation. No raw network address
  enters these Redis keys or routine patient request logs. Unavailable identity omits only this
  dimension; account/token/global controls remain. Known limitation: global admission
  and account admission are still two separate controls, not one. KMS retains its
  internal transport-peer audit for wraps/unwraps; those are service peers, never
  patient identity.
- **Personal access tokens** require the current password plus TOTP or a recovery code
  when enabled to mint. Minting is per-user throttled, audited, emailed and shown in the
  user's security bell. Omitted expiry defaults to 90 days; only explicit null requests
  no expiry. Password change/reset/recovery, account closure and either email-change
  path revoke all PATs. `DELETE /me/api-tokens` also revokes all of the caller's PATs.
  Sign out everywhere ends every session but keeps PATs;
  revoke them in Settings → Advanced → Developer on web or
  Settings → Advanced → API keys on Android and iOS.
  Individual device sign-out also keeps PATs.
- **AI-assistant connector tokens and OAuth** (off by default behind the `mcp_connector` flag). Three bearer prefixes, one table (`mcp_tokens`), each stored as its
  SHA-256 digest and shown once: `dmc_` (a connector token the patient mints in Settings → AI
  assistants, 30/90/365 days), `dma_` (an OAuth access token, 60 minutes) and `dmr_` (an OAuth
  refresh token, 30 days, rotated on every use). They work only on the patient MCP endpoint
  (`app/services/mcp_connector/tokens.py resolve`); `/api/v1` accepts only `dmk_` PATs and a
  session route only a session, so neither credential can stand in for the other. Every use
  re-checks the token and its grant, an active non-demo login, live membership of the grant's
  one family, and the `public_api` and `mcp_connector` policies; write is downscoped as soon as
  the login's role can no longer write, and leaving the family makes the token inert for good (a
  membership newer than the grant, i.e. a rejoin, never revives it). Minting and approving a
  hosted assistant are outward shares, so both need the recent-auth `sharing` proof (428
  otherwise) and both policies the resolver checks; a viewer can grant read only. DossierMD is the OAuth 2.1 authorization
  server (`/api/v1/oauth/*`, discovery at the root `/.well-known/oauth-*`): public clients
  only (dynamic registration or an https client ID metadata document: resolved once through
  `net_guard.resolve_public_url`, every answer public, the connection pinned to that address
  with TLS still checking the host name (`app/services/pinned_http.py`), redirects off, 64 KiB,
  5 s, at most 8 fetches per process and never inside a database transaction), PKCE S256 and the
  RFC 8707 `resource` mandatory, and a redirect URI must match a registered one exactly before
  anything is redirected. Redirect URIs and client id URLs must read one way to every parser
  (printable ASCII, no backslash, user info or fragment, and the URL rebuilt from its parts must
  equal the input). The consent page shows the redirect host beside the client's self-declared
  name. Pending requests (600 s) and codes (60 s, single use, stored by digest) live in Redis;
  without it these answer 503 `security_store_unavailable`. A refresh token presented after it
  was rotated revokes its grant (`mcp_refresh_reuse`), and every rotation ends the grant's
  earlier access token, so a grant holds one live access token at a time (a stolen access token
  still works until the next refresh or its hour runs out). Each approval, under its own
  `sharing` proof, makes a grant of its own, never a shared one: the access approved for one
  sign-in, its reuse detection and its sign-out never touch another sign-in of the same
  assistant. `authorize` never
  redirects an error to the client: anyone can register a redirect URI, so every refusal is
  DossierMD's own 400 page and only the consent page's explicit Allow or deny returns to the
  client. The anonymous routes take closed per-network budgets before any lookup, separate for
  token and revoke, for authorize and registration, and for discovery, so one kind of traffic
  cannot starve another; the global budget is charged only when a client, code or refresh token
  matches nothing, and a matched but expired, revoked or reused refresh token keeps its
  `invalid_grant` whatever that budget says. Registration and authorize, which create a client row, fetch a client
  metadata document or park a consent, also spend a separate instance-wide budget (600/minute)
  before that work; token, revoke and discovery never spend it. Grants follow the PAT rule: every path
  that revokes PATs (password change/reset/recovery, both email changes, account closure,
  `DELETE /me/api-tokens`, secops secure account) ends every grant and token of the login too,
  audited as one `mcp_grant_revoke` count row; sign out everywhere keeps them. Audit rows name
  ids and fixed kinds only, never a client name or URI. The daily retention sweep deletes a
  token 30 days after it was revoked, rotated or expired, a revoked grant (with its tokens)
  30 days after revocation, and a grant left with no token once it is 30 days old; a refresh token replayed after its row is gone is just an unknown
  token, so reuse detection lasts 30 days after rotation.
- **Email verification** — **done** (`DM_EMAIL_VERIFICATION`, default on): signup and
  email change are verify-first. `register` and `change-email` answer an identical `202`
  whether or not the address is taken; an account is created, or its new sign-in address
  applied, only after a 6-digit code or emailed link proves the inbox
  (`app/services/email_verification.py`; codes stored as an HMAC keyed off the JWT secret,
  links as SHA-256). A resend keeps the replaced code and link until the mail server accepts
  the new ones, never past their own 30 minutes and on one shared attempt count. Taken change targets still get a pending challenge, whose code is
  never sent, so `/me.pending_email` cannot reveal account existence. Completed address
  changes freeze the complete sorted family set before challenge/user/membership writes,
  revoke PATs, invalidate sessions and clear/audit pending elevations in every family;
  membership/profile publication follows commit. Merely proving the existing address
  leaves pending roles in place. Verify codes are
  bound to the address they were issued for; an immediate off-switch change discards
  pending challenges. Every reset link has a
  single-use `password_reset_authorities` row holding only the token's SHA-256 and its
  account bindings; a link to a since-changed address (or any other changed binding) is
  refused with 400 `reset_invalid` and changes nothing. A successful reset issues no
  session and, in one locked transaction, signs out every session, revokes PATs and
  removes passkeys, unless the account holds a passkey and no TOTP, when the
  same steps wait 72 hours ("Account takeover defences"). Anything that relies
  on the address as identity goes through `trusted_email()` (superuser promotion, invite
  acceptance, digests; future breach/step-up mail). Security tripwires still go to the
  current address. Invite-created accounts start **unverified**: the inviter also holds
  the raw invite token, so it is not inbox proof; invited members verify once.
  With the switch OFF (no SMTP), instant flows — and the existence
  oracle — return; production and staging refuse to start with it on unless
  `DM_EMAIL_BACKEND=smtp` and `DM_SMTP_HOST` is set. Signup confirmation by code or link
  also requires the signup password, checked against the payload's Argon2 hash, so an
  owner cannot confirm a later registrant's password. Targeted signup lockout remains:
  later requests can supersede a pending signup or spend its per-address register limit.
  Accepted as a targeted nuisance; both levers and recovery are tracked as an
  issue.
- **Security response headers** are now set (`SecurityHeadersMiddleware`: nosniff,
  X-Frame-Options, Referrer-Policy; a `sandbox` CSP on public file responses; the SPA
  build injects a page CSP). Public share/report links serve a strict safelist
  (active types forced to download) and store their tokens **hashed at rest**.
- **A physician report link discloses its creator's account time zone, deliberately.**
  `measurement_window.tz` is the IANA zone the link's measurement dates were resolved in — the
  creator's account zone, who may be a caregiver rather than the patient — because the report
  labels its period in that zone ("10 Oct – 16 Oct · Asia/Kathmandu"); without it a reader
  elsewhere would see the wrong dates for the readings it holds. A blank or invalid
  stored zone falls back to UTC, marked `assumed_utc`, never an error.
- **Tier-2 (`exclude_from_processing`) is enforced on every egress** — RAG, propagation,
  manual sharing, AND the physician report builder (`report_share.py` / `hereditary.py`)
  all exclude it. Treat any new export/egress path the same way. Two outward exceptions exist: a
  break-glass release whose grant includes private records and documents, and the emergency card,
  which a family member prints or shares from the app; the app says on screen first when it holds
  private entries.
- Operator-supplied **import URLs are SSRF-guarded** (`app/services/net_guard.py`,
  redirects disabled, private/loopback/metadata addresses blocked) and local-file paths
  are CLI-only.
- An optional **outer archive password** on backups for defense-in-depth, and a
  full-instance backup (users + memberships), see `devdocs/docs/how-to/self-hosting/back-up-and-restore.md`.
- **Polar deregistration on disconnect** is not implemented (an accepted gap). Disconnecting Polar deletes our `Integration` row and its encrypted
  tokens, but the person stays registered with our AccessLink client and the grant is
  not revoked at Polar (tracked as an issue).

**Record explanations use a stricter destination policy on both plaintext hops.**
The API/worker-to-sidecar and sidecar-to-model calls each require an explicit operator
origin allowlist, reject unresolved/public/mixed/unsafe DNS answers, and pin the TCP
connection to the validated address while preserving the original Host and verified TLS
SNI. Neither proxies, redirects nor hidden retries are supported. The sidecar still uses
`_chat_auth_headers` against the original provider URL. Missing policy/profile/tokenizer
means basic details; failed attempted inference is a safe closed failure. Input and output
bytes and the total attempt lifetime are bounded; errors never echo provider/source content.
Only selected evidence leaves the crypto boundary. Model provenance belongs inside the
encrypted result alongside citations; patient capabilities reveal no origins or model details.

Record-explanation lifecycle metrics contain only closed source-kind/reason enums and a literal
metric version. Transaction outcomes are delivered after root commit; rollback, retry and close
cannot emit abandoned observations. No member/source identifiers, terms, source text, questions,
model aliases/digests or imported provenance are metric dimensions. The web's persistent family
provider clears only explanation-owned query/mutation data at account/family/local-wipe boundaries
and cancels late reads even when the reader is closed. Demo seeding creates encrypted synthetic
basic results without changing flags; demo writes remain denied and GET cannot enqueue inference.

## Restricted document extraction runner

Document text/OCR, optional page rasters, protection probes and upload preparation use the private authenticated parser broker,
never a same-host document subprocess or an in-process fallback. The authorized document or
message supplies the family UUID. Admission happens before document blob loading/decryption;
inline callers use immediate admission because their existing transaction can hold the family
lock through execution. Missing infrastructure and disabled parsing fail closed; originals
remain downloadable under the existing authorization and malware policy.

The dedicated runner host has no application DB/KMS/cloud credentials or patient blob mounts.
Its single broker controller authenticates before body reads, reserves one job per family and
two per runner, and bounds pending metadata to ten per family/100 total. A server-issued UUID
binds execution, cancellation and installation-labelled recovery to the same container/cgroup.
Each job is a fresh immutable-image container with a remapped non-root host UID, no network,
no capabilities, no-new-privileges, read-only root, no host/secret/engine mounts, one 256 MiB
writable tmpfs, no shared-memory tmpfs, 2 GiB memory/address space, 32 PIDs, one CPU/native
thread, 60 s aggregate CPU and at most 120 s wall time including transfer. Parent Linux
processes become non-dumpable in `app.__init__`, before settings/key imports.

The versioned binary framing checks lengths before reads/retention and metadata before JSON
parsing (64 KiB, depth eight, closed keys). Extraction text is capped at 4 MiB; the complete
coverage/text/raster stream is capped at 16 MiB and requires terminal success. Parser chatter
is discarded, and refusals contain fixed codes/messages only. Slots stay owned until complete
job-tree cleanup is acknowledged; uncertain cleanup stops admission.

Before enabling it, check the actual UID mapping, cgroup limits/counters, mount/network/access
attempts and cancel/restart cleanup against the image you run. Preparation expands only explicit top-level
ZIPs, caps raw results at 100 MiB and wire output at 113 MiB, and requires terminal success
before storage. HTTP uploads release dependency transactions before queueing, then recheck
session/device/PAT/membership/target authority under the family lock after job cleanup.
GPS route imports (GPX/TCX/FIT) use the same runner after warm scanning. Admission precedes
upload reads, and session/write membership/target/exercise-feature authority is reloaded
under the family lock after cleanup. XML is streamed once with depth 64, 1 MiB element
text/attribute admission and 100,000 point starts, including unusable coordinates. FIT
guards the SDK's message and developer-definition containers before retention, discards
unused messages and streams HR interpolation. Overflow refuses the whole import. The
parent validates a closed route envelope and at most 100,000 bounded finite point records
in binary frames within the existing 16 MiB result budget before any clinical write.
Patient health-file imports (both preview and legacy one-shot) use the same restricted
runner for all seven providers, byte-based format detection and BP/steps aggregation.
Selected health ZIP members stream from the shared admitted inventory and decoder under
the configured/100 MiB aggregate ceiling; document materialization stays capped at 25 MiB.
CSV columns/cells/logical rows, XML depth/text/tokens and JSON depth/decoded strings are
admitted before parser allocation. Samples, retained row errors and pending BP/daily-step
slots share a 20,000-slot budget. A stopped prefix carries an explicit uncounted-tail
warning; structural overflow refuses atomically. Closed per-record result framing admits
counts, keys, finite values and UTF-8 strings before parent expansion within 16 MiB.
Admission precedes upload reads; after cleanup, current session/device/write membership,
target person, feature and legacy source ownership are rechecked under crypto locks before
existing dedup/staging/writes. These source/host checks do not establish runtime isolation.
Document candidates, stored-candidate review and optional second-reader coercion use closed
runner operations at every document/inbound consumer. Text admission is 4 MiB UTF-8 with
64 KiB context lines; deterministic and merged candidates share a 2,000-row ceiling.
Optional model/stored JSON is limited to 200,000 raw bytes, depth eight, closed flat rows,
finite scalars and 64 KiB strings before expansion. Corrupt optional data is discarded
without losing deterministic candidates. Model responses stream with identity encoding;
compressed responses are discarded before decompression. One source index supplies context,
dates and provenance. Imported HTML stripping is linear and CDA uses the bounded XML target.

Voice member resolution and n-best parsing also run in the restricted image. Each hypothesis
is admitted at 16 KiB before normalization; primary plus four nonblank alternatives share one
job. The public five-alternative request remains accepted. Numerical tokens are limited to
64 characters, and non-finite or over-budget numerical input returns unknown/unavailable,
without LLM rescue. Optional LLM hints return through the same closed voice operation for
quantity validation. The pure supplement classifier retains its web/Android twin rules.
The wire carries aware time plus calendar-zone identity, no callback or application objects.
Parent result validation checks the closed result, bounded strings/counts and submitted UUID
vocabulary within the existing 16 MiB wire ceiling. Callers holding transactions use immediate
admission; reservations are released between stages and document authority/key fences still
run before persistence. Voice apply authority checks remain in the parent.

MIME/ICS and image/DICOM preview have their own hardening, described with those features.


### Original-file preview and save boundary

File identification is separate from scan approval. Missing or unknown scan verdicts are unavailable;
only explicitly approved files may be saved or shared. The uploader's matching pending local copy
can be previewed using the same inert policy, without external save/share. Scanner refusal
remains server-owned. A typed `private_source` refusal is distinct from pending/removed scan answers.

Original bytes and display labels are preserved. Saved files and archive targets use a full opaque
UUID and a closed format suffix; unsupported/active originals use `.bin` and octet-stream. Known
export producers retain ZIP, encrypted ENC, CSV, JSON, Markdown or PDF via fixed adapters. These
names do not disinfect bytes or remove PDF actions from an independently chosen external app.

The web app paints PDF pages with pdf.js in a worker, from its own origin and under the page's CSP;
a file's scripts, links, forms' actions and attachments never run, and its fonts are drawn as shapes
instead of being handed to the browser. A PDF that can't be read shows “This file cannot be
previewed. Download it to open it with a compatible app.” Offline archive PDF frames use an empty
sandbox and no-referrer, where most browsers show nothing but the download. Native PDF previews
paint pages using PdfRenderer/CoreGraphics without interactive actions. Downloading
never automatically opens an external viewer. Word/CDA prose is restricted to text and safe prose
tags; images and DICOM are byte-validated before decoding.

The offline viewer requires version-1 file-policy metadata before embedding. Old archives with an
approved passive path may still download, but are never preview-promoted from MIME/suffix alone.
Unsafe or contradictory legacy paths are not clickable: import and export again to create safe links.
The original bytes remain on disk and the archive's importable data remains authoritative. EML,
DOCX, RTF, CDA and text are download-only under file://; no network or sibling-file fetch is added.

### Output encoding at each format boundary

`app/services/output_encoding.py` holds four separate encoders, each applied where bytes leave in
that format. None of them grants access, changes a type or widens inline/attachment: the
file-safety policy above has already decided those.

- **ZIP entries.** `ZipEntries` is the only writer of patient-data ZIP members (collections,
  portable archives with their viewer shards and previews, encrypted backups). One instance per
  archive owns its name namespace. Generated paths (`manifest.json`, `data/<key>.json`,
  `documents/<member>/<document>.<suffix>`, `documents/<uuid>.bin` in a backup) are refused,
  never renamed, unless already canonical; a flat name is NFC, separator/control-free, bounded to
  180 UTF-8 bytes, never a Windows device name, and unique under case folding. Backup member
  paths and ciphertext are byte-for-byte unchanged, and historical backups and archives still
  restore and import.
- **Download names.** Every outbound Content-Disposition is one ASCII value with a quoted ASCII
  fallback and an RFC 5987 `filename*=UTF-8''…` parameter. Raw files keep their opaque UUID +
  approved suffix; archive, backup and CSV downloads use the producer's own fixed name, never
  stored row metadata. No control character, quote or CR/LF can reach the header.
- **Markup text.** Generated XHTML/HTML (the FHIR narrative `div`, the archive `index.html`
  title, the web CDA preview and the printed emergency card) escapes each value once with
  `markup_text` (web twin `escapeMarkupText`); scalars XML forbids become U+FFFD. JSON keeps the
  original strings, and viewer shards keep their single classic-script envelope with `</` and
  `<!--` contained. Rich Word/CDA HTML is still sanitised separately.
- **CSV cells.** The measurement CSV prefixes one apostrophe to a string cell whose first
  character after leading whitespace/controls is `=`, `+`, `-` or `@`, on both the raw-row and
  the compacted-chunk path; numeric readings, including negatives, stay numbers. This is a
  spreadsheet presentation transform: the portable archive's JSON remains the lossless copy, and
  re-import does not strip apostrophes.

Two source gates guard against new bypasses of these encoders. They match known syntactic
patterns; they are not a proof about dynamically built code. `tests/test_format_encoding_inventory.py`
(Python) flags: ZIP write constructors outside the three reviewed owners and any ZIP write or
archive use outside `ZipEntries` (also `shutil.make_archive`); Content-Disposition set as a dict key
(literal, bytes or a named constant), a subscript, an `append`/`setdefault` call (also raw header
tuples) or a `FileResponse` filename, unless `content_disposition` builds the value; `HTMLResponse`
and any response with an HTML/SVG `media_type`; f-strings, `+`, `%`, `.format` and `"".join` that put
a non-constant value next to a markup tag without `markup_text`; CSV writers, `to_csv` and CSV
responses outside the registered producer, and any `writerow` that does not wrap each cell in
`csv_cell`. `frontendEncodingViolations` in `web/src/lib/outputEncoding.test.ts` (browser code in
web, admin, viewer, shared and the archive scripts) flags `dangerouslySetInnerHTML`/`srcDoc`, any
assignment to `innerHTML`/`outerHTML`/`srcdoc`, sink attributes and inline handlers via
`setAttribute`, sink properties in object literals, `insertAdjacentHTML`, `createContextualFragment`,
`document.write` and HTML/SVG `Blob`s, outside the two registered producers (one sink each).
