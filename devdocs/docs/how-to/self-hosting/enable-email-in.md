---
title: "Accept forwarded email"
sidebar_label: "Email in"
sidebar_position: 12
description: "Let people forward clinic letters, lab results and appointment emails to a private address, by polling a mailbox you already have."
---

# Accept forwarded email

Email in gives each person with write access to a family a private forwarding address. Mail sent
to it lands in their **Inbox** in DossierMD. They check each email and file it: the email and the
attachments they keep become documents, and appointments go into the calendar. Nothing reaches the
record until they confirm it.

This guide sets it up on a self-hosted installation by polling a mailbox you already own over
IMAPS. DossierMD treats every incoming email as hostile input. [ADR-0037](/adr/0037-email-in)
records the design, and the code is in [`app/services/inbound_mail/`](gh:app/services/inbound_mail/).

:::note[Filing attachments needs the parser runner]
Filing an email's attachments as documents goes through the isolated parser runner, which
`compose.selfhost.yml` starts and the development file does not. Without it, emails arrive and
show in the Inbox, but filing attachments answers "Document processing is unavailable. Please try
again."
:::

## How addresses work

DossierMD uses plus-addressing on your mailbox. If the mailbox is `health@example.com`, each
person gets an address such as `health+maya-7k3q9x2mhd4w@example.com`. Your mail provider delivers
all of them to `health@example.com`. The worker checks the mailbox every minute, stores each new
message, and then deletes it or moves it to a folder. Mail sent to the bare
`health@example.com` is ignored and cleaned up the same way.

For a [zero-standing-key family](../../explanation/security/encryption-model.md#zero-standing-key-families),
the worker has no key when mail arrives. It encrypts the message to the family's public key, and
the server can read it again only once a member's app next sends its keys.

## Before you start

You need:

- A mailbox that supports IMAPS on port 993 and plus-addressing. A dedicated mailbox is best,
  because DossierMD deletes or moves what it reads.
- An app password for that mailbox, not your main password.
- A mail server that supports UIDPLUS, if you want DossierMD to delete mail, or MOVE, if you want
  it to move mail to a folder.
- A privacy statement, published at an HTTPS address, that says who processes forwarded mail and
  for how long they keep it.
- An operator account for the console.

## 1. Point DossierMD at the mailbox

1. In `.env`, set the mailbox:

   ```ini
   DM_INBOUND_ADDRESS_DOMAIN=example.com
   DM_INBOUND_LOCAL_PREFIX=health+
   DM_INBOUND_IMAP_HOST=imap.example.com
   DM_INBOUND_IMAP_PORT=993
   DM_INBOUND_IMAP_USER=health@example.com
   DM_INBOUND_IMAP_PASSWORD='<app password>'
   DM_INBOUND_IMAP_FOLDER=INBOX
   DM_INBOUND_IMAP_AFTER=delete
   ```

   `DM_INBOUND_LOCAL_PREFIX` is the mailbox's local part followed by `+`. For
   `DM_INBOUND_IMAP_AFTER`, use `delete` or `move:<folder>`, such as `move:DossierMD/Processed`.

## 2. Describe who processes the mail

Nobody can turn Email in on until the installation states, in full, who handles forwarded mail.
Each person sees this statement and agrees to it before they get an address. If any value is
missing or invalid, Email in stays off. It does not fail to start.

1. In `.env`, add the processing statement:

   ```ini
   DM_DEPLOYMENT_REGION=eu
   DM_INBOUND_PROCESSOR_ID=example-mail
   DM_INBOUND_PROCESSING_REGION=eu
   DM_INBOUND_PROVIDER_RETENTION_DAYS=30
   DM_INBOUND_PROCESSOR_POLICY_VERSION=2026-11-19
   DM_INBOUND_PROCESSOR_ROUTE_ID=imap:home-mailbox
   DM_INBOUND_PROCESSOR_PRIVACY_URL=https://example.com/privacy#email-in
   DM_INBOUND_PROCESSOR_DISCLOSURE='Forwarded emails go to our family mailbox at Example Mail in the EU before they reach DossierMD. Example Mail keeps its own copy for up to 30 days. Turning Email in off here does not delete that copy.'
   ```

   | Setting | What to put |
   | --- | --- |
   | `DM_DEPLOYMENT_REGION` | Optional: your own short name for where your installation keeps its data, such as `eu` or `home`. It is part of the statement people agree to. |
   | `DM_INBOUND_PROCESSOR_ID` | The name of the company that hosts the mailbox. |
   | `DM_INBOUND_PROCESSING_REGION` | Where that company processes the mail. |
   | `DM_INBOUND_PROVIDER_RETENTION_DAYS` | How many days the provider keeps its own copy, as a whole number. |
   | `DM_INBOUND_PROCESSOR_POLICY_VERSION` | A version for the whole statement. Change it whenever any of these values changes. |
   | `DM_INBOUND_PROCESSOR_ROUTE_ID` | `imap:` followed by a name you choose, using letters, digits, `-` and `_`. |
   | `DM_INBOUND_PROCESSOR_PRIVACY_URL` | Your published privacy statement. It must use HTTPS. |
   | `DM_INBOUND_PROCESSOR_DISCLOSURE` | The text each person agrees to, up to 2,000 characters. Describe your real setup. |

2. Apply the settings to the API and the worker:

   ```bash
   docker compose up -d
   ```

When you change any of these values later, change `DM_INBOUND_PROCESSOR_POLICY_VERSION` too.
Everyone then agrees again, and gets a new address.

## 3. Switch the feature on

1. Sign in to the operator console and open **Feature flags**.

2. Turn on `email_in`, for everyone or for the people you choose.

## 4. Get an address

Each person does this for themselves.

1. In the web app, open **Settings → Email in**.

2. Read the statement, tick the agreement and select **Agree and turn on Email-in**.

   The page shows the person's private forwarding address.

3. Add the senders you trust, such as your clinic's address.

   Mail from an unknown sender, or from a sender whose signature does not check out, waits under
   **From an unknown sender** until the person accepts it.

4. Forward a test email to the address.

   Within about a minute it appears in the person's **Inbox**.

## Check that mail arrives

In the operator console, open **Email in**. It shows, for the whole installation:

- when the last email arrived through each entry point
- how many emails arrived in the last 24 hours and 7 days, by the status they have now
- how many emails and attachments were dropped, by reason
- whether the malware scanner passed its limits check, and when that last ran.

The page holds counts, times and fixed reasons. It never shows an address, a sender, a subject or
which family an email belongs to. An email that is delivered again, for example because it was
refused as too large, is counted again. These
are not in the drop counts:

- attachments of emails marked `#private`, and attachments of held emails until they are accepted
- mail dropped by the command-line entry point
- messages that DossierMD cannot read at all, and mail that the Postmark webhook
  refuses while the `email_in` flag is off
- drops that happened while Redis was down.

## If nothing arrives

- Open **Email in** in the console. If the last IMAP email is old, the problem is before DossierMD
  accepts the mail: work through the checks below. If emails are dropped, the reason is there.
- Check that the worker is running: `docker compose ps worker`.
- Check the IMAP settings: port 993, the app password, the folder name, and that your provider
  delivers plus-addresses to the mailbox.
- Check that your server supports UIDPLUS for `delete`, or MOVE for `move:<folder>`. Without it,
  the worker logs a configuration warning and backs off.
- Check that the `email_in` flag is on for that person.
- Mail over `DM_INBOUND_MAX_MB` (35 MB) is marked as read and left in the mailbox.

DossierMD drops some mail on purpose and sends no bounce: an unknown or turned-off address, more
than 50 messages to one address in a day, or more than 200 unfiled items in a family.

## Without a mailbox: pipe mail from your own mail server

If you run your own mail server, you can skip IMAP and hand each message to the command line:

```bash
docker compose exec -T worker python -m app.cli ingest-mail --to <address> < message.eml
```

It prints `accepted=<n> duplicates=<n> dropped=<n>` and exits 0, including when it dropped a
message on purpose. It exits with an error only when it could not run, so your mail server should
then retry. Set `DM_INBOUND_PROCESSOR_ROUTE_ID` to `cli:` followed by a name, and leave the IMAP
settings empty.

## Malware scanning of attachments

If you [turned on malware scanning](enable-malware-scanning.md), every attachment is scanned
before anyone can file it. While ClamAV cannot be reached, processing waits and is retried. An
attachment that ClamAV cannot finish scanning is dropped and shown as not scanned. Without
scanning, attachments are not scanned at all.

DossierMD also checks that ClamAV runs with the size limits it needs. If that check fails, every
attachment is dropped, and the console's **Email in** page shows a warning. Recreate the scanner
so that it starts with the shipped limits:

```bash
docker compose up -d --force-recreate clamav
```

## Appointment suggestions

DossierMD reads calendar invitations (`.ics` attachments) without any AI. To also suggest
appointments from the text of ordinary emails, it needs a chat model. See [Turn on the AI
features](enable-ai-features.md). Held emails and emails marked `#private` are never read by a
model.
