---
title: "Rotate the master key"
sidebar_label: "Rotate the master key"
sidebar_position: 6
description: "Replace DM_MASTER_KEY with a new key by re-wrapping every family's data key, without re-encrypting any records."
---

# Rotate the master key

This guide replaces the master key, `DM_MASTER_KEY`, with a new one. Do it if the old key may have
been exposed, or on a schedule you have chosen.

The master key does not encrypt records. It wraps each legacy family's data key, each stored
authenticator-app secret, each Email-in address token and the key of each connector's stored
sign-in for a zero-standing-key family. The `rewrap-master` command unwraps
each of these with the old key and wraps it again with the new key. The records themselves stay
as they are, so the command touches only these small wrapped keys. The code is
[`rewrap_all`](gh:app/security/rotation.py#rewrap_all) and the command is
[`_rewrap_master`](gh:app/cli.py#_rewrap_master).

:::danger[Pin the sign-in key seed first]
The key service derives the OPAQUE sign-in keys, the server's signing key and the key that
authenticates each family's public vault key from a seed, `DM_KHS_SEED`
([`kms/main.py`](gh:kms/main.py)). When `DM_KHS_SEED` is blank the seed is the master key itself.
These keys are derived, not wrapped, so `rewrap-master` cannot move them: with the seed unpinned,
a new master key would stop every OPAQUE account from signing in. So when the installation holds
any zero-standing-key family or OPAQUE sign-in, `rewrap-master` stops with an error before it
changes anything unless `DM_KHS_SEED` is set where the master key lives. Step 1 below pins it.
:::

:::danger[Keep both keys until the end]
Until the last step, the database holds a mix of data keys wrapped by the old key and by the new
key. If the command stops part way, you need both keys to finish. Do not delete or change the old
key in `.env` until the command has succeeded.
:::

## Before you start

- Make a database dump, as in [Back up and restore](back-up-and-restore.md#make-a-database-dump).
- Choose a quiet time. The API and the worker are stopped during the rotation.
- Your installation runs the key service, which is the Compose default. The commands below use
  the `worker` service, because the key service's limit on how many families one window may open
  (`DM_KMS_API_SPREAD_LIMIT`) applies only to the API's token. If the key service answers that it
  is busy, the command waits and tries again.
- The command opens every family's key. If you set canary families or turned on security
  operations, expect their alerts during the run.

## 1. Pin the sign-in key seed

Skip this step if `DM_KHS_SEED` is already set in `.env`.

1. In `.env`, set `DM_KHS_SEED` to the same value as your CURRENT `DM_MASTER_KEY`. This changes
   no key: the seed was the master key all along, and now it stays that value after the swap.

2. Recreate the key service so it reads the new setting:

   ```bash
   docker compose up -d kms
   ```

3. Sign in to the web app. If you can, the seed is right. If you can't, the value differs from the
   current master key: fix it before you go on.

Keep `DM_KHS_SEED` in `.env` from now on, and back it up with the master key. Compose gives it to
the `kms` container only.

## 2. Make the new key

1. Generate the new key into a file that only you can read:

   ```bash
   umask 077
   python3 -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())" > new-master.key
   ```

2. Store a copy of the new key with your copy of the old one, in your password manager or safe.

## 3. Stop traffic and the worker

1. Stop the API and the worker:

   ```bash
   docker compose stop api worker
   ```

   If you run a proxy service, such as `edge`, stop it too. The database, Redis and the `kms`
   container keep running. The `kms` container still holds the old key.

## 4. Re-wrap everything

1. Copy the new key into the worker's scratch volume:

   ```bash
   docker compose run --rm -T worker sh -c 'umask 077 && cat > /tmp/new-master.key' < new-master.key
   ```

   Passing the key as a file keeps it out of your shell history and the process list.

2. Run the rotation:

   ```bash
   docker compose run --rm worker python -m app.cli rewrap-master --new-key @/tmp/new-master.key
   ```

   The command reads each wrapped key through the key service, which still has the old key, and
   wraps it again with the new key. When it finishes, it prints counts and then:

   ```text
   Done. Now set DM_MASTER_KEY to the new key and restart the app/worker.
   ```

3. If the command fails, do not change `.env`. Fix the cause, then run the command again with the
   same new key. If it says `DM_KHS_SEED` is not set, go back to step 1. Families that are already re-wrapped are checked and skipped.

   If the command finished but you didn't see the result, run it again with the same
   new key. Everything is already moved, so every count is 0.

4. If the command says that some credentials open under neither key, it has changed nothing. If you
   ran it earlier with a different new key, run it again with that one. Otherwise run it again with
   `--accept-skipped`: they were already unreadable, or are authenticator secrets stored before
   those were encrypted, which keep working. To replace an unreadable one, sign in to that connector
   again, make a new Email-in address, or set up the authenticator app again.

## 5. Switch to the new key

1. In `.env`, replace the value of `DM_MASTER_KEY` with the new key.

2. Start everything:

   ```bash
   docker compose up -d
   ```

   Compose recreates the `kms` container, because its key changed, then starts the API and the
   worker.

3. Check the services:

   ```bash
   docker compose ps
   ```

   Wait until `api` shows `(healthy)`.

4. Sign in to the web app and open a record. If the record opens, the new key works.

5. Delete the key files:

   ```bash
   docker compose run --rm worker rm /tmp/new-master.key
   rm new-master.key
   ```

## Keep the old key while old dumps exist

Database dumps taken before the rotation hold data keys wrapped by the old key. To restore one,
you need the old key. Keep the old key until the last of those dumps has been deleted.

Encrypted family backups do not depend on the master key. They restore with the family's recovery
phrase, before and after the rotation.

## Outside Docker Compose

If you run the API directly with `DM_KMS_BACKEND=local`, the key is in the API's own environment.
Run the same command with the old `DM_MASTER_KEY` still set and the API and worker stopped:

```bash
python -m app.cli rewrap-master --new-key @new-master.key
```

Set `DM_KHS_SEED` to the old key first, as in step 1, in the same environment. Then set
`DM_MASTER_KEY` to the new key, keep `DM_KHS_SEED` as it is, and start the API and the worker.

## If the old key is degenerate

The API, the worker and the `kms` container refuse to start with a degenerate master key, one with
fewer than 8 different byte values, such as 32 zero bytes. Such a key protects nothing, so replace
it. The `rewrap-master` command itself still accepts it as the old key, but refuses a degenerate
new key before it changes anything. Under Compose the `kms`
container cannot serve it, so give the command the old key directly, in step 4.2 of this guide.
A degenerate key cannot be the sign-in key seed either: an installation that has OPAQUE sign-ins
under such a key has to start again.

```bash
docker compose run --rm -e DM_KMS_BACKEND=local -e DM_MASTER_KEY="<old key>" worker \
  python -m app.cli rewrap-master --new-key @/tmp/new-master.key
```

Then continue with step 5.

## Related

- [The encryption model](../../explanation/security/encryption-model.md) describes the key
  hierarchy.
- [Rotate a family's data key](rotate-a-family-key.md) replaces one family's data key instead,
  which does re-encrypt that family's records.
- [ADR-0004](/adr/0004-per-family-envelope-encryption) records the decision to wrap per-family
  keys with one master key.
