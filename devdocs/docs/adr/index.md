---
slug: /adr
title: Architecture decision records
sidebar_label: About ADRs
sidebar_position: 0
description: What an architecture decision record is, when to write one, how to add one, and the index of every DossierMD decision record.
# MDX, for the map of the records (src/components/adrmap/).
mdx:
  format: mdx
---

import AdrMap from "@site/src/components/adrmap";

# Architecture decision records

An architecture decision record (ADR) is a short document that captures one
significant technical decision: the situation that forced it, the options considered,
what was chosen, and what follows from it. Together they let someone joining later
understand why the system looks the way it does, without having to find the person
who decided.

We use the format Michael Nygard described in
[Documenting Architecture Decisions](https://cognitect.com/blog/2011/11/15/documenting-architecture-decisions),
with an added **Options considered** section.

## When to write one

Write an ADR when a decision is expensive to reverse, or when a future contributor
would reasonably ask "why wasn't it done the obvious way?". For example:

- adopting or replacing a framework, database, language or hosted service
- changing the encryption model, a data format that leaves the server (backup,
  archive, export) or the public API contract
- choosing a security or privacy trade-off on purpose
- deliberately diverging from a binding rule in `CLAUDE.md`

You don't need one for routine implementation choices, bug fixes, or anything already
pinned down by a design document. When a design document contains a
decision with lasting architectural weight, record it here too and link to it.

## How to add one

1. Copy `devdocs/docs/adr/_template.md` to `NNNN-short-title.md`, using the next free
   four-digit number. Records are numbered in the order they are written, and numbers
   are never reused.
2. Set its `area` in the front matter, and add a row for it to that area's table below
   and to the full list.
3. Fill it in with status **Proposed** and open a pull request. The review discussion
   happens on the PR.
4. Change the status to **Accepted** before merging. If the decision is rejected,
   either merge it as **Rejected**, so the reasoning stays on record, or close the PR.

The template starts with an underscore, so the site doesn't publish it.

## Statuses

| Status | Meaning |
| --- | --- |
| Proposed | Under discussion in an open pull request |
| Accepted | In force |
| Rejected | Considered and turned down, kept for the reasoning |
| Deprecated | No longer applies, and nothing replaced it |
| Superseded by ADR-NNNN | Replaced by a later decision |

## Changing a decision

Once an ADR is accepted, its content is frozen. You may fix typos and add links. To
change the decision itself, write a new ADR that explains what changed and why, then
set the old one's status to **Superseded by ADR-NNNN**. The history of the reasoning
is the point.

## Map of the records

The map shows every record as a node, grouped by area and in number order. Point at a record,
focus it or choose it from the list to see which records its text links to and which records
link to it. A link means that one record refers to the other; read both records for how they
relate. The [index](#index) below lists the same records as text.

<AdrMap />

## Index

Records are grouped by area, in number order within each group. The date is when the
decision was made. An area is a label, not part of a record's identity: moving a record
to another area changes one line in its front matter and its row here, never its number
or address.

### Platform and architecture

| ADR | Decision | Date |
| --- | --- | --- |
| 0001 | [One API-first FastAPI backend serves every client](/adr/0001-api-first-fastapi-backend) | 2026-06-29 |
| 0002 | [PostgreSQL with pgvector, Redis, and an arq worker](/adr/0002-postgres-redis-and-a-worker) (without pgvector since [ADR-0080](/adr/0080-standard-postgres-image)) | 2026-06-29 |
| 0003 | [The family is the unit of tenancy and encryption](/adr/0003-family-as-the-tenancy-boundary) | 2026-06-29 |
| 0011 | [Native mobile apps instead of a cross-platform toolkit](/adr/0011-native-mobile-apps) | 2026-06-29 |
| 0012 | [Progressive disclosure over one shared core](/adr/0012-progressive-disclosure-one-core) | 2026-06-29 |
| 0016 | [openapi.json is the contract; web types are generated, mobile DTOs are reconciled](/adr/0016-openapi-contract-and-codegen) | 2026-06-29 |
| 0017 | [Shared client logic is kept as paired twins, pinned by shared vectors](/adr/0017-shared-logic-twins) | 2026-06-29 |
| 0021 | [List reads are bounded by default](/adr/0021-bounded-reads-by-default) | 2026-07-06 |
| 0028 | [The iOS app is a SwiftUI port of the Android app, with naming parity](/adr/0028-ios-port-with-naming-parity) | 2026-07-13 |
| 0031 | [Phones keep an encrypted offline vault and a replay queue](/adr/0031-encrypted-offline-vault-on-phones) | 2026-07-18 |
| 0057 | [Use Docusaurus for the documentation site](/adr/0057-docusaurus-for-the-docs-site) | 2026-11-19 |
| 0058 | [The docs site publishes a generated reference for the public API](/adr/0058-generated-api-reference-in-the-docs-site) | 2026-11-19 |
| 0062 | [Clients state their version and capabilities, and the server can require a minimum version](/adr/0062-client-version-signal-and-minimum-version) | 2026-12-05 |
| 0063 | [Public core in two repositories, with the public one canonical](/adr/0063-public-core-in-two-repositories) (licence set by [ADR-0065](/adr/0065-source-available-under-polyform-shield)) | 2026-12-08 |
| 0065 | [The public code is source-available under the PolyForm Shield License](/adr/0065-source-available-under-polyform-shield) | 2026-12-13 |
| 0066 | [The phone apps connect to a server address the person types](/adr/0066-phone-apps-connect-to-your-own-server) | 2026-12-14 |
| 0080 | [Run the standard PostgreSQL image](/adr/0080-standard-postgres-image) | 2026-12-22 |

### Encryption and privacy

| ADR | Decision | Date |
| --- | --- | --- |
| 0004 | [Per-family data keys wrapped by a master key](/adr/0004-per-family-envelope-encryption) (the server-wrapped key is gone since [ADR-0089](/adr/0089-members-devices-hold-every-key)) | 2026-06-29 |
| 0005 | [Keys are held by the server, not end to end](/adr/0005-server-held-keys-not-end-to-end) | 2026-06-29 |
| 0006 | [Data tiers 0/1/2 and the exclude_from_processing opt-out](/adr/0006-data-tiers-and-processing-opt-out) | 2026-06-29 |
| 0007 | [AES-256-GCM with associated data binding each ciphertext to its context](/adr/0007-aes-gcm-with-context-binding) (the field context names its column since [ADR-0067](/adr/0067-column-bound-field-context)) | 2026-06-29 |
| 0008 | [Plaintext only through open_family_cipher](/adr/0008-one-audited-plaintext-boundary) | 2026-06-29 |
| 0010 | [Each family has a recovery phrase that can restore its backups](/adr/0010-recovery-phrase-for-backups) (new key derivation, and checked on the device, since [ADR-0089](/adr/0089-members-devices-hold-every-key)) | 2026-06-29 |
| 0018 | [OCR, speech and language models run inside the deployment by default](/adr/0018-ai-runs-inside-the-deployment) | 2026-06-29 |
| 0025 | [Envelope v2 with per-record subkeys, and RAG vectors are encrypted too](/adr/0025-envelope-v2-and-encrypted-vectors) | 2026-07-07 |
| 0032 | [The master key can live in a separate key service](/adr/0032-kms-sidecar) (the Vault option is gone since [ADR-0075](/adr/0075-remove-the-vault-key-backend)) | 2026-07-29 |
| 0035 | [Apps self-host their assets; map tiles are the one third-party request](/adr/0035-no-third-party-requests-from-apps) | 2026-08-25 |
| 0054 | [Family reads take the shared mode of the family crypto lock](/adr/0054-shared-crypto-read-locks) | 2026-11-13 |
| 0059 | [A custody mode with no standing family key on the server](/adr/0059-tno-zero-standing-key) (the only custody since [ADR-0089](/adr/0089-members-devices-hold-every-key)) | 2026-11-30 |
| 0060 | [What the no-standing-key custody still leaves readable, and connector dedup without value tags](/adr/0060-tno-metadata-and-connector-limits) | 2026-12-04 |
| 0061 | [Outward shares are sealed on a member's device](/adr/0061-device-sealed-outward-sharing) | 2026-12-05 |
| 0067 | [An encrypted field's associated data names its column](/adr/0067-column-bound-field-context) | 2026-12-14 |
| 0075 | [Remove the HashiCorp Vault key backend](/adr/0075-remove-the-vault-key-backend) | 2026-12-22 |
| 0078 | [An owner changes a family's keys](/adr/0078-an-owner-changes-the-family-keys) | 2026-12-22 |
| 0087 | [A handover link opens entries stored after it was sent](/adr/0087-handover-link-opens-later-entries) | 2026-12-27 |
| 0089 | [Members' devices hold every family's keys](/adr/0089-members-devices-hold-every-key) | 2026-12-28 |
| 0090 | [A linked person's name is sealed for the other family](/adr/0090-linked-names-sealed-for-the-other-family) | 2026-12-27 |
| 0091 | [A key change keeps damaged days](/adr/0091-a-key-change-keeps-damaged-days) | 2026-12-28 |

### Accounts and access

| ADR | Decision | Date |
| --- | --- | --- |
| 0009 | [Capability tokens are stored only as hashes](/adr/0009-capability-tokens-stored-hashed) | 2026-06-29 |
| 0014 | [The operator console is a separate app and auth realm](/adr/0014-separate-operator-console-and-realm) | 2026-06-29 |
| 0029 | [A public /api/v1 with personal access tokens](/adr/0029-public-api-with-personal-access-tokens) | 2026-07-14 |
| 0038 | [An email address is verified before the account exists](/adr/0038-verify-email-before-signup) | 2026-10-05 |
| 0044 | [New passwords are screened against a pinned list of breached passwords](/adr/0044-breached-password-screening) | 2026-10-18 |
| 0046 | [Sessions are server-side records](/adr/0046-server-side-sessions) (the `prepare` mode is gone since [ADR-0083](/adr/0083-server-side-sessions-only)) | 2026-10-19 |
| 0049 | [Operators sign in with a password and a passkey, and confirm privileged actions with a fresh passkey](/adr/0049-operator-passkeys) | 2026-10-26 |
| 0050 | [Live updates authenticate with one-use tickets](/adr/0050-one-use-live-update-tickets) | 2026-10-26 |
| 0052 | [Account-takeover defences: rescue links, a passkey factor, a reset hold and a new-device hold](/adr/0052-account-takeover-defences) | 2026-11-07 |
| 0055 | [MCP servers for AI assistants, in two separate realms, off by default](/adr/0055-mcp-servers-behind-flags) | 2026-11-14 |
| 0074 | [A device can fetch the session its password change issued once more](/adr/0074-recover-a-lost-password-change) | 2026-12-22 |
| 0079 | [Two-factor and Secret Key changes survive a lost answer too](/adr/0079-recover-every-lost-credential-change) | 2026-12-22 |
| 0083 | [Server-side sessions are the only session mode](/adr/0083-server-side-sessions-only) | 2026-12-23 |
| 0084 | [The operator app signs in with a key on the phone, paired from the console](/adr/0084-operator-app-phone-keys) | 2026-12-23 |

### Health data

| ADR | Decision | Date |
| --- | --- | --- |
| 0023 | [Wide chart windows read hourly and daily rollup buckets](/adr/0023-rollup-buckets-for-charts) | 2026-07-06 |
| 0026 | [Old device measurements are compacted into encrypted day chunks](/adr/0026-measurement-compaction) | 2026-07-07 |
| 0027 | [LibreView is pulled on the phone, so the password stays there](/adr/0027-cgm-credentials-stay-on-the-phone) (the server-side pull removed by [ADR-0086](/adr/0086-no-server-side-libreview)) | 2026-07-10 |
| 0036 | [File imports are previewed, then committed](/adr/0036-two-phase-file-import) | 2026-09-08 |
| 0037 | [Forwarded email is accepted, and treated as hostile input](/adr/0037-email-in) | 2026-10-05 |
| 0040 | [Wearables connect directly, not through an aggregator](/adr/0040-direct-wearable-connectors) | 2026-10-07 |
| 0041 | [Cloud connections take precedence over phone data for the kinds they cover](/adr/0041-cloud-and-device-precedence) | 2026-10-09 |
| 0043 | [Condition hubs are resolved on the server](/adr/0043-server-resolved-condition-hubs) | 2026-10-11 |
| 0045 | [Canonical values are stored beside originals, with a versioned unit registry](/adr/0045-canonical-measurement-values) (the stored value superseded by [ADR-0077](/adr/0077-canonical-values-are-derived-on-read)) | 2026-10-19 |
| 0051 | [Reference ranges belong to the person](/adr/0051-reference-ranges-belong-to-the-person) | 2026-11-06 |
| 0056 | [Medication on-hand is derived from a ledger, never kept as a running total](/adr/0056-ledger-derived-medication-supply) (the daily alert job replaced by [ADR-0088](/adr/0088-refill-alerts-raised-on-a-read)) | 2026-11-17 |
| 0076 | [A day's steps or calories come from one automatic source](/adr/0076-one-source-per-day-for-totals) | 2026-12-22 |
| 0077 | [Canonical measurement values are derived on read, not stored](/adr/0077-canonical-values-are-derived-on-read) | 2026-12-22 |
| 0086 | [The server has no LibreView connection](/adr/0086-no-server-side-libreview) | 2026-12-23 |
| 0088 | [Refill alerts are raised when a member reads the regimen](/adr/0088-refill-alerts-raised-on-a-read) | 2026-12-27 |

### Backup, export and erasure

| ADR | Decision | Date |
| --- | --- | --- |
| 0013 | [Backup and export are first-class](/adr/0013-backup-and-export-are-first-class) | 2026-06-29 |
| 0022 | [Backups are a versioned zip archive (v2)](/adr/0022-zip-backup-format-v2) (the layout superseded by [ADR-0092](/adr/0092-backup-rows-and-files-in-members)) | 2026-07-06 |
| 0024 | [A person can leave a family with a copy of their record, and chooses what stays](/adr/0024-leaving-a-family-with-a-copy) | 2026-07-06 |
| 0033 | [Every archive embeds an offline viewer, and its build is committed](/adr/0033-offline-viewer-in-every-archive) | 2026-08-17 |
| 0039 | [Erasure cuts access at once, deletes asynchronously, and survives a restore](/adr/0039-asynchronous-erasure-engine) | 2026-10-06 |
| 0081 | [Restore and import read only the current file formats](/adr/0081-restore-reads-current-formats-only) | 2026-12-23 |
| 0092 | [A backup's rows and files are members of the zip](/adr/0092-backup-rows-and-files-in-members) | 2026-12-30 |

### Operations and hardening

| ADR | Decision | Date |
| --- | --- | --- |
| 0015 | [Operator feature flags, composed with per-user hiding](/adr/0015-operator-feature-flags) | 2026-06-29 |
| 0019 | [Third-party code is pinned by hash: SHA-pinned actions, digest-pinned images, hash-locked Python](/adr/0019-hash-locked-dependencies-and-pinned-actions) (Python locks superseded by [ADR-0070](/adr/0070-python-dependencies-in-a-uv-workspace)) | 2026-06-29 |
| 0020 | [A public, read-only demo mode](/adr/0020-public-read-only-demo) | 2026-07-02 |
| 0030 | [Release images are built once, signed by digest, and deployed by digest](/adr/0030-signed-digest-pinned-releases) | 2026-07-17 |
| 0034 | [Unready and higher-risk features ship switched off, and off is real on every install](/adr/0034-new-features-ship-switched-off) | 2026-08-24 |
| 0042 | [Files are scanned after they are stored, and every egress checks the result](/adr/0042-scan-after-store-egress-gate) | 2026-10-11 |
| 0047 | [Documents are parsed in a restricted runner on a separate host](/adr/0047-restricted-parser-runner) (a one-machine install uses a sidecar since [ADR-0068](/adr/0068-single-machine-parser-sidecar)) | 2026-10-20 |
| 0048 | [An enforced Content Security Policy, generated at build time, with one owner per header](/adr/0048-enforced-content-security-policy) | 2026-10-22 |
| 0053 | [A security operations console for operators, off by default](/adr/0053-security-operations-console) | 2026-11-08 |
| 0064 | [Public releases are signed in the public repository, from the release tag](/adr/0064-public-releases-signed-from-tags) (superseded by [ADR-0069](/adr/0069-signed-multi-architecture-release-images)) | 2026-12-13 |
| 0068 | [A single-machine install parses documents in a locked-down sidecar](/adr/0068-single-machine-parser-sidecar) | 2026-12-17 |
| 0069 | [Public releases publish signed multi-architecture images](/adr/0069-signed-multi-architecture-release-images) | 2026-12-17 |
| 0070 | [Python dependencies are one uv workspace with one hash lock](/adr/0070-python-dependencies-in-a-uv-workspace) | 2026-12-17 |
| 0071 | [A three-container quick start beside the full setup](/adr/0071-three-container-quick-start) (the parser runner always runs since [ADR-0085](/adr/0085-quick-start-runs-the-parser)) | 2026-12-21 |
| 0072 | [A Compose install checks a backup in a locked-down runner on the same server](/adr/0072-compose-restore-runner) | 2026-12-21 |
| 0073 | [The operator console has its own port, closed to the network by default](/adr/0073-operator-console-off-the-public-ports) | 2026-12-22 |
| 0082 | [One operator alert channel, and audit rules that always run](/adr/0082-one-operator-alert-channel) | 2026-12-23 |
| 0085 | [The quick start always runs the parser runner](/adr/0085-quick-start-runs-the-parser) | 2026-12-23 |

### All records in number order

| ADR | Decision | Date |
| --- | --- | --- |
| 0001 | [One API-first FastAPI backend serves every client](/adr/0001-api-first-fastapi-backend) | 2026-06-29 |
| 0002 | [PostgreSQL with pgvector, Redis, and an arq worker](/adr/0002-postgres-redis-and-a-worker) (without pgvector since [ADR-0080](/adr/0080-standard-postgres-image)) | 2026-06-29 |
| 0003 | [The family is the unit of tenancy and encryption](/adr/0003-family-as-the-tenancy-boundary) | 2026-06-29 |
| 0004 | [Per-family data keys wrapped by a master key](/adr/0004-per-family-envelope-encryption) (the server-wrapped key is gone since [ADR-0089](/adr/0089-members-devices-hold-every-key)) | 2026-06-29 |
| 0005 | [Keys are held by the server, not end to end](/adr/0005-server-held-keys-not-end-to-end) | 2026-06-29 |
| 0006 | [Data tiers 0/1/2 and the exclude_from_processing opt-out](/adr/0006-data-tiers-and-processing-opt-out) | 2026-06-29 |
| 0007 | [AES-256-GCM with associated data binding each ciphertext to its context](/adr/0007-aes-gcm-with-context-binding) (the field context names its column since [ADR-0067](/adr/0067-column-bound-field-context)) | 2026-06-29 |
| 0008 | [Plaintext only through open_family_cipher](/adr/0008-one-audited-plaintext-boundary) | 2026-06-29 |
| 0009 | [Capability tokens are stored only as hashes](/adr/0009-capability-tokens-stored-hashed) | 2026-06-29 |
| 0010 | [Each family has a recovery phrase that can restore its backups](/adr/0010-recovery-phrase-for-backups) (new key derivation, and checked on the device, since [ADR-0089](/adr/0089-members-devices-hold-every-key)) | 2026-06-29 |
| 0011 | [Native mobile apps instead of a cross-platform toolkit](/adr/0011-native-mobile-apps) | 2026-06-29 |
| 0012 | [Progressive disclosure over one shared core](/adr/0012-progressive-disclosure-one-core) | 2026-06-29 |
| 0013 | [Backup and export are first-class](/adr/0013-backup-and-export-are-first-class) | 2026-06-29 |
| 0014 | [The operator console is a separate app and auth realm](/adr/0014-separate-operator-console-and-realm) | 2026-06-29 |
| 0015 | [Operator feature flags, composed with per-user hiding](/adr/0015-operator-feature-flags) | 2026-06-29 |
| 0016 | [openapi.json is the contract; web types are generated, mobile DTOs are reconciled](/adr/0016-openapi-contract-and-codegen) | 2026-06-29 |
| 0017 | [Shared client logic is kept as paired twins, pinned by shared vectors](/adr/0017-shared-logic-twins) | 2026-06-29 |
| 0018 | [OCR, speech and language models run inside the deployment by default](/adr/0018-ai-runs-inside-the-deployment) | 2026-06-29 |
| 0019 | [Third-party code is pinned by hash: SHA-pinned actions, digest-pinned images, hash-locked Python](/adr/0019-hash-locked-dependencies-and-pinned-actions) (Python locks superseded by [ADR-0070](/adr/0070-python-dependencies-in-a-uv-workspace)) | 2026-06-29 |
| 0020 | [A public, read-only demo mode](/adr/0020-public-read-only-demo) | 2026-07-02 |
| 0021 | [List reads are bounded by default](/adr/0021-bounded-reads-by-default) | 2026-07-06 |
| 0022 | [Backups are a versioned zip archive (v2)](/adr/0022-zip-backup-format-v2) (the layout superseded by [ADR-0092](/adr/0092-backup-rows-and-files-in-members)) | 2026-07-06 |
| 0023 | [Wide chart windows read hourly and daily rollup buckets](/adr/0023-rollup-buckets-for-charts) | 2026-07-06 |
| 0024 | [A person can leave a family with a copy of their record, and chooses what stays](/adr/0024-leaving-a-family-with-a-copy) | 2026-07-06 |
| 0025 | [Envelope v2 with per-record subkeys, and RAG vectors are encrypted too](/adr/0025-envelope-v2-and-encrypted-vectors) | 2026-07-07 |
| 0026 | [Old device measurements are compacted into encrypted day chunks](/adr/0026-measurement-compaction) | 2026-07-07 |
| 0027 | [LibreView is pulled on the phone, so the password stays there](/adr/0027-cgm-credentials-stay-on-the-phone) (the server-side pull removed by [ADR-0086](/adr/0086-no-server-side-libreview)) | 2026-07-10 |
| 0028 | [The iOS app is a SwiftUI port of the Android app, with naming parity](/adr/0028-ios-port-with-naming-parity) | 2026-07-13 |
| 0029 | [A public /api/v1 with personal access tokens](/adr/0029-public-api-with-personal-access-tokens) | 2026-07-14 |
| 0030 | [Release images are built once, signed by digest, and deployed by digest](/adr/0030-signed-digest-pinned-releases) | 2026-07-17 |
| 0031 | [Phones keep an encrypted offline vault and a replay queue](/adr/0031-encrypted-offline-vault-on-phones) | 2026-07-18 |
| 0032 | [The master key can live in a separate key service](/adr/0032-kms-sidecar) (the Vault option is gone since [ADR-0075](/adr/0075-remove-the-vault-key-backend)) | 2026-07-29 |
| 0033 | [Every archive embeds an offline viewer, and its build is committed](/adr/0033-offline-viewer-in-every-archive) | 2026-08-17 |
| 0034 | [Unready and higher-risk features ship switched off, and off is real on every install](/adr/0034-new-features-ship-switched-off) | 2026-08-24 |
| 0035 | [Apps self-host their assets; map tiles are the one third-party request](/adr/0035-no-third-party-requests-from-apps) | 2026-08-25 |
| 0036 | [File imports are previewed, then committed](/adr/0036-two-phase-file-import) | 2026-09-08 |
| 0037 | [Forwarded email is accepted, and treated as hostile input](/adr/0037-email-in) | 2026-10-05 |
| 0038 | [An email address is verified before the account exists](/adr/0038-verify-email-before-signup) | 2026-10-05 |
| 0039 | [Erasure cuts access at once, deletes asynchronously, and survives a restore](/adr/0039-asynchronous-erasure-engine) | 2026-10-06 |
| 0040 | [Wearables connect directly, not through an aggregator](/adr/0040-direct-wearable-connectors) | 2026-10-07 |
| 0041 | [Cloud connections take precedence over phone data for the kinds they cover](/adr/0041-cloud-and-device-precedence) | 2026-10-09 |
| 0042 | [Files are scanned after they are stored, and every egress checks the result](/adr/0042-scan-after-store-egress-gate) | 2026-10-11 |
| 0043 | [Condition hubs are resolved on the server](/adr/0043-server-resolved-condition-hubs) | 2026-10-11 |
| 0044 | [New passwords are screened against a pinned list of breached passwords](/adr/0044-breached-password-screening) | 2026-10-18 |
| 0045 | [Canonical values are stored beside originals, with a versioned unit registry](/adr/0045-canonical-measurement-values) (the stored value superseded by [ADR-0077](/adr/0077-canonical-values-are-derived-on-read)) | 2026-10-19 |
| 0046 | [Sessions are server-side records](/adr/0046-server-side-sessions) (the `prepare` mode is gone since [ADR-0083](/adr/0083-server-side-sessions-only)) | 2026-10-19 |
| 0047 | [Documents are parsed in a restricted runner on a separate host](/adr/0047-restricted-parser-runner) (a one-machine install uses a sidecar since [ADR-0068](/adr/0068-single-machine-parser-sidecar)) | 2026-10-20 |
| 0048 | [An enforced Content Security Policy, generated at build time, with one owner per header](/adr/0048-enforced-content-security-policy) | 2026-10-22 |
| 0049 | [Operators sign in with a password and a passkey, and confirm privileged actions with a fresh passkey](/adr/0049-operator-passkeys) | 2026-10-26 |
| 0050 | [Live updates authenticate with one-use tickets](/adr/0050-one-use-live-update-tickets) | 2026-10-26 |
| 0051 | [Reference ranges belong to the person](/adr/0051-reference-ranges-belong-to-the-person) | 2026-11-06 |
| 0052 | [Account-takeover defences: rescue links, a passkey factor, a reset hold and a new-device hold](/adr/0052-account-takeover-defences) | 2026-11-07 |
| 0053 | [A security operations console for operators, off by default](/adr/0053-security-operations-console) | 2026-11-08 |
| 0054 | [Family reads take the shared mode of the family crypto lock](/adr/0054-shared-crypto-read-locks) | 2026-11-13 |
| 0055 | [MCP servers for AI assistants, in two separate realms, off by default](/adr/0055-mcp-servers-behind-flags) | 2026-11-14 |
| 0056 | [Medication on-hand is derived from a ledger, never kept as a running total](/adr/0056-ledger-derived-medication-supply) (the daily alert job replaced by [ADR-0088](/adr/0088-refill-alerts-raised-on-a-read)) | 2026-11-17 |
| 0057 | [Use Docusaurus for the documentation site](/adr/0057-docusaurus-for-the-docs-site) | 2026-11-19 |
| 0058 | [The docs site publishes a generated reference for the public API](/adr/0058-generated-api-reference-in-the-docs-site) | 2026-11-19 |
| 0059 | [A custody mode with no standing family key on the server](/adr/0059-tno-zero-standing-key) (the only custody since [ADR-0089](/adr/0089-members-devices-hold-every-key)) | 2026-11-30 |
| 0060 | [What the no-standing-key custody still leaves readable, and connector dedup without value tags](/adr/0060-tno-metadata-and-connector-limits) | 2026-12-04 |
| 0061 | [Outward shares are sealed on a member's device](/adr/0061-device-sealed-outward-sharing) | 2026-12-05 |
| 0062 | [Clients state their version and capabilities, and the server can require a minimum version](/adr/0062-client-version-signal-and-minimum-version) | 2026-12-05 |
| 0063 | [Public core in two repositories, with the public one canonical](/adr/0063-public-core-in-two-repositories) (licence set by [ADR-0065](/adr/0065-source-available-under-polyform-shield)) | 2026-12-08 |
| 0064 | [Public releases are signed in the public repository, from the release tag](/adr/0064-public-releases-signed-from-tags) (superseded by [ADR-0069](/adr/0069-signed-multi-architecture-release-images)) | 2026-12-13 |
| 0065 | [The public code is source-available under the PolyForm Shield License](/adr/0065-source-available-under-polyform-shield) | 2026-12-13 |
| 0066 | [The phone apps connect to a server address the person types](/adr/0066-phone-apps-connect-to-your-own-server) | 2026-12-14 |
| 0067 | [An encrypted field's associated data names its column](/adr/0067-column-bound-field-context) | 2026-12-14 |
| 0068 | [A single-machine install parses documents in a locked-down sidecar](/adr/0068-single-machine-parser-sidecar) | 2026-12-17 |
| 0069 | [Public releases publish signed multi-architecture images](/adr/0069-signed-multi-architecture-release-images) | 2026-12-17 |
| 0070 | [Python dependencies are one uv workspace with one hash lock](/adr/0070-python-dependencies-in-a-uv-workspace) | 2026-12-17 |
| 0071 | [A three-container quick start beside the full setup](/adr/0071-three-container-quick-start) (the parser runner always runs since [ADR-0085](/adr/0085-quick-start-runs-the-parser)) | 2026-12-21 |
| 0072 | [A Compose install checks a backup in a locked-down runner on the same server](/adr/0072-compose-restore-runner) | 2026-12-21 |
| 0073 | [The operator console has its own port, closed to the network by default](/adr/0073-operator-console-off-the-public-ports) | 2026-12-22 |
| 0074 | [A device can fetch the session its password change issued once more](/adr/0074-recover-a-lost-password-change) | 2026-12-22 |
| 0075 | [Remove the HashiCorp Vault key backend](/adr/0075-remove-the-vault-key-backend) | 2026-12-22 |
| 0076 | [A day's steps or calories come from one automatic source](/adr/0076-one-source-per-day-for-totals) | 2026-12-22 |
| 0077 | [Canonical measurement values are derived on read, not stored](/adr/0077-canonical-values-are-derived-on-read) | 2026-12-22 |
| 0078 | [An owner changes a family's keys](/adr/0078-an-owner-changes-the-family-keys) | 2026-12-22 |
| 0079 | [Two-factor and Secret Key changes survive a lost answer too](/adr/0079-recover-every-lost-credential-change) | 2026-12-22 |
| 0080 | [Run the standard PostgreSQL image](/adr/0080-standard-postgres-image) | 2026-12-22 |
| 0081 | [Restore and import read only the current file formats](/adr/0081-restore-reads-current-formats-only) | 2026-12-23 |
| 0082 | [One operator alert channel, and audit rules that always run](/adr/0082-one-operator-alert-channel) | 2026-12-23 |
| 0083 | [Server-side sessions are the only session mode](/adr/0083-server-side-sessions-only) | 2026-12-23 |
| 0084 | [The operator app signs in with a key on the phone, paired from the console](/adr/0084-operator-app-phone-keys) | 2026-12-23 |
| 0085 | [The quick start always runs the parser runner](/adr/0085-quick-start-runs-the-parser) | 2026-12-23 |
| 0086 | [The server has no LibreView connection](/adr/0086-no-server-side-libreview) | 2026-12-23 |
| 0087 | [A handover link opens entries stored after it was sent](/adr/0087-handover-link-opens-later-entries) | 2026-12-27 |
| 0088 | [Refill alerts are raised when a member reads the regimen](/adr/0088-refill-alerts-raised-on-a-read) | 2026-12-27 |
| 0089 | [Members' devices hold every family's keys](/adr/0089-members-devices-hold-every-key) | 2026-12-28 |
| 0090 | [A linked person's name is sealed for the other family](/adr/0090-linked-names-sealed-for-the-other-family) | 2026-12-27 |
| 0091 | [A key change keeps damaged days](/adr/0091-a-key-change-keeps-damaged-days) | 2026-12-28 |
| 0092 | [A backup's rows and files are members of the zip](/adr/0092-backup-rows-and-files-in-members) | 2026-12-30 |
