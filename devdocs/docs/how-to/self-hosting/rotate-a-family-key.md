---
title: "Rotate a family's data key"
sidebar_label: "Rotate a family key"
sidebar_position: 7
description: "Give one family a new data key and recovery phrase, re-encrypting all of its records, then rebuild its search index."
---

# Rotate a family's data key

This guide gives one family a new data key. Do it when someone who could read the family's data
should no longer be able to, for example after a co-member leaves with a copy of the key or the
recovery phrase, or when you suspect the key was exposed.

The `rotate-dek` command makes a new data key, re-encrypts every encrypted field of the family
under it, wraps the new key with the master key and with a new recovery phrase, and voids the old
phrase for this family. It is all or nothing: if anything fails, the family stays readable under
its old key. The code is [`rotate_family_dek`](gh:app/security/rotation.py#L833).

This works only for a family in the legacy custody mode. A family created under
`DM_TNO_MODE=enforce` has no key on the server to rotate, and the command refuses it
([`app/security/rotation.py`](gh:app/security/rotation.py#L894-L897)). An owner of
such a family changes its keys in the app instead, under **Security**, once you turn on the feature
flag `family_key_change` ([Changing the keys](../../explanation/security/encryption-model.md#changing-the-keys)).

To replace the master key that protects every family, see [Rotate the master
key](rotate-the-master-key.md) instead.

## Before you start

1. Make a database dump, as in [Back up and restore](back-up-and-restore.md#make-a-database-dump).

2. Find the family's id:

   ```bash
   docker compose exec db psql -U dossiermd -d dossiermd -c "SELECT id, name FROM families;"
   ```

3. Tell the family that it will get a new recovery phrase.

4. Tell the family that an export waiting for download, and an uploaded archive whose import
   has not started, stop being available when the key is rotated. Those files are encrypted
   under the old key, and the command deletes them once the new key is saved. The family
   prepares the export, or uploads the archive, again afterwards.

The command re-encrypts the whole family in one transaction, so it can take a while for a family
with a lot of data. People in that family may have to wait while it runs. It reads the data in
batches, so the memory it needs does not grow with the family.

## 1. Rotate the key

:::warning[The new recovery phrase appears once, on your screen]
The command prints the new recovery phrase. Run it in a terminal that does not log its output, and
do not run it from a script that saves its output.
:::

1. Run the rotation in the worker container:

   ```bash
   docker compose exec worker python -m app.cli rotate-dek --family <family-id>
   ```

   You see the family id and `new_recovery_phrase`, followed by:

   ```text
   Deleting files under the old key. Leave the command running.
   Save the new recovery phrase — the previous one no longer works. Then reindex: dossiermd reindex --family <family-id> --full
   ```

2. Save the new recovery phrase, or give it to the family's owner, by a private channel.

3. If the command says the family is busy, wait a minute and run it again. A measurement
   compaction or another rotation was holding the family's lock.

4. If the command stops before it shows a phrase, run it again. The family's data stays readable,
   and the new run shows a new phrase.

   Once the phrase is shown, let the command finish: it is deleting files encrypted under the old
   key. If it is stopped there, any of those files that remain stay in the file store, and running
   the command again does not delete them.

## 2. Rebuild the search index

The rotation drops the family's assistant search index, because it was encrypted under the old
key.

1. Rebuild it:

   ```bash
   docker compose exec worker python -m app.cli reindex --family <family-id> --full
   ```

   You see the family id and the number of chunks indexed.

## 3. Let the owner reissue the phrase

After a rotation, the new phrase restores the family's backups, but it cannot be used to recover
an account. That needs a phrase that an owner of the family has seen themselves.

1. Ask an owner of the family to open **Settings → Security** in the web app and make a new
   recovery phrase.

2. The owner saves that phrase. It replaces the one the command printed, which then stops
   working.

## 4. Make a new backup

1. Make a new encrypted backup of the family, as in [Back up and
   restore](back-up-and-restore.md#make-an-encrypted-family-backup).

## What rotation does not change

- **Older backups and dumps.** A backup or dump made before the rotation still holds the old key
  and data encrypted under it. It still restores with the old phrase or the old master key. If the
  old key was exposed, delete those copies when you no longer need them.
- **Copies already taken.** Portable archives and exports that someone downloaded are plain text.
  Rotation cannot recall them.
- **Other families.** Each family has its own data key. Rotating one does not affect the others.

[The encryption model](../../explanation/security/encryption-model.md) explains how the data key,
the master key and the recovery phrase fit together.
