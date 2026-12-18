---
title: "Install DossierMD on a server"
sidebar_label: "Install on a server"
sidebar_position: 1
description: "Run DossierMD for your family on a Linux server, behind HTTPS, with production settings."
---

# Install DossierMD on a server

This guide puts DossierMD on a Linux server that your family reaches over HTTPS. It assumes you
have done [Run DossierMD on your computer](../../tutorials/run-locally.md) once, so the services
and the operator commands are familiar.

:::warning[Decide who can reach the server first]
We recommend a private installation: one your family reaches on your home network or through a
private tunnel, with no port open to the internet. The steps below are written for a server on
the internet. [Keep your installation private](keep-your-installation-private.md) lists the
three things that change for a private one. Read it before you start.
:::

:::note[There is no production Compose file yet]
`docker-compose.yml` is written for development. It runs the web app and the operator console as
Vite development servers, publishes the API on port 7400, and sets no restart policy. This guide
adds a `docker-compose.override.yml` that serves built copies of both apps through Caddy, hides
the API behind it, and restarts services after a reboot.

The override and the Caddyfile below are examples built from what the code supports. Their syntax
has been checked with `docker compose config` and `caddy validate`, but the project does not test
them end to end and does not ship them. Check the result on your own server before you rely on it.
:::

To get the `.env`, the override and the Caddyfile for your own names and choices, use [Generate your configuration files](generate-configuration.mdx).

## What you will build

The server runs the same containers as your computer did, plus one reverse proxy. The proxy is
the only service that publishes a port.

```mermaid
flowchart LR
  Browser --> Edge["edge (Caddy, HTTPS)"]
  Edge --> Files["Built web app and console"]
  Edge --> API["api"]
  API --> DB[("db + redis")]
  API --> KMS["kms (master key)"]
  API --> AI["ai + ollama"]
  Worker["worker"] --> DB
  Worker --> KMS
```

The browser loads the web app from `https://app.example.com` and calls the API under
`https://app.example.com/api`. The operator console works the same way on
`https://admin.example.com`. Because each app and its API share an origin, the browser makes no
cross-origin calls. The database, Redis, the key service and the AI service sit on internal Docker
networks that only the API and the worker join.

## Before you start

You need:

- A Linux server with Docker Engine and Docker Compose 2.24 or later. The override uses the
  `!reset` tag, which older Compose versions do not understand.
- Two DNS names that point at the server, one for the web app and one for the operator console.
  This guide uses `app.example.com` and `admin.example.com`.
- For an installation on the internet only: ports 80 and 443 open to the internet, so Caddy can
  get certificates from Let's Encrypt. A private installation opens neither, and gets its
  certificates as [Keep your installation
  private](keep-your-installation-private.md#3-get-a-certificate-without-opening-a-port)
  describes.
- An SMTP account that can send mail from your domain. DossierMD sends sign-up codes, invitations
  and password resets. You can run without one, as described in step 2.

:::note[Document uploads need a parser runner that Compose does not start]
DossierMD reads uploaded files in a separate, isolated parser runner. The Compose file does not
start one. Without it, uploading documents, importing health-data files and GPS routes, filing
emailed attachments and voice logging answer "Document processing is unavailable. Please try
again." Meal photos are refused as unreadable. Everything else works.
:::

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

4. Check the release's signature before you build anything, as in [step 3 of the upgrade
   guide](upgrade.md#3-check-the-release-before-you-build-it).

## 2. Write the production settings

:::tip[Build this file in your browser]
The [Config lab](../../playground/config-lab.mdx) writes the whole `.env` from a few questions, with the secrets made in your browser, and checks it against the server's start-up rules. If you use it, go on from step 3.
:::

1. Copy the example settings file:

   ```bash
   cp .env.example .env
   chmod 600 .env
   ```

2. Generate six secrets. Run this command six times and keep each result:

   ```bash
   python3 -c "import secrets;print(secrets.token_urlsafe(48))"
   ```

   Use them for `DM_JWT_SECRET`, `DM_KMS_SERVICE_TOKEN`, `DM_KMS_WORKER_TOKEN`,
   `DM_KMS_PROBE_TOKEN`, `DM_POSTGRES_PASSWORD` and `DM_AI_SERVICE_TOKEN`. The six values must all
   be different.

3. Generate the master key:

   ```bash
   python3 -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"
   ```

4. Generate the deployment epoch, a random UUID that you set once and never change:

   ```bash
   python3 -c "import uuid;print(uuid.uuid4())"
   ```

5. In `.env`, set the following values. Each one replaces the line of the same name that is
   already in the file.

   ```ini
   DM_ENVIRONMENT=production
   DM_AUTO_CREATE_SCHEMA=false

   # Secrets
   DM_MASTER_KEY=<master key from step 3>
   DM_JWT_SECRET=<secret 1>
   DM_KMS_SERVICE_TOKEN=<secret 2>
   DM_KMS_WORKER_TOKEN=<secret 3>
   DM_KMS_PROBE_TOKEN=<secret 4>
   DM_POSTGRES_PASSWORD=<secret 5>
   DM_AI_SERVICE_TOKEN=<secret 6>

   # Key custody
   DM_TNO_MODE=enforce

   # Sessions and sign-in tokens
   DM_SESSION_MODE=enforce
   DM_BROWSER_COOKIE_MODE=secure
   DM_AUTH_DEPLOYMENT_EPOCH=<uuid from step 4>
   DM_AUTH_REGION=home
   DM_AUTH_USER_ISSUER=https://app.example.com
   DM_AUTH_ADMIN_ISSUER=https://admin.example.com
   DM_AUTH_USER_AUDIENCE=dossiermd:home:user
   DM_AUTH_ADMIN_AUDIENCE=dossiermd:home:admin

   # Public addresses
   DM_WEB_BASE_URL=https://app.example.com
   DM_BROWSER_USER_ORIGINS=["https://app.example.com"]
   DM_BROWSER_ADMIN_ORIGINS=["https://admin.example.com"]
   DM_ADMIN_CONSOLE_ORIGIN=https://admin.example.com
   DM_CORS_ORIGINS=["https://app.example.com","https://admin.example.com"]
   DM_WEBAUTHN_RP_ID=app.example.com
   DM_WEBAUTHN_ORIGINS=https://app.example.com

   # The reverse proxy
   DM_CLIENT_IP_MODE=caddy
   DM_TRUSTED_PROXY_PEERS=service:edge

   # Email
   DM_EMAIL_BACKEND=smtp
   DM_EMAIL_FROM=dossiermd@example.com
   DM_SMTP_HOST=smtp.example.com
   DM_SMTP_PORT=587
   DM_SMTP_USERNAME=<smtp user>
   DM_SMTP_PASSWORD=<smtp password>
   DM_SMTP_USE_TLS=true
   ```

   Replace `example.com` with your domain everywhere. `DM_AUTH_REGION` is a short name for this
   installation: lowercase letters, digits and hyphens, and not `development`.

   `DM_POSTGRES_PASSWORD` is the database password. Compose gives it to Postgres and builds the
   API's database address from it, and production refuses to start with the development
   default. Postgres reads it only when it first creates the database, so set it before step 7;
   to change it later, change the password inside Postgres with `ALTER USER` too.

   `DM_SESSION_MODE=enforce` is required for the web app and the console to sign anyone in, and
   production refuses to start without it.

   `DM_TNO_MODE=enforce` is already in `.env.example`, and production refuses to start without it.
   Every family created on this server then gets no key the server can open on its own; members'
   apps send the keys with their requests. See [`DM_TNO_MODE`](../../reference/configuration.md#key-management).

6. Add the terms that new accounts accept. You are the data controller of your own installation,
   so name yourself and link to your own documents:

   ```ini
   DM_ACCOUNT_POLICY_CONTROLLER=The Marshall family
   DM_ACCOUNT_TERMS_URL=https://example.com/terms
   DM_ACCOUNT_PRIVACY_URL=https://example.com/privacy
   ```

   By default the form names DossierMD and links to no document. [Configure your
   installation](configure.md#the-terms-new-accounts-accept) explains the version settings.

7. If you have no SMTP account, use these three lines instead of the SMTP block:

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

:::danger[Keep a copy of the master key away from the server]
`DM_MASTER_KEY` wraps the authenticator-app secrets and connector credentials in the database,
and the key service derives every account's sign-in keys from it. If the server's disk is lost
and the key with it, nobody can sign in again, and only each family's encrypted backup and
recovery phrase can bring their data back. Store the key in a password manager or on paper, not
only in `.env`.
:::

## 3. Build the web app and the console

The proxy serves built, static copies of both apps. Each build also writes the browser security
headers its pages need, such as the Content Security Policy, as a Caddy snippet in
`dist-policy/browser-policy.caddy`.

1. Build both apps in a Node container, so the server needs no Node installation:

   ```bash
   docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -e VITE_API_URL=/api \
     -v "$PWD":/repo -w /repo \
     node:20-alpine@sha256:fb4cd12c85ee03686f6af5362a0b0d56d50c58a04632e6c0fb8363f609372293 \
     sh -c "npm --prefix shared ci --ignore-scripts && npm --prefix web ci --ignore-scripts \
       && npm --prefix admin ci --ignore-scripts && npm run build:web && npm run build:admin"
   ```

   This takes several minutes and several gigabytes of memory. The image is the one
   `docker-compose.yml` uses, pinned by digest. `--ignore-scripts` stops dependency install
   scripts from running, as in the project's own release build. If the server has too little
   memory, build on another computer and copy the four output folders across.

2. Check that the output exists:

   ```bash
   ls web/dist/index.html web/dist-policy/browser-policy.caddy \
      admin/dist/index.html admin/dist-policy/browser-policy.caddy
   ```

   You see the four paths and no errors.

## 4. Write the Caddyfile

1. Create `/srv/dossiermd/Caddyfile`:

   ```text
   import /etc/caddy/policy/patient/browser-policy.caddy
   import /etc/caddy/policy/admin/browser-policy.caddy
   # A CDN or another proxy in front of this one: add its addresses as described in "A proxy in
   # front of the edge" in the HTTPS guide, or every visitor shares that proxy's address.

   app.example.com {
   	@refused path /api/admin /api/admin/* /api/v1/docs /api/v1/docs/* /api/v1/redoc /api/v1/redoc/* /api/v1/openapi.json /api/v1/openapi.json/* /api/docs /api/docs/* /api/redoc /api/redoc/* /api/openapi.json /api/openapi.json/* /api/api/v1 /api/api/v1/*
   	handle @refused {
   		respond 404
   	}
   	@oauth_discovery path /.well-known/oauth-authorization-server* /.well-known/oauth-protected-resource*
   	handle @oauth_discovery {
   		reverse_proxy api:8000
   	}
   	handle_path /recovery-hsm/public/* {
   		rewrite * /public{path}
   		reverse_proxy recovery-hsm:8003
   	}
   	handle_path /api/* {
   		@publicv1 path /v1 /v1/*
   		rewrite @publicv1 /api{path}
   		reverse_proxy api:8000
   	}
   	handle {
   		import patient_html_headers
   		root * /srv/web
   		try_files {path} /index.html
   		file_server
   	}
   	header Strict-Transport-Security "max-age=31536000"
   }

   admin.example.com {
   	@refused path /api/v1 /api/v1/* /api/docs /api/docs/* /api/redoc /api/redoc/* /api/openapi.json /api/openapi.json/* /api/api/v1 /api/api/v1/*
   	handle @refused {
   		respond 404
   	}
   	handle_path /api/* {
   		reverse_proxy api:8000
   	}
   	handle {
   		import admin_html_headers
   		root * /srv/admin
   		try_files {path} /index.html
   		file_server
   	}
   	header Strict-Transport-Security "max-age=31536000"
   }
   ```

   `handle_path` removes the `/api` prefix before it passes a request to the API, which is what
   the apps expect. The public API is the exception: the API serves it at `/api/v1`, so the
   `rewrite` line puts the prefix back for that path. The first block passes the sign-in
   discovery documents for AI assistants to the API. The `@refused` block at the top of each
   site refuses the paths that address should not pass on, such as the console's API on the web
   app's name. The `/recovery-hsm/public/*` block passes the optional recovery service's cancel
   and veto links to it, and no other path of that service. The `header` line tells browsers to
   use HTTPS only for these names. [Serve DossierMD over
   HTTPS](serve-over-https.md) explains each part.

2. Replace the two host names with yours.

The console only needs to be reachable by the people who run the installation. If you can,
limit `admin.example.com` to your own network or a VPN.

:::note[The client address]
In `caddy` mode the API trusts the `X-Forwarded-For` header only from the `edge` service, and
only when it holds exactly one address. Caddy replaces the header with the real client address
by default. If you use another proxy, configure it to replace the header, not to append to it.
:::

## 5. Write the Compose override

Docker Compose reads `docker-compose.override.yml` beside the main file automatically.

:::warning[The file below publishes the proxy on every network interface]
On a server with a public address, that is the internet. For a private installation, write the
two `edge` port lines as `"192.168.1.20:80:80"` and `"192.168.1.20:443:443"`, with the server's
private address in place of `192.168.1.20`, before you start anything. [Keep your installation
private](keep-your-installation-private.md#2-publish-the-proxy-on-the-private-address-only)
explains this.
:::

1. Create `/srv/dossiermd/docker-compose.override.yml`:

   ```yaml
   services:
     api:
       ports: !reset []
       restart: unless-stopped
     worker:
       restart: unless-stopped
     kms:
       restart: unless-stopped
     recovery-hsm:
       restart: unless-stopped
     db:
       restart: unless-stopped
     redis:
       restart: unless-stopped
     ollama:
       restart: unless-stopped
     ai:
       restart: unless-stopped
     web:
       profiles: ["dev"]
     admin:
       profiles: ["dev"]
     edge:
       image: caddy:2@sha256:4851e54a46b206517c574821bb5cc67f170d2156041e9fbc4c9193b45e84a75b
       restart: unless-stopped
       # No capability but binding ports 80 and 443; it writes only /data, /config and /tmp.
       read_only: true
       cap_drop: [ALL]
       cap_add: [NET_BIND_SERVICE]
       security_opt: ["no-new-privileges:true"]
       tmpfs:
         - /tmp:size=16m,noexec,nosuid,nodev
       # recovery_cancel_internal: the one way to the recovery service's public links.
       networks: [default, recovery_cancel_internal]
       ports:
         - "80:80"
         - "443:443"
       volumes:
         - ./Caddyfile:/etc/caddy/Caddyfile:ro
         - ./web/dist:/srv/web:ro
         - ./web/dist-policy:/etc/caddy/policy/patient:ro
         - ./admin/dist:/srv/admin:ro
         - ./admin/dist-policy:/etc/caddy/policy/admin:ro
         - caddy_data:/data
         - caddy_config:/config
       depends_on:
         - api

   volumes:
     caddy_data:
     caddy_config:
   ```

   `ports: !reset []` removes the API's published port, so only Caddy can reach it. Caddy joins
   `recovery_cancel_internal` beside `default` to reach the recovery service's public links. The two
   `edge` ports are published on every network interface of the server. For a private
   installation, [put the private address in front of
   them](keep-your-installation-private.md#2-publish-the-proxy-on-the-private-address-only). The `dev`
   profile keeps the two development servers from starting. The service must be called
   `edge`, because `DM_TRUSTED_PROXY_PEERS=service:edge` names it. The Caddy image is pinned by
   digest to the release that the project's own edge image is built from.

2. Check the combined configuration:

   ```bash
   docker compose config --quiet
   ```

   The command prints nothing when the files are valid.

## 6. Create the database

With `DM_AUTO_CREATE_SCHEMA=false`, the API does not change the database schema itself. You run
the migrations.

1. Build the images:

   ```bash
   docker compose build
   ```

2. Run the migrations:

   ```bash
   docker compose run --rm api python -m app.cli migrate
   ```

   This starts the database, Redis and the key service, then applies every migration. The
   command ends without an error when the schema is current.

## 7. Start DossierMD

1. Start every service:

   ```bash
   docker compose up -d
   ```

2. Check the services:

   ```bash
   docker compose ps
   ```

   Wait until `api` and `kms` show `(healthy)`. The `edge` and `worker` rows show `Up`.

3. Check the API through the proxy:

   ```bash
   curl -fsS https://app.example.com/api/readyz
   ```

   You see `{"status":"ready"}`. This answer means the API can reach the database and the key
   service. With Caddy's own certificate authority, `curl` needs the root certificate: see [Keep
   your installation
   private](keep-your-installation-private.md#3-get-a-certificate-without-opening-a-port).

4. Check the whole installation:

   ```bash
   docker compose exec api python -m app.cli doctor
   ```

   Each check prints `PASS`, or `FAIL` with what to fix. Add `--send-to you@example.com` to
   also send a test email. With Caddy's own certificate authority, copy its root certificate
   into the container and pass it with `--ca-file`.

If the API does not become healthy, run `docker compose logs api`. A refused setting is listed
under `Insecure production configuration:`. [Troubleshooting](troubleshooting.md) explains each
message.

## 8. Create the first accounts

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
   `https://admin.example.com`.

4. Close sign-up, so that only people you invite can create an account: add
   `DM_SIGNUP_MODE=invite` to `.env` and run `docker compose up -d` again. Until then anyone who
   can reach the server can create a family on it. See [Configure your
   installation](configure.md#who-can-create-an-account).

## 9. Set up backups before you add real data

Follow [Back up and restore](back-up-and-restore.md). Make the first database dump before your
family starts to use the installation, and test that you can read it.

## Optional services

- [Turn on the AI features](enable-ai-features.md). The AI service runs by default, but it has
  no chat model until you download one.
- [Turn on malware scanning](enable-malware-scanning.md).
- [Accept forwarded email](enable-email-in.md).
- The 72-hour recovery service, which keeps an escrow copy of each family's standard keys and can
  release it to a person who lost their password, after emailing the owner and waiting 72 hours.
  It stays off until `DM_RECOVERY_HSM_TOKEN`, `DM_RECOVERY_HSM_SEED` and real email are set, and
  your proxy must pass `/recovery-hsm/public/` to it. The web app and the Android and iOS apps
  start and finish recoveries through it; the phone apps start one from a pasted reset link.
  See the [recovery service settings](../../reference/configuration.md#72-hour-recovery-service).

## Before real data goes in

- Work through [Check your installation before real data goes in](go-to-production-checklist.md).
- [Serve DossierMD over HTTPS](serve-over-https.md) explains what the proxy must do, if you use a different one.
- [Size your server](size-your-server.md) and [Monitor your installation](monitor-your-install.md).
- [Connect the mobile apps to your server](connect-the-mobile-apps.md).

Nothing updates the server by itself. To keep it up to date, follow [Upgrade to a new
release](upgrade.md), which includes the check of a release's signature.
