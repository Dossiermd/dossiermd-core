# Architecture: calendar & reminders

`app/models/schedule.py` (`CalendarEvent`, `Notification`), `app/services/
schedule.py`, `app/api/schedule.py`. Events are appointments/tests/vaccinations
with Tier-0 scheduling fields (date, type, status, recurrence) and Tier-1
encrypted title/notes/location. **Which screening** (`screening_key`, for event type
`screening` only, a key of `hubs/screening.py`): sealed inside the title's ciphertext with the
other names (`_encrypt_into`), never a column, because it says what is being checked. The Screening
page and hub tile count an event only by it, never by its title. **Event outcomes**: `EventStatus` is `scheduled`
→ `completed` (attended) / `cancelled` / `missed` (no-show). `resolve_event`
(`app/services/schedule.py`) sets the outcome and — for a recurring event —
spawns the next occurrence **regardless of outcome** (a missed/cancelled
occurrence still rolls the series forward). `POST …/events/{id}/resolve
{status, scheduled_for}` is the one endpoint; `scheduled_for` is required and names the
occurrence the person answered for. `missed` is a native-enum value.
**Private events:** an event is private by its own flag or through a private source it is linked to.
`effective_private` answers that for one event and `public_event_filters` for a list. Every write of
an event's text passes the answer to `_encrypt_into`, which picks the key. The own flag stays as it
is, so an event whose record becomes public again is public too.
**Resolve under a lost response:** a resolve takes the row with `lock_event`
(`SELECT … FOR UPDATE` + `populate_existing`, so the lock re-reads the row the request
already loaded). A living reminder is one row that moves on, so only the named date decides:
on its current open date it logs and rolls; on a date of its recurrence it has already left
(`recurs_from`, at most `LATE_RESOLVE_DAYS` back and not before the row was created) a "taken" logs that day's dose unless the
day's doses are already recorded, and nothing rolls.
The dose records which occurrence it answered (`supplement_intakes.reminder_event_id` +
`reminder_on`, unique together in a family; no foreign key, because a schedule edit re-creates the events;
`reminder_time` keeps that reminder's clock time, so `set_reminders` finds the dose again after a pause),
so a repeat without a key can neither log twice nor touch the next occurrence. A dose logged from the
notice ties itself to the occurrence too, so completing the reminder afterwards logs nothing more. Editing the
reminder back onto a logged date, or to another time on it, is a new dose when it is completed
(the edit clears the old dose's `reminder_on`), but the day's logged doses still keep it off the notification list. Any other date, and
any date but its own for an appointment, is a 409 `event_moved` with nothing stored; every
client shows its sentence with a Refresh button (`EVENT_MOVED`, `shared/TWINS.md`). The three columns ride
the backup; the portable archive leaves them out, because an import re-creates the reminders.
The endpoint takes an `Idempotency-Key` (form kind `event_resolve`): a replay answers 200 with
the current `EventOut`, and a key replayed on a DIFFERENT living reminder or a
still-scheduled event is a 409 ("Idempotency-Key reused for another event"); a one-off
series' retry still answers with the spawned next occurrence.
**Recurrence** is a fixed interval (every N days/weeks/months/years) with optional
**specific weekdays** (`recurrence_weekdays`, CSV of Mon=0..Sun=6, weekly only),
and an **end condition** — `recurrence_until` (stop date) and/or `recurrence_count`
(occurrences remaining, decremented as the series rolls forward). `next_occurrence_date`
computes the next date (weekday-aware); resolving a recurring event spawns it
(re-encrypting content under the new row's AAD) unless an end condition is hit.
The living self-log roll and tick prefilter use that same next-date/end-condition
calculation; rolling decrements the remaining count. Automatic exhaustion leaves the
final occurrence scheduled and the tick skips it for roll work. Explicitly resolving
the final occurrence records its outcome under the row lock; later resolves return
that row without another intake. The bell and next-due hide every resolved event's reminder;
the tick structurally expires those notifications. Reopening re-arms generation only when
no reminder notification remains, so reopening before expiry reuses the existing row.
Calendar PATCH, email-in update and treatment sync share `update_reminder_timing`: a changed
date, time, timezone or lead time deletes the old reminders and re-arms generation; unchanged
timing preserves them. Callers hold family → event → notification locks and publish
`notifications` after commit when a row was deleted. Treatment anchors skip linked resolved
dates (completed/cancelled/missed), and their remaining count excludes those dates.
Rolls preserve an exact event-recurrence candidate; explicit reopening excludes its own
history row. Both use `next_unresolved_infusion`, counting only unresolved dates within
the recurrence count cap and the stored series end. Delaying an infusion shifts that end
by the delay while retaining the unresolved count; earlier moves never extend it. A real
course schedule change re-derives the series from the course grid. A move whose shifted
dates cannot retain the unresolved count is refused atomically with 409.
Counting takes at most `MAX_RECURRENCE_COUNT` (the existing 1,000 bound) plus resolved
dates plus one steps; larger totals return no count, leaving the end date in control.
The timing helper also applies the requested status, so reopening with a move retires
the old reminder and re-arms once; an unchanged reopen reuses a surviving reminder.
The tick takes PATCH's family transaction lock before roll/generate event-row locks and
expiry selection/delete. Contended families retry after the uncontended ones, joining the
lock queue with a three-second local timeout. A timeout rolls back, increments
`reminder_lock_timeouts` and logs a warning before retrying on the next tick.
The `AddEventDialog` "Repeat & details" section
builds it (interval+unit, weekday chips, Ends never/on-date/after-N). **Reminders**: a `Notification`
is generated once an event enters its `reminder_days_before` window by the `tick_reminders`
ARQ cron (every 5 minutes; it also rolls self-log reminders forward, expires stale rows and
pushes a `notifications` real-time event). `GET /notifications` is a **pure read** — generating
there took write locks on a hot read path and once drained the connection pool. It **drops acknowledged
notifications 24h after they're read** (`read_at < now-24h` filtered out; unread reminders
stay until the event resolves or a self-log day passes) so the bell self-clears without
manual dismissal. **Snooze:**
`POST /notifications/{id}/snooze?minutes=` sets `Notification.snoozed_until`; the list
hides a notification until that time, then it re-surfaces (snooze action in the web bell +
Android notifications). **Timed delivery:**
`CalendarEvent.timezone` (Tier-0 IANA zone) makes the event's `scheduled_time` a wall-clock time in
that zone. It is a supplement schedule's `tz`, a forwarded invitation's zone, or what the client
sent with the time: every form sends the account zone for a new time and an existing event's own
zone on edit and reschedule (`eventTimezone`), `EventOut` returns it, and an unknown zone is a 422.
Clients never convert the time; `eventTimeLabel` adds "Tokyo time" when the zone is not the
account's. An event without a zone keeps the day-granular path exactly (the UTC day). For a timezone event "today" is its zone's date
(`dose_schedule.local_today`): it rolls forward when `scheduled_for` is before that LOCAL today,
it is generated when `scheduled_for − reminder_days_before` ≤ local today, and a same-day timed
reminder gets **`Notification.due_at`** (Tier-0, `ix_notifications_due_at`) = the slot's instant in
the zone as UTC (DST-safe). The read path gates on it: `list_notifications` hides a row until
`due_at <= now` and judges "a past day" by the event's local date (a timed dose still shows for
`DOSE_LATE_GRACE`, two hours, after its time or a snooze's end once its day has ended, because a
phone may only wake late; its row names the day it was due, and the clients file the answer on that
day), and stale expiry gives a
`due_at` row a one-day grace, so a 21:00 Los Angeles dose survives UTC midnight. A zone tzdata no
longer knows degrades to legacy delivery instead of raising (one bad row must not stall the tick
for every family). The tick runs at one `now`, keeps idle families free (the roll pre-filter
reads the distinct zones in play and bounds each at its own local date), and afterwards publishes
`notifications` for every family whose reminder fell due in the last 6 minutes
(`families_with_newly_due_reminders`), so a hidden 08:00 dose appears at ~08:00 on open clients.
The same publish covers `supply_low`/`supply_out` refill alerts (also `due_at`-gated, see "supplements"),
so an overnight alert appears at 09:00 on open clients.
**`EventOut.reminder_due_at` / `reminder_due_on`** come from the same resolver (`reminder_due`): the
clock time on the day itself, else local midnight (untimed, or days before), in the event's zone,
else the account's, else the client's `viewer_tz`, else UTC; null once the event is resolved. The
clients' Reminders pages bucket and sort by it and never work a due time out themselves.
**On and off:** `remind` on a PATCH turns one event's reminder off or on (`CalendarEvent.schedule_active`,
`EventOut.remind`; also off for a questionnaire no longer offered). Off takes its notice down, sends nothing
and keeps the row, which still rolls forward. `GET /events` leaves an off reminder out, so no calendar, home
page or widget plans it; `include_off=true` (the Reminders pages and the phones' saved copy) lists it. An
appointment is always listed: only its notice is off. A dose's or a treatment's reminder is refused here (422):
its own schedule (`schedule.remind`) or the arm/disarm endpoint decides. The archive carries `remind`.
**`GET /families/{id}/notifications/next-due`** → `NextDueOut {next_due_at}`: the earliest
`due_at > now` among reminders and refill alerts the bell would show once due (same user scoping,
snooze and inactive/satisfied/deceased and non-null unknown/unavailable questionnaire filters — both
endpoints share `_surfacing_reminders` and `_surfacing_supply_alerts`; key-less assessment reminders
keep their legacy behaviour; no cipher opened). **Android** arms a one-shot poll just after it once every
reminder poll finishes
(`notify/ReminderWake.kt` `nextWakeDelayMs`: at most 24 h ahead, +30 s slack, counted from the
answer's own `Date` header so a phone clock that runs ahead can't lose it; `Reminders.pollAfter`,
unique work `reminder-next-due`) with the periodic poll's CONNECTED constraint — deliberately not
Wi-Fi-gated, the reminder poll's medical-safety exemption. iOS has no background poll (so no
wake; tracked as an issue). For a **supplement**
reminder, `NotificationOut` carries `supplement_id` so the client shows the exact
regimen/dose and offers "Taken now", "Taken earlier, or a different dose", "Remind me in an
hour" (the snooze endpoint) or "Skip this dose" (an intake with `status` `skipped`); the due dose on Home opens the same sheet, and a tapped phone notification
lists every due dose in it (Android `ui/DueDoseSheet.kt`, iOS `Screens/DueDoseSheet.swift`, web
`components/SupplementReminderDialog.tsx`). The second logs an intake with an overridden `dose` (Tier-1 `SupplementIntake.dose_ciphertext`) and/or `taken_at`. A **`sleep`** event type
powers a recurring "log your sleep" reminder created from the Sleep page (reuses the
generic events/recurrence infra; tapping it opens the sleep logger). Notifications
store no sensitive text; the client composes the message from the decrypted event.
**`Notification.kind`** is
`reminder` (an event; `event_id` set) or **`family_history`** — a gentle "consider
discussing with your doctor" nudge sent to a **first-degree** relative in a
connected unit when a hereditary condition is logged (`source_record_id` references
the trigger, for dedup; no condition text is stored). The nudge is generated inside
`propagate_record` (so it runs on the same async seam as auto-share, before the
share-policy gate — awareness isn't gated by the sender's sharing choice), gated by
accepted connection + confirmed link + degree==1 + the **recipient's**
`SharingPolicy.receive_history_alerts` opt-out (default on, toggle in Settings →
Automatic family sharing). It stays generic; if the record was also auto-shared the
client shows specifics via the Family History page (`shared` flag). Note: under the
ARQ worker, propagation (and thus the nudge) is deferred a few seconds. Frontend:
`SchedulePage`
(agenda grouped Overdue/Upcoming/**Past** — Past = completed/cancelled/missed,
each row badged; rows open the detail dialog) + `NotificationsBell` in the header
(unread badge, live via SSE). The **dashboard home** shows a `CalendarWidget` —
a month grid of **everyone's** events (one query, `listEvents` with no member
filter; per-member colour dots), and clicking any event opens the reusable
`EventDetailDialog` (full details + mark-done / cancel / missed / delete / jump to
the person). For a **past, still-scheduled** event the dialog prompts "what
happened?" (Attended / Cancelled / Missed) and offers inline **reschedule** (clones
the event to a future date) and a link to the person to add a follow-up record /
reading / document.
Cells overflowing 3 events show "+N more" → a day list.
**Past reminders are hidden by default** — when the per-unit `Family.hide_past_reminders`
setting is on (default true; on `UsageOut`, PATCHed via `/units/{id}`,
toggled in **Settings → Calendar**), the widget skips drawing past occurrences of the
recurring **reminder** types (`measurement`/`supplement`) so daily nudges don't paint
every elapsed day; one-off past appointments/tests stay as history. **Android has parity:**
a month grid (`ui/CalendarMonth.kt` — a Kotlin port of `occurrencesInRange` + `MonthGrid`
in `CalendarScreen`) and the Settings → Calendar `hide_past_reminders` toggle applying the
same filter.
