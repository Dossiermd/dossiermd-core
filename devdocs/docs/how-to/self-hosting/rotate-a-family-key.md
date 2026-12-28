---
title: "Change a family's keys"
sidebar_label: "Change a family's keys"
sidebar_position: 7
description: "What an owner does in the app to give a family new keys and a new recovery phrase after someone leaves, and what the operator checks."
---

# Change a family's keys

A family's keys are held by its members' devices, not by the server. When someone who held them has
left, or a device was lost, an owner of the family gives it new keys in the app. The operator cannot
do it for them: no command changes a family's keys.

The change encrypts every record again and makes a new recovery phrase. It is all or nothing: if
anything fails, the family keeps its old keys. [Changing the
keys](../../explanation/security/encryption-model.md#changing-the-keys) explains how it works, and
[ADR-0078](/adr/0078-an-owner-changes-the-family-keys) records why it is an owner's action.

To replace the master key that protects the server's own secrets, see [Rotate the master
key](rotate-the-master-key.md) instead.

## Before you start

1. Make a database dump, as in [Back up and restore](back-up-and-restore.md#make-a-database-dump).

2. Check that the feature flag `family_key_change` is on. It is on by default.

3. Tell the family that an export waiting for download, and an uploaded archive whose import has
   not started, stop being available. Those files are encrypted under the old keys. The family
   prepares the export, or uploads the archive, again afterwards.

4. Tell the family what stops working until someone sets it up again:

   - Everyone else enters their password once on each device.
   - AI assistants and API tokens are disconnected.
   - Scheduled reports with a sealed link stop.
   - Emergency access has to be confirmed again.

## 1. Change the keys

The owner does this, signed in to their own account.

1. Open **Security** and find **Change your family's keys**.

2. Select **Change the keys** and confirm with your password, and your second step if you have one.

3. Keep DossierMD open until the new recovery phrase appears. People in the family may have to wait
   while the change runs, which can take several minutes.

4. Save the new recovery phrase. The old one opens only backups made before the change.

If the app says that nothing has changed, try again. The server was busy, or someone joined or left
while the new keys were being made.

## 2. Make a new backup

1. Make a new encrypted backup of the family, as in [Back up and
   restore](back-up-and-restore.md#make-an-encrypted-family-backup).

## What the change does not cover

- **Older backups and dumps.** A backup or dump made before the change still opens with the old keys
  or the old phrase. Delete those copies when you no longer need them.
- **Copies already taken.** Portable archives and exports that someone downloaded are plain text.
  Nothing can recall them.
- **Stored files.** Each file has its own key, and only that key is wrapped again. Someone who
  opened a file's key before the change, and has the stored file, can still open it.
- **Other families.** Each family has its own keys. Changing one family's keys does not affect the
  others.
