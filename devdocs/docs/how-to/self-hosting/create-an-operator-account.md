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

- You can open the console. On your own computer it is `http://localhost:7402`. On a server,
  follow [Open the console on a server](#open-the-console-on-a-server) first.
- Your browser or device can create a passkey.

The commands below are for the full setup. On the [quick start](quick-start-on-a-server.md),
write `docker compose exec server dossiermd-server` in place of
`docker compose exec worker python -m app.cli`, and
`docker compose exec server dossiermd-server exec` in place of any other
`docker compose exec worker`.

## Open the console on a server

On a server the console's address is `https://admin.example.com:7402`, with your own name from
`DM_ADMIN_HOST`. The console has a port of its own, and Docker publishes that port on
`127.0.0.1`, so at first only the server itself can open it. Ports 80 and 443, which serve the web
app, never serve the console or its API. This needs Docker Engine 28.3.3 or later: earlier versions
let other computers on the server's network reach such a port.

:::warning[Release 0.2.0 has no separate port]
That release serves the console at `https://admin.example.com`, on the web app's ports, to anyone who
can reach the web app. Its Compose file ignores `DM_ADMIN_BIND`. Use a later release, or keep the
whole installation off the internet.
:::

You choose who else can open it. The address stays the same whichever you choose, so passkeys keep
working if you change your mind.

### Through an SSH tunnel (the default)

This needs no change on the server.

1. On your own computer, open a tunnel to the server and leave it running:

   ```bash
   ssh -N -L 7402:127.0.0.1:7402 you@your-server
   ```

2. On your own computer, add this line to the hosts file, which is `/etc/hosts` on macOS and Linux
   and `C:\Windows\System32\drivers\etc\hosts` on Windows:

   ```text
   127.0.0.1 admin.example.com
   ```

3. Open `https://admin.example.com:7402`.

Use the name, not `localhost`: the certificate, the sign-in and the passkey all belong to the name.

### From your home network or a VPN

Add the server's private address to `.env`, for example its address in your home network, Tailscale
or WireGuard:

```ini
DM_ADMIN_BIND=192.168.1.20
```

Then run `docker compose up -d --wait`. Every device that can reach that address, and that resolves
`admin.example.com` to it, can open the console. The address must exist when Docker starts, as
[Keep your installation
private](keep-your-installation-private.md#2-publish-the-proxy-on-the-private-address-only)
explains.

### From the internet

:::danger[We advise against this]
The console controls the whole installation. On the internet, anyone can try its sign-in page and
use any fault found in it. A VPN gives you the same access from anywhere without that risk.
:::

If you still need it, set `DM_ADMIN_BIND=0.0.0.0` in `.env` and run `docker compose up -d --wait`.

### If the browser refuses the certificate

A browser does not offer passkeys on a page whose certificate it does not trust, even if you choose
to continue past the warning. The console's certificate comes from the same place as the web app's:

- **Let's Encrypt** (the default) checks `admin.example.com` through port 80, so the name must be in
  public DNS and point at the server, although the console is not on the internet. The name then
  appears in the public certificate logs. The console does not.
- **Caddy's own authority** (`DM_EDGE_GLOBAL_OPTIONS=local_certs`) needs no public name. Each device
  that opens the console must trust Caddy's root certificate, as [Keep your installation
  private](keep-your-installation-private.md#3-get-a-certificate-without-opening-a-port) describes.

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

## Use the console on an Android phone

The operator app opens with your fingerprint. It is not in an app store, so you build and sign it from
[`android/`](gh:android/README.md). Make a signing key once, and keep the file and its password safe:
an update installs over the app only when the same key signed it.

```bash
keytool -genkeypair -keystore ~/operator.jks -alias operator -keyalg RSA -keysize 4096 -validity 10000
export ANDROID_KEYSTORE_FILE=~/operator.jks ANDROID_KEY_ALIAS=operator
read -rs ANDROID_KEYSTORE_PASSWORD && export ANDROID_KEYSTORE_PASSWORD ANDROID_KEY_PASSWORD="$ANDROID_KEYSTORE_PASSWORD"
./gradlew :operator:assembleRelease
```

Install the APK from `operator/build/outputs/apk/release/`. Do not use a debug build for a real
console: it accepts a phone without secure hardware, and a connected computer can read its memory.

The phone must be able to reach the console's address, for example over your home network or VPN. If
the console's certificate comes from your own certificate authority, install that authority's
certificate on the phone too.

1. In the console, open **Your account**, select **Pair a phone** and confirm with your passkey.

2. In the app, select **Scan the pairing code** and scan the code. It works once, for 10 minutes.

3. Check that the app names your own console, enter your password, and select **Pair and unlock**.

The app locks when you leave it for a minute. It asks for your password as well every 30 days, after
you change it, and for most changes. If you add a fingerprint to the phone, Android deletes the app's
key and you pair again.

If you lose the phone, remove it under **Your account** in the console. That ends all your sessions.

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

The command removes every passkey and paired phone they have, ends all of that operator's sessions and writes a new enrollment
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
