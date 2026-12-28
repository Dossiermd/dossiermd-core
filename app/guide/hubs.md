# Architecture: hubs (DIY condition dashboards)

**`Hub`** (`app/models/hub.py`): Tier-0 `family_id`/`member_id`/
`record_id` (the linked condition — an id only, SET NULL)/`position`/`hidden`/`customized`/
`version`/`inherited_private` (read-only, permanently ORed with source privacy); everything that could name a condition, metric, medication or analyte (title,
`template_key`, every tile) is ONE Tier-1 `payload_ciphertext` (AAD `hub:<id>`,
`ENCRYPTED_MODELS`, `BACKUP_TABLES` minus `created_by_user_id`, `ARCHIVE_TABLES` →
`data/hubs.json`; the move-out purge sweeps it mechanically). Contract: `app/schemas/hubs.py`
(flat tiles, one optional field per data shape), router `app/api/hubs.py`,
services `app/services/hubs/`.

- **Templates are server-side** (`templates.py`): the 14 former client hubs + the matcher
  (ICD-10 prefix, then title substring, ongoing conditions only) run over records decrypted IN
  the request — nothing is queried by concept. A matched (record, template) pair with no row
  is a **virtual hub** `r:<record>:<n>`, expanded on read by `default_tiles` (fixture-pinned
  to the old fixed page). A row with the same record + template shadows it: `PUT` on a virtual
  id creates the row and returns its UUID, `GET` of the virtual id then returns the row,
  deleting the row reverts, `DELETE` of an uncustomised virtual hub is `409 hub_is_virtual`;
  a bare record id (legacy favourite) opens its virtual hub. `HubSummaryOut.template_key` and
  `HubTemplateOut.title` (= the seed title) are authorised reads, never URL parts.
  `HubSummaryOut.template_restorable` is true only when deleting a row really brings its
  virtual hub back (an ongoing condition that still matches the template, with no competing
  shadow row); the twin action rule
  (web `HubLifecycleActions` ↔ Android/iOS `hubActions`) offers Revert only then, else Delete. A
  fork drops `template_key`, so a copy never shadows the template. Share links follow the hub:
  customising/hiding a virtual hub re-points `ProfileShareLink.hub_ref` to the row, and a revert
  points it back. Every sole-shadow write re-points virtual/record aliases, minting stores the
  resolved `view.id` as `hub_ref`, and Revert sends `DELETE ?revert=true` (409
  `hub_not_restorable` keeps the row and refreshes client actions). Virtual positions start after
  the highest row position, so no two hubs share one.
- **Writes**: `hub_builder` flag (fail-closed everywhere; `KNOWN_FLAGS` False + a seeded row)
  gates create/PUT; hub create uses the house `Idempotency-Key` policy; PUT is optimistic (`version`; 409 body `HubVersionConflict{code,
  current}`); `validate.tile_ref_errors` checks every id/key in every tile against the path
  member/family on write (422) AND on resolve (`unavailable/reference_missing`).
- **`POST …/hub-data` is a read** (viewer + demo allowed — reasoned entries in the route
  walker, the demo sweep and `app/deps.py`). `resolve.py` opens the boundary ONCE, isolates
  each tile inside its own SAVEPOINT, charges `Settings.hub_decrypt_budget` (200 000 rows)
  BEFORE decrypting
  (`too_much_data`, never truncation), and logs kind + exception class only. Rich kinds answer
  `client` in-app; `adapters.py` fills them only in `egress`/`archive` mode. `egress: true`
  (web print) runs the same egress planner as a share link.
- **Honesty rules**: grain routing is the Python member of the `rollup` twin (`grain.py`,
  constants pinned to `rollup.ts`); `in_range_pct` is reading-level, refuses > 90 days and is
  `unavailable/no_reference_band` without a band; stat/compare deltas are withheld below 5 per
  side; correlation needs 14 paired days, states its `day_basis` (local from hour buckets only
  in whole-hour zones, else UTC), Fisher-z CI, "An association, not a cause."; lab values
  convert through `app/services/lab_units.py` (the Python member of the labs conversion twin)
  and unconvertible points are excluded AND counted; a `lab_trend` carries a dated `series`
  plus `lab_results`. Overlay/compare list a series they had to leave out in `omitted`
  in-app — never in egress. `list_daily_rollups`/`summarise_series`/`latest_per_series` are
  NOT called — they open their own boundary; loaders and `list_supplements` reuse the
  request's cipher, including derived regimen fields.
- **Egress** (`egress.py`, the ONE decision): journal tiles/series and every
  `exclude_from_processing` item dropped; a hub on a private condition is unshareable (409
  `hub_private_condition`). The share preview (the OWNER's list, with `tile_title`), the share
  payload and print all come from `share_plan` (property-tested). Only the authorised
  preview opts into decrypting drop names; egress never decrypts private supplement names.
  Egress also strips every SOURCE-record free text (dose/episode/assessment/supplement notes and
  prose, event notes + locations, document tags, episode free-text fields) — the archive keeps
  it, and a hub's own Note tile is shared as written. The screening tile carries only events
  whose `screening_key` is one of its keys (`hubs/screening.py`, the Python twin of
  `web/src/lib/screening.ts`), with the catalog's title in egress; nutrient keys use `NUTRIENTS` and episode
  fields are omitted because no server registry defines their keys; assessment answer keys use
  the questionnaire catalog and sleep-stage labels use the documented `SleepStage` vocabulary. The
  trigger tile always analyses the app's 180 days; print renders `HubSharePreviewOut.tiles`.
  The documents tile in egress omits malware-blocked tombstones (`scan_status=blocked`), as the
  physician report does; it is metadata only, so a pending file keeps its row.
  A share is the existing
  report link with `hub_ref`, and it is HUB-ONLY: `sections`/`condition_ids` are ignored, the
  report carries its header + `hub`, resolved LIVE at access (`share.py`) in the link
  creator's timezone; the hub block carries no list of what was dropped.
- **Archive**: `data/hubs.json` (rows; import remaps ids, unresolvable supplement ids become
  placeholders that resolve `reference_missing`) + the derived viewer dataset `hub_data`
  (every visible hub × 30D/90D/1Y/All in the exporter's timezone, ≤ 500 points/series,
  journals per `readable_journal_member_ids`, private items kept).
- **Display units** (`display.py`): tiles compute canonically, then stat/series/compare/
  correlation payloads are expressed once in `measurement_display_unit` (the Python twin of
  `measurementDisplayUnit`, fixture `measurement_display_unit_v1.json`) for the in-app reader
  (`ResolveContext.display`) and, in the archive, the exporter — the unit the Measurements page
  shows. Egress (share, print) stays canonical, like the report. `SeriesSummaryOut` payloads
  (`glucose_summary`) stay canonical; clients project them (`HubTileView` `glucoseUnit`).
- Realtime resource `hubs`. Audit `hub_create/update/delete/hide/share_preview`.
- **Deliberate v1 limitations** (product decisions, not owed work):
  - No scheduled hub reports (`ReportSchedule` does not cover hubs).
  - No frozen snapshot share links: a hub link resolves live at access.
  - One layout per person; no per-login personal copies of a person's hub.
  - Tiles are ordered and sized only; no free-form x/y grid.
  - Print is web-only; Android and iOS mint and share the link instead.
  - Composite scores (readiness, holistic sleep quality) are not selectable series.
  - No offline (queued) layout edits on mobile.
