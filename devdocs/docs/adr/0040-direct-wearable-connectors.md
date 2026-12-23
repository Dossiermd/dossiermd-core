---
title: "ADR-0040: Wearables connect directly, not through an aggregator"
sidebar_label: "0040: Wearables connect directly"
sidebar_position: 40
sidebar_custom_props:
  area: "Health data"
description: Why wearables connect to their vendors directly rather than through a third-party aggregator.
---

# ADR-0040: Wearables connect directly, not through an aggregator

- **Status:** Accepted
- **Date:** 2026-10-07
- **Deciders:** Project maintainers

## Context

Wearable and health-platform data reaches DossierMD in two ways. Phones read Health Connect
(Android) or Apple Health (iOS) on the device and upload batches. Cloud accounts (Withings,
Oura, Fitbit, Dexcom, Strava, Polar) are pulled by the server over each vendor's OAuth API.

The server-side pulls began as our own code in
[`app/services/oauth_health.py`](gh:app/services/oauth_health.py). In September 2026 we added a
second route beside it: a trimmed copy of the open-source Open Wearables project,
run as a sidecar with its own containers and database schema, which fetched and normalised
vendor data. Polar was the first provider moved onto it.

Reading the sidecar's source while extending it changed the picture:

- It replaced only fetch-and-normalise. OAuth, vendor app approval, scopes, token refresh and
  revocation stayed our responsibility whichever path we took.
- At the version we pinned it was not a superset of our connectors. Some providers lacked data
  types we already imported, and others were missing.
- Keeping its code paths correct for our data would have been our maintenance work too.
- It cost several thousand lines of vendored code, extra containers, a CI gate, a database
  schema, an upgrade burden, and an extra Compose profile for self-hosters.

Every connector needs real hardware to validate, whichever code fetches it, so the sidecar did
not remove the hardest part of the work.

## Options considered

### Move every cloud connector onto the aggregator sidecar

One upstream project maintains the vendor clients. The drawbacks are the ones above: we keep
the OAuth surface anyway, inherit upstream defects, and every self-hoster runs more services.

### Keep both paths

The sidecar for some providers, direct code for others. Two ways to sync the same kind of data
doubles the failure modes, the tests and the client copy, and makes cloud/device precedence
([ADR-0041](/adr/0041-cloud-and-device-precedence)) harder to state.

### Direct connectors only, with the aggregator as a reference

Remove the sidecar. Port the parts worth keeping (exact-timestamp, source-scoped correction
logic) into our own ingest code, and read the aggregator's MIT-licensed provider clients as a
reference when hardening ours.

## Decision

We pull every cloud provider with our own direct connector, and we do not run a wearable
aggregator. Each provider has exactly one cloud path. Phones remain the second ingest path,
for Health Connect and Apple Health.

The change landed in two steps: Polar moved to a direct connector on 2026-10-07, and the
sidecar, its settings, containers, CI job and schema were removed on 2026-10-08 by a forward
migration
(`0163_remove_wearable_state`). The registry ([`IntegrationDef`](gh:app/services/integration_registry.py#IntegrationDef))
no longer has an "ingest" field, because only one cloud path exists.

The same work hardened the direct connectors to a shared standard:

- Direct pulls stamp their source and dedupe on the exact timestamp within that source, so a
  vendor correction updates the stored reading and never touches readings from other sources
  ([`connector_ingest.py`](gh:app/services/connector_ingest.py)).
- A sub-fetch that fails holds the sync cursor so the next sync retries that window. A scope
  the grant lacks marks the endpoint unavailable instead of failing the sync.
- Every list endpoint pages to one window end captured at the start of the sync, and response
  bodies are size-bounded ([`bounded_http.py`](gh:app/services/bounded_http.py)).

## Consequences

- One code path per provider. Fixes, tests and the client copy have one place to go.
- Self-hosters run no wearable services beyond the API and worker. A cloud connector needs its
  OAuth client credentials and its feature flag.
- We maintain every vendor client ourselves, including API changes and shutdowns. The legacy
  Fitbit Web API shutdown is handled in our own code.
- Every cloud connector carries a **Beta** label on all clients until it has been validated on
  real hardware. The registry's `beta` field is the source of that label.
- Strava's connector was switched off in code on 2026-10-09; its registry entry stays, marked
  `switched_off`, so no new connection is offered and no existing one syncs.
- Providers that have no cloud connector (for example Garmin, registered but not available)
  still reach DossierMD through the phone's health store.
- Revisit if an aggregator becomes a superset of what we import and can run without extra
  services for self-hosters.

Related: [ADR-0041](/adr/0041-cloud-and-device-precedence) (precedence between the two paths),
[ADR-0027](/adr/0027-cgm-credentials-stay-on-the-phone) (LibreView, which the phone pulls).

## Where it lives

- [`app/services/oauth_health.py`](gh:app/services/oauth_health.py): per-provider fetch and mapping
- [`app/services/integration_registry.py`](gh:app/services/integration_registry.py): one registry entry per integration
- [`app/services/connector_ingest.py`](gh:app/services/connector_ingest.py): source-scoped exact-point ingestion
- [`app/services/bounded_http.py`](gh:app/services/bounded_http.py): bounded JSON responses
- [`tests/test_connector_ingest.py`](gh:tests/test_connector_ingest.py)
