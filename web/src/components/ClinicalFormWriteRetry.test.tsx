import { afterEach, beforeEach, expect, it, vi } from "vitest";
vi.unmock("@/lib/api");
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { establishSession } from "@/lib/browserSession.apiTestSupport";
import { sessionEpoch } from "@/lib/api";
import { createRetryCases } from "@/test/createRetryCases";
vi.mock("@/providers/AuthProvider", async () => ({ ...await vi.importActual<typeof import("@/providers/AuthProvider")>("@/providers/AuthProvider"), useAuth: () => ({ user: { id: "u1", country: "GB", unit_system: "metric", onboarding: { immunizations: "done" } } }) }));
vi.unmock("sonner");

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  await establishSession({ access_token: "fictional-access" });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers(); localStorage.clear(); });

const forms = createRetryCases.filter(s => /ProviderDialog:createCareProvider|genetics-create|CycleDialog:createTreatmentCycle|PolicyDialog:createInsurancePolicy|ClaimDialog:createInsuranceClaim|ExpenseDialog:createMedicalExpense|AddLabPanelDialog:createLabPanel|TakeAssessmentBody:createAssessment|StartPregnancy:createPregnancy|RecordDoseCard:createImmunization|NewHubDialog:createHub|MeasurementsPage:createAnnotation/.test(s.id));
for (const site of forms) {
  for (const status of [403, 404, 409, 422, 429, 503]) it(`clinical/${site.id} retains the draft and identity after ${status}`, async () => {
    await site.mount(); await site.fill();
    const draft = site.submittedDraft(), epoch = sessionEpoch();
    site.failNext!(status); await site.submit();
    const alert = await screen.findByRole("alert");
    expect(site.submittedDraft()).toEqual(draft);
    expect(site.savedCount()).toBe(0);
    expect(sessionEpoch()).toBe(epoch);
    expect(document.querySelector(`[aria-describedby="${alert.id}"]`)).not.toBeNull();
    if (status === 404 || status === 409) {
      expect(alert.textContent).toContain("Check your saved history");
      expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "Start a new entry" }));
      fireEvent.click(await screen.findByRole("button", { name: "Start new entry" }));
      expect(site.wire()).toHaveLength(1);
    } else {
      // A 422 unlocked the fields: the form's own button sends them, and no Retry of the old body.
      if (status === 422) {
        expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
        await site.submit();
        await waitFor(() => expect(site.wire()).toHaveLength(2));
      } else await site.retry();
      expect(site.wire()[1]).toEqual(site.wire()[0]);
      expect(site.savedCount()).toBe(1);
    }
  });
  it(`clinical/${site.id} keeps an ambiguous draft locked after a later 422`, async () => {
    await site.mount(); await site.fill(); site.lossAfterCommit(); await site.submit();
    await screen.findByRole("alert"); site.failNext!(422);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(site.wire()).toHaveLength(2));
    expect((await screen.findByRole("alert")).textContent).toContain("couldn't confirm");
    const controls = Array.from((document.querySelector('[role="dialog"]') ?? document).querySelectorAll<HTMLInputElement>('input:not([type="hidden"]), textarea, select'));
    expect(controls.length).toBeGreaterThan(0);
    expect(controls.every(c => c.matches(":disabled"))).toBe(true);
    expect(site.wire()[1]).toEqual(site.wire()[0]);
  });
}
it("clinical/genetics preserves the private original subject on Retry", async () => {
  const site = createRetryCases.find(s => s.id === "web/genetics-create")!;
  await site.mount(); await site.fill(); site.lossAfterCommit(); await site.submit();
  await screen.findByRole("alert"); await site.changeLiveContext(); await site.retry();
  expect(JSON.parse(site.wire()[1].body)).toMatchObject({ member_id: "m1", exclude_from_processing: true });
  expect(site.wire()[1]).toEqual(site.wire()[0]); expect(site.savedCount()).toBe(1);
});

for (const name of ["RecordDoseCard:createImmunization", "StartPregnancy:createPregnancy"]) {
  it(`clinical/${name} preserves recovery when a background read fails`, async () => {
    const site = forms.find(s => s.id.includes(name))!;
    await site.mount(); await site.fill(); site.lossAfterCommit(); await site.submit();
    await screen.findByText(/couldn't confirm/);
    await site.failReadAndRefresh!();
    expect(await screen.findByRole("button", { name: "Retry" })).toBeTruthy();
    await site.retry(); expect(site.wire()[1]).toEqual(site.wire()[0]); expect(site.savedCount()).toBe(1);
  });
}
for (const site of forms) it(`clinical/${site.id} corrects a definite 422 without rotating the attempt`, async () => {
  await site.mount(); await site.fill(); site.failNext!(422); await site.submit();
  await screen.findByRole("alert");
  const scope = document.querySelector('[role="dialog"]') ?? document;
  const field = Array.from(scope.querySelectorAll<HTMLInputElement>('textarea, input[type="text"], input:not([type])'))
    .find(el => !el.matches(':disabled') && !el.readOnly && el.type !== "hidden" && !el.inputMode.includes("decimal") && !/date|time|dose|value/i.test(el.id));
  expect(field, site.id).toBeDefined();
  fireEvent.change(field!, { target: { value: "Corrected fictional detail" } });
  vi.setSystemTime(new Date("2026-10-16T12:05:00Z"));
  const button = Array.from(scope.querySelectorAll<HTMLButtonElement>('button'))
    .find(b => !b.disabled && /^(Add (provider|variant|treatment|policy|claim|expense|note)|Save( results| assessment)?|Add|Record dose|Create hub|Make hub|New hub|Start tracking)$/.test(b.textContent ?? ""));
  expect(button, site.id).toBeDefined(); fireEvent.click(button!);
  await waitFor(() => expect(site.wire()).toHaveLength(2));
  expect(site.wire()[1].key).toBe(site.wire()[0].key);
  expect(site.wire()[1].body).not.toBe(site.wire()[0].body);
  expect(site.savedCount()).toBe(1);
});

it.each(["ProviderDialog:createCareProvider", "PolicyDialog:createInsurancePolicy"])("clinical/%s keeps a family-wide null subject", async name => {
  const site = forms.find(s => s.id.includes(name))!;
  await site.mount(); await site.fill(); site.lossAfterCommit(); await site.submit();
  await screen.findByText(/couldn't confirm/); await site.changeLiveContext(); await site.retry();
  expect(JSON.parse(site.wire()[1].body).member_id).toBeNull();
  expect(site.wire()[1]).toEqual(site.wire()[0]);
});

it("clinical/lab preserves private analytes and decimal precision on Retry", async () => {
  const site = forms.find(s => s.id.includes("AddLabPanelDialog:createLabPanel"))!;
  await site.mount(); await site.fill();
  fireEvent.change(screen.getByLabelText("Synthetic value"), { target: { value: "0.0000001" } });
  fireEvent.click(screen.getByRole("switch", { name: /^Keep private/ }));
  site.lossAfterCommit(); await site.submit(); await screen.findByText(/couldn't confirm/);
  await site.changeLiveContext(); await site.retry();
  expect(site.wire()[1]).toEqual(site.wire()[0]);
  expect(JSON.parse(site.wire()[1].body)).toMatchObject({ exclude_from_processing: true, results: [{ analyte: "synthetic", value: 0.0000001 }] });
});

it.each(["ClaimDialog:createInsuranceClaim", "ExpenseDialog:createMedicalExpense"])("clinical/%s preserves a selected policy across parent updates", async name => {
  const site = forms.find(s => s.id.includes(name))!;
  await site.mount(); await site.fill();
  fireEvent.change(screen.getByLabelText("Policy"), { target: { value: "p1" } });
  site.lossAfterCommit(); await site.submit(); await screen.findByText(/couldn't confirm/);
  await site.changeLiveContext(); await site.retry();
  expect(JSON.parse(site.wire()[1].body).policy_id).toBe("p1");
  expect(site.wire()[1]).toEqual(site.wire()[0]);
});

// TWIN: Android TreatmentActionRetryTest / iOS CreateFormWriteRetryTests claim lock regression.
it.each([
  ["ClaimDialog:createInsuranceClaim", ["Service date", "Status", "Policy", "Billed"]],
  ["CycleDialog:createTreatmentCycle", ["Started on", "Status", "Cycle length (days)"]],
] as const)("clinical/%s locks dates, selectors and amounts after response loss", async (name, labels) => {
  const site = forms.find(s => s.id.includes(name))!;
  await site.mount(); await site.fill(); site.lossAfterCommit(); await site.submit();
  await screen.findByRole("button", { name: "Retry" });
  for (const label of labels) expect(screen.getByLabelText(label).matches(":disabled")).toBe(true);
  await site.retry();
  expect(site.wire()[1]).toEqual(site.wire()[0]);
  expect(site.savedCount()).toBe(1);
});

// The empty → populated create-owner lifetime regression.
for (const name of ["ProviderDialog:createCareProvider", "genetics-create", "CycleDialog:createTreatmentCycle", "PolicyDialog:createInsurancePolicy", "ClaimDialog:createInsuranceClaim", "ExpenseDialog:createMedicalExpense"]) {
  it(`clinical/${name} keeps one create owner through a background list update`, async () => {
    const site = forms.find(s => s.id.includes(name))!;
    await site.mount(); await site.fill();
    site.lossAfterCommit(); await site.submit();
    await screen.findByRole("button", { name: "Retry" });
    const draft = site.submittedDraft();
    await site.showSavedAndRefresh!();
    expect(await screen.findByRole("button", { name: "Retry" })).toBeTruthy();
    expect(site.submittedDraft()).toEqual(draft);
    await site.retry();
    expect(site.wire()[1]).toEqual(site.wire()[0]);
    expect(site.savedCount()).toBe(1);
  });
}
