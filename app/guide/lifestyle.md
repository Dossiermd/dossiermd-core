# Architecture: lifestyle (social history + weight goals)

`app/models/lifestyle.py`, `app/api/lifestyle.py`. **SocialHistory**
is ONE lazily-created row per person: smoking status/quit date/amount, alcohol
units/week, and substance-use notes — tiering mirrors `Assessment` (Tier-0 identity,
whole payload Tier-1, AAD-bound; in the key-change and backup registries).
**Privacy invariant: the drug-use fields and free-text notes NEVER leave via any
report/share egress** — the report's `lifestyle` section carries smoking + alcohol
STATUS only (regression-tested in `tests/test_lifestyle.py`). Web:
`SocialHistoryCard` on the person page (smoke-free streak from the quit date).
Substance screening rides the ASSESSMENTS engine (`auditc` catalog
entries — clients render generically, zero client code). Ongoing quantities are
ordinary measurements: `MetricType.cigarettes`/`alcohol_units` (label/unit/direction
twins updated web `schedule.ts` ↔ Android `ui/Metrics.kt`). **WeightGoal** is one
Tier-0 row per person (the `MetricRange` "thresholds aren't PHI" precedent):
target + optional start/target date; **adults only, enforced server-side** (children
get growth percentiles); web `WeightGoalCard` on the Measurements weight view shows
progress/pace vs the sustainable 0.5–1 kg/week band + a 7700 kcal/kg daily hint, and
keeps the chart's `MetricRange.target` in sync on save. Android UI for both cards is
a known gap (tracked as an issue).
