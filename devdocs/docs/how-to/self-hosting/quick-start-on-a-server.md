---
title: "Quick start on a server"
sidebar_label: "Quick start on a server"
sidebar_position: 0.9
description: "Run DossierMD on one Linux server in four containers: the app, its document reader, Postgres and Redis."
---

# Quick start on a server

This guide runs DossierMD on one Linux server in four containers: `server` (the web app, the
operator console, the API, the background worker and the key service), `parser-runner` (checks and reads uploaded
files), `db` (Postgres) and `redis`. It uses
[`compose.quickstart.yml`](gh:compose.quickstart.yml). The four use about 1.3 GB of memory, and
more while a file is being read.

[Install DossierMD on a server](install-on-a-server.md) is the full setup, one container per
part. Use it instead if you want AI features, malware scanning or the 72-hour recovery service,
or if you want the key service in a container of its own. Both setups read the same `.env`, so
you can move from this one to the full setup later by changing one line.

:::danger[Never put DossierMD on the public internet]
We strongly advise you to keep it on your home network, and to use a VPN such as Tailscale or
WireGuard when you are away. It holds your family's health records, and on the internet anyone can
try its sign-in page and use any fault found in it. [Keep your installation
private](keep-your-installation-private.md) explains how, and what works differently.
:::

## Before you start

You need the same things as the full install: a Linux server with Docker Engine 28.3.3 or later
and Docker Compose 2.24 or later, two DNS names for the server (this guide uses `app.example.com` and
`admin.example.com`), a fixed private address for the server, and an SMTP account if you want email. [Install DossierMD on a
server](install-on-a-server.md#before-you-start) explains each.

## 1. Get the code and write `.env`

```bash
git clone https://github.com/Dossiermd/dossiermd-core.git /srv/dossiermd
cd /srv/dossiermd
git checkout <tag>
python3 scripts/make_env.py --quick-start
```

Use the newest release tag (`git tag --sort=-v:refname` lists them) in place of `<tag>`, and
check its signature as in [step 3 of the upgrade
guide](upgrade.md#3-check-the-release-before-you-use-it).

The script asks for your two names, the server's own address on your home network or VPN, who runs the server, your terms links and your SMTP
server, then writes `.env` with fresh secrets, readable only by you. `--quick-start` adds
`COMPOSE_FILE=compose.quickstart.yml`, so every `docker compose` command in this directory uses
the quick start. [Step 2 of the full install](install-on-a-server.md#2-write-the-production-settings)
describes every answer and line.

:::danger[Keep a copy of the master key away from the server]
`DM_MASTER_KEY` in `.env` wraps the keys every account signs in with. Store a copy in a
password manager or on paper, not only on the server.
:::

## 2. Start DossierMD

To use the release's published images, set both in `.env`, for example
`DM_IMAGE_SERVER=ghcr.io/dossiermd/dossiermd-server:0.2.0` and
`DM_IMAGE_PARSER_SIDECAR=ghcr.io/dossiermd/dossiermd-parser-sidecar:0.2.0`, and run
`docker compose pull`. To
build them from the checkout instead, run `docker compose build`.

```bash
docker compose up -d --wait
docker compose exec server dossiermd-server bootstrap-owner
```

The first command starts the four containers and waits until the server answers; the database
migrations run inside it before the API starts. The second makes you the owner of the
installation, as [step 5 of the full
install](install-on-a-server.md#5-create-the-first-accounts) describes.

Copy out Caddy's root certificate, and [install it on each device that will use
DossierMD](keep-your-installation-private.md#3-get-a-certificate-without-opening-a-port):

```bash
docker compose cp server:/data/caddy/pki/authorities/local/root.crt dossiermd-root.crt
```

Open `https://app.example.com` and sign up.

The operator console, where you run the installation, is at `https://admin.example.com:7402`. [Create an operator account](create-an-operator-account.md)
shows how to reach it and how to add the first operator.

## Uploaded files

Every uploaded file (a lab report, a letter, a health-data export) is checked and read in the
`parser-runner` container of [ADR-0068](/adr/0068-single-machine-parser-sidecar), which has no
network at all. It reads up to two files at a time and may use up to 5 GB of memory while it does.

## What runs inside `server`

One small supervisor starts each part as its own user, and stops the container if any part
stops, so Docker restarts it:

| Part | User | Gets from `.env` |
| --- | --- | --- |
| Key service | `kms` | The master key and the key service's tokens, nothing else |
| Migrations, API, worker | `appuser` | Everything but the master key; each its own key-service token |
| Caddy (HTTPS on 80 and 443, and on 7402 for the operator console) | `edge` | The two site names |

The container may only switch users: it has no other capability, and its file system is
read-only. [ADR-0071](/adr/0071-three-container-quick-start) explains the trade against the full
setup, where the key service is a container of its own.

## Operator commands, backups and upgrades

The other guides are written for the full setup, with separate `api`, `worker` and `kms`
containers. On the quick start:

- **Operator commands.** Where a guide runs `docker compose exec worker python -m app.cli …` or
  `docker compose run --rm worker python -m app.cli …`, run
  `docker compose exec server dossiermd-server …` instead, for example
  `docker compose exec server dossiermd-server backup --family <family-id> --out /tmp/family-backup.zip`.
  It runs the command as the API's user, with the API's settings, so it can reach the key
  service. For any other program, put `exec` first, for example
  `docker compose exec server dossiermd-server exec ls -l /tmp`. Don't run plain `docker compose exec server python …`: that runs as root, beside the
  master key.
- **Checking the installation.** `doctor` needs Caddy's root certificate, which you copied out in
  step 2. Without it, the HTTPS checks fail:

  ```bash
  docker compose exec -T server dossiermd-server exec sh -c 'cat > /tmp/dossiermd-root.crt' < dossiermd-root.crt
  docker compose exec server dossiermd-server doctor --ca-file /tmp/dossiermd-root.crt
  ```

- **Copying files in and out.** Use the server's `/tmp`, for example
  `docker compose exec -T server dossiermd-server exec cat /tmp/family-backup.zip > family-backup.zip`.
  Plain `cat` cannot read the file, because it belongs to the API's user.
- **Database backups.** The `db` container is the same as in the full setup, so
  [Back up and restore](back-up-and-restore.md) applies as written for `pg_dump`.
- **Health and logs.** `docker compose ps` shows one health state for `server`. It reads
  `(healthy)` while the API answers `/readyz` and the worker keeps writing its key to Redis
  ([Monitor your installation](monitor-your-install.md#the-worker)), and `(health: starting)` for
  up to 10 minutes after a start. If any part stops, the server stops and restarts. Every
  container's log is rotated, as in the full setup.
- **Upgrades.** The migrations run every time the server starts. [Check out the new
  release](upgrade.md) first, because the image and the Compose file belong together. Then get the
  new images (`docker compose pull` or `docker compose build`) and run `docker compose up -d --wait`.
- **Restoring a family from an encrypted backup.** Follow
  [Restore a family from an encrypted backup](back-up-and-restore.md#restore-a-family-from-an-encrypted-backup)
  with two changes. Start the restore runner first with
  `docker compose --profile restore up -d restore-runner`, and in step 3 run
  `docker compose exec server dossiermd-server restore --in /restore/family-backup.zip`. The
  runner checks one backup and then stops, so start it again before the next restore.
- **Restoring a database dump and rotating the master key.** These guides stop the API and run
  commands beside a separate key service, which the quick start can't do. Switch to the full
  setup for them (below). Both setups use the same `.env` and database, so you can switch back
  afterwards.

## Move to the full setup

Stop the quick start, change `COMPOSE_FILE` in `.env` to `compose.selfhost.yml`, get the full
setup's images (`docker compose pull` with its `DM_IMAGE_*` settings, or `docker compose build`),
and start again:

```bash
docker compose down
sed -i 's/^COMPOSE_FILE=.*/COMPOSE_FILE=compose.selfhost.yml/' .env
docker compose build
docker compose up -d --wait
```

The database and its volume are the same in both files, so your data stays. Caddy's
certificates are kept in differently named volumes, so the full setup gets new ones on its first
start. With `DM_EDGE_GLOBAL_OPTIONS=local_certs` it also makes a new root certificate. No device can
open DossierMD until you copy that root out, with `edge` in place of `server` in the command of step 2,
and install it there. Then remove the old one.
