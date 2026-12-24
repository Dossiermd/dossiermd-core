---
title: "The operator console"
sidebar_label: "Operator console"
sidebar_position: 8
description: "The separate app and auth realm that operators use to run a deployment, what it manages, and how it relates to the API."
---

# The operator console

Operators run a DossierMD deployment from a separate web app, the operator console. It is not
part of the patient apps, and operators sign in to it with separate accounts. This page explains
why it is built that way, what it manages, and how it talks to the API. It is for self-hosters
who operate an install and for reviewers checking what operator access means.

## A separate app and a separate realm

[`admin/`](gh:admin/) is its own Vite, React, TypeScript and Tailwind app, served on its own
origin (port 7402 in every Compose file, published on the server's own `127.0.0.1` by default). It shares only the API, the generated API types and the
`@dossiermd/shared` package (UI primitives, the brand mark and the browser-session code) with the
patient web app.

```mermaid
flowchart LR
  console["admin: operator console"]
  patientapp["web, Android, iOS"]
  adminroutes["/admin routes"]
  patientroutes["patient routes"]
  admins[("admin_users")]
  users[("users")]
  console -->|"admin realm token"| adminroutes
  patientapp -->|"user realm token"| patientroutes
  adminroutes --> admins
  patientroutes --> users
```

The separation runs through every layer
([ADR-0014](/adr/0014-separate-operator-console-and-realm)):

- **Separate accounts.** Operators are rows in `admin_users`
  ([`app/models/admin_user.py`](gh:app/models/admin_user.py)), not patient `users`. The two kinds
  of account are stored in different tables and share no credentials.
- **Separate tokens.** Every token carries a realm claim, `user` or `admin`, and the token decoder
  rejects a mismatch. The patient dependency `get_current_user` expects `user`; the operator
  dependency `get_current_admin` expects `admin`. A stolen patient token opens no operator route,
  and the reverse.
- **Separate origins.** The console's origin is set by `DM_ADMIN_CONSOLE_ORIGIN`, and operator
  passkeys are bound to it. The console's browser origin (`DM_BROWSER_ADMIN_ORIGINS`) is listed
  apart from the patient origins (`DM_BROWSER_USER_ORIGINS`).
- **No admin screens in patient apps.** Site administration never appears in the patient web,
  Android or iOS app. The patient parity rule does not apply to the console; its rule is that it stays in
  step with the admin API.

## Operator accounts and sign-in

There are three operator roles, from most to least: `super_admin`, `admin` and `support`. Reads
need any active operator (`require_admin`); changes need a minimum role
(`require_admin_role`). Only a `super_admin` manages other operators, and the last
`super_admin` cannot be removed.

Operators sign in with a password and then a passkey with user verification
([ADR-0049](/adr/0049-operator-passkeys)). The console uses the browser session transport. Operator sessions are short: by default the access
token lasts 5 minutes, an idle session 30 minutes and any session at most 8 hours. Sensitive
actions, such as security responses, ask for a fresh passkey check
first.

No start-up path creates an operator. The first one is created deliberately on the server:

```bash
python -m app.cli create-admin --email operator@example.org --enrollment-file <new file in a private directory>
```

The first operator is always a `super_admin`. The command reads the password from a prompt or a
private file and writes a one-use passkey enrolment code to a new file that only the operator can
read. A `super_admin` adds later operators on the Admins page, after a passkey step-up. A new
operator has no passkey until someone on the server runs
`python -m app.cli issue-admin-enrollment` for them; enrolment codes are never emailed. If no
operator can sign in, `create-admin --offline-recovery --reason-code operator_recovery` is the
audited recovery path. An operator who can sign in changes their own password and adds or removes
passkeys on the Your account page.
[Create an operator account](../../how-to/self-hosting/create-an-operator-account.md) has the
full steps.

## What the console manages

| Page | What it does |
| --- | --- |
| Dashboard | Instance statistics |
| Security | Security operations: alerts, activity, detection rules and blocks, when enabled |
| Observability | API and worker metrics, the last week's server errors with a bug report for each, job throughput and failures, connection-pool use |
| Email in | Whether forwarded mail arrives: counts by status, the last receipt, drop reasons and the scanner's limits check, with no addresses or content |
| Users | The patient directory: activate or deactivate an account |
| Erasures | The state of erasure requests |
| Feature flags | Turn features on or off, globally or for chosen users, families or countries |
| Integrations | Turn each wearable or health connector on or off |
| Data sources | Food, medical-code and supplement catalogue imports; the AI assistant's provider and model |
| Audit | The instance-wide audit log |
| Admins | Operator accounts (`super_admin` only) |
| Your account | The signed-in operator's own password, passkeys and paired phones |

Each page calls routes under `/admin` in the same API, defined mostly in
[`app/api/admin.py`](gh:app/api/admin.py), with sign-in in
[`app/api/admin_auth.py`](gh:app/api/admin_auth.py). A catalogue import that an operator starts
is queued for the worker rather than run in the request.

### The operator app

[`android/operator/`](gh:android/operator/) is the console as an Android app. It is separate from the
patient app, and it calls the same `/admin` routes as the console and has the same pages. It asks for
new figures only when the operator taps **Refresh**, so an app left open never extends its own session.
An operator pairs the phone from **Your account**, and the app then opens with a fingerprint
([ADR-0084](/adr/0084-operator-app-phone-keys)).
[`OperatorModel`](gh:android/operator/src/main/java/com/dossiermd/operator/OperatorModel.kt#OperatorModel)
keeps the session in memory only. The session ends when the operator locks the app or leaves it for a
minute, and each unlock is a new sign-in.

An extension can add pages, Security tabs and Data sources cards to the app, as it can to the web
console. The app is built with the empty
[`EXTENSION`](gh:android/operator/src/stub/java/com/dossiermd/operator/Stub.kt#EXTENSION) unless the
Gradle property `dm.operatorExtension` names a folder with another one. CI takes the `operator` folder
of the checkout's extension tree, if there is one
([ADR-0063](/adr/0063-public-core-in-two-repositories)).

### Feature flags

Flags are the main way an operator shapes an install
([ADR-0015](/adr/0015-operator-feature-flags)). One evaluator,
[`app/services/feature_flags.py`](gh:app/services/feature_flags.py), resolves a flag for a
caller in this order:

1. If an installed extension turns the feature off for the family, it is off.
2. If a deny rule matches the user, the family or the user's declared country, it is off.
3. If any allow rule exists, it is on only for callers who match one.
4. Otherwise the flag's default applies.

The clients fetch the resolved map and use it to show or hide pages and routes, and
`require_flag` refuses the matching API routes when a flag is off. A patient can also hide
optional pages from their own menu; that only tidies their interface and never gates the API.
`KNOWN_FLAGS` in the evaluator is the registry of gateable features. Features that are not ready
for every install ship switched off ([ADR-0034](/adr/0034-new-features-ship-switched-off)).

The AI assistant settings are an example of operator-tunable configuration that does not need a
restart. They are stored as instance settings in the database. Secrets never are: a chat
provider's API key stays in the `ai` service's environment.

## Security operations

The Security page is the console for the optional security operations feature
([ADR-0053](/adr/0053-security-operations-console)). With `DM_SECOPS_ENABLED` on, the worker runs
detection rules over the audit log and other signals every minute, and the page shows alerts,
evidence, runbooks and response actions such as blocking a network or securing an account.
Every response action asks for a passkey step-up.

## What the console does not do

The console is built around running the service. It has no screen for reading a family's
records, and its directories, audit views and security pages show operational fields. That is a
property of the tool, and the console is not the boundary that protects health data from the
operator. An operator who controls the server holds a legacy family's keys, and can change the
software to keep a zero-standing-key family's key when a member next sends it.
[What an operator can see and do](../security/operator-access.md) sets out that boundary exactly,
and the [threat model](../security/threat-model.md) explains why the server still decrypts.
