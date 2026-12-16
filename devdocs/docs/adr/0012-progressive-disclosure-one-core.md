---
title: "ADR-0012: Progressive disclosure over one shared core"
sidebar_label: "0012: Progressive disclosure"
sidebar_position: 12
sidebar_custom_props:
  area: "Platform and architecture"
description: "Why one shared core serves everyday users, self-hosters and homelab users through layered surfaces."
---

# ADR-0012: Progressive disclosure over one shared core

- **Status:** Accepted
- **Date:** 2026-06-29
- **Deciders:** Project maintainers

## Context

DossierMD's users range widely. Some are ill, elderly or stressed and want to track their
family's health without learning anything technical. Some want to run it on their own machine
and back it up. Some want to automate everything and bring their own key management. A product
designed for the last group is unusable by the first, and a product designed only for the first
gives the others nothing to work with.

Security software often handles this by exposing its machinery to everyone, for example by
asking the user to create or store a key before they can start. The first commit's
design principles made the opposite a binding rule: "The same product must serve a
frightened non-technical patient and a homelab enthusiast — without compromising either.
Complexity is opt-in, never the price of entry."

## Options considered

### One interface for everyone

A single settings surface that shows every option. Simple to build, but either the patient
meets KMS backends and FHIR toggles, or the self-hoster gets no control.

### Separate products or editions per audience

A consumer app and a separate self-hosted or "pro" edition. Each audience gets a fitted
product, but the logic forks, security fixes have to land twice, and the editions drift apart.

### Layered surfaces over one core (chosen)

One implementation of encryption, backup and export, reached through progressively more
technical surfaces. Each layer is a thinner wrapper over the same functions.

## Decision

We design for three personas, in this order: the **everyday user**, the **self-hoster** and
the **homelab enthusiast**. They reach the same core through layered surfaces:

1. **The apps and the API.** Plain language and secure defaults. An everyday user never hears
   "DEK" or "envelope". Encryption appears as one recovery phrase, explained as a last-resort
   key ([ADR-0010](/adr/0010-recovery-phrase-for-backups)). "Download my data" and "I forgot my
   password" work without technical steps.
2. **The operator CLI.** `python -m app.cli` (installed as `dossiermd`) for backup, restore,
   export, key rotation, re-indexing and catalogue imports.
3. **Configuration.** Defaults can be overridden through `DM_*` environment variables: the
   KMS backend, blob storage, AI services and many more.

The binding rules that follow from this:

- **Never fork logic per persona.** The CLI, the API and the worker call the same functions in
  `app/security`, `app/backup` and `app/export`.
- **Secure defaults, not secure requirements.** Nobody has to invent cryptography to get
  started. Advanced paths (an external KMS, bring-your-own keys) sit behind the same interfaces.
- **Reveal options on demand.** Backup destinations, KMS backends and format toggles stay out
  of the way until asked for.
- **Name things for the everyday user.** User-facing copy uses plain terms. Code comments and
  the security notes carry the precise ones.

## Consequences

- **One implementation to secure.** A fix to backup or key handling reaches the app, the CLI
  and the worker at once.
- **A single user is a family of one.** The same principle drives the data model: solo users
  and households run identical code paths ([ADR-0003](/adr/0003-family-as-the-tenancy-boundary)).
- **Defaults carry weight.** Because most users never change them, the defaults must be safe.
  Unready features, and features that open a new way for data to enter or leave, ship
  switched off and are turned on deliberately
  ([ADR-0034](/adr/0034-new-features-ship-switched-off)). Production refuses to start with
  insecure secrets.
- **Copy has to stay accurate.** Plain language can drift into wrong promises. The principles
  themselves were corrected on 2026-07-07: an early line called the recovery phrase "the only
  way" back in, when a forgotten password is recovered by email reset.
- **The layers are not equal in reach.** Some operator tasks (restoring an encrypted backup,
  rotating keys) exist only in the CLI. That is deliberate: they are operator actions, not
  patient features.
- **Hard to measure.** Whether the everyday layer stays simple is a judgement made in review,
  with no automated check.
- **Revisit if** a persona's needs can no longer be met by a thinner wrapper over the shared
  core, for example a feature only an enthusiast would use that needs its own storage.

## Where it lives

- [`app/cli.py`](gh:app/cli.py): the operator CLI over the shared core
- [`app/config.py`](gh:app/config.py): the `DM_*` settings and their defaults
- [`app/security/`](gh:app/security/), [`app/backup/`](gh:app/backup/) and
  [`app/export/`](gh:app/export/): the shared core every layer calls
- [`pyproject.toml`](gh:pyproject.toml): the `dossiermd` console script
- [Design principles](../explanation/design/design-principles.md): the full set of principles
