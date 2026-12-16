import { expect, test, type Page } from "@playwright/test";
import { registerFreshUser, signIn, type FreshUser } from "./helpers";

// A relative is captured deliberately — the person first, then
// their hereditary condition with a typed age at onset — and inspecting that relative from
// family history never changes whose family history it is, through reload and both kinds of
// Back. Fictional people only: Alex (the account) and Tom (their father).

const header = (page: Page) => page.getByRole("button", { name: "Switch person and account menu" });

async function captureTom(page: Page, failConditionOnce: boolean) {
  await page.getByRole("button", { name: "Add a relative" }).click();
  const relative = page.getByRole("dialog", { name: "Add a relative" });
  await relative.getByLabel("Name").fill("Tom");
  await expect(relative.getByLabel("Relationship")).toHaveValue("");
  await relative.getByLabel("Relationship").selectOption("Father");
  await expect(relative.getByText("Tom will be added as your father")).toBeVisible();
  await relative.getByRole("tab", { name: "Unknown" }).click();
  const ack = relative.getByRole("checkbox", { name: /recording health information about another person/ });
  if (await ack.count()) await ack.check();
  await relative.getByRole("button", { name: "Save relative" }).click();

  const condition = page.getByRole("dialog", { name: "Add a condition for Tom" });
  await expect(condition).toBeVisible();
  await expect(condition.getByRole("switch", { name: "Relevant to blood relatives" })).toHaveAttribute("aria-checked", "true");
  await condition.getByRole("combobox", { name: "Condition" }).fill("Glaucoma");
  await condition.getByRole("radiogroup", { name: "Age at onset" }).getByRole("radio", { name: "Approximate age" }).click();
  await condition.getByLabel("Age in years").fill("42");

  if (failConditionOnce) {
    let failed = false;
    await page.route("**/families/*/records", async (route) => {
      if (route.request().method() === "POST" && !failed) {
        failed = true;
        await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: "Service unavailable" }) });
        return;
      }
      await route.continue();
    });
  }
  await condition.getByRole("button", { name: "Save record" }).click();
  if (failConditionOnce) {
    await expect(condition.getByText("Relative saved. The condition wasn't saved. Try again.")).toBeVisible();
    await condition.getByRole("button", { name: "Retry" }).click();
  }
  await expect(condition).toBeHidden();
}

async function expectHeaderShows(page: Page, user: FreshUser) {
  await expect(header(page)).toContainText(user.displayName);
}

test("a captured relative opens in context and every way back keeps the subject", async ({ page, request }) => {
  const alex = await registerFreshUser(request, "Alex E2E");
  await signIn(page, alex);

  await page.goto("/family-history");
  await expect(page).toHaveURL(new RegExp(`/family-history\\?member=${alex.selfMemberId}$`));
  await captureTom(page, true);

  const row = page.getByRole("link", { name: /Glaucoma/ });
  await expect(row).toContainText("Onset around age 42");
  await row.click();
  await expect(page).toHaveURL(new RegExp(`/people/[A-Za-z0-9-]+\\?historySubject=${alex.selfMemberId}$`));
  await expect(page.getByRole("heading", { name: "Tom" })).toBeVisible();
  await expectHeaderShows(page, alex);

  await page.reload();
  const back = page.getByRole("link", { name: "Back to Alex E2E's family history" });
  await expect(back).toBeVisible();
  await expectHeaderShows(page, alex);

  await back.click();
  await expect(page).toHaveURL(new RegExp(`/family-history\\?member=${alex.selfMemberId}$`));
  await expectHeaderShows(page, alex);

  await page.goBack();
  await expect(page.getByRole("heading", { name: "Tom" })).toBeVisible();
  await page.goBack();
  await expect(page).toHaveURL(new RegExp(`/family-history\\?member=${alex.selfMemberId}$`));
  await expectHeaderShows(page, alex);
});
