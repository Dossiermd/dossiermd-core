---
title: "ADR-0035: Apps self-host their assets; map tiles are the one third-party request"
sidebar_label: "0035: No third-party requests from apps"
sidebar_position: 35
sidebar_custom_props:
  area: "Encryption and privacy"
description: Why the apps serve their own fonts and assets, and why map tiles remain the one request to a third party.
---

# ADR-0035: Apps self-host their assets; map tiles are the one third-party request

- **Status:** Accepted
- **Date:** 2026-08-25
- **Deciders:** Project maintainers

## Context

Encrypting health data on the server protects it at rest. It does nothing about what the
browser tells other companies while the person reads it. Every request a page makes to a
third party carries the person's IP address and the fact that they opened that page at that
moment. When the page is a medical record, that request is itself sensitive.

Until August 2026 the patient web app loaded its typefaces from Google Fonts. So each time
someone opened a page of their record, Google's servers saw a browser at their address
request the app's fonts. The operator console did the same for its own font.

A change on 2026-08-25 vendored the fonts into the repository, tightened the
Content Security Policy so a re-added link would fail, and added a regression test. The
same change corrected in-app help text that had said no map-tile provider learns a person's
routes, which was not true.

## Options considered

### Keep the font CDN

No files to maintain and good caching. A third party sees every page view.

### Use system fonts only

No font files at all. It gives up the design's typefaces, and coverage of non-Latin names
varies by platform.

### Vendor the font files and serve them from the app's own origin

The files are committed, served next to the app, and split by Unicode range so a browser
downloads only the subsets a page uses.

## Decision

We serve the apps' assets from their own origin and make no third-party requests in normal
use, with one recorded exception.

- **Fonts are self-hosted.** The web app's Hanken Grotesk and Newsreader are committed as
  variable woff2 files in `web/public/fonts/`, declared in `web/src/fonts.css` with the same
  per-subset `unicode-range` split the CDN used. The app renders names people type, so the
  Latin-extended and Vietnamese subsets are included as well as Latin, plus
  Cyrillic-extended for Hanken Grotesk. The
  console's Inter is self-hosted the same way, and Android bundles its fonts as resources.
- **The policy enforces it.** The patient app's Content Security Policy allows fonts and
  styles only from its own origin (`font-src 'self'`), so a re-added CDN link fails in the
  browser instead of working quietly.
- **A test guards it.** `tests/test_font_self_hosting.py` fails if any web surface names a
  Google font origin, if any `@font-face` points to a file that isn't committed, or if the
  CSP stops pinning fonts and styles to the app's origin.
- **On-device models follow the same rule.** The web app's in-browser speech model loads
  its weights from the installation's own origin, never from a model hub
  ([ADR-0018](/adr/0018-ai-runs-inside-the-deployment)).
- **The exception is map tiles.** Workout routes are drawn on a basemap: the web app loads
  tiles from `tile.openstreetmap.org`, Android uses osmdroid with OpenStreetMap tiles, and iOS
  uses Apple's MapKit. A tile request reveals the area being viewed. The help text says so,
  and the CSP's image sources name only that tile host as an outside origin.

The offline archive viewer goes further: it makes no network requests at all, and falls back
to system fonts ([ADR-0033](/adr/0033-offline-viewer-in-every-archive)).

## Consequences

- Opening a record in the web app no longer tells a font provider about it.
- Font updates are a manual vendoring step, and the files add to the repository. Each
  family is a variable font, so one file per subset covers every weight and the cost is
  small.
- The `@font-face` rules live in `web/src/fonts.css`, not `web/src/index.css`, because the
  offline viewer imports `index.css` and absolute font paths can't resolve from `file://`. A
  test keeps them apart.
- Map tiles remain a third-party request. Removing it needs a self-hosted tile server or a
  map-free route view; until then it is disclosed, not hidden.
- Any new third-party asset (an icon CDN, an analytics script, an embedded widget) would
  break this decision and the CSP would block it. Adding one needs a new decision.
- **Revisit if** a practical self-hosted tile source becomes available, so the exception can
  be removed.

## Where it lives

- [web/src/fonts.css](gh:web/src/fonts.css) and [web/public/fonts/](gh:web/public/fonts/):
  the web fonts
- [admin/public/fonts/](gh:admin/public/fonts/): the console's fonts
- [android/app/src/main/res/font/](gh:android/app/src/main/res/font/): Android's bundled fonts
- [tests/test_font_self_hosting.py](gh:tests/test_font_self_hosting.py): the regression guard
- [web/src/components/RouteMap.tsx](gh:web/src/components/RouteMap.tsx): the tile request
- [web/src/workers/whisper.worker.ts](gh:web/src/workers/whisper.worker.ts): same-origin
  model weights
- [Browser and HTTP hardening](../explanation/security/web-hardening.md) and
  [ADR-0048](/adr/0048-enforced-content-security-policy)
