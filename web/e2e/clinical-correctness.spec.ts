/**
 * The ONE clinical fixture through the real browser, against the isolated
 * synthetic stack of `docker-compose.clinical.yml` (API :27400 running `clinical_server:app`,
 * built web preview :27401). Run by `.github/scripts/clinical-browser-gate.sh`; never against a
 * shared or production stack.
 *
 * Five glucose readings in mixed units (`tests/fixtures/clinical_correctness.json`) and a
 * non-private E10 condition are written through the real API, as the person's own device writes
 * them (`asUser`: the account is device-custody, so every family request carries a vault grant).
 * `clinical_seed.py` (inside the API container) packs them or adds the invalid historical original,
 * opening the family's keys from one grant this process seals for it.
 *
 * The browser runs on the real clock: its vault grants carry the real time, which the server checks
 * within minutes. So the gate moves the whole fixture by WHOLE days to the latest as-of not after now
 * (`DM_CLINICAL_AS_OF`, set by the gate script; unset keeps the fixture's own): the readings keep
 * their UTC times and spacing, and the server's report/hub/archive clocks are pinned to the same
 * moved as-of by `clinical_server.py`, so every expected figure is unchanged.
 *
 * Every surface is checked on the REAL responses it requests (numbers, target, count, coverage),
 * plus the visible figures and per-reading labels. Only policy-read FAILURE variants are
 * intercepted; no successful policy or summary is ever mocked.
 */
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { runInNewContext } from "node:vm";
import { expect, test, type APIRequestContext, type Page, type Response } from "@playwright/test";
import { prepareVaultRequestHeaders } from "../src/lib/vaultCustody";
import { ADMISSION_RESET, asUser, registerFreshUser, signIn, type FreshUser } from "./tests/helpers";

// Passwords, tokens and health values must never enter retained browser diagnostics.
test.use({ trace: "off", screenshot: "off", video: "off" });

const ROOT = fileURLToPath(new URL("../../", import.meta.url));
interface Reading { measured_at: string; value: number; unit: string; expected_canonical_value: number }
const FIXTURE: { timezone: string; as_of: string; readings: Reading[] } =
  JSON.parse(readFileSync(`${ROOT}tests/fixtures/clinical_correctness.json`, "utf8"));
// Whole days only: `clinical_server.py`/`clinical_seed.py` refuse anything else.
const AS_OF = new Date(process.env.DM_CLINICAL_AS_OF ?? FIXTURE.as_of);
const SHIFT_MS = AS_OF.getTime() - new Date(FIXTURE.as_of).getTime();
/** The fixture's readings at this run's as-of. */
const READINGS = FIXTURE.readings.map(r => ({ ...r, measured_at: new Date(new Date(r.measured_at).getTime() + SHIFT_MS).toISOString() }));
const PROJECT = process.env.E2E_CLINICAL_PROJECT ?? "dossiermd-clinical";
const COMPOSE_FILES = ["docker-compose.yml", "web/e2e/docker-compose.e2e.yml", "web/e2e/docker-compose.clinical.yml"];
const ARCHIVE_DIR = process.env.DM_CLINICAL_ARCHIVE_DIR;

/**
 * The five originals as the table shows them, with their label under each of the person's own
 * ranges. User-owned ranges (2026-11-05): a reading is judged only against a range the person set,
 * so the fixture's 3.9–10 mmol/L band (once the E10 condition's target) is the person's own range,
 * as in `tests/clinical_output_cases.py`; the narrower 5–8 replaces it for one step.
 */
const OWN_RANGE = { low: 3.9, high: 10 } as const;
const ROWS = [
  { shown: "3.9", own: "Within your range", narrow: "Below your range" },
  { shown: "90.091", own: "Within your range", narrow: "Within your range" },
  { shown: "7", own: "Within your range", narrow: "Within your range" },
  { shown: "180.182", own: "Within your range", narrow: "Above your range" },
  { shown: "12", own: "Above your range", narrow: "Above your range" },
] as const;

interface Variant { name: string; packed: boolean; invalid: boolean; country: "GB" | "US"; archive?: string }
const VARIANTS: Variant[] = [
  { name: "rows, mmol/L account", packed: false, invalid: false, country: "GB", archive: "live-rows" },
  { name: "packed, mmol/L account", packed: true, invalid: false, country: "GB", archive: "live-packed" },
  { name: "rows with an invalid original", packed: false, invalid: true, country: "GB" },
  { name: "rows, mg/dL account", packed: false, invalid: false, country: "US" },
];

async function ok(response: Promise<import("@playwright/test").APIResponse>, status = 200) {
  const r = await response;
  expect(r.status(), await r.text()).toBe(status);
  return r.json();
}

/** The person's own glucose range, entered in mmol/L whatever the account's display unit. */
function putRange(api: ReturnType<typeof asUser>, user: FreshUser, band: { low: number; high: number }) {
  return ok(api.put(`/families/${user.familyId}/metric-ranges`, {
    data: { member_id: user.selfMemberId, metric_type: "blood_glucose", unit: "mmol/L", ...band },
  }));
}

/** The fixture person: account zone + country, the E10 condition, the five readings, their range. */
async function seedThroughApi(request: APIRequestContext, user: FreshUser, variant: Variant) {
  const api = asUser(request, user);
  await ok(api.patch("/me", { data: { timezone: FIXTURE.timezone, country: variant.country } }));
  await ok(api.post(`/families/${user.familyId}/records`, {
    data: {
      member_id: user.selfMemberId, record_type: "condition", title: "Type 1 diabetes",
      code_system: "icd10", code: "E10", exclude_from_processing: false,
    },
  }), 201);
  for (const r of READINGS) {
    await ok(api.post(`/families/${user.familyId}/measurements`, {
      data: {
        member_id: user.selfMemberId, metric_type: "blood_glucose", value: r.value, unit: r.unit,
        measured_at: r.measured_at,
      },
    }), 201);
  }
  await putRange(api, user, OWN_RANGE);
}

const compose = (...args: string[]) =>
  ["compose", "-p", PROJECT, ...COMPOSE_FILES.flatMap(f => ["-f", `${ROOT}${f}`]), ...args];

/**
 * Each variant signs up one fictional account and loads ~20 pages, and every page load reads the
 * browser transport (`/auth/browser-context`), which the API admits 60 times a minute per network:
 * four serial variants pass it and the next page load says "Can't connect". Before each variant,
 * clear ONLY the per-network sign-up bucket and the patient browser-admission bucket in this
 * isolated project's Redis (the same command as the web browser gate, `ADMISSION_RESET` in tests/helpers.ts).
 * Every other limiter, the data and the sessions stay; the limits are unchanged.
 */
function resetAdmission() {
  if (!/^dossiermd-clinical$/.test(PROJECT)) throw new Error("Invalid disposable clinical project");
  execFileSync("docker", compose("exec", "-T", "redis", "sh", "-ec", ADMISSION_RESET), { stdio: "ignore" });
}

/**
 * The test-only seed CLI inside the isolated API container: ids and switches on the command line.
 * Packing and the invalid original need the family's keys, which only this device holds: it seals
 * ONE vault grant for the family (with the ingest seed, as the server asks of a new account) and
 * hands it over on stdin, never in an argument; the CLI opens it as the API's grant middleware does.
 */
async function fixtureCli(user: FreshUser, variant: Variant) {
  const flags = ["--enable-hub-builder", ...(variant.packed ? ["--packed"] : []), ...(variant.invalid ? ["--legacy-invalid"] : [])];
  const path = `/families/${user.familyId}/measurements`;
  const grant = variant.packed || variant.invalid
    ? await prepareVaultRequestHeaders({ path, method: "GET", bearerToken: user.token, includeBlindSeeds: true })
    : null;
  if ((variant.packed || variant.invalid) && !grant?.["X-Vault-Grant"]) throw new Error("no vault grant for the seed CLI");
  execFileSync("docker", compose(
    "exec", "-T", "api", "python", "/srv/clinical_seed.py",
    "--family-id", user.familyId, "--member-id", user.selfMemberId, ...flags,
  ), {
    input: grant ? JSON.stringify({ authorization: `Bearer ${user.token}`, "x-vault-grant": grant["X-Vault-Grant"], method: "GET", path }) : "",
    stdio: ["pipe", "ignore", "inherit"],
  });
}

interface Summary {
  member_id?: string; metric_type?: string; complete: boolean; n: number; n_total: number; mean: number;
  covered_seconds: number; percentages: { within: number } | null; counts: { within: number } | null;
  resolved_range: { low: number | null; high: number | null; label: string | null } | null;
}

function expectFixtureSummary(s: Summary, variant: Variant) {
  expect(s.complete).toBe(true);
  expect(s.n).toBe(5);
  expect(s.n_total).toBe(5 + Number(variant.invalid));
  expect(s.mean).toBeCloseTo(7.58, 9);
  expect(s.percentages?.within).toBe(75);
  expect(s.counts?.within).toBe(4);
  expect(s.covered_seconds).toBe(3600);
  expect(s.resolved_range?.low).toBe(3.9);
  expect(s.resolved_range?.high).toBe(10);
}

/** A summary window (`start`, exclusive `end`) that holds all five readings. */
const holdsReadings = (q: URLSearchParams) =>
  new Date(q.get("start")!).getTime() <= new Date(READINGS[0].measured_at).getTime() &&
  new Date(q.get("end")!).getTime() > new Date(READINGS[4].measured_at).getTime();

/** The 7.58 mmol/L mean as the app shows it: in mg/dL (136.6) for a US account. */
const meanShown = (variant: Variant) => (variant.country === "US" ? "136.6" : "7.6");

const isPath = (r: Response, suffix: string) => new URL(r.url()).pathname.endsWith(suffix) && r.status() === 200;

/** The page's own glucose summary for this person (never a decimated drawing request). */
function personSummary(page: Page, user: FreshUser) {
  return page.waitForResponse(r => {
    if (!isPath(r, "/measurements/summary")) return false;
    const q = new URL(r.url()).searchParams;
    return q.get("member_id") === user.selfMemberId && q.get("metric_type") === "blood_glucose" && !q.get("bands");
  });
}

async function statuses(page: Page) {
  const table = page.getByRole("table");
  return Promise.all(ROWS.map(async row => {
    const cells = table.getByRole("row").filter({ has: page.getByRole("cell", { name: row.shown, exact: true }) });
    await expect(cells).toHaveCount(1);
    return (await cells.getByRole("cell").nth(5).innerText()).trim();
  }));
}

function boot(dir: string): Record<string, unknown> {
  const window = { __DMD_DELIVER__: [] as [string, number, Record<string, unknown>][] };
  runInNewContext(readFileSync(`${dir}/viewer/data/boot.js`, "utf8"), { window });
  return window.__DMD_DELIVER__[0][2];
}

const sha = (path: string) => createHash("sha256").update(readFileSync(path)).digest("hex");

for (const variant of VARIANTS) {
  test(`clinical fixture reads the same on every web surface — ${variant.name}`, async ({ page, request, browser }, testInfo) => {
    resetAdmission();
    const user = await registerFreshUser(request, "Sam Rivera");
    const api = asUser(request, user);
    await seedThroughApi(request, user, variant);
    await fixtureCli(user, variant);
    await signIn(page, user);

    // Home: the family-wide current-window summary carries this person's glucose series. Home also
    // reads the window before it (for what changed), so take the one whose window holds the readings.
    const home = page.waitForResponse(r => {
      if (!isPath(r, "/measurements/summary")) return false;
      const q = new URL(r.url()).searchParams;
      return !q.get("metric_type") && holdsReadings(q);
    });
    await page.goto("/");
    const homeRows: Summary[] = await (await home).json();
    expectFixtureSummary(homeRows.find(s => s.member_id === user.selfMemberId && s.metric_type === "blood_glucose")!, variant);

    // Metric page: the complete summary over a window that holds all five originals.
    const metric = personSummary(page, user);
    await page.goto(`/measurements/${user.selfMemberId}?metric=blood_glucose`);
    const metricResponse = await metric;
    const window = new URL(metricResponse.url()).searchParams;
    expect(new Date(window.get("start")!).getTime()).toBeLessThanOrEqual(new Date(READINGS[0].measured_at).getTime());
    expect(new Date(window.get("end")!).getTime()).toBeGreaterThan(new Date(READINGS[4].measured_at).getTime());
    expectFixtureSummary((await metricResponse.json())[0], variant);
    // Blood glucose renders the glucose analytics card, whose mean is "Avg glucose".
    await expect(page.getByText("Avg glucose", { exact: true }).first().locator("..")).toContainText(meanShown(variant));

    // Person page.
    const person = personSummary(page, user);
    await page.goto(`/people/${user.selfMemberId}`);
    expectFixtureSummary((await (await person).json())[0], variant);

    // Readings table: every original keeps its own label under the person's own range.
    await page.goto(`/measurements/table?member=${user.selfMemberId}&metric=blood_glucose`);
    await expect(page.getByRole("columnheader", { name: "Status" })).toBeVisible();
    await expect.poll(() => statuses(page)).toEqual(ROWS.map(r => r.own));

    // A narrower 5–8 replaces it after invalidation; deleting the range leaves nothing to judge
    // against (never a built-in default, never the condition's suggestion); restoring it restores
    // every label.
    const range = await putRange(api, user, { low: 5, high: 8 });
    await page.reload();
    await expect.poll(() => statuses(page)).toEqual(ROWS.map(r => r.narrow));
    const removed = await api.delete(`/families/${user.familyId}/metric-ranges/${range.id}`);
    expect(removed.status()).toBe(204);
    await page.reload();
    await expect.poll(() => statuses(page)).toEqual(ROWS.map(() => "—"));
    await putRange(api, user, OWN_RANGE);
    await page.reload();
    await expect.poll(() => statuses(page)).toEqual(ROWS.map(r => r.own));

    // Policy read failures: no label, and never a locally resolved default band. Each override is
    // removed with `unrouteAll({ behavior: "wait" })`: a plain `unroute` while a refetch is inside
    // the handler hands that request back to the network, and the handler's own later `fulfill`
    // then fails with "Route is already handled!". This page installs no other route.
    await page.route("**/measurements/summary**", route => route.abort());
    await page.reload();
    await expect.poll(() => statuses(page)).toEqual(ROWS.map(() => "—"));
    await page.unrouteAll({ behavior: "wait" });
    await page.route("**/measurements/summary**", async route => {
      const real = await route.fetch();
      const rows = (await real.json()) as Record<string, unknown>[];
      await route.fulfill({ response: real, json: rows.map(r => ({ ...r, policy_version: 99 })) });
    });
    await page.reload();
    await expect.poll(() => statuses(page)).toEqual(ROWS.map(() => "—"));
    await page.unrouteAll({ behavior: "wait" });

    // Hub: the E10 condition's hub at 14D.
    const hubs: { id: string; record_id: string | null }[] = await ok(
      api.get(`/families/${user.familyId}/members/${user.selfMemberId}/hubs`));
    const hub = hubs.find(h => h.record_id !== null)!;
    expect(hub, "the E10 condition's hub").toBeDefined();
    await page.goto(`/hubs/${encodeURIComponent(hub.id)}`);
    const hubData = page.waitForResponse(r => isPath(r, "/hub-data") && r.request().postDataJSON()?.window?.preset === "14d");
    await page.getByLabel("Time range").selectOption("14d");
    const tiles: { glucose_summary?: Summary | null }[] = (await (await hubData).json()).tiles;
    const glucose = tiles.filter(t => t.glucose_summary);
    expect(glucose.length).toBeGreaterThan(0);
    for (const t of glucose) expectFixtureSummary(t.glucose_summary!, variant);
    // The hub tile shows the account's Measurements-page unit (136.6 mg/dL for a US account);
    // the payload's summary stays canonical, like every SeriesSummaryOut ([hubs][units]).
    await expect(page.getByText("Avg glucose", { exact: true }).first().locator("..")).toContainText(meanShown(variant));

    // Live report (14 days) and its print route: the server's report-scoped summary.
    for (const path of ["/reports", "/reports/print"]) {
      const report = page.waitForResponse(r => isPath(r, `/members/${user.selfMemberId}/report`));
      await page.goto(`${path}?member=${user.selfMemberId}&sections=measurements&window=14`);
      const body = await (await report).json();
      expectFixtureSummary(body.measurement_summaries[0], variant);
      expect(body.measurement_summaries[0].resolved_range.label).toBe("Shared target");
    }

    // The password-protected public report, opened by a stranger's browser. A device-custody
    // family's link is sealed on this device (ADR-0061): the doctor flow prepares the server's
    // report-scoped copy, seals it here and activates the link; the recipient's page decrypts it.
    // The prepared copy is exactly what is sealed (`reportPlaintext`), so its summary is checked on
    // the real response, and the figures on the recipient's own page.
    await page.goto(`/reports?member=${user.selfMemberId}&sections=measurements&window=14`);
    await page.getByTestId("doctor.entry").click();
    const flow = page.getByTestId("doctor.flow");
    await flow.getByRole("button", { name: "Continue", exact: true }).click();
    await flow.getByRole("button", { name: "Review what your doctor will see", exact: true }).click();
    await flow.getByRole("button", { name: "Continue to delivery", exact: true }).click();
    const preparedResponse = page.waitForResponse(r =>
      /\/members\/[^/]+\/report-links\/prepare$/.test(new URL(r.url()).pathname) && r.status() === 201);
    await flow.getByRole("button", { name: "Create protected link", exact: true }).click();
    const created = flow.getByTestId("doctor-created");
    const stepUp = page.getByRole("dialog", { name: "Confirm it's you" });
    await expect(stepUp.or(created)).toBeVisible();
    if (await stepUp.isVisible()) {
      await stepUp.getByLabel("Current password", { exact: true }).fill(user.password);
      await stepUp.getByRole("button", { name: "Confirm", exact: true }).click();
    }
    await expect(created).toBeVisible();
    const prepared = await (await preparedResponse).json();
    expect(prepared.report.window_days).toBe(14);
    expectFixtureSummary(prepared.report.measurement_summaries[0], variant);
    expect(prepared.report.measurement_summaries[0].resolved_range.label).toBe("Shared target");
    expect(JSON.stringify(prepared.report)).not.toContain("Type 1 diabetes");
    const linkUrl = (await created.locator("code").nth(0).innerText()).trim();
    const linkPassword = (await created.locator("code").nth(1).innerText()).trim();
    expect(linkUrl).toMatch(/\/report#token=[^&]+&k=[A-Za-z0-9_-]{43}$/);
    const stranger = await browser.newContext({ baseURL: testInfo.project.use.baseURL, locale: "en-US", timezoneId: "UTC" });
    try {
      const shared = await stranger.newPage();
      // The link's own path and fragment on this stack's web origin.
      const address = new URL(linkUrl);
      await shared.goto(`${address.pathname}${address.search}${address.hash}`);
      const answered = shared.waitForResponse(r => new URL(r.url()).pathname === "/capabilities/report/sealed" && r.status() === 200);
      await shared.getByLabel("Report password").fill(linkPassword);
      await shared.getByRole("button", { name: "View report" }).click();
      const response = await answered;
      expect(response.headers()["cache-control"]).toContain("no-store");
      // Ciphertext only: the server never had the report in a form it could read.
      expect(response.headers()["content-type"]).toContain("application/octet-stream");
      await expect(shared.getByText("Average", { exact: true }).first().locator("..")).toContainText("7.6");
      await expect(shared.getByText("Type 1 diabetes")).toHaveCount(0);
    } finally {
      await stranger.close();
    }

    // The archive from the rebuilt API image, through the real step-up, for the viewer gate.
    if (variant.archive) {
      if (!ARCHIVE_DIR) throw new Error("Set DM_CLINICAL_ARCHIVE_DIR: the live archives are required gate artifacts.");
      await page.goto("/your-data");
      await page.getByRole("checkbox", { name: /This archive is not encrypted/ }).check();
      await page.getByRole("button", { name: "Download my archive" }).click();
      const prompt = page.getByRole("dialog", { name: "Confirm it's you" });
      const downloaded = page.waitForEvent("download");
      await prompt.getByLabel("Current password", { exact: true }).fill(user.password);
      await prompt.getByRole("button", { name: "Confirm", exact: true }).click();
      const file = await downloaded;
      expect(await file.failure()).toBeNull();
      const zip = `${ARCHIVE_DIR}/${variant.archive}.zip`;
      const dir = `${ARCHIVE_DIR}/${variant.archive}`;
      mkdirSync(ARCHIVE_DIR, { recursive: true });
      rmSync(dir, { recursive: true, force: true });
      writeFileSync(zip, readFileSync((await file.path())!));
      // Python's stdlib zipfile: validate, then extract (it refuses path escapes).
      execFileSync("python3", ["-I", "-m", "zipfile", "-t", zip], { stdio: "ignore" });
      execFileSync("python3", ["-I", "-m", "zipfile", "-e", zip, dir], { stdio: "ignore" });
      for (const asset of ["app.js", "app.css"]) {
        expect(sha(`${dir}/viewer/${asset}`), `${asset} matches the lane's rebuilt dist`).toBe(sha(`${ROOT}app/export/viewer_assets/${asset}`));
      }
      // The archive writes the manifest it parsed (`app/export/viewer.py`, `json.dumps`), so its
      // bytes differ (escaped non-ASCII, no final newline); its content must not.
      const manifest = (path: string) => JSON.parse(readFileSync(path, "utf8"));
      expect(manifest(`${dir}/viewer/viewer-manifest.json`), "viewer-manifest.json matches the lane's rebuilt dist")
        .toEqual(manifest(`${ROOT}app/export/viewer_assets/viewer-manifest.json`));
      const data = boot(dir);
      expect(data.measurement_policy_version).toBe(1);
      expect(existsSync(`${dir}/index.html`)).toBe(true);
    }
  });
}
