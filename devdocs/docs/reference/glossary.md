---
title: "Glossary"
sidebar_label: "Glossary"
sidebar_position: 9
description: "Short definitions of the terms used across the DossierMD documentation and code, each with a link to the page that explains it."
---

# Glossary

The terms used across these pages and in the code, in alphabetical order. Each entry links to the
page that explains it in full. Where the code and the apps use different words for one thing,
both are given.

## A

**AAD (additional authenticated data).** Context bound to a ciphertext by AES-256-GCM, such as `family:<id>` or `record:<id>|title_ciphertext`. Data encrypted with one context fails to decrypt under another, so a blob moved between families, records or columns is rejected. See [the encryption model](../explanation/security/encryption-model.md).

**ADR (architecture decision record).** A short record of a decision that is expensive to reverse, with its context and consequences. Accepted ADRs are not rewritten; a later ADR supersedes them. See the [decision log](/adr).

**API contract.** The committed [`openapi.json`](gh:openapi.json), generated from the backend, from which every client's request and response types derive. See [the API contract](../explanation/design/api-contract.md).

**Archive (portable archive).** A readable, browsable zip of a family's data, with an offline viewer inside. It can be imported into a family on another installation (the in-app import is off unless the operator sets `DM_ARCHIVE_IMPORT_ENABLED`). Its contents are decrypted, unlike a backup, and the person can add an optional passphrase that encrypts the whole file. See [file formats](file-formats.md).

## B

**Backup.** An encrypted, restorable zip of a family's data. It can be restored onto a fresh installation with the family's recovery phrase, without the original master key. See [Back up and restore](../how-to/self-hosting/back-up-and-restore.md).

**Boundary (encryption boundary).** The one audited code path through which plaintext is produced: `open_family_cipher`. See [open_family_cipher](#o).

**Bucket (rollup bucket).** An encrypted aggregate of one person's readings of one metric over one UTC hour or day, used to draw wide charts quickly. See [measurements](../explanation/design/measurements.md#rollups-hour-and-day-buckets-for-wide-charts).

## C

**Canonical value.** A measurement converted into its metric's single canonical unit, stored encrypted beside the value as entered. Arithmetic uses it. See [measurements](../explanation/design/measurements.md#original-and-canonical-values).

**Capability token.** A secret, usually in a link, that grants narrow access on its own, such as a share link or an invitation. The server stores only its hash and shows the raw token once. See [sharing and links](../explanation/security/sharing-and-links.md).

**Chunk (measurement chunk).** One immutable, compressed, encrypted day of one device series' readings, made by compaction. See [compaction](#c).

**Co-membership.** Several logins managing one family and sharing its key, such as two spouses. See [the family model](../explanation/design/family-model.md#three-ways-people-relate-to-a-familys-data).

**Compaction.** Optional packing of device readings older than a watermark into day chunks, after which the packed rows are deleted. A nightly job does it, or a chart read for a zero-standing-key family. Off by default (`DM_MEASUREMENT_COMPACTION`). See [measurements](../explanation/design/measurements.md#compaction-packing-old-device-history).

**Connection.** A two-sided, revocable consent link between two separate families. Connected families never share keys. See [the family model](../explanation/design/family-model.md).

**Coverage.** The envelope returned with rollup buckets, saying whether the bucket cache is complete, rebuilding or truncated, so a client never draws an unbuilt cache as an empty chart. See [measurements](../explanation/design/measurements.md#coverage-never-draw-a-confident-empty-chart).

## D

**DEK (data encryption key).** The per-family AES-256 key that encrypts every Tier 1 and Tier 2 field. In a legacy family it is stored only wrapped by the master key, and also by the recovery phrase. A zero-standing-key family has two, a standard key and a key for private items, and the server stores them wrapped only by the recovery phrase and for each member's login. See [the encryption model](../explanation/security/encryption-model.md).

**Decimation.** Thinning a long series for plotting with `max_points`, keeping each slice's lowest and highest reading. A decimated payload is never used for statistics. See [measurements](../explanation/design/measurements.md#why-charts-never-compute-statistics-over-buckets-or-sampled-data).

**Demo mode.** A public, read-only demonstration dataset and login. It is part of the hosted service's extension package: a server that runs the core alone has no demo. See [ADR-0020](/adr/0020-public-read-only-demo).

## E

**Egress.** Any path by which data leaves the encrypted store towards a person or system: export, share, report, AI processing, the public API. Every egress path honours Tier 2. See the [data tier reference](data-tiers.md).

**Envelope encryption.** Encrypting data with a data key and storing that key encrypted ("wrapped") by another key. A legacy family's DEK is wrapped by the master key. See [the encryption model](../explanation/security/encryption-model.md).

**`exclude_from_processing`.** A per-item flag that gives a record, document or medication Tier 2 treatment: no AI or background job reads it, and it is filtered from automated sharing and other egress. In the apps it appears as keeping an item private. See [data tiers](../explanation/security/data-tiers.md).

**Export.** A readable, decrypted copy of a family's data in JSON or FHIR, taken on demand. See [Export data](../how-to/self-hosting/export-your-data.md).

## F

**Family (unit).** The unit of tenancy and encryption, and the household people think in terms of. Each family has one data key. The code and API often say "unit". See [the family model](../explanation/design/family-model.md).

**Family member (person).** A person whose health is tracked, stored as a `FamilyMember`. A person may have no login. See [the family model](../explanation/design/family-model.md#people-and-logins-are-different-things).

**Feature flag.** An operator-controlled switch for an optional feature, with a registered default and optional targeting. Endpoints refuse a switched-off feature and the clients hide it. See [ADR-0015](/adr/0015-operator-feature-flags).

**FHIR.** HL7 Fast Healthcare Interoperability Resources, a standard format for health records. One of the export formats. See [file formats](file-formats.md).

## G

**Grain.** The resolution a chart reads: raw readings, hour buckets or day buckets, chosen by the span of the visible window. See [measurements](../explanation/design/measurements.md#grain-routing).

**Graduation.** Handing a managed person their own record: they create a login and move out into a family of their own in one step. See [the family model](../explanation/design/family-model.md#leaving-a-family).

## H

**Hidden feature.** A page a person has chosen to hide for themselves, stored on their account. It composes with feature flags: a page shows only when its flag is on and the person has not hidden it. See [ADR-0015](/adr/0015-operator-feature-flags).

**Hub (condition hub).** A dashboard for one condition or goal, assembled from tiles that the server resolves. See [ADR-0043](/adr/0043-server-resolved-condition-hubs).

## I

**`is_self`.** Marks the person record that is a login's own record: its node in the family tree and the start of its "me" views. See [the family model](../explanation/design/family-model.md#people-and-logins-are-different-things).

## K

**KMS (key management service).** Whatever holds the master key. It wraps and unwraps legacy families' keys and the server's own secrets; with `DM_TNO_MODE=enforce` it refuses family keys. The backend is chosen with `DM_KMS_BACKEND`: `local` (the key in the server's environment) or `service` (the KMS sidecar). See [configuration](configuration.md).

**KMS sidecar.** An optional separate service that holds the master key, so the API process never holds it. See [Keep the master key in the KMS sidecar](../how-to/self-hosting/run-the-kms-sidecar.md).

## M

**Managed person.** A family member with no login, such as a child or a grandparent. See [the family model](../explanation/design/family-model.md#people-and-logins-are-different-things).

**Master key.** The operator's root key. It wraps every legacy family's data key and the server's own secrets, and the sign-in keys derive from it. It does not open a zero-standing-key family. With the local backend it is `DM_MASTER_KEY`. See [Rotate the master key](../how-to/self-hosting/rotate-the-master-key.md).

**MCP (Model Context Protocol).** A protocol that lets AI assistants call tools. DossierMD has an MCP server for patients' assistants, behind the `mcp_connector` feature flag and off by default. See [the public API and MCP servers](../explanation/architecture/public-api-and-mcp.md).

**Member link.** A two-sided assertion, over an accepted connection, that a person in one family is the same person as one in another. It joins two family trees without sharing keys. See [the family model](../explanation/design/family-model.md).

**Membership.** The link between a login and a family, carrying a role. See [the family model](../explanation/design/family-model.md#roles).

**Move-out.** A person leaving a family with their own copy of their data, re-encrypted into a new family of their own. See [the family model](../explanation/design/family-model.md#leaving-a-family).

## O

**Offline vault.** The encrypted snapshot of recent data, and the queue of entries waiting to be sent, that the Android and iOS apps keep on the device. See [devices and offline data](../explanation/security/devices-and-offline-data.md).

**Offline viewer.** The self-contained web app inside every portable archive, which renders the archive's data from the file system with no server or network. Not to be confused with the viewer role. See [the offline archive viewer](../explanation/architecture/offline-viewer.md).

**`open_family_cipher`.** The only sanctioned way to decrypt or encrypt a family's data. It is audited and scoped to one family and one unit of work. See [the encryption model](../explanation/security/encryption-model.md).

**Operator.** The person or team running a DossierMD installation. An operator controls the master key and the software, and can therefore decrypt a legacy family's data at any time, and a zero-standing-key family's data by changing the software to keep a key a member sends. See [what an operator can see and do](../explanation/security/operator-access.md).

**Operator console.** The separate web app for operators ([`admin/`](gh:admin/)), with its own accounts and authentication realm, apart from patient logins. See [the operator console](../explanation/architecture/operator-console.md).

## P

**PAT (personal access token).** A token a person mints to use the public `/api/v1` API from their own scripts, with explicit scopes such as `measurements:read`. Tokens start `dmk_` and are stored only as hashes. See [ADR-0029](/adr/0029-public-api-with-personal-access-tokens).

**Pending role.** A requested owner or admin role that waits for an owner to confirm it. Until then the login keeps its current role; a login invited as owner or admin joins as a viewer. See [the family model](../explanation/design/family-model.md#roles).

## R

**`read_series`.** The one function that reads a measurement series, merging ordinary rows with unpacked chunks. See [measurements](../explanation/design/measurements.md#compaction-packing-old-device-history).

**Recovery phrase.** A family's last-resort key, shown once when the family is created. It can restore an encrypted backup without the master key, and lets a person who has lost their password back in. See [ADR-0010](/adr/0010-recovery-phrase-for-backups).

**Reference range.** The person's own low and high values for a metric, against which every reading's verdict is judged. A built-in range is only ever a suggestion. See [measurements](../explanation/design/measurements.md#reference-ranges-belong-to-the-person).

**Retention mode.** What a family keeps about a person who moves out: `full_copy`, `placeholder` or `placeholder_hereditary`. See [the family model](../explanation/design/family-model.md#leaving-a-family).

**Role.** A login's level of access within its family: owner, admin, member or viewer. See [the family model](../explanation/design/family-model.md#roles).

## S

**Shared record.** A record shared with a connected family, encrypted under its own content key that is wrapped for both families. Revoking it removes the recipient's copy of the key. See [sharing and links](../explanation/security/sharing-and-links.md).

**Sparse series.** A series with fewer than five readings in the visible window, which charts and analytics treat differently. See [measurements](../explanation/design/measurements.md#sparse-series).

**Step-up (recent authentication).** A fresh proof of identity, such as a password or passkey, that the server requires before a high-risk action like a bulk download or a new share. See [authentication and sessions](../explanation/security/authentication-and-sessions.md).

## T

**Tier 0, Tier 1, Tier 2.** The data sensitivity tiers. Tier 0 is operational metadata stored in plain text (record type, dates, ids). Tier 1 is medical content, encrypted with the family key; background jobs may read it under an audited grant. Tier 2 is private content, encrypted (under its own key in a zero-standing-key family) and excluded from all automated processing. See [data tiers](../explanation/security/data-tiers.md).

**Twin.** One piece of client logic implemented once per client and kept identical, pinned by shared test vectors. See [cross-platform parity](../explanation/design/cross-platform-parity.md) and the [twins reference](shared-logic-twins.md).

## U

**Unit.** The code's older name for a family. See [family](#f).

**Unit registry.** The versioned table of canonical units, accepted spellings, conversions and plausibility bounds for every known metric. See [measurements](../explanation/design/measurements.md#original-and-canonical-values).

**User (login).** An account that can sign in. A login belongs to exactly one family. See [the family model](../explanation/design/family-model.md#people-and-logins-are-different-things).

## V

**Viewer (role).** The read-only family role. Not to be confused with the offline viewer. See [the family model](../explanation/design/family-model.md#roles).

## W

**Worker.** The background process that runs queued and scheduled jobs: indexing for the assistant, compaction and reminders. See [background jobs](../explanation/architecture/background-jobs.md).
