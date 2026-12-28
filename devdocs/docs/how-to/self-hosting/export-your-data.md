---
title: "Export data in readable formats"
sidebar_label: "Export data"
sidebar_position: 5
description: "Get a family's data out of DossierMD as a portable archive with an offline viewer, or as a JSON or FHIR file."
---

# Export data in readable formats

This guide gets a family's data out of DossierMD in forms that people and other programs can read.
Exports are decrypted. To keep an encrypted copy that DossierMD can restore, see [Back up and
restore](back-up-and-restore.md) instead.

| You want | Use |
| --- | --- |
| Everything, readable for decades, with the original files | The portable archive |
| A small structured feed for another program | JSON |
| A file for another health system | FHIR |

:::warning[Exports are plain text]
Anyone who has an exported file can read it. Every export is written to the audit log, and it
includes records marked private, because it is the family taking its own data.
:::

## Make a portable archive

The portable archive is a ZIP file. It holds:

- `index.html` and `viewer/`: an app that opens the record in any browser, from the file, with no
  server and no network;
- `data/`: one JSON file per kind of record, which is the complete, re-importable copy;
- `documents/`: the original uploaded files, in their original formats, under each person;
- `photos/` (profile photos), `meal-photos/`, a FHIR bundle in `fhir/`, and `manifest.json`,
  which states the format, the schema version and the counts.

Files still waiting for a malware scan, or blocked by one, are listed without their contents.

### From the command line

1. Find the family's id:

   ```bash
   docker compose exec db psql -U dossiermd -d dossiermd -c "SELECT id, name FROM families;"
   ```

2. Build the archive in the worker container:

   ```bash
   docker compose exec worker python -m app.cli archive --family <family-id> --out /tmp/archive.zip
   ```

   You see `wrote /tmp/archive.zip (… bytes)`.

3. Copy it out, then delete the copy in the container:

   ```bash
   docker compose exec -T worker cat /tmp/archive.zip > archive.zip
   docker compose exec worker rm /tmp/archive.zip
   ```

4. Unzip it and open `index.html` in a browser.

   The record opens offline.

An archive made from the command line shows every section. An archive downloaded from the app
shows the sections the person had turned on, with a control to reveal the rest. Both contain all
the data.

### From the web app

1. Open **Your data**.

2. Select **Download my archive**.

3. Confirm your identity when the app asks.

In a family that holds its own keys, only the author's device can read the words of a journal
entry. The app adds the words of your own journal after the download. An archive from the command
line has the entries without those words.

The app can protect the download with an archive passphrase. That passphrase is separate from the
recovery phrase, and nobody can recover it if it is forgotten. To read a protected archive without
DossierMD, see [Open a protected archive](open-a-protected-archive.md).

## Export JSON or FHIR

The JSON and FHIR exports are smaller feeds. JSON holds people, relationships, medical records and
the metadata of uploaded documents. FHIR holds Patient resources and the medical records that map
to FHIR. Neither holds the original files, measurement series, or every newer kind of data, such
as nutrition, workouts or the journal. Use the portable archive when you want everything.

1. Export JSON to a file on your computer:

   ```bash
   (umask 077; docker compose exec -T worker python -m app.cli export --family <family-id> --format json > family.json)
   ```

2. Or export FHIR:

   ```bash
   (umask 077; docker compose exec -T worker python -m app.cli export --family <family-id> --format fhir > family.fhir.json)
   ```

   With no `--out`, the command prints the export, so the shell writes it straight to your
   computer and nothing stays in the container. `umask 077` makes the shell create the file
   readable by you only, as the command itself does with `--out`.

   For a family in the zero-standing-key custody mode, add the family's recovery phrase with
   `--recovery-code '<24 words>'` (`archive` takes the same flag). The server holds no key for
   such a family, so the command stops without the phrase.

The FHIR mapping is a starting point for moving data to another system. It makes no conformance
claim.

## Schedule exports

The commands work from a cron job. The example below is for a legacy family. For a family in the
zero-standing-key custody mode, `archive` and `export` need the recovery phrase, and a phrase
stored in a crontab or a script is a copy of the family's keys on the server. Schedule the
[encrypted backup](back-up-and-restore.md) for such a family instead: `backup` copies ciphertext
and needs no key. Make readable archives by hand, or from **Your data** in the app.

A monthly archive of one legacy family:

```text
0 4 1 * * cd /srv/dossiermd && docker compose exec -T worker python -m app.cli archive --family <family-id> --out /tmp/monthly.zip && docker compose exec -T worker cat /tmp/monthly.zip > /var/backups/dossiermd/archive-$(date +\%F).zip && docker compose exec -T worker rm /tmp/monthly.zip
```

:::note[With security operations on]
If you turned on security operations (`DM_SECOPS_ENABLED`), every `export` and `archive` run from
the shell raises a high-severity alert, because it opens family keys outside the app. A scheduled
export alerts every operator on every run. That is deliberate.
:::

## Formats

[Backup, archive and export formats](../../reference/file-formats.md) describes each format in
full. [The offline archive viewer](../../explanation/architecture/offline-viewer.md) explains how
the viewer works without a server, and [ADR-0033](/adr/0033-offline-viewer-in-every-archive) records
why every archive carries one.
