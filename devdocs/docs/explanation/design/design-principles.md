---
title: "Design principles"
sidebar_label: "Design principles"
sidebar_position: 1
description: "The rules every DossierMD change follows, what each one means in practice, and where it shows in the code."
---

# Design principles

DossierMD has a short list of design rules that bind every change, on every surface. This page
explains each rule, why we hold it, and where you can see it in the code. It is for
contributors deciding how to build something, and for anyone who wants to know why the system
is shaped the way it is.

A change that breaks one of these rules needs a written reason. If the departure is lasting, it
needs an [architecture decision record](/adr).

## 1. Progressive disclosure of complexity

The same product has to serve three kinds of people, and none of them should pay for the needs
of the others:

| Person | What they want | What they get by default |
| --- | --- | --- |
| Everyday user, who may be unwell, elderly or stressed | Track the family's health, keep it private, never lose it | No cryptographic vocabulary. Secure defaults. One recovery phrase, explained in plain language. |
| Self-hoster | Run it on their own machine, own the data, back it up | One `docker compose up`, and one operator command line for backup, restore and export. |
| Homelab enthusiast | Wire it into their own stack, automate it, bring their own keys | Defaults can be overridden through `DM_*` environment settings, such as an external key service. Key rotation and FHIR export are on the command line. |

Complexity is opt-in. It is never the price of getting started.

### Layered surfaces over one core

The rule that makes this work is that each layer is a thinner wrapper over the **same** code.
There is the plain interface (the apps and the HTTP API), then the operator command line, then
raw configuration. We never fork logic per persona.

You can see this in backup and export. The web app's "download my data" request is handled in
[`app/api/data.py`](gh:app/api/data.py), and the operator's `python -m app.cli backup` and
`export` commands are in [`app/cli.py`](gh:app/cli.py). Both call the same functions:
`create_backup_archive` in [`app/backup/archive.py`](gh:app/backup/archive.py) and
`export_family` in [`app/export/exporter.py`](gh:app/export/exporter.py). When a person moves
out of a family, [`app/services/moveout.py`](gh:app/services/moveout.py) reuses the portable
archive builder from [`app/export/portable.py`](gh:app/export/portable.py) instead of writing a
second copy path. A fix to one of these reaches every persona at once.

The same applies to family creation. A person who tracks only themselves and a six-person
household run identical code: `create_unit` in
[`app/services/units.py`](gh:app/services/units.py#L323) is the single path that makes any
family, and a solo account is a family of one. See
[Families, people and logins](family-model.md).

### Secure defaults, not secure requirements

We do not make a user invent a master key to get started. The local key backend is the default
(`DM_KMS_BACKEND=local`), and `python -m app.cli gen-key` prints a key for the operator. The
advanced paths, a separate [KMS sidecar](../architecture/sidecars.md) or HashiCorp Vault
Transit (`service` and `vault`), sit behind the same key interface in
[`app/security/kms.py`](gh:app/security/kms.py). The data path does not change with the
backend. The shipped `.env.example` and Compose file also set `DM_TNO_MODE=enforce`, so on a
default install a new family's keys are made and held by its members' apps, with nothing for the
user to set up ([zero-standing-key families](../security/encryption-model.md#zero-standing-key-families)).

The safety net is at start-up rather than in the user's way. In production the server refuses
to start with insecure settings (`Settings.validate_for_production` in
[`app/config.py`](gh:app/config.py)).

### Encryption is felt as recovery, not cryptography

An everyday user never sees the words "data encryption key" or "envelope". They are told to save
a recovery phrase, which is their last-resort key: it restores the family's data from a backup,
and lets them back in if they lose access to both their password and their email. The copy is careful here: a forgotten password alone is recovered by an email
reset, so the phrase is described as the last resort, not the only way in.

The cryptography underneath is identical for every persona. The precise terms live in code
comments and in the [encryption model](../security/encryption-model.md); user-facing text uses
plain words.

### Reveal options on demand

Backup destinations, key backends and FHIR options should stay hidden until someone asks for
them. The rule is that advanced settings sit behind an "Advanced" boundary in the apps, and behind
explicit flags in the command line and environment.

The record of this decision is [ADR-0012](/adr/0012-progressive-disclosure-one-core).

## 2. All medical content goes through one encryption boundary

Every read or write of medical content passes through `open_family_cipher` in
[`app/security/boundary.py`](gh:app/security/boundary.py#L1345). It is the only sanctioned way
to turn ciphertext into plaintext. It is audited, it is scoped to one family, and it lasts for
one unit of work. Code never unwraps a family's data key directly. For a zero-standing-key
family the boundary opens only with a key that a member's request, token or job ticket supplied.

This is why tenancy is a cryptographic fact and not only a policy check. Each ciphertext is
bound to its context with associated data, such as `family:<id>` or `record:<id>|<column>`, so a blob
copied into another family or record fails to decrypt. Background jobs, the AI features and
exports all go through the same boundary.

The detail is on [the encryption model](../security/encryption-model.md) and in
[ADR-0008](/adr/0008-one-audited-plaintext-boundary).

## 3. The user owns their data: backup and export are first-class

Backup and export are core features, never premium extras or afterthoughts. They make two
different promises:

- **Export** is a readable, decrypted copy (JSON, FHIR or a browsable archive), on demand. It is
  portability and the right to leave.
- **Backup** is a portable, still-encrypted archive that can be restored onto a fresh
  installation with the family's recovery phrase, without the original master key. It is
  disaster recovery and migration.

Every release must keep both working end to end. A schema change that cannot be backed up and
restored is not finished.

Tests hold this in place. `BACKUP_TABLES` in
[`app/backup/archive.py`](gh:app/backup/archive.py) lists what a backup carries, and
`BACKUP_EXCLUDED_TABLES` lists what it leaves out on purpose, each with a reason.
`ARCHIVE_TABLES` in [`app/export/portable.py`](gh:app/export/portable.py) does the same for
the portable archive. Two tests in
[`tests/test_scaling_backup.py`](gh:tests/test_scaling_backup.py) walk every family-scoped model
and fail if a new one is in neither list. So a contributor who adds a table must decide, in
code, whether it travels.

The portable archive also carries a self-contained [offline viewer](../architecture/offline-viewer.md),
so a person can read their exported records with no server at all. That makes the viewer a
fifth surface for read paths, covered in
[cross-platform parity](cross-platform-parity.md#the-offline-viewer-is-a-fifth-surface-for-reading).

See [Backups, restore and erasure](../security/backup-and-erasure-safeguards.md) and
[ADR-0013](/adr/0013-backup-and-export-are-first-class).

## 4. One concept, one component

Within each client, one UI concept is one shared component, reused on every page. The same
appointment must not look different on two pages; that is a bug, not a variation. Duplicates
drift in behaviour and style, and they double the work of every fix.

On the web this means components such as
[`EventDetailDialog`](gh:web/src/components/EventDetailDialog.tsx),
[`RecordDetailDialog`](gh:web/src/components/RecordDetailDialog.tsx),
[`AddMemberDialog`](gh:web/src/components/AddMemberDialog.tsx) and
[`MemberAvatar`](gh:web/src/components/MemberAvatar.tsx). A page that needs a variation extends
the canonical component with a custom `trigger`, an `onCreated` callback or a state-driven
layout, and does not fork it. For example, the family-linking panel opens the same
`AddMemberDialog` with a custom trigger to add a relative inline.
[`ConnectionCard`](gh:web/src/components/ConnectionCard.tsx) is one component used by both the
Connections page and the focused connection review page.

Shared formatting and label logic lives in one place too: `eventTypeLabel` and
`eventStatusBadge` in [`web/src/lib/schedule.ts`](gh:web/src/lib/schedule.ts), and `initials`
in [`web/src/lib/avatar.ts`](gh:web/src/lib/avatar.ts). The rule binds the Android Compose UI
and the iOS SwiftUI code the same way.

When you find two copies of one concept, consolidating them is part of your change.

## 5. Every surface stays in lockstep

DossierMD ships one backend to three patient clients: the web app, Android and iOS. A
user-facing feature added, changed or fixed on one client is made on the others in the same
unit of work, or the gap is recorded. Logic that the clients share, but cannot share as one file,
is kept as paired **twins** pinned by shared test fixtures.

This has its own page: [Cross-platform parity and shared logic](cross-platform-parity.md).

## Conventions that bind every client

These are smaller rules, but they apply to every change on every client.

### Charts label both axes

Every chart has a titled Y axis and a titled X axis as well as tick labels. The shared
[`MeasurementChart`](gh:web/src/components/MeasurementChart.tsx) defaults the Y title to the
series unit and the X title to "Date", and callers that know the metric pass a fuller label such
as "Glucose (mmol/L)". A new chart without axis titles is a bug.

### Accessibility is part of done

Icon-only controls have an accessible name (`aria-label` on the web, `contentDescription` on
Android). Images and avatars have alternative text. Dialogs have a title. Data charts expose a
text alternative: web SVG charts use `role="img"` with an `aria-label`, and Android canvas charts
set a semantics description, because a screen reader cannot see into a canvas. Purely decorative
graphics are hidden from assistive technology instead. The high-contrast mode and the
reduced-motion preference must keep working.

### Dates and times follow the account

Dates and times are shown in the account's time zone and in its date and clock style, which
the server holds on the user (`country`, `date_style`, `time_style` and `timezone`). The device
language does not change them. This applies to input as well as output: the web `Input`
component in [`web/src/components/ui/input.tsx`](gh:web/src/components/ui/input.tsx) overlays a
formatted display on the browser's native date and time pickers, so every date field honours the
account format. Android and iOS do the same in their shared pickers. Stored values stay ISO 8601.

### Optional features sit behind operator flags

Each optional feature has an operator feature flag with a registered default, evaluated in one
place, [`app/services/feature_flags.py`](gh:app/services/feature_flags.py). Endpoints refuse a
switched-off feature through `require_flag`, and the clients hide it. A person can also hide pages for
themselves; the two compose, so a feature shows only when the operator allows it and the person
has not hidden it. Features that need set-up or send data somewhere new, such as Email in and
the assistant connector, start switched off. See
[ADR-0015](/adr/0015-operator-feature-flags) and
[ADR-0034](/adr/0034-new-features-ship-switched-off).

## Where the rules live

The principles are written for contributors on this page. The parity rules and the client
conventions are in the repository's contributor guidance files, which AI agents working on the
code also read. The how-to guides turn the rules into steps:
[Ship a feature on every client](../../how-to/contributing/ship-a-feature-on-every-client.md)
and [Change shared client logic](../../how-to/contributing/change-shared-client-logic.md).
