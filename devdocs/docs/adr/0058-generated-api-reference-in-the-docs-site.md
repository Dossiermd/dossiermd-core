---
title: "ADR-0058: The docs site publishes a generated reference for the public API"
sidebar_label: "0058: Generated API reference"
sidebar_position: 58
sidebar_custom_props:
  area: "Platform and architecture"
description: Why the docs site generates an HTTP API reference for /api/v1 from the committed contract, why only the public API, and what it shares with the marketing site.
---

# ADR-0058: The docs site publishes a generated reference for the public API

- **Status:** Accepted
- **Date:** 2026-11-19
- **Deciders:** Project maintainers

## Context

[ADR-0057](/adr/0057-docusaurus-for-the-docs-site) left the public API documentation on the
marketing site and named moving it here as a separate decision. The marketing site's pages
are hand-built React components. Their operation list comes from a
projection of the contract (now [`devdocs/scripts/generate-pat-reference.mjs`](gh:devdocs/scripts/generate-pat-reference.mjs)),
which reads the `/api/v1` schema that
[`scripts/export_openapi.py`](gh:scripts/export_openapi.py) embeds in `openapi.json` under
`x-dossiermd-pat-v1`. Each operation also has notes a person has reviewed, in
[`devdocs/api/pat-v1.reviewed.json`](gh:devdocs/api/pat-v1.reviewed.json) (moved there from the site). Every
review row is pinned to a SHA-256 digest of its operation, so a changed operation fails the
projection until someone reviews it again.

The people who read this site include people writing scripts against their own server, and
the security reviewers who want to see exactly what the API exposes. Both need every field
of every request and response. The marketing pages are an introduction and don't list them.
`openapi.json` also describes the internal API that the web and mobile apps use: 486 paths,
with no version and no promise of stability.

## Options considered

### Leave the reference on the marketing site only

Nothing changes, and there is one place to look.

Drawbacks: the reference stays outside this site's search, sidebar and link checks. Schema
detail has to be added to the React pages by hand.

### Generate a reference here from the reviewed projection (chosen)

Build an OpenAPI document from the same projection and reviewed notes the marketing site
uses, and render it with `docusaurus-plugin-openapi-docs`. Every request and response field
is shown, with code samples, inside this site's sidebar and search.

Drawbacks: the plugin and its theme add a large dependency tree, including Postman's code
generators. Both references exist side by side for now.

### Generate a reference from the whole openapi.json

Publish the internal API too.

Drawbacks: the internal routes are a contract between the server and DossierMD's own clients,
and change with them. Publishing them as a reference reads as a promise of stability that
does not exist ([ADR-0016](/adr/0016-openapi-contract-and-codegen),
[ADR-0029](/adr/0029-public-api-with-personal-access-tokens)).

### A standalone API viewer page (Redoc, Scalar)

One page that renders the OpenAPI document by itself.

Drawbacks: it sits outside the site's sidebar, search and theme. Some viewers load their
script or fonts from a CDN, which the docs avoid
([ADR-0035](/adr/0035-no-third-party-requests-from-apps)).

## Decision

The docs site publishes a reference for **`/api/v1` only**, generated at build time.
[`devdocs/scripts/build-api-spec.mjs`](gh:devdocs/scripts/build-api-spec.mjs) imports the
marketing site's projection, so both references pass the same review gate and list the same
operations. It then:

- adds a placeholder server address, because every install has its own
- replaces the raw `authorization` header with a bearer-token scheme that carries each
  operation's scope
- documents the error shape `/api/v1` really returns, `{"error": {"code", "message"}}`,
  instead of FastAPI's generated validation-error schema
- removes text meant only for contributors (design-spec citations, twin file lists) and gives
  each operation a readable title
- checks every string against the public-safety rules the prose check uses

The generated document and pages are not committed. `npm run build` and `npm run dev`
regenerate them from `openapi.json`. The page offers the document as a download, and
`llms.txt` points agents to it. The request panel's **Send** button is hidden: requests
belong on the reader's own server, not on a docs page.

## Consequences

- **One review gate for both references.** An operation whose schema changed without a
  re-review fails the docs build as well as the marketing site's.
- **More to maintain.** The OpenAPI plugin, its theme and their dependencies need updates.
  `npm audit` reports advisories in some of them (an old Faker in Postman's collection
  library, and older `js-yaml`, `yaml` and `uuid`). They only process this repository's own
  spec, at build time or to render code samples, so none of them sees untrusted input.
- **Two references for now.** The marketing site keeps its introduction and examples. It can
  link here for the full reference, or drop its own operation list later.
- **The builder holds some API knowledge.** Page titles and the documented error responses
  live in `build-api-spec.mjs`. A new operation fails the build until it has a title.

## Where it lives

- [devdocs/scripts/build-api-spec.mjs](gh:devdocs/scripts/build-api-spec.mjs): builds the
  OpenAPI document from `openapi.json`
- [devdocs/docusaurus.config.ts](gh:devdocs/docusaurus.config.ts): the OpenAPI plugin and theme
- [devdocs/src/sidebar/apiSidebarItems.ts](gh:devdocs/src/sidebar/apiSidebarItems.ts): puts the
  generated sidebar under Reference
- [devdocs/scripts/generate-pat-reference.mjs](gh:devdocs/scripts/generate-pat-reference.mjs): the
  shared projection and review gate
