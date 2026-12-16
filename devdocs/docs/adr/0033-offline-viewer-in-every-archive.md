---
title: "ADR-0033: Every archive embeds an offline viewer, and its build is committed"
sidebar_label: "0033: Offline viewer in every archive"
sidebar_position: 33
sidebar_custom_props:
  area: "Backup, export and erasure"
description: Why every portable archive carries a self-contained offline viewer, and why that viewer's build is committed to the repository.
---

# ADR-0033: Every archive embeds an offline viewer, and its build is committed

- **Status:** Accepted
- **Date:** 2026-08-17
- **Deciders:** Project maintainers

## Context

Backup and export are first-class ([ADR-0013](/adr/0013-backup-and-export-are-first-class)).
The portable archive is the export a person keeps: a zip of their family's data in readable
form that DossierMD can also re-import. Before August 2026 it held JSON files and the
original documents. That is complete, but a JSON file is not something a patient can open
at a pharmacy counter, hand to a new doctor, or read in twenty years when the service that
made it may be gone.

A useful archive has to be readable with nothing but a browser: no server, no network, no
account, no install. That rules out the live web app, which needs the API. It also sets hard
technical limits, because an unzipped archive opens from `file://`, where browsers block ES
modules, refuse to `fetch` sibling files, and may refuse `localStorage`.

The viewer landed on 2026-08-17.

## Options considered

### Static HTML pages rendered on the server at export time

No JavaScript. Every chart and table would need a second, server-side rendering of logic
the web app already has, and that copy would drift from what the app shows.

### Ship the web app itself in the archive

One codebase. It pulls in the API client, auth, live queries and a large bundle, and it
can't run under `file://`.

### A small read-only app that reuses the web app's pure modules

A separate package that imports the web app's charting, formatting and label logic by
source, renders the archive's own data, and can't reach the network.

### Build the viewer during each export, or commit the built files

Building at export time means every server, the CLI and the test suite need Node. A
committed build needs a guard against going stale.

## Decision

We embed an offline viewer in every portable archive, and we commit its built files.

- **The viewer** is the `viewer/` package: a React app that bundles web's pure modules
  (`@` → `web/src`) and `@dossiermd/shared` by source, so a chart, formatter or label map
  has one definition and the archive can't disagree with the app. It has no writes, no auth
  and no API client.
- **It works from `file://`.** The bundle is one classic script and one stylesheet, data
  arrives as classic scripts rather than by `fetch`, routing uses the URL hash, and storage
  access is wrapped so it can fail. A build plugin (`forbidModules`) fails the build if the
  graph reaches the API client, providers, query libraries or other network-capable modules,
  and the built `index.html` is checked for external URLs. No fonts, map tiles or analytics
  load.
- **The build is committed** at `app/export/viewer_assets/`, so pip, the CLI and pytest
  never need Node, and the exporter copies it into every archive. The build is
  byte-deterministic (no content hashes, sourcemaps or timestamps). A required CI check,
  "Committed viewer dist is fresh (rebuild-and-diff)", rebuilds it on every pull request
  and fails if the committed files differ.
- **The viewer is a fifth patient surface, for read paths.** Every new patient-facing domain
  must ride the archive and be rendered by the viewer, or excluded with a written reason, in
  the same unit of work. Coverage gates check every nav and feature-flag key against the
  committed `viewer-manifest.json`.

## Consequences

- An export is a working, browsable copy of the record that needs nothing from us to open.
  That is a large part of what "your data is yours" means here.
- Any edit under `viewer/`, `web/src/lib/` or `shared/src/` changes the viewer's bytes, so it
  must be followed by `npm run build:viewer` and a commit of the dist. Contributors who
  touch shared web logic meet this rule often. Merge conflicts in the dist are resolved by
  rebuilding, never by hand.
- Web's pure modules must stay pure: no React Query, no API client, no top-level storage
  access. That shapes how web code is split.
- Every byte of the bundle is copied into every archive, so a size budget caps it.
- Some features can't work offline (DICOM imaging, `.eml` previews, map tiles). They show a
  stated limitation in the viewer rather than a broken page.
- The viewer renders Tier-2 items the in-app view would show, because a copy of record that
  left out a medication would be wrong. The archive is the person's own. It is readable
  plaintext unless the person sets an optional export passphrase, which wraps the whole zip
  (Argon2id and AES-256-GCM). The encrypted backup is a separate format
  ([ADR-0022](/adr/0022-zip-backup-format-v2)).
- **Revisit if** browsers relax `file://` rules enough to run the web app directly, or the
  bundle budget can't hold the features people need.

## Where it lives

- [viewer/](gh:viewer/): the viewer package; [viewer/build/plugins.ts](gh:viewer/build/plugins.ts)
  for the firewall and size budget
- [app/export/viewer_assets/](gh:app/export/viewer_assets/): the committed build
- [app/export/viewer.py](gh:app/export/viewer.py) and
  [app/export/portable.py](gh:app/export/portable.py): how the exporter embeds it
- [.github/workflows/viewer-gate.yml](gh:.github/workflows/viewer-gate.yml): the
  rebuild-and-diff check
- [tests/test_viewer_assets.py](gh:tests/test_viewer_assets.py) and
  [web/src/lib/viewerCoverage.test.ts](gh:web/src/lib/viewerCoverage.test.ts): the coverage
  gates
- [The offline archive viewer](../explanation/architecture/offline-viewer.md) and
  [Rebuild the offline viewer](../how-to/contributing/rebuild-the-offline-viewer.md)
