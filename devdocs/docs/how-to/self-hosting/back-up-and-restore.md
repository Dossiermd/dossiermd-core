---
title: "Back up and restore"
sidebar_label: "Back up and restore"
sidebar_position: 4
description: "What to back up on a self-hosted DossierMD, how to make each kind of backup, and how to restore from it."
---

# Back up and restore

This guide sets up backups for a Docker Compose installation and explains how to restore from
each kind. If you have not done it yet, [Make your first backup and restore
it](../../tutorials/first-backup-and-restore.md) is a safe way to practise on test data.

## What to keep

A complete set of backups has five parts. Each protects against something different.

| Part | What it holds | What you need to use it |
| --- | --- | --- |
| Database dump | Every family, login and setting on the installation | The master key that was set when you took the dump. For a zero-standing-key family, also a member who can still sign in, or the family's recovery phrase |
| `DM_MASTER_KEY` and the rest of `.env` | The master key and your settings. The sign-in keys of every account derive from the master key, and it wraps each legacy family's data key | Nothing; keep it apart from the dumps |
| Encrypted family backup | One family's data, medical content as ciphertext and operational fields in plain text, with its data keys wrapped by the family's recovery phrase | That family's recovery phrase |
| Portable archive | One family's data in readable form, with an offline viewer | Nothing; anyone with the file can read it |
| Blob directory | File contents, only if `DM_BLOB_BACKEND=fs` | The same as the database |

:::danger[Losing the master key and a family's recovery phrase loses that family's data]
A restored dump works only with the master key that was set when it was taken: without it
nobody can sign in, and a legacy family's data cannot be decrypted. A family's
encrypted backup can only be opened with that family's recovery phrase. If both are gone, nobody
can read that family's records, including you. Keep the master key somewhere separate from the
server and the dumps, such as a password manager or a printed copy in a safe place.

The master key does not open a
[zero-standing-key family](../../explanation/security/encryption-model.md#zero-standing-key-families),
the kind every installation with `DM_TNO_MODE=enforce` creates. Its keys are with its members'
devices and its recovery phrase, so each family must keep its own phrase. You cannot do that for
them.
:::

A database dump is not fully encrypted. Medical content is ciphertext, but operational fields,
such as family and login names, dates and record types, are plain text, and so are email
addresses and sign-in records. Store dumps as carefully as the server itself.

## Make a database dump

The dump is your main disaster-recovery copy. It covers the whole installation, including
logins, which no per-family backup does.

1. Make a directory for dumps that only you can read:

   ```bash
   sudo install -d -m 700 -o "$USER" /var/backups/dossiermd
   ```

2. Dump the database:

   ```bash
   docker compose exec -T db pg_dump -U dossiermd -Fc dossiermd \
     > /var/backups/dossiermd/dossiermd-$(date +%F).dump
   ```

   The API can keep running. `pg_dump` reads one consistent snapshot.

3. Check that the dump lists its contents without errors:

   ```bash
   docker compose exec -T db pg_restore --list < /var/backups/dossiermd/dossiermd-$(date +%F).dump | head
   ```

   You see the first lines of a table of contents.

4. Copy the dump to a second place, such as another machine or an encrypted off-site store.

5. Schedule steps 2, 3 and 4 to run every night. For example, with `crontab -e`:

   ```text
   15 3 * * * cd /srv/dossiermd && f=/var/backups/dossiermd/dossiermd-$(date +\%F).dump && docker compose exec -T db pg_dump -U dossiermd -Fc dossiermd > "$f" && docker compose exec -T db pg_restore --list < "$f" > /dev/null && date -u +\%FT\%TZ > /var/backups/dossiermd/last-good
   45 3 * * * find /var/backups/dossiermd -name 'dossiermd-*.dump' -mtime +35 -delete
   ```

   The first line writes the time to `last-good` only when the dump succeeded and reads back, so
   `cat /var/backups/dossiermd/last-good` shows the last good backup.
   [Monitor your installation](monitor-your-install.md#backups) shows how to be alerted when it
   stops changing. The second line deletes dumps older than 35 days.

Delete old dumps on a schedule. When someone deletes a person or closes their account, their data
stays in every older dump until that dump is deleted.

If you set `DM_BLOB_BACKEND=fs`, back up `DM_BLOB_FS_ROOT` on the same schedule, except its
`erasure-ledger/` folder.

:::note[With security operations on]
If you set `DM_SECOPS_ENABLED=true`, the database watches for bulk reads, and a plain nightly
`pg_dump` raises alerts. Before you schedule dumps, give them a dedicated database role and a time
window with `DM_SECOPS_BACKUP_ROLE` and `DM_SECOPS_BACKUP_WINDOW`, and follow the dump options
that `.env.example` gives beside those settings. Security operations are off by default.
:::

## Make an encrypted family backup

An encrypted backup holds one family. It is useful to give a family its own copy, or to restore one
family without touching the others.

1. Find the family's id:

   ```bash
   docker compose exec db psql -U dossiermd -d dossiermd -c "SELECT id, name FROM families;"
   ```

2. Make the backup in the worker container:

   ```bash
   docker compose exec worker python -m app.cli backup --family <family-id> --out /tmp/family-backup.zip
   ```

   You see `wrote /tmp/family-backup.zip (… bytes)`. The command copies the ciphertext as it is
   stored and never decrypts anything.

3. Copy the file out and delete it from the container:

   ```bash
   docker compose exec -T worker cat /tmp/family-backup.zip > family-backup.zip
   docker compose exec worker rm /tmp/family-backup.zip
   ```

Owners and admins of a family can also download the same file themselves, from **Your data →
Download encrypted backup** in the web app. The app asks them to confirm their identity first.

The backup holds the family's people, records, documents and almost every other kind of health
data. It does not hold logins, sessions, share links, notifications or the audit log, and it
leaves out the credentials of connected devices and services. [Backup, archive and export
formats](../../reference/file-formats.md) lists the contents.

## The erasure ledger

When someone deletes a person or closes an account, DossierMD writes a small record of that
erasure outside the database: in the `erasure-ledger` Docker volume, or under the blob store's
`erasure-ledger/` prefix with `fs` or `s3` storage. It holds ids, timestamps and the retention
choice, never names or health data. After a restore, DossierMD uses it to delete again anyone the
old backup still contains.

:::warning[Never roll the erasure ledger back with the database]
Keep the ledger as it is when you restore an older dump. If you restore it to the same old date,
DossierMD can no longer tell who was deleted after that date, and their data comes back.
:::

## Restore a whole installation from a database dump

Use this when the database is lost or damaged.

You need the dump, the master key that was set when it was taken, and the current erasure
ledger.

1. Check that `DM_MASTER_KEY` in `.env` is the key that was in use when the dump was taken.

2. Stop the services that accept traffic, and the worker:

   ```bash
   docker compose stop api worker
   ```

   If you run a proxy service, such as `edge`, stop it too.

3. Replace the database with an empty one:

   ```bash
   docker compose exec db dropdb -U dossiermd dossiermd
   docker compose exec db createdb -U dossiermd dossiermd
   ```

4. Load the dump:

   ```bash
   docker compose exec -T db pg_restore -U dossiermd -d dossiermd --no-owner < dossiermd-2026-11-18.dump
   ```

   A dump from v0.2.0 or older reports two errors about the `vector` extension. You can ignore
   those: nothing uses it, and the rest of the dump loads.

5. If the dump comes from an older release, apply the newer migrations:

   ```bash
   docker compose run --rm api python -m app.cli migrate
   ```

6. End the operator sessions and enrollment codes that the dump brought back, and unpair operators'
   phones (pair them again afterwards):

   ```bash
   docker compose run --rm worker python -m app.cli invalidate-operator-auth --after-db-restore
   ```

7. Apply every erasure recorded since the dump was taken:

   ```bash
   docker compose run --rm worker python -m app.cli reapply-erasures --restored-database
   ```

   The command prints a summary of what it reapplied. If the summary lists `ownerless_families`,
   those families have no owner after the replay. For each one, list its members with
   `docker compose run --rm worker python -m app.cli assign-owner --family <id>`, then run the
   command again with `--user <id>` to make one of them the owner. See
   [`assign-owner`](../../reference/cli.md#assign-owner). If no member qualifies, do not
   erase the family yet: finish these steps, then save its records with an
   [archive](#save-a-family-nobody-can-own).

8. Tell security operations about the restore:

   ```bash
   docker compose run --rm worker python -m app.cli secops after-restore
   ```

   This pauses security notifications for an hour and prints which blocks and mutes are now
   active. It runs whether or not security operations are turned on.

9. Start everything:

   ```bash
   docker compose up -d
   ```

10. Check `docker compose ps` until `api` shows `(healthy)`, then sign in and open a record.

The API refuses to start while a restore replay is unfinished. `python -m app.cli
restore-status` shows what is still pending. [Backups, restore and
erasure](../../explanation/security/backup-and-erasure-safeguards.md) explains why the replay is
required.

### Save a family nobody can own

An archive needs no owner, only the family's recovery phrase when the family is a
zero-standing-key one. With the installation running:

```bash
docker compose exec worker python -m app.cli archive --family <family-id> --out /tmp/family.zip --recovery-code -
docker compose exec -T worker cat /tmp/family.zip > family.zip
docker compose exec worker rm /tmp/family.zip
```

Leave out `--recovery-code -` for any other family. Open `family.zip` and check it before you
erase anything. It is readable health data, so store it with care.

## Restore a family from an encrypted backup

The `restore` command recreates one family from its encrypted backup and the family's recovery
phrase. It works onto a server with a different master key. For a legacy family it unwraps the
family's data key with the phrase, then wraps it again under the current master key. A
zero-standing-key family is restored as one: the server writes only the copy wrapped by the
phrase and the family's public keys. Record ids stay the same, because
each encrypted field is bound to its record's id.

Run it with the `restore` job of the Compose file. The job checks the backup in a separate,
locked-down container before it derives any key or writes anything; see
[ADR-0072](/adr/0072-compose-restore-runner). On the three-container quick start, see
[its operator commands](quick-start-on-a-server.md#operator-commands-backups-and-upgrades) for the
two commands that differ.

1. If you run published images, add the restore runner's image to `.env` beside the others:

   ```bash
   DM_IMAGE_RESTORE_RUNNER=ghcr.io/dossiermd/dossiermd-restore-runner:<version>
   ```

   If you build from the checkout instead, build the restore runner. Do this again after every
   upgrade: a runner from another release can refuse a good backup.

   ```bash
   docker compose --profile restore build restore-runner
   ```

2. Put the backup in a folder named `restore` beside the Compose file. The job runs as user id
   10001 and reads the folder read-only:

   ```bash
   sudo install -d -o 10001 -m 0700 restore
   sudo install -o 10001 -m 0600 family-backup.zip restore/
   ```

   Another folder works too: name it in `DM_RESTORE_DIR` in `.env`.

3. Run the restore:

   ```bash
   docker compose --profile restore run --rm restore --in /restore/family-backup.zip
   ```

   The command asks for the family's recovery phrase without echoing it. In a script, add `-T`
   after `run` and pass `--recovery-code -` with the phrase on standard input: a phrase typed on
   the command line lands in shell history and in the process list. Restore needs 10 GiB free
   on the disk that holds Docker's volumes.

4. When it prints `restored family <id>`, delete the backup from the folder:

   ```bash
   sudo rm restore/family-backup.zip
   ```

If the restore runner cannot be reached, the command stops with `error: backup restore failed.`
It never checks a backup anywhere else. Outside Compose, the command starts the runner as a
container of its own: see `DM_RESTORE_RUNNER_IMAGE` in [Configuration
settings](../../reference/configuration.md#backup-and-restore).

What the command does, and refuses:

- It checks the file in the restore runner first. For a legacy family's backup it then checks the
  phrase's built-in checksum, before any key work: a mistyped word exits with code 2 and a
  message about the phrase. A zero-standing-key family's phrase has no checksum, so a mistyped
  word there ends with `error: backup restore failed.`, like any other wrong phrase.
- It refuses a family that was erased on this installation. There is no override.
- It never merges into an existing family. A family with the same id must not exist.
- The restored family gets this installation's default limits, and is refused if it does not fit
  them. To give it limits of its own, add `--member-seats <people>` or `--storage-mb <megabytes>`
  to the command. They stay with the family.
- It prints `restored family <id>` only once the erasure replay for that family has finished.

After a restore:

- The family's logins are not part of the backup, so the family has none. To let someone back in,
  run `python -m app.cli claim-link --family <id>` and send them the link it prints. They sign in
  to their own account on this installation, open the link and type the family's recovery phrase.
  The restored family replaces the family their account holds now, which is deleted, so they
  should use an account with nothing else in it, such as a new one. The link works once and
  expires after 24 hours. See [`claim-link`](../../reference/cli.md#claim-link).
- Connected devices and services come back switched off, with no credentials. Reconnect them to
  resume syncing. Earlier readings stay.
- Account recovery with the phrase stays off until an owner makes a new phrase in **Settings →
  Security**. The phrase still opens the family's backups.

## Move a family with a portable archive

A portable archive moves a family between installations, including across versions. Import adds
the archive's data to an existing family and encrypts it under that family's key. It creates new
record ids, and it is not the same as restoring an encrypted backup.

The steps below work for a legacy family. `import-archive` has no way to take a key, so it cannot
write into a zero-standing-key family. For such a family, set `DM_ARCHIVE_IMPORT_ENABLED=true` and
import the archive from **Your data** in the web app, signed in as a member.

1. Make the archive, as in [Export data in readable formats](export-your-data.md#make-a-portable-archive).

2. On the destination, create an account, find its family id, and copy the archive in:

   ```bash
   docker compose exec -T worker sh -c 'cat > /tmp/archive.zip' < archive.zip
   ```

3. Import it:

   ```bash
   docker compose exec worker python -m app.cli import-archive \
     --family <family-id> --in /tmp/archive.zip --actor-email owner@example.com
   ```

   `--actor-email` names an active login on the destination. People the archive creates count
   against that login's daily allowance.

4. Delete `/tmp/archive.zip` from the container.

The import prints counts of what it brought in. When malware scanning is on, the documents and
photos it brings in stay unavailable until the worker has scanned them.
