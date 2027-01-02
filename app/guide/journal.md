# Architecture: daily journal

`app/models/journal.py`, `app/api/journal.py`, `app/services/journal.py`. A **private daily diary** — ONE `JournalEntry` per person per day (unique
member+date; the editor upserts in place): Tier-0 identity + `entry_date` (streak/
heatmap/reminder doneness without a key), Tier-1 payload
`{text, mood 1-5, tags, record_ids}` (rotation + backup v2 registered; **no migration** —
JSON payload). **`record_ids` are linked condition/record ids kept INSIDE the encrypted
payload, never a cleartext join** (the association is as sensitive as the diary text) —
validated server-side against the member's OWN records on write (put_entry) and resolved
to names client-side. `text` is now optional so a **mood-only / tags-only / condition-only**
quick entry is valid (Daylio-style); a wholly-empty entry is 422'd.

**A save names the version it replaces.** `JournalEntryOut.updated_at` is the entry's revision (opaque
to clients); `JournalEntryUpsert.expected_updated_at` must match it, and null means "none was saved",
so a missing base never replaces an entry. A mismatch, or losing the race to create the day, is 409
`journal_entry_conflict` with nothing stored and no idempotency receipt spent (an earlier receipt still
answers first). A sealed voice note names it too (`journal_expected_updated_at`). Clients keep the typed
words, show the saved entry and offer "Keep mine" / "Use the saved one"; phones hold a refused capture
and never resend it as it stands.

**A delete names it as well**: `DELETE` on a journal entry or a cycle day requires the query
`expected_updated_at` and answers a stale one with the same 409, nothing deleted. The client reads that
day again, shows the newer entry inside the question and asks again; it never moves the delete to the
newer revision by itself.

**A day that can't be opened is listed, never left out**: `JournalEntryOut.unreadable` is `damaged`
(ciphertext that never opens) or `locked` (its key is missing, as for the earlier diary after a
72-hour recovery), with the revision and no content. Only a damaged one may be replaced, by a save with
`replace_unreadable` after its own question; any other save is 409 `journal_entry_unreadable`. A locked
one may open later, so no client offers to replace or delete it, and an unknown value reads as locked.
A cycle day follows the same rule (`CycleLogOut.unreadable`, 409 `cycle_day_unreadable`), and one or
two of them between bleeding days count as bleeding (`bleeding_days`), so they don't split a period. The reason comes
from `app/services/unreadable_day.py`. Mood tiles and series draw the days that open. An archive leaves
such a day out and names it (`manifest.unreadable_days`, the README, `X-Archive-Unreadable-Days` for the
apps' note); a move to another family refuses with 409 `unreadable_day`. A key change keeps it as damaged
and counts it (ADR-0091).

**A journal is PRIVATE TO ITS AUTHOR by default**. `FamilyMember.journal_visibility` (Tier-0, `private`|`family`, `native_enum=False`)
gates reads: only the login linked to that person may read it — **not the unit owner, not an
admin** — until the author opts in to `family`, which grants **READ only** (nobody writes in
someone else's diary). A person no login has ever claimed (a tracked child/relative)
stays readable by a caregiver with `member` role or higher, or their record would be
orphaned; a `viewer` is refused. **Authorship is sticky**:
`FamilyMember.journal_author_user_id` (Tier-0, deliberately NOT a foreign key, never
serialized — clients get only `FamilyMemberOut.journal_sealed`) is stamped by a
`@validates("user_id")` hook the first time a login is linked and never cleared on detach.
A journal whose author is not the person's current login is **SEALED**: closed to everyone,
the author included, and any `family` share lapses, until that same account is linked again.
**Every claim path** (invite accept, claim-self) goes through
`claim_journal_for`; direct claim-self additionally consumes a hashed, 24-hour, single-use
grant issued for that person and claimant by a different verified owner/admin, under the
family lock with current authority and stored adult-age evidence rechecked. Invitation
claims retain their independent inbox proof. `claim_journal_for` resets visibility to `private` so a new author starts closed, moves
authorship when the old author wrote nothing, and otherwise refuses with 409
`PERSON_RESERVED` (web maps it to plain language via `friendlyClaimError`); invite /
graduation-invite minting and move-out apply the same check up front (`journal_claim_blocked`).
`release_unused_journal` clears the author of an EMPTY journal right after a login is removed
or moves out, so caregivers can keep one. `app/services/journal.py`
**`require_journal_access`** is the ONE chokepoint every journal path must resolve
through — reads, writes, and visibility changes (a WRITE) — never re-check
`journal_visibility`/`user_id` inline; its bulk twin
`readable_journal_member_ids` filters the **portable archive** (derived from the principal,
so it is correct by default: a user gets what the rules allow; a worker gets NO journals
unless it is an allow-listed transport in `_UNFILTERED_TRANSPORTS` — `cli` or `moveout`; the
async archive job is built under its requester), while the **encrypted backup deliberately
keeps every row** (it is the only complete copy — filtering it would corrupt restore) but not
`journal_author_user_id`, so a restored journal is tied to no login. This is an
*authorization* control over the family's keys, **not** per-user encryption: a recovery-phrase
holder can still read everything via a backup, and the UI copy says so. **A claimed author's
words are sealed on their device** (`encrypted_text`), and every ordinary save stays sealed, also
while the journal is `family`. `POST /members/{id}/journal-words` (`save_journal_words`, author
only) is the only path for readable words: it swaps the words of up to 25 entries between the two
forms and keeps mood, tags, links and the revision. It takes `text` only while the journal is `family` and
`encrypted_text` only while it is `private`, else 409 `journal_visibility_changed`. The apps call
it after the author agreed on that device, and finish what is left when the journal is opened
(`web/src/lib/journalWords.ts` ↔ `ui/JournalShare.kt` ↔ `UI/JournalShare.swift`); never send
readable words because the server says `family`. **The family and person are inside the seal**
(`encryptJournalProse`, form v5): only words sealed for this journal are ever sent readable
(`journalWrittenHere` ↔ `writtenIn`). An entry from an import or a move opens but
is not shared until its author changes the words. So never seal unchanged words again: send the
`encrypted_text` back as it came (`sealedAsWritten` ↔ `JournalDraft.sealed`), and refuse a voice note
for such a day.

**Privacy invariant:
journal entries never ride reports/shares** (no report section exists — regression-tested)
**and stay out of the RAG/assistant index. Journal-derived values (mood series, mood
insights) may be computed by the SERVER only for the journal's authorised reader, in-app
only — the hub resolver (`app/services/hubs/`) does so behind `require_journal_access`
(`forbidden/journal_private` otherwise), never caches the result, and never puts journal
text in any payload; they still never ride a report, share link, print, RAG index or the
assistant.** The "write your journal" nudge is a recurring `EventType.journal`
calendar event on the decoupled self-log model (`SELF_LOG_REMINDER_TYPES` +
`satisfied_journal_days`, exactly like sleep). **Shared logic is a three-way twin**:
`web/src/lib/journal.ts` ↔ Android `ui/JournalScreen.kt` ↔ iOS `Screens/JournalScreen.swift`
(`MOODS`/`moodColor` ramp, `FACTOR_SUGGESTIONS` catalog, writing `PROMPTS`/`promptForDate`,
`streakDays`, `averageMood`, and the on-device `moodInsights` — mean mood on days WITH a
factor vs WITHOUT, min-n guarded both sides — "what affects your mood"). A factor is a typed
tag, a linked condition, or **`derived`** — one the app worked out rather than the person
tagging it. The first derived factor is **`sleep:short`**: a night below *that person's own*
25th-percentile duration (`shortNightThreshold` in `lib/sleep.ts`, linear-interpolated to
match the server's `_percentile` in `services/triggers.py`, so the on-device correlation and
the server-side trigger finder dichotomise sleep identically). `night_of` is the morning you
woke, so it IS that journal day's date — no offset. Costs no model change and keeps the
journal's privacy posture: it's computed on-device from data the screen already holds. All three clients:
today's entry open at the top (`journalQuestion`, the moods in one row, the rotating prompt inside the
empty field, factor-tag chips and a searchable condition picker over the person's records), then the
recent entries, a Mood insights card, condition chips on entries, and a
`journal` reminder. Where the writer is a caregiver of someone without a login, the question, the prompts
(`promptsAbout`) and the privacy copy name that person, never "you". On the phones "Who can see this" is a
line that opens a sheet; what still needs the person (words not shared or locked yet, no key, an error)
stays on the page itself. Web additionally has the mood-coloured 13-week calendar + a mood-trend
sparkline + search/tag/condition filters; the mobile mood-calendar heatmap stays a web-only
follow-on (tracked as an issue). Web: `/journal` (flag `journal`, Track
nav, hideable-features registry); the bell deep-links journal reminders to the page.
