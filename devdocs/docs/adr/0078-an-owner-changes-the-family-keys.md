---
title: "ADR-0078: An owner changes a family's keys"
sidebar_label: "0078: An owner changes the family's keys"
sidebar_position: 78
sidebar_custom_props:
  area: "Encryption and privacy"
description: "When someone who held a family's keys has left, an owner is offered a full key change. The owner's device makes the new keys and the worker re-encrypts everything at once."
---

# ADR-0078: An owner changes a family's keys

- **Status:** Accepted
- **Date:** 2026-12-22
- **Deciders:** Project maintainers

## Context

[ADR-0059](/adr/0059-tno-zero-standing-key) moved families' keys onto their members' devices.
Someone who leaves a family gets nothing more from the server, but their devices still have the
keys. Those keys open any later copy of the family's data that person obtains, such as a database
dump or a backup. The family had no way to change them. The operator's `rotate-dek` command
cannot help, because the server has no key to start from.

## Options considered

### Change the keys on every removal

It needs no decision from anyone. But everybody else in the family has to enter their password
again, and assistants and sealed report schedules stop, even when a trusted relative leaves. When
someone leaves by themselves, no device that could make new keys is present.

### New keys for new data only

Old rows would stay open to the old keys, which is what the change is meant to end. Every client,
token and backup would also have to handle several keys for one family.

### Offer an owner a full change

The owner decides whether the person who left is a concern. One change replaces all the keys.

## Decision

We will offer an owner a full change, and recommend it after someone who held the keys has left.

- **The owner's device makes the new keys** and a new recovery phrase. It seals the new keys to
  every member who holds the current ones and signs each copy. The recovery phrase never reaches
  the server.
- **The worker re-encrypts the family in one transaction.** It gets the current and the new keys
  through two single-use tickets and holds them only in memory. If anything fails, the family
  keeps its old keys and its old phrase.
- **The family's other requests are refused while it runs**, instead of waiting.
- **The device shows the new phrase only after the change is done.** Before that, the old phrase
  is the right one.
- **What was sealed with the old keys ends:** API tokens, assistant connections, sealed report
  schedules, waiting exports and emergency access that has not been confirmed again.

## Consequences

- Someone who left cannot open later copies of the family's rows with the keys they kept. A copy
  made before the change stays open to them.
- A stored file keeps its own key. Only the wrapping of that key changes, so someone who had
  already unwrapped it could still open the stored file. Re-encrypting every file would make the
  change much longer.
- For the length of the job the worker holds both sets of keys, as it does for any job on such a
  family.
- Every other member enters their password once on each device.
- A family with a lot of data cannot be used for several minutes. We accept that for a rare
  action. We would look at a change in stages if it takes too long in practice.
- If the owner's page closes before the new phrase is shown, the phrase is lost. The owner is
  signed in and can make another one.
