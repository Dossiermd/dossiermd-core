# Architecture: treatment cycles (chemo / biologics / infusions)

`app/models/treatment.py` (`TreatmentCycle`),
`app/services/treatment.py`, `app/api/treatment.py`. A cycle-based regimen — "C3D8 of
FOLFOX". Tiering: the **schedule is Tier-0** (`started_on`, `cycle_length_days`,
`cycles_planned`, `status`) so the current cycle/day computes client-side and works
offline; the **regimen name + notes are Tier-1** (`payload_ciphertext`, AAD
`treatment_cycle:<id>`) because a regimen name is a diagnosis in a word. Feature flag
`treatments`, gated at ROUTER level so a new endpoint here cannot forget it. In navigation it
is **Treatment cycles**, a child of the Regimen hub on web, Android and iOS. That grouping is
presentation only: it keeps its own model, route and flag, and is never a `Supplement.kind`,
because a course of several drugs has no per-dose adherence to score.

**The infusion-reminder schedule is owned by the SERVER, not the clients.** This is the
essential change from an earlier review: each client
used to compose its own `POST /events` body, and all three anchored the series at day 1 of
**cycle 1**, so a patient mid-course got a recurring series in the past and a calendar of
red OVERDUE treatment days. The schedule is Tier-0, so there is no reason for three copies
of the rule that decides when a chemo patient is told to turn up.

- `POST /families/{fid}/treatment-cycles/{cid}/reminders` arms them (**201** first time,
  **200** on re-arm — idempotent), `DELETE` disarms (204, never an error when unarmed).
  **409** when there is no upcoming infusion day (a finished course, or a non-active
  treatment) rather than arming a series that can never fire.
- `next_infusion(cycle, today)` is the one anchor definition: the next cycle boundary on or
  after today, with `recurrence_count` reduced by the elapsed cycles and `recurrence_until`
  set from the planned end, so shortening the series never extends the course.
- `CalendarEvent.treatment_cycle_id` (FK, **ON DELETE CASCADE**, plus a **partial unique
  index**) stays on resolved history. The index covers **scheduled rows only**, so each
  cycle has one live series alongside its linked history.
  Deleting a treatment takes every linked occurrence with it. PATCH reopening linked
  history returns **409** unless the course is active, armed, has an upcoming infusion
  and has no other scheduled reminder. `TreatmentCycle.reminders_armed` remembers the
  user's INTENT separately, so pausing suspends the series and resuming re-arms it.
- Calendar PATCH ignores client recurrence fields on every treatment-linked outcome,
  including resolved history. Only a validated infusion delay or a real course schedule
  change can increase the stored series end; full editor bodies cannot replace it.
- Only schedule or lifecycle value changes re-derive the series (`sync_reminders`), so a
  rescheduled course moves its reminders. Disarm, pause, stop, complete and delete clear
  **every linked occurrence's notifications**, including resolved history.
- Reminder titles stay the generic "Treatment day" (and `CalendarEvent.title_ciphertext` is
  encrypted anyway) — the regimen name must never reach a lock screen.

**Tier-2**: `TreatmentCycle.exclude_from_processing` ("Keep private", default False) is the
same primitive genetics and supplements carry. It landed in the SAME unit of work as the
first egress (`report_share.collect_treatments`, filtered in the QUERY) — adding the egress
first and the filter later is how these leaks happen. Any new treatment egress must filter
it. **Bounds/limits**: `started_on` is bounded to 1900 … today + 2 years (an unbounded date
rendered as `C739853D1`); the list takes `limit`/`offset` and orders active-first with a
stable `id` tiebreak; writes go through the shared `rate_limit`; a family caps at
`MAX_CYCLES_PER_FAMILY` (409).

**Agent path**: `rag/structured.py` emits a `Current treatment cycles:` snapshot line for
**active** regimens only (a stopped course is history — answering "what am I on?" with a
finished regimen would tell someone they are still on chemo), filtered on
`exclude_from_processing`, carrying the CxDy position via `services/treatment.cycle_position`.

**Clients** — twins in lockstep: `web/src/lib/treatment.ts` ↔ Android `ui/TreatmentScreen.kt`
↔ iOS `Screens/TreatmentScreen.swift` (`cycleStatus`, `cycleStartDate`, `nextInfusion`,
`cycleSchedule`, `courseProgress`, `relativeDay`, `STATUSES`/`FINISHED_STATUSES`,
`OPEN_ENDED_CYCLES`, `MAX_CYCLE_NUMBER`). `nextInfusion` is a **mirror** of the server's
`next_infusion` so the UI can SHOW the next treatment day offline — the server still decides
when a reminder fires. Pinned by `tests/test_treatment.py` ↔ `web/src/lib/treatment.test.ts`
↔ `TreatmentTwinTest.kt`, all on the same worked example (116 days into 14-day cycles).
Rides the portable archive + the offline viewer (`viewer/src/sections/Treatments.tsx`, which
imports `cycleSchedule` from the web lib rather than keeping its own copy).
