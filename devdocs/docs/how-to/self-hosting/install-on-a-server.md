---
title: "Install DossierMD on a server"
sidebar_label: "Install on a server"
sidebar_position: 1
description: "Run DossierMD for your family on a Linux server, on your home network or a VPN, behind HTTPS, with production settings."
---

# Install DossierMD on a server

This guide puts DossierMD on a Linux server that your family reaches over HTTPS. It assumes you
have done [Run DossierMD on your computer](../../tutorials/run-locally.md) once, so the services
and the operator commands are familiar.

:::danger[Never put DossierMD on the public internet]
We strongly advise you to keep it on your home network, and to use a VPN such as Tailscale or
WireGuard when you are away. It holds your family's health records, and on the internet anyone can
try its sign-in page and use any fault found in it. The steps below set up a private server.
Read [Keep your installation private](keep-your-installation-private.md) before you start: it
explains the names, the address and the certificate, and [what works
differently](keep-your-installation-private.md#what-works-differently-on-a-private-installation).
:::

DossierMD ships a production Compose file, [`compose.selfhost.yml`](gh:compose.selfhost.yml),
for this guide. It serves built copies of the web app and the operator console through Caddy,
publishes no port but Caddy's, restarts every service after a crash or a reboot, and runs the
database migrations before the API starts. You write one file, `.env`, with your secrets and
your choices.

:::tip[Start with the quick-start builder]
The [quick-start builder](generate-configuration.mdx) asks a few questions in your browser and
writes your `.env`, any Compose addition your choices need and the commands to run, for your
own names. This guide explains each of those steps.
:::

For a smaller start, [Quick start on a server](quick-start-on-a-server.md) runs the same app in
three containers, from the same `.env`, without AI, malware scanning or the 72-hour recovery
service.

## What you will build

The proxy is the only service that publishes a port.

```mermaid
flowchart LR
  Browser --> Edge["edge (Caddy, HTTPS)"]
  Edge --> Files["Built web app and console"]
  Edge --> API["api"]
  API --> DB[("db + redis")]
  API --> KMS["kms (master key)"]
  API --> Parser["parser-runner"]
  API --> AI["ai + ollama (optional)"]
  Worker["worker"] --> DB
  Worker --> KMS
  Worker --> Parser
```

The browser loads the web app from `https://app.example.com` and calls the API under
`https://app.example.com/api`. The operator console works the same way on
`https://admin.example.com:7402`, a port of its own that is never on the internet unless you put it
there. Because each app and its API share an origin, the browser makes no
cross-origin calls. The database, Redis, the key service, the parser runner and the AI service
sit on internal Docker networks that only the API and the worker join. The parser runner, which
reads uploaded files, can reach nothing else at all.

## Before you start

You need:

- A Linux server with Docker Engine 28.3.3 or later and Docker Compose 2.24 or later. Earlier
  versions of Docker Engine let other computers on the server's network reach a port meant for the
  server only, such as the operator console's.
- A fixed private address for the server: its address on your home network or in your VPN.
- Two DNS names that point at that address, one for the web app and one for the operator console,
  as [Keep your installation
  private](keep-your-installation-private.md#1-point-the-names-at-the-private-address) describes.
  This guide uses `app.example.com` and `admin.example.com`.
- An SMTP account that can send mail from your domain. DossierMD sends sign-up codes, invitations
  and password resets. You can run without one, as described in step 2.

## 1. Get the code

1. Clone the repository on the server:

   ```bash
   git clone https://github.com/Dossiermd/dossiermd-core.git /srv/dossiermd
   cd /srv/dossiermd
   ```

2. List the release tags:

   ```bash
   git tag --sort=-v:refname
   ```

   The newest release is at the top.

3. Check out that release:

   ```bash
   git checkout <tag>
   ```

   Use the tag in place of `<tag>`, for example `v0.2.0`. The settings in this guide match the
   current code; an older release can need different ones.

4. Check the release's signature before you use it, as in [step 3 of the upgrade
   guide](upgrade.md#3-check-the-release-before-you-use-it). Download the release envelope in
   `/srv`, so that the checked map is at `/srv/envelope/release.json`: step 3 takes the images
   from it.

## 2. Write the production settings

1. Write `.env`:

   ```bash
   python3 scripts/make_env.py
   ```

   The script asks for:

   - the two names, for example `app.example.com` and `admin.example.com`;
   - the server's own address on your home network or VPN, for example `192.168.1.20`. For a
     rented server, give its VPN address (see step 4). The script refuses a public address;
   - who runs the server, which new accounts see as the data controller. You are the data
     controller of your own installation, so name yourself;
   - links to your own terms and privacy notice, if you have them. Without them the sign-up form
     links to no document;
   - your SMTP server, the address to send from, and the user name and password. Leave the SMTP
     server blank to run without email (see below).

   Your answers become these lines in `.env`, with your own names in place of `example.com`:

   ```ini
   # Use compose.selfhost.yml for every docker compose command in this directory
   COMPOSE_FILE=compose.selfhost.yml

   # The two names
   DM_APP_HOST=app.example.com
   DM_ADMIN_HOST=admin.example.com

   # Email
   DM_EMAIL_BACKEND=smtp
   DM_EMAIL_FROM=dossiermd@example.com
   DM_SMTP_HOST=smtp.example.com
   DM_SMTP_PORT=587
   DM_SMTP_USERNAME=<smtp user>
   DM_SMTP_PASSWORD=<smtp password>
   DM_SMTP_USE_TLS=true
   ```

   And the terms that new accounts accept:

   ```ini
   DM_ACCOUNT_POLICY_CONTROLLER=The Marshall family
   DM_ACCOUNT_TERMS_URL=https://example.com/terms
   DM_ACCOUNT_PRIVACY_URL=https://example.com/privacy
   ```

   The script writes `.env`, readable only by you, with those answers, production settings and
   fresh secrets: the master key, the sign-in secret, the database password, the key service's
   three tokens, the AI service's token, the parser runner's token and a new deployment epoch.
   It never prints a secret, never overwrites an existing `.env`, offers to send a test email,
   and ends by naming the next commands.

   `COMPOSE_FILE` makes every `docker compose` command in this directory use the production
   file. `compose.selfhost.yml` builds every address the API needs from the two names: the
   sign-in issuers and audiences, the browser origins, the passkey domain and the links in
   emails. It also fixes the production values, such as
   `DM_ENVIRONMENT=production`, `DM_SESSION_MODE=enforce`, `DM_TNO_MODE=enforce` and the
   proxy's client-address rules, so a development value left in `.env` cannot reach the API.

   Passkeys are bound to the web app's name, `DM_APP_HOST`. Choose it before anyone adds a
   passkey: if it changes later, every passkey stops working.

2. Without a terminal, for example in a provisioning script, give every answer as a flag. The
   script stops and names any that is missing:

   ```bash
   DM_SMTP_PASSWORD='<smtp password>' python3 scripts/make_env.py \
     --app-host app.example.com --admin-host admin.example.com \
     --private-address 192.168.1.20 --controller "The Marshall family" \
     --terms-url https://example.com/terms --privacy-url https://example.com/privacy \
     --smtp-host smtp.example.com --smtp-user <smtp user> --email-from dossiermd@example.com \
     --test-email you@example.com
   ```

   `--smtp-port` (default 587) and `--smtp-no-tls` change the connection. The password comes
   from `DM_SMTP_PASSWORD`, never from a flag, so it stays out of your shell history.
   `python3 scripts/make_env.py --help` lists every flag. [Configure your
   installation](configure.md#the-terms-new-accounts-accept) explains the terms' version
   settings.

3. With no SMTP account, leave the SMTP server blank, or pass `--no-email`. The script then
   writes:

   ```ini
   DM_EMAIL_BACKEND=console
   DM_EMAIL_VERIFICATION=false
   DM_SIGNUP_MODE=invite
   ```

   Only people you invite can then sign up, without an email code, and invitation and
   password-reset links appear only in the API log. Production refuses to start with email
   verification on and no SMTP, because nobody could receive their code. It also refuses
   verification off with open sign-up, because anyone who reaches the server could then sign up
   with any address, including yours, without proving it.

   :::warning[The API log then holds working links]
   Every email goes to the API log in full, with its invitation, sign-in and password-reset
   links. Anyone who can read the log can use them until they expire. Keep the log on the
   server, and do not ship it to a log service.
   :::

4. Check that the server is private. The script writes the address you gave into these lines:

   ```ini
   DM_EDGE_BIND=<private address>
   DM_EDGE_GLOBAL_OPTIONS=local_certs
   ```

   The first publishes the web app on that address only. The second makes Caddy sign the
   certificates itself, so the server needs no open port. The operator console stays on the server's
   own `127.0.0.1` ([Create an operator
   account](create-an-operator-account.md#open-the-console-on-a-server) shows how to reach it).

   On a rented server, use its VPN address, not the address the provider gave it. Many providers
   connect an address such as `172.31.5.10` to a public one, and the server is then on the internet.

   Without these lines, Docker publishes the web app on every network interface, which on a server
   with a public address is the internet. We strongly advise against that. The script leaves them out
   only when you run it with `--internet`. If you must do that, read
   [If you must put it on the internet](keep-your-installation-private.md#if-you-must-put-it-on-the-internet)
   first.

5. Check the configuration:

   ```bash
   docker compose config --quiet
   ```

   The command prints nothing when `.env` has everything Compose needs. Otherwise it names the
   missing value, for example `set DM_APP_HOST in .env`.

If you cannot run Python on the server, copy `.env.example` to `.env`, make it readable only by
you (`chmod 600 .env`), and set the lines shown in steps 1 and 4 yourself (with the three no-email
lines in place of the email block if you have no SMTP account). Then make each secret and
write it in. A secret, for `DM_JWT_SECRET`, the three `DM_KMS_*_TOKEN` values,
`DM_POSTGRES_PASSWORD`, `DM_AI_SERVICE_TOKEN` and `DM_PARSER_RUNNER_TOKEN`, each one different:

```bash
python3 -c "import secrets;print(secrets.token_urlsafe(48))"
```

The master key, `DM_MASTER_KEY`:

```bash
python3 -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"
```

The deployment epoch, `DM_AUTH_DEPLOYMENT_EPOCH`, a random UUID that you set once and never
change:

```bash
python3 -c "import uuid;print(uuid.uuid4())"
```

`DM_POSTGRES_PASSWORD` is the database password. Postgres reads it only when it first creates
the database, so set it before step 4; to change it later, change the password inside Postgres
with `ALTER USER` too.

:::danger[Keep a copy of the master key away from the server]
`DM_MASTER_KEY` wraps the authenticator-app secrets and connector credentials in the database,
and the key service derives every account's sign-in keys from it. If the server's disk is lost
and the key with it, nobody can sign in again, and only each family's encrypted backup and
recovery phrase can bring their data back. Store the key in a password manager or on paper, not
only in `.env`.
:::

## 3. Get the images

Each release publishes signed images of DossierMD at `ghcr.io/dossiermd`. Downloading them is
the quickest way to install, and the server builds nothing.

1. Add the release's images to `.env`, named by the digests in the map you checked in step 1:

   ```bash
   jq -r '.components | to_entries[] | "DM_IMAGE_\(.key | ascii_upcase | gsub("-"; "_"))=\(.value)"' /srv/envelope/release.json >> .env
   ```

   This writes one `DM_IMAGE_*` line per image, such as
   `DM_IMAGE_API=ghcr.io/dossiermd/dossiermd-api@sha256:…`. A digest names exactly the image the
   release signed; a version tag such as `0.2.0` could be moved. `DM_IMAGE_API` also runs the
   worker and the migration job.

2. Download them:

   ```bash
   docker compose pull
   ```

[Verify a release](../security/verify-a-release.md#4-check-an-image-you-pull) explains how to
check an image's own signature too.

To build the images yourself instead, leave the `DM_IMAGE_*` settings out of `.env` and build
every image from the release you checked out:

```bash
docker compose build
```

This takes several minutes and several gigabytes of memory, most of it for the image that builds
the web app and the console. Each service whose `DM_IMAGE_*` setting is empty is built from the
checkout.

## 4. Start DossierMD

1. Start every service:

   ```bash
   docker compose up -d --wait
   ```

   Compose starts the database, Redis and the key service, runs the database migrations once,
   then starts the API, the worker, the parser runner and the proxy. The command returns when
   every service is healthy.

2. Copy out Caddy's root certificate, and check the API through the proxy with it:

   ```bash
   docker compose cp edge:/data/caddy/pki/authorities/local/root.crt dossiermd-root.crt
   curl --cacert dossiermd-root.crt -fsS https://app.example.com/api/readyz
   ```

   You see `{"status":"ready","redis":"ok"}`. This answer means the API can reach the database and the key
   service. Install `dossiermd-root.crt` on each device that will use DossierMD, as [Keep your
   installation private](keep-your-installation-private.md#3-get-a-certificate-without-opening-a-port)
   describes. With a certificate from a public authority, one command does the check:

   ```bash
   curl -fsS https://app.example.com/api/readyz
   ```

3. Check the whole installation. The first command gives the check Caddy's root certificate:

   ```bash
   docker compose exec -T api sh -c 'cat > /tmp/dossiermd-root.crt' < dossiermd-root.crt
   docker compose exec api python -m app.cli doctor --ca-file /tmp/dossiermd-root.crt
   ```

   Each check prints `PASS`, or `FAIL` with what to fix. Add `--send-to you@example.com` to
   also send a test email. With a certificate from a public authority, the check needs no file:

   ```bash
   docker compose exec api python -m app.cli doctor
   ```

If the API does not become healthy, run `docker compose logs migrate api`. A refused setting is
listed under `Insecure production configuration:`. [Troubleshooting](troubleshooting.md) explains
each message.

The operator console has its own port, 7402, which only the server itself can open. Ports 80 and 443
never serve it. [Open the console on a
server](create-an-operator-account.md#open-the-console-on-a-server) shows how to reach it through an
SSH tunnel, and how to open it to your home network or VPN with `DM_ADMIN_BIND`.

## 5. Create the first accounts

1. Open `https://app.example.com/register` in a browser and create your own account. The phone
   apps cannot create accounts on a server in this mode yet.

   Before it sends your family's keys, the browser shows **Verify server security keys**. On
   the server, print the key to compare:

   ```bash
   docker compose exec api python -m app.cli server-fingerprint
   ```

   Select **Trust this server** only if the dialog shows the same line.

   If sign-up is already closed (`DM_SIGNUP_MODE=invite`, which the no-email setup sets), the
   page says so instead of showing the form. Print a one-time link that creates the first owner
   and open it:

   ```bash
   docker compose exec api python -m app.cli bootstrap-owner
   ```

   The link works once, for an hour, and never after an account owns a family.

2. Save the recovery phrase it shows you. Every family that signs up gets its own. The server
   keeps no key for your family, so if you forget your password and no other device of yours is
   signed in, this phrase is how you get back in.

3. [Create an operator account](create-an-operator-account.md) for the console at
   `https://admin.example.com:7402`. That guide starts with how to open it.

4. Close sign-up, so that only people you invite can create an account: add
   `DM_SIGNUP_MODE=invite` to `.env` and run `docker compose up -d --wait` again. Until then anyone who
   can reach the server can create a family on it. See [Configure your
   installation](configure.md#who-can-create-an-account).

## 6. Set up backups before you add real data

Follow [Back up and restore](back-up-and-restore.md). Make the first database dump before your
family starts to use the installation, and test that you can read it.

## Optional services

Each optional service starts when its name is in `COMPOSE_PROFILES` in `.env`, for example
`COMPOSE_PROFILES=ai,scan`.

- [Turn on the AI features](enable-ai-features.md) (profile `ai`).
- [Turn on malware scanning](enable-malware-scanning.md) (profile `scan`).
- [Accept forwarded email](enable-email-in.md).
- The 72-hour recovery service, which keeps an escrow copy of each family's standard keys and can
  release it to a person who lost their password, after emailing the owner and waiting 72 hours.
  It runs in profile `recovery` and stays off until `DM_RECOVERY_HSM_TOKEN`,
  `DM_RECOVERY_HSM_SEED` and real email are set. The proxy already passes
  `/recovery-hsm/public/` to it. The web app and the Android and iOS apps
  start and finish recoveries through it; each starts one from a password-reset link.
  On your own server the phone apps take the link pasted on their sign-in screen.
  See the [recovery service settings](../../reference/configuration.md#72-hour-recovery-service).

## Before real data goes in

- Work through [Check your installation before real data goes in](go-to-production-checklist.md).
- [Serve DossierMD over HTTPS](serve-over-https.md) explains what the proxy does, and what another proxy in front of it must do.
- [Size your server](size-your-server.md) and [Monitor your installation](monitor-your-install.md).
- [Connect the mobile apps to your server](connect-the-mobile-apps.md).

Nothing updates the server by itself. To keep it up to date, follow [Upgrade to a new
release](upgrade.md), which includes the check of a release's signature.
