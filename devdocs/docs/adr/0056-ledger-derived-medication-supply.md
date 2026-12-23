---
title: "ADR-0056: Medication on-hand is derived from a ledger, never kept as a running total"
sidebar_label: "0056: Ledger-derived medication supply"
sidebar_position: 56
sidebar_custom_props:
  area: "Health data"
description: Why medication stock on hand is computed from a ledger of supply events, never stored as a running total.
---

# ADR-0056: Medication on-hand is derived from a ledger, never kept as a running total

- **Status:** Accepted
- **Date:** 2026-11-17
- **Deciders:** Project maintainers

## Context

People run out of medication because nobody counts the box until it is empty. Supply tracking
lets a person record how much of a medication or supplement they have, see the day it is
expected to run out, and get a refill alert in time.

The obvious design is a counter: store "30 tablets" and subtract one per logged dose. In
DossierMD that counter would drift. Doses are logged from three clients and replayed from
phones' offline queues, back-filled for earlier days, edited and deleted. A retried request can
arrive twice. Any of these changes the dose history after the counter has already moved, and a
counter can't tell which subtractions were right.

Two more constraints applied. Quantities are medical data, so they are Tier-1 and encrypted
under the family key ([ADR-0004](/adr/0004-per-family-envelope-encryption)). And items the
person marks private (`exclude_from_processing`) must never be read by a background job.

## Options considered

### A running total updated on every dose

Cheap to read. It drifts with every replay, delete or back-fill, and can't be corrected without
a recount.

### Compute on each client

Each client derives the number from the dose log it has. Three implementations, plus the
offline viewer, would have to agree to the tablet, and the refill alert still needs a server
answer.

### A ledger of stock events, with one server-side derivation

Store only what the person stated (a count, a refill) and what the server knows (the dose size
in force), each with the server's own timestamp. Derive on-hand from the ledger and the dose log
every time it is needed.

## Decision

On-hand is derived from a ledger by one server-side function, and no client re-derives it.

- Each tracked item has a ledger, `supplement_stock_events`. An entry is a `count` ("I have
  exactly N now"), a `refill` ("I added N"), a `dose_size` (written by the server whenever the
  amount one dose uses changes) or a `rebase` (written only by archive import). The server
  stamps every entry's `recorded_at`; a client never supplies the time. Each quantity is
  encrypted together with the unit in force when it was written.
- [`on_hand`](gh:app/services/supply.py#on_hand) is the latest count, plus the refills after
  it, less the doses after it, floored at zero and rounded to three decimal places. The sum is
  exact rational arithmetic. A dose counts only if the server recorded it after the count and it
  isn't dated before the count's day.
- Where the data is ambiguous, the derivation errs towards less on hand. An early refill alert
  is acceptable; a late one is not.
- A Tier-0 `tracks_supply` flag lets the daily refill-alert job find candidates without
  decrypting. The job skips items marked private before it touches any ciphertext, so a
  private item never gets a background alert; it still shows "Running low" in the app.
- Stock writes accept an `Idempotency-Key`, and the clients send one, so a retried refill is
  recorded once. A dose can always be logged, even at zero.

## Consequences

- The number on the card is correct after any sequence of logs, deletes, replays, back-fills,
  refills and recounts, because it is recomputed from the history each time.
- Clients only format what the server sends. The shared part across web, Android, iOS and the
  offline viewer is copy and formatting, pinned by one fixture.
- Reading a tracked item means decrypting the ledger entries the derivation needs. The
  derivation itself is pure (no I/O, no crypto), and the ledger is indexed by item and time.
- Private items get no push or bell refill alert. That is the accepted cost of never reading
  them in the background.
- The portable archive carries the settings, the history and a snapshot; importing writes a
  `rebase` entry at the snapshot's on-hand, so the imported number matches the archive
  ([ADR-0013](/adr/0013-backup-and-export-are-first-class)).

## Where it lives

- [`app/services/supply.py`](gh:app/services/supply.py): the derivation, projection, ledger writes and refill alerts
- [`app/models/supplement.py`](gh:app/models/supplement.py#SupplementStockEvent): `SupplementStockEvent`
- [`tests/test_supply.py`](gh:tests/test_supply.py), [`tests/test_supply_alerts.py`](gh:tests/test_supply_alerts.py), [`tests/test_supply_portable.py`](gh:tests/test_supply_portable.py)
