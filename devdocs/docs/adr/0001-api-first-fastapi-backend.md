---
title: "ADR-0001: One API-first FastAPI backend serves every client"
sidebar_label: "0001: One FastAPI backend"
sidebar_position: 1
sidebar_custom_props:
  area: "Platform and architecture"
description: "Why one FastAPI application, with a committed OpenAPI contract, serves the web, mobile, console and public API clients."
---

# ADR-0001: One API-first FastAPI backend serves every client

- **Status:** Accepted
- **Date:** 2026-06-29
- **Deciders:** Project maintainers

## Context

DossierMD stores medical and family-history data that has to reach several kinds of client:
a web app in the browser, phone apps that read device health data, an operator console, and
scripts run by self-hosters. The first commit in the repository already contained all of
these except iOS: a Python backend in `app/`, a React web app in `web/`, a separate operator
console in `admin/`, and a native Android app in `android/`. All of them talk to the same HTTP
API.

Two forces shaped the backend at that point:

- **The server decrypts.** Medical fields are encrypted with per-family keys that the server
  holds ([ADR-0004](/adr/0004-per-family-envelope-encryption),
  [ADR-0005](/adr/0005-server-held-keys-not-end-to-end)). Every rule about who may decrypt
  what has to live next to that key handling, in one place, so that no client can bypass it.
- **More clients were planned.** The first README described the project as "API-first
  (FastAPI + OpenAPI) so the same backend serves the web SPA today and native iOS / Android
  apps later", and as designed to grow into an optional hosted service without
  re-architecting.

The first commit also included `openapi.json` at the repository root,
`scripts/export_openapi.py` to regenerate it, a generated TypeScript client in the web app
and `scripts/gen_android_models.py` for Android. The API contract was a committed artefact
from day one.

## Options considered

### One FastAPI application, API only

An async Python web framework that generates an OpenAPI document from typed request and
response models. Python suits the work the backend does: parsing documents, FHIR export,
calling local AI models, cryptography through the `cryptography` package. Async request
handling fits a service that spends most of its time waiting on PostgreSQL and Redis. The
cost is that every client, including the web app, is a separate program that must be kept in
step with the API.

### A server-rendered web framework with an API added later

Django or Rails would have given the web app pages, forms and an admin for free. The phone
apps and scripts would then use an API built second. That makes the web app the primary
client and every other client a follower, which is the opposite of what the product needed:
the Android app's main job (syncing Health Connect data) is something the web cannot do.

### A backend-as-a-service with logic in the clients

A hosted database with client SDKs moves business rules into each app. That cannot work
with server-held encryption keys and an audited decryption boundary: the rules about
decryption would have to be repeated, and trusted, in every client.

### A backend per client

A "backend for frontend" per app lets each client shape its own API. It also duplicates
every rule about access, tiers and encryption, which is the logic that most needs to exist
once.

## Decision

We run **one FastAPI application** as the only backend. It exposes a JSON API, plus file
downloads and a server-sent events stream, and renders no HTML pages. The web app, the Android and iOS apps, the operator console and the
public API all call it. The operator CLI (`python -m app.cli`, installed as `dossiermd`)
calls the same service functions in-process rather than going over HTTP.

The OpenAPI document that FastAPI generates is the contract, committed as `openapi.json` and
regenerated after any change to an endpoint or model.

## Consequences

- **One place for the rules.** Access checks, data tiers, the crypto boundary and audit
  logging are written once, in `app/`, and every client inherits them.
- **The contract can be checked.** Because `openapi.json` is generated and committed, an
  API change shows up as a reviewable diff, and client types can be generated from it.
  [ADR-0016](/adr/0016-openapi-contract-and-codegen) records how the web and Android types
  are derived.
- **Thin clients, duplicated display logic.** Clients hold no business rules about access or
  encryption, but each one renders the same data. Pure formatting and calculation code
  (labels, chart maths, schedules) ends up written once per client language and kept in step
  by shared test fixtures. [ADR-0017](/adr/0017-shared-logic-twins) covers that cost.
- **Heavy work leaves the request path.** Python is slow for CPU-bound work, and some jobs
  run for minutes. Indexing, imports, exports and scheduled jobs run in a separate worker
  process ([ADR-0002](/adr/0002-postgres-redis-and-a-worker)), and OCR and models run in
  sidecars.
- **The API grew a second face.** A stable, versioned public API for third parties was later
  mounted inside the same application at `/api/v1`
  ([ADR-0029](/adr/0029-public-api-with-personal-access-tokens)), rather than as a new
  service.
- **Revisit if** a client needs capabilities that a request/response JSON API cannot serve
  well. So far, live updates have been added as server-sent events on the same application.

## Where it lives

- [`app/main.py`](gh:app/main.py): the application, its middleware, and the mounted
  `/api/v1` sub-application
- [`app/api/`](gh:app/api/): the routers, one module per domain
- [`app/schemas/`](gh:app/schemas/): the Pydantic request and response models
- [`openapi.json`](gh:openapi.json) and [`scripts/export_openapi.py`](gh:scripts/export_openapi.py):
  the committed contract and its generator
- [`app/cli.py`](gh:app/cli.py): the operator CLI over the same core
