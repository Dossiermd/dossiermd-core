---
title: "Run the tests"
sidebar_label: "Run the tests"
sidebar_position: 2
description: "Run the backend, web, viewer, Android and iOS test suites and the lint and type checks, the same way CI runs them."
---

# Run the tests

This guide gives the commands for every test suite and static check in the repository, in the form
CI runs them. Run the suites for each area your change touches before you mark a pull request
ready. Some suites run only after merge in CI (see [Tests and CI gates](../../reference/ci-gates.md)),
so your local run is the only check they get before review.

It assumes the tools from [Set up a development environment](set-up-a-dev-environment.md).

## What to run for a change

| You changed | Run at least |
| --- | --- |
| `app/`, `migrations/`, `tests/` | backend lint, types and `pytest -n auto` |
| `migrations/` | the above, plus the fresh-database check in [Write a database migration](write-a-migration.md) |
| A request or response model, or an endpoint | the above, plus the contract checks in [Change an API endpoint or model](change-the-api.md) |
| `web/` | web tests, coverage, page stories, Storybook build, stylelint, build |
| `web/src/lib/`, `shared/src/` or `viewer/` | the web or shared checks, plus the viewer tests and a viewer rebuild |
| `admin/` | console build and tests |
| `android/` | Android lint, unit tests, screenshot verification and debug build |
| `ios/` | the iOS build and tests on a Mac |

Any change to JavaScript or TypeScript, in any of the Node projects, also needs the Biome
lint. From the repository root:

```bash
npm ci --ignore-scripts     # once: the root repository tools
npm run lint:js             # Biome, configured in biome.json
```

A change to shared client logic touches several rows at once. See
[Change shared client logic](change-shared-client-logic.md).

## Backend

### Lint, format and types

```bash
ruff check .
ruff format --check .
mypy app
```

`ruff format .` rewrites files in place; `ruff check --fix .` fixes what it can. mypy runs in
strict mode with the pydantic plugin (`[tool.mypy]` in
[pyproject.toml](gh:pyproject.toml)). CI reports mypy as advisory, so a type error does not fail
the gate, but fix the errors your change introduces.

### Unit and API tests

```bash
pytest -n auto                    # the whole suite, on every CPU core (what CI does)
pytest tests/test_crypto.py       # one file
pytest tests/test_crypto.py::test_envelope_round_trip   # one test
```

By default the suite needs no PostgreSQL and no Redis. `tests/conftest.py` drives the real ASGI
app over SQLite, with foreign keys enforced. That covers most of the code.

Some tests carry markers (declared in `[tool.pytest.ini_options]` in
[pyproject.toml](gh:pyproject.toml)):

| Marker | What it marks | How it runs |
| --- | --- | --- |
| `pg` | behaviour SQLite cannot model, such as `pg_trgm` search and native enum values | skipped unless a PostgreSQL URL is set |
| `timing` | tests that assert a wall-clock or resource budget | CI runs them on their own, with low parallelism |
| `network` | lock checks against public package indexes | CI runs them in the lock-check step |
| `pg_race`, `foundation_redis`, `security_foundation`, `parser_runtime` | the strict security lane: real PostgreSQL interleavings, real Redis scripts, route-policy evidence, the isolated parser runtime | a dedicated pre-merge CI job with Docker and privileged setup |

To run the `timing` tests the way CI does, keep them apart from the parallel run:

```bash
pytest -n auto -m "not network and not timing"
pytest -n 4 -m "timing and not network"
```

### The PostgreSQL lane

The `pg` tests need a real PostgreSQL, migrated to head, and a Redis. Use the pgvector image: the baseline migration enables the `vector` extension, though nothing uses it any more.

1. Start a throwaway PostgreSQL and Redis on localhost. Use the images pinned in
   `docker-compose.yml`:

   ```bash
   docker run -d --rm --name dm-test-pg -p 127.0.0.1:5432:5432 \
     -e POSTGRES_USER=dossiermd -e POSTGRES_PASSWORD=dossiermd -e POSTGRES_DB=dossiermd \
     pgvector/pgvector:pg16-bookworm@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f
   docker run -d --rm --name dm-test-redis -p 127.0.0.1:6379:6379 \
     redis:7-alpine@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe
   ```

2. Apply the migrations. The settings come from `.env` in the current folder; the variable on the
   command line overrides the database URL:

   ```bash
   DM_DATABASE_URL=postgresql+asyncpg://dossiermd:dossiermd@127.0.0.1:5432/dossiermd \
     python -m app.cli migrate
   ```

3. Run the lane:

   ```bash
   DM_TEST_DATABASE_URL=postgresql+asyncpg://dossiermd:dossiermd@127.0.0.1:5432/dossiermd \
   DM_TEST_REDIS_URL=redis://127.0.0.1:6379/15 \
   DM_EMBEDDING_BACKEND=local-stub \
     pytest -q -rs -m pg -p no:cacheprovider
   ```

   The summary lists each skipped test with its reason. No `pg` test should skip for want of a
   database.

4. Remove the containers when you are done:

   ```bash
   docker stop dm-test-pg dm-test-redis
   ```

### Coverage

```bash
pytest -n auto --cov=app --cov-report=term-missing
```

Coverage measures branches. The whole-suite floor is `fail_under = 55` in `[tool.coverage.report]`,
and CI fails the backend gate below it. On a pull request CI also reports patch coverage for the
lines you changed (`diff-cover`, 80% target). That report is advisory, but reviewers read it.

### Python locks

If you changed a dependency input, check the locks the way CI does:

```bash
python scripts/lock_python.py --check
```

## Web app

Build `shared` first, then install the web app:

```bash
npm --prefix shared ci && npm --prefix shared run build
cd web
npm ci
```

Then, from `web/`:

```bash
npm test                    # unit and component tests (vitest)
npm run test:coverage       # the same, with coverage; also runs every component story
NODE_OPTIONS=--max-old-space-size=4096 npm run test:pages   # page stories: smoke + accessibility
npm run build-storybook     # every *.stories.tsx must compile
npm run lint:css            # stylelint
npm run lint:decimal        # decimal inputs go through the shared decimal control
npm run check:formatting    # dates and clocks go through the account formatters
npm run build               # type check, contrast check and production build
```

`test:coverage` holds `src/lib/**` to the floors in `web/vitest.config.ts`; dropping below them
fails the run. It also runs `src/stories.test.tsx`, which renders each component story, plays its
interaction test and runs axe against it, so a story with an accessibility violation fails.
`test:pages` does the same for whole pages with mocked providers; it needs the larger heap.

To run one file: `npx vitest run src/lib/sleep.test.ts`.

For interactive work, `npm run storybook` starts Storybook on port 7405 with the accessibility
panel.

## Operator console

```bash
npm --prefix shared ci && npm --prefix shared run build
npm --prefix web ci            # the console's tests use the web app's vitest
cd admin
npm ci
npm run lint:css
npm run build
../web/node_modules/.bin/vitest run --config vitest.config.ts
```

## Offline viewer

```bash
npm --prefix shared ci && npm --prefix shared run build
npm --prefix web ci            # the viewer type-checks web source
cd viewer
npm ci
npm run lint:css
npm test                       # registry and coverage drift, sections, the import firewall
npx playwright install chromium   # first time only
npm run e2e                    # rebuilds, assembles a sample archive, opens it from file://
```

`npm run e2e` rebuilds the viewer first, which rewrites the committed dist. Read
[Rebuild the offline viewer](rebuild-the-offline-viewer.md) before you commit. Two backend files
also check the viewer: `pytest tests/test_viewer_assets.py tests/test_viewer_emit.py`.

## Android

From `android/`:

```bash
./gradlew createDebugUnitTestCoverageReport     # unit tests with JaCoCo coverage
./gradlew :app:testDebugUnitTest --tests 'com.dossiermd.TwinLogicTest'   # one class
./gradlew verifyRoborazziDebug                  # screenshot tests against committed goldens
./gradlew lintDebug
./gradlew assembleDebug
```

The pre-merge gate runs the same tasks in parallel jobs, the unit tests split by test class
across six of them. One slice of that split runs locally too (shard 2 of 6 here):

```bash
./gradlew :app:verifyRoborazziDebug -Pdm.testShard=2/6
```

The unit tests run on the JVM with Robolectric; no emulator is needed. Screenshot goldens live in
`android/app/src/test/snapshots` (and the `:wear` module's equivalent). If you change a screen on
purpose, re-record and read every image in the diff before you commit it:

```bash
./gradlew :app:recordRoborazziDebug
```

A golden that moved without a change to that screen is a regression.

The gate also runs three stdlib Python checks you can run from the repository root:

```bash
python3 scripts/check_kotlin_sources.py   # package matches folder, no binary bytes, no logcat, unsafe default lambda or bare Gson in shipped code
python3 scripts/check_android_dtos.py     # hand-written DTOs still match the API contract
python3 scripts/check_android_routes.py   # every endpoint the app calls is in the API contract
```

## iOS

On a Mac, after `xcodegen generate` in `ios/`:

```bash
xcodebuild test -project DossierMD.xcodeproj -scheme DossierMD \
  -destination 'platform=iOS Simulator,name=iPhone 15'
```

Use any installed simulator name. You can also press ⌘U in Xcode.

CI runs the same build and the whole `DossierMDTests` suite on a macOS runner for every pull
request that touches the iOS app. The build blocks a merge; the tests do not yet (see
[CI gates](../../reference/ci-gates.md#ios)).

## Browser end-to-end checks

Several pre-merge gates bring up a disposable stack and drive a real browser. Their runners are
scripts in [.github/scripts/](gh:.github/scripts/), written for a clean CI checkout. For example,
[web-browser-gate.sh](gh:.github/scripts/web-browser-gate.sh) refuses to start while a `.env`
exists, generates its own secrets, and removes its Compose project and volumes when it exits. Run
them from a separate clean clone or worktree, never against a stack that holds data you want to
keep. Most contributors let these gates run on the pull request once it is ready. The full list is
in [Tests and CI gates](../../reference/ci-gates.md).
