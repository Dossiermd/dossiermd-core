---
title: "ADR-0049: Operators sign in with a password and a passkey, and confirm privileged actions with a fresh passkey"
sidebar_label: "0049: Operator passkeys and step-up"
sidebar_position: 49
sidebar_custom_props:
  area: "Accounts and access"
description: Why operators sign in with a password and a passkey, and confirm privileged actions with a fresh passkey.
---

# ADR-0049: Operators sign in with a password and a passkey, and confirm privileged actions with a fresh passkey

- **Status:** Accepted
- **Date:** 2026-10-26
- **Deciders:** Project maintainers

## Context

The operator console is a separate app with its own account table and token realm
([ADR-0014](/adr/0014-separate-operator-console-and-realm)). Operators can deactivate and erase
patient accounts, change feature flags, AI settings and audit retention, and manage other
operators. They control the service that holds every family's records.

Until October 2026 an operator signed in with a password alone. A phished, reused or guessed
operator password was a full operator session, and once signed in an operator could perform
any action their role allowed for as long as the session lasted.

Phishing-resistant authentication was the goal. A WebAuthn passkey is bound to the console's
origin, so a look-alike site cannot collect a usable assertion, and user verification (PIN,
fingerprint or face) means possession of the device alone is not enough. A time-based one-time
code (TOTP) can be relayed by a phishing page in real time.

## Options considered

### Password plus TOTP

Familiar and cheap, and the patient realm already supports it. It is not phishing-resistant,
and the shared secret can be copied.

### Passkey only

Simplest for the operator. A stolen unlocked device with a synced passkey would then be the
whole credential.

### Password plus a user-verified passkey, and a fresh passkey for privileged actions

Two factors at sign-in, one of them origin-bound. Privileged mutations need a new assertion for
that one action, so a hijacked session can't act on its own.

## Decision

Every operator signs in with a password **and** a user-verified passkey, and every privileged
action needs a fresh passkey confirmation.

- `POST /admin/auth/login` checks the password and answers with a passkey challenge or an
  enrollment step. It never issues a token. The passkey completion,
  [`complete_operator_signin`](gh:app/services/admin_factors.py#complete_operator_signin), is the only operator
  session issuer. There is no password-only operator session and no email recovery.
- Operator credentials, challenges and enrollment codes live in their own tables and use the
  console's own origin as the relying party, configured once (`DM_ADMIN_CONSOLE_ORIGIN`, equal to
  `DM_BROWSER_ADMIN_ORIGINS`). They never touch the patient passkey service.
- Operator sessions are short: 5-minute access tokens, a 30-minute idle limit and an 8-hour
  absolute limit, which production refuses to raise. Refreshing never raises assurance or
  extends the absolute end.
- A **step-up** receipt comes from a new user-verified assertion. It is bound to the session,
  browser context, purpose and target, lasts at most 300 seconds, is used once, and is consumed
  in the same transaction as the change it authorises. Purposes have minimum roles (for example,
  erasing a patient and managing operators need `super_admin`). A receipt never raises a role.
- The first operator comes from the command line: `python -m app.cli create-admin` writes a
  one-use, ten-minute enrollment code to a new private file, and the operator enrolls a passkey
  in the console. A lost passkey is reset by another `super_admin` confirming with their own
  passkey, or offline with `reset-admin-factor`.

## Consequences

- A stolen operator password is not enough to sign in, and a stolen session can't perform a
  privileged action without the operator's device.
- Operators need a passkey-capable device and browser. Recovery goes through another super
  admin or shell access to the server, never through email.
- Operator sign-in requires `DM_SESSION_MODE=enforce`, because assurance hangs off a
  server-side session ([ADR-0046](/adr/0046-server-side-sessions)).
- The console's origin is the passkey's relying party. Moving the console to a new host
  invalidates enrolled passkeys, so the origin is chosen once per install. A deployment may also
  keep the console reachable only on a private network; that is an installation choice outside
  this record.
- Every privileged console action has to declare its step-up purpose and target, which is
  extra work for each new admin endpoint.

## Where it lives

- [`app/services/admin_factors.py`](gh:app/services/admin_factors.py): ceremonies, the sign-in finaliser, step-up receipts
- [`app/services/admin_sessions.py`](gh:app/services/admin_sessions.py), [`app/api/admin_auth.py`](gh:app/api/admin_auth.py)
- [`app/models/admin_security.py`](gh:app/models/admin_security.py): operator credential, challenge, receipt and notice tables
- [`app/operator_cli.py`](gh:app/operator_cli.py): `create-admin`, `issue-admin-enrollment`, `reset-admin-factor`
- [`tests/test_admin_factors.py`](gh:tests/test_admin_factors.py), [`tests/test_admin_step_up.py`](gh:tests/test_admin_step_up.py)
