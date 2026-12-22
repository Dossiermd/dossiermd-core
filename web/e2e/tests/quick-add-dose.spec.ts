import { expect, test, type Page, type Request } from "@playwright/test";
import { quickAdd, registerFreshUser, signIn } from "./helpers";

// Issue 4: quick add's "Log a dose" was a free-text logger that never touched
// the tracked regimen. It now logs a dose of something the person already tracks (counting
// toward today's progress), and its "Add a new medication" link goes to the add flow on the
// person's Medications page instead of a second add form.
//
// The browser clock follows the real date (`new Date()`): the API counts "today" on its own UTC
// clock, so a clock pinned to a past date logs doses on a day the server no longer counts
// ("0 of 1 today" instead of "1 of 1 today").

test("quick add logs a dose of a tracked medication, adding one first when there is none", async ({
  page,
  request,
}) => {
  const user = await registerFreshUser(request);
  const me = user.displayName;
  await page.clock.setFixedTime(new Date());
  await signIn(page, user);

  await quickAdd(page, "Log a dose");
  const logDose = page.getByRole("dialog", { name: "Log a dose" });
  await expect(logDose.getByText(`Nothing tracked for ${me} yet`)).toBeVisible();
  const launcher = await countReturns(page, "Quick add");
  const writes = countWrites(page);
  await logDose.getByRole("button", { name: "Add a new medication" }).click();

  await expect(page).toHaveURL((url) => url.pathname === `/medications/${user.selfMemberId}`);
  const add = page.getByRole("dialog", { name: "Add medication" });
  await expect(add).toBeVisible();
  await expect(launcher).toHaveAttribute("data-focus-returns", "0");
  await add.getByRole("tab", { name: "Custom" }).click();
  await add.getByLabel("Name", { exact: true }).fill("E2E Aspirin");
  await add.getByRole("checkbox", { name: "Dose not known" }).check();
  // A new item's schedule is every day at one time — the "daily" this journey needs.
  const everyDay = add.getByRole("group", { name: "How often" }).getByRole("button", {
    name: "Every day",
  });
  await expect(everyDay).toHaveAttribute("aria-pressed", "true");
  await expect(add.getByLabel(/^Time \d+$/)).toHaveCount(1);
  await add.getByRole("button", { name: "Add medication", exact: true }).click();
  await expect(add).toBeHidden();
  await expect(launcher).toBeFocused();
  await expect(launcher).toHaveAttribute("data-focus-returns", "1");
  expect(writes).toEqual({ creates: 1, doses: 0 });

  await quickAdd(page, "Log a dose");
  await expect(logDose.getByRole("radio", { name: /E2E Aspirin/ })).toContainText("0 of 1 today");
  await logDose.getByRole("radio", { name: /E2E Aspirin/ }).click();
  await logDose.getByRole("button", { name: "Log dose", exact: true }).click();
  await expect(page.getByRole("listitem").filter({ hasText: `Logged E2E Aspirin for ${me}` }))
    .toBeVisible();
  await expect(logDose).toBeHidden();

  // The stack card counts it toward today…
  await expect(page.getByText("1/1 today", { exact: true })).toBeVisible();
  // …and so does the tracked-dose picker the next time it opens.
  await quickAdd(page, "Log a dose");
  await expect(logDose.getByRole("radio", { name: /E2E Aspirin/ })).toContainText("1 of 1 today");
});


async function openDose(page: Page, source: "Quick add" | "Search or jump to") {
  if (source === "Quick add") await quickAdd(page, "Log a dose");
  else {
    await page.getByRole("button", { name: source, exact: true }).click();
    await page.getByRole("dialog", { name: source }).getByRole("button", { name: "Log a dose", exact: true }).click();
  }
  await expect(page.getByRole("dialog", { name: "Log a dose", exact: true })).toBeVisible();
}
async function countReturns(page: Page, source: string) {
  // The modal hides its launcher from the accessibility tree until the final close.
  const launcher = page.getByRole("button", { name: source, exact: true, includeHidden: true });
  await launcher.evaluate(node => {
    node.dataset.focusReturns = "0";
    node.addEventListener("focus", () => { node.dataset.focusReturns = String(Number(node.dataset.focusReturns) + 1); });
  });
  return launcher;
}
// Writes the server answered. A 428 is the server asking for a fresh vault grant before it writes
// anything (`grantRetryCode` in src/lib/api.ts): the client re-sends that request once with the
// same Idempotency-Key, so the refused attempt is not a second write. Lost answers still count.
function countWrites(page: Page) {
  const counts = { creates: 0, doses: 0 };
  const count = (req: Request) => {
    if (req.method() !== "POST") return;
    if (/\/supplements$/.test(new URL(req.url()).pathname)) counts.creates++;
    if (/\/supplements\/[^/]+\/log$/.test(new URL(req.url()).pathname)) counts.doses++;
  };
  page.on("response", res => { if (res.status() !== 428) count(res.request()); });
  page.on("requestfailed", count);
  return counts;
}
for (const source of ["Quick add", "Search or jump to"] as const) {
  for (const kind of ["medication", "supplement"] as const) {
    for (const closeWith of ["Escape", "Close"] as const) {
      test(`${source} dose to ${kind}: only final ${closeWith} restores focus`, async ({ page, request }) => {
        const user = await registerFreshUser(request);
        await page.clock.setFixedTime(new Date());
        await signIn(page, user); const writes = countWrites(page);
        await openDose(page, source); const launcher = await countReturns(page, source);
        await page.getByRole("dialog", { name: "Log a dose", exact: true }).getByRole("button", { name: `Add a new ${kind}`, exact: true }).click();
        const editor = page.getByRole("dialog", { name: `Add ${kind}`, exact: true });
        await expect(editor).toBeVisible();
        await expect(launcher).toHaveAttribute("data-focus-returns", "0");
        await expect.poll(() => editor.evaluate(node => node.contains(document.activeElement))).toBe(true);
        if (closeWith === "Escape") await page.keyboard.press("Escape");
        else await editor.getByRole("button", { name: "Close", exact: true }).click();
        await expect(editor).toBeHidden(); await expect(launcher).toBeFocused();
        await expect(launcher).toHaveAttribute("data-focus-returns", "1");
        expect(writes).toEqual({ creates: 0, doses: 0 });
      });
    }
    test(`${source} dose to ${kind}: a single create restores focus`, async ({ page, request }) => {
      const user = await registerFreshUser(request);
      await page.clock.setFixedTime(new Date());
      await signIn(page, user); const writes = countWrites(page);
      await openDose(page, source); const launcher = await countReturns(page, source);
      await page.getByRole("dialog", { name: "Log a dose", exact: true }).getByRole("button", { name: `Add a new ${kind}`, exact: true }).click();
      const editor = page.getByRole("dialog", { name: `Add ${kind}`, exact: true });
      await expect(editor).toBeVisible(); await expect(launcher).toHaveAttribute("data-focus-returns", "0");
      await editor.getByRole("tab", { name: "Custom" }).click();
      await editor.getByLabel("Name", { exact: true }).fill(`Fictional ${kind}`);
      await editor.getByRole("checkbox", { name: "Dose not known" }).check();
      await editor.getByRole("button", { name: `Add ${kind}`, exact: true }).click();
      await expect(editor).toBeHidden(); await expect(launcher).toBeFocused();
      await expect(launcher).toHaveAttribute("data-focus-returns", "1");
      expect(writes).toEqual({ creates: 1, doses: 0 });
    });
    test(`${source} dose to ${kind}: detached launcher uses destination h1`, async ({ page, request }) => {
      const user = await registerFreshUser(request);
      await page.clock.setFixedTime(new Date());
      await signIn(page, user); await openDose(page, source);
      const launcher = await countReturns(page, source);
      await page.getByRole("dialog", { name: "Log a dose", exact: true }).getByRole("button", { name: `Add a new ${kind}`, exact: true }).click();
      await expect(page.getByRole("dialog", { name: `Add ${kind}`, exact: true })).toBeVisible();
      await launcher.evaluate(node => node.remove());
      await page.keyboard.press("Escape");
      await expect(page.getByRole("heading", { level: 1, name: kind === "medication" ? "Medications" : "Supplements", exact: true })).toBeFocused();
    });
  }
}
