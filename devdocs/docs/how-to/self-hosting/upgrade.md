---
title: "Upgrade to a new release"
sidebar_label: "Upgrade"
sidebar_position: 3
description: "Move a Docker Compose installation to a newer release: back up, update the code, check the release's signature, update the images, migrate and check."
---

# Upgrade to a new release

This guide moves a Docker Compose installation to a newer version of DossierMD. It works for the
production setup in [Install DossierMD on a server](install-on-a-server.md) and for a development
stack.

An upgrade changes the code and, almost always, the database schema. Schema changes are Alembic
migrations in [`migrations/versions/`](gh:migrations/versions/). Do not count on undoing a
migration: the supported way back from a failed upgrade is the database dump you take in step 1.

:::note[Databases from before the core baseline]
The migrations were squashed into one core baseline, `0001_core_baseline`. A database built
before it stops at start-up with "Can't locate revision". There is no upgrade path from such a
database: create a new one and run `python -m app.cli migrate`.
:::

## 1. Back up

:::warning[Take a dump before every upgrade]
A migration can change or move data. If an upgrade goes wrong, the dump is the only way back to
the previous release.
:::

1. Dump the whole database:

   ```bash
   docker compose exec -T db pg_dump -U dossiermd -Fc dossiermd > dossiermd-before-upgrade.dump
   ```

2. Check that the dump is not empty:

   ```bash
   ls -lh dossiermd-before-upgrade.dump
   ```

3. Write down which release you are on now, and keep a copy of `.env`, which names its images:

   ```bash
   git describe --tags
   cp .env .env.before-upgrade
   ```

The dump is usable only with the master key that was set when you took it. [Back up and restore](back-up-and-restore.md) explains what else to keep, and what to
change first if you turned on security operations.

## 2. Get the new code

1. Fetch the new releases:

   ```bash
   git fetch --tags
   ```

2. Read the [release notes](../../release-notes/index.md) for every release between yours and the
   new one, oldest first. Look for settings you must add or change, and for commands you must run
   after the migrations.

3. Check out the new release:

   ```bash
   git checkout v0.2.1
   ```

   Use the tag you chose in place of `v0.2.1`.

4. Compare your `.env` with the new `.env.example`:

   ```bash
   git diff <your-old-tag> HEAD -- .env.example
   ```

   Add any new required setting to your `.env`.

## 3. Check the release before you use it

The project's release workflow signs a map of each release: the tag and the commit it names. The
check below confirms that the code you checked out is that commit. It needs
[cosign](https://docs.sigstore.dev/cosign/system_config/installation/) 3 or later, `jq` and
`unzip`, and it can run on any computer that has a clone of the repository.

1. Do steps 1 to 3 of [Verify a release](../security/verify-a-release.md).

   You see `Verified OK`, and the tag names the commit in the map.

2. On the server, print the commit you checked out:

   ```bash
   git rev-parse HEAD
   ```

   It must equal the `source_sha` that the verified map names. If it does not, or if the
   signature check fails, stop. Do not use the release.

## 4. Update the images

1. If you use the published images, replace their lines in `.env` with the new release's, named
   by the digests in the map you checked in step 3 (the very `release.json` you verified, at `/srv/envelope/release.json` on the server), and
   download them:

   ```bash
   sed -i '/^DM_IMAGE_/d' .env
   jq -r '.components | to_entries[] | "DM_IMAGE_\(.key | ascii_upcase | gsub("-"; "_"))=\(.value)"' /srv/envelope/release.json >> .env
   docker compose pull
   ```

2. If you build the images yourself, build the new ones instead:

   ```bash
   DOSSIERMD_BUILD=$(git rev-parse HEAD) docker compose build
   ```

   `DOSSIERMD_BUILD` writes the commit into the API image, so that you can check in step 6 which
   build runs. This rebuilds the `edge` image too, with the new web app and console: the old copies do not
   match the new API. It does not rebuild the restore runner, which
   [a restore](back-up-and-restore.md#restore-a-family-from-an-encrypted-backup) needs from the
   same release. If you have built one before, rebuild it too:

   ```bash
   docker compose --profile restore build restore-runner
   ```

The images that `docker-compose.yml` names by digest, such as PostgreSQL and Redis, change only
when the file changes. Compose pulls a new one when it needs it.

## 5. Migrate the database

Which step you take depends on `DM_AUTO_CREATE_SCHEMA`.

- **On a server installed with `compose.selfhost.yml`**, stop the API and the worker, so the
  old release does not run against the new schema, then run the `migrate` service:

  ```bash
  docker compose stop api worker
  docker compose run --rm migrate
  ```

  The command ends without an error when the schema is current. Then run any command that the
  [release notes](../../release-notes/index.md) list for after the migrations. Step 6 runs
  `migrate` again; it finds nothing left to do.

- **With another Compose file and `DM_AUTO_CREATE_SCHEMA=false`**, do the same with the API
  image:

  ```bash
  docker compose stop api worker
  docker compose run --rm api python -m app.cli migrate
  ```

- **If it is `true`** (the development default), skip this step. The API runs the migrations when
  it starts. It holds a PostgreSQL advisory lock while it does, so several API processes never
  migrate at once ([`app/main.py`](gh:app/main.py#_apply_migrations)).

## 6. Start the new release

1. Start everything:

   ```bash
   docker compose up -d --wait
   ```

2. Check the services:

   ```bash
   docker compose ps
   ```

   Wait until `api` shows `(healthy)`. The health check passes only once the API is serving and
   can reach the database and the key service, so a long migration keeps it unhealthy for a
   while.

3. If `worker` shows `Exited`, read its log with `docker compose logs worker`, then start it
   again with `docker compose up -d worker`.

4. Check that the new build is the one that runs:

   ```bash
   docker compose logs api worker | grep "starting process="
   git rev-parse HEAD
   ```

   The last line of each service names the build and the newest database migration that its image
   holds. `build` must equal the commit that `git rev-parse HEAD` prints. If it is an older commit,
   the containers still run the old images: go back to step 4. `unknown` means that the image was
   built without `DOSSIERMD_BUILD`. The API also reports `build` at `/api/readyz`, such as
   `https://app.example.com/api/readyz`.

5. Sign in to the web app and open a record. Seeing your data confirms that the API can decrypt
   it.

## If the upgrade fails

1. Read the log of the service that failed:

   ```bash
   docker compose logs api
   ```

2. If the problem is a setting, fix `.env` and run `docker compose up -d` again.
   [Troubleshooting](troubleshooting.md) explains the common messages.

3. If you must go back to the previous release, check out its tag, put back the `.env` you
   copied in step 1 (`cp .env.before-upgrade .env`), so the previous images run, and restore the
   dump you took in step 1, following [Restore a whole installation from a database
   dump](back-up-and-restore.md#restore-a-whole-installation-from-a-database-dump). Do not run an
   older release against a database that a newer release has migrated.
