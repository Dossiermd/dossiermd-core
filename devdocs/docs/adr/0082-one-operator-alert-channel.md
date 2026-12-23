---
title: "ADR-0082: One operator alert channel, and audit rules that always run"
sidebar_label: "0082: One operator alert channel"
sidebar_position: 82
sidebar_custom_props:
  area: "Operations and hardening"
description: Why the older account-takeover rules moved into security operations, still run with it off, and share its webhook and mailboxes.
---

# ADR-0082: One operator alert channel, and audit rules that always run

- **Status:** Accepted
- **Date:** 2026-12-23
- **Deciders:** Project maintainers

## Context

Two systems told an operator about attacks. The account-takeover rules
([ADR-0052](/adr/0052-account-takeover-defences)) read the audit log every minute and had their own
webhook, mailbox setting and delivery code. Security operations
([ADR-0053](/adr/0053-security-operations-console)) came later, with a signed webhook and its own
list of mailboxes, and is off by default. An operator who wanted every alert had to set up both.

## Options considered

### Turn the five rules into security operations rules

It leaves one engine. But that engine is off by default, an operator can mute or close its alerts,
it stays quiet in its first hour and after a restore, and its alert rows do not carry what the mail
to an account's owner needs. The people whose accounts are attacked would hear less.

### Keep both systems whole

Nothing is lost, and every operator keeps configuring two webhooks.

### Move the rules, share the delivery

The rules keep their thresholds, limits and mail to the account's owner. Only their own delivery
goes.

## Decision

We moved the rules into the security operations package and gave them its delivery.

- They run every minute whatever `DM_SECOPS_ENABLED` says. They read the audit log, which is written
  anyway, and write nothing to the security operations tables, so turning it off still means it
  stores no new personal data.
- They do not consult mutes, closures or alert limits of the console.
- They post to `DM_SECOPS_WEBHOOK_URL`, signed, and mail the addresses in `DM_SECOPS_ALERT_EMAILS`.
  They do not mail the other operators, who never chose these alerts.
- Each rule that fires sends one message, with rule names and counts. The webhook's message has the
  fields of the console's own alerts, so one receiver reads both. The account's id stays in the
  audit log.
- `DM_SECURITY_ALERT_WEBHOOK_URL` and `DM_SECURITY_ALERT_EMAIL` are gone.

## Consequences

- An operator sets up one webhook and one list of mailboxes. The old settings are ignored, so an
  installation that used them must set the new ones or it gets no alert outside the audit log.
- The webhook's receiver must accept the signed JSON format. A Slack-compatible address no longer
  works directly.
- With security operations on, one attack can be reported twice, by two independent paths.
- The message no longer names the account or the masked network. The operator finds them in the
  audit log.

## Where it lives

- [`app/services/secops/audit_rules.py`](gh:app/services/secops/audit_rules.py): the rules and the messages
- [`app/services/secops/notify.py`](gh:app/services/secops/notify.py): the signed webhook
- [`tests/test_secops_audit_rules.py`](gh:tests/test_secops_audit_rules.py)
