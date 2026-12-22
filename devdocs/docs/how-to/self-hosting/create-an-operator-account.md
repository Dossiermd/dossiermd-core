---
title: "Create an operator account"
sidebar_label: "Create an operator account"
sidebar_position: 8
description: "Create the first operator for the console from the command line, add their passkey, and add more operators later."
---

# Create an operator account

The operator console is where you run the installation: feature flags, integrations, data
sources, the patient directory, the audit log and security. It is a separate app with its own
login realm. A patient account cannot sign in to it, and an operator account cannot sign in to the
web app. Operators sign in with a password and a passkey.

There is no way to create the first operator from a setting or a web page. You create it with the
command line, which writes a one-use passkey enrollment code to a private file.

## Before you start

- `DM_SESSION_MODE=enforce` is set in `.env`. The console cannot sign anyone in without it.
- You know the console's address. On your own computer it is `http://localhost:7402`. On a server
  it is the origin in `DM_ADMIN_CONSOLE_ORIGIN`, such as `https://admin.example.com`, which must
  use HTTPS outside development.
- Your browser or device can create a passkey.

## 1. Create the first operator

The command writes the enrollment code only into a directory that belongs to the user running it
and that no other user can write to. The container's `/tmp` belongs to `root` and anyone can write
to it, so first make a private directory inside it.

1. Make the private directory:

   ```bash
   docker compose exec worker sh -c 'mkdir -p -m 700 /tmp/operator'
   ```

2. Create the operator:

   ```bash
   docker compose exec worker python -m app.cli create-admin \
     --email you@example.com \
     --enrollment-file /tmp/operator/enroll.txt
   ```

3. Type a password when asked, then type it again. It must be at least 12 characters. The
   command screens it against a list of common and breached passwords.

   The command prints no secret. It writes the enrollment code to `/tmp/operator/enroll.txt`,
   readable only by the container's user.

4. Read the code:

   ```bash
   docker compose exec worker cat /tmp/operator/enroll.txt
   ```

5. Delete the file:

   ```bash
   docker compose exec worker rm /tmp/operator/enroll.txt
   ```

The first operator is always a `super_admin`. The command works only once: when an operator
exists, it refuses unless you ask for an offline recovery (see below).

## 2. Add the passkey and sign in

1. Open the console's address in your browser.

2. Enter the email address and password, then select **Sign in**.

   The console shows **Add your operator passkey**.

3. Paste the enrollment code into **Enrollment code** and select **Continue**.

4. Select **Create passkey** and follow your browser's prompt.

   You see **Passkey added. Sign in to continue.**

5. Sign in again with your password, then confirm with the passkey.

   The console's dashboard opens.

The enrollment code works once, and only for 10 minutes. If it has expired, make a new one with
`issue-admin-enrollment`, described below.

## Add a backup passkey

With only one passkey, losing the device that holds it locks you out until someone resets it on the
server. Add a second one on another device or a security key:

1. Open **Your account**.

2. Type a name for the new passkey and select **Add a passkey**.

3. Confirm with the passkey you already have.

4. Select **Create passkey** and use the device or security key you want to add.

You can now sign in with either one. To remove a passkey, you confirm with a different one, and you
are signed out everywhere. The last passkey cannot be removed.

## Change your password

Open **Your account**, enter your current password and the new one, and confirm with your passkey.
You are signed out on every device and sign in again with the new password.

If you have forgotten your password, another `super_admin` can set a new one on the **Admins** page.
If nobody can, use the offline recovery below.

## Roles

| Role | Can |
| --- | --- |
| `support` | Read most of the console, including the audit log. |
| `admin` | Also change feature flags, integrations, data sources and patient users, and use the **Security** and **Erasures** pages. |
| `super_admin` | Everything, including managing other operators and instance-wide settings such as the AI provider and audit retention. |

Sensitive changes, such as changing a feature flag or the AI provider, ask the operator to confirm
with their passkey again.

## Add more operators

1. Sign in as a `super_admin` and open **Admins**.

2. Create the new operator and choose their role.

   The new operator has no passkey yet. The console never emails an enrollment code.

3. On the server, find the new operator's id:

   ```bash
   docker compose exec db psql -U dossiermd -d dossiermd -c "SELECT id, email, role FROM admin_users;"
   ```

4. Issue their enrollment code:

   ```bash
   docker compose exec worker sh -c 'mkdir -p -m 700 /tmp/operator'
   docker compose exec worker python -m app.cli issue-admin-enrollment \
     --admin-id <operator-id> --enrollment-file /tmp/operator/new-operator.txt
   docker compose exec worker cat /tmp/operator/new-operator.txt
   docker compose exec worker rm /tmp/operator/new-operator.txt
   ```

5. Give the code to the new operator by a private channel. They sign in and add their passkey as
   in step 2.

## If an operator loses their passkey

An operator with a backup passkey signs in with that one and removes the lost one on **Your
account**.

Otherwise there is no email or password-only recovery. Reset the operator's passkeys from the
command line:

```bash
docker compose exec worker python -m app.cli reset-admin-factor \
  --admin-id <operator-id> --reason-code lost_factor \
  --enrollment-file /tmp/operator/reset.txt
```

The command removes every passkey they have, ends all of that operator's sessions and writes a new enrollment
code. Read it and delete the file as before.

If no operator can sign in at all, `create-admin --offline-recovery --reason-code
operator_recovery` creates or recovers an operator. For a new operator it also needs `--role`.
Every use is recorded in the audit log.

## Related

- [What an operator can see and do](../../explanation/security/operator-access.md) explains what
  this access does and does not reach.
- [The operator console](../../explanation/architecture/operator-console.md) describes how the
  console is built.
- [ADR-0014](/adr/0014-separate-operator-console-and-realm) and
  [ADR-0049](/adr/0049-operator-passkeys) record the decisions behind it.
- The commands are in [`app/operator_cli.py`](gh:app/operator_cli.py).
