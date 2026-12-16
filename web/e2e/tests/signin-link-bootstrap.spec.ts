import { test, expect } from "@playwright/test";

// Run against the BUILT SPA (E2E_BASE_URL), not Vite's dev module loader.
// Synthetic transport only: this is URL/history/referrer evidence, not mail delivery.
test("owner fragment reaches only the explicit exchange POST body", async ({ page }) => {
  const sentinel = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA";
  const observed: { url: string; headers: Record<string, string>; body: string | null }[] = [];
  await page.addInitScript(() => {
    const records: unknown[] = [];
    Object.assign(window, { __ownerHistory: records });
    for (const method of ["pushState", "replaceState"] as const) {
      const original = history[method].bind(history);
      history[method] = (...args: Parameters<History[typeof method]>) => { records.push(args); return original(...args); };
    }
  });
  page.on("request", request => observed.push({ url: request.url(), headers: request.headers(), body: request.postData() }));
  await page.route("**/auth/signin-link/exchange", route => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ attempt_grant: "BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBA", expires_in: 300 }) }));
  await page.goto(`/signin-link#token=${sentinel}`);
  await expect(page.getByRole("heading", { name: "Use your sign-in link" })).toBeVisible();
  expect(page.url()).not.toContain(sentinel);
  expect(observed.some(row => row.body?.includes(sentinel))).toBe(false);
  await page.getByLabel("Email", { exact: true }).fill("owner-bootstrap@example.com");
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await expect(page).toHaveURL(/\/login$/);
  expect(observed.filter(row => row.body?.includes(sentinel))).toHaveLength(1);
  expect(observed.find(row => row.body?.includes(sentinel))!.url).toMatch(/\/auth\/signin-link\/exchange$/);
  for (const row of observed) {
    expect(row.url).not.toContain(sentinel);
    expect(JSON.stringify(row.headers)).not.toContain(sentinel);
  }
  expect(await page.evaluate(() => JSON.stringify({ referrer: document.referrer, state: history.state, calls: (window as unknown as { __ownerHistory: unknown[] }).__ownerHistory }))).not.toContain(sentinel);
  expect(await page.evaluate(() => JSON.stringify({ local: { ...localStorage }, session: { ...sessionStorage } }))).not.toMatch(/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA|BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBA/);
});
