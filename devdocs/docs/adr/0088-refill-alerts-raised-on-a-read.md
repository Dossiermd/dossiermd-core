---
title: "ADR-0088: Refill alerts are raised when a member reads the regimen"
sidebar_label: "0088: Refill alerts on a read"
sidebar_position: 88
sidebar_custom_props:
  area: "Health data"
description: Why refill alerts are judged with the keys a member's own request carries, and not by a daily job.
---

# ADR-0088: Refill alerts are raised when a member reads the regimen

- **Status:** Accepted
- **Date:** 2026-12-27
- **Deciders:** Project maintainers

## Context

[ADR-0056](/adr/0056-ledger-derived-medication-supply) derives how much of a medication is left
from an encrypted ledger, and gave the refill alert to a daily job. That job has to decrypt the
item's settings and stock. Families now hold their keys on their own devices, so the server
refused the job for every new family, and those families never got a "running low" or "has run
out" alert.

What is left only falls when a dose is logged. Time passing does not lower it, apart from the turn
of the person's own day.

## Options considered

### Store the date an item will run low

A job could compare a stored date with today. But that date says how long a medication lasts, and
so how much of it a person takes. It is health data, and the server would hold it in readable form.

### Leave a sealed key for the job

The server would then hold a usable key for every active family around the clock, which is what
keeping keys on devices is meant to end.

### Let each app raise its own alerts

The server would learn nothing at all. It needs the same check, timing and "already told you" rule
in three apps, and an alert dismissed on one device would stay on the others.

### Judge the item while a member reads the regimen (chosen)

That request carries the keys and has already decrypted the item.

## Decision

`GET /families/{id}/supplements` raises the missing refill alerts of its family.

- It looks only when the list shows an item low or out that has no alert yet.
- Only a login that may write to the family raises one. A viewer's read stores nothing.
- Items marked private never get one, as before.
- The daily job is gone.

## Consequences

- Families that hold their own keys get refill alerts.
- The server stores what it stored before: which item, low or out, and when the alert is due. The
  time an alert is made now follows the read that found it, not a fixed hour.
- An alert waits until a member who may edit the family next opens the app. Doses logged without
  keys, from a widget or a notification, are counted then.
- The public demo raises no refill alerts, because its visitors can't store anything. Its cards
  still say "Running low".

## Where it lives

- [`app/api/supplement.py`](gh:app/api/supplement.py): the read that raises them
- [`app/services/supply.py`](gh:app/services/supply.py#raise_supply_alerts): the check
- [`tests/test_supply_alerts.py`](gh:tests/test_supply_alerts.py)
