---
title: "ADR-0052: Account-takeover defences: rescue links, a passkey factor, a reset hold and a new-device hold"
sidebar_label: "0052: Account-takeover defences"
sidebar_position: 52
sidebar_custom_props:
  area: "Accounts and access"
description: Why DossierMD added rescue links, a passkey factor, a hold on password resets and a hold on new devices against account takeover.
---

# ADR-0052: Account-takeover defences: rescue links, a passkey factor, a reset hold and a new-device hold

- **Status:** Accepted
- **Date:** 2026-11-07
- **Deciders:** Project maintainers

## Context

A DossierMD account opens a family's medical records, so its sign-in is worth attacking. Two
attackers matter most: someone who has the password (phished, reused or guessed), and someone
who can read the account's mailbox. Each can try to turn a moment of access into permanent
control: change the email address, add their own passkey or authenticator, mint an API token,
or share the records out.

The account already sent alerts for a sign-in on a new device and for an email change, but an
alert only told the owner something had happened. A password reset proved only control of the
inbox. A passkey protected passkey sign-in, but an account with a passkey and no authenticator
app could still sign in with the password alone. And a freshly signed-in session could change
the account's recovery settings straight away.

## Options considered

### Require an authenticator app for everyone

Strong, but it pushes a setup step on every patient, including those who are least able to
manage one. It conflicts with progressive disclosure
([ADR-0012](/adr/0012-progressive-disclosure-one-core)).

### Detect and alert only

Rely on operators and alerts. An alert after the fact doesn't give the account back.

### Layered, targeted defences

Treat an existing passkey as a second factor, delay the actions an attacker needs, and let the
owner undo a takeover from the alert email itself.

## Decision

We added five defences that work together.

- Rescue links. The new-device alert, the email-change notice and the reset-hold notice
  each carry a one-use "this wasn't me" link, valid for 72 hours and stored only as a hash.
  Redeeming a new-device or email-change link
  ([`redeem_rescue_link`](gh:app/services/account_rescue.py#redeem_rescue_link)) signs out every session,
  revokes API tokens, replaces the known password with a random one, and removes any passkey,
  authenticator app or recovery-phrase holding set up since the earliest live alert. Factors
  that predate that alert stay. An email-change link also restores the old address, and a
  new-device link restores the address it was mailed to if it has changed since. A normal reset
  link then goes to the owner's address. The reset-hold link only cancels the waiting reset. Redeeming a link retires every link issued after
  it, so an attacker who chained a second change can't use the link that reached their own
  mailbox.
- A passkey is a second factor at password sign-in. On an account with a passkey and no
  authenticator app, a correct password returns a passkey challenge, not a session. The same
  rule applies when a signed-in session re-confirms a sensitive change.
- A 72-hour hold on inbox-only resets. On such an account a reset proves only the inbox,
  so the new password waits for 72 hours and nothing else changes in the meantime. The owner is
  mailed a rescue link and sees a banner with a cancel control, which needs their current
  password or an older passkey. A second reset replaces the waiting password and restarts the
  72 hours.
- A new-device hold. For the first 60 minutes after signing in on a new device, that
  session can't change the email address, set up or remove an authenticator app or a passkey,
  reissue a recovery phrase, or mint an API token
  ([`require_settled_device`](gh:app/services/device_hold.py#require_settled_device)). The refusal is a typed `403`
  that says how long to wait; the session keeps working.
- Step-up for sharing. Creating anything that sends records outward (for example share links,
  report links and schedules, invitations, connection codes, claim grants, emergency access) needs a
  password or passkey confirmation from the last five minutes.

## Consequences

- A stolen password alone no longer opens an account that has a passkey, and a stolen inbox
  alone takes three days to turn into a working password, while the owner holds a link that
  cancels it.
- The owner can take the account back from the alert email without signing in.
- Legitimate users meet some friction: a one-hour wait for security changes on a new device,
  a three-day wait for a passkey holder who resets by email, and a confirmation before sharing.
- A replaced reset restarts the hold, so someone holding the inbox can keep delaying the
  owner's own held reset. The owner can still cancel it, and the recovery phrase path is
  immediate.
- Sign-in, resets and rescue write audit evidence, and the security page shows recent account
  activity.

Related: [ADR-0046](/adr/0046-server-side-sessions), [ADR-0053](/adr/0053-security-operations-console),
[ADR-0009](/adr/0009-capability-tokens-stored-hashed).

## Where it lives

- [`app/services/account_rescue.py`](gh:app/services/account_rescue.py): rescue links and [`secure_account_locked`](gh:app/services/account_rescue.py#secure_account_locked)
- [`app/services/password_reset_hold.py`](gh:app/services/password_reset_hold.py): the reset hold
- [`app/services/device_hold.py`](gh:app/services/device_hold.py): the new-device hold
- [`app/services/recent_auth.py`](gh:app/services/recent_auth.py): the sharing step-up
- [`app/api/auth.py`](gh:app/api/auth.py): `/auth/passkey-factor/begin` and `/complete`
- [`tests/test_account_rescue.py`](gh:tests/test_account_rescue.py), [`tests/test_passkey_factor.py`](gh:tests/test_passkey_factor.py), [`tests/test_password_reset_hold.py`](gh:tests/test_password_reset_hold.py), [`tests/test_device_hold.py`](gh:tests/test_device_hold.py), [`tests/test_sharing_step_up.py`](gh:tests/test_sharing_step_up.py)
