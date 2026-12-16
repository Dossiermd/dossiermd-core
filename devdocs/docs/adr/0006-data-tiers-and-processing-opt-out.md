---
title: "ADR-0006: Data tiers 0/1/2 and the exclude_from_processing opt-out"
sidebar_label: "0006: Data tiers and opt-out"
sidebar_position: 6
sidebar_custom_props:
  area: "Encryption and privacy"
description: "Why every field is classed as Tier 0, 1 or 2, and how marking an item private keeps it out of automated processing and sharing."
---

# ADR-0006: Data tiers 0/1/2 and the `exclude_from_processing` opt-out

- **Status:** Accepted
- **Date:** 2026-06-29
- **Deciders:** Project maintainers

## Context

Encrypting every column would make the database unusable: the server could not filter
records by date, list a person's documents, schedule a reminder or count storage without
decrypting every row first. Encrypting nothing would defeat the point
([ADR-0004](/adr/0004-per-family-envelope-encryption)). And because the server holds the keys
([ADR-0005](/adr/0005-server-held-keys-not-end-to-end)), background jobs such as the
retrieval indexer and cron tasks are able to read medical content. Users needed a way to say
"not this one".

The first commit introduced `app/security/tiers.py` with three tiers, and a boolean
`exclude_from_processing` on `MedicalRecord` with the comment "When True, treat as Tier 2:
never index, never feed to agents."

## Options considered

### Encrypt everything

The strongest at-rest position, but every list, filter, sort and schedule would decrypt whole
tables. It also hides nothing that matters from someone who already has the keys.

### Encrypt by default, and nothing more

Two classes (plaintext metadata and encrypted content) cover storage, but give the user no
control over which content automated jobs may read.

### Three tiers plus a per-item flag (chosen)

Classify every stored field by sensitivity, decide storage and processing from the class, and
give each item a flag that moves its content into the strictest class.

## Decision

We classify every stored field into exactly one tier:

| Tier | Name | Examples | Storage | Automated processing |
| --- | --- | --- | --- | --- |
| 0 | Operational | record type, dates, member id, person names, sizes | plaintext, indexable | allowed |
| 1 | Medical | condition and medication names, notes, lab values, document bytes | AES-256-GCM under the family DEK | allowed, under an audited worker principal |
| 2 | Private | Tier-1 content of an item marked private | AES-256-GCM under the family DEK | never |

`Tier.is_processable` is true only for Tier 1. An item becomes Tier 2 when its
`exclude_from_processing` flag is set. Users see this as "Keep private". A family can set
`default_private` so new items start private.

Tier 2 is a processing and sharing opt-out, not a different encryption. Private items:

- never enter the retrieval index or the vector store
- are never read by worker jobs or AI features
- are never auto-shared to relatives or connected families, and are left out of physician
  reports, share links, and other outward paths
- are still decrypted to show them to the family's own users, and are included in the user's
  own export and backup (that is the user taking their own data)

Every new egress path must apply the same filter. This is one of the binding security rules
in the repository's root guidance.

## Consequences

- **The database stays queryable.** Tier-0 columns carry the indexes. Lists, windows, counts,
  reminders and quotas work without decryption.
- **Tier 0 leaks shape.** Anyone who can read the database sees which people exist, what
  kinds of records they have and when. Names of people are Tier 0. Reviews hold the line on
  what is allowed into Tier 0: the measurement chunk table, for instance, stores identity, time
  window and count, and never value aggregates, because minima and averages are medical data
  ([ADR-0026](/adr/0026-measurement-compaction)).
- **The flag spread to more models.** It started on medical records. It now exists on
  documents, calendar events, supplements and medications (added 2026-07-12 for reproductive
  privacy), lab panels, cycle and pregnancy data, genetics, treatment cycles and reports.
- **Every egress path has to remember it.** The filter is a rule, not an automatic property of
  the data. A shared module decides, from Tier-0 metadata alone, whether a set of
  sources may be processed or released, and large test suites check the egress paths. A new export,
  share, report or agent feature that forgets the filter would leak private items.
- **Private is not hidden from the operator.** See the trade-off in
  [ADR-0005](/adr/0005-server-held-keys-not-end-to-end).
- **Revisit if** users need content the server cannot read at all. The storage shape would
  allow Tier 2 to be encrypted on the client under a key the server does not hold, but the key
  management for that does not exist.

The [data tier reference](../reference/data-tiers.md) lists which egress paths honour Tier 2.

## Where it lives

- [`app/security/tiers.py`](gh:app/security/tiers.py): the `Tier` enum and `is_processable`
- [`app/models/record.py`](gh:app/models/record.py): `exclude_from_processing` on
  `MedicalRecord`
- [`app/models/family.py`](gh:app/models/family.py): `default_private` on `Family`
- [`app/services/private_egress.py`](gh:app/services/private_egress.py): the shared private
  source closure used by processing and egress paths
- [`app/rag/indexer.py`](gh:app/rag/indexer.py): the indexer skips private sources
- [`tests/test_rag_tier2.py`](gh:tests/test_rag_tier2.py),
  [`tests/test_private_egress.py`](gh:tests/test_private_egress.py) and
  [`tests/test_private_processing.py`](gh:tests/test_private_processing.py)
