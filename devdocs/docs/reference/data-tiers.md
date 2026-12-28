---
title: "Data tier reference"
sidebar_label: "Data tiers"
sidebar_position: 6
description: "Lookup tables for DossierMD's data tiers: the private flag per domain, the plaintext columns, and what every egress and processing path does with Tier 1 and Tier 2 data."
---

# Data tier reference

Lookup tables for the tier model: which domains carry the private flag, which columns are plaintext, and what each path that processes data or carries it out of a family does with each tier. The reasoning is in [Data tiers and the processing opt-out](../explanation/security/data-tiers.md); the cryptography is in [The encryption model](../explanation/security/encryption-model.md).

## Tiers

| Tier | Name | At rest | Automated processing | Defined in |
| --- | --- | --- | --- | --- |
| 0 | Operational | plaintext | allowed | [`Tier.OPERATIONAL`](gh:app/security/tiers.py#Tier.OPERATIONAL) |
| 1 | Medical | AES-256-GCM under the family DEK (legacy) or `DK_Standard` (zero-standing-key) | allowed, through `open_family_cipher` | [`Tier.MEDICAL`](gh:app/security/tiers.py#Tier.MEDICAL) |
| 2 | Private | AES-256-GCM under the family DEK (legacy) or `DK_Private` (zero-standing-key) | never | [`Tier.PRIVATE`](gh:app/security/tiers.py#Tier.PRIVATE) |

Tier 2 is Tier 1 content whose row has `exclude_from_processing = true`. In a legacy family (custody mode `legacy_kms`, created under `DM_TNO_MODE=compat`) it uses the same key as Tier 1. In a zero-standing-key family (`tno_v3`, created under `enforce`) it is written to the private key slot, `DK_Private`, which personal access tokens, assistant connector tokens, the 72-hour recovery escrow and non-export worker tickets never hold ([`_resolve_slot_key`](gh:app/security/envelope.py#_resolve_slot_key)). See [The encryption model](../explanation/security/encryption-model.md#zero-standing-key-families).

## Egress purposes

Every filtered path builds its query with [`source_predicate`](gh:app/services/private_egress.py#source_predicate) and one of three purposes ([`EgressPurpose`](gh:app/services/private_egress.py#EgressPurpose)):

| Purpose | Private rows | Family or person with a pending erasure | Files the scanner has not approved |
| --- | --- | --- | --- |
| `processing` | excluded | excluded | excluded by default |
| `public_share` | excluded | excluded | excluded by default |
| `copy_of_record` | included | excluded | excluded by default |

The predicate runs in SQL before any ciphertext column is selected and before any limit, count or decryption. It also applies the parent closure listed under [Inherited privacy](#inherited-privacy).

## The private flag by domain

| Domain | Model and column | Default | Notes |
| --- | --- | --- | --- |
| Medical records | [`MedicalRecord.exclude_from_processing`](gh:app/models/record.py) | `false`, or the family's `default_private` | |
| Documents | [`Document.exclude_from_processing`](gh:app/models/document.py) | `false`; clients pre-fill from `default_private` | Set at upload or inherited from a private record; never parsed when true |
| Medications and supplements | [`Supplement.exclude_from_processing`](gh:app/models/supplement.py) | `false`, or the family's `default_private` | |
| Lab panels | [`LabPanel.exclude_from_processing`](gh:app/models/lab.py) | `false` | Lab results inherit it |
| Cycle-tracking days | [`CycleLog.exclude_from_processing`](gh:app/models/cycle.py) | `false`; clients pre-fill from `default_private` | |
| Pregnancies | [`Pregnancy.exclude_from_processing`](gh:app/models/pregnancy.py) | `false`, or the family's `default_private` | No outward or processing path reads pregnancies; they ride only the family's own copies |
| Treatment cycles | [`TreatmentCycle.exclude_from_processing`](gh:app/models/treatment.py) | `false` | |
| Calendar events | [`CalendarEvent.exclude_from_processing`](gh:app/models/schedule.py) | `false` | Kept when the linked source is deleted; a private treatment cycle's reminder carries it, so each next occurrence is private too |
| Genetic variants | [`GeneticVariant.exclude_from_processing`](gh:app/models/genetics.py) | **`true`** | No outward path reads genetics at all |
| Condition hubs | [`Hub.inherited_private`](gh:app/models/hub.py) | `false` | Set permanently once the hub's condition is private |
| Journal entries | none | n/a | Readable only through [`require_journal_access`](gh:app/services/journal.py) |

## Inherited privacy

A row is treated as private when any of these is private ([`PARENTS`](gh:app/services/private_egress.py#PARENTS) and [`_predicate`](gh:app/services/private_egress.py#_predicate)):

| Row | Inherits from |
| --- | --- |
| Calendar event | its linked record, document, medication or treatment cycle |
| Lab result | its lab panel |
| Lab panel | the document it was read from |
| Hub | its condition record |
| Document | a record that it, or its collection, is attached to |
| Document collection | any document in it, including one an archive left out or an import had to skip; a record it is attached to |
| Notification | the event, medication, document or record it is about |

## Plaintext (Tier 0) columns

Columns stored in plaintext, by domain. The table names the columns that carry meaning; ids, foreign keys and bookkeeping columns (storage references, status and version counters) are also plaintext. The Encrypted column lists what is sealed under the family key.

A zero-standing-key family changes a few of these columns ([`app/security/tno_metadata.py`](gh:app/security/tno_metadata.py), [ADR-0060](/adr/0060-tno-metadata-and-connector-limits)):

| Column | Stored as |
| --- | --- |
| `FamilyMember.display_name` | empty; the name is encrypted in `display_name_ciphertext` |
| `Document.filename`, `Document.display_name` | `redacted.bin` and empty; both are encrypted in `filename_ciphertext` |
| `LabPanel.panel_type`, `LabResult.analyte`, `Immunization.vaccine_code`, `Assessment.questionnaire_key`, `CalendarEvent.questionnaire_key`, `Measurement.custom_metric` | `h1:` and a keyed HMAC under `DK_Standard`, so equal values match without being readable |
| `MetricRange.custom_metric`, `MeasurementAnnotation.custom_metric` | the same `h1:` keyed HMAC as `Measurement.custom_metric`; the name itself is encrypted in `custom_metric_ciphertext` |

Every other column in the table stays plaintext in both custody modes. Logins of a zero-standing-key family keep an OPAQUE record and wrapped key material instead of a password hash.

| Domain | Plaintext columns | Encrypted |
| --- | --- | --- |
| Logins ([`User`](gh:app/models/user.py)) | email, display name, country, coarse location cell (about 55 km, opt-in), timezone and display preferences, favourite hub ids, consent statements, the sign-in record (an OPAQUE record, or an Argon2id password hash for an older account), status flags | n/a (TOTP secrets are wrapped by the master key; TOTP recovery codes are stored as SHA-256 digests) |
| Families ([`Family`](gh:app/models/family.py)) | family name, `default_private` | n/a |
| People ([`FamilyMember`](gh:app/models/family.py)) | display name, relationship label, sex, birth year, birth date, deceased flag and date, blood group, journal visibility, linked login, photo metadata | profile photo |
| Medical records ([`MedicalRecord`](gh:app/models/record.py)) | record type, dates and date precision, coding system name, hereditary flag, inheritance pattern, private flag | title, body, code and display, details |
| Measurements ([`Measurement`](gh:app/models/measurement.py)) | metric type, custom metric name, unit and the unit as typed, canonical unit, time measured, source, source app, the login that wrote it (`written_by_user_id`), a mark on a copy whose original was deleted (`left_behind`) | value, second value, notes, canonical value |
| Compacted measurement chunks ([`MeasurementChunk`](gh:app/models/measurement.py)) | member, metric, custom metric name, unit and the unit as typed, source, source app, day, time window, count | the readings, including their individual times |
| Measurement rollups ([`MeasurementDailyRollup`](gh:app/models/measurement.py)) | member, metric, custom metric name, day, grain, hour | the bucket statistics |
| Documents ([`Document`](gh:app/models/document.py)) | file name, display name, content type, size, document type, document date, tags, collection, scan and parse state, private flag | file bytes, extracted text, extraction metadata, extraction candidates |
| Document collections | name, type, date, whether an import is missing a private file | n/a |
| Medications and supplements ([`Supplement`](gh:app/models/supplement.py)) | kind, frequency, dose schedule, active state, dates, coding system name, supply-tracking flag, private flag | name, brand, dose, ingredient or medication class and the rest of the payload |
| Personal ranges and favourites ([`MetricRange`](gh:app/models/metric_range.py)) | member, metric type, custom metric name, unit, the range bounds and target, favourite flag | the custom metric name, in a zero-standing-key family |
| Chart notes ([`MeasurementAnnotation`](gh:app/models/annotation.py)) | member, metric type, custom metric name, time | the note; the custom metric name, in a zero-standing-key family |
| Calendar events ([`CalendarEvent`](gh:app/models/schedule.py)) | event type, metric type or custom metric name, scheduled date, time and zone, recurrence, status, private flag | title, notes, location |
| Cycle days ([`CycleLog`](gh:app/models/cycle.py)) | date, private flag | flow, symptoms, mood, notes |
| Lab panels ([`LabPanel`](gh:app/models/lab.py)) | collection date, panel type, fasting flag, source, private flag | panel name, lab name, notes |
| Lab results ([`LabResult`](gh:app/models/lab.py)) | analyte code (for example `hba1c`), collection date | value, unit, reference range, flag, notes |
| Genetic variants ([`GeneticVariant`](gh:app/models/genetics.py)) | person, test date, private flag | gene, variant, zygosity, classification, condition, lab, notes |
| Journal entries ([`JournalEntry`](gh:app/models/journal.py)) | person, date | text, mood, tags, linked conditions |
| Search chunks ([`RecordChunk`, `DocumentChunk`](gh:app/models/embedding.py)) | parent id, chunk index, embedder id | chunk text, embedding vector |
| Measurement data sources ([`HealthDataSource`](gh:app/models/measurement.py)) | source label, such as an imported file's name | n/a |
| Audit log | actor, action, family, resource id, a fixed reason chosen by the server (never caller or patient text), time, a client label; the client IP address for verified requests | n/a |

## Egress paths: copies of record

Paths where the family takes its own data. Private items are included and keep their flag.

| Path | Tier 1 | Tier 2 | Journals | Code |
| --- | --- | --- | --- | --- |
| Encrypted family backup (`backup`, in-app download) | ciphertext, never decrypted | ciphertext, never decrypted | ciphertext | [`app/backup/archive.py`](gh:app/backup/archive.py) |
| Portable archive (`archive`, in-app download, any role) | decrypted | decrypted, flag preserved | only those the requester may read | [`app/export/portable.py`](gh:app/export/portable.py), [`app/services/export_jobs.py`](gh:app/services/export_jobs.py) |
| Readable export, JSON or FHIR (`export`, in-app download, any role) | decrypted records, people, relationships, document metadata | decrypted; JSON marks private records `excluded_from_processing: true`, FHIR carries them without a marker, and document metadata rows carry no flag | not included | [`app/export/exporter.py`](gh:app/export/exporter.py), [`app/export/fhir.py`](gh:app/export/fhir.py) |
| Measurement CSV export | decrypted | n/a (measurements have no private flag) | n/a | [`app/services/measurement_export.py`](gh:app/services/measurement_export.py) |
| Move-out and graduation copy | decrypted, then re-encrypted under the new family's key | included; refused when the keys at hand can't open one (a graduation link holds no private key) | the leaving person's own journal | [`app/services/moveout.py`](gh:app/services/moveout.py) |
| Installation backup (`regional-restore` restores it) | inside an encrypted database dump | inside an encrypted database dump | inside the dump | [`app/backup/regional.py`](gh:app/backup/regional.py) |

Notes:

- The encrypted family backup carries the recovery-wrapped key, not the master-key wrap (a zero-standing-key family has no master-key wrap). It omits logins, memberships, sessions, capability links, invitations, audit logs, notifications, search chunks, rollups, assistant threads and Email-in staging, plus any tables an extension excludes ([`BACKUP_EXCLUDED_TABLES`](gh:app/backup/archive.py#BACKUP_EXCLUDED_TABLES)). Tier 0 columns are plaintext in its manifest.
- The portable archive excludes assistant threads and messages. An archive built as a background job is stored encrypted in the database or file store for 24 hours, for download, then pruned: sealed to the family's vault key in a zero-standing-key family, under the family key otherwise. Journals are filtered by [`readable_journal_member_ids`](gh:app/services/journal.py#readable_journal_member_ids): a user gets the journals they may read; only the `cli` and `moveout` worker identities get every journal; any other worker gets none. The direct download can be wrapped in a passphrase container ([`app/export/archive_crypto.py`](gh:app/export/archive_crypto.py)).
- The installation backup seals each object under a random 32-byte key that is itself sealed with RSA-OAEP-SHA256 to an offline custody public key of at least 3072 bits ([`app/backup/regional_crypto.py`](gh:app/backup/regional_crypto.py)). The worker that writes it holds nothing that can decrypt it.

## Egress paths: outward shares

Paths that send data to someone outside the family.

| Path | Tier 1 | Tier 2 | Journals and genetics | Code |
| --- | --- | --- | --- | --- |
| Physician report link | chosen sections, decrypted into the report | excluded from every section | never | [`app/services/report_share.py`](gh:app/services/report_share.py) |
| Family history in a report | relatives' hereditary conditions, without relatives' names | excluded | n/a | [`app/services/hereditary.py`](gh:app/services/hereditary.py) |
| Scheduled report email | sends a report link built as above; the email names neither the person nor the report | excluded | never | [`app/services/report_schedule.py`](gh:app/services/report_schedule.py) |
| Break-glass emergency release to a connected family | as a report link | private records and documents only if the grant has `include_private`; private medications, labs, cycle days and treatment cycles always excluded | never | [`app/services/breakglass.py`](gh:app/services/breakglass.py), [`app/models/breakglass.py`](gh:app/models/breakglass.py) |
| Emergency card a family member prints or shares from the app | allergies, conditions, current medications and emergency contacts | private allergies, conditions and medications are included; the app says so on screen first | never | [`emergencyCard.ts`](gh:web/src/lib/emergencyCard.ts), [`EmergencyCard.kt`](gh:android/app/src/main/java/com/dossiermd/ui/EmergencyCard.kt), [`EmergencyCard.swift`](gh:ios/DossierMD/UI/EmergencyCard.swift) |
| Hub share link and hub print | the hub's tiles | a hub on a private condition is refused (409 `private_source`); private items are dropped and listed to the owner | mood tiles from the journal are dropped | [`app/services/hubs/egress.py`](gh:app/services/hubs/egress.py), [`app/services/hubs/share.py`](gh:app/services/hubs/share.py) |
| Document or collection share link | the file; the share email names neither the person nor the file | refused (409 `private_source`) | n/a | [`app/services/share_link.py`](gh:app/services/share_link.py) |
| Record share with a connected family | re-encrypted under a per-share CEK | refused (409 `private_source`); making the record private later revokes the share | n/a | [`app/services/sharing.py`](gh:app/services/sharing.py) |
| Hereditary propagation to connected families | hereditary records shared automatically | never propagated | n/a | [`app/services/propagation.py`](gh:app/services/propagation.py) |
| Caregiver overview and caregiver digest email | counts, statuses and the dates of the last lab result and appointment; the email carries counts and a link | excluded from counts | n/a | [`app/services/caregiver.py`](gh:app/services/caregiver.py) |
| Weekly digest email | Tier 0 counts and a link only | excluded from counts | n/a | [`app/services/digest.py`](gh:app/services/digest.py) |
| Public API `/api/v1` (personal access tokens) | people, records, documents, events, labs, measurements, medications | filtered in SQL before limits; a private medication cannot be logged (`404`); files the malware scan removed are not listed | cycle, journal, genetics, insurance, intake, inbox and support are not exposed | [`app/api/v1/`](gh:app/api/v1/) |
| Assistant connector (patient MCP) | the same filtered reads; results go to the assistant's provider on the user's instruction | filtered in SQL before limits; files the malware scan removed are not listed, counted, found or fetched | cycle, journal, genetics, insurance, intake, inbox and support are not registered | [`app/mcp_patient/reads.py`](gh:app/mcp_patient/reads.py) |
| Calendar reminders for medications | reminder title is "Take" and the item's name | title is "Medication reminder" or "Supplement reminder" | n/a | [`app/services/supplement.py`](gh:app/services/supplement.py) |
| Android and iOS home-screen widgets, and the watch complications fed from them | item and event names | neutral label ("Medication reminder", "Supplement reminder" or "Reminder") | n/a | [`WidgetRefresh.kt`](gh:android/app/src/main/java/com/dossiermd/widget/WidgetRefresh.kt), [`WidgetRefresh.swift`](gh:ios/DossierMD/Data/WidgetRefresh.swift) |

In a family with a server-held key, report links and digests are rebuilt from live data on every read, so an item made private drops out of them. In a zero-standing-key family, links, scheduled runs and emergency copies are sealed on a member's device in advance, with the same Tier 2 rules applied when the server builds them; the server records each copy's sources and deletes the copy when one becomes private or is deleted, and re-checks the sources on every read ([sealed copies](../explanation/security/sharing-and-links.md#sealed-copies-in-a-zero-standing-key-family), [`app/services/outward.py`](gh:app/services/outward.py)). A condition hub cannot be shared by link in such a family. For a medical record, [`retire_source_egress`](gh:app/services/private_egress.py#retire_source_egress) also runs in the same transaction: it revokes the record's shares with other families (deleting the recipient's key wrap), revokes report links that name the record or a hub built on it, marks attached documents and the lab panels and events linked to them private, and revokes share links to those documents and their collections.

## Processing paths

Automated jobs and features that decrypt data inside the server.

| Path | Tier 1 | Tier 2 | Code |
| --- | --- | --- | --- |
| Search indexing for the assistant (RAG) | chunked, embedded, stored encrypted | never indexed | [`app/rag/indexer.py`](gh:app/rag/indexer.py) |
| Assistant retrieval | decrypted and ranked in memory | filtered at query time, including stale chunks | [`app/rag/retrieval.py`](gh:app/rag/retrieval.py) |
| Assistant structured context | current medications and supplements, treatment cycles, allergies and intolerances, immunizations, lab history, latest measurements, cycle, sleep, workouts, nutrition | excluded | [`app/rag/structured.py`](gh:app/rag/structured.py) |
| Record explanations | selected evidence | excluded | [`app/services/record_explanations/sources.py`](gh:app/services/record_explanations/sources.py) |
| Document parsing, OCR and lab extraction | parsed in the restricted runner | not parsed | [`app/services/documents.py`](gh:app/services/documents.py) |
| Malware scanning | streamed to ClamAV | decrypted by the `malware-scan` worker and streamed to ClamAV; nothing extracted | [`app/services/file_scan.py`](gh:app/services/file_scan.py) |
| In-app search | per-family index held in API process memory | not in the shared index; a person can ask for their own private medications, scanned per request and not cached | [`app/services/search_index.py`](gh:app/services/search_index.py), [`app/api/search.py`](gh:app/api/search.py) |
| Voice logging | spoken names matched to active medications | private items are not matched and not sent as transcription hints | [`app/api/voice.py`](gh:app/api/voice.py) |
| Email in | text extraction and suggestions for mail from trusted senders | `#private` in the subject: headers and part list only, no extraction, no AI, filed documents marked private. Suggested appointments are never matched to a private event, and a filing that is not private cannot change one (`422`) | [`app/services/inbound_mail/process.py`](gh:app/services/inbound_mail/process.py) |
| Measurement compaction and rollups | decrypted by worker identities | n/a (measurements have no private flag) | [`app/services/measurement_compaction.py`](gh:app/services/measurement_compaction.py) |

In a zero-standing-key family a worker decrypts only with the keys in a ticket a member's request queued, valid for up to 30 minutes ([`app/security/worker_ticket.py`](gh:app/security/worker_ticket.py#VAULT_TICKET_TTL_SECONDS)); a scheduled job that finds none skips the family. Only an export ticket can hold `DK_Private`.

The server's own AI features send nothing to an external provider unless `DM_AI_EXTERNAL_ENABLED=true`. The assistant connector is different: the person's own assistant fetches the data, on their instruction. Both are covered in [AI features and where data goes](../explanation/security/ai-and-data-egress.md).

## Tests

- [`tests/test_private_egress.py`](gh:tests/test_private_egress.py) and [`tests/test_private_egress_consumers.py`](gh:tests/test_private_egress_consumers.py): the predicate and its consumers
- [`tests/test_rag_tier2.py`](gh:tests/test_rag_tier2.py): Tier 2 on the search index and retrieval
- [`tests/test_journal_egress.py`](gh:tests/test_journal_egress.py): journals on export paths
- [`tests/test_reproductive_privacy.py`](gh:tests/test_reproductive_privacy.py): private medications and cycle days
