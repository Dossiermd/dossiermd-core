---
title: "ADR-0061: Outward shares are sealed on a member's device"
sidebar_label: "0061: Device-sealed outward sharing"
sidebar_position: 61
sidebar_custom_props:
  area: "Encryption and privacy"
description: "In the no-standing-key custody, doctor links, document links, scheduled reports and emergency access serve a copy sealed on a member's device; the server stores ciphertext and never holds the key."
---

# ADR-0061: Outward shares are sealed on a member's device

- **Status:** Accepted
- **Date:** 2026-12-05
- **Deciders:** Project owner and maintainers

This record builds on [ADR-0059](/adr/0059-tno-zero-standing-key) and
[ADR-0060](/adr/0060-tno-metadata-and-connector-limits).

## Context

In the custody mode where a family's keys live on its members' devices, the server can
open a family's data only during a request that carries a member's key grant. Every
outward path builds its content when the recipient opens it, and a recipient has no
grant. So doctor report links, document links, scheduled reports and released emergency
access are created but cannot be read.

## Options considered

### Keep a server-held key for outward paths

Each link or schedule would hold a family key the server can unwrap at view time. This
brings back the standing key the custody mode exists to remove.

### Seal on the device, with the key kept away from the server

While a member is present, the server builds the report during their signed-in request
and returns it. The member's device seals it under a fresh key and uploads only the
ciphertext. For links the key travels in the URL fragment, which browsers do not send. For
scheduled reports the key comes from a password the device generates and the server never
sees. For emergency access the device keeps a snapshot fresh, sealed under a key split
between the emergency contact and the recovery service.

### Assemble the report on the device as well

Removes the one moment the server holds the report in memory. It needs every report
section rebuilt on three clients with byte-identical output.

## Decision

Seal on the device. The server assembles during the member's request, using the one
report builder; the device seals and uploads. Details are in the design spec.

- Content uses the standard key only. Private items stay out, except in an emergency
  snapshot whose grant includes private items, as today.
- The server records which sources each copy was built from. When a source becomes
  private, is deleted or its person is erased, matching copies are deleted, and every view
  re-checks the list.
- Revoke, expiry, erasure and family deletion delete the ciphertext. Tokens stay hashed.
- The emergency split protects a snapshot key, not the family keys. The contact's device
  joins the two halves, so the server never holds both.
- A device makes emergency keys only against settings a person approved. The approval
  (contact family, a hash of the contact's key, person, delay, private flag and a sequence
  number) is sealed under the family key, so the server stores it but cannot forge it. Each
  family has a safety code derived from its key that two families can compare out of band.
  The first save still trusts the key the server names.
- Scheduled reports are prepared one run ahead by a signed-in member device that may share
  reports. With nothing prepared, the owner is told and the recipient gets no email.
- A sealed link is never emailed by DossierMD, so its key never passes through our mail
  service. The member copies the link or uses the system share sheet.
- Outward emails no longer name the person or the report.
- Families in server custody keep live links.

## Consequences

- A shared copy shows the data as it was when it was sealed, with that date on the page.
  Later edits are not in it until the owner shares again.
- A scheduled report is sent only if a member's device has been opened recently enough.
- The server cannot scan a sealed document for malware. The source file's scan state is
  checked when the copy is prepared and on every read, and the recipient page treats the
  file as untrusted.
- A condition hub cannot be shared as a sealed link until the source list covers its tiles.
- A released emergency copy cannot be taken back from someone who saved it.
- Recipients' pages decrypt in the browser and need a current page; an old open tab shows
  the link as unavailable until reloaded.
- Existing schedules and emergency grants in this custody mode must be set up again from a
  device.
