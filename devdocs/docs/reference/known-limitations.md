---
title: "Known limitations"
sidebar_label: "Known limitations"
sidebar_position: 8.5
description: "The boundaries DossierMD draws on purpose or has not crossed yet, grouped by area, with the workaround where there is one."
---

# Known limitations

This page lists what DossierMD does not do, or does in a simplified way, grouped by what you are
likely to care about. It is for self-hosters, people evaluating the product and integrators.

A limitation here is a boundary the product draws on purpose, or one it has not crossed yet. It is
not a bug report. Work that is planned or owed lives in the issue tracker, not on this page. Each
item says what does not work or is simplified and, where there is one, the workaround.

## Accounts, families and people

- A login belongs to exactly one family. There is no account merge: two people who each have an
  account connect their families instead. Accounts created under an older model that allowed
  several families per login are left as they are. See [the family model](../explanation/design/family-model.md).
- For those older accounts that belong to several families, readings logged in one family are
  copied to the person's profile in the others. Records, labs, documents, events and journals are
  not copied.
- Families, connections, shared records and person links work only between families on the same
  server. To move to another server, use the portable archive, then set up links, shares and
  devices again.
- Inviting a named person creates a managed person in the family and ties the invitation to it,
  so an invitation meant only as a login (for example an outside caregiver) also adds a person.
- Family roles are coarse. A member can delete records and documents but not people. Only admins
  can delete people, invite, change the sharing policy or import. See
  [roles](../explanation/security/sharing-and-links.md#inside-a-family-roles).
- A role covers the whole family. There is no access limited to one person and no expiry on a
  membership (invitations expire on their own). To give someone access to one person's data, use a
  sharing link.
- Seat counts include people without a login.
- Each login can add at most 20 new people per UTC day, across all families. Deleting people does
  not give the allowance back. Disconnecting from a family and keeping more than 20 of its people
  works only on a day you have added nobody, and uses the whole day.
- A sole owner cannot claim an imported "suggested self" person alone; another confirmed owner or
  admin must grant permission first.
- Claiming yourself works only on a fresh account. A login that joined through a named invitation is
  refused, because the accepted invitation already ties it to a person.
- Only parent, sibling and partner are stored relationships. Other relatives (grandparent, cousin)
  come from relating people to the right person. Broader descriptions are free text.
- Kinship labels reach about two steps: grandparents, grandchildren, aunts and uncles, nieces and
  nephews, and in-laws. More distant relatives show a degree of relatedness or their stored label.
  People reached only through another linked household are grouped by degree (for example "3rd
  degree") without a word such as "cousin".
- Degree of relatedness is approximate. Half relations count as full, consanguineous loops are not
  special-cased and inheritance patterns are not modelled. A half-sibling who was given one shared
  parent by hand is still treated as a full sibling when a different parent is added later. Family
  history groups relatives by degree and shows no genetic-share fractions such as 0.5 or 0.25.
- When a full sibling's second parent is recorded only on that sibling, with no explicit sibling
  link, the two are treated as half-siblings, so that parent's side is counted less closely. Record
  the parent on both siblings, or link them as full siblings, to fix it.
- A loop in ancestry that runs through links between two families is not refused when a
  relationship is saved, because checking would reveal the other family's relationships. Loops
  inside one family are refused, and the tree still draws when a cross-family loop exists.
- The connected family tree walks at most 50 linked households, nearest first. Beyond that, some
  automatic shares and nudges do not happen and some degrees read "relationship unknown".
- In-laws held only in a farther household (a sibling's spouse recorded in the sibling's
  household) do not appear in your connected tree. Link the two households directly to see them.
- Hereditary condition counts on the tree match shared entries by their condition title and the
  person they belong to, because shared entries carry no source record or code. An entry whose
  person cannot be identified shows as unassigned rather than guessed from a name.
- If a refresh of the connected tree fails on the web, the People page falls back to your own
  family's tree with "Couldn't load linked families" instead of keeping the old connected tree, so
  a family you have just disconnected from is never left on screen. In the connected List view,
  the root person ("You") has no row of their own.
- The family tree uses a simple top-down layout. Wide trees, or trees with many crossing lines,
  can look uneven, and people with no relationship sit in one row at the bottom.
- Marking a person deceased cancels their recurring self-log reminders. Un-marking them does not
  bring the reminders back; recreate them by hand. Family-history views still include deceased
  relatives.
- Moving out or graduating to your own family copies your data through the portable-archive
  importer, so that importer's size limits apply to the copy.
- The list of visible pages is saved as a whole. If two devices save it at the same time, the last
  save wins.

## Signing in and recovery

- The operator console has one origin, because a passkey is bound to one host name. Open it at
  the address you registered the passkey on.
- Browser sign-in needs BroadcastChannel, Web Locks, writable site storage and cookies. There is no
  fallback to stored tokens. Deployments that put the API and the web app on different sites with
  strict cookies are not supported. Serve both from one site behind an HTTPS reverse proxy.
- There is no permanent account lockout. Repeated failed sign-ins are slowed by rate limits, so
  that nobody can lock another person out of their account. The sign-in error does not count the
  attempts left.
- A person who signs in only with passkeys and has lost all of them cannot do actions that need a
  fresh confirmation (add or remove a passkey, create an API key, create a family, move out, leave,
  reissue the recovery phrase, delete a person). They reset their password or use the recovery
  phrase, the same as someone who lost their authenticator app.
- Claiming permission for a person and closing an account ask for the current password and the
  second factor every time. A recent sign-in confirmation does not cover them.
- Ticking "I saved these codes" records your word, not a safe copy. Second-factor recovery codes
  that were downloaded or copied cannot be recalled; generate new ones if a copy may have leaked.
- Personal API keys survive "Sign out everywhere", because they are integration credentials.
  A password change, a password reset, account recovery, a completed email change and account
  closure revoke them. Passkeys survive a password change and "Sign out everywhere"; a reset or a
  recovery removes them.
- Deactivating a login does not revoke tokens already issued, but every request checks that the
  login is still active, so access stops at the next request.
- With session records on, changing the password or the email address signs out the account's
  other installs. Signing in again there sends a new-device alert.
- Cancelling a sign-in on a phone clears its tokens on the phone but does not revoke the session
  on the server. The session stays in the account's device list until its refresh token expires.
- Device addresses recorded before verified client addresses existed were cleared by an upgrade.
  A device whose address source is unknown shows no historic address.
- The activity log shows general action titles (for example "Record update"), because the audit
  data holds no clinical names. The row's detail shows the resource and the reason.
- Forgotten-password reset and account recovery with the recovery phrase happen on the web. The
  phone apps send people to the browser for both, and signing in there does not sign the app in.
  Checking and reissuing the recovery phrase is available on the phones.
- After a backup restore or a family key rotation, the family's recovery phrase has no recorded
  holder. It still restores backups, but it cannot be used for account recovery until an owner
  reissues it in the app.
- Reissuing the recovery phrase voids the old phrase before it shows the new one. If the answer is
  lost, the app says it could not confirm the reissue and the old phrase may no longer work;
  reissue again while signed in.
- An email link opened on the web (an invitation or a sign-in link) is kept only in that page's
  memory. Signing out, in any tab, drops it, and after 10 minutes the next action says it is
  unavailable. Open the email link again.
- A sign-up started in a phone app must be finished there: the emailed code goes into the app that
  asked for it. Leaving the sign-up screen drops it; start again to get a new code.
- On the phones, an account that uses a Secret Key cannot change its password or email, or confirm
  actions with its password. Use the web app for those.
- People who accept an invitation start with an unverified email address, because the person who
  invited them holds the invitation link. They verify their address once.
- Confirming an action with a passkey in the Android app needs Android 14 (API 34) or later.
  Older phones confirm with the password and second factor.
- The web close-account dialog asks you to sign in again but not to type a word back. The phone
  apps ask for both.
- A sign-up or invitation that you continue from an emailed code must be finished in the browser
  tab that started it. Opening the email link in another browser does not continue it; start again
  there.
- The server never sees a new password, so it checks only the length. It cannot screen the
  password against lists of breached passwords. Choose one you do not use anywhere else.
- Account recovery through the 72-hour wait restores access to the family's standard records.
  It does not restore items marked "Keep private" or sealed journal text, because those need keys
  that only your own devices held. Keep your recovery phrase to keep those.
- If the answer to starting a 72-hour recovery is lost, the app keeps the request on the device
  and retries with the same device key. If the server did open a request, this device cannot
  finish it: retrying needs a new reset link, and the new request replaces the old one and starts
  the 72 hours again.

## Records, conditions and family history

- A record date is a day, a year or unknown. There is no month-only precision. Older records saved
  with 1 January or the day of entry as a placeholder keep that day until someone corrects it.
- A record's details are a free text map. The server does not check their keys or values, so
  severity, or the frequency on a medication record, is free text.
- The condition and allergy list is a small curated catalogue with category-level ICD-10 and
  SNOMED CT codes. There is no terminology server and no code validation. Medications, procedures
  and immunisations have no coded vocabulary, and family history is not grouped by code.
- The curated codes are chosen with evidence but are not an official crosswalk. Some common
  conditions have no single supported code, and some allergies have no SNOMED CT code.
- Changing the coding system (ICD-10 or SNOMED CT) in Settings affects new choices only. Existing
  records are not re-mapped, and there is no crosswalk between the two systems.
- LOINC codes describe tests and observations, not conditions, so with LOINC as the preferred
  system, conditions fall back to free text. LOINC is licensed, so there is no default download;
  the operator supplies the file.
- The duplicate-condition check runs on an edit only when the title, type or end date changes, so
  an older duplicate stays editable. Restoring a backup, importing an archive, a cause-of-death
  record and the demo data skip the check.
- Logging a medication as a health record does not create reminders. Reminders come from the dose
  schedule on the Medications page or from a calendar event.
- Age at onset is whole years from 0 to 130, exact, approximate or unknown. It is never worked out
  from a date of birth.
- Adding family history is two saves: first the relative, then the condition. Cancelling after
  the first save keeps the new relative. If the condition fails to save, only the condition is
  retried.
- Family-history alerts go to first-degree relatives only, never name the condition, and are sent
  once per source record. They can be turned off per family, not per person or per relationship.
- Hereditary records are shared with connected relatives when they are created. Marking an
  existing record hereditary later shares nothing new. Editing a shared record refreshes active
  shares only; revoked or kept copies keep the version they had. Records shared before approximate
  dates were supported read as exact until the owner shares them again.
- Records made while two families were disconnected are not shared back when they reconnect. Only
  new records are shared.
- An open Family history page does not refresh by itself when a relationship changes, because each
  refresh decrypts and audits every incoming share. Degrees on shared entries update when you open
  the page again.
- Year-only and undated records are listed in their own groups after records with an exact day.
  Within one year, an exact day and a year-only record have no defined order. A procedure shows its
  free-text outcome as its status.
- The phones' saved copy holds the newest 10,000 records of a family, or 8 MB of them. Offline in a family with more,
  Me and the allergies and medical history screens show the copy and say it may be incomplete, the Android
  Records page gives no counts of conditions and allergies, and lists to pick a condition from can lack an older one.
- A single older history entry larger than 8 MiB, or with more than 10,000 child rows, cannot be
  shown in the history pages. The full record is still in the export.
- The person timeline shows records, events, lab panels, documents and episodes, but not
  measurements, which would crowd it. It draws every card at once, which is slow for many
  thousands of items.
- The vaccine schedule covers the routine childhood schedule only. Of the catch-up schedule it
  models the shortest wait between two doses, so a late first dose moves the later ones, the last
  day a rotavirus series can start, and the doses that a late start makes unnecessary. It asks for
  the third rotavirus dose and the Hib dose at 6 months unless every dose so far is recorded with a
  brand that does not need it (Rotarix, PedvaxHIB). Those rules are for a healthy
  child: some health conditions need more doses, and the schedule does not know about them. A dose
  given too early still counts as given. A dose recorded without a date never makes another one
  unnecessary, and counts as given on the first day it could have been, so the dose after it can
  read "Overdue" early. A dose past its routine age reads "Not in the routine schedule". Without a full date of birth, rows read "Age not recorded".
- Genetic variants are private by default and are left out of reports, hereditary analysis, the
  assistant, sharing and search. They travel only in the owner's portable archive. There is no
  variant lookup, no link from a variant to the family tree and no DNA-file import; upload the raw
  report as a private document.
- Treatment-cycle reminders fire at the start of each cycle. There are no reminders for individual
  treatment days within a cycle, dose reductions are not tracked and regimen names are free text.
  The regimen name never appears in a reminder or notification.
- Insurance policies have no document link, and a claim or expense links one document. Filing a
  new file replaces the link; the old file stays in Documents. Totals are worked out in the app,
  because amounts are encrypted.
- Insurance policies have no coverage status, so no app shows an "Active" tag, and a renewal date
  is not treated as the end of cover. Claims store a service date only. The insurance screens use
  US terms (deductible, copay, coinsurance, out-of-pocket) whatever the account's country.
- The screening planner runs in the app. Which screening a calendar event is, is encrypted with its
  title, and the server does not know which screenings apply to whom. An event counts only when
  someone chose its screening, so one added by an assistant or from an email does not count until
  someone edits it. An event counts for one screening: a colonoscopy recorded as the IBD review
  does not also count as bowel cancer screening.
- The travel-health catalogue is curated in [one file](gh:app/services/travel_catalog.py) and is
  not fed from an outside source, so a lookup sends nothing off the server. "Add medication" from a
  destination creates an ongoing medication, not one tied to the trip dates.
- The emergency card can be printed on the web or shared as text from the phones. There is no
  lock-screen or wallet version.
- Offline, the phones' emergency card shows the last saved copy and its date. In a family with more
  than 10,000 records, or more than 8 MB of them, it cannot show allergies and conditions offline and
  says so, because the saved copy is missing the oldest.
- The pedigree is exported with the browser's print dialog only. Year in review is print only and
  cannot be shared as a doctor link.
- Six features ship switched off on a new installation: year in review, genetics, insurance,
  screening, travel health and treatment cycles. An operator turns them on in the
  [operator console](../explanation/architecture/operator-console.md).

## Assessments and questionnaires

- Only questionnaires whose terms allow free use are bundled: PHQ-9, PHQ-15 and GAD-7 in their
  original wording, AUDIT-C in the US Department of Veterans Affairs wording, the MRC Dyspnoea
  Scale (grades 1 to 5), the Harvey-Bradshaw Index for Crohn's disease, Katz ADL and CDC STEADI
  Stay Independent. `NOTICE` lists their terms. Instruments with other copyright terms are not
  included, and no freely usable asthma-control questionnaire was found. AUDIT-C's different thresholds by sex are stated in the
  band labels, because bands do not depend on sex.
- The MRC Dyspnoea Scale shows the 1959 grades as first-person statements, so one choice gives
  the grade. The 0 to 4 modified scale (mMRC) is not bundled: the Medical Research Council's
  terms do not cover modified versions. The VA AUDIT-C form's "None, I do not drink" answer is
  left out, because "Never" on the first question already covers it.
- The Harvey-Bradshaw Index's abdominal mass item needs an examination, so it asks what a
  clinician last found, and "No, or not checked" scores 0. It is the IBD hub's activity score for
  Crohn's disease; there is no ulcerative colitis score yet. The IBD quality-of-life questionnaires
  (IBDQ, SIBDQ) are licensed and not bundled.
- PHQ-9 and GAD-7 leave out the paper form's last question, which asks how difficult the problems
  have made daily life. It is not part of the score.
- Every PHQ-15 question needs an answer, so men answer the periods question with "Not bothered at
  all". That scores the same as leaving it blank on the paper form.
- A saved assessment's answers cannot be edited, because its score and band were worked out when it
  was saved. Only its date and notes change; a different set of answers is a new result.
- A re-take reminder needs a questionnaire, so it is created from the Assessments page or after
  finishing one, not from the general "add event" dialog.
- Sex and age only reorder the questionnaire list. Every questionnaire stays listed and anyone can
  take it.
- Crisis helplines are listed for the United Kingdom, Ireland, the United States, Canada, Germany,
  France and the Netherlands. Other EU and EEA countries get the 116 123 line, and everywhere else
  gets a link to an international helpline directory and the advice to call the local emergency
  number. The list is in [questionnaire_catalog.py](gh:app/services/questionnaire_catalog.py).
- An app or browser tab that has a cached list of questionnaires can still offer one that was since
  withdrawn. Saving it fails; reloading the list hides it.

## Documents and files

- Some files are stored and downloadable but not previewed: `.ket` files, Outlook `.msg` files and
  CDA documents beyond their readable narrative (coded entries, tables and attachments are not
  drawn). A CDA document that arrives as plain `.xml` is shown as text. Older DICOM files stored
  with a generic binary type are download-only.
- Password-protected files can be opened only for PDF, older Office formats and ZIP. Other
  protected formats are refused.
- Downloads are named by the file's id plus an approved suffix (`.bin` for types a browser could
  run). The original name stays on the record. PDF previews in the browser run no scripts, but a
  saved original PDF is unchanged, and an outside PDF reader may still run its actions.
- The advanced medical-image viewer is web-only and shows one stack at a time. It has no
  multi-planar reconstruction, multi-pane layout or saved annotations. The phone apps draw
  uncompressed DICOM and offer compressed DICOM as a download. The phone viewers have no
  window/level controls and show no scanner, anatomy or series details.
- The phone apps refuse to preview images over 100 megapixels, and DICOM images over 4 megapixels.
- On Android, a PDF or image preview downloads only when you open it and is deleted when you close
  it. Zooming is in its full-screen view, one page at a time. Document scanning uses the system document scanner, so its screens do not
  match the app's look.
- Document extraction proposes measurements and lab results only. It does not propose conditions
  or other records.
- A lab result printed only as a limit, such as "CRP < 5 mg/L", is proposed as text and is not drawn on a trend. It is not proposed when the line could also be a guide or a range without its result.
  Add it by hand from the report.
- A lab report read before lab values were counted still shows only its vital-sign count until it
  is read again. Opening its review runs the extraction again, so the lab values appear there.
  Documents reviewed before reviews were recorded show as waiting until they are reviewed again.
- A document review is checked against the version read when the page opened. After a reload or a
  return to the page it is checked against whatever version is current then.
- A share link covers one document or one collection, not a record or a hand-picked set of files.
- Collections cannot carry folder tags. Only a linked condition files a collection into the
  Folders view.
- Downloading a document decrypts the whole file in memory. Uploads are capped, so this is bounded.
  The upload cap is `DM_MAX_UPLOAD_MB`, 25 MB by default.
- A ZIP upload may list at most 4096 entries in at most 4 MiB of directory, and may unpack to at
  most 200 files, 100 MiB in total and 25 MiB per file. Split large imaging studies.
- The Documents page opens on the most recent year to keep the first view fast.
- Compression at rest covers document files, profile photos and GPS route tracks only. The storage
  quota counts their uncompressed size, and does not count encrypted record data or encryption
  overhead.
- A self-hosted installation has no storage quota unless the operator sets one.
- With no malware scanner configured, uploads are stored as "not scanned". A rescan makes existing
  files unavailable until the rescan reaches them, at about 250 files a minute per kind. Profile
  photos are scanned but never re-encoded. See [Turn on malware scanning](../how-to/self-hosting/enable-malware-scanning.md).
- A "file removed" notification goes to the whole family, because documents and photos record no
  uploader. It names no file and carries no health details.
- The phone apps do not receive a live signal when a scan finishes. They check every 5 seconds,
  then every 30 seconds after 2 minutes, and stop after 10 minutes.

## Measurements and charts

- Wide charts use hour and day summaries, and day summaries follow the UTC day while the apps group
  readings by the account's local day. A late-evening reading far from UTC can land on a different
  day in those views. Switching a sparse chart to individual readings can move a daily total bar by
  one day for the same reason. See
  [rollups](../explanation/design/measurements.md#rollups-hour-and-day-buckets-for-wide-charts).
- A phone needs the family's keys to replace a day's earlier total
  (steps, distance, energy, floors, water). On an iPhone, or on Android with an app lock on, new
  totals therefore arrive when the app is opened.
- One chart request covers at most 3660 days (about ten years). The "All" range is clamped to that.
- In the API, a bare date in a measurement window is an inclusive UTC date. A date and time without
  a UTC offset is refused with 422 `measurement_window_invalid`.
- If a series changed units during a summarised period, a wide chart shows the last 30 days of
  individual readings with a one-line explanation, instead of converting a summary.
- A request for individual readings is refused above 100,000 candidate readings. A file import is
  refused if it overlaps more than 100,000 existing readings. Choose a shorter window.
- Decimal entry accepts one `.` or `,` as the decimal separator on every device, so `1,234` means
  1.234. Thousands separators, exponents, suffixes and non-ASCII digits are refused, not guessed.
- "Focus on usual readings" is not offered on summarised charts, on per-day total charts or where a
  fixed axis range is set.
- A chart note dated before the first reading does not move the chart's left edge. Notes after the
  last reading do stretch the right edge.
- Zoom works differently by platform: pinch on Android, drag across a span on the web and iOS.
  Each has a "Reset zoom" control.
- Blood-pressure panels do not show the "extreme reading pulls this average" note, and the
  blood-pressure category comes from the plain means.
- Sparkline tiles plot one value. A blood-pressure tile draws systolic and names both ranges in
  text.
- An empty custom range that ends before your newest reading says only "No readings in this
  range.", because a newer reading does not prove the range was empty for a reason.
- Readings saved before the plausibility bounds existed were not cleaned up. Find and fix them in
  the outlier review.
- The data-quality page uses only unencrypted data, so it reports counts and dates. It cannot say
  that readings are free of duplicates or that their values agree.
- A custom series you typed by hand stays separate from a device series of the same name. Custom
  names are prettified for display only; the stored name does not change.
- The server does not work out BMI from height and weight; the apps do. An imported BMI reading is
  stored as its own series.
- In the offline archive viewer, a person's age for the BMI category is measured on the date the
  archive was made, not today. With "Everyone" selected there is no person, so the adult category is
  shown.
- The "Choose a range" offer appears only when you add a single reading in the log dialog. It is not
  offered in the day sheet, in voice or document review, or for per-day totals.
- Screen time has no built-in typical range, because there is no clinical normal. It is judged only
  against a range you set.
- Peak flow has no population range; its zones are a percentage of your own best in the window.
  INR defaults to a 2.0 to 3.0 range, which a personal range replaces.
- Population percentiles for resting heart rate, blood pressure and BMI are approximate: five
  percentiles by sex in three broad age bands, shown as context with a disclaimer.
- Growth charts shade the 3rd to 97th centile range, with lines at the 3rd, 50th and 97th, because
  the bundled reference holds only those centiles. Percentiles between them are interpolated. The
  shaded band is a population range, not a target.
- Growth charts in the offline viewer show a percentile per reading but no shaded reference band,
  and need a full birth date.
- Measurement reminders are for a day, not a time of day, and fire on the day. In the month
  calendar every shown occurrence of a recurring reminder opens the same reminder, and resolving
  it moves the current occurrence on, not the future day you clicked.
- The CSV export puts an apostrophe before text cells that start with `=`, `+`, `-` or `@`, so
  spreadsheets do not run them as formulas. Numbers stay numbers, and re-importing the CSV does not
  remove the apostrophe. The portable archive's JSON is exact.
- The day sheet for entering past readings sends each row on its own. A run can finish part-way;
  the rows that failed keep their state for a retry. On the web that state is lost on reload. On
  the phones the sheet takes its person, series and unit from the single-reading form; on the web
  you can change them in the sheet until the first row is sent.
- A link from a measurement to the importer carries the person and series only. The import preview
  has no metric filter, so the file may hold other measurements; the banner says so.

## Condition hubs

- Hubs have one layout per person, shared by every login in the family, tiles that are ordered and
  sized rather than placed freely, and no scheduled hub reports. Composite scores such as
  readiness are not available as chart series.
- A hub cannot be shared by link: a link opens a copy sealed on a family device, and hubs have no
  sealed copy yet. Print it from the web app instead.
- Phones cannot print a hub. Hub layouts cannot be edited offline.
- Tiles for documents, medications and screening show current state and do not follow the hub's
  time window.
- A custom hub window is at most 3660 days.
- One hub request decrypts at most 200,000 rows (`DM_HUB_DECRYPT_BUDGET`). The count is
  conservative, so a tile can say "Too much data for this window" even when the readings shown
  would fit. Choose a shorter window.
- Correlation tiles need at least 14 days with both series. Where the person's time zone is not a
  whole number of hours from UTC (for example +05:30), they compare UTC days, and the tile says so.
- The carbohydrate panel shows a daily total trend only, with no per-meal view, carbohydrate ratio
  or bolus calculation.
- Hub tiles in the phone apps do not know the person's birth date, so the adult upper-limit check
  for nutrients is off there. The web share pages have it.
- On the web, tiles are reordered by drag and drop with a mouse. Touch and keyboard users use Move
  up and Move down.
- On an iPad the hub grid shows at most two columns, because the content column is capped in width.
- Live updates refresh hub data after a two-second pause, so a steady stream of updates delays the
  refresh until it stops.
- On the phones, starred hubs appear as a Shortcuts card and as app-icon quick actions. A hub marked
  private is never put in a launcher shortcut.
- If an imported archive has a hub tile for a medication that was not in the archive, the tile
  shows as unavailable.
- The regimen lanes under a chart show every medication taken in the window, because medications
  have no drug code or condition link to filter by. Up to five lanes show by default; pick the rest
  yourself. A lane says a medication was taken, never that it caused a change. Dose changes are
  marked at day precision with the note as written. There are no treatment-cycle lanes and no tap
  to inspect a lane.

## Labs and reference ranges

- The lab catalogue is a curated set of common tests, not all of LOINC. Its suggested ranges are
  typical adult values, not specific to age, sex or laboratory method.
- Automatic flags are low, high or normal against the range on the result. There are no built-in
  critical thresholds: "critical" comes only from the flag printed on the report. A result with no
  range is not flagged.
- You cannot set a personal range for a lab test. A result is judged against its report's range or
  a suggested range you accepted.
- Lab numbers follow the device's number format, so on a device that uses a decimal comma, lab
  values show a comma while vital signs show a point.

## Medications, supplements and reminders

- A dose record says only "taken" or "skipped". A missed dose cannot be told apart from a dose never
  logged, and the apps do not guess. The phone checklist never marks a slot "Missed" during the day.
- A skipped dose counts as not taken in adherence. The percentage does not separate it from a missed
  one; the dose history does.
- A partial dose counts as a full dose in adherence, reminders and the chart lanes. A partial dose
  logged by voice keeps its real amount on the record.
- Adherence reads "As needed" only for as-needed items. Any other item without a 30-day figure
  reads "Not enough history".
- Adherence covers only the days since the last change to a schedule's doses, and starts the day
  after that change. Earlier schedules are not kept, so earlier days cannot be scored.
- A monthly dose schedule can use days 1 to 28 only. A schedule holds at most 12 dose times a day.
- The duplicate check when you add or restart a medication matches the exact name only (ignoring
  case and spacing) for the same person and kind. It does no fuzzy or class-based matching and
  never merges entries. Voice and intake forms never read private medication names to check, so
  they refuse to add an item when the person already has a private one of that kind; add it from
  the medication form.
- A reminder linked to a medication or supplement takes its title from the item. Editing the
  title in the calendar does not stick. Private items show the neutral titles "Medication
  reminder" and "Supplement reminder".
- Reminders arrive at a set time only for dose schedules that have a time zone. Schedules without
  one, and measurement reminders, arrive by date, when the app next checks. Items saved before dose
  schedules existed have no time zone, show no "next due" label and stay that way until you save
  them again.
- On Android a timed dose reminder normally arrives within about ten minutes of its time. On a phone
  that has been idle for long it can take up to about an hour, because the app does not ask for the
  exact-alarm permission. Battery restrictions set for the app can delay it further. Once
  a dose's day has ended, its reminder shows only until two hours after the dose's time, or after
  the end of a snooze.
- On Android an offline dose reminder says only "1 reminder due". It uses the schedule from the last
  time the app reached the server, so it can appear for a dose logged on another device.
- Calendar occurrences have no on/off switch. A cancelled or completed occurrence stays in the
  history. Treatment-cycle reminders are created by the server only.
- Without an account time zone, the server uses its own date while the apps use the device's.
- Turning a stopped item back on re-creates its reminders with no advance notice.
- For supply tracking, a dose whose amount cannot be read counts as one usual dose, and one-off
  doses not linked to a regimen do not reduce supply. Supply is not part of the caregiver overview,
  voice cannot record a refill and the public API has no supply sensor. The number of prescription
  refills left is not tracked.
- Tapping a low-supply notification from the system opens the app but not the item. Tapping it in
  the app's notification list does.
- The supplement catalogue holds name, typical dose, unit and form for quick adding. It has no
  active ingredients, upper limits or interaction warnings, and DossierMD does not check
  interactions. A supplement picked from the catalogue has no nutrient amounts; add them on the
  custom or edit form.
- The built-in list of FDA substance codes covers a small set of common supplements. Other
  substances get a code only after the operator imports the NIH supplement label database from a
  file they supply.
- Medications are not linked to conditions, so a condition hub in the offline viewer shows the
  whole active regimen.
- The home-screen widgets list only items due today, plus as-needed items.

## Nutrition

- There are no recipes or meal templates. Goals are flat daily targets, with no cycling by day and
  no budget adjusted for activity.
- Serving conversion covers weight and volume (grams and ounces, millilitres and fluid ounces).
  Count units such as cup, slice or capsule are shown as they are. Calories stay in kcal and
  macronutrients in grams.
- The food catalogues start empty on a new server until the operator imports them with
  [`import-usda` and `import-off`](cli.md). Until USDA FoodData Central is loaded, micronutrient
  tiles say "Not tracked". Open Food Facts carries only the EU-mandatory panel.
- Imported foods are stored per 100 g with ten tracked nutrients. Allergens, ingredients and
  processing grades are not imported. USDA data has no update feed; refresh it by importing again.
- Upper-limit comparisons read "not assessed" by default. A general adult comparison is a choice you
  make each time, offered only when the person's age falls wholly in an adult band. Children,
  other life stages and unknown ages stay unassessed, and vitamin B12 has no established upper
  limit.
- Nutrients recorded with supplements are counted in the apps only. Reports, hubs and the offline
  viewer count food only and say so, so magnesium's supplement-only limit cannot be checked there.
  Supplement nutrients are estimated from the item's current label, not the label at the time of the
  dose, and doses with an unclear amount are left out and counted.
- Offline, the phones show the day's known amounts as a lower bound. They can warn about a known
  excess but do not say "within the limit" until a live read succeeds.
- Estimating a meal from a photo or a description needs a connection, and is not available in the
  public demo.
- Meal photos from a restored backup, an imported archive or the demo have no recorded uploader,
  so they are never sent to an external vision service.
- The Open Food Facts credit shows under food search and on a chosen product, not on diary rows
  logged from it.
- Nutrition and exercise trend charts end on the day you are viewing. A custom range sets only the
  length there, while glucose and sleep charts follow exact start and end dates.

## Exercise

- Estimated one-rep max, volume, records and calorie estimates are worked out in the app and never
  stored, because workout numbers are encrypted.
- Duration and pace keep the precision of the stored data. Precision lost at entry, or in an older
  report that stored whole minutes, is not recovered.
- Live GPS recording is on Android only. iOS and the web import and show routes.
- Route maps load map tiles from a tile provider (OpenStreetMap on the web and Android, Apple on
  iOS), which tells the provider the route's rough area. The offline viewer draws routes without
  tiles.
- There are no daily streak penalties, points, levels, badge walls, public segments or
  leaderboards, which would conflict with keeping location private. Social features stop at
  sharing and copying routines with a connected family.
- An activity that fits more than one Exercise view goes by a fixed rule: sport, mixed and other go
  to Sport, and HIIT goes to Cardio.
- Only the Classes view has its own feature flag. Overview, Strength, Cardio and Sport follow the
  single exercise flag.
- Health Connect sync on Android writes a daily exercise-minutes reading beside imported workout
  sessions, so the same activity appears in both places. A workout keeps the
  values it was first stored with, also when its source app changes them or adds the distance later.
- The Exercise hub's wearables card shows only measurements already synced. It is not a
  connection, and there is no distance tile.

## Sleep, journal, cycle and pregnancy

- Sleep stages come only from devices. There is no manual stage entry.
- If you log sleep by hand without an asleep total, summaries show a labelled time-in-bed figure.
  Time in bed is never counted as sleep, and no asleep figure is estimated from it.
- Nights stored before the source of a sleep total was recorded keep their old total separately and
  count as unknown in averages, readiness and short-sleep factors until you enter an asleep total.
  Deleting such a night offers no Undo, and the confirmation says so.
- Cloud connections import main sleep only. Naps, rest periods and deleted sleep periods are left
  out; if a day has several long sleeps, the longest wins.
- A cloud night never replaces a night from the phone.
- The words of a journal entry that was saved with version 0.2.0 or earlier can't be read by a
  newer app, which shows the entry as locked. Its mood, tags and date still show. Delete the entry
  before you write on that day again.
- The written text of a journal entry by a person with their own login is encrypted by their app
  under a key the server never holds, until the author shares the journal. The mood and other fields are stored under the family's
  private key, so anyone with the family recovery phrase can read them by restoring a backup.
- The words of a shared journal are shared by the author's app,
  on a device where the author agreed to it. A voice note, or an entry written on another device or
  offline, reaches the family when the author next opens the journal on such a device. Until then the
  family sees its mood and tags. The author is asked again after signing out.
- The app shares only words that were written in that journal. Entries that came with an import or
  from another family stay locked in a shared journal. The
  author sees how many when they share the journal, and later only those among the days on screen. To
  share one, open the entry, change the words and save it.
- Update DossierMD on all your devices together. An app older than the one that saved a journal entry
  can't open its words, and shows the entry as locked until the app is updated.
- You can't add a voice note to such an entry. Open the entry and type there instead.
- Making a journal private again closes it to the family at once, but the words are locked with the
  author's own key only when their app finishes, on a device that has the key. A backup made while
  the journal was shared keeps the words, and the family recovery phrase opens it.
- Sharing a journal gives read access only. A co-member cannot write in it or share it on.
- The journal and the free-text note on a sleep entry never go into reports, shares, global search
  or the assistant. Mood insights are worked out on the device.
- A journal of a person who never had a login can be read by members and admins. Once a login is
  linked, removing or moving that login seals the journal for everyone, including its author, until
  the same account is linked again.
- Cycle tracking has no perimenopause score and no fertility or contraception prediction, which
  would need validated models. It offers logging, a temperature chart and an irregularity insight.
- Cycle data is imported automatically only on Android, from Health Connect. Flow maps to light,
  medium or heavy; spotting is not imported. There is no file import for cycle data.
- The intimacy quick log records only for yourself. To log another adult's day, use "Cycle day".
- The Pregnancy page's weight card links to Measurements; it does not draw its own chart. There is
  no separate pregnancy symptom log.
- Automatic screen-time sync is Android-only, because iOS does not let apps read Screen Time. On
  iOS and the web it is entered by hand. No platform has a per-app breakdown.
- On Android a session still open at the end of the usage data is counted up to now, which can
  overcount a day. Re-sync covers the last 7 days and skips days whose value is zero. Delete a
  wrong value on the Measurements page.

## Search, the assistant and voice

- Global search over encrypted names builds a short-lived index in the API process's memory,
  kept for 90 seconds by default. There is no stored index, because one would reveal which words
  repeat. A change drops the index in every API process, except that a new custom measurement series
  from a phone sync or a file import is found once the index expires. While Redis is unreachable, a
  process can also miss a change made by another one until then. A family beyond the index limits
  gets a slower, truncated search. See [search settings](configuration.md#search) and
  [search over encrypted data](../explanation/security/encryption-model.md#search-over-encrypted-data).
- Search does not cover journal text, cycle logs or the shared reference catalogues. Recent
  searches are not remembered.
- Your own private medications are searched separately and never enter the shared index. That
  search reads at most 500 private medications and returns at most 50 matches, and says "Some
  results are not shown. Refine your search." when it stops early.
- The assistant rebuilds and decrypts a short health summary (about 20 items per area) for every
  message. Its suggested follow-up questions are fixed per source type. Without a language model
  configured, it answers with extracts.
- Assistant messages have no retry key, so a retry after a lost answer can store the exchange
  twice. Older assistant conversations whose author or sources cannot be verified stay unavailable.
- The AI assistant connector does not cover journal or mood writes, recurring events, document
  contents, or cycle, genetics, insurance, intake and inbox data. Its writes store the
  normalised unit, not the spelling you used, and its write previews do not show the apps'
  checks for a big jump or swapped blood-pressure values. See
  [Connect an AI assistant](../how-to/integrating/connect-an-ai-assistant.md).
- AI record explanations cover records, documents, lab panels, medications and supplements, never
  journal entries or private items. They do not highlight the source on a PDF page, cannot be
  shared publicly and offer no free-form chat. Medical terms outside a reviewed list are left
  unexplained. Generated explanations are off by default; the basic mode (source details and
  reviewed definitions) works without a language model. Documents read before extraction details
  were kept show their text coverage as unknown.
- Voice is tap to talk. There is no wake word, and every voice entry needs an explicit confirm.
  Saying a number of tablets ("two", "both") logs one dose; the confirm card tells you to log it
  again.
- Voice logging needs a connection, because the server reads the spoken text. Offline, the phones
  point to the quick-log buttons, which do queue offline.
- Smart speakers are not supported, because the speech would be processed by the speaker
  maker's service.
- Android uses only the on-device recogniser, on Android 12 (API 31) and later; where it is missing
  or lacks your language, you type instead. iOS uses the on-device recogniser. The browser's
  built-in speech recognition is not used, because it sends audio to an outside service. In the
  browser, the in-page speech model cannot be biased toward a person's medication names; the
  server tier can.
- Pressing and holding + to start talking is on Android and iOS only. On the web, start voice with
  the microphone button.
- The AI sidecar's own model address must be inside your deployment unless `DM_AI_EXTERNAL_ENABLED`
  is set. Changing AI settings in the operator console needs the super-admin role. See
  [Turn on AI features](../how-to/self-hosting/enable-ai-features.md).
- Spoken entries are turned into text and parsed on the server, so the server reads what you
  dictate at the moment it is parsed, including a journal note. Type the note instead if you do
  not want that.

## Sharing, reports and links

- Photos shared through a link or the API lose their location and device details, but a shared
  PDF is sent exactly as stored, so photos inside it keep their own details, such as where they
  were taken.
- Scheduled report emails carry a revocable, expiring, password-protected link, never a PDF. A
  compromised mailbox then holds a link, not the health data.
- A scheduled report whose email the mail server refuses is tried three times in all, on daily
  runs, and then skipped until its next date. A temporary failure is retried daily for as long as
  it lasts. Only the schedule's status says so; nobody is emailed about it.
- If the worker stops while it sends a scheduled report, it finishes that send within about an hour
  of starting again. An email that may already have left is not sent again, and the schedule then
  says that delivery is unconfirmed. Redis keeps the record of what left for one day. After a
  longer stop the report counts as unconfirmed and waits for its next date. If Redis lost its data
  or `DM_JWT_SECRET` changed during the stop, the recipient can get a second email with a new link,
  and the first link stops working.
- A report link's label is stored unencrypted. Do not put health details in it.
- Reports keeps saved templates, schedules and links, but no list of earlier generated reports. A
  report is built when it is opened.
- The doctor report carries the person's birth year, not the full birth date, so it shows an
  approximate age.
- Document and report links offer expiry and a password. There is no
  per-link download permission, no watermark and no choice of individual values.
- The phone apps create and share report links but have no report viewer and cannot print; the
  report opens in a browser.
- Shared reports, shared documents, invitations and intake forms open in the web app. The phone
  apps create and share those links but do not host the pages.
- If the answer to creating a report link is lost, the final button stays off until the list of
  links is reloaded, because creating a link cannot be safely retried.
- Disconnecting from another family revokes only your outgoing shares. A recipient cannot hide
  shares they received; only the owner can revoke them. A disconnect that revokes shared records
  destroys their key and cannot be undone.
- Connection QR codes work only inside the app. There is no system link handler or command-line
  pairing. Codes are not in backups or archives, so after a restore you create a new one.
- If two admins have the emergency-access panel open and one creates a new one-time link, the other
  panel keeps showing the old link until it is reopened. The old link fails when opened.
- Shortening an emergency-access grant's link lifetime does not shorten a link already released
  under it. Revoke the link, or switch the grant off, to end it sooner.
- A sharing confirmation is tied to the current access token, so a token refresh within its five
  minutes asks once more.
- A collection download that is cut off part-way may not send its "link used" notification.
- An archive made by the CLI or the worker shows dates in UTC.
- An intake link can be used up to 100 times (10 by default). A used-up link stops working and a
  new one is needed. A family can hold at most 100 unreviewed questionnaires. Intake links are not
  in backups or archives.
- The public intake form is lenient: partial coding is saved as free text, an out-of-range
  procedure year saves no date and an incomplete embedded screener is skipped. An intake writes to
  one person only. If a submission's answer is lost, the form can retry it only while the page stays
  open, for at most six days; after a reload, check pending submissions before filling it in again.
- A shared chart of one custom measurement series is withdrawn when a reading in any custom
  series of that person changes, because shared copies name custom series as one group. Share
  the chart again if it is withdrawn.
- If changing a scheduled report's password fails, or its answer is lost, the app shows no
  password and asks you to set a new one. Recipients cannot open the reports it sends until you
  do.
- A released emergency-access link and every new share link that carries its own key are kept
  only on the screen that made them. Copy the link before you leave or reload the page. An
  emergency release can be issued again.
- On iPhone, scheduled reports and emergency copies are prepared only while the app is open.
  Open the app from time to time to keep them current.

## Devices, wearables and file imports

- Cloud connections read at most 90 days back, with a two-day overlap. One sync waits at most 60
  seconds in total for rate limits; after that it is partial and the next run retries. A reading
  that conflicts with a stored one is left out and the stored one stays as it is. There is no
  per-reading review of conflicts.
- When a stored reading can't be decrypted, a cloud sync leaves out its own version of that reading
  and does not ask for it again. A file import leaves out the file's readings from the same times,
  because it can't tell whether they are already stored, and says how many.
- A stored reading that can't be decrypted does not block other readings on its day, but it keeps
  the family's prepared chart totals switched off. After you delete it, the server switches them
  on again within about a week. The server
  holds no key, so its totals are rebuilt while someone who may edit the family looks at a chart.
  A long history takes several visits, and its long charts show single readings over a shorter
  period until then.
- A custom series name typed while the app has no keys keeps its own
  spelling. "ketones" then stays a separate series from "Ketones". A reminder for a custom series there
  takes the spelling of the newest reading as soon as the app has the keys, and until then it can stay
  due. A private reminder keeps its own spelling, and only readings with that exact spelling meet it.
- Switching an integration off in the operator console hides it and stops new connections. It
  does not stop existing ones, and phone sync and file import stay open.
- Integration targeting by family or country uses the signed-in person's family and their
  self-declared country, not the connected person's.
- Reconnecting reuses the person's oldest connection for that provider. Older duplicate
  connections are not merged.
- Connections restored from a backup, and old connections with no recorded connecting account, stay
  off until a signed-in person reconnects them. Their readings are kept.
- Strava is switched off unless an operator turns it back on with their own Strava app
  (`DM_ENABLE_SWITCHED_OFF_CONNECTORS`, see the configuration reference). While it is off, stored
  tokens are deleted without telling Strava, so revoke DossierMD in your Strava settings. Workouts already imported are kept. Strava workouts can still arrive as
  a GPX or TCX export, or through Health Connect on Android.
- Fitbit's legacy cloud API has shut down. Existing connections show as discontinued and their
  readings are kept. Sync Fitbit through Health Connect or Apple Health, or import a Fitbit export.
- Google has no server-side sync. Google data arrives through Health Connect in the Android app or
  a Takeout file. The Google Fit importer reads only the daily activity summary file.
- CSV import recognises the documented column names only. There is no column mapper.
- FreeStyle Libre live sync runs only in the phone apps, so the LibreLinkUp password never reaches
  the server. The web offers the CSV history import. Only recent readings are available live;
  import older history from a CSV file. Readings uploaded by older phone builds were rounded when
  converted to mmol/L, and that cannot be undone.
- On Android, readings broadcast by a glucose app wait in a buffer of the newest 60 readings. During
  a long upload outage, older readings are dropped. The Integrations card counts them.
- When a glucose app and the LibreView connection on an Android phone both file to the same person,
  their readings carry no source app. Readings the glucose app sent before LibreView was connected keep
  their label, so the first LibreView sync can store some of the same minutes a second time.
- Dexcom readings that come through Health Connect arrive on the Health Connect sync schedule, and
  the Dexcom app writes them late. Use the Dexcom connection for near-live readings.
- Polar is off by default. Its sleep covers the last 28 days and its exercises the last 30 days of
  uploads after registration. A workout done before registration but uploaded after it is stored
  twice. Polar has no nap flag, so there is one night per wake date. A route too large to read, or
  one that fails to load three times, is skipped: the workout keeps its totals and shows no map.
- Oura active calories, walking-equivalent distance, temperature trend, profile weight and height,
  and heart rate and HRV within sleep are not imported. Oura's sleep score is not used as perceived
  sleep quality. Unknown Oura activity names are stored as "other".
- Health Connect is read when the app opens and by a periodic background job. There is no listener
  for changes, so a reading written in the background appears on the next run. A reading that an app
  writes late is picked up for up to a year back. If the phone did not sync for about 30 days, only
  late readings of the last three days are. A value that an app changes after more than three days
  keeps its first value in DossierMD, except a day's total, and one it moves to another time
  appears at both times. An old reading, night or workout that you deleted in DossierMD comes back
  if its app writes it again. When you allow a further type of data after the first
  sync, its history from before the last three days is not imported; use "Re-import" for it. A
  record deleted in Health Connect stays in DossierMD. A window with an extremely large number of
  records reports itself incomplete rather than dropping data.
- Apple Health is read when the app opens and by background runs that iOS schedules. A background
  run sends only the last days. The rest of the first year, and what an app writes late with an older
  date, is sent while the app is open and unlocked, for up to a year before the first sync. If you
  belong to several family units, it goes to the unit where that sync began, while that unit is open. A value
  that an app changes after more than three days keeps its first value in DossierMD, except a day's
  total. An old reading or night that you deleted in DossierMD comes back if its app writes it again.
  A record deleted in Apple Health stays in DossierMD.
- The phone apps have no on/off switch per Health Connect source; choose which apps share data in
  the system Health Connect permissions. The Health screen shows permission state, the latest value
  per type from the past seven days and each source's lifetime reading count. There is no sync
  history or per-type trend.
- Samsung Health data comes through Health Connect only.
- HealthKit does not tell apps whether read access was granted, so an empty first sync is treated
  as no data yet. iOS stores heart-rate variability as `hrv_sdnn`, which is not comparable with the
  Android `hrv` series.
- The source app is empty for daily totals from Health Connect and HealthKit, for the glucose
  monitor path and for manual entries.
- When a cloud connection covers a kind of reading, matching phone readings after the coverage
  start are skipped. Connecting never deletes earlier rows, and old readings from different
  sources are not de-duplicated. The connection card lists every kind it might cover. Daily totals
  that mix sources, LibreLinkUp pulls on the phone and glucose broadcasts are never skipped. When the
  phone and a cloud connection both report a day's steps or calories, the day's total counts the
  cloud connection only ([ADR-0076](/adr/0076-one-source-per-day-for-totals)). A total you type in
  yourself is still added on top. A
  connection revoked after a successful pull can keep phone readings of its kinds skipped for up to
  the 90-day window. When a pull skips a malformed row, phone copies of that kind are accepted until
  a pull that reads every row. Later pulls read only recent days, so phone copies from the rest of
  the period the first pull read, up to 90 days, are still accepted until you reconnect. After an
  outage longer than a pull can reach back, phone copies are accepted for the days no complete
  pull read: import the phone's history again to fill them. If only part of the connection failed
  in that time, a reading the cloud did deliver is then listed twice.
- If you belong to several family units, your readings are copied to your profile in each. A phone
  reading is not copied to a unit whose own cloud connection covers it. After you remove that
  connection, import the phone's history again to copy those readings. When the connection is in
  the other unit, the phone's reading stays beside the copy of the cloud's.
- When two of your units each hold the same phone or device reading, each unit lists only its own,
  so the two can show different values. Readings match when the person, metric, time and app are the
  same, also when no app is named. If you delete a unit's own reading, the copy from the other
  unit can appear in its place. A phone that sends a reading again while it has no access to the
  family's keys can't be matched to the stored one, so that unit lists it twice until the phone sends
  it again with the keys. A reading in this unit's packed older history can be listed beside the
  other unit's copy, or hidden by it, after this unit is restored from an encrypted backup or after the other unit
  is erased.
- When you delete a reading, its copies go from every unit you can edit. A unit you may only read,
  or have left, keeps its copy. A reading you change is not changed there either, and replacing
  another person's reading changes it only in the unit you are in. If you can edit that unit again
  later, a day's total or a typed reading that you deleted and entered again is listed there beside
  the old copy, so that day's sum is too high, and an old copy that a newer one hid is listed again
  if you delete the newer one. Delete the old copy in that unit. If you move out of such a unit with
  a copy of its records, or restore its backup, the old copies count as your own readings there and
  can be copied to your other units.
- When you can edit a unit again after a time when you could only read it, that unit is not brought
  up to date. Readings you added in your other unit in that time are missing there, and readings
  that changed in that time keep their old value. Only daily totals, such as steps, and custom
  series of the last three days are corrected, at the phone's next sync with the app unlocked. For
  other readings from Health Connect or Apple Health, use "Re-import" on the phone's Health screen,
  in the unit that your phone syncs to. If a typed reading is missing, delete it in the unit where
  you entered it and enter it again. Do both only once you can edit all your units: a unit you can
  still only read keeps the old copy. You can also correct an old value by hand. The apps have no
  step for missing readings from other sources.
- "Re-import" sends again what the phone still holds and lets the app read, for at most the last 365
  days, or about 30 days on Android without access to past data. Each reading replaces the stored
  one of the same app and time, so your corrections and notes on those readings are lost, and phone
  readings that you had deleted come back. A reading whose time you had changed stays, and the
  phone's own is added beside it. Nothing else is deleted: a duplicate that the phone no longer
  reports stays until you delete it by hand.
- A night or workout from a cloud connection stays deleted once you delete it, including after you
  reconnect. DossierMD keeps the night's date or the provider's workout ID, and nothing else from
  the entry, so it can skip that item. The encrypted backup carries this list; the portable archive
  does not. Entries that the phone uploads have no such list, so a phone re-import can bring a
  deleted one back, including its own copy of a workout you deleted.
- Readings imported before sources were recorded cannot be attributed to a provider, and readings
  from a file imported before then show the generic "Health app" label. Newer file imports show the
  file format as their source. Unattributed readings can overlap newer readings from the same
  provider.
- One file import parses at most 20,000 readings (a blood-pressure pair counts as one) and writes
  at most 10,000; a warning says when the rest of the file was not read. Uploads are capped at
  25 MB by default, and a ZIP export at 200 files and 100 MiB unpacked. Many complete Apple Health
  exports are larger; use the iOS app's health sync instead.
- A corrected vendor night shorter than your recorded time to fall asleep is skipped at every sync
  until you edit that time.
- The Home Assistant integration writes only measurements, doses and events, matching the public
  API. Everything else is read-only. See [Set up Home Assistant](../how-to/integrating/set-up-home-assistant.md).
- On Wear OS, DossierMD offers tiles and complications for third-party watch faces, but no watch
  face or watch app of its own. Complications offer text, ranged-value and goal-progress types, not
  images or sparklines. Some older Wear OS devices do not offer third-party tiles. On iOS, widgets
  cover the lock screen and the watch; there is no separate watch app.
- The biological-age estimate needs fasting glucose; a random glucose reading is not accepted.
- A cloud connection's steps and calories for a day appear once that
  day is over everywhere, at 16:00 UTC the next day. The phone's own total, if there is one,
  shows until then.
- When a phone syncs in the background, or a cloud connection pulls without a member's device,
  new readings are added but a corrected value for a reading already stored is not applied. The
  correction lands at the next sync made while the app is open. A cloud correction that arrives
  only in background pulls, for a day the connection has already passed, can be missed. This
  includes a night's figures, such as heart rate variability, that the provider reported while you
  were still asleep.
- A cloud connection's figure for today, when it arrives before 10:00 UTC, has the time of that sync
  until the server moves it to 10:00 UTC, within about an hour after that time. Until then, charts
  that group by UTC day can show it on the day before in places far ahead of UTC, such as New
  Zealand. If you have connected the same wearable in two families, today's figure can also be
  listed twice until then.

## Mobile apps and offline use

- Offline, the phone apps record new entries only, such as doses, readings, journal days, sleep,
  episodes and new workouts. Edits and deletions need a connection. An entry waiting to be sent
  cannot be changed or deleted until it has been sent. Creating a calendar event, a record, a
  regimen or a catalogue entry, confirming a food batch and uploading a file are not queued; their
  forms keep what you typed while they stay open. See
  [entries made offline](../explanation/security/devices-and-offline-data.md#entries-made-offline).
- The offline copy holds document, photo and route details but not the files. It holds 90 days of
  measurements, thinned, so offline growth charts, the full readings table and wide charts show
  those 90 days, and the blood-pressure and household checks on the home screen are left out.
- Clinical records, the family tree, treatment and assessment data, exercise catalogues and
  routines, nutrition trends, links between records and documents, and care-team contacts are not in
  the offline copy. Screens that need every family record (family tree, family history, condition
  tracker index) do not open offline. Account, report and sharing actions, the assistant, search
  and connections need a connection.
- The offline copy keeps the last data of each hub only when it is at most 256 KiB, for at most 20
  visible hub layouts per person.
- A screen opened online keeps what it loaded through an outage. A screen first opened offline shows
  only what the offline copy holds, and says "not cached on this device" for the rest.
- Meal estimation, document review imports and the voice assistant need a connection.
- The phone apps treat any server error (5xx) as "could not reach the server", so a deliberate busy
  answer from the server also sends reads to the offline copy and quick logs to the offline queue.
- An entry the server refuses stays encrypted on the phone for review, retry or discard. Retrying
  it unchanged sends the same entry again, and the server decides again.
- A queued entry is resent for up to 358 days. An older entry, or one whose phone clock was since
  set back by more than a day, is held for review instead: the person checks the saved history, then
  enters it again or discards it. A deliberate clock change cannot always be detected.
- Entries already sent stay encrypted on the phone for up to 30 days, until the offline copy
  confirms them. Unsent and refused entries do not expire.
- Widgets read from the server only. An app opened offline cannot refresh them; they keep the last
  data and say "Not synced today" after midnight.
- Lock-screen detail is on by default. On a phone whose lock screen shows widgets or notification
  content, a medication name or a reading is visible without unlocking unless you turn lock-screen
  detail off or turn on the app lock, which hides them there.
- The app lock does not hide home-screen widgets. They keep showing their last values while
  DossierMD is locked; remove a widget to keep its values off the home screen. The
  duress PIN clears them, so widgets that go blank can show an onlooker that the empty app is a decoy. On iPhone, Today View counts as the home
  screen, and iOS can show it on a locked phone unless you turn that off in the phone's settings.
- With the Android app lock on, reminder checks cannot sign in after the app was closed by the
  system, because the tokens are sealed until unlock. This includes timed dose
  reminders. Reminders catch up at the next unlock.
- Biometric unlock on Android needs a strong (Class 3) biometric. Weak face unlock counts as
  unavailable.
- On Android phones with StrongBox secure hardware, the first offline open of a large dataset is
  slow. Later reads of the same data come from memory.
- When a session expires, drafts in progress (a workout and its GPS track) are cleared and the app
  lock is turned off. The offline copy and unsent entries are kept for the same person. Turn the
  lock back on after signing in.
- A half-finished routine replacement, or a route file picked for import, is held in memory only
  and is lost if the system closes the app before you retry.
- Signing out deletes exported archives and backups from the app's cache, even if another app is
  still about to share one.
- Android release builds write nothing to the system log, so health data cannot leak there.
- The opt-in live glucose service on Android does not restart after the phone reboots; it resumes
  when the app is next opened. The periodic background sync covers the gap. With the screen off, a
  check can come later than the chosen interval, because the phone is kept awake only during a check.
- Android may delay background work after a network outage, so entries made offline can reach the
  server later than the connection returns while the app stays closed.
- "Wi-Fi only" does not apply to glucose sync, reminders, offline-copy refresh, sending offline
  entries or live updates. Android's Data Saver setting is not consulted; only metered networks
  are. Transfers you start on mobile data ask first.
- The Low, Balanced and High background levels exist only on Android. iOS background tasks are not
  enabled, so iOS syncs when the app is open, and its widgets refresh from live updates, app opens
  and HealthKit background delivery.
- Taps on notifications, widgets and shortcuts are remembered only while the app is running. There
  are no universal or app links into the phone apps.
- The iOS app shows the plan status without a purchase link.
- Phones keep the per-metric unit you last used, and Android keeps its Today settings and quick-log
  counts, on the device only. Signing out clears the Today settings.
- On Android, swiping a dose to take it gives a five-second undo. Leaving the screen, leaving the
  app or rotating the phone saves the dose at once. Swipe actions exist only on rows you entered;
  lab results, the activity log and imported rows have none.
- Deleting a measurement on Android asks first and has no undo. The web offers an undo instead.
- The Android voice screen's "Captured this session" list is kept in memory. It shows captures since
  the app started, not the whole day, and is not shared between devices.
- Above 1.6 times font scale, the Android bottom bar shows icons without text so each target stays
  large enough. The icons keep their accessible names.
- On wide Android screens (840 dp and up), most list screens show the list and the detail side by
  side. Caregiver, condition hubs, Connections, dashboards and forms stay in one pane.
- Home signals state facts with their evidence and never claim a cause, such as a dose change
  moving a reading. The Android household alert covers blood pressure only.
- After a server upgrade, some older app builds stop working for some actions (for example live
  updates, creating API keys or passkey sign-in by password) until they are updated. In older
  builds, the "Use built-in default" switch on a range removes the person's range. Update the apps
  with the server.
- When the server needs a newer app, the "Update required" screen replaces the app. Anything
  typed into an open form and not yet saved is lost; saved and queued entries are kept. The web
  app does the same and keeps the session and stored data. An app that sends no version is never
  refused, and the operator console has no minimum version.
- A phone app that does not recognise the server's sign-in mode asks for an update and does not
  sign in. Against an older server that does not publish a minimum version, "Check again" can only
  say it could not check.

## Web app

- The web app has no offline copy and no offline queue, because a browser cannot hold keys the way
  a phone's keystore does. Offline, it keeps the session, says it is not connected and retries. A
  request waits 30 seconds (5 minutes for uploads, downloads and long server work).
- A browser cannot mark copied text as sensitive or expire it, so the clipboard protections for
  one-time codes and the Email in address exist only on Android 13 and later and on iOS.
- The web has no browser push notifications. The notification bell, live updates and email cover
  alerts.
- A browser cannot receive glucose broadcasts from other apps, record GPS in the background or read
  Health Connect or HealthKit.
- Some unfinished saves (an Undo waiting on the Exercise page, a form whose answer was lost) are
  kept only while the page stays open, and a lost save can be retried for six days. A reload loses
  them, because nothing medical is kept in browser storage; check the history before entering it
  again.
- Regularly refreshed reads that fail show an error and are retried every 30 seconds. A hidden
  tab does not refresh.
- The web hides Download on a background export once its expiry has passed by the device's clock. A
  clock far ahead of the server can hide it early; prepare a new export.
- Help articles for features the operator turned off are hidden from signed-in people. The public
  help centre shows every article.
- The account help article quotes the default consent wording. If you set
  `DM_ACCOUNT_POLICY_CONTROLLER`, the sign-up form shows your name but the help article does not.
- Home's "this week" runs from Monday to Sunday, not the next seven days.
- On phones, month-calendar events collapse to "+N more" and the family tree pans inside its frame.
- Every client is in English only, and account email is plain text in English. The Android app is
  laid out left to right.

## Backup, export and the archive viewer

- Every encrypted backup is a full copy of one family; there are no incremental backups. It does
  not hold logins and memberships, so pair it with a database dump. See
  [Back up and restore](../how-to/self-hosting/back-up-and-restore.md).
- An encrypted backup restores onto the version that understands its encryption scheme. Use the
  portable archive to move data between versions.
- The apps cannot restore an encrypted backup; restore is an operator task with the CLI.
- The encrypted backup keeps every journal entry and private lab panel, whoever can see them,
  because it is the only complete restore copy.
- Backups include files still waiting for a malware scan, because they copy encrypted bytes; the
  scan picks them up after a restore. The CLI restore keeps each file's scan result as it was in
  the backup and does not rescan. Restore only backups you trust, or run a rescan afterwards.
  Profile photos from a backup made before photos were scanned come back unavailable until they are
  scanned.
- Backups and archives leave out authority and login data: report links, templates and schedules,
  intake links, connection codes, Email in addresses and consent, audit rows, recovery codes and
  device history. A restore or import never brings back a share, a schedule or the right to receive
  mail.
- The portable archive is decrypted by design. Its outer passphrase is optional, so an archive
  downloaded without one is readable by anyone who has the file. A forgotten passphrase cannot be
  recovered. A passphrase-protected `.enc` archive must be turned back into its ZIP on a computer
  first, with the [unlock page](../how-to/self-hosting/open-a-protected-archive.md).
- The words of a sealed journal entry are in an archive only when
  their author downloads it in a DossierMD app. The app cannot add them to an archive of 4 GB or
  more, or of 65,535 files or more; it says so and saves the archive without them. Before an import
  the app takes the words out again. It cannot do that for an archive that another tool packed again,
  so it refuses that file: keep the archive as you downloaded it.
- An archive holds one family's own data. Connections to other families, shared records, sharing
  policies and login details (devices, sessions) are left out. Import adds to a family, and never
  restores the "this is me" marker.
- The archive leaves out a family's custom food, supplement and exercise catalogue entries,
  because each diary or regimen entry carries its own name and values. The offline viewer
  therefore cannot show "foods commonly high in" lists.
- Importing an archive through the apps is off unless `DM_ARCHIVE_IMPORT_ENABLED` is set. The CLI
  `import-archive` command always works. See [the CLI reference](cli.md).
- An archive import runs as one database transaction and cannot be resumed. Two imports of the same
  archive at the same time can both pass the duplicate check; the worst case is one extra copy.
- A document imported without its file (because the file was waiting for a scan or blocked at
  export) has a size of 0 and does not count toward the storage quota.
- An archive stores structured data twice (for long-term reading and for the viewer), so its size
  limit allows for that.
- Scan previews are not made for JPEG-LS, JPEG 2000 or lossless JPEG images, for slices over 25 MB,
  for frames over 25 megapixels, for slices that do not render within two minutes, or beyond 2000
  slices (`DM_ARCHIVE_DICOM_PREVIEWS_MAX`). The originals are still exported, and the viewer says
  why a preview is missing.
- The JSON export covers people, relationships, records and document details. The FHIR export
  covers people and records only: it is minimal R4 with unpublished DossierMD extensions, has no
  profiles and makes no conformance claim. Neither includes the original files. Everything else
  travels in the portable archive and the encrypted backup. See
  [Export your data](../how-to/self-hosting/export-your-data.md).
- Reference ranges travel in the portable archive but not in the JSON or FHIR export. The archive
  never carries suggested ranges.
- A downloaded archive keeps the viewer it was made with. To get newer fixes, guidance or data,
  export it again. Some details missing from the oldest archives and backups cannot be recovered on
  import: version 1 backups lack record coding and never carried care providers or document
  collections, and archives made before records could link documents import with no such links.
- The offline viewer has no live clock: its sleep window ends at the newest night in the archive,
  and it never fits the window to your newest reading. Sections the server works out (episode
  triggers, the hereditary and trigger parts of the report) are empty, assessments show their
  questionnaire key and score, and there is one daily summary per UTC day with no hourly detail.
- The offline viewer always shows private medication lanes, marked as kept private, because the
  archive is a copy of record. The live apps show them only on the person's own record. The
  caregiver overview is not in the viewer, because it depends on live account state.
- Sections you reveal in the viewer are hidden again next time. Opening search loads every dataset
  once per session. The viewer has no per-reading status column. Email (`.eml`), Word, RTF, CDA and
  plain-text files are download-only there, and archives made before files carried a safety check
  preview nothing by file type alone.
- Large families export in the background. At most two archive or backup builds run per API process
  and one per family; a busy build is refused at once with "Build is busy. Try again shortly." and
  a background export retries up to three times.
- A long backup or archive of a large family holds the family's encryption lock, which delays
  measurement packing, repair and key rotation until it finishes.
- See [file formats](file-formats.md) and [the offline viewer](../explanation/architecture/offline-viewer.md).

## Email in

- A sender is trusted only with a verified DKIM signature over the whole message whose domain equals
  the sender's domain or is a parent or child of it. Mail signed by a sibling subdomain is held for
  you to accept, and a signature that covers only part of the body never grants trust.
- Outlook `.msg` files and archives nested inside a ZIP are checked by the malware scanner only;
  the type rules do not open them.
- A ZIP attachment with more than about 65,000 entries, or more than 16 MiB of headers, is dropped.
  Split large exports or send loose files.
- A "Keep private" filing stores documents only. It never adds or changes appointments, claims,
  expenses or medications; add those on their own pages. A private item whose attachment scan was
  inconclusive cannot be filed with that attachment.
- Mail whose subject cannot be decoded is treated as private: nothing is extracted from it.
- Records added from the Inbox are filled in only with the person, the expense date and the linked
  file. Nothing is read from the email's text.
- A calendar invite with a custom time-zone name falls back to the account's zone. With no account
  time zone, a UTC invite time is converted with the email's own date offset, which can be an hour
  off across a daylight-saving change.
- A login that leaves a shared family stops receiving mail there, but its unfiled items in that
  family stay until they expire.
- See [Turn on Email in](../how-to/self-hosting/enable-email-in.md).

## Self-hosting and operations

- The development Compose stack (`docker-compose.yml`) does not start the isolated parser runner,
  so document uploads, health-file and route imports, meal photos and voice logging do not work
  there. The production file, `compose.selfhost.yml`, starts it.
  Restoring an encrypted backup needs a separate restore runner, which Compose does not provide.
  See [Run DossierMD locally](../tutorials/run-locally.md) and
  [Back up and restore](../how-to/self-hosting/back-up-and-restore.md).
- With `DM_EMAIL_BACKEND=console`, the default, the server prints every email, including invitation
  and share links, to its log instead of sending it. Set up SMTP before you invite real people. See
  [email settings](configuration.md#email).
- With `DM_EMAIL_VERIFICATION=false`, for servers that cannot send mail, sign-up and email changes
  are instant, and the sign-up and email-change answers show whether an address already has an
  account.
- Behind a proxy whose forwarding headers cannot be verified (`DM_CLIENT_IP_MODE=unverified_proxy`),
  DossierMD records no client address, devices show "IP unavailable" and per-network rate limits do
  not apply; per-account limits still do. Set `DM_CLIENT_IP_MODE` and `DM_TRUSTED_PROXY_PEERS` to
  match your proxy. See [client addresses](configuration.md#urls-origins-and-client-addresses).
- With `DM_PARSER_SANDBOX=false`, document parsing is off, and Email in's message splitting runs
  inside the API or worker process instead of a separate one. See
  [document parsing](configuration.md#document-parsing).
- A new server downloads the ICD-10 code set once by itself; an empty `DM_ICD10_CODES_URL` turns
  that off. A daily job checks each imported catalogue for a new release
  (`DM_CATALOG_RELEASE_CHECK_ENABLED` turns it off). It cannot check SNOMED CT, LOINC or the NIH
  supplement database, which you supply. New releases are never imported automatically, and a code
  set is updated only by importing the whole release again. See
  [reference catalogues](configuration.md#reference-catalogues).
- Re-wrapping the master key must run with the old `DM_MASTER_KEY` still set; the CLI says so but
  cannot check it. Only an owner, in the app, can change a family's keys, and the master key
  can be rotated on an installation that has families only after `DM_KHS_SEED` is pinned. See [Rotate a family key](../how-to/self-hosting/rotate-a-family-key.md) and
  [Rotate the master key](../how-to/self-hosting/rotate-the-master-key.md).
- The key service sidecar runs as a single instance. See [Run the KMS sidecar](../how-to/self-hosting/run-the-kms-sidecar.md).
- Nothing updates an installation by itself. Each release publishes signed images for amd64 and
  arm64, and the Compose file in the repository still builds its images from the checkout. See
  [Upgrade](../how-to/self-hosting/upgrade.md) and
  [Verify a release](../how-to/security/verify-a-release.md).
- Upgrade the API, the worker and the CLI together, and stop old workers first. Writers of
  encrypted data share a lock that older versions do not take. See [Upgrade](../how-to/self-hosting/upgrade.md).
- Some database migrations refuse to downgrade once new data exists. To roll back across one,
  restore a backup taken before the upgrade. Older application versions cannot read measurements
  stored in the newer format.
- The vector indexes for the assistant's document index are created by the database migrations
  only. A database built another way lacks them until you create them.
- The audit log table is not partitioned. Its size is bounded by retention.
- Security emails (a new sign-in, a changed sign-in email address, a password reset or recovery, a
  new passkey or API token, a full export) wait in the database and leave within about 15 seconds.
  They survive a restart. While the mail server or Redis is down they are tried again for up to 23
  hours, then dropped. Deleting a login first tries its waiting emails once, then drops them.
- Emails with a code or a link you asked for, invitations and share links are sent at once by the
  process that needs them. If that process stops first, the email is lost: ask for a new one.
- An email whose outcome is unknown is never sent again.
- An invitation waits at most 3 seconds for the mail server. If it has not answered, the app shows
  "share the link below" and the send carries on.
- Second-factor checks need Redis. While Redis is unreachable they answer a retryable 503 rather
  than skip their limits.
- Routine token refresh writes no audit row, so "login" audit rows are sign-ins, not activity.
  Operator console sign-ins send an alert email every time.
- PostgreSQL is the only supported database. SQLite is used for tests.
- The worker image carries a PostgreSQL 16 `pg_dump` at `/opt/pg16/bin`. If you run the worker
  outside the image, provide one there.
- Feature flags target everyone, named people or families, or a country. There is no percentage
  rollout. Country targeting uses the country in the person's profile, not their IP address.
- The weekly summary email holds counts only (overdue, upcoming, unread) and no medical content.
  It is sent only when something is waiting.
- Treatment-cycle writes are limited to 60 an hour per login, retries included.

## Security model boundaries

These are deliberate. Read them with [the threat model](../explanation/security/threat-model.md)
and [what an attacker gets](../explanation/security/what-an-attacker-gets.mdx).

- DossierMD decrypts data on the server. It is not end-to-end encrypted.
  The server stores no key and decrypts only while a member's
  request, a token or a job ticket supplies one, but an operator who controls the server can
  change the software to keep that key. See [operator access](../explanation/security/operator-access.md).
- "Keep private" keeps an item out of every export, share, report and assistant path, but not away
  from other logins in the same family, who share the family's keys. See [data tiers](data-tiers.md).
- Some fields are stored unencrypted so that they work without a key: sex and blood type (for an
  emergency), report link labels and timing data used for reminders and charts.
  Measurement types and record types are unencrypted too,
  so they can hint at a condition to someone who can read the database; values and names stay
  encrypted. Custom series names, questionnaire keys, lab panel
  and analyte names and vaccine codes are stored as keyed hashes, and file names are
  encrypted ([ADR-0060](/adr/0060-tno-metadata-and-connector-limits)). An episode's kind is encrypted; the server keeps only its timing.
- Encrypted backups keep the same operational data (dates, metric types, ids) unencrypted. Only
  medical and private fields are encrypted, so keep backups on storage you trust.
- Signals on the home screen are worked out in the app, because the values are encrypted. The
  server can only use unencrypted operational data.
- Erasing a key from memory is best effort. The application's copy is overwritten at the end of the
  unit of work, but the crypto library keeps its own copy for a short time.
- The recovery phrase is stretched with one fixed Argon2id profile, 19 MiB of memory.
- Copies outside the service cannot be recalled after an erasure or a revoked share: files and
  archives people downloaded or printed, emails already sent, decrypted copies held by recipients,
  and a relative's own record of you kept in their family.
- An encrypted family backup made before an erasure carries its own copy of the family key, wrapped
  by the recovery phrase of that time, so it stays readable with that phrase until the backup is
  deleted. Restore refuses an erased family.
- A database restore taken shortly before an erasure was recorded can bring that data back. A
  departure where everything stays records no erasure, so a whole-database restore can bring back
  that membership. Review those after a restore. See
  [backup and erasure safeguards](../explanation/security/backup-and-erasure-safeguards.md).
- A person recorded in someone else's family who has no login cannot start an erasure in the
  product. The operator handles the request, by passing it to the family's owners or by erasing that
  person once they are identified.
- Bytes already sent to a live-update stream before access was removed cannot be recalled. Open
  streams re-check access before each update and at least every 20 seconds.
