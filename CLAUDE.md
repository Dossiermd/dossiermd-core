# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 0. General notes

 - Always tag github actions, containers, etc with SHA tags to avoid supply chain attacks swapping out legit reviewed code with malicious code.
 - For every fix (where appropriate and feasible) implement a regression test to make sure it is truly fixed and does not reoccur
 - **Open pull requests as drafts** (`gh pr create --draft`) and keep them draft until the work is final. The pre-merge gates (backend, Android, viewer) skip draft PRs to save Actions minutes, so implementation, review rounds and fix-ups all happen in the draft, checked with the local gates. Mark the PR ready (`gh pr ready <n>`) only for the final merge checks and CI — that run must pass before merge. If more work is needed after that, convert it back (`gh pr ready <n> --undo`) and mark it ready again once done.
 
## 1. Think Before Coding

**Don't assume. Don't hide confusion. Surface tradeoffs.**

Before implementing:
- State your assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them - don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.

## 2. Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- If you write 200 lines and it could be 50, rewrite it.

Ask yourself: "Would a senior engineer say this is overcomplicated?" If yes, simplify.

## 3. Surgical Changes

**Touch only what you must. Clean up only your own mess.**

When editing existing code:
- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently.
- If you notice unrelated dead code, mention it - don't delete it.

When your changes create orphans:
- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

The test: Every changed line should trace directly to the user's request.

## 4. Goal-Driven Execution

**Define success criteria. Loop until verified.**

Transform tasks into verifiable goals:
- "Add validation" → "Write tests for invalid inputs, then make them pass"
- "Fix the bug" → "Write a test that reproduces it, then make it pass"
- "Refactor X" → "Ensure tests pass before and after"

For multi-step tasks, state a brief plan:
```
1. [Step] → verify: [check]
2. [Step] → verify: [check]
3. [Step] → verify: [check]
```

Strong success criteria let you loop independently. Weak criteria ("make it work") require constant clarification.


## What this is

Self-hostable, encryption-first medical & family-history tracker. **API-first**
(FastAPI) so one backend serves a future web SPA and native iOS/Android apps.
The same core also serves a hosted edition (ADR-0063). Read `SECURITY.md` before
changing anything under `app/security/`, `app/rag/`, `app/backup/`, or
`app/export/` — the encryption model is essential, not incidental.

**Read the design principles first** (`devdocs/docs/explanation/design/design-principles.md`). Two principles are binding on every
change: (1) **progressive disclosure of complexity** — the same product must
serve a non-technical patient, a self-hoster, and a homelab enthusiast; layer
surfaces (plain UI/API → `dossiermd` CLI → raw env) over one shared core, never
fork logic per persona, and never make a user invent crypto to get started;
(2) **backup and export are first-class** — every change must keep both working
end-to-end (ADR-0013, `devdocs/docs/adr/0013-backup-and-export-are-first-class.md`).

**Deferred work lives in GitHub issues, not in a file.** When you cut a corner, stub
something or find a gap you can't close in the same unit of work, **file an issue**
(the feature request template fits deferred work) and link it from the pull request. Prefer an issue over a buried `# TODO`. Older code comments that
mention a follow-ups ledger refer to the former file; its entries are now issues.

## Where the guidance lives

This root file holds only repo-wide binding rules; folder-scoped guidance lives in
per-folder CLAUDE.md files (auto-loaded when you work on files under them):

- **`app/CLAUDE.md`** — the backend conventions, the encryption flow, and an index of the
  subject guides in **`app/guide/`** (backup/export, units & tree, calendar, measurements, labs,
  documents, regimen, feature flags, …). **Read the subject's guide before feature work on ANY
  client** — each names the feature's models, endpoints and client components. The guides are not
  loaded for you.
- **`shared/TWINS.md`** — the rules of every shared-logic twin. Search it before you change
  client logic (see below); it is not loaded for you either.
- **`web/CLAUDE.md`** — patient web SPA (stack, pages, help center, DICOM viewers,
  canonical components).
- **`android/CLAUDE.md`** — Android app + Wear OS (widgets/complications, on-device
  CGM & screen-time sync).
- **`ios/CLAUDE.md`** — iOS port (PORTING.md conventions, WidgetKit widgets).
- **`admin/CLAUDE.md`** — operator console (separate app + separate auth realm).
- **`viewer/CLAUDE.md`** — the offline archive viewer (the mini app embedded in every
  portable archive; its BUILT dist is COMMITTED at `app/export/viewer_assets/` — read
  before touching `viewer/`, `web/src/lib/`, or `shared/src`, because all three are its
  build inputs).
- **`shared/CLAUDE.md`** — the `@dossiermd/shared` package (build it before
  web/admin).
- **`integrations/CLAUDE.md`** — platform plugins (Home Assistant) over the public
  `/api/v1`.

**The public technical docs** live in `devdocs/` (Docusaurus; `npm run dev:devdocs`, port
7406): Diátaxis tutorials, how-to guides, reference and explanation for self-hosters, security
reviewers and contributors, plus the **architecture decision records** in `devdocs/docs/adr/`.
Follow `devdocs/STYLE.md` (public-safety rules included: no audit IDs, no hosted-service
infrastructure). When a change alters behaviour a page describes (a setting, a CLI flag, an
egress path, a security property), update that page in the same unit of work, and run
`npm run check` in `devdocs/` (source links, prose and public-safety patterns). Write a new ADR,
following `devdocs/docs/adr/index.md`, for any decision that is expensive to reverse or that
deliberately departs from a rule here. Accepted ADRs are never edited in substance — supersede
them with a new one. The site's HTTP API reference is generated from the `/api/v1` schema in
`openapi.json` (ADR-0058): a new `/api/v1` operation needs its reviewed row in
`devdocs/api/pat-v1.reviewed.json` and a page title in `devdocs/scripts/build-api-spec.mjs`,
or the docs build stops.

**The C4 diagram** (`devdocs/docs/explanation/architecture/c4-model.mdx`) is built from
`devdocs/c4/model.mjs` plus what `devdocs/scripts/c4-model.mjs` reads from `docker-compose.yml`
and the source tree; the docs build and `npm run check:c4` (in `devdocs/`) fail when the two
disagree. Update `devdocs/c4/model.mjs` in the same unit of work when you add, remove or rename
a compose service, a top-level directory, or a package/module directly under `app/`, or change
which service talks to which. Never copy a derived fact (image, port, network, version) into the
model. The check cannot read prose: reread a part's one-line summary when you change what it does.

**Cross-platform parity is binding.** This product ships four surfaces over one
API: the FastAPI backend, the **web SPA** (`web/`), the **Android app**
(`android/`), and the **iOS app** (`ios/`, SwiftUI — see `ios/PORTING.md` for the
binding naming-parity conventions and App Store compliance notes; buildable via
XcodeGen on a Mac). Every user-facing feature must be
**replicated and kept in lockstep across web, Android and iOS** (and the backend
that powers them): when you add, change, or fix a feature on one client, make the
equivalent change on the others *in the same unit of work* — or, if you genuinely
can't, file an issue for the gap. Silently diverging
clients is the single biggest source of bugs and user confusion here. (The
**operator console** (`admin/`) is a further surface but is **operator-only** — site
administration is intentionally NOT a patient feature, so it lives only there, never
in the patient web/Android/iOS apps. The web↔Android↔iOS parity rule is about *patient*
features; admin parity is "the console stays in sync with the admin API." See
`app/CLAUDE.md` → "Architecture: admin console & feature flags".)

**The portable-archive viewer is a fifth surface — for READ paths only.** Every archive
embeds a self-contained offline viewer (`viewer/`, dist committed at
`app/export/viewer_assets/`) rendering the archive's data shards with the same pure
`web/src/lib` math and `@dossiermd/shared` UI as the live app. **Binding:** every new
patient-facing domain / feature / metric must, in the same unit of work, (1) ride the
archive (`ARCHIVE_TABLES` / `_DATA_KEYS` — the mapper-walk drift tests in
`tests/test_scaling_backup.py` + `tests/test_viewer_emit.py`) AND (2) be rendered, or
excluded with a written reason, by the viewer (the coverage gates:
`tests/test_viewer_assets.py`, `web/src/lib/viewerCoverage.test.ts`, and the
`viewer-gate.yml` workflow's "Committed viewer dist is fresh (rebuild-and-diff)" step —
a lane of `ci.yml`, whose "CI passed" job is the required check on main).
Can't do both? File
an issue for the gap. The viewer has no writes, no network and no accounts —
write-path/auth parity doesn't apply to it; `admin/` stays exempt entirely.
See `viewer/CLAUDE.md`.

**Components are canonical — one concept, one component, never duplicated.** Within
each client a UI concept (measurement row, event/reminder dialog, source tag,
add-person form, avatar, status badge, notification row, …) is **one shared
component/helper reused on every page**, never copy-pasted per screen. Duplicates
drift out of sync and breed bugs; if you find two copies, consolidate them. Shared
formatting/label logic lives in one place (`web/src/lib/`, or a Kotlin helper file).
This rule binds the React UI (design principles §4) **and** the Android
Compose UI equally.

**Cross-platform contract & shared client logic (binding).** We keep two native UIs
(React web + Compose Android + SwiftUI iOS) over one backend, so the *contract* and
*shared logic* must be kept in sync by tooling + discipline, not memory:

- **The API contract is `openapi.json` at the repo root** — the versioned source of truth
  both clients' DTOs derive from. Regenerate it after **any** change to a request/response
  model or endpoint: `docker compose exec -T api python scripts/export_openapi.py` (or pipe
  `app.main.app.openapi()` to it). Commit the diff — it's the reviewable record of an API change.
- **Web types are generated** into `web/src/lib/api.gen.ts` via `npm run gen:api`
  (openapi-typescript). Use `Schemas["FooOut"]` from `web/src/lib/schema.ts` for new DTOs
  instead of hand-writing shapes. Some `web/src/lib/types.ts` entries deliberately narrow the
  generated types (string-literal unions, optional ids for editor state) — those stay, but you
  MUST regenerate and reconcile them against the new `api.gen.ts` when the backend changes.
- **Android DTOs** are hand-written (Gson-tuned for the client): update `data/ApiModels.kt` to
  match the `openapi.json` diff, then run `python scripts/check_android_dtos.py`, which fails on
  a field or class the contract no longer has, and `python scripts/check_android_routes.py`, which
  fails on an `ApiService.kt` route it does not have.
- **After any backend model/endpoint change, the unit of work MUST include**: regenerate
  `openapi.json`, regenerate the web types (the operator console imports the same file) and
  reconcile the Android and iOS DTOs.
  This is what makes the three clients (patient web, patient Android, operator console) safe.
- **Shared client *logic* (math, formatters, label maps, parsers, fixed copy) is paired 1:1 across
  clients and changes together.** It can't be one literal file (TS vs Kotlin vs Swift), so each twin
  carries a cross-reference comment to its counterpart. **Before you change any of it on one client,
  search [`shared/TWINS.md`](shared/TWINS.md) for the file or function name.** That file is NOT
  loaded for you. The entry names every member (web, Android, iOS, server, offline viewer), the rule
  they share and the tests or fixture that pin it. Change every member in the same unit of work, and
  update the entry when you add, move or rename one.
  Further twins are declared inline in the guides in `app/guide/` — assume any
  shared client math / label map / registry has a twin on the other clients (grep for
  `↔`) before changing one side.
  Prefer pushing logic that *can* be server-side (Tier-0 / non-decrypted) into the backend so
  there's genuinely one definition; Tier-1-derived math (volume, e1RM, day totals, adherence)
  stays client-side by design (the server can't read decrypted data) — so those are the twins.

## Commands

The hash locks support Python 3.14 on Linux only (amd64/arm64). On macOS or Windows,
prefer Docker; native development falls back to `pip install -e ".[dev,s3]"` in a
virtual environment, without locked versions or hash verification. Do not install
these Linux locks on those platforms. The Python dependencies are a uv workspace: the
root `pyproject.toml` plus `kms/` and `ai/`, with one hash lock, `uv.lock` (the SAST
scanner has its own project and lock in `scripts/sast/`). `[tool.uv] exclude-newer`
records the artifact cutoff; ordinary generation/checks retain it, and only `--upgrade`
advances it to seven days before the current UTC time.

```bash
docker compose up --build              # full stack: api + worker + postgres + redis + web(SPA) + admin(console)
# Web SPA (patients) at http://localhost:7401; operator console at http://localhost:7402, both
# built and served by the edge container (Caddy) with the production browser policy.
# Live reload: docker compose stop edge && docker compose --profile dev up -d web admin
# (Vite dev servers on Node 24, the same ports, proxying /api to the api container).
# Frontend dev outside Docker:  cd web && npm install && npm run dev   (admin: cd admin && npm install && npm run dev)
# Frontend build/typecheck:     cd web && npm run build   (and: cd admin && npm run build)  (tsc --noEmit + vite build)

# The offline archive viewer (viewer/ — never served; its BUILT dist is COMMITTED at
# app/export/viewer_assets/ and copied into every portable archive). See viewer/CLAUDE.md.
npm run build:viewer   # rebuild app/export/viewer_assets/ after ANY viewer/, web/src/lib, or shared/src change; COMMIT the dist
npm run dev:viewer     # vite dev server (:7404) over viewer/fixtures sample data

# API contract codegen (run after ANY request/response model or endpoint change — see
# "Cross-platform contract & shared client logic"):
docker compose exec -T api python scripts/export_openapi.py   # → openapi.json (the contract)
cd web && npm run gen:api   # → web/src/lib/api.gen.ts (web and admin)
python scripts/check_android_dtos.py   # android data/ApiModels.kt against openapi.json
python scripts/check_android_routes.py # android data/ApiService.kt against openapi.json

# Python 3.14 on Linux (amd64/arm64), matching the images and backend CI. Needs uv at
# pyproject.toml's [tool.uv] required-version; it installs into .venv.
uv sync --locked --only-group build                 # build backends first (no build isolation)
uv sync --locked --extra dev --extra s3 --group build --no-build-isolation   # local dev install
# Preserves existing pins unless --upgrade is passed.
python scripts/lock_python.py                       # after changing dependency inputs
python scripts/lock_python.py --upgrade             # refresh pins and the 7-day cutoff
python scripts/lock_python.py --check               # CI's read-only freshness check
uvicorn app.main:app --no-proxy-headers --no-access-log --reload          # API only (needs DM_MASTER_KEY + Postgres + Redis)
arq app.worker.main.WorkerSettings     # background worker (RAG indexer + cron)

pytest                                 # all tests
pytest -n auto                         # all tests across every CPU core (pytest-xdist; what CI runs)
pytest tests/test_crypto.py            # crypto primitives only — runs with NO DB/Redis
pytest tests/test_crypto.py::test_envelope_round_trip   # single test
pytest --cov=app --cov-report=term-missing   # with coverage (config in [tool.coverage]; floor fail_under=55)
# test_auth_flow.py drives the live ASGI app over in-memory SQLite (conftest.py
# overrides get_session); no Postgres needed. PostgreSQL-only behaviour is tested in the `pg` lane.

ruff check . && ruff format .          # lint + format
npm ci --ignore-scripts && npm run lint:js   # Biome: JS/TS lint for every Node project (biome.json)
mypy app                               # type check (strict)

# Test coverage & quality gates (run in CI by ci.yml, the one pull_request workflow, which calls
# each lane and ends in the one required check "CI passed" — among them viewer-gate.yml,
# backend.yml and api-compat-gate.yml
# (scripts/check_openapi_compat.py: openapi.json must stay compatible for released clients, or
# the break is listed with a reason in openapi-compat-allowlist.json) — and the pre-commit hook
# stylelints staged CSS). Thresholds still to raise are tracked as issues.
#   Backend:  pytest --cov=app        (branch coverage; global fail_under=55 blocking; diff-cover
#                                       gives advisory patch-coverage on PRs)
#   Speed:    tests/test_read_cost.py    (queries, decryptions and lines of app/ code per main-page read;
#                                       web: web/scripts/check-first-load.mjs after a build, and Home's
#                                       request list in HomePage.test.tsx)
#   Web:      cd web && npm run test:coverage   (src/lib thresholds BLOCKING; ALSO runs the stories —
#                                       src/stories.test.tsx composeStories→play+axe in jsdom, so ui/
#                                       primitive coverage + a11y are enforced here, ~88% on ui/)
#             cd web && npm run test:pages        (page-story smoke + a11y in jsdom — full pages via
#                                       composeStories + .storybook/withApp mock providers; run as its
#                                       own high-memory step, NODE_OPTIONS=--max-old-space-size=4096)
#             cd web && npm run build-storybook  (compiles every *.stories.tsx; CI-blocking)
#             cd web && npm run storybook         (dev: interactive UI at :7405, axe a11y + play tests)
#   Android:  cd android && ./gradlew createDebugUnitTestCoverageReport   (JaCoCo; runs the unit tests
#                                       incl. TwinLogicTest.kt — parity checks for the web↔Android twins)
#   Viewer:   cd viewer && npm test        (registry↔coverage drift, toggle semantics, per-section renders)
#             cd viewer && npm run e2e     (Playwright over file:// against an assembled fixture archive;
#                                       `e2e` builds first, `e2e:run` is the second half CI runs alone)
#             CI's "viewer" job rebuilds and diffs app/export/viewer_assets/ — a stale committed dist fails CI
#   CSS:      cd web && npm run lint:css   (and: cd admin && npm run lint:css)  # broken-CSS, not layout
# Activate the git hooks (lefthook.yml) once per clone:  npm ci --ignore-scripts && npx lefthook install --reset-hooks-path

# Operator CLI (self-hoster layer of progressive disclosure)
python -m app.cli gen-key                              # new KMS master key
python -m app.cli rewrap-master --new-key <b64|hex|@file>  # rotate the KMS master key: re-wrap every
#   family DEK + every user TOTP secret under the new key (DEK/data untouched). Run with the OLD
#   DM_MASTER_KEY still set, then swap the env + restart AFTER it succeeds (the CLI prints this).
python -m app.cli rotate-dek --family <id>             # rotate ONE family's DEK: re-encrypt all Tier-1/2
#   fields under a fresh DEK (after a co-member leaves / suspected leak); mints a new recovery phrase +
#   voids the old; drops RAG chunks → run `reindex --family <id> --full` after.
python -m app.cli reindex --family <id> [--full]       # rebuild a family's RAG vector store (--full re-embeds
#   everything, e.g. after an embedding-model change; incremental otherwise)
python -m app.cli export  --family <id> --format fhir  # readable export (json|fhir)
python -m app.cli backup  --family <id> --out b.zip    # encrypted, restorable archive (v2 zip)
python -m app.cli restore --in b.zip --recovery-code 'ABCDE-...'
python -m app.cli archive --family <id> --out a.zip    # portable, browsable, re-importable
python -m app.cli import-archive --family <id> --in a.zip  # merge an archive into a unit
python -m app.cli grant-admin --email admin@example.com  # LEGACY patient is_superuser (--revoke to undo)
python -m app.cli assign-owner --family <id> [--user <id>]  # give a family with no owner one of its members as owner (lists them without --user)
python -m app.cli create-admin --email admin@example.com --role super_admin  # operator console account (admin_users realm)
python -m app.cli import-off  --file products.jsonl.gz # bulk-load Open Food Facts into the catalog
python -m app.cli import-usda --file fdc.json          # bulk-load USDA FoodData Central
python -m app.cli expire-invite-proofs [--batch 500]   # invite-proof cutover, ingress stopped: expire unproven invite proofs

# DB migrations (Alembic). After ANY model/schema change, generate a migration
# (autogenerate misses PG enum-value adds; high-churn enums are native_enum=False — see app/CLAUDE.md):
alembic revision --autogenerate -m "msg"   # diff models vs DB -> migrations/versions/
python -m app.cli migrate                   # apply the core, then each extension (prod / CI)
```

Two required secrets must be in `.env` (copy from `.env.example`):
`DM_MASTER_KEY` (32 bytes, base64/hex) and `DM_JWT_SECRET`. The app refuses to
start in `DM_ENVIRONMENT=production` with insecure defaults
(`Settings.validate_for_production`).

## Binding client conventions

(These bind every client change, on all clients, in the same unit of work.)

**Axis labels are mandatory on every chart (convention).** The shared `MeasurementChart`
(web ↔ Android) always renders a **titled Y axis** (`yLabel`, defaults to the series unit) and a
**titled X axis** (`xLabel`, defaults to "Date"), in addition to the value/date tick labels — pass
a fuller `yLabel` (e.g. "Glucose (mmol/L)") where the caller knows the metric name. Any *new* chart
(distribution, scatter, pattern bars, exercise progression, …) MUST label both axes too:
`MetricAnalyticsPanel`'s histogram/range-bar carry value + %-axis labels, and pattern bars label
each category. A chart with no axis labels is a bug — add them on both clients in the same unit
of work.

**Accessibility is binding (screen readers + low vision).** Keep these conventions on every change:
icon-only controls carry an `aria-label` (web) / `contentDescription` (Android); `<img>`/avatars have
`alt`; Radix dialogs always include a `DialogTitle`; **data charts expose a text alternative** — web
SVG charts set `role="img"` + `aria-label`, Android `Canvas` charts set `Modifier.semantics {
contentDescription = … }` (TalkBack can't see a Canvas otherwise), while purely-decorative viz
(sparklines, bars whose numbers are already shown as adjacent text) are `aria-hidden` / left
undescribed. Forms label inputs via the shared `Field`/`DateField`. The **high-contrast** mode
(Settings → Appearance) and `prefers-reduced-motion` rule must keep working. Don't ship a new icon
button, image, dialog, or chart without its accessible name.

**Dates & times render in the user's account timezone and format.**
`User.country`, nullable `date_style`/`time_style` and optional IANA `timezone` (on `/me` and
PATCH `/me`) are the confirmed authority. Web installs them atomically with
`setUserFormatPreferences` before publishing the user; Android and iOS apply the same `Me`
through their observable `DateFormatPrefs` before LoggedIn. Null styles mean Automatic;
Automatic resolves each field from the committed country policy, with device locale fallback
only when country is absent. Numeric dates use padded day/month, h12 has no leading zero,
and English labels never follow the device language. Instants use the account zone, otherwise
validated device/UTC; civil ISO dates and wall clocks never shift. Invalid supplied display
values say `Date unavailable` / `Time unavailable`. `setUserTimeZone` remains an arithmetic
adapter that preserves country/styles. Legacy device keys are read only for the explicit
Settings import. Mounted display components subscribe and formatting caches depend on context.
**Date/time format is
respected on INPUT too, app-wide:** the web `Input` component (`components/ui/input.tsx`) special-cases
`type="date"` AND `type="time"` — its `FormattedDateInput` overlays a read-only field showing the value
via `formatDate`/`formatClock` on top of a transparent native picker, so EVERY `<Input type="date">` and
`<Input type="time">` honours the format with no call-site change (native date/time
inputs otherwise render in the browser locale and can't be restyled). Android's shared `DateField`/
`TimeField` (`ui/Pickers.kt`) likewise display via `fmtDate`/`fmtTime` while storing ISO. Never use a bare
native date/time input that bypasses these.

## Encryption model (summary) & security invariants

Everything sensitive flows through a two-level key hierarchy: the KMS master key
wraps a per-family DEK, which AES-256-GCM-encrypts every Tier-1/2 field (`Tier` 0 =
operational / 1 = medical / 2 = private; Tier-2 + `exclude_from_processing` = no
agent may ever read it). `app/security/boundary.py open_family_cipher(...)` is the
ONLY sanctioned path to plaintext — audited, per-family, one unit of work; never
unwrap a DEK directly. GCM AAD binds ciphertext to its context (`family:<id>`,
`record:<id>`), so a blob moved between families/records fails decryption by design.
Full detail: `app/CLAUDE.md` → "Architecture: the encryption flow" (and `SECURITY.md`).

- **Security invariants (don't regress these):** (1) **Tier-2 holds on every egress** —
  any new export / share / report / agent path must filter
  `exclude_from_processing` (see `report_share.py`, `hereditary.py`, `rag/indexer.py`,
  `sharing.py`). (2) **Member-scoped resources check the path `family_id`** — never key a
  query on a caller-supplied `member_id`/resource id alone (IDOR). (3) **Capability tokens
  are stored hashed** (`share_link.hash_token`); return the raw token once at creation.
  Email-in address tokens retain a KMS-wrapped display copy as the documented narrow exception
  (`SECURITY.md` → "Email in (forwarded mail)").
  (4) **Public/unauthenticated responses** carry `cache-control: no-store`, serve only a
  safe inline type-safelist (else download), and never trust the uploaded MIME for active
  types. (5) **Server-side URL fetches** of user/operator input go through
  `net_guard.validate_public_url` with redirects disabled. (6) **Auth-state changes** bump
  `User.token_version`. (7) Never log secrets/PHI — `DM_SQL_ECHO` stays false in prod.
