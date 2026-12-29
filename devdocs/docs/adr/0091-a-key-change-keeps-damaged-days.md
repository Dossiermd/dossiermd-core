---
title: "ADR-0091: A key change keeps damaged days"
sidebar_label: "0091: A key change keeps damaged days"
sidebar_position: 91
sidebar_custom_props:
  area: "Encryption and privacy"
description: "A journal or cycle day that no longer opens does not stop a change of the family's keys. It is kept as damaged under the new keys, and the owner is told how many there are."
---

# ADR-0091: A key change keeps damaged days

- **Status:** Accepted
- **Date:** 2026-12-28
- **Deciders:** Project maintainers

## Context

[ADR-0078](/adr/0078-an-owner-changes-the-family-keys) lets an owner change a family's keys. The
worker re-encrypts every row in one transaction, and a row that didn't open stopped the change. A
family with one damaged journal day could then never replace keys that someone who left still has.

The journal and the cycle page list a damaged day, and the person can replace or delete it. But the
owner may not be able to see that day: a journal is private to its author.

## Options considered

### Stop until the days are deleted

Nothing changes until every damaged day is gone. But the owner can't see or delete another member's
journal day, so one damaged row could keep the old keys in use for good.

### Leave the damaged row as it is

The change goes ahead and the row keeps its old bytes. But much of a damaged entry can still be read
with the old key, and ending that is the reason for the change. The row would also look like one
whose key is only missing, which the apps never offer to delete.

### Delete the damaged row

Nothing is left under the old key. But the person would lose the day without being asked.

### Keep it as damaged under the new keys (chosen)

The old bytes are encrypted again as they are, and the day stays listed as damaged.

## Decision

A journal or cycle day that no longer opens doesn't stop a key change.

- The worker encrypts the stored bytes with the new key, behind a marker byte that no saved day
  starts with. A private day goes under the private key. The row says whether the day is private,
  because the entry's own header may be the damaged part. Every reader still finds the day damaged, and the person can replace or delete it.
- The finished change says how many days there were, and the apps show that to the owner. The count
  names no person and no date, because the owner may not be allowed to see them.
- More than 50 such days stop the change. That many look like a fault in DossierMD, not like
  damage.
- A day that is only locked, because its key is missing, stops the change. A copy of that key may
  still exist, and the change would make the loss final.
- Any other row that doesn't open still stops the change. No page would tell the person about it.

## Consequences

- A family with a locked day, for example after a 72-hour recovery, can't change its keys. That is
  the same for every other private entry whose key is missing.
- One damaged day can't keep a family on keys that someone who left still has.
- Before the change, somebody with the old keys might have recovered part of a damaged day. After
  it, nobody can without an older copy of the database, and the apps say so.
- A damaged row of another kind still needs the help of the person who runs the server.

## Where it lives

- [`app/security/rotation.py`](gh:app/security/rotation.py): the re-encryption and the limit
- [`app/services/unreadable_day.py`](gh:app/services/unreadable_day.py): how a reader tells damaged
  from locked
- [`tests/test_damaged_days.py`](gh:tests/test_damaged_days.py): a key change with damaged days
