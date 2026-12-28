# Architecture: clinical assessments (standardized questionnaires)

A cross-cutting primitive: a **generic scored-questionnaire engine** that seeds many
demographic features from one build (depression/anxiety screens, prostate symptoms,
postnatal depression, cognitive/function/fall-risk scales for older adults). One
concept, never N siloed modules.

- **`app/services/questionnaire_catalog.py`** — the ONE catalog + the ONE scoring
  engine. Ships 8 instruments (`phq9`, `gad7`, `phq15`, `auditc`, `mrc`,
  `katz_adl`, `steadi`, `readiness_checkin`); an extension adds more through
  `Extension.questionnaires` (a key the core has is refused), scored by the same engine.
  Anything that names an instrument by key (intake screeners, hub templates) skips one the
  catalog doesn't hold. Definitions are **Tier-0 reference data** (the
  questions aren't secret), served via `GET .../questionnaire-catalog` so the clients
  render each questionnaire **generically — never hardcode question text**.
  `available_for_new=False` retains a definition for completed results but hides it from start
  pickers and refuses new assessments. Its re-take reminders remain stored and dormant: they
  do not surface in the bell or next-due and are skipped by the due-reminder generator, then
  resume if the questionnaire is re-enabled. Unknown non-null keys also stay dormant; key-less
  legacy reminders retain their behavior. Completed results still read/edit/import/export and the
  full catalog stays available for history. Tests of that path install a synthetic retired
  screener (`tests/questionnaire_cases.py`).
  Each `Option` carries an explicit integer `value`, so reverse-scored items and
  weighted items (STEADI q1/q2 = 2 pts) both reduce to `score = sum(values)`. Each
  `Band` carries a `severity` (none→severe, drives client colour) + optional `advice`
  (safety text on high-concern bands). `higher_is_worse=False` for ability scales
  (Katz ADL, where a high score is *good* → full function is severity `none`).
- **`ItemFlag` — a per-item rule that fires REGARDLESS of the total score.** Bands answer
  "how bad is the total"; some items matter on their own. PHQ-9 item 9 (self-harm) is the
  standard example, and before this existed answering PHQ-9 q9 "Nearly
  every day" and nothing else scored 3/27 and displayed a **green "Minimal depression"**
  badge with no advice at all — the product affirmatively reassuring someone who had just
  reported daily suicidal ideation. `fired_flags` / `severity_with_flags` are the engine:
  the stored `severity` is the band's severity **RAISED by any fired flag and never
  lowered**, with the raw `band_severity` kept beside it. Rows written before this shipped
  carry no `flags` key; `_assessment_out` treats absent as **recompute**, never "empty
  because safe". A flag with `crisis=True` also attaches `CRISIS_RESOURCES` — the Tier-0,
  country-keyed table served with the catalog, because "contact a crisis line" used to be
  printed in two band descriptions while the product named no line anywhere. **Never ship
  that instruction without the means.** A severe total shows its band's own `advice` with the
  result, and those lines too only when the questionnaire's `category` is `mental_health` or
  `substance_use`: any other severe band must carry `advice`. Twins: `web/src/lib/questionnaires.ts`
  `firedFlags`/`severityWithFlags`/`needsCrisisResources` ↔ Android `ui/Questionnaires.kt` ↔
  iOS `UI/Questionnaires.swift`, pinned by the twin tests.
- **`app/models/assessment.py`** (`Assessment`) — a *completed*
  questionnaire. Tiering **mirrors `DoseLog` exactly**: Tier-0 = `questionnaire_key` +
  `taken_on` + member/family (trendable/filterable without a key); Tier-1 =
  `{answers, score, max_score, interpretation, severity, notes}` in a single
  `payload_ciphertext`, AAD-bound to `assessment:<id>`, via `open_family_cipher`.
- **`app/api/assessments.py`** — `GET .../questionnaire-catalog`, `GET/POST/PATCH/DELETE
  .../assessments`. **Scoring is authoritative server-side**: the client POSTs raw
  answers (`{question_id: value}`); the server validates them against the catalog
  (`score_answers` raises → 422), computes score/band/flags, and stores the encrypted
  payload. The answers are in hand at write time, so there is ONE scoring definition
  and no client twin to drift — the clients only render + show a cosmetic *live
  preview* of the running score. `PATCH` corrects a take's **date and note only**;
  answers are immutable by design (a different set of answers is a different take), so
  delete-and-redo is no longer the only correction path. `GET` carries a
  `DEFAULT_LIST_LIMIT` so an unfiltered call never decrypts a decade of history.
  Realtime resource `assessments`; audited
  `assessment_create`/`_read`/`_update`/`_delete`.
- **Clients** — the "Take" flow renders the **actual questionnaire** (each question +
  its options), not a "type your score" box. Web: `pages/AssessmentsPage.tsx`,
  `components/TakeAssessmentDialog.tsx` (interactive), `components/AssessmentsCard.tsx`
  (person-page summary: each questionnaire's latest result, with its `AssessmentFlagCallout`), nav in the **Track** group (flag `assessments`), route in
  `App.tsx`. Android lockstep: `ui/AssessmentsScreen.kt` (screen + `TakeAssessmentDialog`
  + `AssessmentsPersonSection` + score chart via the shared `MeasurementChart`),
  `Dest.Assessments` in `AppRoot.kt`. **Shared client logic is a twin** —
  `web/src/lib/questionnaires.ts` ↔ Android `ui/Questionnaires.kt` (severity→colour map,
  live-preview score/band, `audienceHint`); scoring stays server-side, so these hold
  only presentation. Assessments **round-trip through the portable archive**
  (`app/export/portable.py`, re-encrypted on import + an offline-viewer tab; `created_at` travels too, because it orders the results of one day) and ride the
  encrypted `backup` (`BACKUP_TABLES`); not in the older JSON export (like supplements/doses).
- **Demographic surfacing is suggest-only.** `sex`/`min_age`/`max_age` on a definition
  are *hints* to surface the right instrument for a person — **never a hard gate**; any
  questionnaire can be taken for anyone.
- **Recurring re-take reminders (track changes over time).** After a questionnaire is saved,
  the take flow offers to schedule a recurring re-take (monthly / quarterly / half-yearly /
  yearly). A re-take reminder is a recurring `CalendarEvent(event_type="assessment")` carrying
  a Tier-0 `questionnaire_key` — it reuses the
  **decoupled self-log reminder model** (added to `SELF_LOG_REMINDER_TYPES`): its per-day
  doneness is computed from `Assessment` rows taken that day (`satisfied_assessment_days` in
  `app/services/assessment.py`), so `list_notifications` suppresses it once taken (or past),
  and the row rolls itself forward — no assessment is logged by "completing" it. `NotificationOut`
  carries `questionnaire_key`; the reminder **deep-links to the take flow** for that instrument
  (web bell → `/assessments?member=<id>&take=<key>`; Android and iOS use
  `assessments/<memberId>?take=<key>` for both system and in-app notifications). The take flow
  validates the person and opens once the roster/catalog are ready, retaining the requested
  person rather than falling back to the active person. Twin post-save prompt: web
  `TakeAssessmentDialog` (schedule step) ↔ Android `ScheduleRetakeDialog`.
- **Per-question + overall-score trend.** The overall score trends via the shared
  `MeasurementChart` (existing), and a collapsible **per-question trend** shows each question's
  answer over takes (mini sparkline + better/worse arrow, honouring `higher_is_worse`), computed
  client-side from the returned `AssessmentOut.answers` — no API work. Twin: web
  `AssessmentsPage` `InstrumentSection` ↔ Android `AssessmentsScreen` `PerQuestionTrend`.
