---
title: "ADR-0037: Forwarded email is accepted, and treated as hostile input"
sidebar_label: "0037: Email in"
sidebar_position: 37
sidebar_custom_props:
  area: "Health data"
description: Why DossierMD accepts forwarded email into a family's inbox, and how it treats that mail as hostile input.
---

# ADR-0037: Forwarded email is accepted, and treated as hostile input

- **Status:** Accepted
- **Date:** 2026-10-05
- **Deciders:** Project maintainers

## Context

A great deal of medical information reaches people by email: lab results from a clinic
portal, letters as PDF attachments, appointment confirmations with calendar invites.
Getting those into DossierMD meant downloading each attachment and uploading it again, on
the right person, by hand. People asked to forward the email instead.

Email is also the most attacker-friendly input there is. Anyone on the internet can send
mail to an address. A message can carry nested MIME structures, archives inside archives,
executables named as PDFs, tracking pixels, remote images, forged senders and links.
Accepting mail into a medical record means accepting that hostile input on a path where the
person isn't watching, and with no login on the sending side.

Email in landed on 2026-10-05, designed from the start around that threat.

## Options considered

### No email path; upload only

No new attack surface. People keep doing the download-and-upload step, or don't.

### Accept mail and file it automatically

The most convenient. Anyone who learns or guesses an address could then write into a
person's medical record, and a forged "From" line would decide where content lands.

### Accept mail into a holding Inbox, process it in a sandbox, and file only when the person confirms

Mail is stored encrypted and inspected structurally. Nothing reaches the record until its
owner reviews and files it.

## Decision

We accept forwarded email into a per-login **Inbox**, treat every message as hostile, and
add nothing to the clinical record until the person files it.

- **Off unless configured.** The `email_in` flag defaults to off
  ([ADR-0034](/adr/0034-new-features-ship-switched-off)), and the feature is inert until the
  operator sets `DM_INBOUND_ADDRESS_DOMAIN` and describes the mail processor (who receives
  the mail, where, and how long it is kept) for the consent step below. Mail arrives through one of three entry points
  (an inbound-mail provider webhook, IMAPS polling by the worker, or the `ingest-mail` CLI),
  all feeding one receive path.
- **An address grants staging, nothing else.** Each login with write access to a family can
  have a private forwarding address with a random token. The address is looked up by the
  token's hash. A KMS-wrapped display copy is kept so the person can see their address again;
  this is the one documented exception to storing capability tokens only as hashes
  ([ADR-0009](/adr/0009-capability-tokens-stored-hashed)). Holding the address can't read
  anything or write to the record. Accepted, duplicate and dropped mail all get the same
  response, so the endpoint doesn't reveal which addresses exist.
- **Stored encrypted, processed structurally first.** The raw message is encrypted under the
  family key as soon as it is received. A sandboxed walk then reads headers and part
  metadata only, with no body decoding.
- **We decide who sent it.** DossierMD verifies DKIM itself on the raw message, never a
  provider's verdict, and requires the signing domain to be the `From` domain or a parent
  or subdomain of it. Mail from
  an unknown or unverified sender is **held**, unread, until the person accepts it. Subjects
  containing `#private` stay at the structural stage too, and anything filed from them is
  marked `exclude_from_processing`.
- **Trusted mail is split in a sandbox.** A resource-limited child process with no database,
  keys or configuration splits the message within fixed bounds on depth, part count and
  size. Executables, scripts, macro-enabled documents, disk images and similar types are
  dropped; nested attachments are checked against the same policy; logos, tracking pixels and
  signatures are discarded; files go through malware scanning. No link is fetched, no remote
  image is loaded and no HTML is rendered.
- **The person files it.** From the Inbox they choose the person, which attachments to keep,
  and which proposed appointments to add. Records such as claims or medications are typed in
  by the person, never guessed from the email. Unfiled items expire and are deleted.
- **Consent first.** Before an address is enabled, the person accepts the installation's
  current processor and retention terms, identified by version and fingerprint.

## Consequences

- Getting a lab letter into the record becomes "forward it, then tap File".
- The installation now accepts mail from the internet. That is real attack surface, bounded
  by the sandbox, the type policy, scanning and the rule that untrusted mail is never read.
- A forged or unsigned message can still land in the holding Inbox and use storage until it
  expires or is discarded. Rate limits and size caps bound that.
- The address token appears in mail headers and in the sender's mailbox. Rotating the
  address is the remedy if it leaks; it never grants read access.
- Email in has a large, strict surface: receive limits, DKIM rules, MIME bounds, a type
  policy, and separate handling for private and held items. Changes there need care and
  their own tests.
- The offline archive viewer can't preview `.eml` files from `file://`; filed emails are
  still in the archive as documents.
- **Revisit if** senders adopt a stronger authentication standard than DKIM, or if mail
  volume makes per-message sandboxing too costly.

## Where it lives

- [app/services/inbound_mail/](gh:app/services/inbound_mail/): `receive.py`, `trust.py`
  (DKIM), `gate.py` (policy and consent), `process.py`, `type_policy.py`, `filing.py`
- [app/services/inbound_mail/adapters/imap.py](gh:app/services/inbound_mail/adapters/imap.py):
  the IMAPS poller
- [app/services/mail_split_worker.py](gh:app/services/mail_split_worker.py): the sandboxed
  MIME splitter
- [app/config.py](gh:app/config.py): `inbound_address_domain` and the IMAP settings
- [tests/test_inbound_foundation.py](gh:tests/test_inbound_foundation.py) and
  [tests/test_inbound_consent.py](gh:tests/test_inbound_consent.py)
- [Accept forwarded email](../how-to/self-hosting/enable-email-in.md) and
  [Uploaded files, parsing and malware scanning](../explanation/security/files-and-scanning.md)
