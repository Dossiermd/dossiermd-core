---
title: "Operator command line"
sidebar_label: "Command line"
sidebar_position: 2
description: "Every command of the operator CLI (python -m app.cli), with its flags, what it does, what it prints and what to watch for."
---

# Operator command line

The operator CLI is the self-hoster's tool for work the apps do not do: generating keys, backups and restores, rotating keys, creating operator accounts, erasing data, importing catalogues and running maintenance. It calls the same code the API uses. This page lists every command and flag, as defined in [`build_parser`](gh:app/cli.py#L2001), [`app/operator_cli.py`](gh:app/operator_cli.py), [`app/secops_cli.py`](gh:app/secops_cli.py) and [`app/selfhost_cli.py`](gh:app/selfhost_cli.py). For step-by-step procedures, follow the [self-hosting how-to guides](../how-to/self-hosting/configure.md).

## Running the CLI

```bash
python -m app.cli <command> [flags]
```

Installing the package also creates a `dossiermd` console script (`dossiermd = "app.cli:main"` in [`pyproject.toml`](gh:pyproject.toml)), so `dossiermd <command>` is the same. With Docker Compose, run it inside the `api` container:

```bash
docker compose exec api python -m app.cli <command> [flags]
```

The CLI reads the same `DM_*` settings as the API, from the environment and from `.env` in the working directory. In the Compose stack the `api` container uses the key service, so commands that unwrap family keys work there without `DM_MASTER_KEY` in that container.

:::note
The `api` and `worker` containers have a read-only root filesystem. Write output files under `/tmp`, then copy them out with `docker compose cp`. A file the CLI reads, such as a backup or a key file, must also be inside the container, so copy it in with `docker compose cp` first.
:::

### Conventions

- **Ids.** `--family`, `--member`, `--admin-id`, `--user-id`, `--token-id` and `--alert-id` take UUIDs.
- **Output.** Most results are JSON on standard output. Progress and notices go to standard error. A file written with `--out` is announced on standard error: `wrote <path> (<n> bytes)` for `backup` and `archive`, `wrote <path>` for `export` and `secops subject-report`.
- **Exit codes.** `0` is success. `1` is a failure or incomplete work. `2` is a usage error, a refused input, or work that stopped because something was busy and needs a rerun; the command's section says which.
- **Busy key service.** If the key service refuses a request because it is at its rate limit, the command prints `error: key service is busy. Try again in <n> seconds.` and exits `1`. The open transaction is rolled back; work a command had already committed in earlier steps (for example families `rewrap-master` finished) stays committed. `rewrap-master` and `rotate-dek` wait for the key service instead, for up to an hour, before they fail.
- **No secrets in output.** Error messages print exception class names, never exception text, because database errors can quote row values.

## Command index

| Group | Commands |
| --- | --- |
| [Setting up a server](#setting-up-a-server) | `doctor`, `bootstrap-owner`, `claim-link`, `assign-owner`, `server-fingerprint` |
| [Keys](#keys) | `gen-key`, `rewrap-master`, `rotate-dek`, `revoke-active-tno-window`, `create-canary` |
| [Backup and restore](#backup-and-restore) | `backup`, `restore`, `restore-status`, `reapply-erasures`, `erasure-ledger-index`, `regional-restore` |
| [Export and archive](#export-and-archive) | `export`, `archive`, `import-archive` |
| [Erasure](#erasure) | `erase`, `erase-closed-accounts`, `purge-extension` |
| [Operator accounts](#operator-accounts) | `create-admin`, `issue-admin-enrollment`, `reset-admin-factor`, `invalidate-operator-auth`, `grant-admin` |
| [Security operations](#security-operations) | `secops status`, `secops test-alert`, `secops block`, `secops unblock`, `secops secure-account`, `secops revoke-token`, `secops subject-report`, `secops after-restore` |
| [Catalogues](#catalogues) | `import-off`, `import-usda`, `import-icd10`, `import-snomed`, `import-loinc`, `import-dsld` |
| [Data maintenance](#data-maintenance) | `migrate`, `reindex`, `compact`, `backfill-rollups`, `backfill-measurement-canonical`, `backfill-sleep-semantics`, `backfill-condition-catalog`, `backfill-shared-parents`, `rescan`, `repair-audit-log` |
| [Email in](#email-in) | `ingest-mail` |
| [Upgrade maintenance](#upgrade-maintenance) | `expire-invite-proofs`, `repair-authority` |

## Setting up a server

### `doctor`

```bash
python -m app.cli doctor [--send-to <address>] [--ca-file <path>]
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--send-to` | no | Also send a test email to this address with the configured mail settings |
| `--ca-file` | no | Trust this certificate authority for the HTTPS checks, for a private CA such as Caddy's own |

Checks a running installation and prints one line per check: `PASS`, or `FAIL` with what to fix. It checks that the production settings pass the start-up checks, that no setting still names `dossiermd.com`, that the database migrations are at head, that every restore replay is complete, that the erasure ledger storage is writable, that every `service:` name in `DM_TRUSTED_PROXY_PEERS` resolves, that `DM_WEB_BASE_URL` answers over HTTPS with a valid certificate, and that the sign-in API answers through the edge. The first line names the installed version. Exits `1` if any check fails.

### `bootstrap-owner`

```bash
python -m app.cli bootstrap-owner
```

Prints a link, built from `DM_WEB_BASE_URL`, that opens the sign-up page for the installation's first owner, even while `DM_SIGNUP_MODE=invite` closes sign-up. The link works once and expires after an hour; a new link replaces the previous one. Refuses, and the link stops working, once any account owns a family: that owner invites everyone else. Issuing and using a link are both recorded in the audit log. The token is in the link's fragment, so it never reaches a server or proxy log, and only its digest is stored.

### `claim-link`

```bash
python -m app.cli claim-link --family <id>
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--family` | yes | The id of a family restored from an encrypted backup |

Prints a link, built from `DM_WEB_BASE_URL`, that lets one person take over a family restored with `restore`. A restored family has no logins, so this is how anyone gets back in. The person signs in to their own account on this installation, opens the link and types the family's recovery phrase. Their browser checks the phrase, opens the family's keys and writes its own copy, and they become the family's owner. The restored family replaces the family their account holds now, which is deleted in the same step; that is refused when anyone else has a login on the family being replaced. The page asks for the password, second factor and a typed `DELETE`, as deleting a family does. The link works once and expires after 24 hours; a new link replaces the previous one. Refuses a restored family that someone already has a login on. Issuing and using a link are both recorded in the audit log. The token is in the link's fragment, and only its digest is stored. The phrase and password never leave the browser.

### `assign-owner`

```bash
python -m app.cli assign-owner --family <id> [--user <id>]
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--family` | yes | The id of a family that has members but no owner |
| `--user` | no | The login id of the member to make the owner. Leave it out to list the members and change nothing |

Makes an existing member the owner of a family that has no owner. Without `--user` it prints one line per member, separated by tabs: login id, email, role and, if they can't be the owner, why. Refuses a family that has an owner, even one whose login is deactivated: reactivate that login instead. Refuses a login that is not a member, is deactivated or being erased, or has not verified its email address, and, in a zero-standing-key family, a member who holds no working copy of the family's keys. If no member qualifies, [`archive`](#archive) with the recovery phrase still saves the family's records. The new owner has to sign in again, and a phone that is signed out this way deletes entries it has not sent yet, so ask them to open the app while it is online first. The change is recorded in the audit log as made by the command line, and every active login of the family is told by email when email is set up. For a restored family that nobody has a login on, use [`claim-link`](#claim-link).

### `server-fingerprint`

```bash
python -m app.cli server-fingerprint [--api-url <url>]
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--api-url` | no | The running API to ask. Default: `http://localhost:8000`, the API inside the `api` container |

Asks the running API for its keys and prints what the apps' **Verify server security keys** dialog shows: the server's key, or, when the 72-hour recovery escrow is on, a fingerprint in groups of four characters. Compare it with the dialog before you select **Trust this server**.

## Keys

### `gen-key`

```bash
python -m app.cli gen-key
```

Prints a new random 32-byte master key, base64-encoded, on standard output. It reads no settings and touches no database. Use the output as `DM_MASTER_KEY`.

### `rewrap-master`

```bash
python -m app.cli rewrap-master --new-key <key | @file>
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--new-key` | yes | The new 32-byte master key, base64 or hex. `@path` reads it from a file, which keeps it out of shell history |
| `--accept-skipped` | no | Finish although some credentials open under neither key. They are left as they are |

Rotates the master key. The OPAQUE sign-in keys and the server's signing key are derived from `DM_KHS_SEED`, which is the master key when blank, and are not re-wrapped. So when the database holds any zero-standing-key family or any OPAQUE sign-in, the command refuses (exit `1`, nothing changed) unless `DM_KHS_SEED` is set where the master key lives (asked of the key service under Compose). See [Rotate the master key](../how-to/self-hosting/rotate-the-master-key.md). Every legacy family's wrapped data key, every stored authenticator-app secret, every stored Email in address token and the key of every zero-standing-key connector sign-in is unwrapped with the current key and wrapped again under the new one. No medical data is encrypted again, because the family data keys do not change. Families commit one at a time, and the authenticator-app secrets and address tokens commit together at the end. A rerun with the same old and new keys verifies and skips families already done, and leaves credentials that have already moved. If a credential opens under neither key, the command changes nothing and exits `1`, unless you pass `--accept-skipped`. Prints the counts as JSON, then `Done. Now set DM_MASTER_KEY to the new key and restart the app/worker.` on standard error.

Under Compose, the master key lives only in the `kms` container, and the `api` container reaches it through the key service. After the command succeeds, put the new key in `.env` as `DM_MASTER_KEY` and recreate the `kms` container as well as `api` and `worker`.

:::warning
Stop traffic and the worker before you run it. Run it while the configured key is still the old one. Keep both keys until the command finishes. Switch to the new key only after it succeeds. If it fails part way, rerun it with the same old configuration and the same `--new-key`.
:::

See [Rotate the master key](../how-to/self-hosting/rotate-the-master-key.md).

### `rotate-dek`

```bash
python -m app.cli rotate-dek --family <family id>
```

Rotates one legacy family's data key. It refuses a zero-standing-key family, which has no key on the server to rotate. It creates a new key and encrypts every encrypted field of that family again under it, in one transaction. It also creates a new recovery phrase; the old phrase stops working. It deletes the family's assistant index, which must be rebuilt.

Prints `{"family": "<id>", "new_recovery_phrase": "<24 words>"}` on standard output. Standard error reminds you that account recovery by phrase needs an owner to reissue the phrase in Settings, and to run `reindex --family <id> --full`.

:::danger
The new recovery phrase is printed once. Save it before you close the terminal. Older backups of this family still need the phrase that was current when they were made.
:::

It refuses to start while a whole-installation backup capture is running (`A regional backup capture is running; retry rotate-dek after it.`, exit `1`), because the rotation deletes files that the capture's snapshot lists. See [Rotate a family's data key](../how-to/self-hosting/rotate-a-family-key.md).

### `revoke-active-tno-window`

```bash
python -m app.cli revoke-active-tno-window --since <timestamp> [--until <timestamp>]
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--since` | yes | Start of the window, an ISO-8601 timestamp such as `2026-11-30T00:00:00Z`. A timestamp with no zone is read as UTC |
| `--until` | no | End of the window. Default: now. It must not be before `--since` |

For use after a suspected compromise of the API or worker. It finds every family in the zero-standing-key custody mode whose key was opened on the server inside the window, going by the `key_unwrap` rows of the audit log. For each of those families, in one transaction, it:

- revokes every personal access token and AI-assistant connector token that carries a wrapped copy of the family's standard key
- switches off every emergency-access grant and deletes its sealed key shares
- deletes the family's 72-hour recovery escrow
- writes a `security_alert` audit row with the reason `rotation_required`

It rotates no key and decrypts nothing: the family's keys and data stay as they were. The owners must create new tokens, switch emergency access on again and set up recovery again. Prints the window, `flagged_count` and `flagged_families` as JSON, and a reminder of the above on standard error.

### `create-canary`

```bash
python -m app.cli create-canary [--name <unit name>]
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--name` | no | The canary family's name. Default: a random ordinary surname |

Creates an unused family whose key the key service alerts on if anything ever unwraps it. Prints `{"canary_family_id": "<id>"}`. Add the id to `DM_KMS_CANARY_FAMILIES` on the `kms` container and restart it. Canaries work only with `DM_KMS_BACKEND=service`: with `local`, an attacker who holds the master key never needs to ask for an unwrap.

## Backup and restore

### `backup`

```bash
python -m app.cli backup --family <family id> [--out <file.zip>]
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--family` | yes | The family to back up |
| `--out` | no | Output path. Default: `dossiermd-backup-<family id>-<date>.zip` in the working directory |

Writes an encrypted `dossiermd.backup.v2` ZIP, or `dossiermd.backup.v3` for a zero-standing-key family. The command never decrypts anything, so it needs no recovery phrase: the file holds the stored ciphertext and the recovery-wrapped family keys. The format is in [Backup, archive and export formats](./file-formats.md#encrypted-backup-version-2).

### `restore`

```bash
python -m app.cli restore --in <backup file> [--recovery-code -|@<file>|'<24-word phrase>']
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--in` | yes | A `dossiermd.backup.v2` or `dossiermd.backup.v3` ZIP, or a legacy `dossiermd.backup.v1` JSON file |
| `--recovery-code` | no | The family's recovery phrase. `-` reads it from standard input and `@<file>` from a file; left out, the command asks for it without echo. A phrase typed on the command line lands in shell history and the process list |

Restores one family into this installation, with its original ids. A legacy family's data key is wrapped under this installation's master key; a version 3 backup is restored as a zero-standing-key family, with no master-key wrap. The family must not already exist here. After the rows are written, the command replays every recorded erasure and verifies the result; serving stays fenced until that completes.

Output on success: `restored family <id>` and a recovery-phrase notice on standard error, then a JSON summary of the erasure replay on standard output.

| Exit | Meaning |
| --- | --- |
| `2` | A legacy family's phrase fails its BIP39 checksum (a mistyped, missing or misordered word). Checked after the restore runner admits the file. A zero-standing-key family's phrase has no checksum: a wrong one exits `1` |
| `1` | `error: backup restore failed.` for any admission, validation, wrong-phrase or resource failure; `error: <message>` if the family was erased on this installation; `error: restore replay is incomplete; run reapply-erasures before serving`; or `error: restore gate is busy; stop traffic and retry` |

Restore admits the file in a separate, bounded restore-runner container before it touches the database, and it has no in-process fallback. It starts that container through a dedicated container engine socket, so run it on an operator host with the app installed, not inside the `api` or `worker` container. Set `DM_RESTORE_RUNNER_IMAGE` and `DM_RESTORE_SPOOL_DIR` first; see [Configuration settings](./configuration.md#backup-and-restore). On SQLite, restore refuses.

:::warning
Run restores with ingress stopped. Restore holds an exclusive recovery lock, and while it runs the API answers `503 restore_replay_pending` or `503 restore_gate_busy`.
:::

### `restore-status`

```bash
python -m app.cli restore-status
```

Prints the restore and replay markers as JSON: family ids, fixed states, timestamps, `last_error` and the ids of requests blocking verification. Exits `1` if any marker is unfinished. Read-only.

### `reapply-erasures`

```bash
python -m app.cli reapply-erasures [--restored-database]
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--restored-database` | no | Use after a raw database or point-in-time restore: fence and replay every restored family |

Replays every erasure recorded in the off-database erasure ledger, so a person or family deleted after the backup was taken stays deleted. Prints a JSON summary. If a replay leaves a family without an owner, it lists those family ids on standard error. Exits `1` if a restore replay is still incomplete or the gate is busy.

:::warning
Run it after any database restore, before you open traffic.
:::

### `erasure-ledger-index`

```bash
python -m app.cli erasure-ledger-index (--initialize | --rebuild | --status)
```

| Flag | Meaning |
| --- | --- |
| `--initialize` | Create the indexed erasure ledger, or convert an existing ledger, and verify it |
| `--rebuild` | Re-sync the database cache from every index page and verify it |
| `--status` | Show the verification state as JSON |

Exactly one flag is required. Exits `1` whenever the index is not verified complete and current, with a fixed message saying why: incomplete, history inconsistent (never restore the ledger with an older database) or storage unavailable.

### `regional-restore`

```bash
python -m app.cli regional-restore --custody-key <private key file> [--set <set id | latest>] [--verify-only]
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--custody-key` | yes | The custody private key (PEM) that opens the backup set |
| `--set` | no | A set id, or `latest` (the default): the newest complete set |
| `--verify-only` | no | A restore drill: restore into a scratch database and a scratch file directory |

Restores a whole installation from a regional backup set into an empty PostgreSQL database: it restores the dump, runs migrations, revokes restored sessions and grants, replays erasures, copies the files the restored rows still name and checks that every legacy family's key unwraps and its export builds, and that every zero-standing-key family's public keys verify. It prints the set id and date before it writes, and one summary line at the end. `--verify-only` requires `DM_BLOB_BACKEND=fs` with a scratch `DM_BLOB_FS_ROOT`, and sends no email.

Exits `2` if the key file cannot be read. Exits `1` on failure with `error: regional restore failed (<code>)`; unless the failure happened before any write, it adds `Drop the target database, recreate it empty, and run the command again.` If the restore completes but some families fail the final check, it lists them and exits `1`. The settings it reads are under [Whole-installation backups](./configuration.md#whole-installation-backups).

## Export and archive

### `export`

```bash
python -m app.cli export --family <family id> [--format json|fhir] [--out <file>] [--recovery-code -|@<file>|'<24 words>']
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--family` | yes | The family to export |
| `--format` | no | `json` (default, `dossiermd.export.v1`) or `fhir` (a FHIR R4 Bundle) |
| `--out` | no | Output path. Default: standard output |
| `--recovery-code` | for a family in the zero-standing-key custody mode | The family's 24-word recovery phrase, as for `archive`. Without it the command exits `2` before reading anything; a wrong phrase also exits `2` |

Writes a decrypted export of people, relationships, records and document metadata. It includes private (Tier 2) records and writes an audit entry. It carries no file bytes. See [Readable JSON export](./file-formats.md#readable-json-export).

:::danger
The output is plaintext health data. Store it as carefully as the database itself.
:::

### `archive`

```bash
python -m app.cli archive --family <family id> [--out <file.zip>] [--recovery-code -|@<file>|'<24 words>']
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--family` | yes | The family to archive |
| `--out` | no | Output path. Default: `dossiermd-archive-<family name>-<date>.zip` |
| `--recovery-code` | for a family in the zero-standing-key custody mode | The family's 24-word recovery phrase. The server holds no key for such a family, so the phrase is what opens it. Without it the command exits `2` |

Writes the portable archive: decrypted structured data, the original files, photos, a FHIR bundle and the offline viewer. It is built as the operator. The CLI does not add a passphrase. See [Portable archive](./file-formats.md#portable-archive).

:::danger
The archive is plaintext health data and original documents. Store it as carefully as the database itself.
:::

### `import-archive`

```bash
python -m app.cli import-archive --family <family id> --in <archive.zip> [--actor-email <email>]
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--family` | yes | The family to import into |
| `--in` | yes | A portable archive ZIP (not passphrase-wrapped) |
| `--actor-email` | when the archive creates people | An active login. People the archive creates count against that login's daily new-person allowance |

Imports an archive into an existing legacy family. The command has no way to take a key, so it cannot write into a zero-standing-key family; import from **Your data** in the web app instead (`DM_ARCHIVE_IMPORT_ENABLED`). The import adds to the family: everything gets new ids and is encrypted under the family's key, and nothing existing is overwritten. Prints the created counts as JSON. It works whether or not `DM_ARCHIVE_IMPORT_ENABLED` is set, and it does not check whether the archive was imported before.

## Erasure

### `erase`

```bash
python -m app.cli erase --scope family --family <family id> --reason <text>
python -m app.cli erase --scope person --member <person id> [--family <family id>] [--new-owner <user id>] --reason <text>
python -m app.cli erase --scope login --email <email> --reason <text>
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--scope` | yes | `family`, `person` or `login` |
| `--family` | for `family` | The family to erase. With `person`, an optional check that the person belongs to it |
| `--member` | for `person` | The person to erase |
| `--email` | for `login` | The login to erase |
| `--new-owner` | no, `person` only | The login that becomes owner when the erased person's login was the last owner |
| `--reason` | yes | An audit justification, 1 to 196 characters. Do not put personal data in it |

Erases through the same engine the apps use. It cuts access first (for a family, it destroys the family key), then runs the deletion and its side effects until no work is due. A person is erased with nothing kept. Prints `request_id`, per-table deletion `counts`, `pending_requests`, `pending_side_effects` and `ownerless_families` as JSON.

| Exit | Meaning |
| --- | --- |
| `2` | Invalid flags, an unavailable target, an erasure already requested, or a successor problem (sole login, last owner without `--new-owner`, an unverified successor) |
| `1` | Requests or side effects are still pending, and the worker finishes them; or an unexpected failure, printed as `error: <exception class>: erasure failed` |

:::danger
Erasure cannot be undone, and a restore of an older backup replays it. Check the ids before you run it.
:::

### `erase-closed-accounts`

```bash
python -m app.cli erase-closed-accounts [--dry-run]
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--dry-run` | no | Print only the eligible count and ids |

Queues erasure for accounts that were closed by their owner on an older release (an inactive login with an `account_close` audit entry and no erasure request). It ignores accounts an operator deactivated. Prints `{"count", "ids", "ownerless_families"}`. Run it once after upgrading from a release that closed accounts without erasing them.

### `purge-extension`

```bash
python -m app.cli purge-extension --name <module> [--confirm 'purge <module>']
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--name` | yes | The module name the instance once listed in `DM_EXTENSIONS` |
| `--confirm` | no | The phrase `purge <module>`. When omitted, the command asks for it |

Drops the tables that an extension created, on an instance that no longer loads it. The data in them is deleted and cannot be restored from this instance. The command refuses while the extension is still named in `DM_EXTENSIONS`, when no tables are recorded for that name, and when the phrase does not match. It never drops a table that belongs to the core. It writes one audit entry with the number of tables removed.

Each start records which tables a loaded extension owns. If a recorded extension is later missing while its tables exist, the API, the worker, its daily retention sweep and the `erase`, `erase-closed-accounts`, `restore` and `reapply-erasures` commands refuse to run in production, because erasure and retention would skip that data. Either list the extension in `DM_EXTENSIONS` again, or run this command.

## Operator accounts

Operators sign in to the console with a password and a passkey. These commands never print a password, an email address or an enrollment code. The one-use enrollment code goes into a new file instead. See [Create an operator account](../how-to/self-hosting/create-an-operator-account.md).

Common flags:

| Flag | Meaning |
| --- | --- |
| `--enrollment-file` | Path of a new file to receive the one-use passkey enrollment code. It is created exclusively with mode 0600, never overwritten, and symlinks are refused. Its directory must exist, be owned by the user running the command, and not be writable by group or others |
| `--password-file` | A file holding the password: a regular file you own with no group or other permissions, at most 4096 bytes. Without it, the command prompts twice. A password is never accepted as an argument |

On a refusal, these commands print `error: <fixed message>` and exit `1`, and they delete the enrollment file they created.

:::note
Inside the `api` or `worker` container, `/tmp` is writable by everyone, so the command refuses it as the enrollment file's directory. Create a private directory first, for example `docker compose exec worker sh -c 'mkdir -p -m 700 /tmp/operator'`, and write the file there.
:::

### `create-admin`

```bash
python -m app.cli create-admin --email <email> --enrollment-file <path> [--name <name>] [--password-file <path>]
python -m app.cli create-admin --email <email> --enrollment-file <path> --offline-recovery --reason-code operator_recovery [--role super_admin|admin|support] [--activate] [--name <name>] [--password-file <path>]
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--email` | yes | The operator's email |
| `--enrollment-file` | yes | See above |
| `--name` | no | Display name. Default: the email |
| `--password-file` | no | See above |
| `--role` | for a new operator under `--offline-recovery` | `super_admin`, `admin` or `support`. The first operator is always `super_admin`. In recovery, the stored role is kept unless this is given |
| `--activate` | no | With `--offline-recovery`: re-enable a deactivated operator |
| `--offline-recovery` | after the first operator exists | Audited provisioning of another operator, or recovery of an existing one |
| `--reason-code` | with `--offline-recovery` | `operator_recovery` |

The first run creates the first operator, once. After that, creating another operator or resetting an existing operator's password needs `--offline-recovery --reason-code operator_recovery`. Recovery ends all of that operator's sessions. The new password is screened against the password policy before anything is written. Prints `done; a one-use enrollment code was written to the enrollment file (valid <n> minutes)…` and the operator's role on standard error. If the operator already has a passkey, or stays deactivated (recovery without `--activate`), no code is issued and the command says so. The enrollment code is valid for 10 minutes.

### `issue-admin-enrollment`

```bash
python -m app.cli issue-admin-enrollment --admin-id <operator id> --enrollment-file <path>
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--admin-id` | yes | The operator's UUID |
| `--enrollment-file` | yes | See above |

Writes a one-use passkey enrollment code for an existing, active operator who has no passkey yet. Refuses an inactive operator, or one who already has a passkey: use `reset-admin-factor` for a lost passkey.

### `reset-admin-factor`

```bash
python -m app.cli reset-admin-factor --admin-id <operator id> --enrollment-file <path> --reason-code lost_factor
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--admin-id` | yes | The operator's UUID |
| `--enrollment-file` | yes | See above |
| `--reason-code` | yes | `lost_factor` |

The audited offline factor reset, for an active operator: it deletes the operator's passkeys, ends every session, challenge and step-up receipt, records a notice and an audit entry, and writes a new enrollment code. There is no email, authenticator-app or password-only recovery for operators.

### `invalidate-operator-auth`

```bash
python -m app.cli invalidate-operator-auth --after-db-restore
```

After a whole-database restore only: revokes the restored operator sessions, step-up receipts, challenges and enrollment codes. Passkeys are kept. The flag is required. Run it before `reapply-erasures`. Idempotent; prints the number of operators affected on standard error.

### `grant-admin`

```bash
python -m app.cli grant-admin --email <email> [--revoke]
```

Sets or clears the legacy `is_superuser` flag on a patient login. The operator console does not use this flag; it has its own accounts. Kept for compatibility, and grants no access: use [`create-admin`](#create-admin) for the console. The address is matched lower-case. Prints `set the legacy is_superuser flag for <email>…` or `cleared …`, or `no user with email <email>`.

## Security operations

```bash
python -m app.cli secops <subcommand> [flags]
```

The security operations console's actions, for when the console is out of reach. Each runs through the console's own service functions and is audited as `worker:cli`. Output names records by id only. The actions `test-alert`, `block`, `unblock`, `secure-account` and `revoke-token` refuse while `DM_SECOPS_ENABLED` is off. A refusal prints its code and exits `1`.

| Subcommand | Flags | Does |
| --- | --- | --- |
| `status` | `[--json]` | Shows whether security operations are on, the detection tick's age, the open critical and high alerts, and each sensor's state. Exits `1` when security operations are on and the tick is stale or has never run |
| `test-alert` | `[--severity critical\|high]` (default `critical`) | Raises a test alert to prove delivery works. Refuses with `test_alert_active` while an earlier test alert is still open |
| `block` | `--level network\|coarse`, one of `--network-key <64 hex>` or `--ip <address>`, `--duration 1h\|24h\|7d`, `[--alert-id <id>]` | Refuses a network for a limited time. An `--ip` is hashed at the chosen level and not stored. A network key comes from an entity panel at the same level |
| `unblock` | `--id <block id>` | Lifts a block |
| `secure-account` | one of `--email` or `--user-id` | Ends every session, token and passkey of an account and invalidates its password, then emails the account owner a notice |
| `revoke-token` | `--token-id <id>` | Revokes one API token and emails its owner a notice |
| `subject-report` | one of `--email` or `--user-id`, `--out <path>` | Writes what monitoring holds on one person, as counts only, to a new file with mode 0600. Refuses with `out_exists` if the path exists |
| `after-restore` | none | After a database restore: pauses notifications for one hour and lists the active blocks and mutes. Runs whether or not security operations are on |

An `--email` is hashed for matching and never printed.

## Catalogues

These commands bulk-load public reference data into the local catalogues, so food search, barcode lookup and coded-condition search never call an outside service. Each updates the import status shown in the operator console and prints a result summary (`seen`, `imported`, `skipped`) on standard error. `--file` accepts a local path or an `http(s)` URL; a URL is downloaded without following redirects.

| Command | `--file` | Other flags |
| --- | --- | --- |
| `import-off` | An Open Food Facts export, `.csv[.gz]` or `.jsonl[.gz]` | `--max <n>` caps the number imported (for testing); `--allow-no-nutrition` keeps foods with no calories |
| `import-usda` | A USDA FoodData Central release `.zip`, `.json[.gz]` or `.jsonl` | `--max`, `--allow-no-nutrition` |
| `import-icd10` | A CMS ICD-10-CM codes file, `icd10cm-codes-YYYY.txt[.gz]` | `--max` |
| `import-snomed` | A SNOMED CT RF2 Description file, `sct2_Description_*.txt[.gz]` | `--max` |
| `import-loinc` | A LOINC release `.zip` or `Loinc.csv` | `--max` |
| `import-dsld` | An NIH Dietary Supplement Label Database dump (`.json`, `.jsonl[.gz]` or `.zip`) | `--max` |

`--file` is required for all six. SNOMED CT and LOINC are licensed; you supply your own release. If an import fails, the error is recorded for the console and the command raises.

## Data maintenance

### `migrate`

```bash
python -m app.cli migrate
```

Brings the database schema to the newest version: it runs `alembic upgrade head` for the core, then the migrations of each extension named in `DM_EXTENSIONS`, each in its own version table. With no extension it does the same as `alembic upgrade head`.

### `reindex`

```bash
python -m app.cli reindex --family <family id> [--full]
```

Rebuilds one legacy family's assistant retrieval index. The command has no way to take a key, so it cannot open a zero-standing-key family. `--full` embeds every eligible record and document again, which is needed after a change of embedding model or a data-key rotation; without it, only changed items are processed. Private (Tier 2) content is never indexed. Prints `{"family", "full", "chunks"}`.

### `compact`

```bash
python -m app.cli compact [--family <family id>] [--mode shadow|on]
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--family` | no | One family. Default: every family with readings to pack |
| `--mode` | no | Override `DM_MEASUREMENT_COMPACTION` for this run |

Packs device and health-app readings older than `DM_MEASUREMENT_COMPACT_AFTER_DAYS` into encrypted day chunks now, instead of waiting for the nightly job. `shadow` runs the whole pipeline and commits only audit entries. Each run packs up to `DM_MEASUREMENT_COMPACT_MAX_GROUPS` groups per family; run it again to continue. Prints the mode and per-family `groups`, `rows_packed` and `chunks_written`. If the mode is `off` and no `--mode` is given, it prints a notice and does nothing. The command has no way to take a key, so it cannot pack a zero-standing-key family's readings.

### `backfill-rollups`

```bash
python -m app.cli backfill-rollups [--family <family id>] [--since YYYY-MM-DD] [--pace-ms <ms>] [--max-families <n>]
```

| Flag | Meaning |
| --- | --- |
| `--family` | One family. Default: families whose rollup cache is missing or out of date |
| `--since` | Resume from this date |
| `--pace-ms` | Pause between windows. Default: `DM_ROLLUP_BACKFILL_PACE_MS` |
| `--max-families` | Cap on families per run. Default: `DM_ROLLUP_BACKFILL_MAX_FAMILIES` |

Rebuilds the hourly and daily measurement rollups that wide charts read. Needed after a backup restore, an archive import or a bulk seed; until it runs, charts fall back to raw readings. Resumable and safe to rerun. Prints the number of days rebuilt per family.

### `backfill-measurement-canonical`

```bash
python -m app.cli backfill-measurement-canonical [--family <family id>] [--batch-size <1-500>]
```

Repairs the canonical values stored beside each original measurement and rebuilds the rollups. `--family` retries one family, including a paused repair. `--batch-size` defaults to 500. Prints per-family results and exits `1` unless every family is complete with nothing pending.

### `backfill-sleep-semantics`

```bash
python -m app.cli backfill-sleep-semantics [--family <family id>] [--batch-size <1-500>]
```

Repairs the provenance of sleep entries written by older releases. Resumable. Prints one JSON line per family; a failed family prints `{"family", "error": "sleep_semantics_repair_failed"}`.

### `backfill-condition-catalog`

```bash
python -m app.cli backfill-condition-catalog [--family <family id>] [--batch-size <1-200>] [--status-only]
```

Repairs the catalogue coding of older records where the match is exact, and keeps unresolved records as they are. `--status-only` prints the counts without repairing. Exits `1` on failure, a busy family or incomplete counts, and `2` when unresolved records remain.

### `backfill-shared-parents`

```bash
python -m app.cli backfill-shared-parents [--family <family id>]
```

Adds missing shared-parent edges between full siblings in the family tree. Idempotent. Prints the number of edges added per family and in total.

### `rescan`

```bash
python -m app.cli rescan (--family <family id> | --all)
```

Queues every stored file with scan state `not_scanned` for a malware scan. Those files become `pending`, and cannot be downloaded until the worker scans them. Prints `{"family", "queued"}`. If some files were busy, it adds `"complete": false` and exits `2`; run it again.

### `repair-audit-log`

```bash
python -m app.cli repair-audit-log [--batch-size <1-500>] [--max-batches <1-10>] [--status]
```

Minimises legacy audit rows in bounded batches (default 500 rows, at most 10 batches per run), with a checkpoint so it resumes. `--status` prints the checkpoint and the pending count. Prints `status` (`progress`, `complete` or `busy`), `processed` and the cursor. Exits `2` when busy and `1` on failure.

## Email in

### `ingest-mail`

```bash
python -m app.cli ingest-mail --to <address> [--in <message.eml>]
```

| Flag | Required | Meaning |
| --- | --- | --- |
| `--to` | yes | The DossierMD forwarding address the message was sent to |
| `--in` | no | The raw message file. Default: standard input |

Feeds one raw email into Email in, for example from a mail server's pipe transport. A message larger than `DM_INBOUND_MAX_MB` is dropped. Prints `accepted=<n> duplicates=<n> dropped=<n>`; if nothing was stored, standard error suggests checking `DM_INBOUND_ADDRESS_DOMAIN`, the address and the `email_in` flag. See [Accept forwarded email](../how-to/self-hosting/enable-email-in.md).

## Upgrade maintenance

These two commands are steps in specific release upgrades, run with ingress closed. Run them only when a release's upgrade notes say so.

| Command | Flags | Does |
| --- | --- | --- |
| `expire-invite-proofs` | `[--batch <1-500>]` (default 500) | Expires pending invitation proofs in batches. Prints the total |
| `repair-authority` | `--phase actors\|bridges\|assistant`, `[--batch-size <1-500>]` (default 500) | Repairs authority records written by older releases, one phase at a time. Prints `state`, `stage`, `scanned`, `invalidated` and `busy`; exits `1` unless the phase completes |

## Related pages

- [Configuration settings](./configuration.md)
- [Backup, archive and export formats](./file-formats.md)
- [Back up and restore](../how-to/self-hosting/back-up-and-restore.md)
- [Troubleshooting](../how-to/self-hosting/troubleshooting.md)
