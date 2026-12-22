import { afterEach, beforeEach, expect, it, vi } from "vitest";
vi.unmock("@/lib/api");
import { cleanup, fireEvent, screen } from "@testing-library/react";
import { establishSession } from "@/lib/browserSession.apiTestSupport";
import { createRetryCases } from "@/test/createRetryCases";
import { click, createRenderedCase, familyPath, input } from "@/test/createRetrySupport";
import { AddFoodDialog } from "./AddFoodDialog";
import { AddSupplementDialog } from "./AddSupplementDialog";
vi.mock("@/providers/AuthProvider", async original => ({
  ...await original<typeof import("@/providers/AuthProvider")>(),
  useAuth: () => ({ user: { id: "u1", country: "GB", onboarding: {} } }),
}));
beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  await establishSession({ access_token: "fictional-access" });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers(); localStorage.clear(); });

for (const [suffix, activeTab] of [
  ["AddFoodDialog:logFood:1", "Search"], ["AddFoodDialog:logFoodBatch:1", "Estimate"],
  ["CustomTab:createCustomFood:1", "Custom"], ["SaveMealForm:createMealPreset:1", "Saved"],
  ["SearchTab:addSupplement:1", "Search"], ["CustomTab:createCustomSupplement:1", "Custom"],
] as const) it(`${suffix} retains its attempt across tab and sheet presentation`, async () => {
  const site = createRetryCases.find((c) => c.id.endsWith(suffix))!;
  await site.mount(); await site.fill(); const values = () => JSON.stringify(site.submittedDraft()).replace(/"id":"_r_[^"]+"/g, '"id":"generated"'); const draft = values();
  site.lossAfterCommit(); await site.submit(); await screen.findByRole("alert");
  // Navigation is allowed; the owner remains mounted above the tab/sheet presentation.
  for (const tab of [activeTab === "Search" ? "Custom" : "Search", activeTab]) {
    fireEvent.mouseDown(screen.getByRole("tab", { name: tab }), { button: 0, ctrlKey: false });
    fireEvent.click(screen.getByRole("tab", { name: tab }));
  }
  expect(values()).toEqual(draft);
  expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  await site.changeLiveContext(); await site.retry();
  expect(site.wire()[1]).toEqual(site.wire()[0]); expect(site.savedCount()).toBe(1);
});

for (const kind of ["food", "supplement"] as const) it(`${kind}: confirmed catalogue parent is not recreated after the child response is lost`, async () => {
  const food = kind === "food";
  const catalogRoute = `POST ${familyPath}/${food ? "food-catalog" : "supplement-catalog"}`;
  const site = createRenderedCase({
    id: `composed-${kind}`, group: "tracking", path: `${familyPath}/${food ? "food-entries" : "supplements"}`,
    reads: { [`${familyPath}/food-catalog`]: [], [`${familyPath}/supplement-catalog`]: [], [`${familyPath}/meal-presets`]: [],
      [`${familyPath}/food-estimate/status`]: { photo: false }, [`${familyPath}/food-entries`]: [] },
    responses: { [catalogRoute]: { id: "confirmed-parent" } }, expectedAuxiliaryWrites: { [catalogRoute]: 1 },
    view: () => food ? <AddFoodDialog familyId="f1" memberId="m1" loggedOn="2026-10-16" />
      : <AddSupplementDialog familyId="f1" memberId="m1" open hideTrigger />,
    async fill() {
      if (food) await click("Add food");
      fireEvent.mouseDown(screen.getByRole("tab", { name: "Custom" }), { button: 0, ctrlKey: false });
      fireEvent.click(screen.getByRole("tab", { name: "Custom" }));
      input(food ? "Food name" : "Name", "Fictional custom entry");
      if (food) input("Calories (kcal)", "210"); else { input("Dose", "1.5"); input("Dose unit", "mg"); }
      fireEvent.click(screen.getByRole("checkbox", { name: food ? "Save to my foods for next time" : "Save to my supplements for next time" }));
    },
    submit: () => click(food ? "Add to diary" : "Add supplement"),
  });
  await site.mount(); await site.fill(); site.lossAfterCommit(); await site.submit();
  await screen.findByRole("alert");
  const field = screen.getByLabelText(food ? "Food name" : "Name");
  expect(field.matches(":disabled")).toBe(true);
  vi.setSystemTime(new Date("2026-10-17T12:00:00Z"));
  await site.retry(); expect(site.wire()[1]).toEqual(site.wire()[0]); expect(site.savedCount()).toBe(1);
});

it("journal keeps the original PUT when its committed day arrives in a background read", async () => {
  const site = createRetryCases.find((c) => c.id.includes("EntryEditor:putJournalEntry"))!;
  await site.mount(); await site.fill(); const draft = site.submittedDraft();
  site.lossAfterCommit(); await site.submit(); await screen.findByRole("alert");
  await site.showSavedAndRefresh!();
  expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  expect(site.submittedDraft()).toEqual(draft);
  await site.retry(); expect(site.wire()[1]).toEqual(site.wire()[0]);
});
