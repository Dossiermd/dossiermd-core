---
title: "ADR-0087: A handover link opens entries stored after it was sent"
sidebar_label: "0087: A handover link opens later entries"
sidebar_position: 87
sidebar_custom_props:
  area: "Encryption and privacy"
description: "Each graduation link gets its own key pair. Entries a phone or connector stores for that person without the family's keys are sealed to it too, so the link can open them."
---

# ADR-0087: A handover link opens entries stored after it was sent

- **Status:** Accepted
- **Date:** 2026-12-27
- **Deciders:** Project maintainers

## Context

A graduation link lets a person without a login take their own record into a family of their own.
In a zero-standing-key family ([ADR-0059](/adr/0059-tno-zero-standing-key)) the link carries the
family's standard key. It leaves out the family's ingest seed, because that seed also opens what
other families and outsiders sealed to this one.

Phones and connectors often store readings without the family's keys. Those entries wait in a batch
until someone with the keys opens the family. One such reading, synced after the link was made,
stopped the whole handover. Neither side could see why until the last step.

## Options considered

### Put the ingest seed in the link

The simplest change, but the link would then open every waiting entry in the family, including
other people's and other families'.

### Warn the inviter, and ask them to open the record again

It adds no cryptography. But readings keep arriving from a phone that syncs every hour, so the
person who accepts would still have to be lucky with the timing.

### Give each link a key of its own

New batches for that one person are sealed twice: to the family, and to the link.

## Decision

We will give each link a key of its own, and leave nothing waiting when the link is made.

- **Making the link needs the ingest seed.** The server first unseals every entry that already
  waits. If one of that person's can't be opened, no link is made.
- **The link's private half exists only inside the link's sealed bundle.** The server stores the
  public half on the invitation, with a server MAC over it. A key the server did not make for
  that family is not used.
- **Only that person's own batches get the second copy.** Forwarded mail, public questionnaires,
  other families' shares, private entries and batches without a person never do. An upload that
  holds several people is split into one batch per person.
- **The copy ends with the link or the batch.** A cancelled, replaced, expired or accepted link
  gets no more copies, and a change of the family's keys ends every link. Unsealing a batch
  deletes its copy. Family backups leave the copy out; an installation backup holds the whole
  database, so it holds the copy too.

## Consequences

- A handover works however many readings arrive in the meantime.
- Someone who holds a link can also open that person's later readings, if they obtain the database
  rows. That is the record the link hands over. After a compromise, `revoke-active-tno-window`
  ends pending links.
- An entry the link can't open still makes the handover wait (409 `graduation_entries_waiting`),
  and a member who opens the record clears it.
- Making a link is limited to 10 a minute for each family, because it can unseal many entries.
