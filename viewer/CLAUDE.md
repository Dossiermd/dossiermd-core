# viewer/ — the offline archive viewer (CLAUDE.md)

## What this is

The **fifth surface**: a tiny React app that ships **inside every portable archive**
(`app/export/portable.py`). Unzip the archive, double-click `index.html`, and the whole
record opens — charts, history, documents, the family tree — with no server, no network, no
account and no install, now or in twenty years. It is the "your record outlives us" promise
made executable.

It is **read-only by construction**: no writes, no auth, no API client. So the root
CLAUDE.md's write-path/auth parity rules don't apply here — but its **read** parity rule
does, and it is binding: *every new patient-facing domain must ride the archive AND be
rendered (or excluded with a written reason) by this viewer, in the same unit of work.*

The viewer is not a re-implementation of the SPA. It bundles **web's own pure modules by
source** (alias `@` → `../web/src`) and `@dossiermd/shared`, so a chart, a formatter or a
label map has exactly one definition and the archive can't quietly disagree with the app.

## Stack & aliases

Vite (rolldown) + React 19 + React Router + Tailwind + Radix, dev port **7404**. Never
served in production — built once, committed, copied into archives.

| alias | resolves to | why |
|---|---|---|
| `~` | `viewer/src` | the viewer's own code |
| `@` | `../web/src` | web's **pure** modules, consumed as SOURCE |
| `@/components/MemberAvatar` | `src/compat/MemberAvatar.tsx` | offline stub — must precede the `@` catch-all |
| `@dossiermd/shared` | `../shared/src` | the shared primitives, as SOURCE (dist for tsc) |

Because web/ and shared/ live outside this package and carry their own `node_modules`, a
**single instance** of React / React-DOM / React-Router / lucide / Radix has to be pinned in
**three** places — `vite.config.ts` `dedupe`, `vitest.config.ts` `alias`, `tsconfig.json`
`paths`. They are not redundant (build, test runner and type-checker each resolve
differently); don't "tidy" one away.

`build/plugins.ts` `forbidModules()` is a **firewall, not a convention**: the build fails at
the offending module if the graph ever reaches `web/src/lib/api.ts`, `web/src/lib/prefs`,
`web/src/providers/`, `@tanstack/*`, `sonner`, `leaflet`, `@cornerstonejs/*`, `mammoth`,
`@zxing/*`, `qrcode`, `@simplewebauthn/*`, `react-markdown` or `dompurify` — or if anything
uses a dynamic `import()`. `import type` is fine (types never reach the graph). If you need
one of those behaviours, write a pure helper or a stub in `src/compat/`.
`sizeBudget()` caps `app.js` / `app.css` because every byte is copied into every archive
a user ever exports.

## `file://` constraints (why this app looks unusual)

An unzipped archive is opened straight off disk, at an opaque origin:

- **No ESM.** `<script type="module">` is blocked, so the bundle is one **classic IIFE
  script** + one classic stylesheet (`classicScriptPlugin`, `format: "iife"`). A dynamic
  import would emit a chunk the zip doesn't carry — hence the firewall.
- **No `fetch` of a sibling file.** Data can't be loaded; it must be *delivered*. Every
  dataset is a classic script pushing onto `window.__DMD_DELIVER__` (see Data contract).
- **No external URLs.** No CDN, no fonts, no map tiles, no analytics. `index.html` is
  asserted free of `type="module"`, `crossorigin`, `http://` and `https://` at build time
  and again in `tests/test_viewer_assets.py`.
- **No reliable `localStorage`.** Chrome may refuse it outright, Firefox partitions it per
  file, a private window can throw. Use `~/compat/safeStorage`, never bare `localStorage`.
- **Hash routing, always** (`createHashRouter`). `/measurements` would be a missing file on
  someone's disk; every address is `index.html#/…`, which also survives being bookmarked.

## The committed-dist workflow (read this before you edit anything)

`app/export/viewer_assets/` is a **build artifact that is committed**, so pip/CLI/pytest
never need Node. That only stays trustworthy if the dist and its sources move together:

1. Edit the source — `viewer/`, **or `web/src/lib/*`, or `shared/src`**. The last two count:
   they are bundled by source, so editing them changes these bytes.
2. `npm run build:viewer` (from the repo root — it builds `shared` first).
   The same command builds `viewer/unlock/` into `shared/dossiermd-unlock.html`, the one-file page
   the web, Android and iOS apps hand out to open a passphrase-protected archive. It is committed
   and diffed the same way. Its reader is a twin of `app/export/archive_crypto.py`; both suites
   read `tests/fixtures/archive_unlock_v1.json`.
3. **Commit `app/export/viewer_assets/` (all five files, `viewer-manifest.json` and
   `THIRD-PARTY-LICENSES.txt` included)
   with the source change, in the same commit.** CI's `viewer` job rebuilds and diffs it.
4. On a merge conflict in the dist: **rebuild, never hand-merge.** `app.js` is ~750 KB of
   minified bundle over 53 lines (the longest ~339 KB) — there is nothing meaningful to
   reconcile by hand, and a textual merge produces a plausible-looking corrupt bundle.

**The build must be byte-deterministic** — no content hashes, no sourcemaps, no timestamps;
`viewer-manifest.json` is emitted with sorted keys. Build twice, diff, get nothing. Node
**24** (what CI uses); a different major can move the bundle. Any change that makes the
output non-reproducible breaks Gate B and must be reverted rather than worked around.

**A locally-downloaded archive serves the dist baked into the api IMAGE** (the `api`
service has no bind mount for it). After rebuilding the viewer, run
`docker compose up -d --build api worker` or you will keep exporting the old bundle.

## Adding a section when adding a product feature

A new patient feature is not done when the SPA renders it. Checklist:

1. **Register the page** — an entry in `src/registry.tsx` (`id`, `path`, `label`, the `flag`
   web's nav uses, the `datasets` it reads) and the matching keys in `src/coverage.ts`
   (`datasets`, `features`). The two are hand-synced on purpose; `src/registry.test.ts`
   fails the moment they disagree.
   When the page has no rows, render `SectionEmpty` with the status of every dataset it judged
   that from, never a bare "No … in this archive": a file that failed to load is not an empty
   record. `src/sections/failedLoads.test.tsx` drives every registered section through this.
2. **A new backend flag key must be classified**, or Gate A fails: it belongs in
   `coverage.ts` `features` (the viewer has the page), in `features_na` / `NAV_NA` with the
   sentence the reader is shown, or — if it gates an affordance *inside* a page or a
   live-only action — in `FLAGS_WITH_NO_VIEWER_SURFACE` in `tests/test_viewer_assets.py`
   with a real reason. Same for a new archive dataset: a section, or a
   `datasets_excluded` reason.
3. **Rebuild**: `npm run build:viewer`, and commit the dist.
4. **Run the three gates**:
   ```bash
   cd viewer && npm test                              # registry ↔ coverage, sections, shell
   pytest tests/test_viewer_assets.py tests/test_viewer_emit.py   # Gate A + the emitter's half
   cd web && npx vitest run src/lib/viewerCoverage.test.ts        # Gate C
   ```
   (Gate B is the `viewer-gate.yml` workflow's step *"Committed viewer dist is fresh
   (rebuild-and-diff)"* — locally, step 3 plus a clean `git status` is the same check.)
5. **Update the clients' archive copy** if the contents story changed —
   `web/src/components/ArchiveContents.tsx`, `shared/src/help/content/backup-export.tsx`
   and its Android/iOS mirrors, `devdocs/docs/reference/file-formats.md`.
6. **If you genuinely can't render it**: a `datasets_excluded` reason (the reader is shown
   that sentence — write it for them, not for us) **and** an issue for the gap.

## Data contract

`src/data/contract.ts` **mirrors `app/export/viewer.py`** — that module is the authoritative
implementation; this one describes the shape. Change one side, change the other in the same
unit of work. It stays **dependency-free** (not even a type-only import): `vite.config.ts`
imports it at build time via `build/plugins.ts`, and any import here lands in the config
graph. `src/coverage.ts` has the same constraint.

Delivery, because `file://` forbids fetching:

```
index.html primes  window.__DMD_DELIVER__ = window.__DMD_DELIVER__ || [];
each data file is  window.__DMD_DELIVER__.push(["<key>", <part>, <payload>]);
```

`viewer/data/boot.js` (key `"boot"`) carries the manifest, the `viewer_context` snapshot,
the dataset index and the DICOM previews; `viewer/data/<key>-NNN.js` carry `{"rows": […]}`
and concatenate in part order. Boot is written **last** by the exporter, so a truncated
archive reports itself broken instead of half-rendering.

**`BOOT_PROTOCOL` bump rules.** Bump it **only for a breaking change** to the boot payload
or shard shape — adding an optional key is not one. It must be bumped on **both** sides in
the same unit of work (`src/data/contract.ts` and `app/export/viewer.py`); the number is
stamped into `viewer-manifest.json` at build time, the exporter refuses to emit against a
bundle that disagrees, and the viewer refuses to render an archive it doesn't understand.
`tests/test_viewer_assets.py::test_viewer_manifest_shape` asserts the two match.

## Testing

- `npm test` — vitest/jsdom. `src/App.test.tsx` smoke-mounts **every** section (landmark
  heading + axe) and `src/sections/*.test.tsx` test each one's real content;
  `src/registry.test.ts` is the registry ↔ coverage drift guard; `src/data/*.test.ts` cover
  the loader (multi-part shards, spans, windowed loads), store, report, search, series and
  the `tree.ts` port (blended-family fixtures); `src/shell/*.test.*` cover
  flags/nav/banner/theme/search; `scripts/` carries the Node-side fixture-pipeline test.
- `npm run e2e` — Playwright over `file://` against an archive
  `scripts/assemble-fixture-archive.mjs` assembles, proving what jsdom cannot: the shard
  scripts actually executing, relative assets resolving, the flag gate at a real address,
  print emulation, Ctrl-K search, the protocol-mismatch message. `npm run e2e:run` is the
  second half alone (CI runs it that way so the ~40 s build isn't paid twice after the
  freshness diff).
- **Fixtures must match the real emitter's shapes.** `viewer/fixtures/` stands in for a real
  archive; if it drifts, every test above passes against a fiction. `src/test/fixtures.ts` +
  `fixtures.test.ts` hold the invariants a type can't (unique ids, resolvable `member_id`s,
  files under their person's folder, `measurements_daily` an exact roll-up of
  `measurements`) plus a row of **`@ts-expect-error` tripwires**: each reads a field the
  archive does NOT carry (`has_photo`, `user_id`, `favorite`, `tags`, `extracted_count`,
  `linked_record_ids`, `size_bytes`, `taken_today`, `doses_today`, `course_complete`,
  workout `position`). openapi-typescript marks a *defaulted* schema field as required, but
  the archive is not the server — so if one of those reads stops being a type error, a row
  type has re-grown a server-derived field and a section is about to render `undefined`.
  Don't delete the tripwire; fix `src/data/datasets.ts`.
- `e2e/` and `scripts/` sit outside `tsconfig.json`'s `include` (like `build/` and
  `vite.config.ts`) — transpiled, not type-checked.

Deferred items and the things this viewer deliberately cannot show are tracked as issues.


### File safety

File links go through `data/fileTargets.ts`. Missing/unknown scan approval has no target. Version-1 attestation, MIME, suffix and preview kind must agree before embedding; old passive paths are download-only and old active/contradictory paths require import/re-export. PDFs remain in a scriptless sandbox with explicit fallback. DICOM uses only exporter PNGs; no sibling fetch, path rewrite, dynamic parser or network is permitted. Rebuild the committed dist through the owner gate when shared inputs change.
