---
title: "ADR-0084: The operator app signs in with a key on the phone, paired from the console"
sidebar_label: "0084: Operator app phone keys"
sidebar_position: 84
sidebar_custom_props:
  area: "Accounts and access"
description: Why the operator app signs in with a key that the phone's fingerprint unlocks, and what that key may do.
---

# ADR-0084: The operator app signs in with a key on the phone, paired from the console

- **Status:** Accepted. Adds a second way to sign in to [ADR-0049](/adr/0049-operator-passkeys)
- **Date:** 2026-12-23
- **Deciders:** Project maintainers

## Context

An operator signs in to the console with a password and a passkey, and a session ends after 30
minutes without use or 8 hours at most ([ADR-0049](/adr/0049-operator-passkeys)). That is right for
a browser on a shared desk. On the operator's own phone it means a full sign-in several times a day,
so nobody looks at the console there. We want an Android app that opens with a fingerprint, like the
patient app, without making operator sessions long-lived.

Android's passkeys do not fit. Android gives an app a passkey only for a website that publishes a
file naming the app, and it fetches that file from the public internet. We advise people to keep the
console on a private network ([ADR-0073](/adr/0073-operator-console-off-the-public-ports)), where
that fetch can't succeed.

## Options considered

### Keep a long session on the phone

The simplest change. A session token copied from the phone would then be operator access for weeks,
with no fingerprint needed.

### Show the web console inside an app

Little new code, but the page inside the app can't use passkeys either, for the same reason, so it
does not remove the sign-in.

### A key on the phone that a fingerprint unlocks

The phone makes a key pair in Android's Keystore. The private key can't leave the phone and signs
only after a fingerprint, once each time. The server knows only the public half.

## Decision

The operator app signs in with a key of its own, and every session stays as short as before.

- **Pairing starts in the console.** A signed-in operator confirms with a passkey and gets a one-use
  code, valid for 10 minutes, shown as a QR code. The phone sends it with the operator's password
  and its new public key. Pairing creates no session. An operator can pair up to five phones.
- **Opening the app is a sign-in.** The app asks for a challenge that only that phone can answer,
  the fingerprint signs it, and
  [`complete_operator_signin`](gh:app/services/admin_factors.py#complete_operator_signin), still the
  only operator session issuer, starts a normal session. The app keeps that session in memory only.
- **The password comes back every 30 days**, and after every password change. It is checked only
  after the phone's signature, so nobody without the phone can guess it here.
- **Risky actions need the password too.** The phone's key alone confirms only a security
  response, such as blocking a network, and the operator's own password change, which asks for the
  current password itself. Every other confirmation also needs the password, feature flags and the
  AI provider included. A phone can never add or remove
  a passkey or a phone.
- **A phone is not a passkey.** It can't sign in to the web console and never counts as the passkey
  that remains. Removing a phone in the console ends every session of that operator.
- The messages have the shape of WebAuthn, so the server checks them with the code that checks
  passkeys.

## Consequences

- The server can't tell that the key is kept in secure hardware or that a fingerprint was read. It
  trusts the app that the operator installed and paired. The app refuses to pair when Android
  reports that the key is not in secure hardware. We don't use Android's key attestation: it would
  tie an installation to Google's certificates, and the person pairing the phone is the operator.
- Someone who takes the phone and can pass its fingerprint check can read the console and confirm
  the short list of actions until the phone is removed, but can't do the rest without the password.
- Adding a fingerprint to the phone makes the key unusable, and the phone has to be paired again.
- The key belongs to one console address. Moving the console to a new address means pairing again.
- Restoring the whole database unpairs every phone, because the dump can hold a lost phone that was
  removed after it was taken.
- Opening the app writes an audit entry each time, but a security notice and an email only when the
  password was asked for.

## Where it lives

- [`app/services/admin_phones.py`](gh:app/services/admin_phones.py): pairing and the phone's challenge
- [`app/services/admin_factors.py`](gh:app/services/admin_factors.py): the ceremonies, and what a phone may confirm
- [`app/api/admin_auth.py`](gh:app/api/admin_auth.py), [`admin/src/pages/AccountPage.tsx`](gh:admin/src/pages/AccountPage.tsx)
- [`tests/test_admin_phones.py`](gh:tests/test_admin_phones.py)
