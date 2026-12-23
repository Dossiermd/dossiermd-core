---
title: "ADR-0020: A public, read-only demo mode"
sidebar_label: "0020: Read-only demo"
sidebar_position: 20
sidebar_custom_props:
  area: "Operations and hardening"
description: "Why the public demo is one shared, fabricated family behind a read-only session, and how writes are blocked."
---

# ADR-0020: A public, read-only demo mode

- **Status:** Accepted
- **Date:** 2026-07-02
- **Deciders:** Project maintainers

## Context

A health tracker is hard to evaluate empty. Charts, reminders, family trees and reports only
show what they do once months of data exist, and nobody should be asked to enter real medical
data to find out whether they like the product. Screenshots go stale and say nothing about how
the app behaves.

On 2026-07-02 the project added a "Try the demo" mode: any visitor gets a read-only session
into one curated demo family that keeps updating, with no sign-up and no real health data.
The design document's goal reads "so the app always demos full-featured and *current*".

## Options considered

### Static screenshots or a recorded tour

No security surface at all. It shows nothing interactive and goes stale as the app changes.

### A writable sandbox per visitor

Each visitor gets a throwaway copy of the demo family that they can edit, deleted after a
time limit. This is the most convincing demo. It needs cloning, a reaper, per-visitor storage
and abuse limits, and the design document keeps it as a planned future phase. It was blocked at
first because the portable archive used for cloning dropped some domains.

### One shared, read-only demo family (chosen)

Every visitor looks at the same family through a session that cannot change anything. One
dataset to maintain, no per-visitor data on the server beyond each visitor's own session,
and a security model built from mechanisms that already exist.

## Decision

We offer a **public, read-only demo**, off by default (`DM_DEMO_ENABLED=false`).

- **The data is fabricated.** A seeder builds demo families with fictional names,
  marked "(Demo)", and fabricated documents, images and scans. Synthetic GPS routes are never
  derived from real recordings. A worker tick generates new readings as time passes, from a
  deterministic generator, so the demo never looks abandoned and re-runs produce no duplicates.
- **Entry is a normal session.** `POST /auth/demo-session` issues an ordinary session for the
  shared demo login. It answers 404 unless the demo is enabled and seeded, so an instance
  without it reveals nothing. It is rate limited and writes no per-visitor sign-in audit row.
- **Three independent layers stop writes.** Any one alone would be a single point of failure:
  1. **The viewer role.** The demo login is a `viewer` member of the demo family, so every
     health-data write already refuses it.
  2. **`User.is_demo`.** `get_current_user`, the authentication dependency every authenticated
     request passes through, refuses any method other than GET, HEAD and OPTIONS for a demo
     user. This also closes writes outside the family: profile changes, password and factor
     changes, closing the account, creating a new family. Two read-only POSTs are allowlisted,
     each because a demo flow needs it: previewing values extracted from a document, and a hub
     data read whose body is too long for a query string.
  3. **No password path.** Sign-in and password-reset requests for the demo account are
     rejected with exactly the responses a wrong password or unknown email gets, so no reset,
     second factor or passkey can ever be created for it.

## Consequences

- **The product can be tried with no risk to real data.** There is none in the demo.
- **Every new write must stay closed.** A new endpoint that writes without going through
  `get_current_user`, or a new read-only POST, needs a conscious decision. The demo test suite
  sweeps writes to prove they are refused, and checks seed determinism, tick idempotency and
  that refusals keep their anti-enumeration shape.
- **Shared state shows through.** All visitors see the same rows. Marking a notification read
  is handled locally on the client for the demo, so one visitor cannot change what another sees.
  Exports work, because the data is fabricated, but they are rate limited because they are
  expensive to build.
- **The demo is a feature to maintain.** Each new domain needs demo data, or its page looks
  empty. A schema change means re-seeding the demo data.
- **Web only, for now.** The phone apps have no demo entry point. That gap is recorded.
- **Revisit if** the writable sandbox becomes worth its cost. The archive gaps that blocked it
  have since been closed for the domains the design named.

## Where it lives

- [`app/deps.py`](gh:app/deps.py#get_current_user): the `is_demo` write refusal in
  `get_current_user`
- [`app/api/auth.py`](gh:app/api/auth.py#demo_session): `POST /auth/demo-session`, which asks the extension for the demo login
- The hosted extension: the seeder, generator and tick, and the `demo_enabled` setting
- [`migrations/versions/0001_core_baseline.py`](gh:migrations/versions/0001_core_baseline.py):
  the `is_demo` column (the migration that added it is squashed into the core baseline)
- The hosted extension's tests: the write-deny sweep, seed determinism, tick idempotency and
  anti-enumeration checks
