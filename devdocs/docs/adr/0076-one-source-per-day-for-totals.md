---
title: "ADR-0076: A day's steps or calories come from one automatic source"
sidebar_label: "0076: One source per day total"
sidebar_position: 75
sidebar_custom_props:
  area: "Health data"
description: "When a phone and a cloud wearable both report the same day, the day's total uses one of them, the cloud connection first. Every reading stays stored."
---

# ADR-0076: A day's steps or calories come from one automatic source

- **Status:** Accepted
- **Date:** 2026-12-22
- **Deciders:** Project maintainers

## Context

[ADR-0041](/adr/0041-cloud-and-device-precedence) skips a phone reading when a cloud connection
for the same app covers it. It recognises the app by the writer the phone names on each reading.

Steps, distance and calories arrive from the phone differently. Health Connect and Apple Health
merge every app's data into one total for the day, and that total names no writer. ADR-0041 has to
accept it, because it may hold steps nobody else recorded. A person with an Oura ring and a phone
therefore has two rows for the same day, 9,000 from the phone and 8,000 from the ring, and every
place that adds up the day showed 17,000.

The total is worked out in several places: the server's summary, chart buckets, hub tiles, triggers
and doctor report, the offline viewer, and the charts and nutrition pages in the web, Android and
iOS apps.

## Options considered

### Skip the phone's total on upload when a cloud connection exists

This is ADR-0041 extended to totals. It loses data for good on every day the ring was in a drawer,
because at upload time the server cannot know whether the cloud will report that day.

### Take the largest value of the day

Simple, and close to right on most days. But the source would change from day to day, so a trend
would mix two devices that count differently, and nobody could say which device a figure is from.

### Choose one source per day when adding up

Keep every reading. When a day's total is worked out, pick one automatic source and add only its
readings.

## Decision

We will choose one source per day when adding up. For one person, one series, one unit and one day:

1. If a cloud connection reported the day, count only that connection's readings. If several did,
   use the one whose name comes first in the alphabet, so the answer never changes between two
   reads.
2. Otherwise, if the phone sent its merged total (`health_app` with no app named), count only that.
3. Otherwise, add up every other automatic reading, as before.

Readings a person entered themselves (typed, spoken, a home test or through an assistant) are
always added on top, because they record something the person says the devices missed.

A reading whose unit cannot be converted never wins a day. A window that covers part of a day
chooses from the whole day, so a cut day whose own source reported outside the window has no total
there. Only day totals leave readings out: lists, exports, counts and the
latest value still show every reading. The doctor report lists them all too, and marks the ones its
chart does not add.

ADR-0041 rejected "accept both and deduplicate on read" because it needed a fuzzy match between
near-duplicates in every reader. This rule matches nothing. It compares the source stamped on each
row, it is exact, and it is one function per language, all tested on one shared fixture. ADR-0041
still applies first, to every phone reading that names its app.

## Consequences

- A phone-only day and a cloud-only day are unchanged.
- Deleting the cloud reading, or disconnecting and deleting its data, gives the day back to the
  phone. Nothing needs to be imported again.
- Chart buckets are worked out again once, because their stored format changed.
- The rule has four copies (Python, TypeScript, Kotlin and Swift) that must change together.
- Known limits:
  - Typing in a whole day's total beside a wearable still counts both. The entry is visible in the
    data table and can be deleted.
  - A cloud total of zero, such as a ring left at home, still wins the day over the phone.
  - Today's total can go down when a cloud connection's first, partial figure replaces the phone's.
  - In a zero-standing-key family a sync without keys can add a reading but not replace it, so a
    cloud day total is stored only once the day is over everywhere, at 12:00 UTC the next day. Until
    then the day shows the phone's total, or none.
  - Chart buckets choose per UTC day and the account's own day view chooses per local day. The two
    can pick differently for people far from UTC, because the phone's total is stored at midday
    where the person is.
  - A cloud day total is stored at 10:00 UTC, which is the day the provider reported everywhere
    from UTC-10 (Hawaii) to UTC+13:59 (New Zealand, Tonga). No single instant suits every zone:
    the account's own day view shows it one day early in American Samoa and Niue (UTC-11) and one
    day late in Kiribati's Line Islands (UTC+14).
- We would revisit this if people ask to choose the source themselves.

## Where it lives

- Server: [`app/services/day_total_sources.py`](gh:app/services/day_total_sources.py)
- Web and the offline viewer: [`dayTotals.ts`](gh:web/src/lib/dayTotals.ts)
- Android: [`DayTotals.kt`](gh:android/app/src/main/java/com/dossiermd/ui/DayTotals.kt)
- iOS: [`DayTotals.swift`](gh:ios/DossierMD/UI/DayTotals.swift)
- Shared cases: [`day_total_sources_v1.json`](gh:tests/fixtures/day_total_sources_v1.json)
