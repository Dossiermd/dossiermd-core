---
title: "Make your first backup and restore it"
sidebar_label: "First backup and restore"
sidebar_position: 2
description: "Make an encrypted backup and a portable archive with the operator command line, wipe the stack, and bring the data back into a fresh installation."
# MDX, for the numbered callouts on the screenshots (src/components/annotated/).
mdx:
  format: mdx
---

import Annotated from "@site/src/components/annotated";
import archiveViewerWeight from "@site/static/img/screenshots/archive-viewer-weight.png";
import personMenuAfterImport from "@site/static/img/screenshots/person-menu-after-import.png";

# Make your first backup and restore it

In this tutorial you save a family's data in both of DossierMD's backup formats, delete the
whole installation, start a fresh one, and bring the data back. Doing this once, on test data,
is the best way to trust your backups before you rely on them.

You need the stack from [Run DossierMD on your computer](run-locally.md), with one account and
at least one weight reading, and the recovery phrase you saved there.

That stack runs with `DM_TNO_MODE=enforce`, so your family is a
[zero-standing-key family](../explanation/security/encryption-model.md#zero-standing-key-families):
the server stores no key that opens it. Two steps below differ from a legacy family because of
that, and each says so.

## The two formats

DossierMD writes two different files, and they do different jobs:

| | Encrypted backup | Portable archive |
| --- | --- | --- |
| Contents | Ciphertext, exactly as stored, plus the family's data keys wrapped by the recovery phrase | Decrypted, readable data, your original files, and an offline viewer |
| Restores with | The family's recovery phrase | Any DossierMD family (it is imported and re-encrypted) |
| Keeps record ids | Yes | No, it creates new ones |
| What a stranger with the file can read | Operational fields kept in plain text, such as the family's name, relationship labels, sex, date of birth, blood group, deceased status, kinds of measurement and dates. In this tutorial's zero-standing-key family people's names are encrypted; in a legacy family they are plain text too | Everything |

[Backup, archive and export formats](../reference/file-formats.md) describes both files in full.

## Find your family's id

Every operator command takes the family's id.

1. Ask the database for the families it holds:

   ```bash
   docker compose exec db psql -U dossiermd -d dossiermd -c "SELECT id, name FROM families;"
   ```

   You see one row, with the name you gave your space at sign-up and an id like
   `3f6c2a1e-8b0d-4c57-9a1e-2f7d1c0b9e44`.

2. Copy the id. The steps below call it `<family-id>`.

## Make an encrypted backup

The operator commands run inside the `worker` container, which already has the settings and the
connection to the key service. They write files to the container's `/tmp`, which is a Docker
volume.

1. Make the backup:

   ```bash
   docker compose exec worker python -m app.cli backup --family <family-id> --out /tmp/first-backup.zip
   ```

   You see `wrote /tmp/first-backup.zip (… bytes)`.

   The backup command never decrypts anything. It copies the ciphertext as it is stored.

2. Copy the backup out of the container:

   ```bash
   docker compose exec -T worker cat /tmp/first-backup.zip > first-backup.zip
   ```

## Make a portable archive

:::warning[The archive is not encrypted]
The portable archive holds your records in readable form. Store it as carefully as you would
store paper medical records.
:::

1. Make the archive. The command has to decrypt, and the server holds no key for your family,
   so give it your recovery phrase:

   ```bash
   docker compose exec worker python -m app.cli archive --family <family-id> \
     --recovery-code '<your 24 words>' --out /tmp/first-archive.zip
   ```

   You see `wrote /tmp/first-archive.zip (… bytes)`.

   Without `--recovery-code` the command stops with `error: --recovery-code is required to build
   a portable archive for a Zero-Standing-Key (tno_v3) family.` A
   legacy family needs no phrase here. The phrase is now in your shell history; on a real
   installation, download the archive from **Your data** in the web app instead.

2. Copy the archive out of the container:

   ```bash
   docker compose exec -T worker cat /tmp/first-archive.zip > first-archive.zip
   ```

3. Delete both copies inside the container:

   ```bash
   docker compose exec worker rm /tmp/first-backup.zip /tmp/first-archive.zip
   ```

## Open the archive without a server

Every portable archive contains an app that reads it.

1. Unzip `first-archive.zip` into a new folder.

2. Open `index.html` from that folder in your browser.

   Your family's record opens from the file on disk, with no server and no network.

3. Open **Measurements**, then **Weight**.

   The weight you logged is on the chart, as in the live app.

   <Annotated
     src={archiveViewerWeight}
     alt="The offline archive viewer showing a read-only copy of The Examples. The Weight page for Alex Example has a chart with one point, a Weight (kg) axis and a Date axis, and a table of original readings with the 72.4 kg reading."
     width={2560}
     height={1600}
     callouts={[
       { x: 17.4, y: 33.7, box: [1.1, 31.1, 17.8, 5.5], text: <><strong>Measurements</strong>, in the menu.</> },
       { x: 34.2, y: 20.9, box: [24.6, 18.4, 6.4, 5.0], text: <>The <strong>Weight</strong> page that opens from it.</> },
       { x: 86.9, y: 48.0, box: [89.4, 50.3, 1.9, 3.6], text: <>The weight you logged, as a point on the chart.</> },
       { x: 66.0, y: 96.3, box: [25.1, 94.3, 69.8, 4.2], text: <>The same reading in <strong>Original readings</strong>.</> },
     ]}
   />

The `data/` folder holds the same records as JSON, and `fhir/` holds a FHIR bundle. The viewer is
a convenience: the data is complete without it. [The offline archive
viewer](../explanation/architecture/offline-viewer.md) explains how it works.

## Delete the installation

:::danger[This deletes all the data in the stack]
`docker compose down -v` removes the database and every other Docker volume of this stack. Make
sure `first-backup.zip` and `first-archive.zip` are in your folder and the archive opened in the
previous step. Do this only on the test stack from the first tutorial.
:::

1. Stop the stack and delete its volumes:

   ```bash
   docker compose down -v
   ```

2. In `.env`, change `DM_ARCHIVE_IMPORT_ENABLED=false` to `DM_ARCHIVE_IMPORT_ENABLED=true`.

   Importing an archive from the app is off by default.

3. Start the stack again:

   ```bash
   docker compose up
   ```

4. In a second terminal, run `docker compose ps`. Wait until `api` shows `(healthy)`. If
   `worker` shows `Exited`, run `docker compose up -d worker`.

The database is now empty. Your old account and family no longer exist.

## Restore into the fresh installation

The new family is also a zero-standing-key family, so you import from the web app: your browser
holds the new family's keys and sends them with the request. The `import-archive` command has no
way to supply a key, so it works only for a legacy family.

1. Open `http://localhost:7401/register` and create a new account, as in the first tutorial.

2. Save the new recovery phrase. This is a new family with new data keys.

3. Open **Your data**.

4. Under **Bring data in**, select **Choose a file** and pick `first-archive.zip`.

   A message reports how many people, records, measurements and documents were imported.

5. If a dialog titled **Link your login** opens, select **Close**.

## Check that the data is back

1. Reload the web app.

2. Open **Measurements**. Open the person menu (the name at the top right) and choose the
   person under **Relatives**. They have your old name.

   <Annotated
     src={personMenuAfterImport}
     alt="The person menu open at the top right of the Measurements page. Under You and logins is Alex Example, marked You; under Relatives is a second Alex Example, the person from the archive."
     width={2048}
     height={1212}
     callouts={[
       { x: 99.8, y: 5.1, box: [82.0, 1.5, 15.4, 7.4], text: <>The person menu: the name at the top right.</> },
       { x: 94.2, y: 32.2, box: [72.8, 28.9, 24.0, 6.7], text: <>The person under <strong>Relatives</strong>, from the archive. Choose this one.</> },
     ]}
   />

   Your weight reading is there.

The archive's people arrive as people managed by your new account, beside the person created at
sign-up. The import re-encrypted every record under the new family's data key. The old key and the old
master key were not needed.

## What about the encrypted backup?

You restored from the portable archive. The encrypted backup, `first-backup.zip`, is the other
half of the safety net: it restores a family with its original record ids, using only the
family's recovery phrase, even onto a server with a different master key.

:::note[Restoring an encrypted backup needs a restore runner]
The `restore` command checks an untrusted backup file inside a separate, isolated container
before it writes anything. The Compose file does not provide that runner, so on this stack
`restore` stops with `error: backup restore failed.` [Back up and
restore](../how-to/self-hosting/back-up-and-restore.md) lists what the runner needs.
:::

If you want to keep the encrypted backup, keep `first-backup.zip` together with the recovery
phrase of the account you deleted. Without that phrase the backup cannot be opened.

## What you learned

- The encrypted backup and the portable archive are different files with different jobs.
- The portable archive opens offline, and imports into any DossierMD family.
- Operator commands run with `docker compose exec worker python -m app.cli`. For a
  zero-standing-key family, a command that decrypts needs the recovery phrase.

Next, read [Back up and restore](../how-to/self-hosting/back-up-and-restore.md) to set up backups
for a real installation, and [Backups, restore and
erasure](../explanation/security/backup-and-erasure-safeguards.md) for the reasons behind the
design.
To see every entry inside the two files, read [Inside a backup and an archive](../reference/file-anatomy.mdx).
