# android/ — Android app + Wear OS (CLAUDE.md)

Kotlin/Compose patient app (`app/` module) + the tethered Wear OS module (`wear/`).
The root CLAUDE.md's binding rules (cross-platform parity, the twins list, the
Android-DTO reconcile step of the contract codegen, the a11y / axis-label /
date-input conventions) apply here. The patient-UI feature map — including every
Android mirror by name — is `web/CLAUDE.md`'s "Web UI" section; domain architecture
is in `app/guide/` (index in `app/CLAUDE.md`) — read the subject's guide before feature work.
Offline vault: the offline-vault design is binding (overview: `devdocs/docs/explanation/security/devices-and-offline-data.md`, ADR-0031) — quick-log writes go through the
repository wrappers so they queue offline, and a new vaulted dataset is added to
`VaultSync` on BOTH mobile clients (full detail in `app/CLAUDE.md` → "Architecture:
login security (devices) & offline vault").

**Screens for optional server services.** The store app serves every server, so this code also
holds plan status, referral, promotion, support and feedback screens. Each stays behind its gate:
`showsBillingEntryPoints` for every plan, payment, referral and promotion surface, and the
`support` / `feedback` flags for the rest. A server that does not report them gets neither the
screens nor a call to their routes. Keep any new surface of this kind behind the same gates.

## Architecture: the shell (five-tab navigation)

The phone shell is **Today · Track · add · Records · More**, with the centre position a filled
action rather than a destination. It replaced a burger drawer in a redesign, then split Track
into Trends and Records and dropped People from the bar in the 2026-09-29 track split. On 2026-10-09
the Trends tab was relabelled **Track** (tab and library title): it is
where things are logged as much as charted, and "Trends" read as an analytics tab that hid Cycle.
Only the user-facing label changed — routes, `TrendsScreen`, `trendsDests` and the redesign spec still
say "trends". Lab panels and Nutrition keep their own "Trends" sub-views (those really are charts). This
section carries the parts that are essential for anyone changing navigation; "UI conventions"
below carries the rest of the redesign spec that still binds.

**`navGroups` is still the web twin and must stay in lockstep** (root `CLAUDE.md` → web `NAV_GROUPS`
in `web/src/lib/nav.ts`). The shell does not replace it — `trendsDests`, `recordsDests` and
`moreGroups` are *derived* from it, and are an Android-only presentation of the same list. Adding a
feature means adding it to `navGroups` as before; which tab it lands in follows from which group it
joined.

**Four rules, and where each lives:**

- **Today always opens its root; the other tabs keep their back stacks.** `goTop` navigates with `popUpTo(startDestination)
  { saveState = true }` + `restoreState`, so switching tabs saves the one you leave and restores the
  one you enter, except selecting Today explicitly returns to Today instead of restoring a
  previously pushed Calendar or detail screen. This is also why the bar has **no transition** — it is a hard cut, because
  cross-fading to a screen already where you left it makes the app feel slower than it is.
- **Tap the add button to open the sheet; hold to open voice already listening**
  (`QuickAddSheet` → `design/AddSheet.kt`). Voice also leads the sheet, where it opens idle capture.
  When voice is unavailable, hold behaves like tap. The app bar's microphone no longer exists.
- **Trends is a library; a tracker's hub children are its one header control row; the shell
  provides Back via `LocalScreenBack`.** Trends lists a group's members as rows instead of
  redirecting to the first enabled tracker (`TrackSubTabRow` is deleted). A tracker that is itself
  a hub — Regimen's three views, Exercise's five views, Nutrition's Today/Trends — keeps at most
  one row of sub-view controls in its own header; every other tracker's header carries no controls
  at all, and gets Back from the shell rather than owning one.
- **Solo mode hides the rail and the person chip; the bar never changes with household size.** It
  is a rendering difference, not a separate build — never branch the shell on it.

**Back** pops the current tab's stack; at a tab root it returns to Today; at Today root it exits.
`tabOwning(route)` decides which tab a *pushed* screen belongs to and must return non-null for
every reachable route. Ownership/registration tests alone do **not** prove that a user can open
the screen: the rendered menu may filter it out. Navigation regressions must start in the real
`MainShell`, tap the visible tab/menu/action, and assert the actual destination and selected person.
For gated actions, test both the enabled path and the disabled/read-only path through the shell;
injecting a callback into a standalone sheet does not test shell visibility. Assert the real
accessible control, not an obsolete label, and verify that opening a capture writes nothing.

**There is no app bar.** Each screen owns its header through `ScreenColumn` / `LazyScreenColumn`,
which is what lets a header carry the person-switcher chip, a sub-tab row or an action link without
the shell knowing about them. The three things the bar used to carry have homes: notifications is a
row under More with its count on it, voice leads the add sheet, and view-only / staging state sits
in a strip above the content that renders nothing in the normal case.

**The flag-reduced install is a first-class state, not a degradation.** A group with no enabled
children does not render — gone, not greyed. Trends always has at least the metric rows or the
"All metrics" row (Measurements carries no flag), so it never needs a feature-off screen of its own.
Records keeps everything and System never hides its own switches, or a unit that switched something
off would have no way back.

**Adaptive**: `rememberNavForm()` turns the bar into a rail at 600dp and in phone landscape (a
bottom bar costs a third of a 412dp height), with the add action at the top since nothing about a
rail is thumb-reachable. `isTwoPane()` (840dp) is the one adaptive rule that changes *behaviour*
rather than layout — selection replaces navigation, so back leaves the destination rather than the
selected row.

**Colour**: every value resolves from a token in `ui/theme/`. `Brand` carries the design system's
own values verbatim; `ChartTokens.kt` holds the ramps that need more than one step. A tone is a
**fill or a glyph, never text** — a status word goes in `StatusTag`, which is a tone-tinted fill
with foreground text. A hard-coded hex is the single most likely way a change here goes wrong,
because it will look correct in light mode and break dark mode and high contrast silently.

**Verification**: `app/src/test/.../RedesignScreenshotTest.kt` captures the archetypes in light,
dark and high contrast, at both adaptive widths and at a 2.0× font scale. Goldens live in
`app/src/test/snapshots` and CI gates them with an unqualified `verifyRoborazziDebug`; re-record
with `./gradlew :app:recordRoborazziDebug` and **read the diff** — a golden that changed without a
change to the screen is the suite telling you something.
A capture may differ from its golden by 0.01% of its pixels, less than one changed word: the one
`SCREENSHOT_CHANGE_THRESHOLD` in `testShared/`, for `:app` and `:wear`. Don't raise it for a capture
that keeps changing; make the test wait (`awaitText`, `settleFakeApi`). A request the fake server has
seen is not yet an answer on screen. Tap ripples draw nothing in tests (`NoTapRipple.kt`).

**Tests that touch the screen** use the v2 `createComposeRule` and the `performClick` / `performScrollTo`
in `SteadyActions.kt`, which wait until the button is there and enabled; `ComposeRuleVersionTest`
refuses Compose's own. `tapEvenIfDisabled` proves that a locked button does nothing. To find a test
that only passes on a fast machine, set `FakeApi.serverLatencyMs` to 150 for a run.

## UI conventions

The presentation rules every screen follows. They change presentation only: the root and module
rules (parity, twins, offline vault, widget disclosure) apply unchanged.

**Colour.** Every colour resolves from a theme token (`ui/theme/Theme.kt` `Brand`), never a hex
sampled off a drawing. Three rules, arrived at by measuring contrast:

- **The values are the web's** (`web/src/index.css`), where every text pair is held to 4.5:1.
  Change them there first, then in `Theme.kt` and iOS `Theme.swift`:
  `tests/test_phone_palette_twins.py` fails when one differs.
- **Tone tokens are fills or glyphs, never text colour**: a status word goes in `StatusTag`. Read
  them through `toneColor`, never `Brand.clay`, which is the light theme's shade.
- **Text on a tinted or muted fill uses foreground**, not muted-foreground. Where hierarchy is
  needed use foreground at 0.8 alpha.
- **ink-3 is a hairline token, not a text token.** Secondary text is muted-foreground.

**Choosing one of many.** Up to about five short choices are pills (`ChipRow`); a longer list is one
field that opens the searchable sheet (`SearchablePickerField`, `ui/SearchablePicker.kt`).

Tone assignment is fixed app-wide: **sage** = in range / done, **ochre** = due / elevated / needs
attention, **clay** = overdue / severe / destructive; **steel** and **plum** are categorical only and
carry no severity. Tone is never the only signal: every tinted row also states its status in words.

**Layout archetypes.** Header + section cards of rows (most list screens); chart hub (a figure, a
sparkline with its reference band, a note, then recent rows); conversation (Assistant); overlay
(dialogs, sheets, the person switcher, the disclaimer gate); dashboard (Today). A hub is a view across
existing data, never a second place to enter it.

**Spacing.**

| What | Value |
| --- | --- |
| Screen gutter | **18dp**, left and right, everywhere |
| Header block, pushed page | One line: Back, the title (21sp serif), then the page's action and the person chip; a hub's tabs under it. On card with a bottom hairline |
| Header block, tab root | 12dp top, 12dp bottom, on card with a bottom hairline; title 24sp, intro 4dp under it |
| Header → first card | 12dp |
| Card to card | 10dp (8dp where cards are single-line rows) |
| Card padding | 16dp horizontal, 12dp vertical (14dp vertical when the first child is a large figure) |
| Row to row inside a card | 11dp (9dp dense, 7dp for bar-and-label pairs) |
| Row title → subtitle | 2dp (title 13.5sp semibold, subtitle 11.5sp) |
| Icon tile | 34dp, 18–20dp glyph; 999dp radius for people, 12dp for objects |
| Pill / status tag | 3dp × 9dp, 999dp radius, 11.5sp semibold |
| Radii | **18dp cards, 12dp controls, 999dp pills, 24dp sheets and dialogs. No other values.** |

**Motion.**

| What | Value |
| --- | --- |
| Tab switch | **No transition.** A hard cut; each tab restores its own scroll position |
| Push / pop | 240ms, standard easing, slide from the trailing edge |
| Add sheet | 280ms in / 200ms out, emphasised decelerate, scrim fading with it |
| Dialogs | 180ms fade, 0.96 → 1 scale, destructive dialogs included |
| Skeleton → content | 120ms cross-fade, no shimmer |
| Sub-tab change | 150ms fade of the content area only; the tab row does not animate |
| Charts on first paint | **No entrance animation.** Clinical values appear immediately |
| Queued-write resolution | 200ms ochre-tint fade to card, in place; the row does not move or re-sort |

Reduce-motion drops everything to a cross-fade.

**Gestures.**

| Where | Gesture | What |
| --- | --- | --- |
| Any list row | Tap | Opens detail; fills the detail pane at 840dp+ |
| Medications, Supplements | Swipe either way | Right marks taken, left skips. Both show a 5s undo snackbar; **neither writes until it expires** |
| User-entered records | Swipe left | Reveals delete on Measurements, Journal, Documents, Episodes. Delete asks with ConfirmDialog; the swipe never deletes on its own |
| Read-only lists | None | Lab results, activity log, imported and device-sourced records. Nothing there is the user's to remove |
| Hub sub-tabs | Horizontal swipe | Between sub-tabs within a hub. Top-level tabs never swipe |
| Pull to refresh | Pull down | Only where a remote source exists: integrations, sharing, assistant, import |
| Charts | Drag, pinch | Drag scrubs and shows the value under the finger; pinch changes the window |
| Add sheet | Drag handle, back | Both dismiss; if any field has content, dismissal asks and offers to keep the draft |
| Document viewer | Pinch, double-tap, swipe down | Zoom, fit to width, dismiss |
| System back | Back | Pops the tab's stack; at a tab root returns to Today; at Today root exits. In two-pane it exits the destination, not the selected row |

A detail view of a user-entered record opens as a sheet where Edit lives; deleting a recorded
medical fact (a dose, an immunisation) asks first.

**Which window.** A form, a list of choices or a record's details is `ui/FormSheet.kt`: a pull-up sheet,
or a full page (`page = true`) for a long form and for one that shows a link, key or code only once. It
asks before closing once something was typed, picked or switched; a control of the screen's own reports
that through `LocalFormChanged`. Only a short question, a warning or a password check for
one stays centred (`FormDialog`, `ConfirmDialog`). A full page's Back and title share one line.

**Consent.** A statement the person agrees to is a checkbox beside its whole text, unticked at first
(`ConsentRow`; iOS `CheckboxToggleStyle`), never a switch: a switch changes a setting.

**Font scale.** Screens are drawn at 1.0× and support 2.0×. Rows grow rather than truncate; trailing
metadata moves under the title once it no longer fits; past 1.6× the bar drops its labels for icons
at a 56dp target. Status tags keep their tone and their size.

**Copy and layout.**

- **Truncation.** Titles wrap to two lines then ellipsis; subtitles truncate at one. **Numbers, doses
  and times never truncate and never shrink**: a clipped dose is a safety problem.
- **Numerals.** Tabular figures on anything in a column or updating in place.
- **Minimum sizes.** 44dp hit targets. Body text no smaller than 11.5sp, and that size only for
  supporting lines, never for a value.
- **Empty states.** Name what would be here and what puts it there. Never apologise for an empty screen.
- **Errors.** Say what failed, whether the data is safe, and what the one action is. A failed refresh
  never wipes a list the user could still read; date it instead. A message for a whole form or action
  is `design/WriteError.kt` (a tinted banner, spoken); a check on one field is that field's
  `supportingText`.
- **Fields.** `design/TextField.kt`: `DossierTextField`, or its `OutlinedTextField` for several lines,
  supporting text or an icon. Never Material's own (`FieldRuleTest`).
- **Loading.** The layout with its text removed, not a spinner (`design/ListReadStates.kt`
  `SectionLoading` or `ListReadLoading`). Row heights match the real rows.
- **Offline is not an error.** Reading works from the local copy; writing queues and says so. Queued
  entries stay in the feed in position.
- **Copy.** Plain sentences, British spelling, no exclamation marks. An encrypted name never appears
  in a notification.

**Type.** Hanken Grotesk for UI, Newsreader for serif display headings, bundled in `res/font`; never
downloadable Google Fonts, which would make a runtime request to Google.

**Icons.** Each destination has one `Icons.Outlined.*` (or `AutoMirrored`) glyph, read from
`AppRoot.kt`'s `Dest` and `HubChild` tables; 18–20dp inside a 34dp tile on rows, 24dp in the tab bar,
muted-foreground unless the row is active or tinted. A wrong glyph on a medical row is a real problem,
so `ShellNavigationTest` fails when two top-level destinations share a glyph outside its commented
allowlist.

## Architecture: glanceable surfaces (Android widgets)

Home-screen widgets are **snapshot-fed, never live**: the authenticated `ReminderWorker` calls
`refreshWidget(...)` (`android/…/widget/WidgetRefresh.kt`), which reads the server over
**`repo.rawApi`, never `repo.api`**, builds a `WidgetSnapshot` and caches it via
`TokenStore.setWidgetSnapshot(...)`. (`repo.api` is the screens' read fallback: it answers an
unreachable server from the offline vault AND marks the process offline, and a headless process —
worker, CGM service, widget tap — has no recovery loop to clear that latch, so one proxy 502 left
every later call in the process short-circuited. The snapshot holds only what the server said.) The
widget process then does **no network and no crypto** — it reads one DataStore blob. Keep it that
way; a widget cannot prompt for biometrics or handle a 401.

**`widget/WidgetData.kt` is the pure, unit-tested core** (`app/src/test/…/WidgetDataTest.kt`):
the snapshot schema, and the ONE function that decides how much may be shown. Widget *rendering*
is device-only and unverifiable in CI, so anything that could leak lives here instead.

**Three disclosure levels, decided by `widgetMode(...)`:**
- **LOCKED** — the widget is on the **lock screen** and the app lock is shut (`appLockShut`): an app
  lock (biometric or PIN) is armed and no session exists, or the persisted
  wall/elapsed-realtime deadline has arrived, the wall clock moved before the saved background
  instant, elapsed time moved before its recorded background reading, the record is incomplete,
  or BOOT_COUNT changed/cannot be read, even with live tokens. Shows nothing.
  `TokenStore.widgetLockDeadline` persists this policy across process restarts.
  The lock-screen opt-in below must never defeat it. On the **home screen** a shut app lock hides
  nothing: the last values stay, and the log buttons open the app instead of writing
  (`canWriteFromWidget` still refuses). An unknown host counts as the lock screen.
- **REDACTED** — the system placed the widget on the **lock screen** and the user has turned
  lock-screen detail OFF. Counts and scores only ("3 reminders due"), never a medication name,
  event title or reading.
- **FULL** — normal home-screen rendering, app lock shut or not.

**Why the lock screen matters:** Android 16 offers home-screen widgets in its lock-screen panel and
that is **opt-OUT** (`widgetCategory="not_keyguard"`), so a medical app must ask at render time —
`AppWidgetManager.getAppWidgetOptions(id)` → `OPTION_APPWIDGET_HOST_CATEGORY == WIDGET_CATEGORY_KEYGUARD`,
resolved from Glance via `GlanceAppWidgetManager(context).getAppWidgetId(glanceId)`. The switch is
`TokenStore.lockScreenDetailEnabled()` — **ON by default** (absent ⇒ true; only an explicit
`"false"` redacts), because counts-only makes the surface near-useless and the owner is normally
its only viewer — and **device-local on purpose** (it describes THIS phone's lock screen; syncing it
would impose one device's threat model on the whole account), surfaced in Settings beside "Block
screenshots". A shut app lock (LOCKED) still outranks it there. It covers the lock screen
**only** — since 2026-07-30 the watch is not gated by it (see the Wear section).

**Read lock state through the direct suspend accessors** (`biometricEnabled()` / `pinLockEnabled()`),
**never** `TokenStore.lockMode` / `biometricMode` / `pinMode` — those volatiles are primed only by
`MainViewModel.restore()`, so in a headless widget process they are always `false`. `mode(...)`
also **fails closed** to LOCKED if it can't tell.

**The snapshot is plaintext** in the `mm_session` DataStore (not the encrypted vault), so it is
wiped on duress via `clearWidgets(...)`. Adding a slice means adding health data to that plaintext
blob — keep it to what a glanceable surface actually needs.

**Widgets today:**
Calendar/Day, Reminders, Latest readings/Vitals, Readiness, **Water**, **Meds**, **Quick log**.

- **Responsive, not one provider per footprint.** Each declares `SizeMode.Responsive` over 2×1 /
  2×2 / 4×2 / 4×4 and picks its layout from `LocalSize.current` (`fit()`), so one widget grows from
  a strip into a full day plan. Adding a footprint = a branch, never a new provider + XML + manifest
  entry.
- **`widget/WidgetTheme.kt` gives the widgets DossierMD's own palette**, not Glance's Material You
  default — built from `dossierColorScheme` (extracted out of `ui/theme/Theme.kt` so app and widget
  share ONE definition). It resolves the app's **own** light/dark choice (both `ColorProviders`
  slots get the same scheme, which pins it against Glance's system-uiMode switch) and honours
  **high contrast**. Semantic tones (`sage`/`ochre`/`clay`/`plum`/`steel`) ride the snapshot as
  string KEYS and resolve at render — never bake a colour into the snapshot.
- **`widget/WidgetGraphics.kt` rasterises the charts.** Glance has no Canvas *and* its
  `CircularProgressIndicator` is **indeterminate only** (it takes no progress value), so rings,
  goal rings, gauges and sparklines are drawn to a Bitmap and shown via `ImageProvider`. The
  arithmetic lives in **`widget/WidgetGeometry.kt`** (pure, unit-tested — rendering is device-only
  and unverifiable in CI, so everything that CAN be checked is pulled out of the views). Numbers
  stay live `Text` composed *over* the bitmap, never drawn into it — a figure baked into an image
  is invisible to TalkBack.
- **Interactive quick-logs** (`widget/WidgetActions.kt`): Water "+N ml" and the Meds checklist's
  tap-to-tick write in one tap. Four rules: write through the **repository wrappers**
  (`logMeasurement`/`logSupplementIntake` — capture-time stamps + offline replay),
  a **locked app writes nothing**, actions only ever **ADD** (a pocket-tap costs one extra glass,
  never a lost reading), and **every tap that tried to write is answered**: by the rebuilt tile,
  else — for a dose — by counting it into the cached snapshot (`withDoseLogged`, marked with when
  the write was answered in `WidgetSnapshot.localDoses`, so a rebuild that began before that keeps
  the count and the next one after it replaces it with the server's; the tap trusts a stored
  `syncedAt` in `rebuildFrom..now` as already holding its dose), else by a toast (`headlessToast`;
  a synced write whose rebuild missed also says "Logged"). The rebuild runs inside Glance's
  broadcast, so it is bounded by `OfflinePolicy.SESSION_DEADLINE_MS` and **skipped entirely after
  an offline capture** (that write just proved the server unreachable). Doses are guarded against
  double-taps by `WidgetDoseGuard` (a `RepeatTapGuard`, shared with the notification's
  `TakenActionGuard`: in-flight + 10 s measured from when the tap RELEASED the broadcast); water is
  deliberately unguarded — every "+250 ml" is a glass of its own. Journal and Reading DEEP-LINK
  instead — a mood entry and a BP both need a value, and the nav-route allowlist in `AppRoot.kt`
  was widened for exactly those four routes.
- `widget/WidgetRefresh.kt` builds the snapshot (agenda/water/meds/vitals with reference bands +
  semantic trend tones); `DossierMDWidget.kt` is UI only.

**Freshness: there are TWO refresh paths, and using the right one matters.**
- `refreshWidget(...)` — the **full** rebuild. Up to seven sequential `rawApi` reads (about eleven
  with the session load a widget tap puts in front of it). Runs on the 3-hourly (at the default
  Balanced background-activity level) `ReminderWorker` tick and after a widget quick-log. Its rules:
  - It reads the **medications FIRST**, so `syncedAt` (taken before `today()`) also says when the
    doses were read — the widget tap's landed check above depends on that order.
  - The day's figures (agenda, reminders, next item, med checklist + tally) share `syncedAt` and
    stand or fall together: when the **events or supplements cannot be read it publishes nothing**
    (`dayUnread`) and the last good snapshot, stamps and all, stands. Publishing a failed read's
    empty list under a fresh stamp said "nothing due today" and vouched for it.
  - When the **readings** read fails it keeps this person's cached reading slices, their stamps AND
    today's cached readiness (scored from them); only with nothing of theirs cached does the
    unstamped placeholder go in. Sleep, check-in, ranges and water goal still degrade on their own.
  - It stamps `syncedAt`, `readingsSyncedAt` (0 when the readings read failed) and the **`zone`**
    the day was built in; it **never publishes over a newer stored snapshot** (a later `syncedAt`
    that is not in the future), a cancelled rebuild publishes nothing, and it **returns whether it
    published** (`Boolean`) — a widget tap counts its dose itself when it didn't.
- `refreshMeasurements(...)` — the **fast** path. Two or three reads; patches only the
  reading-derived slices (measurements / vitals / hydration) into the cached snapshot, then updates
  the widgets and pushes to the watch. Triggered by **`CgmSyncWorker`** (only when readings actually
  arrived), **`HealthSyncWorker`**, the realtime **`measurements`** SSE event, and **app
  foreground**. It stamps `readingsSyncedAt`, **never publishes after a failed readings read** (the
  placeholders blanked the widgets and put 0 ml on the wrist), and **re-reads the stored snapshot
  before writing** — a different person's, or readings a later read already published, are left
  standing. With no cached snapshot, or a **stale day** (`widgetFreshness(...).day` false), it
  promotes itself to the full rebuild; if that publishes nothing it still patches the readings in
  under their own stamps and never re-dates `syncedAt`.
- **Staleness is rendered, not hidden.** Phone widgets decide per figure with
  `widgetFreshness(...)` (the same deadlines as the wrist's `wearDeadlines`) and show **"Not synced
  today."** over day figures past their midnight; a head reading past its deadline (glucose: 30
  min; anything else: its day) is not the headline — it is shown muted with "at HH:MM" or "No recent
  reading" (`staleReadingNote`). Glance renders only when asked and an offline phone asks nothing,
  so every publish schedules a one-off **`WidgetDeadlineWorker`** re-render (from the cache, no
  network) at `nextWidgetDeadline(...)`.

  The same one-shot render also covers the persisted app-lock deadline. Instant locks and re-renders
  on background; foreground unlock clears the deadline and re-renders the retained cache.
  An unlock finishing in the background retains the original deadline.
  Glance privacy state is written before update, and the live composition observes it. A new widget's
  receiver extends `LiveWidgetReceiver`, so a move to the lock screen resolves the mode again. Widget taps and
  the notification Taken receiver check the same dual-clock deadline before writing. OS power policy can delay
  the worker's visual refresh; it cannot allow a headless tap past the deadline.

  This exists because a CGM reading used to reach the wrist only on the 3-hourly reminder tick —
  `CgmSyncWorker` posted fresh glucose and told no glanceable surface about it. When you add a new
  ingest path, call the fast path from it; when you add a *snapshot field* that a reading can
  change, add it to `loadMeasurementSlices` or the fast path will leave it stale.

  **`WidgetSnapshot.nextTime`/`nextTitle` exist for this**: the fast path doesn't refetch the event
  list, so the next-item complication has to be reproducible from the snapshot alone. Push through
  `pushSnapshot(...)` — the one definition — never by rebuilding the payload at the call site.

  15 minutes is WorkManager's **`PeriodicWorkRequest`** minimum, which is all `CgmSyncWorker` is (at
  the default Balanced background-activity level) — it is NOT Android's floor for background work.
  See "Fast CGM ingest" below for the two paths that beat it.

## Dose alarms and notification channels

`notify/DoseAlarms.kt`: after every feed read, `publishFeed` saves the next 24 hours of timed doses
(`upcomingDoseSlots`, pure) and arms system alarms for the earliest only; each firing arms the next.

- **The feed is the authority.** An alarm runs the same `publishFeed` as `ReminderWorker`. Only when
  that fails does it post `postDoseFallback`, which names nothing and has no "✓ Taken"; the next feed
  read removes it. Never put a name in the saved slots.
- **Never `loadSession` in an alarm.** It is four reads, and an alarm has seconds. The alarm restores the
  family keys and reads only whose feed to ask for. Everywhere else, a session read whose result the app
  does not adopt passes `background = true` (iOS too): two adopted reads end each other, a background one
  ends nothing and is never ended by one.
- **Doses not sent yet.** Both paths hold back a reminder that the offline queue already covers, and
  every dose write outside a screen (notice, widget, queue drain) ends in `pollForSession` or
  `pollNow`, so the saved counts follow it.
- **Two alarms per moment.** `setWindow` is held back in Doze and `setAndAllowWhileIdle` can be an hour
  late outside it, so both are armed. No exact-alarm permission.
- **Two looks per dose.** The server lists a dose on a five-minute tick, so a dose just added or just
  after midnight may be missing at its own time; a second slot six minutes later reads the feed again.
- **Just before midnight.** An alarm that runs after midnight still reminds for yesterday's dose until two
  hours past its time (`DOSE_LATE_MS`, the server's `DOSE_LATE_GRACE`). "Taken" files it on its own day.
- **Ownership.** Saving slots and arming is one `ReminderPublication.commit`; `Reminders.cancelPolls`
  cancels the alarms and the retirement drain clears the slots, so sign-out, a family switch and an
  app lock leave nothing armed.
- **Notices that are no longer due.** Each feed read takes down dose notices the feed no longer lists. A
  sign-in cut off before its clean-up leaves `notices_to_clear`, written with the new credentials, and the
  next start clears the notices before any action on them is accepted.
- **Channels.** A feed row's channel comes only from `notificationChannelFor`. A new feed kind is added
  there, and a new channel goes in `CHANNELS`, which is also what the app-lock shade sweep covers.

## Fast CGM ingest — how glucose actually arrives quickly

A CGM reading every 5 minutes is useless behind a 15-minute poll. Two paths beat it, and the first
is strongly preferred because it costs nothing:

**1. Broadcast ingest (`data/GlucoseBroadcast.kt` + `notify/GlucoseBroadcastReceiver.kt`).** We
receive the Juggluco/GlucoDataHandler `glucodata.Minute` broadcast, so we do not poll at all —
readings arrive at the sender's cadence (~1 min) with zero battery cost. This is the same trick
GlucoDataHandler itself uses for local sources.

**The receiver is exported, which makes it an unauthenticated inbound write path into a medical
record — any app on the device can send that broadcast.** Treat it with the discipline
`app/api/public.py` applies to the intake form. ALL four guards live in the **pure**
`GlucoseBroadcast.kt` (the `widgetMode(...)` precedent — the receiver holds no policy, so the
security properties are unit-testable without a device):
  - **off by default**, and `broadcastTarget(...)` returns null unless the user opted in;
  - **explicit target only** — the opt-in records family+member; a blank target drops the reading.
    Never guess a member: a misattributed glucose reading is worse than a dropped one. (Do NOT gate
    on `cgmMemberId()` — that is written only by `saveCgmConnection`, so GDH/Juggluco users who
    never connect LibreView would silently get nothing.)
  - **payload validated** — 10–1000 mg/dL, a future timestamp **clamped to now** (not merely
    rejected — the reading is real data, only its clock is wrong), ≥−6 h anti-replay, tolerant
    numeric coercion, never throws. Do NOT reuse LibreLinkUp's `FUTURE_GRACE_MS` here: that grace
    exists because LibreView is a *server* with its own clock, whereas a broadcasting app reads the
    same `System.currentTimeMillis()` we do;
  - **session required.**
  `source_app` is provenance only, **never a trust decision** — the sender package is self-declared.
  Cap it to 120 chars AFTER `healthConnectAppLabel` returns (the helper's unmapped branch is
  `substringAfterLast('.')`, so a long *dotless* package comes back whole). **Why it matters is
  worse than a 422:** `/measurements/batch` validates **per row and skips**, returning 200
  (`app/api/measurement.py`). An over-long value makes the server refuse **every** reading of that
  sender, so none of them is ever stored. Do not relax the cap.

  **The receiver only fires if the sender targets us by package.** Since Android 8 a
  manifest-declared receiver gets no implicit broadcasts, so the user must add `com.dossiermd` to
  GlucoDataHandler's / Juggluco's receiver list — the Integrations copy has to say so or the feature
  ships inert. It also means `intent.package` is OUR package, not the sender's; use
  `getSentFromPackage()` (API 34+) for real provenance.

**Local-first, batched writes.** `applyGlucoseReading(...)` patches the cached snapshot and pushes
to Wear with **no network**, so the watch moves in seconds; the server POST is debounced and runs in
`GlucoseFlushWorker` (`notify/Reminders.kt`), never in the receiver: the system ends a broadcast after
seconds, and a slow link needs longer. The buffer holds 60 readings. One that falls out of it, or that
the server refuses, is counted (`TokenStore.cgmBroadcastDropped`) and shown on the Integrations card.
**The two paths share no watermark.** A pushed reading leaves the buffer once the server has it, and
the LibreLinkUp pull remembers only what it sent itself, so the pull fills the gaps of the feed. The
server tells writers apart by `source_app`, so `storedSourceApp(...)` leaves the label out when both
paths file to the same person, or each shared minute would be stored twice.
**`shouldFlush(...)` measures age from RECEIPT, not from the reading's own timestamp** — Libre 2 via
GDH broadcasts every minute but only advances the value's timestamp every ~5 minutes, so an age test
against `measuredAt` is true on arrival and collapses the batch straight back into a POST per
reading. There is a regression test named for exactly this.

**2. `notify/CgmLiveService.kt` — opt-in foreground live pull.** For users with no broadcasting app.
Off by default; `specialUse` FGS + persistent notification. A wake lock covers each check, not the
wait between checks, so with the screen off a check can come later than the interval.
`CgmSyncWorker` stands down while the service's heartbeat is fresh, and **the app-start path must never leave zero pollers**: after process death `onDestroy` never runs,
so a naive `if (!cgmLiveEnabled())` guard on `scheduleDeviceSyncs()` would skip the worker *and* have
no service — restart the service at app start and fall back to `scheduleCgmSync` on failure.

**Wear OS (`:wear` module) is TETHERED and carries no PHI.** The watch has no login, no API
client, no key material and deliberately **no `INTERNET` permission** — `standalone=false` is the
truth, not a config choice. The phone pushes a **reduced** payload over the Wearable Data Layer
(`widget/WearSync.kt` → path `/dossiermd/glance`), and `wear/…/WearSnapshot.kt` is its twin: change
the schema in both, in the same unit of work.

**What crosses to the wrist — CHANGED 2026-07-30, read this before assuming.** This payload used
to be a redaction boundary: scores, counts and a clock time, never a title or a label, on the
reasoning that an always-on watch face is visible to everyone in the room. **That rule was retired
by an explicit product decision** so the watch could render the design's full complication set. The
payload carries the next item's **title** and the latest reading's **metric label** (since v2),
unconditionally — there is no switch. The one exception is privacy, not detail: an event whose
`EventOut.effective_private` (or own `exclude_from_processing`) is set crosses — like every widget
row — as the neutral `PRIVATE_EVENT_TITLE` "Reminder" (`widgetEventTitle`, twin iOS
`WidgetRefresh.widgetEventTitle`). `lockScreenDetailEnabled()` is once again a *lock-screen*
setting only and no longer gates anything on the watch.

**The payload is v3 (`WEAR_PAYLOAD_VERSION`): every figure crosses dated, or not at all.** Each
carries the instant it stops being true in an `until` map (`wearDeadlines` in `WidgetData.kt`
decides them from the snapshot's `syncedAt`/`readingsSyncedAt`/`latestReadingAt`, preferring the
snapshot's own `zone` over the pushing process's); a figure already past its deadline, or undated,
is left out. On the watch, `freshAt(now)` drops stale or undated figures before rendering (the slot
shows no-data), every complication carries its deadline as `setValidTimeRange` so the face empties
it on its own clock with no further push, and the Tile's timeline has one entry per deadline. Both
halves matter: a phone that has lost the network pushes nothing at all. **Version skew:** a v2
watch ignores `until` but is never sent a stale figure; a NEW watch paired with an OLD phone
receives undated figures and shows no-data — deliberate (a wrong number on a wrist is worse than an
empty slot).

Consequence, stated so nobody has to rediscover it: someone reading a DossierMD complication over
the user's shoulder can see *what* it is, not merely that it is a number. Re-tightening this is a
product question, not a quiet code change.

What did **not** change, and must keep holding:
- **The duress wipe reaches the wrist.** `clearWidgets` pushes `emptyWearPayload()` urgently and
  every complication falls back to `NoDataComplicationData()`. Asserted in `WearPayloadTest`.
- **No free text.** The readiness *headline* is still withheld — a sentence about the user's night
  is not a labelled figure, and no slot needs one.
- **The watch is a renderer, never a client** — no token, no API, no key material, no `INTERNET`.

Complication slots map to the design's catalogue: SHORT_TEXT (labelled figure), LONG_TEXT (next
item + title), RANGED_VALUE (readiness, doses), GOAL_PROGRESS (**hydration**, added with the
redesign — a goal may overshoot, which is exactly what GOAL_PROGRESS is for and what RANGED_VALUE
would clamp away). `SUPPORTED_TYPES` lists legacy-known types FIRST because on Wear OS 2 the
*system* parses that string and has never heard of GOAL_PROGRESS.

Duress reaches the wrist: `clearWidgets(...)` pushes an **urgent empty payload** (an overwrite, not
a delete — a delete has no urgency control), which parses to an all-null snapshot so every
complication returns `NoDataComplicationData()`. Toggling lock-screen detail off also re-pushes
immediately, or the reading would linger on the wrist until the next background refresh.

Surfaces: four `ComplicationDataSourceService`s (readiness + doses as `RANGED_VALUE`, next-time and
latest-reading as `SHORT_TEXT`) and one protolayout Tile — which *can* draw a real determinate arc,
unlike Glance. **The Wear runtime IS verified in CI**, by a Robolectric + Roborazzi suite in
`wear/src/test`: the complications are driven through their real request path (including an
exhaustive duress sweep and the API-33 GOAL_PROGRESS degradation at `@Config(sdk = [32])`), the
tile is inflated into a real view tree, the manifest invariants are read back from the merged
manifest, and 8 golden screenshots live in `wear/src/test/snapshots`. Re-record goldens with
`./gradlew :wear:recordRoborazziDebug`; CI gates them via `:wear:verifyRoborazziDebug`, and the
wear unit tests now ride the unqualified `createDebugUnitTestCoverageReport`. What is still
device-only (Data Layer traversal, push timing, TalkBack, real Wear 2 system parsing) is tracked as
an issue.

**`:wear` is minSdk 26, covering Wear OS 2 (API 26-28) and Wear OS 3+ (API 30+) from ONE source
set** — there is no second implementation and there must not be one. It works because every
dependency already spans both (`watchface-complications-data-source`, `tiles` and `protolayout` all
declare `minSdkVersion 26`; `play-services-wearable` is 23) and because the complication *contract*
is unchanged across the generations: the manifest declares the legacy
`android.support.wearable.complications.ACTION_COMPLICATION_UPDATE_REQUEST` action plus
`SUPPORTED_TYPES` / `UPDATE_PERIOD_SECONDS` meta-data, which the AndroidX library is a typed wrapper
over rather than a replacement for. **So keep the module free of any unguarded API above 26** —
lint's `NewApi` enforces this automatically now that minSdk is 26, and CI runs unqualified
`lintDebug`. Raising minSdk to gain an API would silently drop the Wear 2 fleet (Fossil Gen 5 is
API 28, Gen 4 is 26).

## Account date and clock formatting

`ui/DateFormat.kt` ↔ web `src/lib/utils.ts` ↔ iOS `UI/DateFormat.swift` resolve one
immutable context from confirmed Me country/styles/timezone; all three renderers execute
`tests/fixtures/account_format_v1.json`. `DateFormatPrefs` is observable Compose state, applied
on Main before LoggedIn and cleared at teardown. Null styles mean Automatic, with independent
country-policy date order and clock; English output, strict civil/instant/wall-clock parsing,
and account-zone short-day year comparisons are shared contracts. `DateField`/`TimeField` observe
context, keep ISO callbacks and expose formatted accessibility values; an open clock picker
updates its hour cycle without resetting selection. Settings style changes PATCH only their
field, serialize within the session, and publish confirmed receipts. Legacy DataStore styles
are explicit-import candidates only. The existing owned ME vault snapshot retains confirmed
preferences offline. Headless callers use an immutable context from a matching active vault
owner or `AccountDisplaySnapshot`, under the token generation/publication fence; the old
unowned `account_time_zone` scalar has no authority.

## App lock and session end (token re-seal, held vault)

Frozen by the 2026-09 auth contract; iOS `Data/TokenStore.swift` / `Data/SessionEnd.swift` are the
twins. Read `data/TokenStore.kt` before changing any of it.

- **Durable native refresh.** The canonical `native_credentials_v1` item contains the full
  credential record: API base, session id, server refresh generation/deadlines, pending request id
  and superseded flag. `prepareRefresh` seals and commits the pending id BEFORE a POST;
  `saveRefreshed` seals and commits the successor BEFORE publishing access or releasing waiters.
  Lock-mode records omit access. Disarming an unlocked refresh-only record preserves its pending
  operation, and cold start resolves it before `/me` or queue replay.
  - **PIN:** the real unlock's held PIN re-seals the full record off the mutation monitor; commit
    revalidates generation, owner and canonical item. A storage/seal failure is unavailable and
    preserves the predecessor for Retry. Duress never hands over a PIN.
  - **Biometric:** the v2 two-layer envelope (`AppLock.sealV2`/`openV2`/`resealV2`) wraps a random
    data key with the auth-bound Keystore key; the record is AES-GCM under that held key with a
    fresh nonce. A v1 unlock must complete its upgrade before rotating. Cancelling that upgrade
    keeps the old blob and opens the retry/unlock path without sending a refresh.
  - **One flight:** `TokenStore.refreshSession` uses the configured separate refresh dispatcher,
    keyed by local generation and exact refresh identity. Its 20 s worker survives a caller's
    cancellation; repository callers leave at 4 s. The owner-keyed 429/503 auth cooldown returns
    unavailable and preserves the pending id for the later attempt.
  - **`bumpGeneration()` is THE place held secrets die**: every generation change (save, clear,
    `rejectRefresh`, enable/disable biometric or PIN, `setMemoryTokens`, `clearMemory` on idle lock
    and duress) drops the held PIN and zeroes K. Never `sessionGeneration++` directly.
- **The lock covers the screens, it does not remove them** (`ui/HiddenShell.kt`; `AppRootContent`
  keeps one `LockableShell` call site). Hidden screens keep their state and nothing else: not placed,
  no semantics, no focus, lifecycle at CREATED. Duress, "Use password instead" and every sign-out
  drop the shell first (`MainViewModel.keepsShellBehindLock`). Pinned by `AppLockKeepsPlaceTest`.
  - A dialog, sheet or menu is a window above the lock screen: use the same-named wrappers in
    `ui/design/AppWindows.kt`, never the androidx originals (`check_kotlin_sources.py` refuses them).
  - Typed text, drafts and retry keys are keyed on `tokens.formEpoch`, which an app lock does not
    move. A typed password or code uses `rememberUntilLock`, and sign-in codes and step-up receipts are
    keyed on `sessionGeneration(repo)`: neither waits behind the lock. A result that is shown once
    (a recovery phrase, an API key, an invite link) does wait, because it may be the only copy.
    A warm unlock re-reads the mounted screens (`OfflineState.refreshAfterUnlock`).
  - A request from behind the lock fails with `AppLockedException`: not an outage, no vault answer.
    `boundedRead` waits for the unlock. A toast uses `showUnlessLocked()`, and an effect that uses up
    a pending route skips while `LocalAppLocked` is true. A picker result that sends something goes
    through `afterUnlock`; work that opens another app calls `HiddenShell.awaitShown()` first.
- **Session end: only `refresh_expired` keeps data.** `RefreshRefusal` (`data/SessionEnd.kt`) reads
  the server's refusal code; `keepsOfflineData` is true for `EXPIRED` alone. Then
  the elected worker reserves that owner and vault scope, invokes `OfflineVault.hold()`
  FIRST — writes the plaintext marker **`held.json`** `{user, family}`, deletes `active.json`, keeps
  `VaultKey` — and clears the tokens second; the login shows `SESSION_EXPIRED_KEEPS_ENTRIES` only if
  the hold landed (`expiredSessionCopy()` → `repo.holdsOfflineDataForSignIn()`; a marker that could
  not be written wipes, and the copy is then `SESSION_EXPIRED`).
  Held data is served, replayed and swept by nothing until `loadSession` calls
  `reconcileHeldVault(me.id)` right after the `me` read: same user → `release` + replay scheduled
  (`SESSION_READY`) and the claim recorded as `claimedHold`; a different user → wiped. A read behind
  `/me` that fails keeps the claim (the app opens from the claimed snapshot); the sign-in screen's
  Cancel (`cancelSignIn`) and Sign out on the unreachable screen (`signOutUnreachable`) give it back
  through `repo.abandonSignIn()`. The claim ends when the app opens (`endClaim`) or in
  `endVaultSession`. A claim is refused once its
  login is ending, and `endExpiredSession` lets nothing write to the vault until the tokens are gone.
  A sign-in cancels and waits for an unlock still reading its session (`unlockJob`). `revoked`/`device_revoked`/`invalid`/unknown wipe as
  before. `clearLocalSession()` / `discardSessionData()` wipe only when nothing is held (a cold start
  after expiry and a cancelled sign-in must not destroy the hold); `wipeOfflineVault()` stays
  unconditional (duress, environment switch, different user).
- **Superseded recovery is explicit.** A fixed JSON 409 `refresh_superseded` rereads a newer
  durable same-login owner once, or persists the sign-in-required flag. It never applies automatic
  expiry/wipe. `beginReauthentication` uses checked `retainForReauthentication`: write `held.json`,
  remove `active.json`, then retire queue instances and clear auth. Marker failure preserves the
  original queue/key/credentials and shows Retry. It never calls `hold()` as a fallback. A
  background write can make the scope active again before the old guard is retired, so it is held
  once more after that. Existing
  same-user/different-user `/me` reconciliation and cancelled-sign-in rules still apply.
- **Reserved cleanup:** vault IO runs outside the token monitor. Detach old publication guards
  under the owner fence, cancel them off-lock, and clear credentials only after scoped cleanup
  succeeds. Final worker/widget invalidation runs under the same owner fence; a later login cannot
  inherit its cleanup or its publication throttle.
- **The change-password credential fence.** A password change bumps `token_version` before it
  answers, so any refresh refused in that window is a stale `revoked`.
  `repo.changePassword` brackets the call with `beginCredentialChange`/`endCredentialChange`
  (under IO + `NonCancellable`, bounded by `FORM_WRITE_DEADLINE_MS`); a refusal landing inside the
  fence is deferred, dropped if the new pair published (`publishCredentialPair`, which retries while
  the generation holds), applied otherwise. `sendPasswordChange` seals a change ID first
  (`beginChange`, through `sendChange`): while it is unsettled (`pendingChange`), a refused refresh signs
  nobody out, and every refresh after the fence closes carries the ID, also after a restart. The
  answer brings the session the change issued or rules the change out (`PasswordNotChanged`).
  Pinned by `PasswordChangeLostAnswerTest`.
- **Every `mm_session` edit goes through `TokenStore.editPrefs` (on `Dispatchers.IO`), never a
  bare `context.dataStore.edit`.** DataStore runs an edit's transform in the caller's context and
  serialises a store's edits, so a Main-launched pref write queued ahead of an IO edit held under
  `sessionMutationLock` while Main blocked on that monitor — the app froze until force-quit.

## Password-never-sent sign-in and key custody (TNO) — Android specifics

Twin: iOS `Security/VaultCustody.swift` / `App/MainViewModel.swift`, web `lib/vaultCustody.ts`.
Code: `security/VaultCustody.kt`, `security/TnoCrypto.kt`, the sign-in block of
`data/DossierMDRepository.kt`, `data/Network.kt`. Tests: `SecurityReviewCustodyTest.kt`,
`ui/ZeroKnowledgeClientTest.kt`, `CustodyHardeningTest.kt`, `GrantCustodyTest.kt`, `TnoCryptoTest.kt`.

- **The pin check fails closed.** A server's issuer key is authenticated by `shared/tno-pins.json`
  (bundled as the `tno-pins.json` asset; primary OR any `*_backup_*` value) or by a first-use pin
  the person confirmed. Without one `VaultCustody` caches no epoch (`cacheEpoch` returns false),
  stores no bundle (`storeBundles` / `unlockFromVaultKeys` throw `ServerKeyUnverifiedException`)
  and seals no grant. There is no silent first-use pin, a mismatch is final (`confirmServerKeyPin`
  refuses to replace a conflicting pin), and an error in the check is a refusal
  (`repo.checkServerPin` throws; it never answers "unknown"). A pinned host with no recovery
  hash accepts no recovery key (`verifyRecoveryKeyAgainstPin`).
- **Every sign-in round is gated**: before the password step sends anything
  (`MainViewModel.login`), before the second step sends anything
  (`requireSecondStepCanUnlock`), and again on the keys the session answers with
  (`unlockVaultAfterSignIn`, shared by the password step, the code step and the passkey step).
  Sign-up checks before it generates a key.
- **A vault that stays locked fails the sign-in.** `unlockVaultAfterSignIn` gives the saved
  session up (`abandonSignIn`) on a refusal, a failure or a cancellation and throws
  `VaultUnlockFailedException` (`VAULT_UNLOCK_FAILED`, the same string on iOS and web);
  `signInKeyFailure` sends the second step back to the password form. Never `runCatching` an
  unlock. The second step's unlock key lives five minutes (`PENDING_TWOFA_TTL_MS`).
- **The account password is never sent.** `OpaquePasswordProofInterceptor` (`data/Network.kt`, the first interceptor) turns any request
  whose JSON carries `password` / `current_password` into the web's proof: it
  runs `POST /auth/opaque/reauth/start` with the typed password on this device
  (`security/OpaqueAccount.kt` `reauthProof`) and sends `opaque_ceremony_id` + `opaque_ke3` with
  the password field emptied (dropped for `/auth/step-up` and the held-reset cancel). A wrong
  password is caught on the device and answers as the server's 400 "current password is
  incorrect". Change password (`repo.changeOpaquePassword`, `/auth/opaque/change-password/*`)
  and change email (`repo.opaqueEmailChange`, with `opaque_rebind`) have their own flows; the
  interceptor refuses an email change that still carries the password. An account with a Secret Key is refused with
  `SECRET_KEY_UNAVAILABLE` (the app cannot ask for it yet). A new password-bearing request needs no
  registration: the interceptor reads the body.
- **Sign-in** is `LoginScreen` in `ui/AuthScreens.kt`: one form that fits a phone, and one short
  screen per other step (`ui/SignInSteps.kt`, all in the `AuthStep` frame: back arrow, title, one
  main button). A new way in gets its own step, never another block on the form. All of it is drawn on
  `SignInCover` (`ui/SignInCover.kt`): the homepage's deep green in both themes, as a colour scheme,
  between the system bars. Use the theme's colours and `AuthButton` there, never the app's own. The
  lock and "can't reach" screens keep the app's theme, inside `InsideSystemBars` (`ui/AppRoot.kt`).
- **Sign-up** is `ui/SignUpScreen.kt` (twin: web `pages/RegisterPage.tsx`, iOS
  `Screens/SignUpScreen.swift`): the live `GET /auth/account-policy` (a closed server shows its
  `signup_closed_message` and nothing else), `repo.startSignup` (keys and recovery phrase made on
  the device), the emailed code when the start says `verification_required` (`finishSignup` with
  `email_code`; a wrong code may be tried again, `signUpFailure` reads every refusal by
  `detail.code`), then the recovery phrase shown once before `MainViewModel.signedUp`.
- **Device-sync uploads carry no keys, and say so on the wire.** `ApiService.batch` /
  `batchDevice` take the marker `X-DossierMD-Background-Write: 1`
  (`Network.BACKGROUND_WRITE_HEADER`). The auth interceptor seals no `X-Vault-Grant` for a marked
  request, never re-sends it with keys on a 428, and SENDS the marker: the server takes a keyless
  measurement write from a session only when it reads it (428 `vault_locked` otherwise). No route
  is keyless by its path; a batch without the marker is an ordinary keyed write. The three callers
  (Health Connect `syncHealth`, CGM / glucose broadcast `ingestGlucose`, `syncScreenTime`) all
  pass it. The exception is an `overwrite` only the keys can do: a custom series (`metric_type =
  "other"`), for which the server refuses the whole keyless batch, and a day's total (`steps`,
  `screen_time`), which grows until the day is over and which a keyless write never replaces. In
  `syncHealth` those rows
  (`needsVaultKeysToReplace`) go up apart, unmarked, with keys; a 428 there means the device
  holds no keys right now (a worker on an app-locked phone), and the rows are held
  (`HealthSyncResult.heldForKeys`) and keep the cursor. `syncScreenTime` has no cursor and the
  phone's history is short, so when the keyed write is refused it sends finished days keyless and leaves today's out.
  "Re-import" (`resyncHealthFromScratch`) sends every row that way: without
  keys the server would miss readings from an archive and store them twice. It deletes nothing. If it is
  cut short, the person asks again: a later sync that finished it would undo corrections.
  The first sync after a sign-in sends the whole year with keys too, but with `keep_stored`, so that the server
  leaves out what it has and the person's corrections stay. Only day totals replace there. It goes back from
  today in slices of 14 local days (`importHealthWindow`), and each finished slice is kept. What is left is
  `TokenStore.healthPending` (`PendingHealthDays`): the rest of the year, a slice with something the server or
  Health Connect failed on (tried again last, so it never holds back older days), and late days. A sync that is
  cut short or cancelled goes on from there.
- **Records written late.** Health Connect's changes feed names the local days that were touched, whatever time
  the records carry (`changesSince`). Of those days `syncHealth` sends only records written since the last look
  (`lastModifiedTime`), and the totals of types that changed: the rest was sent before, and the person may have
  corrected or deleted it. It goes up like the first import, so nothing stored is replaced but a day's total.
  The feed's token and the pending days are saved in one edit. An expired or missing token leaves the three-day
  window. A deletion in Health Connect deletes nothing here.
- **Types allowed later.** `changeTypes` is compared with the types of the last look. A new one gets a pending
  year of its own (`PendingHealthDays.types`); one that was taken back and is allowed again
  (`TokenStore.healthTypesGone`) sends only what was written since. Access to data older than 30 days counts as
  a type (`HISTORY`): without it Health Connect hands over nothing older and does not say so. Workout routes
  can't be asked for, so `hasAllPermissions` leaves them out. Twin iOS: an anchor per type.
- **A type that could not be read is named** (`HealthSyncResult.unread`), in the sync's message and on its tile.
- **A phone's total for a day** covers the whole local day and names it (`total_day`), so a fuller
  one replaces it. It is stamped at local noon, before noon at the sync's time (`dayTotalStamp`, twin iOS).
- **A wrong password is found on the device.** The server answers every OPAQUE start alike; the
  check of its answer fails here (`finishOpaqueSignIn` → `InvalidSignInException`) and the form
  shows `INVALID_SIGNIN`, the copy DossierMD's own 401 gets, never the check's wording.
- **Strict mode ("72-hour recovery is off" on screen) is toggled with proof of the current password.** `POST /auth/strict-tno` refuses
  a bare change, so the custody card's button opens a `FormDialog` prompt and
  `changeStrictMode` (`ui/StrictModeToggle.kt`) runs the two calls: `rebind_ke1` → the server's
  `rebind_ceremony_id` + `rebind_ke2` → the change with `rebind_ceremony_id` + `rebind_ke3`. A
  wrong password throws `StrictModeProofException` before the change is sent. The card's copy
  lives in the same file and is the web card's (`StrictModeToggleTest` reads
  `web/src/components/SecurityCards.tsx`).
- **Journal prose.** `journalSealAuthor` is the one rule for which journal is sealed: the person's own,
  shared or not. Only `ui/JournalShare.kt` sends its words readable, after a yes on this phone. The screen
  and `repo.saveJournalEntry` seal for the family and the person, which stand inside the seal; words from another journal keep their
  seal until they change (`JournalDraft.sealed`) and are never shared. A dictated note leaves as the
  day's WHOLE sealed prose (`sealDictatedNotes`: a live read of the day, opened, the note added),
  because the server replaces sealed prose; with no key or an unreadable day it is refused.
- **Tests sign in through `ui/OpaqueSignInFixture.kt`** (`FakeApi.onOpaqueSignIn`, a real OPAQUE
  responder). A fixture that stubs `auth/login` signs nobody in.
  A test that sets `vm.twofaChallenge` itself must also leave what the password step leaves (a
  confirmed pin and `VaultCustody.stashPendingTwofaMuk`), or the second step sends nothing. The
  password round stretches a key in real time: wait for the saved tokens on an unscaled clock
  before a scaled-clock deadline wait (`SignInDeadlineTest.awaitSavedSignIn`).
- Client copy never says "zero-knowledge" or "end-to-end encrypted", comments included:
  `tests/test_client_encryption_claims.py` scans `app/src/main`.

## Client signal and "Update required" (ADR-0062)

Twins: `app/services/client_signal.py` ↔ web `lib/clientSignal.ts` ↔ `data/ClientSignal.kt` ↔ iOS
`Data/ClientSignal.swift`, all on `tests/fixtures/client_signal_v1.json` (`ClientSignalTest.kt`).

- **Every request to DossierMD carries `X-Client`, `X-Client-Version` (`BuildConfig.VERSION_NAME`)
  and `X-Client-Capabilities`**, from the ONE helper `clientSignalHeaders`, stamped by
  `ClientSignalInterceptor` (`data/Network.kt`) on the main client, the refresh client and the
  event stream's client (`RealtimeClient`). Build constants only. A new OkHttp client that talks to
  DossierMD adds the interceptor; a third party's (LibreLinkUp) never does. `:wear` has no network.
- **A JSON 426 `client_upgrade_required` is detected in that interceptor and nowhere else.** It
  raises `ClientUpgradeState` and fails the call as `ClientUpgradeRequiredException`, an
  `IOException` carrying the offline sentinel. So the answer is "could not ask"
  (`OfflinePolicy.isUnreachable`) on every path: a read falls back to the vault, a quick-log stays
  queued, a replay drain stops with every entry live, a refresh is unreachable and a worker retries.
  It is never a session rejection and never an `HttpException` a 4xx rule could park. Do not catch
  a 426 anywhere else, and never let one end a session, clear a token, wipe the vault or touch the
  queue (`ClientSignalNetworkTest.kt`).
- **`ClientUpgradeState`** (`data/ClientUpgradeState.kt`) is the app-wide flag, in memory only: a
  process restart asks the server again. It is also raised by the start check
  (`MainViewModel.checkClientPolicy`, run from `AppRoot`'s process `ON_START`: public
  `GET /client-policy`, no bearer, 4 s, any failure does nothing) and by an unknown `tno_mode`
  (`requireKnownTnoMode` in `repo.checkServerPin` / `opaqueRegister`: anything but "enforce"
  refuses the ceremony with `SERVER_NEEDS_NEWER_APP` before a credential is sent).
- **`UpdateRequiredScreen`** (`ui/UpdateRequiredScreen.kt`) is the one canonical screen.
  `AppRootContent` shows it INSTEAD of the lock screen, sign-in and the shell while the state is
  set. It opens this app's own Play listing and re-reads the policy ("Check again"); it never signs
  out. Tags `update.required` / `update.store` / `update.check` / `update.result`
  (`UpdateRequiredScreenTest.kt`).

- **"View offline copy".** `ClientUpgradeState.viewingOffline` is a
  second memory-only flag (`viewOffline()` only while `required`; `leaveOffline()`; `clear()` and a
  restart reset it). Root rule `showsUpdateRequired(required, viewingOffline, signedOut)`: viewing
  shows the normal app, lock screen first, never the sign-in form. The screen offers the button
  (`update.offline`) only when `repo.canViewOfflineCopy()`: a session on this device (present,
  refresh-only or app-locked) AND the active vault's `me` snapshot, the cold start's own no-decrypt
  check. Tapping it marks the app known-offline, so reads use the existing vault fallback. While
  the flag is set `ClientSignalInterceptor` refuses EVERY request except `/client-policy` before
  the bearer is attached, as `ClientUpgradeRequiredException` (main, refresh and stream clients), so
  recovery probes, refresh, replay and sync all fail locally and quick-logs stay queued.
  `ShellOfflineBanner` shows `UpdateRequiredOfflineBanner` (`update.offline.banner`, action
  `update.offline.back`) INSTEAD of the offline banner. Any new client that talks to DossierMD
  must carry the interceptor, or it escapes this guard.
- **428 `vault_key_epoch_mismatch`** (`VAULT_KEY_EPOCH_CODE`, `isVaultKeyEpochMismatch`): the auth
  interceptor's one keyed re-send first refreshes THAT family's bundle, once: one
  `GET auth/vault-keys`, then `VaultCustody.refreshFamilyBundle` → `unlockFromVaultKeys(onlyFamilyId)`,
  the unlock path itself. It stores a bundle only at a strictly NEWER key epoch and never another
  family's. This app keeps no user private key after unlock and has no demo session
  (`VaultCustody.acceptDemoBundles` stays false), so for a real family the interceptor raises
  `VaultUnlockPrompt`: a dialog once per change, then a banner. The password opens the new copy
  through `DossierMDRepository.unlockVaultInPlace`, which never ends the session (a sign-out would
  delete unsent entries) and seals the new keys behind the app lock too. Every unlock, a full sign-in included, refuses a bundle below the held epoch or the
  per-login floor (`FLOOR_PREFS_NAME`, kept across sign-out). No
  newer bundle, or a re-send refused the same way, leaves DossierMD's 428 with its code and the
  message `VAULT_KEYS_CHANGED` (`keysChangedIfEpochMismatch`): never a session end, and the replay
  drain still reads it as "awaits vault keys". One fetch per request, never a loop; requests
  refused together share it, and none is sent once the prompt shows that need.
- **One family's key never blocks another's.** `unlockFromVaultKeys` opens each family's copy on
  its own. One that doesn't open, and one an owner still has to share (`pending_family_keys`), is
  kept as `VaultUnlockPrompt.blockOf`; `ui/FamilyKeyGate.kt` then replaces that family's pages and
  no password is asked for it unless the person taps "Try again". The shell's own check raises the
  banner only, because after a restart nothing says yet whether a copy opens.
  `loadSession` in the foreground takes a vault 428 on the family's people as `Session.selfLocked`
  (the person is unknown), so sign-in still opens the app; the shell reads the session again once
  the key is here. Until it has, `SelfPendingPage` stands in for the pages (`selfPending`): a page
  would take the family's first person for the login's own. Offline the page is a
  chooser instead (`ChoosePersonPage`): a saved copy that names nobody as the login's own is
  `Session.selfUnknown` too, because only the server can say that a login has no person. While it
  is, nothing falls back to the family's first person: the chosen one (`ActivePerson.standInId`,
  someone shared from another family only when there is nobody else) ends the wait. A fallback for a new entry is
  `Session.defaultPersonId`, never `selfMemberId` alone.
- **The other vault 428s** (`vault_locked`, `vault_grant_stale`, `vault_private_key_required`,
  `vault_pending_batches`): the interceptor sends the request again with what the code asks for. It
  answers each code once per request and adds the scopes up (`VaultGrantScope`), because an archive
  needs both the private key and the ingest seed. An export order, which never replays after a lost
  answer, is sent again too: this 428 comes before anything is made.

## Offline queue: "cannot open" is never "empty"

Twins: iOS `Data/Offline/OfflineQueue.swift` / `VaultKey.swift`.

- **A key is made only when it provably does not exist.** `VaultKey.get()` goes through
  `openOrCreateDeviceKey`: no alias AND a read that finds no key → create (since Android 12
  `containsAlias` answers false for any Keystore error); a Keystore that cannot be read, or an alias whose key
  does not load → `DeviceKeyUnavailableException`, nothing created (generating under an alias
  REPLACES the key). `VaultDataKey.get()` mints only when `vault.key` is absent; a `vault.key`
  that does not open throws `VaultKeyCannotOpenException` and is kept. Only a deliberate wipe
  removes it (`wipeAll`, and `dataKey.deleteFile()` after the Keystore key is deleted).
- **`queue.bin`** is `{"schema_version": 1, "entries": [...]}` (`OfflineQueue.QUEUE_SCHEMA_VERSION`);
  a bare array is the old layout, read and rewritten versioned at the next mutation. `QueueOpen` =
  `Entries` / `Empty` / `CannotOpen`. No file is the ONLY empty. A file that fails its check, is
  not a queue, is at a newer schema version, or whose key cannot be had → every operation throws
  `QueueCannotOpenException` (`QUEUE_CANNOT_OPEN_MESSAGE`), the file is untouched, and each access
  reads again. One undecodable entry is kept raw and written back after the readable ones, and
  `Entries.unreadable` lists it.
- **Discard.** `CannotOpen.damage` names a `QueueDamage` only when no later read can succeed (`FILE`,
  or `KEY` for a dead `vault.key`); null is a Keystore that did not answer or a newer build's file, and
  offers nothing. `OfflineQueue.discardUnreadable` deletes exactly the damage the confirmation named,
  checked again under the queue's lock, and keeps every readable entry. Nothing calls it without a tap.
- **Dead key, nothing waiting.** With no `queue.bin`, `open()` checks the key and answers `KeyDamaged`
  (damage `KEY_ONLY`) for a `vault.key` that never opens: reads stay empty, but every new entry fails with
  `VAULT_KEY_DAMAGED_MESSAGE` until the person discards the key. A silent Keystore or a newer key is `Empty`.
- **Journal drafts** exist only on this device, so they are read with `OfflineVault.open` (`SavedFile`:
  absent / opened / cannot open, damaged or not), never `read`. `DossierMDRepository.journalDrafts` lists every day from the
  files on disk; `openJournalDrafts` splits off the days that do not open. `JournalScreen` shows a
  line for each, never writes or removes that day's file, and offers a confirmed
  `discardJournalDraft` only when it is damaged. Twin: iOS, same names.
- **Saved copies.** A snapshot that is there and cannot be opened throws
  `SavedCopyUnreadableException` (`ReadFailureKind.SAVED_COPY`), never "nothing saved".
- **Surfaces:** `UnreadableQueueNotice` under the shell's banner (also while online) shows
  `QUEUE_CANNOT_OPEN_MESSAGE` or the count, and the discard; the sign-out confirm (`SignOutQueueNote`) shows
  `QUEUE_CANNOT_OPEN_SIGN_OUT` and always confirms; a capture is refused with the message
  (`captureStorageFailure`); the drain ends without sending. Read the queue through
  `OfflineQueue.open()`, never by treating a failed read as zero.

## On-device health sync (Android-only paths)

The mobile companion model: health data is read ON the phone and POSTed to
`/measurements/batch` — no server-side credentials or egress (see `app/CLAUDE.md` →
"Architecture: measurements" for the integration seam).
**On-device LibreView CGM:** the same on-device
model applies to the FreeStyle Libre CGM — `android/…/data/LibreLinkUpClient.kt` (a
1:1 twin of iOS `Data/LibreLinkUpClient.swift`) pulls LibreLinkUp **on the phone**, sealing the
LibreView password in the device Keystore (`data/CgmCredentialStore.kt`, a non-user-auth
key so the background `CgmSyncWorker` can decrypt headless) so it **never reaches the
server**; only readings are POSTed via `/measurements/batch` (dedup = device watermark +
`overwrite=true`, no new backend surface). **This is the only live LibreView path.** The
server has no LibreView connection (ADR-0086): one would hand us a reusable medical-account
password and pull every user's LibreLinkUp login from one server IP. Web offers CSV import only, a
recorded parity exception. `tests/test_libreview_client_policy.py` keeps it that way. **On-device screen-time sync
(Android only):** `MetricType.screen_time` (minutes/day — digital wellbeing, a signal for sleep +
mental health) is synced on the phone from **Android UsageStats** (NOT Health Connect — screen
time isn't an HC type), via `android/…/health/ScreenTimeManager.kt` (the `PACKAGE_USAGE_STATS`
"Usage access" permission) + `repo.syncScreenTime` → `/measurements/batch` (source `device`, one
reading per day stamped by `dayTotalStamp`, `overwrite=true` with `total_day` so re-syncing a day replaces it), a background
`ScreenTimeSyncWorker` (6h at the default Balanced background-activity level) + a "Screen time"
card in the Android `IntegrationsScreen` (opt-in). It
flows into the charts + the on-device correlations. **iOS + web are manual-entry only** — Apple
walls Screen Time (DeviceActivity/FamilyControls) off from third-party export, so there's no
auto-sync there (a recorded parity exception). The metric label/unit lives in
the existing metric twins (`web/src/lib/schedule.ts` ↔ `ui/Metrics.kt` ↔ iOS `Metrics.swift`).

## Email in (Inbox) — Android specifics

Feature map: `web/CLAUDE.md` → "Inbox (email in)"; architecture:
`app/CLAUDE.md` → "Architecture: email in (forwarded mail → Inbox)".

- **Screens:** `ui/InboxScreen.kt` (list + item) is registered through `appComposable` in
  `ui/AppRoot.kt`, including the explicit `inbox/{itemId}` → `email_in` flag mapping.
  `email_in` fails closed in `operatorFlagValue`. `Dest.Inbox` lives in Records → Results &
  files (`ui/ShellTables.kt`), rendered by `ui/RecordsScreen.kt`.
- **Attention count:** ready + held + failed appears on the Records Inbox hub row
  (`HubEntry.badgeDescription`, "{n} waiting"), plus a Documents banner (`homeInboxLine`). There is no aggregate Home card. Failed count reads
  remain unavailable, never an empty Inbox.
- **Notifications:** `inbox` and `inbox_held` route to `inbox/{id}` through
  `notificationDestinationFor`. Keep `inbox/…` in `PENDING_NAV_PATTERNS` in
  `ui/PersonNavigation.kt`, or an OS-notification tap is dropped.
- **Filed emails:** `ui/EmailViewer.kt` uses the `parseEmail` twin in `ui/EmailPreview.kt`.
  Attachment previews reuse `ui/DocumentPreview.kt`; private `.ics` parts are fileable
  opaque attachments with no preview.
- **Proposals:** edited through the canonical `AddEventDialog(draft=…)`, in their own zone
  without conversion; `proposalZoneNote` labels a zone different from the account zone.
  Held items alone show `trustNote`. Read/write failures use the house conventions.
- **Records:** the "Add to your records" section in `ui/InboxScreen.kt` (twins in `ui/Inbox.kt`)
  renders from `can_add` AND `session.flag("insurance")`/`session.flag("medications")`, and stays
  while drafts exist even when nothing is left to offer (no Add button then).
  Records are confirmed in their canonical editors in draft mode (person picker hidden, no API
  call): `AddEventDialog(draft=…)`, `ClaimDialog`/`ExpenseDialog` (`ui/InsuranceScreen.kt`, now
  `internal`) and `AddSupplementDialog`/`EditSupplementDialog` (`ui/SupplementsScreen.kt`; a
  medication change's explicit-null clears must reach the wire, and Retrofit's default Gson
  converter drops `JsonNull` members, even in a `JsonObject`). An update draft holds
  `changedFields(target, body)` (a `JsonObject`: only what changed, `JsonNull` for a clear), and
  `data/ApiModels.kt` `InboxFileEntryAdapter` writes the three entry types' `update` with nulls on
  — never serializeNulls globally. In draft mode the medication editors hide Keep private and never
  read the family default; the Change picker leaves private medications out
  (`PRIVATE_MEDICATIONS_NOTE`). Update pickers load only once opened. Insurance rows with a
  `document_id` link "Attached file" to `document/{documentId}`.
- **Settings:** native Email-in settings integration is still in flight; the committed web
  Settings card and backend address/sender routes are the available setup surface. The
  native Help-root navigation limitation is tracked as an issue.


### Emergency keys only against approved settings

Twin web `lib/outwardSeal.ts`/`outwardFlows.ts` ↔ iOS `OutwardSeal.swift`/`OutwardShares.swift`, by name.
`OutwardSeal.checkEmergencyApproval` runs before any emergency key is made. A human save
(`ui/BreakGlassPanel.kt` `GrantDialog`) passes `EmergencyApprovalSource.Submitted` with the SHA-256 of
the contact key the form SHOWED: a different key at save time refuses with
`EMERGENCY_SETTINGS_MISMATCH`, nothing sealed or sent, never a silent refetch. It seals a fresh
approval at seq max(stored, remembered, 0)+1; an edit sends settings, keys and approval in one PATCH
(`rekeyEmergencyGrant(settings = …)`) and re-checks the returned grant. The automatic pass
(`processPending`) passes `Stored`: it must open the grant's `sealed_approval`, at a seq not below the
one `data/EmergencyApprovalSeqs.kt` remembers for (user, grant), else no keys and the row reads
`EMERGENCY_REVIEW_REQUIRED` — with Review only when `BreakGlassGrantOut.can_set_keys`. The same store
remembers the highest key epoch per (user, grant), set after a key save lands and on an accepted snapshot
prepare: keys go to max(`key_epoch`, remembered)+1 and a snapshot prepare below it seals nothing. Seq and
epoch are remembered only after the PATCH succeeds. The contact
family is always the accepted connection's `other_family_id`, never this family; the own safety code
comes only from the vault seed this device holds (`ownSafetyCode`). Tests: `OutwardSealTest`,
`OutwardSharesTest`, `ui/OutwardSharingTest`.

### File safety

File previews/saves use `ui/FileSafety.kt`, paired with TS/Swift goldens. `DocumentDownload.kt` stages one approved version before SAF and copies only that prepared file with its classified MIME/name; owner change, cancellation and picker dismissal clean it. PDFs and images open in the canonical `ui/DocumentPreview.kt` (PdfRenderer pages; an image refused by its header size before a bounded decode), and zoom full screen on `ui/ZoomableImage.kt`, the one zoomable surface, shared with the DICOM viewers; external ACTION_SEND is explicit. Never restore ACTION_VIEW as a default document/Inbox/reader action or export uploader-only pending bytes.
