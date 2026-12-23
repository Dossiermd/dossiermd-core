# web/e2e — patient web journeys, end to end

Browser tests for the patient web SPA against a **running stack** (API + worker + database +
the web dev server). They walk the journeys from the regimen schedules and quick-add design and the 2026-09-26
measurements quality remediation the way a person would, so a
regression anywhere between the page and the database shows up as a failed journey rather than
a passing unit test.

A separate npm package from `web/` on purpose, like the marketing site's e2e package: `web/node_modules` on the host
is a container named-volume stub, and the `node:24-alpine` web container can't run browsers.
This package installs on the host and points a browser at the served SPA.

## Flag-readiness viewer fixture

`feature-flag-deep-link.spec.ts` requires a fictional stack with demo enabled and seeded,
billing disabled, and documents/labs/genetics/lab_extraction enabled. Its two demo cases
cover resolved Documents policy. The two-preview/no-write case uses an **ordinary viewer**:
the demo identity deliberately receives 403 from `/lab-extract`, even with those flags on.

Prepare that fixture once on the same isolated stack:

1. As an ordinary owner, upload an ungrouped `text/plain` lab report for the owner's person,
   dated `2026-10-16`, containing `Weight 71 kg` and `Haemoglobin 135 g/L` on separate lines.
   Leave it eligible for processing and wait for `parse_status=parsed` and
   `scan_status=clean` or `not_scanned`. Do not save/import its suggestions. Keep this
   person's document list small so the report is in the normal list response.
2. Invite a new fictional login to that family as **viewer** and complete the invitation's
   real inbox proof. This is required even with signup email verification disabled; do not
   bypass the invitation guard. The viewer must have exactly this one family and its own
   person, distinct from the document owner. Sign in once, finish/skip the welcome wizard
   and accept the disclaimer.
3. Set `E2E_FLAG_VIEWER_EMAIL`, `E2E_FLAG_VIEWER_PASSWORD`, `E2E_FLAG_DOCUMENT_MEMBER_ID`
   (the owner's person ID) and `E2E_FLAG_DOCUMENT_ID` in the local test environment. Keep
   credentials out of repository files. Missing or unsuitable fixtures fail the test;
   there is no skip or demo fallback.

From `web/e2e`, with the existing pinned Playwright/Chromium and stack already prepared:

```bash
npx --offline --no-install playwright test tests/feature-flag-deep-link.spec.ts --project=chromium
```

The viewer journey explicitly selects `?member=<owner>` and matches that member's ungrouped,
unfiltered-year document response. It verifies the real `/me` role and both preview statuses,
member IDs and nonempty candidates, then exercises Re-scan without save/import calls. The
callback-retirement journey holds only the selected member's first real `GET /lab-panels`
response unchanged until both automatic previews finish, then waits for both controls before
capturing their handlers. Home's unfiltered read and later member reads pass through normally;
the journey requires Home's read to succeed after the redirect.

Flag responses are fetched and validated before their bodies are overridden. The genetics
failure case waits for that flag response to finish online, switches transport offline at the
first member-scoped genetics request, and continues that request unchanged. Retry must send
exactly one further request and fail before reconnect restores the real empty response. No
clinical response body is fabricated, and no paused flag response is fulfilled while offline.
Both Inbox cases wait for the empty body; receiving-on requires one counts request and
receiving-off requires zero.

## What it covers

| Spec | Reported issue | The journey |
|---|---|---|
| `empty-state.spec.ts` | Skipping the first-run card on an empty Medications page showed a second overlay with the same copy. | Skip for now → exactly one "No medications yet", no "Skip for now", no "like the preview behind this" — also after a reload. |
| `schedule.spec.ts` | "Remind me" only offered once-daily-style frequencies. | Add a Custom medication on Mondays only, "With meals", reminders on → the card reads `Mon · 3 times a day · with breakfast (…), with lunch (…) and with dinner (…)` → Edit opens with only Monday pressed and three time rows. |
| `quick-add-reading.spec.ts` | A quick-add reading went on your own chart while the page showed someone else. | Switch the header to a second person → Quick add → Log a reading defaults to them → a custom "E2E ketones" reading → the toast names them → View opens `/measurements/<them>?metric=other:E2E ketones` with that tab selected. |
| `measurement-back-entry.spec.ts` | Entering several readings meant re-choosing person, series and unit for each. | Reminder "Save & add another" with a lost reply stays on `/log/<id>` and a plain Save returns to that person's reminders; a five-row day sheet loses the 4th reply, Retry resends only that body/key and five resources exist (no `/measurements/batch`); a chart in lb opens both editors on lb over a remembered kg; 320–430 px geometry, and an empty sheet sends nothing. |
| `quick-add-dose.spec.ts` | Quick add's "Log a dose" was free text, unconnected to what you track. | Nothing tracked → "Add a new medication" opens the add dialog on your Medications page → add a daily medication → Quick add logs a dose of it → the toast, the card's `1/1 today` and the picker's `1 of 1 today`. |
| `family-history-context.spec.ts` | Opening a relative from someone's family history switched the app to the relative. | Capture a father, then his condition with an age at onset → open him from the family history → reload and both kinds of Back keep the original person as the subject. |
| `create-form-retry.spec.ts` | A save whose answer is lost could store the same thing twice. | A food estimate, a cycle day, a meal template, a study upload and a public health-history form each lose the first answer after the server saved it → Retry sends the same key and body, and exactly one item exists. A health-history link revoked before Retry reads "Link unavailable" and stores nothing more. The study upload needs the parser sidecar (`docker-compose.ci.yml` starts it). |
| `measurements.spec.ts` | Measurements regressions: a reversed or diastolic-high blood pressure read "Normal", a lb value typed as kg saved silently, one typo squashed the chart, the page scrolled sideways on a phone. | Log 120/130 → the swap prompt ("Save" acknowledges, "Save anyway" commits) → the BP tile reads **Above your range**. After 82.5 kg, typing 181 shows "Did you mean 181 lb?" and saves nothing. After 82.0–83.0 kg, a confirmed 260 kg offers "Focus on usual readings" (aria-pressed), captioned "1 reading above the axis", and a note says extreme readings pull the average up. At 390px the populated page never scrolls sideways. |

Every test registers its own fresh account through the API with the password-never-sent
sign-up the web client runs (the OPAQUE ceremony and the device-held key bundle, built with the
app's own `src/lib/vaultCustody.ts`; `/auth/register` answers `409 opaque_required` when
`DM_TNO_MODE=enforce`), finishes the welcome wizard with `PATCH /me` (the way the app persists
it), then signs in through the login page, answers the first-use "Verify server security keys"
prompt ("Trust this server") and accepts the "Before you start" disclaimer there. Direct API
calls go through `asUser`, which adds the vault grant (`X-Vault-Grant`) and re-sends once per
428 code as the client does; a `current_password` field is proven with `passwordProof` (OPAQUE
re-auth), never sent. Email verification must be off (`docker-compose.e2e.yml`). Sign-in checks
the server's signed key epoch against the browser's clock (15 minutes of skew are absorbed), so
`page.clock` is pinned to the real time, never a fixed past date — except `measurements.spec.ts`, whose four journeys run in
order on ONE such account (serial; each uses its own series or builds on the previous one).

## Running it

The stack must be running **this branch** — the journeys assert behaviour the branch adds.
From a worktree (`$WT` = its root):

- **`$WT/.env` must exist.** Compose reads it (`env_file: .env`) and it is gitignored, so a fresh
  worktree has none. Copy your main checkout's `.env`, or create one from `$WT/.env.example`
  with `python3 scripts/make_env.py --dev`.
- **Give every compose command the same `-p` and `-f`.** Run bare from `$WT/web/e2e`,
  `docker compose` finds `$WT/docker-compose.yml` but names the project after the worktree
  directory, so it can't see the containers you started.

Build the standard dev stack from the worktree with the suite's test override; that serves
the API on :7400 and the SPA on :7401, which are the suite's defaults. The override disables
email verification so signup returns tokens:

```bash
docker compose -p dossiermd -f $WT/docker-compose.yml -f $WT/web/e2e/docker-compose.e2e.yml up -d --build api worker web
cd $WT/web/e2e
npm ci
npx playwright install chromium        # first time only
npx playwright test
```

`-p dossiermd` is the shared dev stack: this rebuilds it from the worktree and migrates its
database to this branch. If another checkout is using that stack, run an isolated one instead.

### An isolated stack

A second compose project gets its own containers, database and Redis. Only the host ports
clash, so move them with an override file, kept outside the repository, for example
`/tmp/dossiermd-e2e.yml` (`!override` replaces the base file's port list instead of adding to
it; it needs Docker Compose 2.24.4 or later):

```yaml
services:
  api:
    ports: !override
      - "27400:8000"
    environment:
      DM_CORS_ORIGINS: '["http://localhost:27401"]'
  web:
    command: sh -c "npm install --no-audit --no-fund && npm run dev -- --host 0.0.0.0 --port 27401"
    environment:
      VITE_API_URL: http://localhost:27400
    ports: !override
      - "27401:27401"
```

Then bring it up under its own project name and point the suite at it with the two URL
variables below:

```bash
docker compose -p dossiermd-e2e -f $WT/docker-compose.yml -f $WT/web/e2e/docker-compose.e2e.yml -f /tmp/dossiermd-e2e.yml up -d --build api worker web
cd $WT/web/e2e
E2E_BASE_URL=http://localhost:27401 E2E_API_URL=http://localhost:27400 npx playwright test
```

Remove it, database included, with
`docker compose -p dossiermd-e2e -f $WT/docker-compose.yml -f $WT/web/e2e/docker-compose.e2e.yml -f /tmp/dossiermd-e2e.yml down -v`.

| Variable | Default | What it is |
|---|---|---|
| `E2E_BASE_URL` | `http://localhost:7401` | The web SPA the browser opens. |
| `E2E_API_URL` | `http://localhost:7400` | The API the tests register accounts on — the same one the SPA calls (`VITE_API_URL`). |
| `E2E_CHROMIUM_PATH` | unset | An already-installed Chromium to launch instead of Playwright's own download. It must be the revision the pinned `@playwright/test` expects — `npx playwright install --dry-run chromium` prints it (`chromium-1243` for 1.63.0); any other build is unsupported. |

To run against a stack on other ports (such as the isolated one above), set both URLs. The two
must belong to the same stack: the SPA only accepts sign-ins for accounts on the API it calls.

The browser runs with `locale: "en-US"` and `timezoneId: "UTC"` (see `playwright.config.ts`):
the clock the app formats is the same on every machine. The test accounts set no time zone, so
a schedule the tests create takes the browser's (UTC), and the API counts its doses on that
same day.

## Things to know

- **Sign-up and key-read rate limits.** The sign-up (`/auth/opaque/register/start` and
  `/finish`, one network bucket) and the public `GET /auth/vault-epoch` (120 per network per
  hour; each journey reads it twice, once to sign up and once to sign in) are limited per IP, so
  repeated runs inside the hour fail with a clear 429 message. On a local stack, clear the
  counters, with the same `-p` and `-f` you started it with (these are the standard dev stack's):

  ```bash
  docker compose -p dossiermd -f $WT/docker-compose.yml -f $WT/web/e2e/docker-compose.e2e.yml exec -T redis sh -c "for p in 'auth:v1:network:register:*' 'auth:v1:network:vault_epoch:*'; do redis-cli --scan --pattern \"\$p\" | xargs -r redis-cli del; done"
  ```

- **A blank page at `/login` means the browser lost the network, not a product bug.** When the
  suite runs in the Playwright image with `--network host` while other Docker work starts or stops
  containers (a backend test run, another stack), Chromium sees the host's interfaces change and
  aborts page loads with `net::ERR_NETWORK_CHANGED` (visible in the trace's console). Re-run once
  Docker is quiet.
- **It leaves accounts behind.** Each run adds `e2e-…@example.com` accounts to the database it
  runs against. Point it at a local or throwaway stack only — never staging or production.
- **In CI**, the built-browser gate below runs every spec in the table.
# Sharing and portability suite

The `sharing-portability-browser` project runs `your-data-plan.spec.ts` once; the
generic Chromium project excludes it and all three isolated session suites. Use a
disposable fictional stack with
`DM_ENVIRONMENT=development`, `DM_DEPLOYMENT_KIND=self_hosted`,
`DM_EMAIL_VERIFICATION=false` and `DM_ARCHIVE_IMPORT_ENABLED=false`. Keep admission, CSRF and recent-auth/session
policy enabled. Match `E2E_API_URL` / `VITE_API_URL` to `http://localhost:7400` and
`E2E_BASE_URL` / CORS to `http://localhost:7401`. Set
`VITE_BROWSER_CREDENTIALS=include` for the SPA so browser-session cookies survive
the cross-origin API calls between those ports. Use dedicated local PostgreSQL
and Redis, migrate the single head, and run API, worker and SPA. The workflow
`.github/workflows/sharing-portability-browser-gate.yml` is the clean-runner recipe.

Owner/CI prerequisite, from the repository root:

```bash
(cd web/e2e && npm ci && npx playwright install --with-deps chromium)
(cd web/e2e && node --test project-discovery.test.cjs)
(cd web/e2e && npx playwright test --project=sharing-portability-browser)
```

`doctor-sharing.spec.ts` is in to the same project: the three "Share with a doctor"
entries (Reports, Sharing, the person page) reaching review before any write or print, email
delivery through a real care-team contact, a real protected link opened publicly and revoked,
condition- and hub-scoped Print / PDF through `/reports/print`, and the created-link overflow
matrix (320/390/670/768 px, 200% text, an explicit 670 px dialog box, full clipboard value,
refused clipboard). Its hub journey needs the `hub_builder` flag, seeded OFF by the baseline migration;
on the disposable database only, after migrating:

```bash
psql "$DISPOSABLE_DB" -v ON_ERROR_STOP=1 \
  -c "UPDATE feature_flags SET default_enabled = true, rules = '{}' WHERE key = 'hub_builder'"
```

A missing flag fails that test's setup; nothing skips. Its fictional panel screenshots
(`doctor-created-320`, `-390-200pct`, `-670box`, `-768`) and every width measurement are
attached under the test's `testInfo.outputPath` (`test-results/`), which CI does not upload.

This package has its own committed lockfile and browser revision; do not substitute
system Chromium or assume the viewer's installation supplies it. The named project
has no trace, video or automatic failure screenshot because the identity prompt
contains credentials. CI uploads only `portability-artifacts/your-data-390.png`,
`portability-plan-390.png` and `portability-plan-840.png`, captured before proof entry. Downloads
are inspected locally and deleted; API/worker console logs and HTML reports must not
be uploaded. Playwright's list output supplies test status.

The separate recovery drill consumes a freshly restored and re-exported fictional
archive, not the viewer's assembled sample fixture. Rebuild the committed viewer
twice under Node 24, verify identical hashes, rebuild API/worker images, then restore
and export through the operator backup and export instructions.
Select a **private** `tests/test_scaling_backup.py::test_backup_v2_zip_round_trip`
case for this drill, for example (from the repository root, in the locked backend
test environment):

```bash
PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1 python -m pytest -p no:cacheprovider -W ignore 'tests/test_scaling_backup.py::test_backup_v2_zip_round_trip[private-finite-pre-session-backup]'
```

Unpack that case's **fresh** `restored-archive.zip` from its pytest temporary
directory and set `DM_VIEWER_DRILL_ARCHIVE_DIR` explicitly. The selected
`SCALEBACKUPsecretDiagnosis` record in `data/records.json` must carry
`excluded_from_processing: true`; the drill rejects public, absent or malformed
privacy flags before browser execution. The archive produced by
`tests/test_cli_portability.py` has a public seed and proves the operator wrappers
separately; it cannot satisfy this private-original drill. These are local test
artifacts, not uploads.

```bash
(cd viewer && npm ci && npx playwright install --with-deps chromium)
(cd viewer && npm run e2e:run)
(cd viewer && DM_VIEWER_DRILL_ARCHIVE_DIR="${DM_VIEWER_DRILL_ARCHIVE_DIR:?Set freshly unpacked fictional restored archive directory}" npx playwright test --config playwright.drill.config.ts)
```

The drill checks the restored person, `SCALEBACKUPsecretDiagnosis`, weight `72.5`,
`report.pdf` and its exact original bytes with HTTP(S) denied and no console errors.
Record this result separately from the sample viewer E2E and the authenticated HTTP
plan/role/proof matrix. A passing UI prompt does not establish server-side proof
enforcement. Clean-runner browser provisioning and live runs are separate manual or CI steps.


## File-safety gate (run by hand)

Use an API/worker built from your branch, a disposable `file-safety-e2e` project, fresh synthetic
secrets and a private parser runner you provision, supporting document, mail, image and DICOM operations.
The ClamAV and parser gates must fail if absent. Never point this at a PHI database or copy a
production `.env`. Dependencies and Chromium must already be provisioned; no install is part of
these commands. Ports are 28400/28401/28402/28432/28479. The override replaces dependency named
volumes with your checkout's actual installed directories (remove any temporary sibling
symlinks first). The base images remain digest-pinned.

From the repository root:

```bash
npm run build:viewer
python3 web/e2e/file_safety_corpus.py /tmp/file-safety-corpus
docker compose -p file-safety-e2e -f docker-compose.yml -f web/e2e/docker-compose.e2e.yml -f web/e2e/docker-compose.file-safety.yml up -d --build clamav api worker web
```

Before the suite, enable `email_in`, `food_estimate_photo`, `lab_extraction` and `imaging_viewer`
in this disposable deployment through the existing operator controls. Configure the inbound
processor policy/consent normally. Copy the synthetic corpus and helper using the two `cp`
commands below; the suite enables its fresh account, receives the mail and accepts it itself.
The fixed receipt ID requires a fresh disposable project for each full rerun.

Run the live suite from `web/e2e`:

```bash
FILE_SAFETY_CORPUS=/tmp/file-safety-corpus E2E_BASE_URL=http://localhost:28401 E2E_API_URL=http://localhost:28400 npx playwright test tests/file-safety.spec.ts --project=chromium --workers=1
```

The live source exercises all twelve benign format controls plus active/mislabeled originals,
list/detail/record-reader/fallback saves, keyboard save activation, direct-browser/session/PAT
downloads, both public download controls, DICOM slice fallback, collection ZIP, background artifact,
immediate archive and its actual file:// viewer including every unsafe original's saved bytes.
It also covers member/meal rendering and active-image rejection, axe serious/critical violations,
a real download delayed across logout, accepted Inbox PDF save and a legacy accepted active-part
refusal. HTML/SVG positive controls execute in
a separate intercepted fixture origin. The valid PDF includes `/OpenAction`, `/AA` and an embedded
HTML attachment. Authentication traces are disabled to avoid retaining receipts/passwords. Record
synthetic screenshots separately after authentication, without tokens or request headers.

From the root, then from `viewer` (the build rewrites the committed viewer assets):

```bash
npm run build:viewer
cd viewer
node scripts/assemble-fixture-archive.mjs
npx playwright test e2e/file-safety.spec.ts --project=chromium --workers=1
npm run e2e:run
```

No HTTP(S) request, sibling fetch, disabled web-security option, file-access bypass switch or
localhost-served substitute qualifies as offline evidence. Verify old/missing version, missing
verdict, pending/blocked, unsafe suffix and contradictory MIME variants. Preview suppression by a
browser is an acceptable explicit fallback; removing the sandbox to recover PDF pixels is not.

Supplement the automated journeys with this platform/browser acceptance matrix; record each
row's result, viewport and synthetic screenshot. Do not silently count these as automated:

| Journey | Required observation |
| --- | --- |
| Benign PDF/raster/text/DOCX/EML/CDA/DICOM | Visible content or exact explicit fallback; contained PDF and original bytes retained. |
| List/detail/record-reader/Inbox/public/slice saves | Opaque safe filename and same bytes; keyboard/focus accessible; no app navigation or automatic external open. |
| Every delayed document, photo, export and Inbox transfer | Switch unit, switch account, clear session, dismiss/unmount while pending; no late URL/bitmap, save/share or stale error. Automated logout covers one live transfer; expand this row across each consumer during device/browser acceptance. |
| Member/meal images in actual exported viewer | Approved raster URLs only, no network; missing/blocked/legacy metadata cannot restore an image. |
| Legacy Inbox accepted active attachments | Both real HTTP part reads refuse 404; canonical preview has no active element or original download link. |
| Narrow/large-text/dark/keyboard/screen-reader | Unsupported copy and save controls remain perceivable, reachable and correctly named; inspect axe results. |

Copy only the synthetic corpus and test helper into the disposable API container, then run:

```bash
docker compose -p file-safety-e2e -f docker-compose.yml -f web/e2e/docker-compose.e2e.yml -f web/e2e/docker-compose.file-safety.yml cp /tmp/file-safety-corpus api:/tmp/file-safety-corpus
docker compose -p file-safety-e2e -f docker-compose.yml -f web/e2e/docker-compose.e2e.yml -f web/e2e/docker-compose.file-safety.yml cp web/e2e/receive_file_safety.py api:/tmp/receive_file_safety.py
```

The suite invokes the helper with its synthetic address and then `--legacy` after the real worker
finishes. Receipt ID/date are fixed and receiving still uses real encryption/audit/durable queue.
Legacy mode modifies only the two policy-dropped active parts in that fixed receipt, preparing
outside the write lock and revalidating the encrypted source, family, owner and ready status under
the family→row lock before encryption. It never bypasses the HTTP serving policy or the scanner.
The explicit disposable marker, development/self-hosted settings and synthetic domain are required.
Use a fresh project for a rerun of this fixed-ID corpus. Corpus/PDF/mail clocks, photo versions,
policy version and ZIP timestamps are fixed at 2026-10-16; actual evidence dates are recorded
separately. `tests/test_file_browser_corpus.py` compares two ambient clock/timezone runs and the
real Node viewer fixture assembler.

Record source revision, API/worker/parser immutable image IDs, browser version, date, commands,
counts, zero selected skips, exit codes and synthetic screenshot references. The strict
PG/Redis/runtime and Android/Apple gates run separately.

## Built-browser gate (a lane of `ci.yml`, counted by the required check `CI passed`)

`.github/workflows/ci.yml` (ready PRs) and any post-merge caller both call
`web-browser.yml`, which runs `.github/scripts/web-browser-gate.sh`
from the repository root. The script:

- refuses an existing `.env`, generates fresh random secrets into a mode-600 one and removes it
  on exit;
- starts ONE disposable Compose project, `browser-gate-<run id>-<attempt>`, from
  `docker-compose.yml` + `docker-compose.e2e.yml` + `docker-compose.ci.yml` (API + worker +
  parser sidecar + PG + Redis only; loopback browser cookies, no AI sidecar), and always runs
  `down --volumes --remove-orphans`;
- provisions, once the builds are served, a separate fictional operator (`E2E_ADMIN_EMAIL`/`E2E_ADMIN_PASSWORD`; the CLI
  reads the password from a private file written from stdin, never from an argument, and writes
  the one-use passkey enrollment code to a new private file that the runner reads once into
  `E2E_ADMIN_ENROLLMENT_CODE`; `shared-consumers.spec.ts` enrolls a virtual passkey with it);
- builds web and admin with `vite build` (not `npm run build`, whose edge browser-policy step
  approves only the reviewed same-origin `/api`), `VITE_API_URL=http://localhost:7400` and
  `VITE_BROWSER_CREDENTIALS=include`, and previews them on 7401/7402 with `--strictPort`;
- runs `ci-admission-reset.spec.ts`, then `shared-consumers` (first, right after the operator's
  enrollment code is minted: the code lives 10 minutes), then `quick-add-reading`,
  `quick-add-dose`, `accessibility-appearance`, `measurement-back-entry`,
  `family-history-context`, `empty-state`, `schedule`, `measurements` and `create-form-retry`.

The suite registers more accounts than the sign-up admits per IP per hour, and its browser
session reads pass the per-IP browser admission (60 per minute). With `E2E_BROWSER_PROJECT` set,
`registerFreshUser` first deletes only the per-network sign-up bucket (`auth:v1:network:register:*`), the key-read
bucket (`auth:v1:network:vault_epoch:*`) and the patient browser-admission bucket
(`rl:browser:user:network:*`) in THAT project's Redis (the name must match `^browser-gate-[0-9]+-[0-9]+$`); without it, nothing
is reset. Never set it for a shared stack.

Locally, `shared-consumers.spec.ts` needs a built admin preview on `E2E_ADMIN_URL` (default
`http://localhost:7402`) and the two operator variables; it fails without them.

## Clinical correctness journey (`clinical-correctness.spec.ts`, own project)

The one clinical fixture (`tests/fixtures/clinical_correctness.json`: five mixed-unit glucose
readings, a non-private E10 condition, Europe/London) through Home, the metric and person pages,
the readings table (each original's label under the person's own 3.9–10 range, then 5–8, then none, then policy-read
failure and a future policy version), the E10 hub at 14D, the live report and its print route,
the password-protected public report, and the archive download. Four variants: rows, packed,
an invalid historical original, and an mg/dL (US) account. The spec sits at the package root and
runs only in the `clinical-correctness` project (`testDir: "."`), never in `chromium`.

It needs its own isolated synthetic stack, never the shared dev stack:

- Compose project `dossiermd-clinical` = `docker-compose.yml` + `web/e2e/docker-compose.e2e.yml` +
  `web/e2e/docker-compose.clinical.yml`. The API runs the test-only `clinical_server:app` (report,
  hub and archive clocks pinned to the fixture as-of; auth clocks real) on :27400.
- The BUILT web preview on :27401 (`VITE_API_URL=http://localhost:27400` at build time).
- `clinical_seed.py` runs inside the API container (`docker compose … exec -T api python
  /srv/clinical_seed.py`) to pack the originals, add the invalid one and enable `hub_builder`.
  It refuses without `DM_CLINICAL_TEST_STACK=1` or for any person who is not the fixture. The
  account is device-custody, so `--packed`/`--legacy-invalid` read one vault grant the spec seals
  for that family (JSON on stdin, never an argument) and open it as the API's grant middleware does.
- `DM_CLINICAL_AS_OF`: the browser's vault grants carry the real time, so its clock is never
  frozen. The gate moves the whole fixture by WHOLE days to the latest as-of not after now (the
  API's pinned clocks, the seeded readings, the invalid original, the live archives' viewer
  clock); every expected figure is unchanged. Unset keeps the fixture's own as-of.
- The public report is the sealed doctor link made through the real "Share with a doctor" flow;
  a separate browser context opens it, so the figures are read from the recipient page itself.
- `DM_CLINICAL_ARCHIVE_DIR` (default `/tmp/dossiermd-clinical-archives`) receives `live-rows/` and
  `live-packed/`; `tests/test_clinical_correctness.py -k real_archives` writes `rows/` and
  `packed/`; `npm --prefix viewer run e2e:clinical` then opens all four with `file://`.

`.github/scripts/clinical-browser-gate.sh` does all of this in a disposable project (it refuses
to run when a `.env` exists) and is the `Clinical browser gate` workflow (workflow_dispatch only
until its first green run). Against an already-running stack:

```bash
cd web/e2e
E2E_BASE_URL=http://localhost:27401 E2E_API_URL=http://localhost:27400 DM_CLINICAL_AS_OF=<as the stack> \
  DM_CLINICAL_ARCHIVE_DIR=/tmp/dossiermd-clinical-archives npx playwright test --trace=off --project=clinical-correctness
```
