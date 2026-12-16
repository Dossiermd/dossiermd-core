---
title: "ADR-0053: A security operations console for operators, off by default"
sidebar_label: "0053: Security operations console"
sidebar_position: 53
sidebar_custom_props:
  area: "Operations and hardening"
description: Why operators get a security operations console for detection and response, and why it is off by default.
---

# ADR-0053: A security operations console for operators, off by default

- **Status:** Accepted
- **Date:** 2026-11-08
- **Deciders:** Project maintainers

## Context

Before November 2026 an operator had an audit feed and process metrics, and could not answer
"is someone attacking us right now?". Failed passwords, rate-limit trips, attempts to read
another family's data, forged webhooks and invalid tokens left no durable trace, and nothing
told an operator when something bad happened. The account-takeover work
([ADR-0052](/adr/0052-account-takeover-defences)) added defences that a person sees, but
nothing that showed an operator a pattern across accounts.

Security monitoring collects data about people: who tried to sign in, from where, and when. In
a medical-records service even "this account used the intimacy log" is a sensitive fact. The
monitoring itself must not become a new store of personal or health information, must not slow
sign-in, and must not let an attacker fill a disk by tripping sensors.

## Options considered

### Ship logs to an external SIEM

Mature tooling, but it sends request metadata (addresses, paths, account ids) to a third party,
against [ADR-0035](/adr/0035-no-third-party-requests-from-apps) and
[ADR-0018](/adr/0018-ai-runs-inside-the-deployment), and a self-hoster would need to run one.

### Rely on the audit log

Already exists and is complete for successful actions. It records nothing about refused
attempts, and it has no detection or alerting.

### A built-in, privacy-preserving detection and response layer

Collect closed-vocabulary signals with keyed hashes in place of identifiers, run reviewed
detection rules in the worker, push alerts off the host, and keep containment a human decision.

## Decision

We built a security operations layer into the operator console, called **secops** in code, and
it is off unless an operator turns it on (`DM_SECOPS_ENABLED`, default false).

- Off, every collection hook returns at once, the detection, notification and feed jobs stop at
  the switch, and secops processes no new personal data.
- A signal row holds only closed values and keyed hashes: an account id where one exists, a
  keyed hash of an email address only where none does, keyed hashes of the network (never the
  raw IP address), and one of seven route classes with no clinical meaning. It holds no URL,
  path, query text, secret or PHI, and no free-text field.
- Detection rules run in the worker every minute. New rules start in shadow mode and are
  promoted after they have run on real traffic. There is no geolocation and no "impossible
  travel".
- Alerts leave the host within a minute of firing, by email or a signed webhook, with a
  heartbeat and a dead-man alarm if the detection job stops.
- Containment (block a network, secure an account, revoke a token) is a human decision, in the
  console with a passkey step-up ([ADR-0049](/adr/0049-operator-passkeys)) or from the shell
  with `python -m app.cli secops`. Nothing responds automatically.
- On PostgreSQL, database sensors watch for decoy reads, unexpected roles and copies, and
  deletions from the audit log.

## Consequences

- An operator can see what needs attention, follow an alert to the affected account or network
  without reading PHI, and contain it.
- The secops tables have no family id column and no foreign keys, and stay out of family
  backups and the portable archive. A test walks them to check what they can hold.
- No raw addresses means an operator can't paste an address into an upstream firewall from the
  console. That trade was chosen for privacy.
- The sensors state what they can't see. An attacker with write access to the database can
  blind this page; the defence is that alerts and the heartbeat have already left the host.
  The database sensors complement application-level detection; they do not see everything.
- A self-hoster turns it on with one variable. Real alert delivery needs mail or a webhook, and
  network rules need a trusted client-IP setting; the console's posture panel says which is
  missing.
- It is operator-only, so the patient parity rule doesn't apply.

## Where it lives

- [`app/services/secops/`](gh:app/services/secops/): collector, rules, engine, alerts, response, database sensors
- [`app/api/admin_secops.py`](gh:app/api/admin_secops.py): the console API
- [`app/secops_cli.py`](gh:app/secops_cli.py): `python -m app.cli secops`
- Operator console: [`admin/src/`](gh:admin/src/)
- [`tests/test_secops_privacy.py`](gh:tests/test_secops_privacy.py), [`tests/test_secops_engine.py`](gh:tests/test_secops_engine.py), [`tests/test_secops_collector.py`](gh:tests/test_secops_collector.py)
