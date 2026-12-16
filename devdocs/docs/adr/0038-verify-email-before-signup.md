---
title: "ADR-0038: An email address is verified before the account exists"
sidebar_label: "0038: Verify email before sign-up"
sidebar_position: 38
sidebar_custom_props:
  area: "Accounts and access"
description: Why a new account's email address is verified with a code before the account is created.
---

# ADR-0038: An email address is verified before the account exists

- **Status:** Accepted
- **Date:** 2026-10-05
- **Deciders:** Project maintainers

## Context

Until October 2026, signing up created an account immediately with whatever email address
was typed in. Nothing checked that the person controlled that inbox. Several parts of the
system nonetheless treated the address as identity: invitations were matched to it,
digests and security notices were sent to it, and an operator could promote an address.

That allowed two kinds of harm. Someone could register with another person's address
before they did, and so receive invitations meant for them or block them from signing up.
And mail could be sent to addresses whose owners had never asked for it.

A change on 2026-10-05 introduced verify-first sign-up and verified email changes.

## Options considered

### Create the account, then ask for verification

The common pattern. The account exists, with a session, before the address is proven, so
everything that trusts the address needs a separate "verified" check, and an unverified
squatter still holds the address.

### Verify first, and create the account only on proof

The sign-up is a pending challenge until the person enters the mailed code or opens the
link. No user row exists before that.

### No verification at all

Simplest for a single-family install with no mail server. It keeps both problems above.

## Decision

We verify the address before the account exists, and we only trust addresses that have
been verified.

- **Pending sign-up.** Sign-up creates an `EmailChallenge` with purpose `signup`, holding the
  Argon2 hash of the chosen password, and sends a six-digit code and a link. No `User` row is
  created. `POST /auth/register/verify` with the correct code creates the account and returns
  the first session and the one-time recovery phrase
  ([ADR-0010](/adr/0010-recovery-phrase-for-backups)).
- **Challenge storage.** Codes are stored as an HMAC keyed from the server's JWT secret, so a
  database leak alone can't brute-force the million possible codes offline. Link tokens are
  stored as SHA-256 hashes. A challenge lasts 30 minutes and allows five wrong attempts.
  There is at most one open challenge per sign-up address and per user and purpose; a resend
  replaces it.
- **Email changes are verified too**, to the new address, before the sign-in address
  changes, and the old address is told about the change.
- **One trust rule.** `trusted_email(user)` returns the address only if it was verified.
  Anything that treats the address as identity (invite matching, digests, operator
  promotion) uses it. Security warnings (new-device alerts, email-changed notices, password
  reset) don't, because withholding a warning from the current holder only helps an
  attacker.
- **Existing accounts are grandfathered.** The migration set `email_verified_at` to the
  account's creation time for accounts that existed before the change.
- **An off-switch for small installs.** `DM_EMAIL_VERIFICATION` defaults to true. Production
  startup refuses to run with it on and no mail transport configured, because no one could
  ever receive a code; the operator can set it to false to keep instant sign-up, and then
  every address is trusted as before. An installation configured as hosted
  (`DM_DEPLOYMENT_KIND=hosted`) must keep it on.
- **Verification refusals are never 401 or 403.** The mobile apps end the session and wipe offline data on
  DossierMD's own 401/403 ([ADR-0031](/adr/0031-encrypted-offline-vault-on-phones)), so
  verification errors use other 4xx codes.

## Consequences

- An address can't be claimed by someone who doesn't control it, and nothing is mailed to an
  address before its owner asks.
- Sign-up needs working outbound mail. A self-hoster without SMTP must either configure it or
  turn verification off and accept the old behaviour.
- Sign-up has an extra step, with codes, resends, expiry and attempt limits on web, Android
  and iOS. The code normaliser and the copy are a shared twin
  ([ADR-0017](/adr/0017-shared-logic-twins)).
- Pending sign-ups are pre-account state: they are not part of any family and are excluded
  from family backups.
- Invitations later bound their own proof of the invited address to the same challenge
  table, so accepting an invitation also proves the inbox.
- **Revisit if** passkey-only accounts without an email address are wanted. The current model
  assumes every login has a verified address.

## Where it lives

- [app/services/email_verification.py](gh:app/services/email_verification.py): challenges,
  codes, links and `trusted_email`
- [app/api/auth_email.py](gh:app/api/auth_email.py): verify-first sign-up and email-change
  endpoints
- [app/models/email_challenge.py](gh:app/models/email_challenge.py): the challenge table
- [app/config.py](gh:app/config.py): `email_verification` and the startup checks
- [tests/test_email_verification.py](gh:tests/test_email_verification.py) and
  [tests/test_email_verification_service.py](gh:tests/test_email_verification_service.py)
- [Authentication, sessions and account recovery](../explanation/security/authentication-and-sessions.md)
