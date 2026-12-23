---
title: "Check the security claims yourself"
sidebar_label: "Verify the security claims"
sidebar_position: 5
description: "On a local DossierMD install, look at the database, the audit log and Docker's networks to check what the security pages claim about encryption, context binding, private items, hashed tokens and AI egress."
---

# Check the security claims yourself

In this tutorial you test the main claims of the [security section](../explanation/security/index.md)
against a running installation, with your own eyes: you read the database with `psql`, run one short
script inside the worker container, and look at how Docker connects the containers. It is written for
security reviewers and auditors, and it takes about 40 minutes.

You need the stack from [Run DossierMD on your computer](run-locally.md), with one account, at
least one weight reading, and the recovery phrase you saved there. Use a test installation: some
steps print decrypted test data to your terminal, and two of them put the recovery phrase on a
command line.

That stack runs with `DM_TNO_MODE=enforce`, so your family is a
[zero-standing-key family](../explanation/security/encryption-model.md#zero-standing-key-families).
The expected results below are for that custody mode.

:::note[Every command here runs with the operator's access]
The commands below use shell access to the server, which is the operator's level of access. The
server stores no key that opens your family, so the steps that decrypt need your recovery phrase.
An operator who controls the server can still change the software to keep a key when your browser
next sends one (see the [threat model](../explanation/security/threat-model.md)). This tutorial
shows how data is stored, who reads it and what is recorded. It does not show that an operator
cannot read it.
:::

## Add two test notes

The steps below search for a word that appears nowhere else, so you can tell whether it is stored
in readable form.

1. Open `http://localhost:7401/history` in your browser.

   The **Medical history** page opens.

2. Select **Add record**.

   A dialog opens with the title **Add a record for** followed by your name.

3. In **Type**, choose **Note**.

4. In **Title**, type `Quokka open note`.

5. Select **Save record**.

   The dialog closes and **Record saved** appears.

6. Select **Add record** again, choose **Note**, and type `Quokka private note` in **Title**.

7. Open **Hereditary & privacy** and turn on **Keep private**.

8. Select **Save record**.

   You now have two notes. The second one is marked "Keep private".

9. Find your family's id:

   ```bash
   docker compose exec db psql -U dossiermd -d dossiermd -c "SELECT id, name FROM families;"
   ```

   You see the name you gave your family's space and its id. The steps below call it
   `<family-id>`. If you followed [the backup tutorial](first-backup-and-restore.md), use the id
   of the family you are signed in to now.

## Check what the database stores in plain text

**The claim:** medical content is encrypted under the family's key, and operational metadata is
plain text ([what is encrypted, and what is not](../explanation/security/encryption-model.md#what-is-encrypted-and-what-is-not)).

1. Show the people in the database:

   ```bash
   docker compose exec db psql -U dossiermd -d dossiermd \
     -c "SELECT display_name, birth_year, sex FROM family_members;"
   ```

   The `display_name` column is empty. In a zero-standing-key family a person's name is stored
   encrypted, in `display_name_ciphertext`. The birth year and sex are plain text.

2. Show the two notes:

   ```bash
   docker compose exec db psql -U dossiermd -d dossiermd -c "SELECT record_type, exclude_from_processing, length(title_ciphertext) AS bytes, encode(substring(title_ciphertext from 1 for 13), 'hex') AS first_13_bytes FROM medical_records;"
   ```

   You see something like this:

   ```text
    record_type | exclude_from_processing | bytes |       first_13_bytes
   -------------+-------------------------+-------+----------------------------
    note        | f                       |    48 | 21010001865276cda1d1f9139c
    note        | t                       |    51 | 21020001926159c93219e398a4
   ```

   The record type and the private flag are readable. The title is not. Each title is 32 bytes
   longer than its text (16 and 19 characters): one version byte, `21`, one byte that names the
   key (`01` for the standard key, `02` for the private key), a two-byte key epoch, then a
   12-byte random nonce, the ciphertext and a 16-byte authentication tag
   ([`FamilyCipher.encrypt`](gh:app/security/envelope.py#FamilyCipher.encrypt)). Your hex values differ
   after the first four bytes, because the nonce is random.

3. Show your weight reading:

   ```bash
   docker compose exec db psql -U dossiermd -d dossiermd -c "SELECT metric_type, unit, measured_at, encode(substring(value_ciphertext from 1 for 1), 'hex') AS version FROM measurements;"
   ```

   You see `weight`, the unit and the time in readable text, and `21` as the first byte of the
   value. The number you entered is not in the row.

4. Search a full dump of the database for the word in the titles:

   ```bash
   docker compose exec -T db pg_dump -U dossiermd dossiermd | grep -c Quokka
   ```

   You see `0`. Neither title, private or not, appears anywhere in the database in readable form.

5. Search the same dump for your name. Replace `Your Name` with the name you signed up with:

   ```bash
   docker compose exec -T db pg_dump -U dossiermd dossiermd | grep -c 'Your Name'
   ```

   You see a number greater than `0`. The person record's name is encrypted, but your login's
   display name (`users.display_name`) is plain text.

6. Show the family's key row:

   ```bash
   docker compose exec db psql -U dossiermd -d dossiermd -c "SELECT custody_mode, length(wrapped_dek) AS master_wrap, length(pub_vault) AS public_key, recovery_wrapped_dek IS NOT NULL AS recovery_wrap FROM family_keys;"
   ```

   You see `tno_v3 | 0 | 1216 | t`. There is no copy of the family's keys wrapped by the master
   key. The row holds the family's public key, which lets the server add data it cannot read
   back, and a copy of the keys wrapped by a key derived from the recovery phrase.

   ```bash
   docker compose exec db psql -U dossiermd -d dossiermd -c "SELECT user_id, length(wrapped_vk) AS wrapped_keys FROM family_member_keys;"
   ```

   You see one row for your login: its own copy of the family's keys, wrapped so that only a
   device signed in to that login can open it.

7. Check which container holds the master key:

   ```bash
   docker compose exec api sh -c 'echo "api: [$DM_MASTER_KEY]"'
   docker compose exec worker sh -c 'echo "worker: [$DM_MASTER_KEY]"'
   docker compose exec kms sh -c 'echo "kms: ${#DM_MASTER_KEY} characters"'
   ```

   You see `api: []` and `worker: []`: the API and the worker have no master key. The `kms`
   container prints the length of its key, `44 characters` if you generated it as in the first
   tutorial. With `DM_TNO_MODE=enforce` the `kms` container refuses to wrap or unwrap a family's
   data key for anyone.

## Check that ciphertext opens only in its own row and family

**The claim:** each ciphertext is bound to its family and its row, so a copy moved anywhere else
does not decrypt ([context binding](../explanation/security/encryption-model.md#context-binding-with-associated-data)).

The script below opens your family's keys through `open_family_cipher`, the same audited function
the application uses, as a worker named `verify-tutorial`. The server has no key for the family,
so the script takes your recovery phrase from an environment variable and opens the keys with it,
as the `export` command does. It then decrypts the title of one note three ways. It changes no
data.

1. In the folder where you run `docker compose`, create a file named `check_binding.py` with this
   content:

   ```python
   import asyncio
   import os
   import uuid

   from cryptography.exceptions import InvalidTag
   from sqlalchemy import select

   import app.models  # noqa: F401
   from app.cli import _operator_tno_bundle
   from app.db import SessionLocal
   from app.models.record import MedicalRecord
   from app.security.boundary import open_family_cipher
   from app.security.grant_context import with_vault_bundle
   from app.security.principal import Principal


   def attempt(label, cipher, record, context):
       try:
           text = cipher.decrypt_str(record.title_ciphertext, context=context, expected=True)
           print(f"{label}: {text}")
       except InvalidTag:
           print(f"{label}: InvalidTag (refused)")


   async def main():
       async with SessionLocal() as session:
           a, b = (await session.scalars(select(MedicalRecord).limit(2))).all()
           keys = await _operator_tno_bundle(
               session, a.family_id, os.environ["RECOVERY_PHRASE"], what="this check"
           )
           with with_vault_bundle(keys):
               async with open_family_cipher(
                   session,
                   a.family_id,
                   Principal.worker("verify-tutorial"),
                   reason="tutorial",
                   for_write=False,
               ) as cipher:
                   attempt("own row      ", cipher, a, a.aad_context())
                   attempt("other row    ", cipher, a, b.aad_context())
                   own_family = cipher.family_id
                   cipher.family_id = str(uuid.uuid4())
                   attempt("other family ", cipher, a, a.aad_context())
                   cipher.family_id = own_family
           await session.commit()


   asyncio.run(main())
   ```

2. Run it inside the worker container, with your recovery phrase in place of the placeholder:

   ```bash
   docker compose exec -T -e RECOVERY_PHRASE='<your 24 words>' worker python - < check_binding.py
   ```

   You see:

   ```text
   own row      : Quokka open note
   other row    : InvalidTag (refused)
   other family : InvalidTag (refused)
   ```

   The first line can show `Quokka private note` instead: the script takes the first two records the
   database returns.

The first attempt uses the note's own context, `record:<its id>`, and succeeds. The second attempt
uses the right key but the other note's context, as if the ciphertext had been copied into the other
row. AES-GCM refuses it. The third attempt uses the right key and the right row, but a different
family id. Application code never does this; the script does it to show that the family id is part of
what is authenticated. AES-GCM refuses it too.

A private note decrypts inside this script because the recovery phrase opens both of the family's
keys. The private note is encrypted under the private key, as the `02` byte in the earlier step
showed. An access token, a connector and most background jobs are given the standard key only.

## Check that the family's own export marks private items

**The claim:** a private item is never indexed for search, so no assistant answer can draw on it,
while the family's own export still includes it, with its flag
([the rule every egress path follows](../explanation/security/data-tiers.md#the-rule-every-egress-path-follows)).

On this stack you can check the second half. `python -m app.cli reindex` has no way to take a key,
so it cannot open a zero-standing-key family, and the worker indexes such a family only with a
ticket that a document-parsing job leaves for it. The
[security claims index](../reference/security-claims.md) names the tests that pin the indexing rule.

1. Make a readable export of the family and show the titles and flags:


   ```bash
   docker compose exec worker python -m app.cli export --family <family-id> --format json \
     --recovery-code '<your 24 words>' \
     | grep -E '"title"|"excluded_from_processing"'
   ```

   You see both notes:

   ```text
         "title": "Quokka open note",
         "excluded_from_processing": false,
         "title": "Quokka private note",
         "excluded_from_processing": true,
   ```

The export is the family taking its own data, so it includes private items and marks them. Without
`--recovery-code` the command stops with `error: --recovery-code is required`. The [data tier reference](../reference/data-tiers.md)
lists what every path does.

## Check the audit trail

**The claim:** every opening of a family key is recorded with the principal that opened it and the
family, and the record does not keep the caller's reason
([the single plaintext boundary](../explanation/security/encryption-model.md#the-single-plaintext-boundary)).

1. Show the most recent key openings:

   ```bash
   docker compose exec db psql -U dossiermd -d dossiermd -c "SELECT created_at, actor_type, actor_id, reason FROM audit_logs WHERE action = 'key_unwrap' ORDER BY created_at DESC LIMIT 6;"
   ```

   The newest rows are the reads you made in this tutorial, newest first. The `created_at`
   column is left out here:

   ```text
    actor_type |    actor_id     |      reason
   ------------+-----------------+------------------
    worker     | cli             | Action recorded.
    worker     | verify-tutorial | Action recorded.
   ```

   `cli` is the export and `verify-tutorial` is your script.
   Rows with `actor_type` `user` come from your browser. Some can appear between these if a page
   was open while you ran the commands.

2. Show your login's id:

   ```bash
   docker compose exec db psql -U dossiermd -d dossiermd -c "SELECT id, email FROM users;"
   ```

3. In the browser, open **Measurements**, then run the query from step 1 again.

   A new row is at the top, with `actor_type` `user`, your login's id as `actor_id`, and a reason
   such as `2 key unwraps`.

Each worker passes its own reason when it opens a key: the export passes `user data export`, and your
script passed `tutorial`. The log stores the fixed text `Action recorded.` instead. Within one web
request, the openings of one family by one person fold into a single row that carries the count. A row
says who opened which family's key and when. It does not say which records were read.

## Check that link tokens are stored as hashes

**The claim:** the server stores only the SHA-256 digest of a link token, so a copy of the database
yields no working links ([how tokens are stored](../explanation/security/sharing-and-links.md#how-tokens-are-stored)).
A password-reset link is the quickest link to make on a local install.

:::warning[The reset link works for 30 minutes]
Anyone who has the link can start a password reset for the account until it expires. Use this step only
on a test installation, and do not paste the link anywhere else.
:::

1. Open a private browser window and go to `http://localhost:7401/forgot`.

   The **Reset your password** page opens.

2. Type your account's email address and select **Send reset link**.

   The page says that if an account exists for that address, a reset link was sent.

3. In a terminal, find the link in the API log:

   ```bash
   docker compose logs api | grep 'reset#token='
   ```

   You see a line like `http://localhost:7401/reset#token=eyJ…`. The token is in the URL fragment,
   after `#`, which a browser never sends to a server.

4. Copy everything after `token=` and compute its SHA-256 digest. Replace `PASTE-THE-TOKEN` with it:

   ```bash
   printf '%s' 'PASTE-THE-TOKEN' | sha256sum
   ```

   You see 64 hexadecimal characters followed by `-`. On macOS, use `shasum -a 256` instead of
   `sha256sum`.

5. Show what the database stored for the link:

   ```bash
   docker compose exec db psql -U dossiermd -d dossiermd -c "SELECT token_hash, expires_at, consumed_at FROM password_reset_authorities ORDER BY issued_at DESC LIMIT 1;"
   ```

   `token_hash` is the same 64 characters as your digest, `expires_at` is 30 minutes after you asked,
   and `consumed_at` is empty. The token itself is not in the database.

6. Close the private window without opening the link.

Share links for documents and reports, and invitations, are stored the same way.

## Check what the AI containers can reach

**The claim:** on a default install every model runs inside the deployment, and the containers that
receive decrypted text for the models have no route out
([where the models run](../explanation/security/ai-and-data-egress.md#where-the-models-run)).

1. List the stack's internal networks:

   ```bash
   docker network ls --filter name=_internal --format '{{.Name}} {{.Internal}}'
   ```

   You see five networks, each followed by `true`: `ai_internal`, `data_internal`,
   `kms_internal`, `recovery_cancel_internal` and `recovery_hsm_internal`, prefixed with your
   folder's name, for example `dossiermd_ai_internal true`. A Docker
   network marked internal has no route to anything outside it.

2. Show which networks the model and key containers join:

   ```bash
   docker inspect --format '{{.Name}}: {{range $name, $_ := .NetworkSettings.Networks}}{{$name}} {{end}}' \
     $(docker compose ps -q ai ollama kms)
   ```

   You see `ai` and `ollama` on the `ai_internal` network only, and `kms` on the `kms_internal`
   network only.

3. Try to reach a website from the `ai` container:

   ```bash
   docker compose exec ai python -c "import urllib.request; urllib.request.urlopen('https://example.com', timeout=5)"
   ```

   The command fails. The last line of the error is
   `urllib.error.URLError: <urlopen error [Errno -3] Temporary failure in name resolution>`.

4. Try to reach an internet address directly, without a name lookup:

   ```bash
   docker compose exec ai python -c "import socket; socket.create_connection(('1.1.1.1', 443), timeout=5)"
   ```

   The command fails with `OSError: [Errno 101] Network is unreachable`.

5. Check the application setting that controls external AI providers:

   ```bash
   docker compose exec api python -c "from app.config import get_settings; print(get_settings().ai_external_enabled)"
   ```

   You see `False`. While it is `False`, the API sends no record excerpts to a provider outside the
   deployment.

The network rule is the control the application cannot undo; the setting is an application control on
top of it. The `api` and `worker` containers do have a route out, on the default network, because
they send email and talk to the services a person connects. This step does not show what they send.
[Data protection facts](../reference/data-protection-facts.md) lists every outside destination the
software can contact, and [AI features and where data goes](../explanation/security/ai-and-data-egress.md)
describes what leaves when an operator turns external AI on.

## Clean up

1. Delete `check_binding.py`.

2. Leave the two notes, or remove the whole test installation with `docker compose down -v` as in the
   first tutorial.

   The reset link expires on its own after 30 minutes. The audit rows stay, as they would on a real
   server.

## Next steps

- The [security claims index](../reference/security-claims.md) lists every guarantee in the security
  section, the code that implements it and the test that pins it, including the ones no test pins.
- [Threat model and design limits](../explanation/security/threat-model.md) states what each kind of
  attacker can and cannot read.
- [The encryption model](../explanation/security/encryption-model.md) explains the keys and formats
  you looked at here.
