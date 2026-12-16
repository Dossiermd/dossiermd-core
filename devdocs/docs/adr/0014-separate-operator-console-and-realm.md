---
title: "ADR-0014: The operator console is a separate app and auth realm"
sidebar_label: "0014: Separate operator console and realm"
sidebar_position: 14
sidebar_custom_props:
  area: "Accounts and access"
description: "Why operators use a separate console app and a separate credential realm from patients."
---

# ADR-0014: The operator console is a separate app and auth realm

- **Status:** Accepted
- **Date:** 2026-06-29
- **Deciders:** Project maintainers

## Context

A DossierMD installation needs someone to run it: switch features on and off, load food
and code catalogues, read the audit log, look after patient accounts and answer support
tickets. The people who do this are operators, not patients. On a family's own server the
operator and a patient may be the same person; on a hosted service they are not.

Operator powers are broad. An operator can change what every family sees, so an operator
credential is a much more valuable target than a patient one. Patient credentials, on the
other hand, are spread across phones, browsers and personal access tokens, and every patient
surface is built for convenience (offline use, long-lived refresh, app lock). Mixing the two
kinds of credential in one table and one token format would mean that any weakness in the
patient sign-in path is also a way into site administration.

The first commit already contained a standalone `admin/` app, an `admin_users` table and a
`realm` claim on tokens. An older patient flag, `User.is_superuser`, survives from before
then and is kept only as a legacy path (`python -m app.cli grant-admin`).

## Options considered

### Admin pages inside the patient apps, gated by a role

One codebase and one sign-in. The cost is that every patient client (web, Android, iOS)
would carry administration code, the parity rule would pull operator screens onto phones,
and a patient session that gained the role, by bug or by theft, would be an operator session.

### A role flag on the patient `users` table, with a separate admin frontend

Separates the UI but not the credentials. A patient token and an operator token would still
be the same kind of object, checked by the same dependency, and the same password reset and
recovery flows would apply to both.

### A separate app and a separate credential realm

Operators sign in to their own app, against their own table, and receive tokens that the
patient API refuses. More code to maintain, and an operator who is also a patient has two
accounts.

## Decision

We run the operator console as its own application, `admin/` (a Vite, React and TypeScript
app on port 7402 in development), and authenticate operators in a separate realm:

- Operator accounts live in the `admin_users` table, not in `users`.
- Operator sessions carry `realm="admin"` and their own audience. `get_current_admin`
  accepts only admin-realm tokens, and the patient dependencies refuse them. A patient
  credential and an operator credential share no table and no token.
- Operator endpoints are under `/admin` and are checked with `require_admin` and
  `require_admin_role` (roles from `support` up to `super_admin`).
- The first operator is created from the command line with `dossiermd create-admin`, which
  makes a `super_admin` and writes a one-use enrollment code to a new private file. There is
  no public sign-up for operators.

Site administration is never a patient feature. The patient web, Android and iOS apps
contain no operator screens, and the cross-platform parity rule does not apply to the
console. Its parity rule is narrower: the console stays in step with the admin API, and its
`admin/src/lib/api.gen.ts` is regenerated with the web client's.

## Consequences

- A compromise of the patient sign-in path (a stolen refresh token, a phishing page for
  patients) does not give operator access. The realm check is in one dependency, so it is
  easy to review.
- The operator realm can be hardened on its own schedule. Operators now need a password and
  a user-verified passkey for every session ([ADR-0049](/adr/0049-operator-passkeys)), and
  the console has gained a security operations area
  ([ADR-0053](/adr/0053-security-operations-console)). Neither change touched patient
  sign-in.
- Operators who are also patients keep two accounts. That is deliberate.
- The console is a fourth frontend to build, lint and keep in sync with the generated
  contract. Its scope stays small because it never takes on patient features.
- The legacy `is_superuser` flag is a second, older path to elevated rights. It is kept for
  compatibility only; new operator capabilities go into the `admin_users` realm.
- **Revisit if** operators ever need to act on patient data directly. That would need its
  own decision, because the console today manages the installation, not family records.

## Where it lives

- [admin/](gh:admin/): the console app; [admin/src/App.tsx](gh:admin/src/App.tsx) for its
  routes
- [app/api/admin_auth.py](gh:app/api/admin_auth.py): operator sign-in, separate from patient
  `/auth`
- [app/models/admin_user.py](gh:app/models/admin_user.py): the `admin_users` table
- [app/deps.py](gh:app/deps.py): `get_current_admin`, `require_admin`, `require_admin_role`
- [app/api/admin.py](gh:app/api/admin.py): the operator endpoints
- [app/cli.py](gh:app/cli.py): `create-admin`, and the legacy `grant-admin`
- [tests/test_admin_realm.py](gh:tests/test_admin_realm.py): realm separation tests
- [Operator console](../explanation/architecture/operator-console.md) and
  [What an operator can see and do](../explanation/security/operator-access.md)
