import { existsSync, readFileSync } from "node:fs";
import { expect, test, type Page, type Request } from "@playwright/test";

/**
 * Mailed capabilities through the BUILT SPA. Runs only from capability.playwright.config.ts, which turns off
 * traces, video and screenshots so no token or handle lands in a retained artifact.
 *
 * Inputs: E2E_CAPABILITY_FIXTURES = the JSON tests/capability_e2e_app.py wrote at startup
 * ({landings: {purpose: url}, mail: [...]}), and E2E_API_URL = the fixture API origin.
 *
 * `vite preview` sends no Referrer-Policy header (the edge sends no-referrer). The Referer
 * assertion therefore covers fragment landings, whose URL never holds the token; a former
 * query/path link's pre-capture Referer is checked at the edge (checklist step 3).
 */
const source = process.env.E2E_CAPABILITY_FIXTURES ?? "";
const fixtures = (source && existsSync(source) ? JSON.parse(readFileSync(source, "utf8")) : { landings: {} }) as {
  landings: Record<string, string>;
};
const API = process.env.E2E_API_URL ?? "http://127.0.0.1:27400";
const LOST = "Reopen the original email link, or enter the email code in DossierMD.";
/** What tests/capability_e2e_app.py seeds. Reset is a fragment only when the fixture API runs in
 *  enforce; in prepare its mail is the former `/reset?token=` input. */
const SEEDED = ["document", "intake", "report", "reset", "signin", "support"];
const ALL = ["invite", "verify_email", "reset", "signin", "intake", "report", "document", "support", "gift", "sender_confirmation"];

function tokenOf(url: string): string {
  const parsed = new URL(url);
  const fragment = new URLSearchParams(parsed.hash.slice(1)).get("token");
  return fragment ?? parsed.searchParams.get("token") ?? "";
}

/** Every request the page makes, with its URL and Referer, for the no-leak assertions. */
function record(page: Page): Request[] {
  const seen: Request[] = [];
  page.on("request", (request) => seen.push(request));
  return seen;
}

async function storageText(page: Page): Promise<string> {
  return page.evaluate(async () => {
    const parts = [JSON.stringify({ ...localStorage }), JSON.stringify({ ...sessionStorage }), JSON.stringify(history.state)];
    const databases = (await indexedDB.databases?.()) ?? [];
    parts.push(JSON.stringify(databases.map((db) => db.name)));
    return parts.join("\n");
  });
}

test("the fixture covers the seeded purposes (coverage is recorded)", () => {
  const covered = Object.keys(fixtures.landings).sort();
  test.info().annotations.push(
    { type: "covered purposes", description: covered.join(", ") || "none" },
    { type: "not covered here (owner checks by hand)", description: ALL.filter((p) => !covered.includes(p)).join(", ") },
  );
  expect(covered).toEqual(SEEDED);
});

for (const [purpose, url] of Object.entries(fixtures.landings)) {
  const legacy = !new URL(url).hash; // a prepare-mode reset is the former query input
  test(`${purpose}: the token leaves no trace and the landing is cleared before the app loads${legacy ? " (former query link)" : ""}`, async ({ page }) => {
    const token = tokenOf(url);
    expect(token, `${purpose} fixture carries a token`).not.toBe("");
    const requests = record(page);
    await page.goto(url.replace(/^https?:\/\/[^/]+/, ""));
    await expect.poll(() => page.url()).not.toContain(token);
    expect(new URL(page.url()).search).toBe("");
    expect(new URL(page.url()).hash).toBe("");
    const opens = requests.filter((r) => r.url() === `${API}/capabilities/open`);
    expect(opens.length).toBe(1); // one exchange, even under StrictMode
    // A former link's own navigation necessarily carried it; nothing after may.
    for (const request of legacy ? requests.slice(1) : requests) {
      expect(request.url()).not.toContain(token);
      if (!legacy) expect((await request.allHeaders()).referer ?? "").not.toContain(token);
    }
    expect(await storageText(page)).not.toContain(token);
    // Landing alone never runs a final mutation.
    const finals = requests.filter((r) => /\/capabilities\/(reset\/confirm|verify_email\/confirm|sender_confirmation\/confirm|gift\/claim|invite\/accept|signin\/exchange)$|\/auth\/reset-password$/.test(r.url()));
    expect(finals).toEqual([]);
  });
}

test("a reload has no volatile authority and shows the lost-memory copy", async ({ page }) => {
  const url = fixtures.landings.report;
  test.skip(!url, "no report fixture");
  await page.goto(url.replace(/^https?:\/\/[^/]+/, ""));
  await expect.poll(() => page.url()).not.toContain("#");
  await page.reload();
  await expect(page.getByText(LOST)).toBeVisible();
});

test("a lost open response retries explicitly from the same memory owner", async ({ page }) => {
  const url = fixtures.landings.report;
  test.skip(!url, "no report fixture");
  let dropped = false;
  await page.route(`${API}/capabilities/open`, async (route) => {
    if (dropped) return route.continue();
    dropped = true;
    await route.fetch(); // the server mints a nonconsuming handle …
    await route.abort("failed"); // … whose answer never arrives
  });
  await page.goto(url.replace(/^https?:\/\/[^/]+/, ""));
  const retry = page.getByRole("button", { name: /Try again|Retry/ });
  await expect(retry).toBeEnabled();
  await page.unroute(`${API}/capabilities/open`);
  await retry.click();
  await expect(page.getByText(LOST)).toHaveCount(0);
  expect(await storageText(page)).not.toContain(tokenOf(url));
});

test("a former path link is captured and normalised to its tokenless route", async ({ page }) => {
  const url = fixtures.landings.document;
  test.skip(!url, "no document fixture");
  const token = tokenOf(url);
  const requests = record(page);
  await page.goto(`/s/${token}`);
  await expect.poll(() => new URL(page.url()).pathname).toBe("/share");
  for (const request of requests.slice(1)) expect(request.url()).not.toContain(token);
});
