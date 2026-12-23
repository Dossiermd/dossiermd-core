# Architecture: lab / test results

`app/models/lab.py` (`LabPanel`, `LabResult`, `ResultFlag`), `app/services/
lab.py` + `lab_catalog.py`, `app/api/lab.py`. The *test results* side, distinct
from measurements (self-tracked vitals): clinician/lab-reported analytes that
arrive in **panels** (one-off HbA1c, lipid panel, full blood count, …), each
analyte carrying a **reference range** and an **abnormal flag**, and trending
across panels. A `LabPanel` is a test event on a date (optionally linked to its
source `Document`); a `LabResult` is one analyte within it. Tier-0:
`panel_type`, `analyte`, `collected_on`, `source` (orderable/trendable without a
key). **Tier-1**: panel/lab names + notes, and each result's value/unit/range/
flag/notes (one encrypted JSON blob per result). `lab_catalog.py` is a catalog of common analytes
(canonical unit + typical adult reference range + category + LOINC) and panel
templates, exposed at `GET .../lab-catalog` so entry pre-fills units and SUGGESTED
ranges. The catalogue's panic thresholds were removed on 2026-11-13 by design: we never call a
result critical from our own numbers.

**Where each range came from (`ref_source`, 2026-11-13).** Every result records the
source of its range inside its Tier-1 payload: `report` (read from a parsed report),
`user` (typed or changed by the person) or `suggested` (our catalogue range, pre-filled
and saved unchanged); null when the result has no range or predates the field — never
guessed. The server stores null whenever there is no `ref_low`/`ref_high`/`ref_text`.
`LabResultOut`, `LabTrendPoint` and `ReportLabResultItem` carry it, and every surface
that shows a result's range appends " (suggested)" for a suggestion (`refSourceSuffix`
twin, `tests/fixtures/lab_reference_ranges_v1.json`) so our number is never read as
the lab's. A parsed report's printed bounds win WHOLE (`seedRange` twin): one printed
side is never completed from the catalogue, and a suggestion holds only in a unit it can be
stated in (`suggestedRangeIn`): a row whose range is still ours re-derives it when its unit
changes, or blanks its bounds (it stays ours, so restoring the unit restores it).
**Collection dates.** `POST .../lab-extract` dates a report by the first date read from its text, else
by the document's own `document_date`, else null. An attachment filed from an email gets no
`document_date` from the email: the day it was sent is not the day it was written. Null leaves the review form's date EMPTY with
`COLLECTION_DATE_NEEDED` under it and Save off: never today, because a wrong day moves the result on
its trend. A result has a day and no time, so its chart point is stamped `civilNoonIso(collected_on)`
(noon in the account zone) and the chart is given `dateOnly`, which drops the clock time from its
labels. Never stamp `T00:00:00` or a UTC noon: west or far east of Greenwich that is another day.

**What the parser reads after a value** (`_read_lab_tail` in `app/services/extract.py`): the
unit, one range ("3.5 - 5.1") or one-sided bound ("< 41", "≥ 90", "up to 5"), and the report's
marker ("H", "LL", "CRITICAL", "↑") as `ExtractedLabResult.report_flag`, which seeds "Flag on the
report". It never returns "normal". Two ranges, a second bare number, a marker that contradicts
the range, words that make it a cut-off ("<25 deficient"), or a second range or marker under a value its range calls normal return neither, with `range_unread: true`: the
seeded row then shows `RANGE_UNREAD_NOTE` and keeps a BLANK range on every client, because a suggested one could call the value
normal against the report. A value equal to an exclusive bound ("41" against "< 41") is outside it, but stored
bounds are inclusive: the bound is kept and the side is seeded as the flag. A range or marker printed on the
line UNDER a result is never read as that result's, because a report read column by column can print another
row's there: the row is marked `range_unread` and its `context` shows both lines. **A result printed only as a
limit** ("CRP < 0.5 mg/L (<5)") has a null `value`, `value_text: "< 0.5"` and `ref_text: "< 5"`; every client
seeds a text row "< 0.5 mg/L" with no suggested range, so its flag is `indeterminate` unless the report prints
one. A limit that may be a guide a row of bands or a range without its result ("LDL < 2.0 optimal", "Vitamin D <25 25-50 >50", "CRP < 5 mg/L 12")
is not a candidate, and a unit the line does not print is never added to the text. **The report's own flag** is recorded per
result ("Flag on the report": low/high/critical low/critical high/abnormal) through the
existing `flag` input (`flag_source: "user"`) and read back as `LabResultOut.report_flag`
so editors round-trip it. A panel edit still REPLACES its results (a row sent without
`flag`/`ref_source` stores none). The portable archive carries `ref_source` and
`flag_source`; import keeps a recorded flag and never freezes an automatic one. A lab
explanation's revision drops the two new keys while null, so adding them did not make
existing explanations stale.

**Flags are DERIVED on read, never trusted from storage** — by the SERVER
(`resolve_flag` in `app/services/lab.py`). **No client re-derives a stored flag**:
only the server holds the `flag_source` user-override channel (the report's recorded
flag), so every surface (web, Android, iOS, and the offline archive
viewer — whose archive `app/export/portable.py` writes with the RESOLVED value)
renders exactly what it is given. The client twins (`web/src/lib/labs.ts`,
Android `ui/LabsScreen.kt`, iOS `Screens/LabsScreen.swift`) exist only for the
live preview while typing (`rowFlag`: the recorded report flag, else `autoFlag`).
`auto_flag` compares a numeric value with the result's OWN range only — no range and no
recorded flag is `indeterminate`, and "critical" comes only from a flag the report gave;
a result with no
number goes through `compute_qualitative_flag`, which compares `value_text` to
`ref_text` over a closed negative-expectation token set and returns `indeterminate`
whenever the comparison isn't safely decidable — **a false `normal` is the one
outcome that must not happen** (a REACTIVE serology used to be stamped `normal` at
write time). The stored flag survives only as the USER-OVERRIDE channel
(`flag_source: "user"` in the Tier-1 payload); anything else is recomputed, which is
what retro-fixes mis-stamped history without a decrypt-and-rewrite migration. **Every
new lab read path must go through `resolve_flag`** — the API, the report, the
caregiver overview, `rag/structured.py` and the offline viewer all do.

**`LabPanel.exclude_from_processing` ("Keep private", Tier-0)**
mirrors `Supplement`'s flag: a private panel (HIV/STI serology, tox screen, hCG) is
filtered from EVERY third-party egress — the physician report + share links, the
caregiver overview, `rag/structured.py`, and `/api/v1/labs` — while staying fully
visible in-app. The **portable archive and the encrypted backup deliberately keep
it** (the user's own complete, re-importable copy — filtering would corrupt a
round-trip), carrying the flag as a field. When you add a path that reads lab
panels, filter it (the Tier-2-holds-on-every-egress invariant). The report's labs
section is also **windowed + capped** (`LABS_WINDOW`/`LABS_MAX_PANELS`). The caregiver
overview (`GET /families/{fid}/caregiver/overview`, `app/services/caregiver.py`) gives each
row coverage counts next to its flags — `labs_recent` (lab results in the same window, counted
from the same non-private rows, so a private panel stays uncountable) and
`appointments_tracked` (real, non-self-log calendar events, scheduled or completed, any date)
— so a client can tell "nothing on record" from "nothing flagged" (web `lib/caregiver.ts`
`caregiverStatus` ↔ `caregiver_status` here: attention / review / coverage / clear / untracked).
"Overdue" there means an appointment (`digest.appointment_sql`); a missed medication reminder is
the regimen's to report.

Endpoints: `POST/GET/PATCH/DELETE .../lab-panels`, `GET .../lab-results?analyte=` (a
single analyte's trend). `PATCH` replaces results wholesale (a panel is edited as one
unit, the exercise-session precedent) and re-denormalises `collected_on` onto the
result rows. Every free-text field is length-bounded and `collected_on` cannot be in
the future — a 200 KB note once stretched the Labs page to a 1.8-million-pixel
horizontal scroll, and one 2099-dated panel hijacked the whole verdict band.

Frontend: `LabResultsCard` on the person page (panels with abnormal flags +
per-analyte trend chart) + `AddLabPanelDialog` (template → prefilled analyte rows with
live flag preview, create AND edit via a `panel` prop). **A trend chart normalises
units before plotting** (`LAB_UNIT_CONVERSIONS` in `web/src/lib/labs.ts`): HbA1c
recorded 6.2 % then 42 mmol/mol drew a RISING line on a "%" axis when 42 mmol/mol IS
6.0 %. A point whose unit can't be converted is EXCLUDED and said so — never coerced. **Each result keeps its own
range on a trend** (2026-11-13): `labTrendRanges` draws ONE band only when every plotted result shares one
two-sided range of the same kind (a suggested range is never "the same" as a printed one; a suggested band is
labelled "suggested range"); otherwise the shared chart draws each result's own range as a whisker at that
result (`pointRanges` on web `MeasurementChart` / Android + iOS `MeasurementChart`), with a caption and a
sentence in the chart's text alternative. One report's range never judges another report's result.
Lab panels ride the portable archive (structured JSON + a "Test results" tab in the
offline viewer) and round-trip on import.
