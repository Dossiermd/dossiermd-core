import { expect, test, type Page } from "@playwright/test";
import { registerFreshUser, signIn } from "./helpers";

// Issue 1: skipping the first-run card on an empty Medications page used to
// swap it for a second blurred overlay with the same copy. Skipping dismisses: what remains is
// the one compact empty state, and it stays that way after a reload (the skip is persisted).

async function expectPlainEmptyState(page: Page) {
  await expect(page.getByRole("heading", { name: "No medications yet" })).toHaveCount(1);
  await expect(page.getByRole("heading", { name: "No medications yet" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Skip for now" })).toHaveCount(0);
  await expect(page.getByText("like the preview behind this")).toHaveCount(0);
}

test("skipping the first-run card leaves one plain empty state, also after a reload", async ({
  page,
  request,
}) => {
  const user = await registerFreshUser(request);
  await signIn(page, user);

  await page.goto("/medications");
  await expect(page.getByRole("heading", { name: "Add your current medications" })).toBeVisible();
  // The first-run copy is on screen now, so its absence below is a real observation.
  await expect(page.getByText("like the preview behind this")).toBeVisible();
  await page.getByRole("button", { name: "Skip for now" }).click();
  await expectPlainEmptyState(page);

  await page.reload();
  await expectPlainEmptyState(page);
});
