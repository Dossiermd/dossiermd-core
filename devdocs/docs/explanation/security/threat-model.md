---
title: "Threat model and design limits"
sidebar_label: "Threat model"
sidebar_position: 5
description: "What each kind of attacker can and cannot read in DossierMD, the mechanism behind each answer, and the trade-offs the design accepts on purpose."
---

# Threat model and design limits

This page lists who might try to read data in a DossierMD installation, what each of them can and cannot read, and which mechanism decides it. It ends with the limits the design accepts on purpose. It assumes the [encryption model](encryption-model.md) and the [data tiers](data-tiers.md).

Many answers depend on the family's custody mode ([the encryption model](encryption-model.md)). A **legacy family**, created while the server ran `DM_TNO_MODE=compat`, has its key wrapped by the master key. A **zero-standing-key family**, created under `DM_TNO_MODE=enforce` (the setting `.env.example` and `docker-compose.yml` ship, and the one production startup requires), has no key stored on the server; its members' apps hand keys to the server for each request. Where the answer differs, the page says so.

The model covers the DossierMD software as you run it. Transport security (HTTPS), the host operating system, the database server's own access control and physical security belong to whoever operates the installation.

## What is being protected

| Asset | Where it lives | Protected by |
| --- | --- | --- |
| Medical content (Tier 1) and private items (Tier 2) | PostgreSQL columns and the file store, as ciphertext | the family DEK (legacy); `DK_Standard` and `DK_Private` (zero-standing-key) |
| Operational metadata (Tier 0) | PostgreSQL, in plaintext | database access control only |
| The master key | the `kms` container or the API process, depending on `DM_KMS_BACKEND` | process and network isolation |
| Family DEKs, legacy | `family_keys`, wrapped twice | the master key, and the recovery key |
| Family keys, zero-standing-key | each member's copy wrapped to that login's key pair; one copy under the recovery key; standard keys in the 72-hour escrow, where it runs | the member's password, through OPAQUE; the recovery phrase; the escrow's seed and 72-hour wait |
| Recovery phrases | with the people who saved them; never stored on the server, though the server sees one when it makes it (legacy families, a reissue) or when someone restores with it or checks a legacy family's phrase (a zero-standing-key family's phrase is checked on the device) | Argon2id; 144 bits of entropy for a phrase made on the device at sign-up, 256 bits for a BIP39 phrase the server makes |
| Passwords | `users.password_hash` (legacy sign-in); an OPAQUE record, from which the password cannot be recovered without the server's OPRF key (OPAQUE sign-in) | Argon2id; the OPRF key, derived from the master key in the key service |
| TOTP secrets, Email-in tokens and health-connector credentials | PostgreSQL, wrapped | the master key |
| Share links and other capability tokens | PostgreSQL, as SHA-256 digests | the raw token is shown once and never stored |
| The audit trail | PostgreSQL, optionally copied off the database | database access control; Object Lock on the copy |

## Where plaintext exists

The diagram shows the parts of an installation that handle health data. The list after it says which of them see plaintext.

```mermaid
flowchart LR
  C["Apps and browsers"] <--> API["API and worker"]
  API <--> AI["AI containers (optional)"]
  API <--> PR["Parser runner"]
  API <--> K["Key service"]
  API <--> DB[("PostgreSQL")]
  API <--> FS[("File store")]
  DB --> BK["Family backups"]
```

- **Plaintext exists** in the apps (on screen, in the phones' encrypted offline snapshot), in the API and worker while a request or job is running, in the parser runner while it reads a document, and in the AI containers when AI features are on.
- **Only ciphertext and Tier 0** exist in PostgreSQL, the file store and family backups. That includes a finished portable archive waiting up to 24 hours for download and an uploaded archive waiting to be imported: both are encrypted under the family's key (see [Backups, restore and erasure](backup-and-erasure-safeguards.md#the-portable-archive-and-the-readable-export)).
- **The master key** exists only in the key service (with the default Compose setup). The AI containers and the parser runner hold no keys and cannot reach the key service.

## Actors

The table gives the short answer for each actor. The sections after it give the mechanism and the caveats.

To combine compromises and see the result for each kind of data, use [What an attacker gets](what-an-attacker-gets.mdx).

| Actor | Can read | Cannot read |
| --- | --- | --- |
| Outside attacker, no account | public pages; content behind a share link they obtain | any family's data without a credential or link |
| User of another family | their own family | other families' data |
| Viewer in the same family | the family's records, including private items; can export them | journals not shared with the family, and the journal of a person with no login; other logins' Inbox items |
| Member, admin or owner in the same family | as a viewer, plus they can change data; admins and owners can download backups and see a reissued recovery phrase | journals not shared with the family; other logins' Inbox items |
| Holder of a stolen phone | what the app shows once unlocked, and its offline snapshot on that device | the offline snapshot copied to any other device |
| Attacker running code in the API | legacy: anything the API can unwrap, one family at a time, while they keep access; zero-standing-key: the keys members' requests, tokens and jobs hand the server while they keep access, plus metadata and connector credentials | the master key, when the key service is used; a zero-standing-key family that nobody uses while they have access |
| Malicious or compelled operator | legacy: everything stored, including private items; zero-standing-key: metadata at any time, and content whenever a key reaches the server or the escrow is opened | recovery phrases, which are never stored |
| Database-only leak | Tier 0 metadata, and IP addresses in device and audit rows | Tier 1 and Tier 2 content, including archives waiting for download or import |
| Family backup leak | Tier 0 metadata in the manifest | Tier 1 and Tier 2 content, without the recovery phrase |

### Outside attacker

Every family route requires an authenticated session whose login is a member of the family in the URL path, checked on each request ([`require_family_access`](gh:app/deps.py#require_family_access)). Authentication, rate limits, factors and session handling are covered in [Authentication, sessions and account recovery](authentication-and-sessions.md).

The unauthenticated surface is the set of capability links: report links, document links, intake forms, emergency releases. Each is a random token stored only as a SHA-256 digest ([`hash_token`](gh:app/services/share_link.py#hash_token), [ADR-0009](/adr/0009-capability-tokens-stored-hashed)), so a database read yields no working link. Public responses are `no-store` and serve active file types only as downloads. Someone who obtains a link can read what the link was made to show, until it expires or is revoked. Private items are never in a link, with the one break-glass exception described in [Data tiers](data-tiers.md#the-exception-emergency-access). See [Sharing, invitations and capability links](sharing-and-links.md).

### User of another family

Membership is checked against the family id in the path, never against a resource id the caller supplies alone, so a guessed record id from another family is refused. A refused cross-family request answers 403.

Even if a bug let another family's ciphertext into a response path, it would not decrypt. Each field's associated data and HKDF subkey bind it to its own family and row, and the server opens only the caller's family key. Data shared deliberately between connected families is re-encrypted under the recipient family's own key through a per-share key, so no family holds another's DEK.

### Members of the same family

The family is the encryption boundary ([ADR-0003](/adr/0003-family-as-the-tenancy-boundary)). Everyone in one family shares its keys, so separation between members is access control, not cryptography. The exception is the written text of a claimed person's journal in a zero-standing-key family, which their own app encrypts under a key only it holds, unless the author shares the journal with the family.

| Role | Reads | Writes | Notable extras |
| --- | --- | --- | --- |
| `viewer` | all family data shown in the app | nothing | can download the readable export and the portable archive |
| `member` | as viewer | health data; can add and edit people | |
| `admin` | as viewer | as member, plus removing people, invitations, connections and settings | downloads the encrypted backup; can reissue the recovery phrase and sees the new one |
| `owner` | as viewer | everything | can erase the family; account recovery trusts only a phrase an owner holds |

Roles are enforced by `require_family_access`, `require_family_member` and `require_family_admin` in [`app/deps.py`](gh:app/deps.py), and family erasure by `require_family_owner` ([`app/api/family_erase.py`](gh:app/api/family_erase.py)).

Two kinds of data are not visible to the whole family:

- **Journals.** Once a person has their own login, their journal is readable only by them unless they share it with the family ([`journal_access_allowed`](gh:app/services/journal.py)). The portable archive applies the same rule, and journals are never part of a report or the readable export.
- **Inbox items** from forwarded email belong to the login whose address received them.

"Keep private" does **not** hide an item from other members. It keeps the item out of automated processing and outward sharing.

When a person is removed or leaves, the server stops answering their requests for that family at once. It cannot take back what they already saw or exported, and their phone's offline snapshot is deleted the next time the app reaches the server and sees the family gone. In a legacy family they never held the DEK, because it does not leave the server; if they could have seen the recovery phrase and had a backup, reissue the phrase or rotate the DEK ([Rotate a family's data key](../../how-to/self-hosting/rotate-a-family-key.md)). In a zero-standing-key family their apps held the family keys, and there is no rotation: a former member who kept those keys and later obtains the ciphertext, from a database copy or a backup, can read it.

### Stolen or lost phone

The Android and iOS apps keep an encrypted offline snapshot so they work without a connection. It is sealed under an AES-256 key protected by the device's secure key store: on Android a non-exportable Keystore key (StrongBox where available) wraps it, and on iOS it is a Keychain item that is never migrated to another device. A copied file or a cloud backup of the phone cannot be opened on another device. The key does not require the user to authenticate, because background sync must run unattended; the app's own lock (biometric or PIN) gates the screens. Someone who can get past the phone's lock screen, or run code as the app, can read what the app can read. For a zero-standing-key family that includes the family keys, which both apps keep under a device key with no user authentication so background sync can use them, unless the app lock is on, in which case they are sealed under it ([Family keys on the device](devices-and-offline-data.md#family-keys-on-the-device)).

The account holder can sign the device out from another device. Its refresh token then stops working, its access token ages out within its lifetime, and on its next contact the app wipes its offline data. Details are in [Devices and offline data on phones](devices-and-offline-data.md).

### Attacker running code in the API

This is the hardest case for any system that processes data on the server. An attacker who achieves code execution in the API process becomes the API: it must decrypt to serve users, so the attacker can decrypt too. The design aims to make that compromise yield less, and to make it noisy. Operating the key service is covered in [Keep the master key in the KMS sidecar](../../how-to/self-hosting/run-the-kms-sidecar.md).

- **No master key in the API.** With the key service (the Compose default), the API holds a token that can request unwraps, not the master key. The attacker can read families only while they keep access, and only by asking for each family's key.
- **Wide sweeps are noisy.** The key service logs a critical alert when the number of distinct families the API unwraps in a short window passes a configurable threshold (`DM_KMS_API_SPREAD_ALERT`). An opt-in `DM_KMS_API_SPREAD_LIMIT` refuses new families past a second threshold. If the operator lists canary families that nobody uses (`DM_KMS_CANARY_FAMILIES`), any unwrap of one raises an alert. The service also caps unwraps per family per minute. These run in the key service process, which the attacker does not control. With `DM_KMS_WORKER_TOKEN` set, as Compose does, the API and worker present different tokens, so the service can tell them apart.
- **Parsing is isolated.** Untrusted documents are parsed in a restricted runner with no database, keys or network ([Uploaded files, parsing and malware scanning](files-and-scanning.md)). A parser bug lands in a process that holds nothing.
- **Hardened containers.** In Compose, the API, worker and key service run with a read-only root filesystem, no Linux capabilities and no privilege escalation, and the API and worker log `security.unexpected_exec` when they start a process they never start by design. They log `security.tripwire` on four more signs of foreign code: a lookup, connection or datagram for a host the product does not use, code built from text, a native library from outside the interpreter's directories, and a read of a file that holds secrets. Both run inside the process they watch, so they catch common payloads and not an attacker who avoids the watched calls.

For a zero-standing-key family the key service refuses family keys altogether, so the attacker cannot ask for one. They collect instead whatever keys arrive while they are in place: the grant on each member's request, the keys inside a token being used, and the tickets of queued jobs (up to 30 minutes each). A family whose members do nothing during that time stays closed to them, apart from its metadata and its connector credentials. They can also ask the key service to evaluate password guesses against the OPAQUE records, one call per guess. After such a compromise, `python -m app.cli revoke-active-tno-window` revokes the tokens, emergency shares, graduation links and escrow of every family opened in the window; it cannot take back keys already copied ([Operator command line](../../reference/cli.md)).

What this does not do: it does not stop an attacker who is patient, who works through the worker (whose jobs legitimately touch every family), or who has shell access to the host. Alerts help only if the key service's logs are forwarded somewhere the attacker cannot reach. With `DM_KMS_BACKEND=local`, the master key is in the API's memory and none of the key service's protections apply.

### Malicious or compelled operator

The operator is whoever controls the server: the master key, the database and the shell. For a self-hosted installation, that is the self-hoster. For a hosted service, it is the provider.

In a legacy family an operator can read everything, including private items. `python -m app.cli export --family <id>` produces a decrypted copy; anyone with the master key and a database dump can decrypt every field.

In a zero-standing-key family the operator holds no key that opens content between requests, and the export command runs only with the family's recovery phrase. They still read its Tier 0 metadata, and they control the code that receives each member's keys: a modified server can keep them. An operator who runs the 72-hour recovery service holds its seed, which with the stored escrow opens a family's standard keys (not `DK_Private`) without the wait. Connector credentials stay readable, so the server can keep fetching a vendor's data. CLI unwraps are attributed to the `cli` worker identity in the audit log, but the operator controls that log too. The optional off-database audit copy, written with S3 Object Lock in compliance mode, means rows that have already left cannot be rewritten later; it does not stop an operator from switching it off.

The **operator console** is narrower than shell access. It is a separate application with a separate account table and token realm, it receives no family keys, and its actions are audited ([ADR-0014](/adr/0014-separate-operator-console-and-realm), [What an operator can see and do](operator-access.md)). It limits what a console account can do. It does not limit the person who runs the server.

An operator who is legally compelled to produce a legacy family's data can produce it. DossierMD has no technical measure against that: it is the direct consequence of [server-held keys](encryption-model.md#why-the-server-holds-the-keys). For a zero-standing-key family, an operator compelled to change the server, or to wait for the members to use it, can produce what reaches the server from then on. A person for whom this matters should run their own installation, or not record that data.

### Database-only leak

Someone who obtains a copy of the PostgreSQL database, and nothing else, can read:

- all Tier 0 columns: people's names and birth dates, login email addresses, record types and dates, measurement types and times, document file names and tags, which items are private (a zero-standing-key family stores people's names and file names encrypted, though not login display names) (see the [Data tier reference](../../reference/data-tiers.md#plaintext-tier-0-columns)),
- the audit log's metadata, and IP addresses stored on device records and verified audit rows,
- for legacy sign-in, Argon2id password hashes, against which they can try offline guesses. A guessed password lets them sign in to the live service if no second factor is set; it does not decrypt anything by itself. For OPAQUE sign-in the database holds a record that cannot be tested against a guess without the key service's OPRF key.

They cannot read:

- Tier 1 or Tier 2 content, because legacy DEKs are wrapped and the master key is not in the database, and zero-standing-key families' keys are wrapped under keys the server does not store,
- recovery phrases, because the recovery wraps need a 24-word phrase run through Argon2id, and guessing 144 bits of entropy (or 256 for a BIP39 phrase) is not feasible,
- working share links, because only digests are stored,
- TOTP secrets or Email-in address tokens, which are wrapped by the master key,
- search vectors, which are encrypted like the text they index.

A database leak **together with** the master key is a full compromise of legacy families. For a zero-standing-key family it lets the attacker test password guesses offline, at the cost of one Argon2id derivation (19 MiB) per guess, and a guessed password opens that login's family. A login that set a Client Secret Key is not exposed this way. Keep database backups and the master key apart.

### Backup-only leak

| What leaked | What it reveals |
| --- | --- |
| An encrypted family backup | Tier 0 columns in its manifest. Medical content needs that family's recovery phrase. |
| An encrypted family backup and its recovery phrase | everything in that backup |
| A portable archive without a passphrase | everything in it, in plaintext, by design |
| A portable archive with a passphrase | nothing without the passphrase; Argon2id slows guessing, so the passphrase's strength decides |
| An installation backup | nothing without the custody private key |
| A raw database dump made by the operator | the same as a database-only leak |

### Leaked recovery phrase

A recovery phrase is a bearer secret for its family. With a backup of that family it opens the backup. In a zero-standing-key family it opens both the standard and the private key, so with a database copy it opens everything. With the email address of the owner who holds it, it can reset that owner's password through account recovery (in a legacy family; a zero-standing-key login resets through OPAQUE, see [account recovery](authentication-and-sessions.md)). The reset ends every session and removes the account's passkeys; if the account has an authenticator app, signing in still needs it, and the owner is emailed a notice. Reissuing the phrase stops both for the live family, but backups taken before the reissue still open with the old phrase. If both a phrase and a backup or database copy may have leaked, rotate a legacy family's DEK. A zero-standing-key family cannot be rotated.

## Design limits

The design accepts these trade-offs on purpose. Most of them follow from a decision recorded in an ADR.

1. **The server decrypts.** DossierMD is not end-to-end encrypted and not zero-knowledge. The operator, and anyone who fully compromises the server, can read every legacy family's data ([ADR-0005](/adr/0005-server-held-keys-not-end-to-end)), and every zero-standing-key family's data as its keys arrive ([ADR-0059](/adr/0059-tno-zero-standing-key)).
2. **Tier 0 metadata is plaintext.** That includes user-chosen text: people's names, document file names and tags, custom metric names. These can reveal sensitive facts on their own. A zero-standing-key family encrypts people's display names and file names and hashes a few codes, but most of the list stays ([ADR-0060](/adr/0060-tno-metadata-and-connector-limits)).
3. **"Keep private" hides nothing from the family.** Private items are visible to every member. In a legacy family they are encrypted under the same DEK as everything else, so the flag does not keep them from the server either; in a zero-standing-key family they have their own key, which the server receives only when a member's request needs it ([ADR-0006](/adr/0006-data-tiers-and-processing-opt-out)).
4. **No cryptographic separation inside a family.** Journals and Inbox items are separated by access control on the server.
5. **A running compromise is limited, not prevented.** The key service removes the master key from the API and makes wide sweeps noisy. It does not stop a patient attacker, an attacker in the worker, or one with shell on the host, and for a zero-standing-key family it cannot stop one who collects the keys members send.
6. **Search and AI need plaintext.** There is no searchable encryption. Search decrypts inside the boundary and ranks in memory; the AI containers see the text they are given.
7. **The audit trail is in the operator's database.** It records which principal opened which family's key and when, but not why, and someone with database write access can alter it unless the off-database copy has already shipped the rows.
8. **Copies that left cannot be recalled.** Exports, archives, emails, opened reports, records received by another family and offline phones are outside the reach of revocation and erasure. Earlier backups persist until the operator's backup expiry deletes them.
9. **Person erasure in a shared family is not instant.** The family's key survives because others still use it, so the person's rows become unreadable when the sweep deletes them, not at the moment of the request.
10. **Key material in memory is cleared on a best-effort basis.** DEK buffers are overwritten when a unit of work ends, but Python and OpenSSL can keep copies that the application cannot reach.
11. **Someone who left a zero-standing-key family keeps the keys their devices held until an owner changes them**, and a copy of the data made before the change stays open to them ([Changing the keys](encryption-model.md#changing-the-keys)).
12. **The apps trust the server's keys on first use.** The server keys the apps check are not pinned yet.

## Related

- [Security and privacy design](index.md)
- [What an operator can see and do](operator-access.md)
- [AI features and where data goes](ai-and-data-egress.md)
- [Browser and HTTP hardening](web-hardening.md)
