---
title: "Check your installation before real data goes in"
sidebar_label: "Go-to-production checklist"
sidebar_position: 1.5
description: "The checks to make on a self-hosted DossierMD before your family enters real health records, each linked to the guide that explains it."
---

# Check your installation before real data goes in

Work through this list once your server runs and before anyone enters real health records. Each
item is a check, with a link to the guide that sets it up. If you followed [Install DossierMD on a
server](install-on-a-server.md), most items are already done; this list confirms them.

## It is not on the internet

- [ ] Only your home network or your VPN can reach the server. You did [the check from
      outside](keep-your-installation-private.md#check-it-from-outside), with a phone on mobile
      data. We strongly advise you never to put DossierMD on the public internet.

## The API runs in production mode

- [ ] `.env` sets `DM_ENVIRONMENT=production`.
- [ ] `docker compose ps` shows `api` and `kms` as `(healthy)`.

In production, the API and the worker check their configuration when they start and refuse to run
if any check fails. They list every problem at once, under `Insecure production configuration:`.
A healthy `api` therefore means the checks passed. The checks are in
[`validate_for_production`](gh:app/config.py#validate_for_production). Among other things, they refuse:

- a missing or weak `DM_JWT_SECRET`, or development key-service tokens
- the development database password (set `DM_POSTGRES_PASSWORD`)
- `DM_SESSION_MODE` set to anything but `enforce`
- `DM_TNO_MODE` set to anything but `enforce`, and `DM_KMS_BACKEND=local` unless
  `DM_ALLOW_LOCAL_KMS_IN_PROD=true`
- a `DM_RECOVERY_HSM_TOKEN` shorter than 32 characters, or the published development token
- `DM_MASTER_KEY` in the API's environment when the key service holds the key
- `DM_AUTO_CREATE_SCHEMA=true` or `DM_SQL_ECHO=true`
- a missing `DM_WEB_BASE_URL`
- browser origins, sign-in issuers and audiences that are not set explicitly, or not HTTPS
- `localhost` in `DM_WEBAUTHN_RP_ID` or `DM_WEBAUTHN_ORIGINS`
- no explicit `DM_CLIENT_IP_MODE` and no explicit `DM_EMAIL_BACKEND`
- email verification switched on with no SMTP server to send the codes

[Troubleshooting](troubleshooting.md#insecure-production-configuration) explains each message and
its fix. [Configure your installation](configure.md#production-or-development) describes the
setting.

## Families get no standing key on the server

- [ ] `.env` sets `DM_TNO_MODE=enforce`, and `api`, `worker` and `kms` all see that value.
- [ ] `DM_KMS_WORKER_TOKEN` is set, so background jobs can receive the keys a request hands them.
- [ ] You decided whether to run the 72-hour recovery service. It stays off until
      `DM_RECOVERY_HSM_TOKEN`, `DM_RECOVERY_HSM_SEED` and real email are all set; if you turn it
      on, keep a copy of the seed offline and route `/recovery-hsm/public/` through your proxy.

Under `enforce`, every family created is in the zero-standing-key custody mode: the server stores
no key that opens it, and a family created earlier under `compat` cannot be opened. The settings
are in the [configuration reference](../../reference/configuration.md#key-management) and the
[recovery service sections](../../reference/configuration.md#72-hour-recovery-service); what the
mode protects, and what it does not, is in [the encryption
model](../../explanation/security/encryption-model.md#zero-standing-key-families).

## Secrets are real and kept safe

- [ ] `DM_JWT_SECRET`, `DM_KMS_SERVICE_TOKEN`, `DM_KMS_WORKER_TOKEN` and `DM_KMS_PROBE_TOKEN` are
      four different random values.
- [ ] `.env` is readable only by you (`chmod 600 .env`).
- [ ] A copy of `DM_MASTER_KEY` is stored away from the server, for example in a password manager.

See [Configure your installation](configure.md#secrets).

:::danger[The master key cannot be replaced]
Every database dump is unreadable without the `DM_MASTER_KEY` that was set when it was taken. The
key service also derives the sign-in keys of every account from it, so with a different key nobody
can sign in. If the server's disk is lost with the only copy of the key, only each family's
encrypted backup and recovery phrase can bring their data back. Do not rotate it while any family
is in the zero-standing-key mode (see [Rotate the master key](rotate-the-master-key.md)).
:::

## The master key lives only in the key service

- [ ] `docker compose logs kms` shows no start-up error.
- [ ] `curl -fsS https://app.example.com/api/readyz` answers `{"status":"ready","redis":"ok"}`.

The ready answer proves that the API reached the key service and that the key service accepted
the API's readiness token. [Keep the master key in the KMS sidecar](run-the-kms-sidecar.md) explains
the setup and how to check that the API does not hold the key.

## Only the people you chose can reach it

- [ ] You decided who can reach the installation: your home network, a private tunnel, or the
      internet.
- [ ] For a private installation: from a phone on mobile data, with the tunnel off, neither the
      web app's name nor the server's public address opens.
- [ ] In `docker compose ps`, only `edge` shows an entry with `->` in the `PORTS` column.

See [Keep your installation private](keep-your-installation-private.md).

## Everything reaches the server over HTTPS

- [ ] The web app opens at `https://` with a certificate the browser accepts, and so does the
      operator console. With Caddy's own certificate authority, that means each device trusts its
      root certificate, and `curl` checks in this list need `--cacert`.
- [ ] Only the reverse proxy publishes ports. `docker compose ps` shows no published port on `api`.
- [ ] `DM_CLIENT_IP_MODE` matches how requests reach the API.

See [Serve DossierMD over HTTPS](serve-over-https.md).

## Email works, or is switched off on purpose

- [ ] You registered a test account and the six-digit code arrived by email.

If you have no SMTP account, `DM_EMAIL_BACKEND=console` with `DM_EMAIL_VERIFICATION=false` and
`DM_SIGNUP_MODE=invite` is a deliberate choice: only invited people can sign up, and invitations
and password-reset links appear only in the API log. See
[Configure your installation](configure.md#email).

## New accounts accept your terms

- [ ] `DM_ACCOUNT_POLICY_CONTROLLER`, `DM_ACCOUNT_TERMS_URL` and `DM_ACCOUNT_PRIVACY_URL` name you
      and your own documents.

By default the form names DossierMD and links to no document. See [Configure your
installation](configure.md#the-terms-new-accounts-accept).

## Only the people you invite can sign up

- [ ] Your own accounts exist and `DM_SIGNUP_MODE=invite` is set, so nobody else can create a
      family on your server. See [Configure your installation](configure.md#who-can-create-an-account).

## Your recovery phrase is saved

- [ ] You wrote down the 24-word recovery phrase shown when you registered, and stored it away from
      the server.
- [ ] Each family that signs up knows to do the same.

The phrase is shown once. It opens the family's encrypted backups, independently of the master
key. Under `DM_TNO_MODE=enforce` it is also how a person who is the only holder of the family's
keys gets back in after forgetting their password. The 72-hour recovery service covers that case
too, in the web app only, on the browser that started the recovery. [Authentication, sessions and account
recovery](../../explanation/security/authentication-and-sessions.md#account-recovery) explains what
else it does.

## An operator account exists

- [ ] You can sign in to the operator console with your operator password and passkey.
- [ ] The console's port, 7402, is open only to the server itself or to a network you trust. In
      `docker compose ps`, its entry starts with `127.0.0.1` or with a private address, never with
      `0.0.0.0`, and `docker version` shows Docker Engine 28.3.3 or later.

See [Create an operator account](create-an-operator-account.md).

## Backups run, and you have restored one

- [ ] A database dump runs every night and is copied off the server.
- [ ] Old dumps are deleted on a schedule.
- [ ] You loaded one dump into a test installation and opened a record.

A backup you have never restored is not yet a backup. [Back up and restore](back-up-and-restore.md)
sets up the dumps. [Make your first backup and restore
it](../../tutorials/first-backup-and-restore.md) is a safe way to practise.

## Someone watches it

- [ ] An external check alerts you when `/api/readyz` stops answering `ready`.
- [ ] You know how to read each service's log.

See [Monitor your installation](monitor-your-install.md).

## You know how to update

- [ ] You know which release tag you run (`git describe --tags`).
- [ ] You have read [Upgrade to a new release](upgrade.md), including the database dump it takes
      first and the check of the release's signature.
- [ ] You know where new releases are announced: the [release notes](/release-notes). Nothing
      updates the installation by itself.

## Optional features are on or off on purpose

- [ ] The AI features: on, with a downloaded model, or off to save memory. See [Turn on the AI
      features](enable-ai-features.md).
- [ ] Malware scanning: on or off. See [Turn on malware scanning](enable-malware-scanning.md).
- [ ] `DM_EXTENSIONS` is empty. Extensions are for the project's own hosted service.

- [ ] `docker compose ps parser-runner` shows it healthy, so documents, health-data files,
  emailed attachments and voice logs can be read.
