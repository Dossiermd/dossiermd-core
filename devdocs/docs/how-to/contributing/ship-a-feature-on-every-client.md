---
title: "Ship a feature on every client"
sidebar_label: "Ship a feature"
sidebar_position: 5
description: "A checklist for a user-facing feature: backend, web, Android, iOS, the archive and offline viewer, flags, security, accessibility and records of any gap."
---

# Ship a feature on every client

Use this checklist for any patient-facing feature, from a new field on a form to a new domain.
DossierMD ships one backend and three patient apps (web, Android, iOS), plus an offline viewer
inside every archive. A feature is done when it works on all of them, survives backup and export,
and keeps the security rules. If one part cannot be done in this pull request, record the gap
(see the last section) instead of leaving it out silently.

The reasons for these rules are in [Design principles](../../explanation/design/design-principles.md)
and [Cross-platform parity and shared logic](../../explanation/design/cross-platform-parity.md).

:::note[Scope]
The parity rule covers patient features. Operator features belong only in the operator console
(`admin/`) and never in the patient apps. The marketing site has no parity rule.
:::

## Before you start

- [ ] Read the feature's guide in `app/guide/` (index in `app/CLAUDE.md`). Each guide names the
      models, endpoints and client components for its domain, on every client.
- [ ] Read [the design principles](../../explanation/design/design-principles.md). The feature must work for a
      non-technical person through the plain UI, and must not fork logic per kind of user.
- [ ] Decide whether the feature launches switched off. If it should, plan a feature flag (below).
- [ ] If the decision is expensive to reverse, write an ADR (see
      [Architecture decision records](/adr)).

## Backend

- [ ] Classify every new stored field by tier: Tier 0 (operational, stored plain), Tier 1
      (medical, encrypted with the family's key), Tier 2 (private, encrypted and never processed).
      See [app/security/tiers.py](gh:app/security/tiers.py) and
      [Data tiers](../../explanation/security/data-tiers.md).
- [ ] Read and write encrypted fields only through
      [`open_family_cipher`](gh:app/security/boundary.py#open_family_cipher). Never unwrap a family key directly.
- [ ] Scope every member-level query by the `family_id` in the path, never by a caller-supplied
      member or resource id alone.
- [ ] If the feature adds a new way for data to leave the server (export, share, report, an AI
      or agent path), filter out records marked `exclude_from_processing`. The existing paths in
      [report_share.py](gh:app/services/report_share.py),
      [hereditary.py](gh:app/services/hereditary.py) and
      [rag/indexer.py](gh:app/rag/indexer.py) show the pattern. The
      [data tier reference](../../reference/data-tiers.md) lists every path.
- [ ] Add an Alembic migration for every new table, column or enum value. See
      [Write a database migration](write-a-migration.md).
- [ ] Add tests, including a regression test for each bug you fix on the way.
- [ ] Regenerate the API contract and the client types. See
      [Change an API endpoint or model](change-the-api.md).

## Feature flag (if the feature launches switched off)

- [ ] Add the key to `KNOWN_FLAGS` in [app/services/feature_flags.py](gh:app/services/feature_flags.py)
      with a default of `False`.
- [ ] Optionally, add a migration that inserts the `feature_flags` row with
      `default_enabled = false`. Without a row, the server resolves the flag from its `KNOWN_FLAGS` default, and the
      clients treat a key missing from the resolved map as off.
- [ ] Gate the backend endpoints with `require_flag("key")` from [app/deps.py](gh:app/deps.py).
- [ ] Gate the navigation and routes on each client: web
      [featureFlags.tsx](gh:web/src/lib/featureFlags.tsx) (`useFeatureFlags`, `RequireFlag`),
      Android and iOS through `flag(key)` in each app's `DossierMDRepository`.
- [ ] Classify the new flag key for the offline viewer (see the viewer section below).

See [ADR-0015](/adr/0015-operator-feature-flags) and [ADR-0034](/adr/0034-new-features-ship-switched-off).

## Web, Android and iOS

- [ ] Build the feature on all three apps in the same pull request. Keep names aligned: iOS uses
      the Kotlin names one for one ([ios/PORTING.md](gh:ios/PORTING.md)).
- [ ] Add the page to the navigation on every client: web `NAV_GROUPS` in
      [web/src/lib/nav.ts](gh:web/src/lib/nav.ts), Android `navGroups` in
      [ui/AppRoot.kt](gh:android/app/src/main/java/com/dossiermd/ui/AppRoot.kt), and the iOS
      [App/Navigation.swift](gh:ios/DossierMD/App/Navigation.swift). If people can hide the page,
      add it to `HIDEABLE_FEATURES` on all three clients with the same key.
- [ ] Use the canonical component for each concept (measurement row, event dialog, avatar,
      status badge and so on). If a component almost fits, extend it. Never copy it per screen.
- [ ] Put shared calculations, formatters and label maps in one helper per client, and treat
      them as a twin. See [Change shared client logic](change-shared-client-logic.md).
- [ ] Hide or disable write controls for the read-only viewer role: web `WriteGate`
      ([components/WriteGate.tsx](gh:web/src/components/WriteGate.tsx)) and the role checks on
      Android and iOS. The server refuses the write either way; the UI must not offer it.
- [ ] Show dates and times in the account's timezone and date and time format. On web, use the
      shared formatters in `web/src/lib/utils.ts` and the `Input` component for `type="date"` and
      `type="time"` ([components/ui/input.tsx](gh:web/src/components/ui/input.tsx)). On Android
      and iOS, use `DateField` and `TimeField` from `Pickers`. Never use a bare native date or
      time input.
- [ ] Use the shared decimal input on each client for decimal numbers. `npm run lint:decimal`
      in `web/` checks the web side.
- [ ] Add a help article, or update one, on all three clients. Help copy is a twin:
      `shared/src/help/content/`, Android `ui/help/HelpContent.kt`, iOS `Help/HelpContent*.swift`.

## Accessibility

- [ ] Every icon-only control has an accessible name: `aria-label` on web,
      `contentDescription` on Android, an accessibility label on iOS.
- [ ] Every image and avatar has alternative text.
- [ ] Every dialog has a title (`DialogTitle` on web).
- [ ] Every data chart has a text alternative: `role="img"` with an `aria-label` on web SVG
      charts, `Modifier.semantics { contentDescription = … }` on Android `Canvas` charts.
      Purely decorative charts are hidden from assistive technology instead.
- [ ] Every chart titles both axes. The shared `MeasurementChart` defaults the Y axis to the
      series unit and the X axis to "Date"; pass a fuller Y label where you know the metric.
- [ ] High-contrast mode and reduced motion still work.

## Backup, export and the offline viewer

- [ ] Every new family-scoped table goes into the encrypted backup (`BACKUP_TABLES` in
      [app/backup/archive.py](gh:app/backup/archive.py)) or into `BACKUP_EXCLUDED_TABLES` with a
      reason.
- [ ] Every new family-scoped table goes into the portable archive (`ARCHIVE_TABLES` in
      [app/export/portable.py](gh:app/export/portable.py#build_portable_archive), which maps each table to its
      `_DATA_KEYS` file) or into `ARCHIVE_EXCLUDED_TABLES` with a reason.
- [ ] The drift tests pass. They walk every model with a `family_id` column and fail on a table
      that is in neither list:

  ```bash
  pytest tests/test_scaling_backup.py tests/test_viewer_emit.py tests/test_portable.py
  ```

- [ ] The offline viewer renders the new data: register the page in
      [viewer/src/registry.tsx](gh:viewer/src/registry.tsx) and add its datasets to
      [viewer/src/coverage.ts](gh:viewer/src/coverage.ts). The viewer's tests require every
      archive dataset to be rendered (`datasets_excluded` must stay empty), so a new dataset
      arrives with the page that shows it.
- [ ] A new flag key is classified for the viewer: a viewer feature, a "not applicable" entry
      with the sentence the reader sees, or `FLAGS_WITH_NO_VIEWER_SURFACE` in
      [tests/test_viewer_assets.py](gh:tests/test_viewer_assets.py) with a real reason.
- [ ] Rebuild the viewer and commit its dist. See
      [Rebuild the offline viewer](rebuild-the-offline-viewer.md).

The viewer has no writes, no network and no accounts, so only read paths need parity there.

## Tests and docs

- [ ] Run the suites for every area you touched ([Run the tests](run-the-tests.md)), including
      the web tests, which do not run in the pull-request gates.
- [ ] If the feature changes something a page on this site describes (a setting, a CLI flag, a
      data path, a security property), update the page. See [Write documentation](write-docs.md).

## Record any gap

If you cannot finish one part (for example, iOS has no counterpart yet), file an issue
that follows the feature request issue template. Say what is missing and on which
platform. Link the issue from the pull request. A gap that is written down gets fixed; a silent one becomes a bug
report.
