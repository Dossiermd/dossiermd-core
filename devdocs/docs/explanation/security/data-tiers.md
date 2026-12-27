---
title: "Data tiers and the processing opt-out"
sidebar_label: "Data tiers"
sidebar_position: 3
description: "Why DossierMD sorts every field into three tiers, what the Keep private flag does and does not do, and how each path out of the system must respect it."
---

# Data tiers and the processing opt-out

DossierMD sorts every stored field into one of three tiers, and lets people mark individual items "Keep private". This page explains why the tiers exist, what "Keep private" means precisely, and the rule every path that carries data out of a family must follow. The complete list of those paths is in the [Data tier reference](../../reference/data-tiers.md).

## The three tiers

The tiers are defined once, in [`app/security/tiers.py`](gh:app/security/tiers.py):

| Tier | Name | Stored as | Automated processing |
| --- | --- | --- | --- |
| 0 | Operational | plaintext | may read it |
| 1 | Medical | AES-256-GCM under the family's standard key | may read it, through the audited boundary |
| 2 | Private | AES-256-GCM under the family's private key (zero-standing-key families) or the standard key (older families) | never |

**Tier 0** is metadata the server needs without a key: record types, dates, the time of a measurement, a person's display name, a file name, which items are due today. Keeping it in plaintext lets the server list, sort, filter, page and schedule without opening any family's key. The trade-off is that Tier 0 is visible to anyone who can read the database (see [The encryption model](encryption-model.md#what-is-encrypted-and-what-is-not)).

**Tier 1** is the medical content: condition names, medication names and doses, measurement values, lab results, notes, documents and their extracted text. It is encrypted at rest. The server decrypts it to serve the family's own requests, and background jobs (the search indexer, reminders, reports, the assistant) may decrypt it under a named, audited worker identity. In a zero-standing-key family a background job can do so only with a key a member's request handed it, for at most 30 minutes ([The encryption model](encryption-model.md)).

**Tier 2** is Tier 1 content that its owner has removed from automated processing. In a family created under `DM_TNO_MODE=enforce` (a zero-standing-key family) it is encrypted under a second key, `DK_Private`, which the server receives only when a member's request needs it. In an older family created under `compat`, it is encrypted with the same key as Tier 1. In both, the rule is the same: no automated job may read it, and it does not leave the family through any outward sharing path except where the owner explicitly includes it.

[ADR-0006](/adr/0006-data-tiers-and-processing-opt-out) records the decision. [The life of a reading](life-of-a-reading.mdx) shows a measurement's Tier 0 and Tier 1 fields at every step from the phone to a backup.

## Why tiers exist

DossierMD is designed so the server can do useful work: search, reminders, charts, physician reports, hereditary risk across connected families, an optional assistant. All of that needs plaintext (see [Why the server holds the keys](encryption-model.md#why-the-server-holds-the-keys)). Tiers make two things explicit:

1. **What the server can see without a key** (Tier 0), so that list is deliberate and reviewed per column.
2. **What the person has taken out of the system's hands** (Tier 2), so that "do not let anything automated read this, and do not let it leave" is a rule the code enforces in one place.

Some data is sensitive enough that the person may not want even an on-premises model to read it, or may not want it in a report a caregiver sets up: an HIV or STI test, contraception, a psychiatric medication, a pregnancy. The private flag is the lever for that, and it exists on the domains where such data lives.

## The "Keep private" flag

In the code the flag is `exclude_from_processing`, a plaintext boolean column. It exists on:

| Domain | Model | Default |
| --- | --- | --- |
| Medical records | [`MedicalRecord`](gh:app/models/record.py) | off, or the family's default |
| Documents | [`Document`](gh:app/models/document.py) | off; set at upload, or inherited from a private record it is attached to |
| Medications and supplements | [`Supplement`](gh:app/models/supplement.py) | off, or the family's default |
| Lab panels | [`LabPanel`](gh:app/models/lab.py) | off |
| Cycle-tracking days | [`CycleLog`](gh:app/models/cycle.py) | off; the apps pre-fill the family's default |
| Pregnancies | [`app/models/pregnancy.py`](gh:app/models/pregnancy.py) | off, or the family's default |
| Treatment cycles | [`TreatmentCycle`](gh:app/models/treatment.py) | off |
| Calendar events | [`CalendarEvent`](gh:app/models/schedule.py) | off; an event linked to a private item counts as private |
| Genetic variants | [`GeneticVariant`](gh:app/models/genetics.py) | **on** |

A family can set `default_private`, which makes "Keep private" the starting value for new items ([`Family.default_private`](gh:app/models/family.py)). The server applies it to new records, medications and pregnancies; the apps pre-fill it for cycle days and document uploads. This exists for reproductive and sexual health medication, where the safe default for some households is private. A person can still change it per item.

Genetic variants are private by default and are not wired into any outward path at all: no report section, no share, no search, no assistant. They travel only in the family's own copies: the backup, the portable archive and a move-out copy.

The flag is plaintext so filters can run in SQL before anything is decrypted. It reveals that an item is private. It does not reveal what the item is: the name, dose or result stays encrypted.

### What the flag does not do

"Keep private" is a processing and egress rule. Three limits are deliberate and worth stating plainly:

- **It does not hide the item from the family.** Every member of the family who can read the family's data sees private items in the app. The flag controls machines and outward paths, not the people in the family.
- **It does not keep the content from the server during a request.** In a zero-standing-key family, Tier 2 content is encrypted under `DK_Private` ([the slot rule](gh:app/security/envelope.py#_resolve_slot_key)). Personal access tokens, assistant connector tokens, the 72-hour recovery escrow and every background job other than an export never hold that key, but a member's device sends it when a request asks for it, and the server can then decrypt private content for the length of that request. The family's recovery phrase also opens it. In an older family under `compat`, there is no separate key: Tier 2 content is under the same key as Tier 1, and the server, and whoever operates it, can decrypt it.
- **It does not stop every worker from touching the bytes.** A private document is still decrypted by the `malware-scan` worker so it can be streamed to the local ClamAV daemon. Nothing is extracted, parsed or indexed on that path, and the scan writes its own audit row ([`app/services/file_scan.py`](gh:app/services/file_scan.py)).

Journals are handled differently. A daily journal entry has no private flag because it is private by construction: once a person has their own login, their journal is readable only by them unless they share it with the family, and even the family's owner cannot open it otherwise. For a person who has never had a login, family members with the `member` role or above, who keep that person's record, can read it ([`journal_access_allowed`](gh:app/services/journal.py)). Journal entries never appear in reports, shares, the public API or the assistant connector. In an older family that separation is access control on the server, not cryptography: the entries are encrypted under the family key like everything else. In a zero-standing-key family the written text of a claimed person's entry must arrive already encrypted by their own app under a key the server never holds, and a plaintext entry is refused ([`app/api/journal.py`](gh:app/api/journal.py#put_entry)). When the author shares the journal with the family, their app asks first, then saves the words again under `DK_Private` so that the family can read them ([`save_journal_words`](gh:app/api/journal.py#save_journal_words)); making it private again seals them again. The mood and other fields are stored under `DK_Private`.

## The rule every egress path follows

A path out of a family is any code that sends family data somewhere other than the family's own authenticated app: a report link, an email, another family, a model, the public API, a widget on a lock screen. There are three kinds of purpose, defined as `EgressPurpose` in [`app/services/private_egress.py`](gh:app/services/private_egress.py#EgressPurpose):

| Purpose | Paths of this kind | Private items |
| --- | --- | --- |
| `processing` | automated jobs and derived views: search indexing, the assistant, document parsing, record explanations, hereditary propagation, digests, the caregiver overview, the public API's lists | excluded |
| `public_share` | explicit releases: report links, document and hub share links, shares with another family, public API file downloads | excluded |
| `copy_of_record` | the family taking its own data: backup, readable export, portable archive, move-out | included, with the flag preserved (except in the FHIR export, which has no field for it) |

`processing` and `public_share` exclude private rows in the same way; the purpose records why the data is leaving.

Filtered paths build their query with one SQL predicate, [`source_predicate`](gh:app/services/private_egress.py#source_predicate), applied **before** any ciphertext is selected, before any limit or count, and before anything is decrypted. Because it runs before limits and counts, a page of results or a count never includes private items, even as a number. Because it runs before decryption, private plaintext never enters memory on a processing path. The encrypted backup is the one copy that needs no filter: it never decrypts anything.

The predicate also follows links between items, because privacy has to be inherited to be meaningful:

- a calendar event linked to a private record, document, medication or treatment cycle is treated as private,
- a lab result inherits its panel's privacy, and a lab panel inherits the privacy of the document it was read from,
- a document attached to a private record is treated as private, and so is a document collection containing one,
- a condition hub built on a private condition is marked `inherited_private` permanently, even if the link is later removed,
- a notification inherits the privacy of the item it is about.

The predicate also excludes a family or a person whose erasure is pending, so no egress path serves data that is being deleted.

### Making an item private later

Report links, digests and the assistant read live data, so an item made private drops out of them on the next read. For a medical record, which can also have standing outward copies, turning on "Keep private" retires those copies at once, in the same transaction ([`retire_source_egress`](gh:app/services/private_egress.py#retire_source_egress)):

- every share of the record with another family is revoked and the recipient's key wrap is deleted,
- report links that name the record or a hub built on it are revoked, and the hub is marked `inherited_private`,
- documents attached to the record, and lab panels and calendar events linked to them, are marked private permanently, and share links to those documents and their collections are revoked,
- the record's search chunks are deleted.

A document that becomes private by inheritance can leave stale search chunks until the next reindex, so retrieval re-checks the flag on every query and never returns them ([`app/rag/retrieval.py`](gh:app/rag/retrieval.py)).

A copy that has already left cannot be recalled. A report someone opened and saved, an email that was delivered, or a record another family received and already read stays with them.

## Examples

**A contraception prescription.** The person adds it as a medication and leaves "Keep private" on (or the family default puts it on). It shows in their medication list and the family can see it. It is left out of physician reports, the caregiver digest, the assistant's context, the shared search index, the public API and the assistant connector. Its calendar reminder is titled "Medication reminder" rather than "Take" followed by its name ([`app/services/supplement.py`](gh:app/services/supplement.py)), and the Android and iOS home-screen widgets show a neutral label. The person can still find it in search by asking for their own private medications, which is a per-request scan that is never cached.

**Cycle tracking.** A cycle day can carry intimacy, ovulation test results and symptoms. The details are encrypted; marking the day private keeps it out of reports and the assistant's structured context. The public API and the assistant connector have no route or tool that reads cycle days, private or not.

**A positive HIV result.** The lab panel can be marked private. It is then excluded from report links, the caregiver overview, the public API and the assistant. A panel read from a document that was uploaded as private is private too. In the family's own portable archive it is present, with its flag, so the choice survives an export and re-import.

**A hereditary condition.** A condition marked hereditary can be shared automatically with connected families that contain a blood relative ([`app/services/propagation.py`](gh:app/services/propagation.py)). If it is also private, it is never propagated, and it is left out of the family-history section of physician reports ([`app/services/hereditary.py`](gh:app/services/hereditary.py)). The family's own family-history view in the app still shows it.

## The exception: emergency access

Two outward paths can include private items. The first is a **break-glass** emergency release. An owner sets up a grant in advance for a connected family; when someone in that family asks, the owner has a veto window (24 hours by default, configurable from 0 to 7 days) before anything is released. Only if the owner explicitly turned on "include private" when creating the grant does the released report include private **records and documents** ([`app/models/breakglass.py`](gh:app/models/breakglass.py)). Private medications, lab panels, cycle days and treatment cycles stay out even then, and genetics is never a report section. In a zero-standing-key family the release is a copy sealed in advance, and a copy that includes private items can be prepared only on the device of the person who created the grant ([sealed copies](sharing-and-links.md#emergency-access)). Turning "include private" off later revokes a released link that carried private items, and such a link is never reissued ([`end_links_beyond_terms`](gh:app/services/breakglass.py#end_links_beyond_terms)).

## The emergency card

The second path is the **emergency card**. A family member opens it in the app and prints it or shares it as text. It lists allergies, conditions and medications, private ones too, because a missing allergy can do harm in an emergency. When it holds private entries, the app says so before anyone prints or shares it. The server never sends it anywhere.

## Adding a new egress path

The binding rule for contributors is short: any new export, share, report or agent path filters `exclude_from_processing`. In practice that means building its query with `source_predicate` and the right `EgressPurpose`, and adding it to the tests that walk egress consumers (`tests/test_private_egress*.py`). If a new domain can hold sensitive content, it needs its own flag, its own row in the predicate's parent closure if it links to other items, and a decision recorded for each existing egress path.

## Related

- [Tier lab](../../playground/tier-lab.mdx): set a sample record's privacy and see which ways out carry it
- [Data tier reference](../../reference/data-tiers.md): every egress path and what it does with each tier
- [AI features and where data goes](ai-and-data-egress.md)
- [Sharing, invitations and capability links](sharing-and-links.md)
- [ADR-0006](/adr/0006-data-tiers-and-processing-opt-out)
