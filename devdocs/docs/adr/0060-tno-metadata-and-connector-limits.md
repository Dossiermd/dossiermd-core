---
title: "ADR-0060: What the no-standing-key custody still leaves readable, and connector dedup without value tags"
sidebar_label: "0060: Custody limits, corrected"
sidebar_position: 60
sidebar_custom_props:
  area: "Encryption and privacy"
description: "Amends ADR-0059: names the account and family fields that stay plain text, the clinically telling metadata, and what cloud connectors can still reveal; connector deduplication stops storing anything derived from a value."
---

# ADR-0060: What the no-standing-key custody still leaves readable, and connector dedup without value tags

- **Status:** Accepted
- **Date:** 2026-12-04
- **Deciders:** Project owner and maintainers

This record amends [ADR-0059](/adr/0059-tno-zero-standing-key). That decision stands; this
one corrects what it says stays readable and changes how cloud connectors find duplicates.

## Context

ADR-0059 lists the limits of the custody mode in which a family's keys live on its
members' devices. A review found three places where the list was wrong or incomplete.

1. **Names.** ADR-0059 says member names are encrypted. Person records' names are, but
   three related fields are stored in plain text: a login's display name
   (`users.display_name`), a family's name (`families.name`) and an invitation's email
   address (`invitations.email`). The sign-in and invitation flows read them before any
   member key is present.
2. **Metadata that says something clinical on its own.** "Dates, record types, units,
   counts, sizes and relationships between rows" understates it. These fields are also
   plain text: a person's relationship label, sex, birth date, date of death and blood
   type (`family_members`); a reading's metric type and source app (`measurements`),
   which often show which condition is being monitored; the kind of each logged dose
   (`dose_logs`); and the bounds of a personal reference range (`metric_ranges`).
3. **Cloud connectors.** Connector pulls run in the background, usually with no member
   present, so the server deduplicates them with a key it can always unwrap: the
   connector's dedup key, stored with its OAuth tokens. The dedup ledger kept an HMAC of
   each reading's value under that key, and a reading's row id was derived from the same
   HMAC. Readings have small value ranges, so whoever runs the API could recover every
   connector value by trying each candidate. Separately, the stored OAuth tokens let the
   server ask the vendor for fresh data at any time.

## Options considered

### Keep the value tag, under a key only members hold

Corrections from the vendor could still be detected in the background. But no
member-only key is available to a background pull, which is the point of the custody
mode, so the tag could not be written or checked without a member present.

### Record identity only, and apply corrections on keyed pulls

The ledger records which samples were seen (vendor sample identity, under the dedup key)
and nothing about their values. Row ids are derived from that identity. A pull without a
member key treats a known sample as unchanged; a pull that carries a member's key reads
the stored row and applies a vendor correction.

### Stop deduplicating background pulls

Simple, but every pull would add duplicates until a member opened the app.

## Decision

We will record sample identity only. The connector dedup ledger stores no value-derived
tag, and a reading's id depends only on the sample's identity, so nothing persisted
changes when only a value changes. Corrections are applied only by pulls that carry a
member's key. A migration blanks every existing value tag.

We will also state the readable fields plainly. The security model now names the plain
text account and family fields and the clinically telling metadata above, and lists the
two connector exposures among the ways data can be read without a member key.

## Consequences

- A vendor correction that arrives only in background pulls is not applied. Once the
  connector's cursor has passed that day, the correction is lost unless a member-keyed
  pull sees it.
- Connector readings stored before this change keep their value-derived row ids. With
  the dedup key, an operator can still recover those values by trying candidates. Ids
  are re-derived when a keyed pull corrects a reading and disappear when history is
  compacted; there is no bulk re-keying, because each row's ciphertext is bound to its id
  and re-encrypting needs a member key. Database backups taken before the migration still
  hold the old tags.
- A connected cloud connector remains a way for the server to obtain new health data
  without a member. Disconnecting the connector deletes its tokens and closes it.
- The metadata named here stays readable until it moves into ciphertext, which ADR-0059
  already records as open work.
