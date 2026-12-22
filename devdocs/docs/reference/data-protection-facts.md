---
title: "Data protection facts for a self-hosted installation"
sidebar_label: "Data protection facts"
sidebar_position: 6.5
description: "What a self-hosted DossierMD installation stores, where, in what form, how long it keeps it, and every outbound connection it can make, for anyone writing a data-protection impact assessment."
---

# Data protection facts for a self-hosted installation

A fact sheet for someone assessing a self-hosted DossierMD installation, for example while
writing a data-protection impact assessment. It lists the categories of data, where each is
stored and in what form, how long it is kept, and every destination outside the installation
that the software can contact. Detail is on the linked pages.

:::note
This page describes the software. It is not legal advice, and it does not say what your
obligations are. The operator of an installation decides its purposes and settings, and the
sign-up form names the data controller from `DM_ACCOUNT_POLICY_CONTROLLER`
([Configuration settings](./configuration.md#new-account-policy)).
:::

## People whose data is stored

- **Logins**: adults with an account. Sign-up requires confirming age 18 or over, the terms and
  privacy policy, and explicit consent to health-data processing, and records the wording and
  versions confirmed ([`app/services/account_acceptance.py`](gh:app/services/account_acceptance.py)).
- **People tracked without a login**: children, parents and other relatives whose records a
  family keeps. Their records are entered by others.
- **Relatives in connected families**, where two families link their trees and share
  hereditary records.
- **People who use the public contact form** without an account: their name, email address and
  message.
- **Operators** of the installation, in the separate operator account system.

## Categories of data and their tier

Every stored field is Tier 0 (plaintext), Tier 1 (encrypted) or Tier 2 (encrypted, and kept
away from every automated process). Tier 2 is Tier 1 content marked "Keep private". The
per-column list is in the [data tier reference](./data-tiers.md#plaintext-tier-0-columns).

| Category | Examples | Tier |
| --- | --- | --- |
| Health content | conditions, medications and doses, measurement values, lab results, notes, documents and their extracted text, journal, cycle tracking, genetic variants | 1, or 2 when marked private |
| Health structure | record and metric types, dates and times, units, data source, file names, the hereditary flag | 0. In a zero-standing-key family, file names are encrypted and some type names are stored as keyed hashes ([ADR-0060](/adr/0060-tno-metadata-and-connector-limits)) |
| People's profiles | display name, relationship label, sex, birth date and year, deceased flag and date, blood group | 0. The profile photo is encrypted, and in a zero-standing-key family so is a person's name |
| Account data | email address, display name, country, timezone, display preferences, consent statements, and the sign-in record: no password hash for an account that signs in with OPAQUE, an Argon2id hash for an older account | 0. Authenticator-app secrets are wrapped by the master key |
| Coarse location | a cell of about 55 km, only for people who turn on weather for the pattern finder | 0 |
| Devices and sessions | the device registry, including the last IP address seen when a token was issued | 0 |
| Audit log | actor id, action, family, resource id, a fixed server-chosen reason, time, a client label, and the client IP address for verified requests | 0 |
| Support and contact messages | subject, message text, and a guest's name and email address | 0 |
| Forwarded email (Email in) | the raw message and its parsed summary | 1 |
| Connector credentials | OAuth tokens for wearable services, a LibreView password | encrypted. The key service still unwraps these with `DM_TNO_MODE=enforce`, so a connector can sync with no member present |
| Search index | text chunks and their embedding vectors | 1. Tier 2 is never indexed |

## Where data lives

| Store | What it holds | Form |
| --- | --- | --- |
| PostgreSQL | every row above | Tier 0 plaintext, Tier 1 and 2 as AES-256-GCM ciphertext |
| Blob store (`DM_BLOB_BACKEND`: `db`, `fs` or `s3`) | document files, profile photos, GPS routes | ciphertext only |
| Prepared export archives (same backends) | a portable archive or backup built as a background job, or an uploaded archive waiting to be imported | ciphertext under the family's key; an export is deleted after 24 hours, an uploaded archive when its import ends |
| Redis | the job queue (ids, not content), live-update events naming the changed resource, rate-limit counters, and sealed job tickets for zero-standing-key families | short-lived, not a store of record |
| Recovery service (`recovery-hsm`, when configured) | pending 72-hour recovery and emergency-release holds and their timers | its own SQLite file on its own volume |
| API process memory | a family's search index, for up to `DM_SEARCH_CACHE_TTL_SECONDS` (90 by default) | decrypted, never written out |
| `ai` and `ollama` containers | the text, audio or image a model is processing | decrypted, in memory |
| Erasure ledger (a volume, or a prefix in the blob store) | one record per erasure request: ids, a timestamp, the person's choice | no names or health data |
| Off-database audit copy (optional) | audit rows, in an S3 bucket with Object Lock | **not encrypted** |
| Installation backup bucket (optional) | nightly database dump and stored files | encrypted to an offline custody key |
| Android and iOS phones | sign-in tokens, an offline snapshot of recent family data, entries made offline, LibreLinkUp credentials when that sync is used | encrypted under a key held on the device |
| Web browser | page memory while the app is open, a few local drafts, and for a zero-standing-key family the family's keys while signed in | no offline copy |
| Server logs | operational messages; with `DM_EMAIL_BACKEND=console`, every outgoing email with its links | as the operator's logging keeps them |

[Data storage](../explanation/architecture/data-storage.md) describes the stores, and
[Devices and offline data on phones](../explanation/security/devices-and-offline-data.md)
describes what the phone apps keep.

## Encryption

- Tier 1 and 2 fields are encrypted with AES-256-GCM under data keys unique to each family.
  The ciphertext is bound to its family and row
  ([The encryption model](../explanation/security/encryption-model.md)).
- **A zero-standing-key family** (every family created with `DM_TNO_MODE=enforce`, which
  `.env.example` and Docker Compose set and production requires) has a standard key and a
  separate key for private items. Its members' devices hold them and send them sealed with each
  request. The server stores no key that opens the family on its own; it decrypts while a
  request, a token or a job ticket of at most 30 minutes supplies a key.
- **A legacy family** (created with `DM_TNO_MODE=compat`) has one data key, wrapped by the master
  key, so the server can decrypt it at any time.
- The master key lives in the API and worker processes (`local`), in a separate key-service
  container (`service`, the Compose default), or in HashiCorp Vault (`vault`).
- **The server decrypts.** The software is not end-to-end encrypted in either mode. Whoever
  controls the server can read a legacy family's data, and can change the software to keep a
  zero-standing-key family's key when a member next sends it. Each opening of a family's key is
  recorded in the audit log as a `key_unwrap` row.
- Docker Compose serves plain HTTP. HTTPS comes from the reverse proxy in
  [Install DossierMD on a server](../how-to/self-hosting/install-on-a-server.md). Traffic between
  containers stays on Docker networks; `DM_DB_SSL` turns on TLS to an external database.

## Retention and deletion

Health data in a family has no automatic expiry. It stays until a person deletes it or an
erasure removes it.

| What | Behaviour | Where it is described |
| --- | --- | --- |
| Family, person and login erasure | The request cuts access at once and returns 202. A worker deletes the remaining rows and files, retrying failed steps. A family erasure destroys both wrapped copies of the family's key first | [Backups, restore and erasure](../explanation/security/backup-and-erasure-safeguards.md#erasure) |
| Leaving a family | The person chooses what stays: everything, name and hereditary conditions, name only, or nothing | [Leaving a family](../explanation/security/backup-and-erasure-safeguards.md#leaving-a-family) |
| Audit log | routine rows after 90 days, standard after 365, security after 730, by default | [Retention](../explanation/security/backup-and-erasure-safeguards.md#retention) |
| Off-database audit copy | each object is locked for `DM_AUDIT_SINK_OBJECT_LOCK_DAYS` (400 by default) | [Configuration settings](./configuration.md#audit-log-and-alerts) |
| Revoked devices | 30 days | [`app/services/retention.py`](gh:app/services/retention.py) |
| AI-assistant tokens | 30 days after revocation, rotation or expiry | [`app/services/retention.py`](gh:app/services/retention.py) |
| Revoked AI-assistant connections | 30 days after revocation. A connection that ended without being revoked stays until the login or family is erased | [`app/services/retention.py`](gh:app/services/retention.py) |
| Resolved or closed support threads | 365 days after the last activity, guests included | [`app/services/retention.py`](gh:app/services/retention.py) |
| Prepared export archives | 24 hours | [Data storage](../explanation/architecture/data-storage.md#blob-storage) |
| Staged file imports not committed | 24 hours | [`app/worker/main.py`](gh:app/worker/main.py) |
| Unfiled forwarded email | expires 30 days after it arrives | [`app/services/inbound_mail/constants.py`](gh:app/services/inbound_mail/constants.py) |
| Installation backups | each set expires after `DM_BACKUP_MAX_DAYS` (35 by default); the newest set is kept | [Configuration settings](./configuration.md#whole-installation-backups) |
| Erasure records | kept permanently, holding ids, timestamps, choices and counts only | [Backups, restore and erasure](../explanation/security/backup-and-erasure-safeguards.md#the-permanent-record-and-the-ledger) |
| Phone offline data | never expires on its own; wiped when the app learns from the server that the family is gone | [Devices and offline data on phones](../explanation/security/devices-and-offline-data.md) |

Erasure cannot reach copies outside the server: downloaded archives, exports and family
backups, emails already sent, phones that stay offline, and backups taken before the erasure.
Restoring an older backup replays the erasure ledger, so erased families do not come back.

## Outbound connections

Every destination outside the installation that the server can contact, what triggers it and
what it sends. Inbound requests, such as people opening a share link, are not listed.

### From the API and worker

| Destination | Trigger | What is sent | Default |
| --- | --- | --- | --- |
| Your SMTP relay | `DM_EMAIL_BACKEND=smtp`: sign-up codes, invitations, password resets, security notices, scheduled report links, opt-in digests, contact-form replies, operator notices | recipient address and message. Scheduled reports send a link, never the report; digests send counts and a link | off: `console` prints mail to the log |
| Your SMTP relay, from the recovery service | the recovery service is configured and a 72-hour recovery or an emergency release is pending: its own warning emails with a cancel link | recipient address and message | off |
| ICD-10-CM publishers (CMS, CDC) | the first worker start on a server that has never imported the code set; afterwards a daily check for a newer release | nothing from the installation | **on**. An empty `DM_ICD10_CODES_URL` turns the first import off; `DM_CATALOG_RELEASE_CHECK_ENABLED=false` turns the daily check off |
| USDA FoodData Central, Open Food Facts | an operator starts a catalogue import; once imported, a daily release check; with `DM_OFF_SYNC_ENABLED`, a daily download of Open Food Facts changes | nothing from the installation | off until an operator imports; `DM_CATALOG_RELEASE_CHECK_ENABLED=false` turns the daily release check off |
| NIH Dietary Supplement Label Database | an operator starts an import with a URL | nothing from the installation | off |
| Open-Meteo, or `DM_WEATHER_API_URL` | `DM_WEATHER_SYNC_ENABLED`, for people who opted in | each opted-in person's coarse location cell | off |
| Have I Been Pwned range API | `DM_PASSWORD_HIBP_ENABLED`, when someone sets a new password on an account with a password hash. Never for an account that signs in with OPAQUE | the first 5 hex characters of the password's SHA-1 hash | off |
| Withings, Oura, Fitbit, Dexcom, Polar | an operator sets the OAuth app settings, and a person connects | OAuth tokens and data requests; health data flows in. Connecting Polar registers the person with Polar under DossierMD's internal identifier for that person, a random UUID, as Polar's member id | off |
| LibreView | `DM_LIBREVIEW_ENABLED`, and a person connects | the person's LibreView email and password | off |
| An outside AI provider | `DM_AI_EXTERNAL_ENABLED` and a provider chosen by an operator | questions with record excerpts, audio, or a meal photo | off. See [AI features and where data goes](../explanation/security/ai-and-data-egress.md) |
| A vision OCR endpoint | `DM_AI_OCR_BASE_URL` | page images of documents being read | off |
| An AI assistant's client document | the `mcp_connector` flag is on anywhere on the installation, and an assistant starts its OAuth sign-in naming an `https` client id | a request for the document at that address; nothing from the installation | off |
| Your IMAP mailbox | Email in with IMAP settings | mailbox credentials; forwarded mail flows in | off |
| HashiCorp Vault | `DM_KMS_BACKEND=vault` | keys to wrap and wrapped keys to unwrap, with their binding as context: a legacy family's data key, or one of the server's own secrets | off |
| An S3-compatible bucket for files | `DM_BLOB_BACKEND=s3` | ciphertext | off |
| An S3-compatible bucket for installation backups, and a heartbeat URL | the `DM_REGIONAL_BACKUP_*` settings | encrypted backup sets; a ping after each set | off |
| An S3-compatible bucket for the audit copy | `DM_AUDIT_SINK_S3_BUCKET` | audit rows, unencrypted | off |
| Security alert webhook or mailbox | `DM_SECURITY_ALERT_WEBHOOK_URL`, `DM_SECURITY_ALERT_EMAIL` | the rule name, a count and a label | off |
| abuse.ch, Spamhaus and Tor Project lists | security operations on, with `DM_SECOPS_FEEDS` | nothing from the installation | off |
| Security operations webhook and heartbeat | `DM_SECOPS_WEBHOOK_URL`, `DM_SECOPS_HEARTBEAT_URL` | signed alerts; a ping after each detection run | off |

Once a catalogue has been imported, the worker checks its publisher for a newer release every
day, unless `DM_CATALOG_RELEASE_CHECK_ENABLED=false`. The check only reads the publisher's
release listing, and imports nothing without an operator. The setting covers every release
check the server makes: the operator console shows the last result but has no control that
starts a check.

Health connectors pull a person's own data in and send no health data out. Disconnecting or
erasing a Polar connection deletes its tokens on the server, but does not revoke the grant at
Polar.

### At set-up time

These run when the operator builds or provisions the installation, not on people's data.

- `docker compose build` and image pulls fetch images and packages from their registries.
- The `ai` image downloads its embedding and speech models when it is built.
- The `ollama-pull` setup service downloads the chat model. The `ollama` and `ai` containers
  themselves sit on a network with no route out.
- The `clamav-update` container, when the `scan` profile is on, fetches virus signatures from the
  ClamAV mirrors. It never sees a file; the scanner has no route out and files are never sent out
  ([Turn on malware scanning](../how-to/self-hosting/enable-malware-scanning.md)).
- In the development stack, the `web`, `admin` and `site` containers run `npm install` against
  the npm registry each time they start. The override in the server install guide does not
  start them.

### From the proxy

The Caddy proxy `edge` in [Install DossierMD on a server](../how-to/self-hosting/install-on-a-server.md)
obtains and renews TLS certificates from Let's Encrypt. Each request names the host names in
`DM_APP_HOST` and `DM_ADMIN_HOST`. The edge's Caddyfile sets no account email. This is Caddy's own behaviour,
controlled by its TLS settings, not DossierMD code.

### From the apps

- **Map tiles.** The web app and Android load workout-route basemaps from
  `tile.openstreetmap.org`; iOS uses Apple MapKit. A tile request reveals the area being viewed
  ([ADR-0035](/adr/0035-no-third-party-requests-from-apps)).
- **LibreLinkUp from the phone.** When a person turns on CGM sync in the Android or iOS app, the
  phone signs in to Abbott's LibreLinkUp service with credentials kept on the phone, and uploads
  only readings to the server ([ADR-0027](/adr/0027-cgm-credentials-stay-on-the-phone)).
- **Health Connect and Apple Health** are read on the phone. The apps send nothing to Google or
  Apple for this.
- **The assistant connector.** With the `mcp_connector` flag on, a patient can connect an outside
  AI assistant, which then reads that family's non-private data on the patient's instruction.
- **Sharing.** Share links, physician reports and emergency access hand data to people the
  family chooses. See [Sharing, invitations and capability links](../explanation/security/sharing-and-links.md).

Fonts and the in-browser speech model load from the installation's own origin. There is no push
service: the Android app polls the server for reminders in the background and at dose times, and the iOS app has no background check.
The server, web and Android code include no third-party analytics or error-reporting client.

## Related pages

- [Data tier reference](./data-tiers.md)
- [Data tiers and the processing opt-out](../explanation/security/data-tiers.md)
- [Backups, restore and erasure](../explanation/security/backup-and-erasure-safeguards.md)
- [AI features and where data goes](../explanation/security/ai-and-data-egress.md)
- [What an operator can see and do](../explanation/security/operator-access.md)
- [Threat model and design limits](../explanation/security/threat-model.md)
