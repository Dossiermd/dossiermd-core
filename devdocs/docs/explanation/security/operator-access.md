---
title: "What an operator can see and do"
sidebar_label: "Operator access"
sidebar_position: 11
description: "The separate operator auth realm, its roles, what the console can and cannot show, how activity is audited, the security operations console, and the limit that the server's operator holds the keys."
---

# What an operator can see and do

An **operator** is whoever runs a DossierMD server: a person self-hosting for their family, or the
staff of a hosted service. This page separates two kinds of operator power that are easy to
confuse: what the operator console lets them do, and what control of the server itself lets them
do. It is for patients choosing whom to trust and for reviewers checking the boundary.

## The limit that comes first

DossierMD encrypts data on the server, and the server decrypts it to serve requests. It is not
end-to-end encrypted. How far control of the host reaches depends on each family's custody mode
([the encryption model](encryption-model.md)):

- **A legacy family** (created under `DM_TNO_MODE=compat`). Whoever controls the host, its
  environment and the key service can unwrap the family's data key and read everything.
- **A zero-standing-key family** (created under `DM_TNO_MODE=enforce`). The server stores no key
  that opens it. Whoever controls the host reads its content only while a key is in reach: during
  a member's request, the use of a token, a background job's ticket of up to 30 minutes, or a
  recovery through the 72-hour escrow, whose seed an operator who runs that service holds. Its
  plaintext metadata, such as names, dates and record types, is readable at any time, and so are
  the health-connector credentials, which let the server fetch new readings from a vendor with
  no member present. A server modified to keep the keys it is handed keeps them.

In both modes the audit trail records only what the running code chooses to record. The
[threat model](threat-model.md) sets out that boundary and the defences that make bulk access
slower and louder.

Everything below is about the console: a deliberately smaller surface that does not use that power.

## A separate auth realm

The operator console is its own app ([`admin/`](gh:admin/)) with its own credential store, not an
area of the patient app ([ADR-0014](/adr/0014-separate-operator-console-and-realm)). The two
auth realms are kept apart in several ways at once:

- Operators have their own accounts, in `admin_users`
  ([`app/models/admin_user.py`](gh:app/models/admin_user.py)), not in the patient `users` table. A
  patient account cannot be promoted into the console; the legacy patient `is_superuser` flag grants
  no console access.
- Every token carries a `realm` claim, `user` or `admin`, and each auth realm has its own issuer
  and audience settings; a production server refuses to start if the two audiences are the same.
  A token from one auth realm is refused by the other
  ([`app/security/tokens.py`](gh:app/security/tokens.py)).
- Patient routes use `get_current_user`; console routes use `require_admin` and
  `require_admin_role` ([`app/deps.py`](gh:app/deps.py)).
- The console has its own origin (`DM_ADMIN_CONSOLE_ORIGIN`) and its own cookies.

### Signing in

Operators sign in with a password and then a passkey with user verification
([ADR-0049](/adr/0049-operator-passkeys)). A phone paired with the operator app signs in with a key
of its own instead ([below](#a-paired-phone)). Those are the only ways to obtain a console session;
a password alone never does. Console sessions are short: by default, and at most, a
five-minute access token, a 30-minute idle limit and an eight-hour absolute limit.

The first operator is created, and a locked-out operator recovered, only from the command line on
the server ([`app/operator_cli.py`](gh:app/operator_cli.py)):

```bash
docker compose exec worker sh -c 'mkdir -p -m 700 /tmp/operator'
docker compose exec worker python -m app.cli create-admin \
  --email ops@example.org --enrollment-file /tmp/operator/enroll.txt
```

`create-admin` makes the first operator, as a `super_admin`, once, and writes a one-use passkey
enrolment code to a new file readable only by its owner. The file's directory must already exist,
belong to the user running the command and not be writable by group or others, and the file itself
must not exist yet. After that, a `super_admin` can add operator accounts in the console, but a new
operator can enrol a passkey only with a code issued on the command line: `issue-admin-enrollment`
and `reset-admin-factor` issue codes for an operator with no passkey or a lost one. There is no way
to create an operator from environment variables. An operator who can already sign in manages their
own password and further passkeys in the console, as described below. Steps are in [Create an operator account](../../how-to/self-hosting/create-an-operator-account.md).

### Roles and step-up

There are three roles, ranked `support` < `admin` < `super_admin`
([`app/models/admin_user.py`](gh:app/models/admin_user.py)).

| Role | Can |
| --- | --- |
| `support` | Read most of the console, including patient accounts and the audit log without its security-operations entries |
| `admin` | Also manage feature flags, integrations, data sources and patient accounts (activate or deactivate), retry stuck erasures, open the security operations page and take containment actions |
| `super_admin` | Also manage operators, change the AI provider, change audit retention, prune audit rows, mute security rules, erase a patient account and give a family without an owner an owner |

Consequential changes need more than a session. Changing operators or an operator's passkey,
feature flags, integrations, the AI provider or audit retention, pruning audit rows, activating,
deactivating or erasing a patient account, making a member the owner of a family without one,
retrying a stuck erasure, and every security containment action ask for a fresh passkey assertion. It
yields a single-use receipt, valid for at most five minutes and bound to its purpose and target
([`app/services/admin_factors.py`](gh:app/services/admin_factors.py)). A missing or spent receipt
answers `403 operator_step_up_required`, never `401`, so it does not end the session. Each purpose
names the lowest role allowed to use it.

### An operator's own password and passkeys

Every role has a **Your account** page
([`app/services/admin_account.py`](gh:app/services/admin_account.py)). Each change there needs a
fresh receipt of its own, and an operator can reach only their own account.

- **Changing the password** also needs the current password. It ends every session of that operator,
  including the one that made the change.
- **Adding a passkey** keeps existing sessions. The confirmation comes from a passkey the operator
  already has, so a stolen session cannot add one. An operator can have up to 10 passkeys and sign
  in with any of them.
- **Removing a passkey** must be confirmed with a different passkey, and ends every session. The last
  passkey cannot be removed.

- **Pairing a phone** keeps existing sessions, and is confirmed with a passkey like adding one. An
  operator can have up to five phones. Removing one is confirmed with a passkey and ends every
  session.

Each change is written to the audit log, appears in the operator's security notices and is emailed
to them when email is set up. With security monitoring on, it also raises an alert. A super admin
can still set another operator's password on the **Admins** page, but not their own.

### A paired phone

The operator app for Android opens with a fingerprint. The phone holds a key that Android lets it use
only after a fingerprint, once each time, and each use starts a normal short session
([`app/services/admin_phones.py`](gh:app/services/admin_phones.py),
[ADR-0084](/adr/0084-operator-app-phone-keys)). The app also asks for the password:

- when 30 days have passed since it was last given, or the password has changed;
- to confirm a step-up action, such as changing a feature flag, managing operators or erasing a
  patient.

The phone's key alone confirms only a security response, such as blocking a network, so that you can
act fast. Changing your own password asks for the current one as always. A phone
can't add or remove a passkey or a phone, and it can't sign in to the web console.

The server can't check that the key is in secure hardware or that a fingerprint was read. It trusts
the app that the operator installed and paired. If a phone is lost, remove it on **Your account**.

### Giving a family without an owner an owner

When an owner's account is erased, or a restore replays that erasure, a family can be left with
members but no owner, and then nobody in it can manage it. A `super_admin` can make one of those
members the owner, on the **Patient users** page or with
[`assign-owner`](../../reference/cli.md#assign-owner)
([`app/services/family_owner.py`](gh:app/services/family_owner.py)). The limits are:

- The family must have no owner. An owner whose login is deactivated still counts, so deactivating
  an owner is not a way to replace them.
- The new owner must already be a member, with an active login and a verified email address. Nobody
  can be added to a family this way.
- In a zero-standing-key family, the member must already hold a working copy of the family's keys.
  Ownership never opens records that the member could not open before.
- The operator gets no membership, no key and no records.
- The console asks for a fresh passkey assertion for that exact member. The change is written to the
  audit log with the operator, the family and the member, and the family sees it in its own activity
  log.
- The new owner has to sign in again. A phone that is signed out this way deletes entries it has not
  sent yet, so ask them to open the app while it is online first. Every active login of the family is told by email when
  email is set up.

What remains is trust in a `super_admin`, who can also erase an owner's account. When an owner is
erased, the server promotes the family's highest-ranking confirmed member by itself, so an operator
gets a choice only when no confirmed member is left to promote. Both steps are in the audit log.

## What the console shows, and what it does not

The console never receives a family data key or decrypted family data. A few console actions make
the server decrypt on its own, such as rebuilding a family's search index, but what is decrypted
stays on the server. One setting does change where decrypted data goes: a `super_admin`, after a
fresh passkey step-up, can change the provider address that assistant chat and meal-photo estimates
are sent to ([`put_ai_settings`](gh:app/api/admin.py#put_ai_settings)). An address outside the installation is
accepted only when `DM_AI_EXTERNAL_ENABLED` is on, and under the shipped Compose file the `ai`
sidecar still has no route to it unless the operator changes the network
(see [AI features and where data goes](ai-and-data-egress.md#where-the-models-run)).
[What an attacker gets](what-an-attacker-gets.mdx) shows this next to the other ways in.

| The console can show | The console cannot show |
| --- | --- |
| Instance counts and usage | Records, measurements, labs, medications, notes |
| Patient accounts: email, display name, active, email verified, created, erasure pending | Documents, photos and their contents |
| Families without an owner: the family id and its members' accounts, to a `super_admin` | The name of a family or the people recorded in it |
| Erasure requests and their state | Journal entries, cycle data, genetics |
| Feature flags and integration switches | Anything marked private |
| The global audit log: which kind of actor did what, when, to which id | The text of any record named in the audit log |
| AI provider settings and the status of the AI sidecar | Family recovery phrases or keys |
| The security operations page, when it is turned on | |

Turning a feature flag on can open new ways for data to leave, such as the AI assistant connector
(see [AI features and where data goes](ai-and-data-egress.md)). A flag decides what the server
offers; it does not hand the console the data.

## Audit logging

Every decryption goes through one function, `open_family_cipher`, which writes a `key_unwrap`
audit row naming the principal and the family, with a count when one request unwraps the key
more than once. It does not store the caller's reason (see
[ADR-0008](/adr/0008-one-audited-plaintext-boundary)). Background work runs under named worker
principals, such as `malware-scan` or `share-link`, so a decryption is always attributed to
something specific. Security events, sign-ins, factor changes, shares and console actions are
audited too; console actions are attributed to the operator (`ActorType.admin`).

What an audit row holds is narrow ([`app/audit/`](gh:app/audit/)):

- ids, a fixed action name, a family id and a short fixed reason;
- the client network address only when the server could verify it, and a bounded client label,
  never a raw user agent;
- no email address of a failed sign-in, only a keyed hash of it;
- never health data.

Ordinary rows are kept 365 days, high-volume routine rows 90 days and security rows 730 days
(`DM_AUDIT_RETENTION_DAYS`, `DM_AUDIT_RETENTION_DAYS_ROUTINE`, `DM_AUDIT_RETENTION_DAYS_SECURITY`).
Audit rows are not included in family backups or archives.

Anyone with write access to the database could edit rows there. An optional off-database copy
writes new rows, in hash-chained batches, to an S3 bucket with Object Lock in compliance mode
(`DM_AUDIT_SINK_S3_BUCKET`), so what has already left cannot be rewritten
([`app/services/audit_sink.py`](gh:app/services/audit_sink.py)). Someone holding the database can
still stop new rows from leaving.

Each family sees its own activity in the app, and each person can see their own security activity
(see [account-takeover defences](authentication-and-sessions.md#account-takeover-defences)).

## Security operations

The security operations console helps an operator notice and contain an attack: credential
stuffing, a password-reset flood, a session stolen from a new device, an unusual burst of key use
([ADR-0053](/adr/0053-security-operations-console)). It is off by default (`DM_SECOPS_ENABLED`).
Its code is in [`app/services/secops/`](gh:app/services/secops/).

Its design starts from the fact that a security tool is itself a store of sensitive data:

- Signals hold closed values and keyed hashes. A signal row records a kind, one of seven route
  classes with no clinical meaning, the account id when there is one, and keyed hashes of the
  network and token. It holds no raw IP address, email address, URL, path, query text or health
  data. The security tables have no free-text field, because a notes field invites someone to
  paste patient details.
- Detection reads no health data. Rules read signal rows, audit rows, database catalogue views
  and the key service's counters. They never open a family cipher.
- No location is derived. There is no geolocation or ASN lookup. Optional threat feeds
  (`DM_SECOPS_FEEDS`) are public lists fetched by the server and matched locally; nothing about
  users is sent out. A match on a Tor exit only adds to an hourly count with no account on it, so
  someone who uses Tor to protect their privacy does not collect a flag on their account.
- Looking up a person is purpose-bound. Account-level detail opens only from an alert about that
  account, or a step-up lookup with a fixed reason. Each view is audited, and the volume of views is
  itself watched.
- Containment is a human decision. There is no automatic response. Blocking a network for one
  hour, a day or a week, securing an account, and revoking tokens need the `admin` role and a
  passkey step-up; muting a rule needs `super_admin`. A blocked network gets `503
  network_blocked`, never `401` or `403`, so a block does not wipe the phones of patients behind it
  (see [Devices and offline data on phones](devices-and-offline-data.md#only-dossiermd-can-end-a-session)).
- Alerts leave the host. Mail and a signed webhook carry the severity, the rule and a console
  link, with no account, network or token identifier, so an attacker who later gains database
  access cannot unsend them.

Securing an account revokes its sessions, tokens and passkeys, makes the password unusable, and ends
links, invitations and grants the account created. The person is told by email and recovers through
a password reset.

## Limits

- Shell access to the server is total access to legacy families. With the environment and the key
  service, an operator can decrypt every one of them. For zero-standing-key families it is access
  to everything the server holds between requests (metadata, connector credentials, the escrow if
  the recovery service runs there) and to every key handed to the server from then on. The
  command-line tools record their unwraps, and that is all.
- Database write access can blind the console. Signals, alerts and audit rows on the host can be
  edited. The defences are that alerts and the off-database audit copy have already left, and that
  blocks and mutes carry a MAC against simple edits.
- The hashes are pseudonyms, not anonymisation. Anyone holding the application secret can
  recompute them, and a reader of the whole database can link them to accounts without it.
