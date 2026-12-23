---
title: "Set up a development environment"
sidebar_label: "Dev environment"
sidebar_position: 1
description: "Install what you need to build and test the backend, the web apps, the offline viewer and the mobile apps."
---

# Set up a development environment

This guide sets up a machine to work on DossierMD. Set up only the parts you will change: the
backend and the web apps cover most work, and the Android and iOS toolchains are needed only for
changes to those apps.

## What each area needs

| Area | Folder | You need |
| --- | --- | --- |
| Backend API and worker | `app/`, `migrations/`, `tests/` | Docker, or Python 3.14 on Linux (amd64 or arm64) |
| Patient web app, operator console | `web/`, `admin/` | Node 24 and npm |
| Shared UI and Help Center package | `shared/` | Node 24 and npm |
| Offline archive viewer | `viewer/` | Node 24 and npm (Node 24 exactly; see the warning below) |
| Android and Wear OS apps | `android/` | Android Studio, Android SDK Platform 37, JDK 21 |
| iOS app | `ios/` | A Mac with Xcode 15.4 or newer, and [XcodeGen](https://github.com/yonaskolb/XcodeGen) |
| This documentation site | `devdocs/` | Node 24 and npm |

:::warning[Use Node 24 for the viewer]
The offline viewer's build output is committed and CI checks it byte for byte. CI builds it with
Node 24, and a different major version can produce different bytes. See
[Rebuild the offline viewer](rebuild-the-offline-viewer.md).
:::

## Get the code and turn on the git hooks

1. Clone the repository, or your fork of it:

   ```bash
   git clone https://github.com/Dossiermd/dossiermd-core.git dossiermd
   cd dossiermd
   ```

2. Install the root repository tools (Biome and [lefthook](https://lefthook.dev), pinned in
   the root `package-lock.json`; this needs Node 24 and npm) and turn on the git hooks. Do this
   once per clone, from the repository root:

   ```bash
   npm ci --ignore-scripts
   npx lefthook install --reset-hooks-path
   ```

   `--reset-hooks-path` clears a `core.hooksPath` setting left from the hooks this repository
   used before, which would otherwise stop lefthook installing.

The hooks, defined in [lefthook.yml](gh:lefthook.yml), run fast versions of some CI checks on
your machine. Each step runs only when matching files are staged:

- **pre-commit** runs `ruff check` and `ruff format --check` when Python is staged, inside a small
  Docker image built from the ruff version pinned in `uv.lock`. It lints staged
  JavaScript and TypeScript with Biome, checks staged Kotlin files (package name matches the
  folder, no binary bytes), runs stylelint on staged CSS in `web/`, `admin/` and `viewer/`, and
  runs actionlint on staged workflows when it is installed. If you stage a change to an offline-viewer input without
  the rebuilt viewer, it prints a reminder but does not block the commit.
- **pre-push** runs only when the pushed commits change `migrations/`. It applies the whole
  migration chain to a throwaway PostgreSQL in Docker
  ([scripts/check_migrations.sh](gh:scripts/check_migrations.sh)). To skip it for one push, set
  `SKIP_MIGRATION_CHECK=1`. CI runs the same check after merge.

To skip every hook for one commit, set `LEFTHOOK=0`; to skip one step, name it in
`LEFTHOOK_EXCLUDE`, for example `LEFTHOOK_EXCLUDE=ruff git commit`.

## Run the stack with Docker

Docker is the quickest route, and the preferred one on macOS and Windows.

1. Create `.env` with generated local secrets:

   ```bash
   python3 scripts/make_env.py --dev
   ```

   The script copies `.env.example` and fills in `DM_MASTER_KEY`, `DM_JWT_SECRET` and the key
   service tokens with random values. If you prefer to do it by hand, follow
   [Run DossierMD on your computer](../../tutorials/run-locally.md).

2. Append the development overrides to `.env`:

   ```bash
   cat .env.dev.example >> .env
   ```

   Later lines win, so this sets `DM_SESSION_MODE=enforce` and turns on the local operator
   console. The web app and the console sign in only through server-side browser sessions, which
   only `enforce` serves. With the `prepare` value from `.env.example`, sign-in fails with a
   "session not enabled" error.

   :::warning[`enforce` is a one-way floor]
   Once the database holds a session issued under `enforce`, the API refuses to start with
   `prepare`. Use these overrides only with a development database you can throw away.
   :::

3. Start everything:

   ```bash
   docker compose up --build
   ```

4. Open `http://localhost:7401`. The patient web app loads and you can create an account.

   The API does not serve interactive documentation over HTTP, even in development. The API
   contract is the committed [openapi.json](gh:openapi.json).

The `web` and `admin` containers run Vite dev servers with your checkout mounted, so a
saved file reloads in the browser. The `api` and `worker` containers run from a built image. After
a backend change, rebuild them:

```bash
docker compose up -d --build api worker
```

### Ports

| Port | What runs there | Started by |
| --- | --- | --- |
| 7400 | API (FastAPI) | `docker compose up`, or `uvicorn` |
| 7401 | Patient web app | `docker compose up`, or `npm run dev` in `web/` |
| 7402 | Operator console | `docker compose up`, or `npm run dev` in `admin/` |
| 7404 | Offline viewer, over sample data | `npm run dev:viewer` |
| 7405 | Storybook for the web components | `npm run storybook` in `web/` |
| 7406 | This documentation site | `npm run dev:devdocs` |

The full list of services and networks is in
[Services, ports and networks](../../reference/services-and-ports.md).

## Run the backend natively (Linux)

The committed hash locks cover Python 3.14 on Linux, amd64 and arm64. CI and the container images
use the same locks.

1. Install [uv](https://docs.astral.sh/uv/) at the version `pyproject.toml` names in
   `[tool.uv] required-version`. uv refuses to run this project at any other version.

2. Install the build tools, then the locked development dependencies and the app itself, into
   `.venv` with Python 3.14, and activate it:

   ```bash
   uv sync --locked --python 3.14 --only-group build
   uv sync --locked --extra dev --extra s3 --group build --no-build-isolation
   source .venv/bin/activate
   ```

3. Check the install by running the crypto tests. They need no database:

   ```bash
   pytest tests/test_crypto.py
   ```

   The tests pass.

To run the API itself you also need PostgreSQL 16 with the pgvector extension available (the baseline migration enables it, although nothing has used it since vectors were encrypted in an earlier migration), Redis, and the settings in `.env`
(at least `DM_MASTER_KEY`, `DM_JWT_SECRET`, `DM_DATABASE_URL` and `DM_REDIS_URL`; see the
[configuration reference](../../reference/configuration.md)). Then run the API and the worker in
two terminals:

```bash
uvicorn app.main:app --no-proxy-headers --no-access-log --reload
arq app.worker.main.WorkerSettings
```

:::warning[macOS and Windows]
Do not install the Linux hash locks on macOS or Windows. Use Docker. If you must work natively,
install the unlocked fallback in a virtual environment: `pip install -e ".[dev,s3]"`. Versions
are then not pinned and hashes are not checked, so a result that differs from CI may come from a
different dependency version.
:::

### Change a Python dependency

The Python dependencies form a uv workspace: the root `pyproject.toml` (the app, its `dev` and
`s3` extras, and the `build`, `audit` and `catalog` dependency groups for CI tools), plus
`kms/pyproject.toml` and `ai/pyproject.toml` for the sidecars. One lock, `uv.lock`, pins and
hashes all of them. The SAST scanner has its own project and lock in `scripts/sast/`, so its
exact pins never hold the services back.

The locks are generated, never edited by hand. After you change a `pyproject.toml`, regenerate
them:

```bash
python scripts/lock_python.py           # keeps existing pins
python scripts/lock_python.py --check   # what CI runs: fails on a stale lock
```

`[tool.uv] exclude-newer` in each project records an artifact cutoff date. Only `--upgrade`
moves it, to seven days before the current time, so a release published in the last week is
never locked ([scripts/lock_python.py](gh:scripts/lock_python.py)). A fix that cannot wait gets
a dated exception in `[tool.uv.exclude-newer-package]`, which `--upgrade` drops once the
cutoff passes it. The weekly security workflow fails when a cutoff is more than 45 days old:
run `--upgrade` then, and raise the exact pins in the project files too.

## Set up the frontends outside Docker

The web app, the console and the viewer each install their own `node_modules` from
their own lockfile. They all use `@dossiermd/shared`, which you build first.

1. Build the shared package:

   ```bash
   npm --prefix shared ci
   npm --prefix shared run build
   ```

2. Install the app you will work on, for example the web app:

   ```bash
   npm --prefix web ci
   ```

   The viewer type-checks web source files, so it needs `web/node_modules` as well as its own.

3. Start its dev server:

   ```bash
   npm --prefix web run dev
   ```

   The app is on its port from the table above. It calls the API on port 7400.

The root [package.json](gh:package.json) has shortcuts that build `shared` first:
`npm run build:web`, `build:admin` and `build:viewer`, plus `dev:web`, `dev:viewer` and
`dev:devdocs`.

## Set up Android

1. Install Android Studio. In its SDK Manager, install Android SDK Platform 37.
2. Open the `android/` folder as a project. Use the Gradle wrapper (`./gradlew`); it downloads
   the pinned Gradle version. Gradle runs on JDK 21, which you install yourself: it checks no
   hash on a JDK it downloads, so [android/gradle.properties](gh:android/gradle.properties)
   turns that download off.
3. Start the backend (Docker or native).
4. Build the debug app:

   ```bash
   cd android
   ./gradlew assembleDebug
   ```

   The build ends with `BUILD SUCCESSFUL`.

Gradle checks every plugin and library it downloads against the SHA-256 in
[android/gradle/verification-metadata.xml](gh:android/gradle/verification-metadata.xml). If you
change a version, the build stops with `Dependency verification failed` until you add the new
checksums: see "Dependency checksums" in [android/README.md](gh:android/README.md).

Debug builds call `http://10.0.2.2:7400/`, which is your computer as seen from the Android
emulator. For a physical device, set `mm.apiBaseUrl` in the git-ignored
`android/local.properties`, for example `mm.apiBaseUrl=http://192.168.1.20:7400/`, and rebuild.
The `-Pmm.apiBaseUrl=…` Gradle property and the `DM_ANDROID_API_BASE_URL` environment variable
also work; the order of precedence is in
[android/app/build.gradle.kts](gh:android/app/build.gradle.kts#L38-L49).

## Set up iOS

You need a Mac. The Xcode project is generated from
[ios/project.yml](gh:ios/project.yml) and is not committed.

1. Install XcodeGen, for example with `brew install xcodegen`.
2. Generate the project and open it:

   ```bash
   cd ios
   xcodegen generate
   open DossierMD.xcodeproj
   ```

3. Build and run the `DossierMD` scheme on a simulator. The app calls `http://localhost:7400/`,
   which reaches the backend on your Mac.

Read [ios/PORTING.md](gh:ios/PORTING.md) before you change Swift code. Swift names follow the
Kotlin names, and that is what keeps the three apps in step.

## Next steps

- [Run the tests](run-the-tests.md)
- [Make your first contribution](../../tutorials/first-contribution.md)
- [Repository layout](../../reference/repository-layout.md)
