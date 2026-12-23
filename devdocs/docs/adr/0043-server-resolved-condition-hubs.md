---
title: "ADR-0043: Condition hubs are resolved on the server"
sidebar_label: "0043: Hubs resolved on the server"
sidebar_position: 43
sidebar_custom_props:
  area: "Health data"
description: Why condition hubs are assembled and resolved on the server rather than on each client.
---

# ADR-0043: Condition hubs are resolved on the server

- **Status:** Accepted
- **Date:** 2026-10-11
- **Deciders:** Project maintainers

## Context

A condition hub is a dashboard for one person's condition: the relevant measurements, labs,
medications, episodes, screenings and documents on one page. Until October 2026 there were
14 fixed hubs, each defined in a client-side catalogue (web `conditionHub.ts` with Android and
iOS twins). The client matched the catalogue against the decrypted condition record's title
and ICD-10 code, then issued the same per-domain reads the person page makes and drew a fixed
page.

The next step was to let people build their own hubs: ordered, resized tiles, free-standing
hubs that aren't tied to a condition, overlays of several series on one time axis,
correlation between two series, comparison of two periods, a printable view, and a live share
link for a clinician. Most tiles compute something from Tier-1 data: an in-range percentage, a
correlation with a confidence interval, a lab trend in one converted unit.

Two constraints applied:

- A condition must never be queried by concept. A request such as `?concept=E11` would put a
  diagnosis in plaintext in access logs. The old matcher avoided that by matching on the client.
- The same analysis had to read identically on web, Android, iOS, in print, in a share link and
  in the offline archive. The server already computed Tier-1-derived statistics through the
  crypto boundary for measurement summaries and the trigger finder.

## Options considered

### Keep computing on the clients

Each client fetches the raw series and computes every tile. Every new tile kind becomes three
twins (TypeScript, Kotlin, Swift), plus a fourth copy for the share link and print, which have
no client. Correlation and windowed statistics are easy to get subtly different per platform.

### Resolve on the server, render on the clients

One Python resolver reads the hub's sources inside the request, through the audited boundary,
and returns tile data ready to draw. Clients render. Share links and print use the same
resolver with an egress plan.

## Decision

We resolve hub tile data on the server, and the clients only render it.

- Built-in hubs became server-side **templates**. The matcher (ICD-10 prefix, then title
  substring, ongoing conditions only) runs over records decrypted in the same request. A
  matched condition with no saved layout is a **virtual hub** with an opaque id, so no
  condition key appears in a URL. Saving a change turns it into a stored row.
- A hub's title, template and every tile are one Tier-1 ciphertext. Only ids, position and
  flags are Tier-0.
- `POST /families/{family_id}/members/{member_id}/hub-data` is a read. The resolver opens the
  boundary once, isolates each tile, and charges a decrypt budget before decrypting
  (`hub_decrypt_budget`, 200,000 rows by default). Too much data is reported as such, never
  silently truncated.
- Statistical honesty rules live in one place: grain routing from the rollup twin
  ([ADR-0023](/adr/0023-rollup-buckets-for-charts)), minimum sample sizes, a stated day basis for
  correlation with the caption "An association, not a cause.", and lab values converted through
  one table, with unconvertible points excluded and counted.
- One egress planner decides what a share link or print may carry: private items are dropped,
  and so are journal tiles and source-record free text. A hub on a private condition can't be
  shared.

## Consequences

- One definition of every tile's numbers. Web, Android, iOS, print and share links agree by
  construction. The clients keep only layout and copy twins (`web/src/lib/hubs.ts` and its
  Android and iOS counterparts).
- The server now decrypts more per request for a hub page. The decrypt budget and bounded
  windows keep that in check, and no resolver output is cached.
- Journal and mood analytics, previously computed only on the device, may now be computed by
  the server for the journal's authorised reader, in the app only. They never reach a report,
  a share link, the RAG index or the assistant.
- The offline viewer can't call the server, so archives carry a derived hub dataset for each
  visible hub over fixed windows ([ADR-0033](/adr/0033-offline-viewer-in-every-archive)).
- Creating and customising hubs is behind the `hub_builder` flag, off by default; template hubs
  ride the existing `condition_hubs` flag.

## Where it lives

- [`app/services/hubs/`](gh:app/services/hubs/): [`templates.py`](gh:app/services/hubs/templates.py#match_hubs) (matcher), [`resolve.py`](gh:app/services/hubs/resolve.py#resolve_request) (the resolver), `egress.py` (share and print plan), `grain.py`, `analysis.py`
- [`app/api/hubs.py`](gh:app/api/hubs.py), [`app/schemas/hubs.py`](gh:app/schemas/hubs.py), [`app/models/hub.py`](gh:app/models/hub.py)
- [`tests/test_hub_resolver.py`](gh:tests/test_hub_resolver.py), [`tests/test_hub_analysis.py`](gh:tests/test_hub_analysis.py), [`tests/test_hub_review_privacy.py`](gh:tests/test_hub_review_privacy.py)
