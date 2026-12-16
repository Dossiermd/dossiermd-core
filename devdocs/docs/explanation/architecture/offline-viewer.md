---
title: "The offline archive viewer"
sidebar_label: "Offline viewer"
sidebar_position: 7
description: "The read-only app inside every portable archive: how it is built from the web app's own code, why its build output is committed, and how an archive delivers data to it."
---

# The offline archive viewer

Every portable archive that DossierMD exports carries a small app. Unzip the archive, open
`index.html`, and the record opens in a browser: people, the family tree, charts, labs,
medications, documents. It needs no server, no network, no account and no install. This page
explains how that app is built and delivered, and the rules that keep it honest. It is for
contributors who change shared client code, and for anyone who wants to know what an archive
contains.

The viewer is the reason an export is more than a data dump. One of the project's binding
principles is "backup and export are first-class"
([ADR-0013](/adr/0013-backup-and-export-are-first-class)), and an archive that a person can read
in ten years without DossierMD keeps that promise
([ADR-0033](/adr/0033-offline-viewer-in-every-archive)).

## What it is, and what it is not

The viewer in [`viewer/`](gh:viewer/) is a React app, but it is not a second copy of the web app.
It bundles the web app's own pure modules from source (`web/src/lib`, through the alias `@`) and
the `@dossiermd/shared` package. A chart, a formatter or a label map has one definition, so the
archive cannot quietly disagree with the live app.

It is **read-only by construction**. It has no API client, no authentication and no write path.
The build enforces this: a module firewall fails the build if anything in the bundle reaches
`web/src/lib/api.ts`, the app's providers, TanStack Query, a toast library, or any of the heavy
or network-capable libraries the live app uses (maps, DICOM decoding, QR codes, passkeys). It
also fails on any dynamic `import()`.

## How it is built and delivered

```mermaid
flowchart TB
  src["viewer/ source"]
  lib["web/src/lib"]
  shared["shared/src"]
  build["npm run build:viewer"]
  dist["app/export/viewer_assets/"]
  image["api and worker image"]
  exporter["app/export/portable.py"]
  archive["Portable archive ZIP"]
  browser["Browser, from disk"]
  src --> build
  lib --> build
  shared --> build
  build --> dist
  dist --> image
  image --> exporter
  exporter --> archive
  archive --> browser
```

1. `npm run build:viewer`, from the repository root, builds the shared package and then the
   viewer with Vite.
2. The output goes to [`app/export/viewer_assets/`](gh:app/export/viewer_assets/): `index.html`,
   one script (`app.js`), one stylesheet (`app.css`), `viewer-manifest.json` and the third-party
   licence notices.
3. That directory is **committed to the repository**. The API and worker image copies it in like
   any other source file.
4. When a user exports a portable archive, [`app/export/portable.py`](gh:app/export/portable.py)
   writes the data and files, and [`app/export/viewer.py`](gh:app/export/viewer.py) adds the
   viewer bundle and this archive's data shards.

### Why the build output is committed

Committing a build artefact is unusual, and it is deliberate. The Python side (the API, the
worker, the CLI and the test suite) must be able to produce an archive with no Node toolchain
installed. A self-hoster who installs the backend gets a working viewer in every export.

The cost is that the committed bundle must never drift from its sources. Three things keep it in
step:

- **The build is byte-for-byte deterministic.** There are no content hashes, source maps or
  timestamps, and the manifest is written with sorted keys. Building twice gives identical
  output.
- **CI rebuilds and compares.** The `viewer-gate.yml` workflow rebuilds the viewer and fails if
  the result differs from what is committed. It must pass before merge.
- **Any change to `viewer/`, `web/src/lib/` or `shared/src/` needs a rebuild**, committed with
  the source change, because all three are inputs to the bundle.

[Rebuild the offline viewer](../../how-to/contributing/rebuild-the-offline-viewer.md) has the
steps. A merge conflict in the bundle is resolved by rebuilding, never by hand.

## Inside an archive

```mermaid
flowchart LR
  zip["archive.zip"]
  manifest["manifest.json"]
  index["index.html"]
  viewerdir["viewer/: app.js, app.css"]
  shards["viewer/data/: boot.js and shards"]
  data["data/: one JSON file per resource"]
  docs["documents/: original files"]
  fhir["fhir/bundle.json"]
  zip --> manifest
  zip --> index
  zip --> viewerdir
  zip --> shards
  zip --> data
  zip --> docs
  zip --> fhir
```

`manifest.json` names the format, the schema version and the counts. The `data/` folder is the
canonical, re-importable copy of the record, and the original uploaded files ride beside it, with
profile photos and meal photos in their own folders. The viewer is an extra layer: delete
`viewer/` and nothing is lost. An archive is decrypted by design, because a copy that only
DossierMD could open would defeat its purpose. It includes private (Tier 2) rows, marked as
private, because it is the family's own copy of its record. An export
can also be wrapped in a passphrase ([file formats](../../reference/file-formats.md)).

## Working under `file://`

A page opened straight from disk runs at an opaque origin, and browsers restrict it heavily. The
viewer is shaped by those limits:

- **No ES modules.** Browsers block `<script type="module">` from `file://`, so the bundle is one
  classic script in IIFE form. This is also why dynamic imports are banned: they would emit a
  chunk the archive does not contain.
- **No fetching sibling files.** Data cannot be loaded with `fetch`, so it is delivered as
  scripts. `index.html` creates a queue, `window.__DMD_DELIVER__`, and each data file is one
  statement that pushes a `[key, part, payload]` entry onto it. `viewer/data/boot.js` carries the
  manifest, the viewer context and the dataset index; the other files carry rows, in parts.
- **No external URLs.** There are no CDNs, fonts, map tiles or analytics. A test asserts that
  `index.html` contains no `http://` or `https://` reference.
- **Unreliable local storage.** Browsers may refuse or partition storage for local files, so the
  viewer wraps every access and works without it.
- **Hash routing.** Every address is `index.html#/...`, because a path such as `/measurements`
  would be a missing file on disk.

The exporter writes `boot.js` last. If an archive is cut short, the viewer reports it as broken
instead of showing half a record. `BOOT_PROTOCOL`, stamped into the manifest at build time, names
the shard format; the exporter refuses to write against a bundle that disagrees, and the viewer
refuses to render an archive it does not understand.

Payloads are written as ASCII-only JSON with `</` and `<!--` escaped, so no decrypted value can
close the script tag it sits in.

## Files in the viewer

The viewer links to the original documents in the archive. A file with no recorded scan approval
gets no link at all. It embeds a file inline only when the archive's file-safety record, the
file's type, its extension and the preview kind all agree; older entries are offered as a
download only. PDFs open in
a sandbox with scripts disabled. DICOM images are shown as PNG previews under `viewer/previews/` that
the exporter rendered when it built the archive, up to `DM_ARCHIVE_DICOM_PREVIEWS_MAX` slices;
the original DICOM files are included as well.

## The read-parity rule

The viewer is the fifth patient surface, for reading only. A new patient feature is not finished
when the live apps show it. In the same change it must also travel in the archive and either be
shown by the viewer or be listed as excluded, with a sentence that the reader of the archive will
see. Three gates enforce this: the viewer's own registry and coverage test, a backend test over
the committed manifest ([`tests/test_viewer_assets.py`](gh:tests/test_viewer_assets.py)), and a
web test that checks every feature flag is classified. The
[cross-platform parity](../design/cross-platform-parity.md) page explains the wider rule.
