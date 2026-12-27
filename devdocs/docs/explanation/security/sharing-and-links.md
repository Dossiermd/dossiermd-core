---
title: "Sharing, invitations and capability links"
sidebar_label: "Sharing and links"
sidebar_position: 8
description: "How access is divided inside a family, how invitations work, and how links for people without an account are minted, stored, opened, limited and revoked."
---

# Sharing, invitations and capability links

DossierMD shares data in two ways: by giving someone a login in a family, and by handing someone
outside a link. This page covers both, for people who want to know exactly what a recipient can
reach and what stops a leaked link or database from being used. The family structure itself is
described in [Families, people and logins](../design/family-model.md).

## Inside a family: roles

A family is the unit of tenancy and of encryption ([ADR-0003](/adr/0003-family-as-the-tenancy-boundary)).
Every login that belongs to a family shares that family's data key on the server, and its role
decides what it may do ([`app/deps.py`](gh:app/deps.py#_ROLE_RANK),
[`can_manage_membership`](gh:app/services/units.py#can_manage_membership)).

| Role | Can |
| --- | --- |
| `viewer` | Read. Every write control is hidden in the clients and refused by the server. |
| `member` | Read and write health data, and add and edit people. |
| `admin` | Everything a member can, plus unit-level and destructive actions: removing people, inviting logins, managing connections, and changing the roles of members and viewers. An admin can invite another admin, or raise a login to admin, but that role waits for an owner to confirm it. |
| `owner` | Everything an admin can, plus inviting owners, granting ownership, changing or removing other owners and admins, confirming a pending admin or owner role, and erasing the family. |

Roles are an authorisation layer over one key. They decide what the server will do for a login;
they do not put one person's data under a different key. The daily journal is the clearest case:
it is private to its author by default and only the author can share it
([`JournalVisibility`](gh:app/models/family.py#JournalVisibility)), but in a family with a server-held key
anyone who has an encrypted backup of the family and its recovery phrase can restore that backup
and read every entry. The journal's sharing setting says so on the web, Android and iOS. The same
phrase, together with the email address of the owner recorded as holding it, can also reset that
owner's password in such a family (see [account recovery](authentication-and-sessions.md#account-recovery)).

In a zero-standing-key family the server refuses journal text for a person with a login unless
the client has already encrypted it
([`app/api/journal.py`](gh:app/api/journal.py#put_entry)). An author who shares the journal is asked
first; their app then sends the words of every day to a separate author-only route
([`save_journal_words`](gh:app/api/journal.py#save_journal_words)), which stores them under the
family's private-slot key. The app does this only on a device where the author agreed, never because
the server reports the journal as shared. Making it private closes it to the family at once, and the
app seals the words again. Copies, and backups made while it was shared, keep the words. An OPAQUE account recovers as
described in [recovery under OPAQUE](authentication-and-sessions.md#recovery-under-opaque). The
mood and factors of an entry stay under the family's private-slot key, which a restore with the
phrase can read.

Every family-scoped request checks the family in the path against the caller's membership before
anything else. A request never reaches a person or record by its id alone, which is how one family
cannot read another's rows by guessing identifiers.

## Invitations

An owner or admin invites a new login by email ([`app/services/invitations.py`](gh:app/services/invitations.py),
[`app/api/units.py`](gh:app/api/units.py#invite_member)).

- The invitation token is random, returned once to the inviter, and stored only as a hash. The
  mailed link carries it in the URL fragment (`/accept-invite#token=…`), so it never appears in a
  server log or a `Referer` header ([`capability_link`](gh:app/services/email.py#capability_link)).
- An invitation lasts seven days. Resending issues a new token. The old link stops
  working once the mail server accepts the new email. If that email fails, the old link keeps
  working until its own expiry. At most two links work at once. On a server that sends no email,
  the old link stops at once. Cancelling the invitation stops every link.
- An invitation to the `owner` or `admin` role joins as a `viewer`
  ([`apply_acceptance`](gh:app/services/invitations.py#apply_acceptance)). The higher role waits as a
  pending role (`pending_role`) until an owner confirms it, and an owner can confirm it only once
  the new login's email address is verified. On a server with email verification turned off,
  every address counts as verified. A leaked invitation therefore cannot hand a stranger control
  of the family. An admin who raises an existing login to `admin` also only creates a pending
  role ([`update_membership`](gh:app/api/units.py#update_membership)).
- An admin can manage invitations for any role except `owner`; only an owner can invite or revoke
  an owner.
- Accepting an invitation as a new account needs a separate code or link mailed to the invited
  address. The invitation link alone does not prove the inbox, because the inviter also held it.
- Sending an invitation is an outward share, so it needs a recent re-authentication receipt (see
  [step-up for sensitive actions](authentication-and-sessions.md#step-up-for-sensitive-actions)).

## Links for people without an account

Some recipients will never have a login: a physician reading a report, a relative filling in a
health-history form, a clinic receiving one document. For them DossierMD mints a **capability
link**: whoever holds the token can do the one thing it names, until it expires or is revoked.

| Link | What the holder gets |
| --- | --- |
| Document or collection link | One document, or one uploaded collection, to view or download |
| Physician report link | A read-only report of chosen sections of one person's profile, optionally limited to chosen conditions, or of one condition hub |
| Intake link | A form to fill in one person's health history. Each answer set waits as a pending submission until an owner or admin approves it into the records. A link accepts 10 submissions by default, at most 100 |
| Connection code | A code another family uses to ask to connect, so the two can share hereditary information with consent. One per family, minted by an owner or admin, valid for 30 days |
| Emergency-access grant | A standing permission for the owners and admins of a connected family to request an emergency report about one person. If the owner family does not veto it within the grant's window, the server mints a report link without a password (in a zero-standing-key family, a link to a copy sealed in advance; see [below](#sealed-copies-in-a-zero-standing-key-family)) |
| Report schedule | A fresh, password-protected report link emailed to a chosen address weekly, fortnightly or monthly. The report itself is never in the email, and the email names neither the person nor the report |

### How tokens are stored

Link and invitation tokens are 32 random bytes (256 bits). The server stores only their SHA-256
digest and shows the raw token to the creator once. A connection code is shorter so a person can
type it: 20 symbols from a 32-character alphabet (100 bits), stored as a domain-separated SHA-256
digest ([`hash_token`](gh:app/services/share_link.py#hash_token),
[`connection_codes.py`](gh:app/services/connection_codes.py#connection_code_hash),
[ADR-0009](/adr/0009-capability-tokens-stored-hashed)). A copy of the database therefore yields no
working links. A plain digest is enough for a uniformly random value of that size; there is no
small space of candidates to search.

A link can also carry a password: nine characters from an alphabet without look-alike letters and
digits, about 44 bits, shown once (a sealed copy in a zero-standing-key family uses twelve, made on
the device; see [below](#sealed-copies-in-a-zero-standing-key-family)) ([`generate_share_password`](gh:app/services/share_link.py#generate_share_password)).
A password is on by default for document, report and intake links; an emergency release never has
one. Because the password is human-typed and much weaker than the token, it is stored with
Argon2id, not a plain digest. The recipient types it into the page, and it travels in a request
header (`X-Share-Password`), never the URL.

### How a link is opened

A link puts its token in the URL fragment, for example `/report#token=…`. Browsers never send the
fragment to a server, so the token stays out of access logs, proxies and `Referer` headers. The web
app reads it before anything else loads, replaces the history entry with the tokenless address,
and exchanges it for a short-lived handle
([`bootstrap/capability.ts`](gh:web/src/bootstrap/capability.ts),
[`open_capability`](gh:app/services/capabilities.py#open_capability)).

```mermaid
sequenceDiagram
    participant R as Recipient browser
    participant A as API
    participant K as Redis
    participant D as Database
    R->>R: Read token from fragment, clear history
    R->>A: POST /capabilities/open (token)
    A->>D: Look up SHA-256(token): live, not revoked, not expired
    A->>K: Store handle reference (at most 10 minutes)
    A-->>R: Handle
    R->>A: POST /capabilities/report/content (X-Capability-Handle, password)
    A->>D: Recheck the link's current state
    A->>D: Decrypt through the audited boundary, write an access audit row
    A-->>R: Report, Cache-Control: no-store
```

Opening a link is not using it. The handle stores only ids and hashes, lasts at most ten minutes
(or less, if the link expires sooner) and is never extended. Every action rechecks the link's
current state, so a revocation takes effect on the next request even if the recipient already
holds a handle. Handles are never written to a backup or archive.

### Expiry, revocation and refusals

- A document, report or intake link lasts 14 days unless the creator picks otherwise, and at most
  365 days. An emergency release lasts as long as its grant says, seven days by default.
- A document or report link can be revoked at once by the login that created it, while it still has
  the `member` role or above, or by an owner or admin of the family. Anyone else gets a `403`
  (`link_revoke_forbidden`), and a link whose creator's account is gone takes an owner or admin
  ([`app/services/link_revoke.py`](gh:app/services/link_revoke.py)). Link lists say, per login,
  whether the link can be revoked, so the apps offer Revoke only where it works. An intake link
  takes an owner or admin. Revoking never needs re-authentication.
- An unknown, expired or revoked link, and one whose file is not currently servable, all answer the
  same `404` (`capability_unavailable`). A link holder never learns why, including whether a file
  is still being scanned.
- Opening links is rate limited per network before any lookup, and each known link has its own
  budget of reads and password attempts (12 password guesses a minute), which bounds guessing at a
  link's password ([`_share_password_gate`](gh:app/api/public.py#_share_password_gate)).

### What a link holder sees

A link is narrow by construction. A document link reaches one document or one collection; it is
minted only for a file that has passed the malware scan, or, on a self-hosted server with no
scanner configured, an unscanned one (see
[Uploaded files, parsing and malware scanning](files-and-scanning.md)). A report link reaches one
person and only the sections the creator chose, assembled by the single report builder in
[`app/services/report_share.py`](gh:app/services/report_share.py).

In a family with a server-held key, a report is built when it is opened, not when the link is made. A recipient who opens a link next
week sees the person's data as it is next week, within the chosen sections and time window. That is
what a clinician usually wants, and it is also why revoking a link is the way to stop disclosure.

Decryption for a link runs as a named worker principal (`share-link` or `report-link`), and each
access writes an audit row. The creator gets a notification when someone reads the report or the
document behind the link. Each link has at most one unread notification; further reads add a new
one only after that one is read, or once it is a week old
([`notify_share_used`](gh:app/services/security_alerts.py#notify_share_used)).

### Shared photos carry no location or device metadata

A photo taken on a phone usually holds EXIF metadata: where it was taken (GPS), when, and on which
device. DossierMD stores a document exactly as it was uploaded, so the stored photo keeps that
metadata. It is removed when the photo leaves to someone else: through a document link, inside a
shared collection ZIP, and from the public API's document download
([`clean_image_for_egress`](gh:app/services/image_sanitize.py),
[`clean_collection_images`](gh:app/services/share_link.py)). The server cannot clean a copy that a
device seals for a link, so the device downloads the file with `for_sharing=true` and seals the
cleaned bytes ([`download_document`](gh:app/api/documents.py#download_document)).

- The parser runner decodes the image, turns it upright from its EXIF orientation, and encodes it
  again in the same format at the same pixel size. EXIF (with GPS and maker notes), XMP, IPTC and
  comments are not written; the colour profile and the pixel density are kept
  ([`_strip`](gh:app/services/image_worker.py)). JPEG keeps its own quantisation tables, so the
  quality does not drop.
- This covers JPEG, PNG, WebP, GIF, BMP and TIFF, including multi-page TIFF scans. The API checks
  the runner's output itself and refuses it if any metadata block is left
  ([`metadata_free`](gh:parser_runner/file_previews.py)).
- HEIC photos, the iPhone default, are cleaned without decoding them. The runner writes a new file
  that holds the main picture's coded data, unchanged, and the properties needed to show it (size,
  rotation, colour). EXIF, XMP, thumbnails, depth and HDR gain maps, further pictures and the video
  of a motion photo are left behind, so an HDR photo arrives in standard range. The API accepts the
  result only if every byte is one the cleaner itself would write
  ([`strip_heif`](gh:parser_runner/heif.py)). Because the picture is not decoded, the padding a
  camera adds at the edges stays in the file, although a viewer never shows it: less than one tile
  (at most 511 pixels) at the right and bottom, and a few rows or columns more where the encoder
  rounds up to its block size. A crop that small is not detected. Photo apps do not crop that way.
- An image that cannot be cleaned is never sent with its metadata. That covers AVIF, HEIC photos
  with transparency or with a crop that leaves the hidden pixels in the file, animated images,
  images over 20 MB or 52 megapixels, images that are over 15 MB once cleaned, and files that
  cannot be read. A link answers the same `404` as any unavailable link, and a
  collection ZIP that holds such an image is refused whole. The public API answers `409`
  (`image_metadata_unremovable`), and so does a device's download for sharing, so it seals nothing.
  If the runner is busy, all of them answer `503` with `Retry-After`. If it cannot be reached or
  does not answer in time, a link answers `404` and the other two `503`.
- Files that are not images, such as PDFs, leave byte for byte.

The person's own download, the portable archive and backups keep the original file, metadata
included. Metadata inside other files, such as a photo embedded in a PDF, is not removed.

### Private items never travel by link

An item marked "Keep private" (`exclude_from_processing`, Tier 2) is filtered out of every
ordinary report in the database query, before decryption, and a private document cannot be given
a link at all ([`app/services/private_egress.py`](gh:app/services/private_egress.py),
[`create_link`](gh:app/services/share_link.py#create_link)). Calendar reminders for a private
medication or supplement are titled "Medication reminder" or "Supplement reminder", never by name
([`reminder_title`](gh:app/services/supplement.py#reminder_title)).

The single exception is an emergency release. In a family with a server-held key it is an ordinary report link, minted without a
password, and when its grant says `include_private` it carries the person's private records and
documents; private lab results, medications and cycle data stay out
([`resolve_request`](gh:app/services/breakglass.py#resolve_request),
[`report_share.py`](gh:app/services/report_share.py#assemble_report)). Each grant defaults to leaving
private items out, and for a person with their own login only that person can opt them in. Every
request puts a notice in the owner family's notifications, and nothing is released before the
grant's veto window ends. The window is set per grant, from 0 to 168 hours (24 by default); a
grant with no window releases on the grantee's next check
([`app/models/breakglass.py`](gh:app/models/breakglass.py)). A released link never carries more
than its grant now allows: editing a grant to take out a section, or to turn `include_private`
off, revokes a live link that went beyond the new terms, and a lost link is reissued only when
its scope still fits them, with the original expiry
([`link_exceeds`](gh:app/services/breakglass.py#link_exceeds),
[`end_links_beyond_terms`](gh:app/services/breakglass.py#end_links_beyond_terms)). Adding sections or changing
the veto window leaves a live link alone. Which egress paths honour Tier 2 is
listed in full in the [data tier reference](../../reference/data-tiers.md).

## Sealed copies in a zero-standing-key family

In a zero-standing-key family the server can open the family's data only during a request that
carries a member's key grant, and a link holder has none. So for these families a doctor report
link, a document or collection link, a scheduled report and an emergency release serve a copy that
a member's device sealed in advance. The server stores the ciphertext and never holds the key that
opens it ([ADR-0061](/adr/0061-device-sealed-outward-sharing)). Families with a server-held key keep
the live links described above.

### How a copy is made

1. The member's device asks the server to prepare the copy. The request carries the member's key
   grant, and the server runs the same checks as any other link: role, the report review, the
   private-item rules, the document's scan state and a recent re-authentication. It builds the
   report with the same report builder, during that request, and returns it to the device
   ([`app/api/outward.py`](gh:app/api/outward.py)).
2. The server records every source the copy was built from (each record, document, lab result,
   medication and measurement series) as a list of identifiers, with no content. It also keeps,
   in plain text, the login that built the copy, the person it is about, the link, scheduled run
   or grant it belongs to, and whether it is an emergency copy that includes private items
   ([`OutwardBlob`](gh:app/models/outward.py)).
3. The device seals the report, or the document's bytes, under a fresh key and uploads the
   ciphertext. The server checks the envelope's 40-byte header against the reservation and nothing
   else ([`parse_header`](gh:app/security/outward_seal.py)).
4. The device activates the link. The server returns the token once and stores its digest, as for
   any link.

A prepare request is refused if its grant carries the private-item key, except for an emergency copy
whose grant includes private items.

### Where the key lives

For a doctor or document link, the key is 32 random bytes that the device puts in the URL fragment
(`#token=…&k=…`). Browsers never send the fragment, so the key never reaches the server. DossierMD
does not email a sealed link: the member copies it or uses the system share sheet.

A password adds a second key. The recipient's browser stretches the password with Argon2id and
derives two values from the result: one becomes part of the content key, the other (`auth`) is sent
in a request header. The server stores only the SHA-256 of `auth` and compares it in constant time.
A wrong or missing proof counts against the link's password budget, like a wrong password. The
password itself never leaves the browser or the member's device. Sealed passwords are twelve
characters from the same alphabet, about 59 bits, because a stolen database holds the verifier and
the ciphertext together.

The recipient's page fetches the ciphertext with the link's handle, decrypts it in the browser and
shows the date the copy was made. The response is `application/octet-stream`, an attachment and
`no-store`.

### Scheduled reports

The member's device makes the schedule's password and shows it once. The server receives only the
Argon2id salt, the verifier, and the password-derived key root sealed under the family's standard
key, so any member device that may share reports can prepare a run without knowing the password.

A device prepares the next run when the app is opened or brought to the front (and, on Android,
from its periodic background check), one run ahead. When a run falls due, the worker sends it only
if it was prepared within one schedule period plus three days and every source it was built from is
still allowed out ([`app/services/report_schedule.py`](gh:app/services/report_schedule.py)). If no
such run exists, the recipient gets nothing. The schedule's creator and the family's owners and
admins are told instead, the worker keeps trying for 72 hours, and then it skips that occurrence.

### Emergency access

The grant does not hold the family's keys. The owner's device makes two random shares and derives
an emergency key from both. The emergency key seals only the emergency copy. One share is wrapped to
the contact family's public vault key, the other to the separate recovery service, and the
emergency key itself is sealed under the owner family's key so the owner's other devices can
refresh the copy. An owner or admin's device refreshes the copy when it is more than a day old; for
a grant that includes private items, only the device of the grant's creator.

On release the server asks the recovery service for its share and wraps it again to the contact
family's key. It never opens the other share, so it never holds both and cannot derive the
emergency key ([`app/services/breakglass.py`](gh:app/services/breakglass.py)). The prepared copy
moves to the release and stops changing. The contact's device opens both shares, derives the key and
opens the page with the key in the fragment. Once a copy is released, the owner's device must make
new shares before it can prepare another. If no copy was ever prepared, the release completes and
the contact is told there is nothing to show.

The recovery service's share is bound to the login that created the grant and to its email
address. When that login's address changes, every grant it created is marked as needing new keys,
and its device makes them on its next pass. Until then, and for good if the creator's login is
gone, a request from the contact family is refused before it is recorded, with the same answer as
a grant that is switched off ([`create_request`](gh:app/services/breakglass.py)). A grant whose
creator is gone cannot get new keys; an owner switches it off and creates it again.

A device makes these shares only for settings a person approved. When someone saves a grant, the
device checks that the grant the server sent back names the person, connection, waiting time and
private setting they chose, and that the contact's key belongs to the family on the other end of
the connection. It then seals a record of those settings, with a hash of the contact's key, under
the family's own key. The server stores that record with the grant, returns it only to the owner
family and cannot open it. When the device later makes new shares on its own, after a release, it
first opens the record and checks the grant and the contact's key against it; if anything differs,
or there is no record, it makes nothing and asks a person to review the grant
([`apply_emergency_keys`](gh:app/services/breakglass.py)).

Each family also has a safety code: six groups of five digits computed on the device from the
family's public vault key. The emergency settings show a family its own code and show the
contact's code on the grant, so two families can read their codes to each other and check that
the server named the right key.

### When a sealed copy is removed

Revoking or expiry deletes the ciphertext; the database bytes go at once and stored files are
deleted by a sweep that retries. So do erasing the person or the family, editing or pausing a
schedule, and switching off a grant. When a source becomes private or is deleted, every copy built
from it is deleted, and editing or deleting a reading removes every copy that
charted that series and was made after the reading was taken. Every read of a sealed link also checks the source list again before serving a
byte, and refuses if any source is no longer allowed out or a source document is no longer
servable.

### Limits of sealed copies

- A sealed copy shows the data as it was when it was made. A later edit that leaves every source
  allowed out does not change or remove it. The member shares again for a fresh copy.
- The server holds the report in memory while it builds it for the device, as for any request.
- The server cannot scan a sealed document for malware. A member's device could upload other bytes
  than the document it named. Size and rate limits, the source document's scan state at preparation
  and at every read, and the recipient page's file checks bound this.
- The recipient's page is served by the server. A server under an attacker's control could serve a
  page that sends the decrypted copy elsewhere.
- The first time a grant is saved, the owner's device takes the contact family's public key from
  the server. The server checks its own tag on that key, but no device can verify the contact
  owner's signature over it, because there is no trusted key to check it with. Comparing safety
  codes catches a swapped key; the apps offer it and do not force it. A server that swapped the
  key could later open the share wrapped to it; it would still need the recovery service's share.
- The server cannot write a new approval record, but it can send back one the family saved
  earlier. Each record is numbered and a device refuses one older than the newest it has seen,
  but a device that never saw the newer one (a new device, or one signed out since) could make
  shares for settings the family has since changed.
- A condition hub cannot be shared this way yet. The server refuses a sealed hub link, because the
  source list does not yet cover every tile.
- A recipient page left open from an older version shows the link as unavailable until reloaded.

## Between families

Two families can connect to share hereditary information. A connection does not share keys. Each
shared item is encrypted under its own fresh key, which is wrapped under each family's own data
key, so the receiving family reads it with its own key
([`app/services/sharing.py`](gh:app/services/sharing.py)). Neither family's data key is used to
read the other family's data. In a family with a server-held key, the server holds both keys,
does the wrapping, and writes an audit row for each family key it opens. When the receiving
family is a zero-standing-key family whose key is not present on the request, the server wraps the
item's key to that family's public vault key instead: it can write the wrapped copy but cannot
open it ([`app/services/sharing.py`](gh:app/services/sharing.py#_encrypt_shared_record)). Reading the source item still opens the sharing family's key
([`app/services/sharing.py`](gh:app/services/sharing.py#_encrypt_shared_record)), so when the sharing family is a
zero-standing-key family the request has to carry that key, and the server sees the shared item
while it builds the copy.

## Limits

- A capability link is a bearer token. Anyone who has the full link, and its password if it has
  one, can open it. An emergency release has no password. A recipient who forwards it forwards the access. Short expiry and revocation are
  the controls.
- What leaves through a link is out of our hands. Once a report has rendered in a recipient's
  browser, they can print, save or photograph it.
- A report that includes measurements names the creator's account time zone. The report labels
  its measurement period in that zone, so a reader elsewhere sees the right dates. The creator may be a caregiver rather than the
  patient.
- Roles are not separate encryption. Within a family, every login's access is enforced by the
  server, which holds one key for the whole family.
