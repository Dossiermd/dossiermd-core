---
title: "ADR-0051: Reference ranges belong to the person"
sidebar_label: "0051: Ranges belong to the person"
sidebar_position: 51
sidebar_custom_props:
  area: "Health data"
description: Why a reading is judged only against a range the person set or accepted, and suggested ranges never produce a verdict.
---

# ADR-0051: Reference ranges belong to the person

- **Status:** Accepted
- **Date:** 2026-11-06
- **Deciders:** Project maintainers

## Context

Measurement charts shade a reference band, and status chips say whether a reading sits inside
it. Until November 2026 the server resolved that band per component in a fixed order: the
person's own range if they had set one, else a condition-based target (for example a glucose
band for someone with diabetes), else a general adult reference (blood pressure 90–120 over
60–80, heart rate 60–100, and so on). Readings were judged against whatever came out, and some
insight tiles counted readings against fixed bands ("In 60–100 bpm").

A general band is a population figure, not the person's target. A resting heart rate of 52 on a
beta blocker, or a blood pressure target a clinician set lower, read as "Low" or "High" against
it. Telling someone a reading is "Normal" or "Abnormal" is a clinical judgement, and the product
was making it silently, against a range the person never chose.

The server was already the only place ranges were resolved. Clients only projected what the
server sent, and a metric with no range at all (a custom series) already had a "no reference"
state that suppressed verdicts. Lab results were already judged against the range stored with
each result, apart from a few catalogue panic thresholds that were removed later.

## Options considered

### Keep the defaults, label them better

Show "General reference" beside every verdict. The verdict is still the product's, and a label
is easy to miss.

### Remove reference bands entirely

No verdicts anywhere. People who want a band, including those with a clinician's target, would
lose it.

### Suggest, and judge only against what the person accepts

The product still proposes a band, labelled with its source. A reading is judged only against
a range the person set or explicitly accepted.

## Decision

A reading is compared only with a range the person set or accepted. Everything the product
proposes is a suggestion.

- [`resolve_measurement_policy`](gh:app/services/measurement_policy.py#resolve_measurement_policy) puts only the
  person's own components in `resolved_range`. The condition and general bands move to a
  separate `suggested_range`, which never takes part in a verdict, a range share or a band.
- Accepting a suggestion writes it as the person's `MetricRange`. A stored bound is the act of
  acceptance; there is no separate flag to drift. The editor offers **Use suggested range**
  (fill only the sides the person hasn't set) and **Remove my range**.
- [`classify_component`](gh:app/services/measurement_policy.py#classify_component) reports "within" only
  when both edges are the person's. With one edge set, only the outside direction is reported.
  A blood-pressure reading is "within" only when both pairs are complete.
- The words are "Within your range", "Above your range" and "Below your range", never "Normal"
  or "In band", and they are shared copy on web, Android and iOS. Insight tiles that counted
  readings against fixed bands were removed.
- `suggested_range` is left out of every egress: reports, share links and the portable archive
  carry only what the person accepted.

## Consequences

- Existing accounts lost their bands and status chips until each person accepted a range. That
  was the intended result of the rule; the suggestion is one tap away.
- The public demo stores accepted ranges for its personas, so it still shows bands.
- A clinician's target and the person's own choice are treated the same, because both are the
  person's.
- Plausibility checks are separate: the unit registry's hard bounds
  ([ADR-0045](/adr/0045-canonical-measurement-values)) and the prompts that ask the person to
  confirm an unusual entry ("That's a big change from your last reading"). They never say a
  value is normal.
- Lab results follow the same principle: each result is judged against its own stored range,
  usually the one printed on the report. Later work (2026-11-16) recorded where each lab range
  came from and marked catalogue ranges as suggested.

Related: [ADR-0017](/adr/0017-shared-logic-twins) (the ranges copy twin).

## Where it lives

- [`app/services/measurement_policy.py`](gh:app/services/measurement_policy.py): resolution, `suggested_range`, verdicts
- [`app/models/metric_range.py`](gh:app/models/metric_range.py): the person's range
- [`web/src/lib/ranges.ts`](gh:web/src/lib/ranges.ts) and its Android (`ui/Ranges.kt`) and iOS (`UI/Metrics.swift`) twins: shared copy and editor rules
- [`tests/test_no_range_no_verdict.py`](gh:tests/test_no_range_no_verdict.py), [`tests/test_metric_range.py`](gh:tests/test_metric_range.py)
