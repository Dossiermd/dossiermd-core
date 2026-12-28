import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resolvedTimeZone, type DoseSchedule } from "@/lib/doseSchedule";
import type { Supplement, SupplementCatalogItem } from "@/lib/types";
import { DECIMAL_HINT, formatDecimalInput, setUserTimeZone, today } from "@/lib/utils";
import { MICRONUTRIENT_KEYS, NUTRIENT_LABELS } from "@/lib/nutrition";
import { INVALID_DECIMAL_FORMS, VALID_DECIMAL_FORMS } from "@/test/decimalForms";
import { toast } from "sonner";
import { ApiError } from "@/lib/api";
import { AddSupplementDialog, type SupplementCreateBody, type SupplementUpdateBody } from "./AddSupplementDialog";

// The add/edit regimen dialog writes the dose schedule through the canonical
// DoseScheduleEditor: these tests read the request body the dialog sends, not just the DOM.

const state = vi.hoisted(() => ({
  addSupplement: vi.fn(),
  updateSupplement: vi.fn(),
  searchSupplementCatalog: vi.fn(),
  createCustomSupplement: vi.fn(),
  unitUsage: vi.fn(),
}));

vi.mock("@/lib/api", () => ({
  sessionEpoch: () => 0, LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared",
  ApiError: class ApiError extends Error {
    status: number; detail?: unknown; isApiResponse: boolean;
    constructor(status = 0, message = "", detail?: unknown, isApiResponse = false) { super(message); this.status = status; this.detail = detail; this.isApiResponse = isApiResponse; }
  },
  api: {
    addSupplement: state.addSupplement,
    updateSupplement: state.updateSupplement,
    searchSupplementCatalog: state.searchSupplementCatalog,
    createCustomSupplement: state.createCustomSupplement,
    unitUsage: state.unitUsage,
  },
}));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));

const schedule = (patch: Partial<DoseSchedule>): DoseSchedule => ({
  pattern: "daily",
  every: 1,
  weekdays: [],
  month_day: null,
  cycle_on: null,
  cycle_off: null,
  anchor_date: "2026-09-07",
  slots: [{ time: null, label: null }],
  remind: false,
  tz: null,
  ...patch,
});

const supplement = (patch: Partial<Supplement>): Supplement => ({
  id: "supp-1",
  member_id: "person-1",
  active: true,
  frequency: "daily",
  schedule: schedule({}),
  due_today: true,
  is_course: false,
  course_complete: false,
  days_remaining: null,
  started_on: "2026-09-07",
  ended_on: null,
  name: "Metformin",
  brand: null,
  dose: 500,
  dose_unit: "mg",
  form: null,
  timing: null,
  intake_timing: null,
  kind: "medication",
  route: null,
  prescriber: null,
  source_url: null,
  notes: null,
  storage: null,
  nutrients: {},
  supplement_class: null,
  code_system: null,
  unii_code: null,
  unii_display: null,
  exclude_from_processing: false,
  taken_today: false,
  doses_today: 0,
  target_per_day: 1,
  adherence_30d: null,
  reminder_event_id: null,
  reminder_times: [],
  ...patch,
});

// A weekly item written before schedules existed, on the Saturday it was anchored to.
const saturdays = supplement({
  frequency: "weekly",
  schedule: schedule({ pattern: "weekdays", weekdays: [5] }),
});

const magnesium: SupplementCatalogItem = {
  id: "cat-1",
  name: "Magnesium",
  default_dose: 200,
  default_unit: "mg",
  form: "tablet",
  category: null,
  unii: null,
  source: "seed",
  is_custom: false,
};

function wrap(ui: ReactNode) {
  const queryClient = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}

const openEdit = (s: Supplement) =>
  wrap(
    <AddSupplementDialog
      familyId="family-1"
      memberId="person-1"
      supplement={s}
      open
      onOpenChange={() => {}}
    />,
  );

const openAdd = (kind: "medication" | "supplement") =>
  wrap(
    <AddSupplementDialog
      familyId="family-1"
      memberId="person-1"
      kind={kind}
      open
      onOpenChange={() => {}}
    />,
  );

const pressed = (el: HTMLElement) => el.getAttribute("aria-pressed");

// "Dose not known", for a case that isn't about the dose.
const noDose = () => fireEvent.click(screen.getByRole("checkbox", { name: "Dose not known" }));

// The request body: addSupplement(familyId, body) · updateSupplement(familyId, id, body).
const createBody = () => state.addSupplement.mock.calls[0][1];
const updateBody = () => state.updateSupplement.mock.calls[0][2];

beforeEach(() => {
  state.addSupplement.mockReset().mockResolvedValue({});
  state.updateSupplement.mockReset().mockResolvedValue({});
  state.searchSupplementCatalog.mockReset().mockResolvedValue({ items: [], scope: "full" as const });
  state.createCustomSupplement.mockReset().mockResolvedValue({});
  state.unitUsage.mockReset().mockResolvedValue({ default_private: false });
});

// The "Save to my supplements" parent. TWIN: AddFoodDialog.test.tsx,
// Android SupplementCatalogParentRetryTest, iOS SupplementCatalogParentRetryTests.
describe("custom regimen catalogue parent", () => {
  const parentKey = (n: number) => (state.createCustomSupplement.mock.calls[n][2] as { idempotencyKey?: string }).idempotencyKey;
  const entryKey = (n: number) => (state.addSupplement.mock.calls[n][2] as { idempotencyKey?: string }).idempotencyKey;
  let client: QueryClient;
  const dialog = (familyId: string, memberId = "person-1") => (
    <QueryClientProvider client={client}>
      <AddSupplementDialog familyId={familyId} memberId={memberId} kind="supplement" open onOpenChange={() => {}} />
    </QueryClientProvider>
  );
  async function start() {
    client = new QueryClient({ defaultOptions: { mutations: { retry: false }, queries: { retry: false } } });
    const view = render(dialog("family-1"));
    await userEvent.setup().click(screen.getByRole("tab", { name: "Custom" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Vitamin C" } });
    noDose();
    fireEvent.click(screen.getByRole("checkbox", { name: "Save to my supplements for next time" }));
    return view;
  }
  const add = () => screen.getByRole("button", { name: "Add supplement" }) as HTMLButtonElement;

  it("confirms the parent on success and never re-posts it for the same entry's Retry", async () => {
    state.createCustomSupplement.mockResolvedValue({ id: "item-1" });
    state.addSupplement.mockRejectedValueOnce(new Error("fixture connection lost")).mockResolvedValue({});
    await start();
    fireEvent.click(add());
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(state.addSupplement).toHaveBeenCalledTimes(2));
    expect(state.createCustomSupplement).toHaveBeenCalledTimes(1);
    expect(entryKey(1)).toBe(entryKey(0));
  });

  it("marks the parent refused on a definitive 4xx, so the next save mints a new parent key", async () => {
    state.createCustomSupplement.mockRejectedValueOnce(new ApiError(422, "Check the name", undefined, true)).mockResolvedValue({ id: "item-1" });
    await start();
    fireEvent.click(add());
    await waitFor(() => expect(state.createCustomSupplement).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(add().disabled).toBe(false));
    fireEvent.click(add());
    await waitFor(() => expect(state.createCustomSupplement).toHaveBeenCalledTimes(2));
    expect(parentKey(1)).not.toBe(parentKey(0));
  });

  it.each([["family", "family-2", "person-1"], ["person", "family-1", "person-2"]])(
    "a %s switch never reuses the previous parent key (F1 → F2: no 409, no replayed item)", async (_label, familyId, memberId) => {
      state.createCustomSupplement.mockResolvedValue({ id: "item-1" });
      // The regimen child's answer is lost: the F1 attempt stays unsettled with a confirmed parent.
      state.addSupplement.mockRejectedValueOnce(new Error("fixture connection lost")).mockResolvedValue({});
      const view = await start();
      fireEvent.click(add());
      await screen.findByRole("button", { name: "Retry" });
      view.rerender(dialog(familyId, memberId));
      await waitFor(() => expect(add().disabled).toBe(false));
      fireEvent.click(add());
      await waitFor(() => expect(state.createCustomSupplement).toHaveBeenCalledTimes(2));
      expect(state.createCustomSupplement.mock.calls[1][0]).toBe(familyId);
      expect(parentKey(1)).not.toBe(parentKey(0));
    });
});

// DECIMAL_FORM_CASE D07.dose
// DECIMAL_FORM_CASE D07.defaultDose
// DECIMAL_FORM_CASE D07.nutrients
describe("regimen decimal real saves", () => {
  const keys = ["protein_g", "fiber_g", ...MICRONUTRIENT_KEYS] as const;
  async function custom(kind: "medication" | "supplement") {
    openAdd(kind);
    await userEvent.setup().click(screen.getByRole("tab", { name: "Custom" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Vitamin C" } });
    fireEvent.change(screen.getByLabelText("Dose"), { target: { value: "1" } });
    fireEvent.change(screen.getByLabelText("Dose unit"), { target: { value: "mg" } });
    fireEvent.click(screen.getByRole("checkbox", { name: `Save to my ${kind}s for next time` }));
  }
  it("nutrient cases cover every rendered per-dose editor", async () => {
    await custom("supplement");
    const labels = Array.from(document.querySelectorAll("label")).map((label) => label.textContent).filter((text) => text?.endsWith(" per dose"));
    expect(new Set(labels)).toEqual(new Set(keys.map((key) => `${NUTRIENT_LABELS[key]} per dose`)));
  });
  it.each(["Dose", "Vitamin C per dose"])("keeps the validated %s snapshot while catalog saving is pending", async (label) => {
    let finishCatalog!: () => void;
    state.createCustomSupplement.mockImplementation(() => new Promise<{ id: string }>((resolve) => { finishCatalog = () => resolve({ id: "catalog-1" }); }));
    await custom("supplement");
    fireEvent.change(screen.getByLabelText("Dose"), { target: { value: "6,2" } });
    fireEvent.change(screen.getByLabelText("Vitamin C per dose"), { target: { value: "2,5" } });
    const field = screen.getByLabelText(label);
    fireEvent.click(screen.getByRole("button", { name: "Add supplement" }));
    await waitFor(() => expect(state.createCustomSupplement).toHaveBeenCalledOnce());
    // A pending side write must not let the later mutation read newly invalid form state.
    fireEvent.change(field, { target: { value: "1e3" } });
    await act(async () => { finishCatalog(); });
    await waitFor(() => expect(state.addSupplement).toHaveBeenCalledOnce());
    expect(createBody()).toMatchObject({ dose: 6.2, nutrients: { vitamin_c_mg: 2.5 } });
    expect(state.createCustomSupplement.mock.calls[0][1].default_dose).toBe(6.2);
  });
  // Twins: native DecimalMedicationForms suites' delayed catalog amount/unit regression.
  it.each(["medication", "supplement"] as const)("keeps the validated %s amount and unit together during catalog saving", async (kind) => {
    let finishCatalog!: () => void;
    state.createCustomSupplement.mockImplementation(() => new Promise<{ id: string }>((resolve) => { finishCatalog = () => resolve({ id: "catalog-1" }); }));
    await custom(kind);
    fireEvent.change(screen.getByLabelText("Dose"), { target: { value: "500" } });
    fireEvent.click(screen.getByRole("button", { name: `Add ${kind}` }));
    await waitFor(() => expect(state.createCustomSupplement).toHaveBeenCalledOnce());
    const amount = screen.getByLabelText("Dose");
    const unit = screen.getByLabelText("Dose unit");
    expect(amount.matches("fieldset:disabled *")).toBe(true);
    expect(unit.matches("fieldset:disabled *")).toBe(true);
    // Deliver queued edits even though the actual controls are disabled.
    fireEvent.change(amount, { target: { value: "0.5" } });
    fireEvent.change(unit, { target: { value: "g" } });
    expect(state.addSupplement).not.toHaveBeenCalled();
    await act(async () => { finishCatalog(); });
    await waitFor(() => expect(state.addSupplement).toHaveBeenCalledOnce());
    expect(createBody()).toMatchObject({ dose: 500, dose_unit: "mg", kind, member_id: "person-1" });
    expect(state.createCustomSupplement.mock.calls[0][1]).toMatchObject({ default_dose: 500, default_unit: "mg" });
  });
  for (const kind of ["medication", "supplement"] as const) {
    for (const mode of ["custom", "edit"] as const) {
      it.each(VALID_DECIMAL_FORMS)(`${kind} ${mode}: commaAndDotReachTheRealSave %j`, async (raw, expected) => {
        if (mode === "custom") await custom(kind);
        else openEdit(supplement({ kind, name: "Vitamin C" }));
        const field = screen.getByLabelText("Dose");
        fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field);
        expect(field).toHaveProperty("value", raw);
        expect(document.getElementById(field.getAttribute("aria-describedby")!)?.textContent).toBe(DECIMAL_HINT);
        if (kind === "supplement" && expected === 6.2) expect(screen.getByText("6.2 mg Vitamin C")).toBeTruthy();
        fireEvent.click(screen.getByRole("button", { name: mode === "custom" ? `Add ${kind}` : "Save changes" }));
        await waitFor(() => expect(mode === "custom" ? state.addSupplement : state.updateSupplement).toHaveBeenCalledTimes(1));
        expect((mode === "custom" ? createBody() : updateBody()).dose).toBe(expected);
        if (mode === "custom") {
          expect(state.createCustomSupplement).toHaveBeenCalledTimes(1);
          expect(state.createCustomSupplement.mock.calls[0][1].default_dose).toBe(expected);
          expect(createBody()).toMatchObject({ member_id: "person-1", kind, dose_unit: "mg" });
        } else expect(updateBody()).not.toHaveProperty("supplement_class");
      });
      it(`${kind} ${mode}: malformedNonblankBlocksTheRealSave`, async () => {
        if (mode === "custom") await custom(kind);
        else openEdit(supplement({ kind, name: "Vitamin C" }));
        const field = screen.getByLabelText("Dose");
        for (const raw of [...INVALID_DECIMAL_FORMS, "-0.1", "0"]) {
          fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field);
          fireEvent.click(screen.getByRole("button", { name: mode === "custom" ? `Add ${kind}` : "Save changes" }));
          expect(field).toHaveProperty("value", raw);
          expect(field.getAttribute("aria-invalid")).toBe("true");
          expect(screen.queryByText(/Counted as/)).toBeNull();
          expect(state.addSupplement).not.toHaveBeenCalled(); expect(state.updateSupplement).not.toHaveBeenCalled();
          expect(state.createCustomSupplement).not.toHaveBeenCalled();
        }
        fireEvent.change(field, { target: { value: "0.5" } });
        fireEvent.click(screen.getByRole("button", { name: mode === "custom" ? `Add ${kind}` : "Save changes" }));
        await waitFor(() => expect(mode === "custom" ? state.addSupplement : state.updateSupplement).toHaveBeenCalledTimes(1));
        expect((mode === "custom" ? createBody() : updateBody()).dose).toBe(0.5);
      });
    }
  }
  for (const mode of ["custom", "edit"] as const) {
    it.each(keys)(`${mode}: all nutrient fields refuse malformed text and save decimals (%s)`, async (key) => {
      if (mode === "custom") await custom("supplement");
      else openEdit(supplement({ kind: "supplement", name: "Synthetic nutrients" }));
      let field = screen.getByLabelText(`${NUTRIENT_LABELS[key]} per dose`);
      let button = screen.getByRole("button", { name: mode === "custom" ? "Add supplement" : "Save changes" });
      const save = () => fireEvent.click(button);
      for (const raw of INVALID_DECIMAL_FORMS) {
        fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field); save();
        expect(field).toHaveProperty("value", raw);
        expect(field.getAttribute("aria-invalid")).toBe("true");
        expect(state.addSupplement).not.toHaveBeenCalled(); expect(state.updateSupplement).not.toHaveBeenCalled();
        expect(state.createCustomSupplement).not.toHaveBeenCalled();
      }
      // Custom success resets its tab; reopen a fresh real form for the next variant.
      for (const [index, [raw, expected]] of VALID_DECIMAL_FORMS.entries()) {
        if (mode === "custom" && index > 0) {
          cleanup(); await custom("supplement");
          field = screen.getByLabelText(`${NUTRIENT_LABELS[key]} per dose`);
          button = screen.getByRole("button", { name: "Add supplement" });
        }
        const spy = mode === "custom" ? state.addSupplement : state.updateSupplement;
        spy.mockClear();
        fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field);
        expect(field).toHaveProperty("value", raw);
        save();
        await waitFor(() => expect(spy).toHaveBeenCalledTimes(1));
        expect((mode === "custom" ? createBody() : updateBody()).nutrients[key]).toBe(expected);
      }
    }, 30_000);
  }
  it.each([0.0001, 1e-7, 6.2, 1e20])("prefillRoundTripsWithoutExponent %s", async (value) => {
    openEdit(supplement({ kind: "supplement", dose: value, nutrients: Object.fromEntries(keys.map((k) => [k, value])) }));
    for (const label of ["Dose", ...keys.map((k) => `${NUTRIENT_LABELS[k]} per dose`)])
      expect(screen.getByLabelText(label)).toHaveProperty("value", formatDecimalInput(value));
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(1));
    // Left as it opened, the dose isn't sent.
    expect(updateBody()).not.toHaveProperty("dose");
    expect(updateBody().nutrients).toEqual(Object.fromEntries(keys.map((k) => [k, value])));
  });
  it("blankKeepsExistingMeaning: clears edited dose and blank/zero nutrients", async () => {
    openEdit(supplement({ kind: "supplement", nutrients: { protein_g: 3, fiber_g: 4 } }));
    noDose();
    fireEvent.change(screen.getByLabelText("Protein per dose"), { target: { value: " " } });
    fireEvent.change(screen.getByLabelText("Fiber per dose"), { target: { value: "0" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(1));
    expect(updateBody()).toMatchObject({ dose: null, dose_unit: null, nutrients: {} });
  });
  it.each((["medication", "supplement"] as const).flatMap((kind) => [1e-7, 1e20].map((dose) => ({ kind, dose }))))
  ("catalog $kind keeps its numeric default $dose", async ({ kind, dose }) => {
    state.searchSupplementCatalog.mockResolvedValue({ items: [{ ...magnesium, default_dose: dose }], scope: "full" as const });
    openAdd(kind);
    await userEvent.setup().click(await screen.findByRole("button", { name: /Magnesium/ }));
    expect(screen.getByLabelText("Dose")).toHaveProperty("value", formatDecimalInput(dose));
    fireEvent.click(screen.getByRole("button", { name: `Add ${kind}` }));
    await waitFor(() => expect(state.addSupplement).toHaveBeenCalledTimes(1));
    expect(createBody()).toMatchObject({ dose, kind, member_id: "person-1" });
  });
});

afterEach(cleanup);

describe("AddSupplementDialog", () => {
  it("creates a twice-a-day reminded schedule and no legacy reminder fields", async () => {
    const user = userEvent.setup();
    openAdd("medication");
    await user.click(screen.getByRole("tab", { name: "Custom" }));
    await user.type(screen.getByLabelText("Name"), "Metformin");
    noDose();
    await user.click(screen.getByRole("button", { name: "Twice a day" }));
    await user.click(screen.getByRole("switch", { name: "Remind me" }));
    await user.click(screen.getByRole("button", { name: "Add medication" }));

    await waitFor(() => expect(state.addSupplement).toHaveBeenCalledTimes(1));
    const body = createBody();
    expect(body.name).toBe("Metformin");
    expect(body.kind).toBe("medication");
    expect(body.schedule.pattern).toBe("daily");
    expect(body.schedule.slots.map((s: { time: string | null }) => s.time)).toEqual([
      "08:00",
      "20:00",
    ]);
    expect(body.schedule.remind).toBe(true);
    expect(body.schedule.tz).toBe(resolvedTimeZone());
    expect(body.timing).toBeNull();
    expect(body).not.toHaveProperty("reminder_times");
    expect(body).not.toHaveProperty("frequency");
    expect(body).not.toHaveProperty("reminder_days_before");
  });

  it("titles the edit dialog by the item's kind", () => {
    const med = openEdit(supplement({ kind: "medication" }));
    expect(screen.getByRole("heading", { name: "Edit medication" })).toBeTruthy();
    med.unmount();
    openEdit(supplement({ kind: "supplement", name: "Vitamin D" }));
    expect(screen.getByRole("heading", { name: "Edit supplement" })).toBeTruthy();
  });

  it("prefills a legacy weekly item on its weekday", () => {
    openEdit(saturdays);
    const days = screen.getByRole("group", { name: "Days of the week" });
    expect(pressed(within(days).getByRole("button", { name: "Saturday" }))).toBe("true");
    expect(pressed(within(days).getByRole("button", { name: "Monday" }))).toBe("false");
  });

  it("moves a legacy time of day onto the first dose and stops sending timing once saved", async () => {
    const user = userEvent.setup();
    const view = openEdit(supplement({ timing: "bedtime" }));
    const when = screen.getByLabelText("When 1") as HTMLSelectElement;
    expect(when.value).toBe("bedtime");
    expect(when.selectedOptions[0].textContent).toBe("At bedtime");

    // An untouched schedule is not sent, and neither is its time of day.
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(1));
    expect(updateBody()).not.toHaveProperty("schedule");
    expect(updateBody()).not.toHaveProperty("timing");
    view.unmount();

    openEdit(supplement({ timing: "bedtime" }));
    await user.click(screen.getByRole("button", { name: "Twice a day" }));
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(2));
    const body = state.updateSupplement.mock.calls[1][2];
    expect(body.schedule.slots).toEqual([{ time: "08:00", label: null }, { time: "20:00", label: null }]);
    expect(body.timing).toBeNull();
    expect(body).not.toHaveProperty("frequency");
    expect(body).not.toHaveProperty("reminder_times");
  });

  it("clears a legacy time of day when its label is removed from the first dose", async () => {
    const user = userEvent.setup();
    openEdit(supplement({ timing: "bedtime" }));
    await user.selectOptions(screen.getByLabelText("When 1"), "No label");

    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(1));
    const body = updateBody();
    expect(body.schedule.slots).toEqual([{ time: null, label: null }]);
    // The label WAS the legacy time of day: removing it must not resend "bedtime".
    expect(body.timing).toBeNull();
  });

  it("leaves a dose that already says when alone", () => {
    // A timed dose: the legacy label is not pushed onto it.
    const timed = openEdit(
      supplement({
        timing: "morning",
        schedule: schedule({ slots: [{ time: "08:00", label: null }] }),
      }),
    );
    const when = screen.getByLabelText("When 1") as HTMLSelectElement;
    expect(when.value).toBe("");
    expect(when.selectedOptions[0].textContent).toBe("No label");
    timed.unmount();

    // A labelled dose keeps its own label.
    openEdit(
      supplement({
        timing: "morning",
        schedule: schedule({ slots: [{ time: null, label: "bedtime" }] }),
      }),
    );
    expect((screen.getByLabelText("When 1") as HTMLSelectElement).value).toBe("bedtime");
  });

  it("keeps the legacy time of day when there is no dose to carry it", async () => {
    const user = userEvent.setup();
    openEdit(
      supplement({
        frequency: "as_needed",
        timing: "morning",
        schedule: schedule({ pattern: "as_needed", slots: [] }),
      }),
    );
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(1));
    // Untouched: neither the schedule nor the stored time of day is re-sent, so both stay.
    expect(updateBody()).not.toHaveProperty("schedule");
    expect(updateBody()).not.toHaveProperty("timing");
  });

  // A legacy row that reminds at one time but carries an untimed dose (an old
  // twice-daily item with a single reminder) used to open with Save disabled behind "Add a
  // time to every dose to get reminders.". The dialog fills those doses the way turning
  // "Remind me" on does, so it opens valid and the filled times are there to see before saving.
  it("opens a reminding legacy row with its untimed doses filled in, ready to save", async () => {
    const user = userEvent.setup();
    openEdit(
      supplement({
        frequency: "twice_daily",
        reminder_times: ["08:00"],
        schedule: schedule({
          slots: [
            { time: "08:00", label: null },
            { time: null, label: "with_breakfast" },
          ],
          remind: true,
        }),
      }),
    );
    // The silent next-hour shift is gone: with_breakfast keeps its own
    // 08:00, and the duplicate is shown rather than hidden behind a 09:00 the label contradicts.
    expect((screen.getByLabelText("Time 1") as HTMLInputElement).value).toBe("08:00");
    expect((screen.getByLabelText("Time 2") as HTMLInputElement).value).toBe("08:00");
    expect((screen.getByLabelText("When 2") as HTMLSelectElement).value).toBe("with_breakfast");
    expect(screen.getByRole("alert").textContent).toBe("Each time can only be used once.");
    // Untouched, it is not re-sent, so an unrelated save still works.
    const save = screen.getByRole("button", { name: "Save changes" }) as HTMLButtonElement;
    expect(save.disabled).toBe(false);
    await user.click(save);
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(1));
    expect(updateBody()).not.toHaveProperty("schedule");
    // Once changed, it must be sound before it can be saved.
    await user.click(screen.getByRole("button", { name: "Add a time" }));
    expect(save.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Time 1"), { target: { value: "07:00" } });
    expect(save.disabled).toBe(false);
  });

  it("leaves untimed doses alone when the row doesn't remind", () => {
    openEdit(
      supplement({
        schedule: schedule({
          slots: [
            { time: "08:00", label: null },
            { time: null, label: null },
          ],
          remind: false,
        }),
      }),
    );
    expect((screen.getByLabelText("Time 2") as HTMLInputElement).value).toBe("");
  });

  // An edit keeps the zone the schedule's clock times are in. Stamping the
  // editor's zone moved someone else's 18:00 Sydney reminder to 18:00 London on a dose fix.
  describe("the schedule's time zone on edit", () => {
    afterEach(() => setUserTimeZone(null));
    const sydney = supplement({
      schedule: schedule({ slots: [{ time: "18:00", label: null }], remind: true, tz: "Australia/Sydney" }),
    });

    it("keeps the stored zone, and says which it is", async () => {
      const user = userEvent.setup();
      setUserTimeZone("Europe/London");
      openEdit(sydney);
      expect(screen.getByText("Times are in Australia/Sydney")).toBeTruthy();
      await user.clear(screen.getByLabelText("Dose"));
      await user.type(screen.getByLabelText("Dose"), "4");
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(1));
      // A dose fix leaves the schedule (and its zone) out of the PATCH entirely.
      expect(updateBody()).not.toHaveProperty("schedule");
      fireEvent.change(screen.getByLabelText("Time 1"), { target: { value: "19:00" } });
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(2));
      expect(state.updateSupplement.mock.calls[1][2].schedule.tz).toBe("Australia/Sydney");
    });

    it("a zoneless (legacy) schedule takes the editor's zone only when it changes", async () => {
      const user = userEvent.setup();
      setUserTimeZone("Europe/London");
      openEdit(supplement({ schedule: schedule({ tz: null }) }));
      expect(screen.getByText("Uses your time zone: Europe/London")).toBeTruthy();
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(1));
      expect(updateBody()).not.toHaveProperty("schedule");
      await user.click(screen.getByRole("button", { name: "Twice a day" }));
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(2));
      expect(state.updateSupplement.mock.calls[1][2].schedule.tz).toBe("Europe/London");
    });
  });

  // the medication Custom tab read like a supplement's.
  it("words the Custom tab for a medication as a medication", async () => {
    const user = userEvent.setup();
    const med = openAdd("medication");
    await user.click(screen.getByRole("tab", { name: "Custom" }));
    expect(screen.getByPlaceholderText("e.g. Metformin")).toBeTruthy();
    expect(screen.queryByText("Nutrient contributions")).toBeNull();
    expect(screen.getByRole("checkbox", { name: "Save to my medications for next time" })).toBeTruthy();
    med.unmount();

    openAdd("supplement");
    await user.click(screen.getByRole("tab", { name: "Custom" }));
    expect(screen.getByPlaceholderText("e.g. Vitamin C")).toBeTruthy();
    expect(screen.getByText("Nutrient contributions")).toBeTruthy();
    expect(screen.getByRole("checkbox", { name: "Save to my supplements for next time" })).toBeTruthy();
  });

  // Known-open V3 remainder: the medication EDIT dialog still asked for a supplement's nutrients.
  it("leaves nutrient contributions off the medication edit dialog", async () => {
    const user = userEvent.setup();
    const med = openEdit(supplement({ kind: "medication", nutrients: { vitamin_d_iu: 1000 } }));
    expect(screen.queryByText("Nutrient contributions")).toBeNull();
    // Hidden, not cleared: a value stored earlier rides the save unchanged.
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(1));
    expect(updateBody().nutrients).toEqual({ vitamin_d_iu: 1000 });
    med.unmount();

    openEdit(supplement({ kind: "supplement", name: "Vitamin D" }));
    expect(screen.getByText("Nutrient contributions")).toBeTruthy();
  });

  it("suggests medications, not vitamins, when searching medications", () => {
    const med = openAdd("medication");
    expect(screen.getByPlaceholderText("Search (e.g. metformin, amlodipine)…")).toBeTruthy();
    med.unmount();
    openAdd("supplement");
    expect(screen.getByPlaceholderText("Search (e.g. vitamin D, magnesium)…")).toBeTruthy();
  });

  it("disables Save while the schedule has a problem", async () => {
    const user = userEvent.setup();
    // Edit: un-pressing the only weekday leaves "Pick at least one day."
    const edit = openEdit(saturdays);
    const save = screen.getByRole("button", { name: "Save changes" }) as HTMLButtonElement;
    expect(save.disabled).toBe(false);
    const days = screen.getByRole("group", { name: "Days of the week" });
    await user.click(within(days).getByRole("button", { name: "Saturday" }));
    expect(screen.getByRole("alert").textContent).toBe("Pick at least one day.");
    expect(save.disabled).toBe(true);
    await user.click(within(days).getByRole("button", { name: "Monday" }));
    expect(save.disabled).toBe(false);
    edit.unmount();

    // Custom tab: specific days with the seeded weekday un-pressed.
    const custom = openAdd("supplement");
    await user.click(screen.getByRole("tab", { name: "Custom" }));
    await user.type(screen.getByLabelText("Name"), "Zinc");
    noDose();
    const addCustom = screen.getByRole("button", { name: "Add supplement" }) as HTMLButtonElement;
    expect(addCustom.disabled).toBe(false);
    await user.click(screen.getByRole("button", { name: "Specific days" }));
    await user.click(
      within(screen.getByRole("group", { name: "Days of the week" })).getByRole("button", {
        pressed: true,
      }),
    );
    expect(addCustom.disabled).toBe(true);
    custom.unmount();

    // Search tab: the picked catalog item's schedule gates "Add to stack" the same way.
    state.searchSupplementCatalog.mockResolvedValue({ items: [magnesium], scope: "full" as const });
    openAdd("supplement");
    await user.click(await screen.findByRole("button", { name: /Magnesium/ }));
    const addSearch = screen.getByRole("button", { name: "Add supplement" }) as HTMLButtonElement;
    expect(addSearch.disabled).toBe(false);
    await user.click(screen.getByRole("button", { name: "Specific days" }));
    await user.click(
      within(screen.getByRole("group", { name: "Days of the week" })).getByRole("button", {
        pressed: true,
      }),
    );
    expect(addSearch.disabled).toBe(true);
    expect(state.addSupplement).not.toHaveBeenCalled();
  });
});

describe("kind-aware add and legacy edit", () => {
  it.each(["medication", "supplement"] as const)("mounts the %s picker, add copy and toast", async (kind) => {
    const user = userEvent.setup();
    const success = vi.spyOn(toast, "success");
    openAdd(kind);
    await user.click(screen.getByRole("tab", { name: "Custom" }));
    await user.type(screen.getByLabelText("Name"), "Vitamin D");
    noDose();
    await user.click(screen.getByText("More details (optional)"));
    const field = screen.getByLabelText("Class") as HTMLSelectElement;
    expect(field.value).toBe(kind === "medication" ? "other" : "vitamin");
    expect(within(field).queryByRole("option", {name: "ACE inhibitor"}) !== null).toBe(kind === "medication");
    expect(within(field).queryByRole("option", {name: "Vitamin"}) !== null).toBe(kind === "supplement");
    expect(screen.queryByText("Add to stack")).toBeNull();
    const buttons = screen.getAllByRole("button", { name: `Add ${kind}` });
    await user.click(buttons[buttons.length - 1]);
    await waitFor(() => expect(state.addSupplement).toHaveBeenCalledOnce());
    expect(createBody().supplement_class).toBe(kind === "medication" ? "other" : "vitamin");
    expect(success).toHaveBeenCalledWith(kind === "medication" ? "Medication added" : "Supplement added");
    success.mockRestore();
  });
  it.each(["vitamin", "future_code", null])("preserves a legacy medication class %s until explicitly edited", async (code) => {
    const user = userEvent.setup();
    openEdit(supplement({supplement_class: code}));
    await user.click(screen.getByText("More details (optional)"));
    expect((screen.getByLabelText("Class") as HTMLSelectElement).selectedOptions[0].textContent).toBe("Other medicine");
    await user.clear(screen.getByLabelText("Name"));
    await user.type(screen.getByLabelText("Name"), "Renamed");
    await user.click(screen.getByRole("button", {name: "Save changes"}));
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledOnce());
    expect(updateBody()).not.toHaveProperty("supplement_class");
  });
});

it.each(["medication", "supplement"] as const)("explicitly replaces a legacy %s class with a registry choice", async (kind) => {
  const user = userEvent.setup();
  openEdit(supplement({kind, supplement_class: "future_code"}));
  await user.click(screen.getByText("More details (optional)"));
  const code = kind === "medication" ? "ace_inhibitor" : "enzyme";
  await user.selectOptions(screen.getByLabelText("Class"), code);
  await user.click(screen.getByRole("button", {name: "Save changes"}));
  await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledOnce());
  expect(updateBody().supplement_class).toBe(code);
});

// The server's typed timing refusal on the REAL add and edit submit paths. The wire
// body is byte-identical to the Android RegimenSaveFlowTest and iOS RegimenSaveFlowTests stubs.
describe("timing refusal recovery (422 schedule_label_time_conflict)", () => {
  const WIRE = `{"detail":{"code":"schedule_label_time_conflict","message":"Check timing: ‘At night’ is saved with 08:00.","slot_index":0,"label":"night","time":"08:00","default_time":"21:00"}}`;
  const refused = () => new ApiError(422, "Check timing: ‘At night’ is saved with 08:00.", JSON.parse(WIRE).detail, true);
  const choices = [
    ["Use 21:00", [{ time: "12:00", label: null }, { time: "21:00", label: "night" }]],
    ["Keep 08:00 without a label", [{ time: "08:00", label: null }, { time: "12:00", label: null }]],
  ] as const;
  afterEach(() => setUserTimeZone(null));
  const time = (n: number) => screen.getByLabelText(`Time ${n}`) as HTMLInputElement;

  function expectRetainedRefusal() {
    expect(screen.getByText("Check timing: ‘At night’ is saved with 08:00.", { selector: "p" })).toBeTruthy();
    expect(document.activeElement).toBe(time(1));
    expect([time(1).value, time(2).value]).toEqual(["08:00", "12:00"]);
    expect(screen.getByRole("button", { name: "Use 21:00" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Keep 08:00 without a label" })).toBeTruthy();
    expect((screen.getByLabelText("Name") as HTMLInputElement).value).toBe("Test medicine");
    expect((screen.getByLabelText("Dose") as HTMLInputElement).value).toBe("2.5");
    expect((screen.getByRole("switch", { name: "Keep private" }) as HTMLElement).getAttribute("aria-checked")).toBe("true");
  }

  it.each(choices)("create: 422 keeps the draft, targets slot 0, and %s retries once", async (choice, slots) => {
    const user = userEvent.setup();
    const success = vi.spyOn(toast, "success");
    setUserTimeZone("Europe/London");
    state.addSupplement.mockRejectedValueOnce(refused()).mockResolvedValue({});
    openAdd("medication");
    await user.click(screen.getByRole("tab", { name: "Custom" }));
    await user.type(screen.getByLabelText("Name"), "Test medicine");
    await user.type(screen.getByLabelText("Dose"), "2.5");
    await user.selectOptions(screen.getByLabelText("Dose unit"), "mg");
    await user.click(screen.getByRole("button", { name: "Twice a day" }));
    fireEvent.change(time(2), { target: { value: "12:00" } });
    await user.click(screen.getByRole("switch", { name: "Keep private" }));
    const add = () => screen.getAllByRole("button", { name: "Add medication" }).slice(-1)[0] as HTMLButtonElement;
    await user.click(add());
    await waitFor(() => expect(state.addSupplement).toHaveBeenCalledTimes(1));
    await screen.findByRole("button", { name: "Use 21:00" });
    expectRetainedRefusal();
    expect(add().disabled).toBe(true); // no resend of the refused draft before a choice
    // Retry would resend the refused bytes, so it is never offered for a typed refusal.
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Start a new entry" })).toBeNull();
    expect(success).not.toHaveBeenCalled();
    expect(state.addSupplement).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole("button", { name: choice }));
    expect(screen.queryByRole("button", { name: "Use 21:00" })).toBeNull();
    await user.click(add());
    await waitFor(() => expect(state.addSupplement).toHaveBeenCalledTimes(2));
    const [first, retry] = state.addSupplement.mock.calls;
    expect(retry[1].schedule.slots).toEqual(slots);
    expect(retry[1].schedule.tz).toBe("Europe/London");
    expect([retry[1].name, retry[1].dose, retry[1].dose_unit, retry[1].exclude_from_processing])
      .toEqual(["Test medicine", 2.5, "mg", true]);
    expect(retry[2].idempotencyKey).toBe(first[2].idempotencyKey);
    await waitFor(() => expect(success).toHaveBeenCalledTimes(1));
    success.mockRestore();
  });

  it.each(choices)("edit: 422 keeps the draft, targets slot 0, and %s retries once", async (choice, slots) => {
    const user = userEvent.setup();
    const success = vi.spyOn(toast, "success");
    const failure = vi.spyOn(toast, "error");
    state.updateSupplement.mockRejectedValueOnce(refused()).mockResolvedValue({});
    openEdit(supplement({
      name: "Test medicine", dose: 2.5, dose_unit: "mg", notes: "Keep this draft", exclude_from_processing: true,
      schedule: schedule({ slots: [{ time: "08:00", label: null }, { time: "12:00", label: null }], tz: "Europe/London" }),
    }));
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(1));
    await screen.findByRole("button", { name: "Use 21:00" });
    expectRetainedRefusal();
    await user.click(screen.getByText("More details (optional)"));
    expect((screen.getByLabelText("Notes") as HTMLInputElement).value).toBe("Keep this draft");
    expect((screen.getByRole("button", { name: "Save changes" }) as HTMLButtonElement).disabled).toBe(true);
    expect(failure).not.toHaveBeenCalled();
    expect(success).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: choice }));
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(2));
    const retry = state.updateSupplement.mock.calls[1][2];
    expect(retry.schedule.slots).toEqual(slots);
    expect(retry.schedule.tz).toBe("Europe/London");
    expect([retry.name, retry.notes, retry.exclude_from_processing])
      .toEqual(["Test medicine", "Keep this draft", true]);
    expect(retry).not.toHaveProperty("dose");
    await waitFor(() => expect(success).toHaveBeenCalledTimes(1));
    success.mockRestore();
    failure.mockRestore();
  });

  // A refusal that no longer names a slot of the draft (its time hand-edited)
  // must not lock Save — the local scheduleProblem governs again, and Retry stays hidden.
  it("create: hand-editing the refused time releases Save", async () => {
    const user = userEvent.setup();
    state.addSupplement.mockRejectedValueOnce(refused()).mockResolvedValue({});
    openAdd("medication");
    await user.click(screen.getByRole("tab", { name: "Custom" }));
    await user.type(screen.getByLabelText("Name"), "Test medicine");
    noDose();
    await user.click(screen.getByRole("button", { name: "Twice a day" }));
    fireEvent.change(time(2), { target: { value: "12:00" } });
    const add = () => screen.getAllByRole("button", { name: "Add medication" }).slice(-1)[0] as HTMLButtonElement;
    await user.click(add());
    await screen.findByRole("button", { name: "Use 21:00" });
    expect(add().disabled).toBe(true);
    fireEvent.change(time(1), { target: { value: "07:00" } });
    expect(screen.queryByRole("button", { name: "Use 21:00" })).toBeNull();
    expect(add().disabled).toBe(false);
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    await user.click(add());
    await waitFor(() => expect(state.addSupplement).toHaveBeenCalledTimes(2));
    expect(state.addSupplement.mock.calls[1][1].schedule.slots).toEqual([
      { time: "07:00", label: null }, { time: "12:00", label: null },
    ]);
  });

  it("edit: hand-editing the refused time releases Save", async () => {
    const user = userEvent.setup();
    state.updateSupplement.mockRejectedValueOnce(refused()).mockResolvedValue({});
    openEdit(supplement({
      name: "Test medicine",
      schedule: schedule({ slots: [{ time: "08:00", label: null }, { time: "12:00", label: null }], tz: "Europe/London" }),
    }));
    const save = () => screen.getByRole("button", { name: "Save changes" }) as HTMLButtonElement;
    await user.click(save());
    await screen.findByRole("button", { name: "Use 21:00" });
    expect(save().disabled).toBe(true);
    fireEvent.change(time(1), { target: { value: "07:00" } });
    expect(screen.queryByRole("button", { name: "Use 21:00" })).toBeNull();
    expect(save().disabled).toBe(false);
    await user.click(save());
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(2));
    expect(state.updateSupplement.mock.calls[1][2].schedule.slots[0]).toEqual({ time: "07:00", label: null });
  });

  it("an unknown 422 code is a generic, untargeted failure", async () => {
    const user = userEvent.setup();
    state.updateSupplement.mockRejectedValueOnce(
      new ApiError(422, "Something else", { ...JSON.parse(WIRE).detail, code: "something_else" }, true),
    );
    openEdit(supplement({ schedule: schedule({ slots: [{ time: "08:00", label: null }] }) }));
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Something else");
    expect(screen.queryByRole("button", { name: "Use 21:00" })).toBeNull();
    expect(document.activeElement).not.toBe(time(1));
  });
});

// The edit's PATCH can carry a supply count, which a second write would record again and so cancel a
// dose logged in between. After a lost answer the form stays as sent until Retry replays it.
// TWIN: Android RegimenCreationTest / iOS RegimenSaveFlowTests.
describe("the edit's Idempotency-Key", () => {
  const KEY = /^[A-Za-z0-9_-]{8,64}$/;
  const keyOf = (call: number) => state.updateSupplement.mock.calls[call][3]?.idempotencyKey;
  const save = () => screen.getByRole("button", { name: "Save changes" }) as HTMLButtonElement;
  const saveAndSettle = async (user: ReturnType<typeof userEvent.setup>, calls: number) => {
    await waitFor(() => expect(save().disabled).toBe(false));
    await user.click(save());
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(calls));
    await waitFor(() => expect(save().disabled).toBe(false));
  };
  function renderEditDialog(open = true, onOpenChange: (o: boolean) => void = () => {}, patch: Partial<Supplement> = {}) {
    const queryClient = new QueryClient({ defaultOptions: { mutations: { retry: false }, queries: { retry: false } } });
    const ui = (o: boolean) => (
      <QueryClientProvider client={queryClient}>
        <AddSupplementDialog familyId="family-1" memberId="person-1" supplement={supplement(patch)} hideTrigger
          open={o} onOpenChange={onOpenChange} />
      </QueryClientProvider>
    );
    const view = render(ui(open));
    return { ...view, queryClient, reopen: () => { view.rerender(ui(false)); view.rerender(ui(true)); } };
  }

  const UNKNOWN = "We couldn't confirm whether this was saved. Your details are still here.";
  const loseSave = async (user: ReturnType<typeof userEvent.setup>) => {
    await user.click(save());
    expect(await screen.findByText(UNKNOWN)).toBeTruthy();
    expect(screen.getByText("Retry won't save it twice. If you close this form, check what was saved before you change it again.")).toBeTruthy();
    const dose = screen.getByLabelText("Dose") as HTMLInputElement;
    expect(dose.matches(":disabled")).toBe(true);
    expect(save().matches(":disabled")).toBe(true);
  };

  it.each([
    ["a lost connection", () => new Error("response lost")],
    ["a 5xx", () => new ApiError(503, "Unavailable")],
    // A proxy's page says nothing about the write.
    ["an HTML 409", () => new ApiError(409, "Conflict")],
    ["an HTML 422", () => new ApiError(422, "Unprocessable")],
  ])("after %s the form stays as sent, and Retry replays it under the same key", async (_name, lost) => {
    const user = userEvent.setup();
    state.updateSupplement.mockRejectedValueOnce(lost()).mockResolvedValue({});
    renderEditDialog();
    await loseSave(user);
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(2));
    expect(keyOf(0)).toMatch(KEY);
    expect(keyOf(1)).toBe(keyOf(0));
    expect(state.updateSupplement.mock.calls[1][2]).toEqual(state.updateSupplement.mock.calls[0][2]);
  });

  it("a refused Retry doesn't unlock a form whose first save may be stored", async () => {
    const user = userEvent.setup();
    state.updateSupplement.mockRejectedValueOnce(new Error("response lost"))
      .mockRejectedValueOnce(new ApiError(403, "This role has read-only access.", undefined, true));
    renderEditDialog();
    await loseSave(user);
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(2));
    await waitFor(() => expect((screen.getByRole("button", { name: "Retry" }) as HTMLButtonElement).disabled).toBe(false));
    expect(screen.getByLabelText("Dose").matches(":disabled")).toBe(true);
  });

  it("a Retry refused for the edit itself says why and unlocks the form", async () => {
    const user = userEvent.setup();
    state.updateSupplement.mockRejectedValueOnce(new Error("response lost"))
      .mockRejectedValueOnce(new ApiError(422, "The end date is before the start date.", undefined, true)).mockResolvedValue({});
    renderEditDialog();
    await loseSave(user);
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText(/The end date is before the start date\./)).toBeTruthy();
    expect(screen.getByLabelText("Dose").matches(":disabled")).toBe(false);
    await user.click(save());
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(3));
  });

  it("offers the timing choices again after the dialog reopens", async () => {
    const user = userEvent.setup();
    const detail = { code: "schedule_label_time_conflict", message: "Check timing.", slot_index: 0, label: "night", time: "08:00", default_time: "21:00" };
    state.updateSupplement.mockImplementation(() => Promise.reject(new ApiError(422, "Check timing.", { ...detail }, true)));
    const schedule = { pattern: "daily", every: 1, weekdays: [], month_day: null, cycle_on: null, cycle_off: null, anchor_date: "2026-08-01",
      slots: [{ time: "08:00", label: "night" }], remind: false, tz: "Europe/London" };
    const { reopen } = renderEditDialog(true, () => {}, { schedule } as unknown as Partial<Supplement>);
    await user.click(save());
    await user.click(await screen.findByRole("button", { name: "Use 21:00" }));
    reopen();
    await user.click(save());
    expect(await screen.findByRole("button", { name: "Use 21:00" })).toBeTruthy();
  });

  it("leaving after a lost answer asks first", async () => {
    const user = userEvent.setup();
    state.updateSupplement.mockRejectedValueOnce(new Error("response lost"));
    const close = vi.fn();
    const { queryClient } = renderEditDialog(true, close);
    const reread = vi.spyOn(queryClient, "invalidateQueries");
    await loseSave(user);
    expect(reread).not.toHaveBeenCalled();
    await user.keyboard("{Escape}");
    expect(await screen.findByText("This save hasn't been confirmed. Leave this form?")).toBeTruthy();
    expect(close).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Leave form" }));
    expect(close).toHaveBeenCalledWith(false);
    // The edit may be saved, so the page reads the item again.
    expect(reread).toHaveBeenCalledWith({ queryKey: ["supplements", "family-1", "person-1"] });
  });

  it("a Retry that DossierMD can't replay says how to see what was saved", async () => {
    const user = userEvent.setup();
    state.updateSupplement.mockRejectedValueOnce(new Error("response lost"))
      .mockRejectedValueOnce(new ApiError(409, "Your family access changed. Please try again.", undefined, true));
    renderEditDialog();
    await loseSave(user);
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("This save can't be sent again.")).toBeTruthy();
    expect(screen.getByText("Close this form and check what was saved before you change it again.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });

  it.each([
    ["a lost answer", () => new Error("response lost"), "We couldn't confirm whether your changes to Metformin were saved. Check it before changing it again."],
    ["a refusal", () => new ApiError(422, "No", undefined, true), "Your changes to Metformin weren't saved."],
  ])("%s after the page has gone is still reported, and the item is read again", async (_name, failure, message) => {
    const user = userEvent.setup();
    let fail!: (e: unknown) => void;
    state.updateSupplement.mockReturnValueOnce(new Promise((_, reject) => { fail = reject; }));
    const { queryClient, unmount } = renderEditDialog();
    const reread = vi.spyOn(queryClient, "invalidateQueries");
    const error = vi.spyOn(toast, "error");
    await user.click(save());
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(1));
    unmount();
    fail(failure());
    await waitFor(() => expect(error).toHaveBeenCalledWith(message));
    expect(reread).toHaveBeenCalledWith({ queryKey: ["supplements", "family-1", "person-1"] });
  });

  it("a success ends the attempt: the next Save, even unchanged, has a new key", async () => {
    const user = userEvent.setup();
    renderEditDialog();
    await saveAndSettle(user, 1);
    await saveAndSettle(user, 2);
    expect(keyOf(0)).toMatch(KEY);
    expect(keyOf(1)).toMatch(KEY);
    expect(keyOf(1)).not.toBe(keyOf(0));
  });

  it.each([
    ["a 422", () => new ApiError(422, "Not possible", { code: "something_else" }, true)],
    ["a 409", () => new ApiError(409, "Not possible", undefined, true)],
    ["a 403", () => new ApiError(403, "Not possible", undefined, true)],
  ])("%s of DossierMD's own stored nothing: the form can be corrected and saved", async (_name, refusal) => {
    const user = userEvent.setup();
    state.updateSupplement.mockRejectedValueOnce(refusal()).mockResolvedValue({});
    renderEditDialog();
    await saveAndSettle(user, 1);
    expect(screen.getByRole("alert").textContent).toContain("Not possible");
    await user.clear(screen.getByLabelText("Dose"));
    await user.type(screen.getByLabelText("Dose"), "850");
    await saveAndSettle(user, 2);
    expect(state.updateSupplement.mock.calls[1][2].dose).toBe(850);
  });

  it("a refetch of the item while the dialog is open (the lost save's echo) doesn't change what Retry sends", async () => {
    const user = userEvent.setup();
    state.updateSupplement.mockRejectedValueOnce(new Error("response lost")).mockResolvedValue({});
    const queryClient = new QueryClient({ defaultOptions: { mutations: { retry: false }, queries: { retry: false } } });
    const ui = (s: Supplement) => (
      <QueryClientProvider client={queryClient}>
        <AddSupplementDialog familyId="family-1" memberId="person-1" supplement={s} hideTrigger
          open onOpenChange={() => {}} />
      </QueryClientProvider>
    );
    const view = render(ui(supplement({ started_on: null })));
    await user.click(screen.getByText("More details (optional)"));
    await user.selectOptions(screen.getByLabelText("Class"), "ace_inhibitor");
    await loseSave(user);
    // The first Save did land: the realtime echo refetches the item with the new class.
    view.rerender(ui(supplement({ started_on: "2026-11-16", supplement_class: "ace_inhibitor" })));
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(2));
    expect(state.updateSupplement.mock.calls[1][2]).toEqual(state.updateSupplement.mock.calls[0][2]);
    expect(state.updateSupplement.mock.calls[1][2].supplement_class).toBe("ace_inhibitor");
    expect(keyOf(1)).toBe(keyOf(0));
  });

  it("closing the dialog drops the unresolved attempt: reopened, it starts afresh", async () => {
    const user = userEvent.setup();
    state.updateSupplement.mockRejectedValueOnce(new Error("response lost")).mockResolvedValue({});
    const view = renderEditDialog();
    await loseSave(user);
    view.reopen();
    await saveAndSettle(user, 2);
    expect(keyOf(1)).toMatch(KEY);
    expect(keyOf(1)).not.toBe(keyOf(0));
  });
});

describe("private regimen disclosure", () => {
  const copy = "Kept private: you can see this in your own app. Reminders and widgets use a neutral title. It is excluded from the assistant, reports and sharing. People who already have access to this family record may still see it. Your own downloads and Emergency Medical Card can include it.";
  it.each(["medication", "supplement"] as const)("uses the full disclosure in %s add and edit", async kind => {
    const add = openAdd(kind);
    await userEvent.click(screen.getByRole("tab", { name: "Custom" }));
    expect(await screen.findByText(copy)).toBeTruthy();
    add.unmount();
    openEdit(supplement({ kind, exclude_from_processing: true }));
    expect(await screen.findByText(copy)).toBeTruthy();
  });
});


// TWIN: Android RegimenSaveFlowTest / RegimenActionReceiptTest, iOS RegimenSaveFlowTests.
describe("Keep private while the family's default loads", () => {
  const deferred = () => {
    let resolve!: (v: { default_private: boolean }) => void;
    let reject!: (e: Error) => void;
    const promise = new Promise<{ default_private: boolean }>((ok, no) => { resolve = ok; reject = no; });
    return { promise, resolve, reject };
  };
  const toggle = () => screen.getByRole("switch", { name: "Keep private" }) as HTMLButtonElement;
  const add = () => screen.getByRole("button", { name: "Add medication" }) as HTMLButtonElement;
  const isOn = () => toggle().getAttribute("aria-checked") === "true";
  beforeEach(() => {
    state.searchSupplementCatalog.mockResolvedValue({ items: [magnesium], scope: "full" as const });
  });
  const fillCustom = async (user: ReturnType<typeof userEvent.setup>) => {
    await user.click(screen.getByRole("tab", { name: "Custom" }));
    await user.type(screen.getByLabelText("Name"), "Metformin");
    noDose();
  };
  const pickFromCatalogue = async (user: ReturnType<typeof userEvent.setup>) => {
    await user.click(await screen.findByRole("button", { name: /Magnesium/ }));
  };

  it.each([["Custom", fillCustom], ["Search", pickFromCatalogue]] as const)(
    "%s tab: private, with the toggle and Add held, until a slow default answers",
    async (_tab, fill) => {
      const usage = deferred();
      state.unitUsage.mockReturnValue(usage.promise);
      const user = userEvent.setup();
      openAdd("medication");
      await fill(user);
      expect(isOn()).toBe(true);
      expect(toggle().disabled).toBe(true);
      expect(add().disabled).toBe(true);

      await act(async () => usage.resolve({ default_private: false }));
      await waitFor(() => expect(add().disabled).toBe(false));
      expect(isOn()).toBe(false);
      // A choice made once the default has settled is what the create sends.
      await user.click(toggle());
      await user.click(add());
      await waitFor(() => expect(state.addSupplement).toHaveBeenCalledTimes(1));
      expect(createBody().exclude_from_processing).toBe(true);
    },
  );

  it.each([
    ["Custom", fillCustom, 0, undefined], ["Search", pickFromCatalogue, 0, undefined],
    ["Custom", fillCustom, 2, false], ["Search", pickFromCatalogue, 2, false],
  ] as const)(
    "%s tab: an untouched off is left to the server, a chosen one is sent",
    async (_tab, fill, presses, sent) => {
      state.unitUsage.mockResolvedValue({ default_private: false });
      const user = userEvent.setup();
      openAdd("medication");
      await fill(user);
      await waitFor(() => expect(add().disabled).toBe(false));
      for (let i = 0; i < presses; i++) await user.click(toggle());
      expect(isOn()).toBe(false);
      await user.click(add());
      await waitFor(() => expect(state.addSupplement).toHaveBeenCalledTimes(1));
      expect(createBody().exclude_from_processing).toBe(sent);
    },
  );

  it.each([["Custom", fillCustom], ["Search", pickFromCatalogue]] as const)(
    "%s tab: a lost add shows what Retry sends, also after the form is opened again",
    async (tab, fill) => {
      state.unitUsage.mockResolvedValueOnce({ default_private: false }).mockRejectedValue(new Error("offline"));
      state.addSupplement.mockRejectedValue(new Error("response lost"));
      const client = new QueryClient({ defaultOptions: { mutations: { retry: false }, queries: { retry: false } } });
      const view = (open: boolean) => (
        <QueryClientProvider client={client}>
          <AddSupplementDialog familyId="family-1" memberId="person-1" kind="medication" open={open} onOpenChange={() => {}} />
        </QueryClientProvider>
      );
      const { rerender } = render(view(true));
      const user = userEvent.setup();
      await fill(user);
      await waitFor(() => expect(add().disabled).toBe(false));
      await user.click(add());
      await screen.findByRole("button", { name: "Retry" });
      expect(isOn()).toBe(false);

      rerender(view(false));
      rerender(view(true));
      if (tab === "Custom") await user.click(screen.getByRole("tab", { name: "Custom" }));
      await screen.findByRole("button", { name: "Retry" });
      await waitFor(() => expect(state.unitUsage).toHaveBeenCalledTimes(2));
      expect([isOn(), createBody().exclude_from_processing]).toEqual([false, undefined]);
    },
  );

  it.each([["Custom", fillCustom], ["Search", pickFromCatalogue]] as const)(
    "%s tab: a failed default leaves the medication private",
    async (_tab, fill) => {
      state.unitUsage.mockRejectedValue(new Error("offline"));
      const user = userEvent.setup();
      openAdd("medication");
      await fill(user);
      await waitFor(() => expect(add().disabled).toBe(false));
      expect(isOn()).toBe(true);
      expect(toggle().disabled).toBe(false);
      await user.click(add());
      await waitFor(() => expect(state.addSupplement).toHaveBeenCalledTimes(1));
      expect(createBody().exclude_from_processing).toBe(true);
    },
  );

  it("holds an out-of-date cached default until it is read again", async () => {
    const usage = deferred();
    state.unitUsage.mockReturnValue(usage.promise);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(["usage", "family-1"], { default_private: false });
    render(
      <QueryClientProvider client={client}>
        <AddSupplementDialog familyId="family-1" memberId="person-1" kind="medication" open onOpenChange={() => {}} />
      </QueryClientProvider>,
    );
    await fillCustom(userEvent.setup());
    expect([isOn(), toggle().disabled, add().disabled]).toEqual([true, true, true]);
    await act(async () => usage.resolve({ default_private: true }));
    await waitFor(() => expect(add().disabled).toBe(false));
    expect(isOn()).toBe(true);
  });

  it("never turns off by itself once it settled on private", async () => {
    state.unitUsage.mockRejectedValue(new Error("offline"));
    const client = new QueryClient({ defaultOptions: { mutations: { retry: false }, queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <AddSupplementDialog familyId="family-1" memberId="person-1" kind="medication" open onOpenChange={() => {}} />
      </QueryClientProvider>,
    );
    const user = userEvent.setup();
    await fillCustom(user);
    await waitFor(() => expect(add().disabled).toBe(false));

    // A later read (a reconnect) answers "not private": the person has already seen it on.
    await act(async () => { client.setQueryData(["usage", "family-1"], { default_private: false }); });
    expect(isOn()).toBe(true);
    expect(toggle().disabled).toBe(false);
    // The person can still turn it off.
    await user.click(toggle());
    expect(isOn()).toBe(false);
  });
});

// Draft mode: the
// Inbox opens these same dialogs to collect a medication for its filing request. The body handed
// over is exactly what the dialog would have sent to the API; nothing is written.
// TWIN: Android RegimenCreationTest, iOS RegimenCreationTests.
describe("dose and course choices", () => {
  const PROMPT = "Enter an amount and unit, or choose Dose not known.";
  const checkbox = () => screen.getByRole("checkbox", { name: "Dose not known" }) as HTMLInputElement;
  const dose = () => screen.getByLabelText("Dose") as HTMLInputElement;
  const unit = () => screen.getByLabelText("Dose unit") as HTMLSelectElement;
  const type = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });
  const button = (name: string) => screen.getByRole("button", { name }) as HTMLButtonElement;
  const add = () => button("Add medication");
  const save = () => button("Save changes");
  const openCustom = async () => {
    openAdd("medication");
    await userEvent.setup().click(screen.getByRole("tab", { name: "Custom" }));
    type(screen.getByLabelText("Name"), "Metformin");
    await waitFor(() => expect(screen.getByRole("switch", { name: "Keep private" })).toHaveProperty("disabled", false));
  };

  it("holds Add until the dose is whole or marked not known", async () => {
    await openCustom();
    expect(checkbox().checked).toBe(false);
    expect(screen.getByText(PROMPT)).toBeTruthy();
    expect(add().disabled).toBe(true);
    type(dose(), "500");
    expect(add().disabled).toBe(true);
    type(dose(), "");
    type(unit(), "mg");
    expect(add().disabled).toBe(true);
    type(dose(), "500");
    expect(add().disabled).toBe(false);
    expect(screen.queryByText(PROMPT)).toBeNull();
    // Choosing "not known" clears and holds both fields.
    fireEvent.click(checkbox());
    expect([dose().value, unit().value, dose().disabled, unit().disabled]).toEqual(["", "", true, true]);
    fireEvent.click(add());
    await waitFor(() => expect(state.addSupplement).toHaveBeenCalledTimes(1));
    expect(createBody()).toMatchObject({ dose: null, dose_unit: null });
  });

  it("lets a catalogue dose be corrected before the first save", async () => {
    state.searchSupplementCatalog.mockResolvedValue({ items: [magnesium], scope: "full" as const });
    openAdd("medication");
    fireEvent.click(await screen.findByRole("button", { name: /Magnesium/ }));
    expect([dose().value, unit().value]).toEqual(["200", "mg"]);
    type(dose(), "400");
    type(unit(), "mcg");
    fireEvent.click(add());
    await waitFor(() => expect(state.addSupplement).toHaveBeenCalledTimes(1));
    expect(createBody()).toMatchObject({ dose: 400, dose_unit: "mcg" });
  });

  it.each(["Search", "Custom"])("%s: asks before closing over an unconfirmed save, and keeps it for the next open", async (tab) => {
    state.searchSupplementCatalog.mockResolvedValue({ items: [magnesium], scope: "full" as const });
    state.addSupplement.mockRejectedValueOnce(new Error("lost response")).mockResolvedValue({});
    const onOpenChange = vi.fn();
    const client = new QueryClient({ defaultOptions: { mutations: { retry: false }, queries: { retry: false } } });
    render(<QueryClientProvider client={client}>
      <AddSupplementDialog familyId="family-1" memberId="person-1" kind="medication" open onOpenChange={onOpenChange} />
    </QueryClientProvider>);
    if (tab === "Search") fireEvent.click(await screen.findByRole("button", { name: /Magnesium/ }));
    else {
      await userEvent.setup().click(screen.getByRole("tab", { name: "Custom" }));
      type(screen.getByLabelText("Name"), "Metformin");
      noDose();
    }
    await waitFor(() => expect(add().disabled).toBe(false));
    fireEvent.click(add());
    await screen.findByRole("button", { name: "Retry" });
    fireEvent.click(button("Close"));
    fireEvent.click(await screen.findByRole("button", { name: "Keep editing" }));
    expect(onOpenChange).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByRole("button", { name: "Leave form" })).toBeNull());
    fireEvent.click(button("Close"));
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    expect(onOpenChange).toHaveBeenCalledExactlyOnceWith(false);
    if (tab === "Custom") await userEvent.setup().click(await screen.findByRole("tab", { name: "Custom" }));
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(state.addSupplement).toHaveBeenCalledTimes(2));
    expect(state.addSupplement.mock.calls[1]).toEqual(state.addSupplement.mock.calls[0]);
  });

  it("asks for the missing half of a catalogue dose", async () => {
    state.searchSupplementCatalog.mockResolvedValue({ items: [{ ...magnesium, default_dose: null }], scope: "full" as const });
    openAdd("medication");
    fireEvent.click(await screen.findByRole("button", { name: /Magnesium/ }));
    await waitFor(() => expect(screen.getByRole("switch", { name: "Keep private" })).toHaveProperty("disabled", false));
    expect(unit().value).toBe("mg");
    expect(checkbox().checked).toBe(false);
    expect(add().disabled).toBe(true);
    type(dose(), "200");
    expect(add().disabled).toBe(false);
  });

  it("clears a known dose with two nulls on edit", async () => {
    openEdit(supplement({}));
    fireEvent.click(checkbox());
    fireEvent.click(save());
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(1));
    expect(updateBody()).toMatchObject({ dose: null, dose_unit: null });
  });

  it.each([[500, null], [null, "mg"], [0, "mg"]] as const)(
    "leaves an untouched old dose (%s, %s) out of an unrelated edit", async (amount, stored) => {
      openEdit(supplement({ dose: amount, dose_unit: stored }));
      expect(save().disabled).toBe(false);
      type(screen.getByLabelText("Name"), "Renamed");
      expect(save().disabled).toBe(false);
      fireEvent.click(save());
      await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(1));
      expect(updateBody()).not.toHaveProperty("dose");
      expect(updateBody()).not.toHaveProperty("dose_unit");
    },
  );

  it("opens an item saved without a dose as not known", () => {
    openEdit(supplement({ dose: null, dose_unit: null }));
    expect(checkbox().checked).toBe(true);
    expect(save().disabled).toBe(false);
  });

  it("needs a whole number of days for a course", async () => {
    await openCustom();
    fireEvent.click(checkbox());
    fireEvent.click(screen.getByRole("button", { name: "Course" }));
    for (const raw of ["", "0", "7.5", "1e1", "10000"]) {
      type(screen.getByLabelText("Course length (days)"), raw);
      expect(screen.getByText("Enter how many days the course lasts.")).toBeTruthy();
      expect(add().disabled).toBe(true);
    }
    type(screen.getByLabelText("Course length (days)"), "7");
    expect(screen.queryByText("Enter how many days the course lasts.")).toBeNull();
    fireEvent.click(add());
    await waitFor(() => expect(state.addSupplement).toHaveBeenCalledTimes(1));
    const { is_course, started_on, ended_on } = createBody();
    expect(is_course).toBe(true);
    expect((Date.parse(ended_on) - Date.parse(started_on)) / 86_400_000).toBe(6);
  });

  it("counts a course started again from its new start, not its first", async () => {
    openEdit(supplement({
      is_course: true, started_on: "2026-12-01", ended_on: null,
      spans: [{ started_on: "2026-12-20", ended_on: null }, { started_on: "2026-12-01", ended_on: "2026-12-05" }],
    }));
    type(screen.getByLabelText("Course length (days)"), "7");
    fireEvent.click(save());
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(1));
    expect(state.updateSupplement.mock.calls[0][2]).toMatchObject({ is_course: true, ended_on: "2026-12-26" });
  });

  it("opens a course started again on the length of its new period", () => {
    openEdit(supplement({
      is_course: true, started_on: "2026-12-01", ended_on: "2026-12-26",
      spans: [{ started_on: "2026-12-01", ended_on: "2026-12-05" }, { started_on: "2026-12-20", ended_on: "2026-12-26" }],
    }));
    expect((screen.getByLabelText("Course length (days)") as HTMLInputElement).value).toBe("7");
  });

  it("holds an old course without an end until it gets a length or becomes ongoing", () => {
    openEdit(supplement({ is_course: true, ended_on: null }));
    expect(screen.getByText("Enter how many days the course lasts.")).toBeTruthy();
    expect(save().disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Ongoing" }));
    expect(save().disabled).toBe(false);
  });
});

describe("AddSupplementDialog draft / collect mode (email in)", () => {
  const coded: SupplementCatalogItem = { ...magnesium, category: "mineral", unii: "I38ZP9992A" };

  type CreateOpts = {
    onSubmitDraft?: (body: SupplementCreateBody) => void;
    onOpenChange?: (open: boolean) => void;
    draft?: Partial<SupplementCreateBody>;
    open?: boolean;
    /** The family's defaults, already read — as the Inbox's filing form has them. */
    usage?: { default_private: boolean };
  };
  function renderAdd(opts: CreateOpts) {
    const queryClient = new QueryClient({
      defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
    });
    if (opts.usage) queryClient.setQueryData(["usage", "family-1"], opts.usage);
    const ui = (o: CreateOpts) => (
      <QueryClientProvider client={queryClient}>
        <AddSupplementDialog
          familyId="family-1"
          memberId="person-1"
          kind="medication"
          hideTrigger
          open={o.open ?? true}
          onOpenChange={o.onOpenChange ?? (() => {})}
          draft={o.draft}
          onSubmitDraft={o.onSubmitDraft}
        />
      </QueryClientProvider>
    );
    const view = render(ui(opts));
    return { ...view, rerenderWith: (next: CreateOpts) => view.rerender(ui(next)) };
  }

  type EditOpts = {
    supplement: Supplement;
    onSubmitDraft?: (body: SupplementUpdateBody) => void;
    onOpenChange?: (open: boolean) => void;
    open?: boolean;
  };
  function renderEdit(opts: EditOpts) {
    const queryClient = new QueryClient({
      defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
    });
    const ui = (o: EditOpts) => (
      <QueryClientProvider client={queryClient}>
        <AddSupplementDialog
          familyId="family-1"
          memberId="person-1"
          supplement={o.supplement}
          hideTrigger
          open={o.open ?? true}
          onOpenChange={o.onOpenChange ?? (() => {})}
          onSubmitDraft={o.onSubmitDraft}
        />
      </QueryClientProvider>
    );
    const view = render(ui(opts));
    return { ...view, rerenderWith: (next: EditOpts) => view.rerender(ui(next)) };
  }

  const value = (label: string) => (screen.getByLabelText(label) as HTMLInputElement).value;

  it("collects a new medication from the Custom tab: the API's body, no write", async () => {
    const user = userEvent.setup();
    const fillCustom = async () => {
      await user.click(screen.getByRole("tab", { name: "Custom" }));
      await user.type(screen.getByLabelText("Name"), "Metformin");
      await user.type(screen.getByLabelText("Dose"), "500");
      await user.selectOptions(screen.getByLabelText("Dose unit"), "mg");
      await user.click(screen.getByRole("button", { name: "Add medication" }));
    };
    // What the page sends …
    const page = renderAdd({});
    await fillCustom();
    await waitFor(() => expect(state.addSupplement).toHaveBeenCalledTimes(1));
    const sent = createBody();
    page.unmount();
    state.addSupplement.mockClear();

    // … is exactly what draft mode hands to its host.
    const onSubmitDraft = vi.fn();
    const onOpenChange = vi.fn();
    renderAdd({ onSubmitDraft, onOpenChange });
    expect(screen.getByRole("heading", { name: "Add medication" })).toBeTruthy();
    await user.click(screen.getByRole("tab", { name: "Custom" }));
    // Saving to the catalogue is a write of its own, which a draft has no request to carry.
    expect(screen.queryByRole("checkbox", { name: "Save to my medications for next time" })).toBeNull();
    await user.type(screen.getByLabelText("Name"), "Metformin");
    await user.type(screen.getByLabelText("Dose"), "500");
    await user.selectOptions(screen.getByLabelText("Dose unit"), "mg");
    await user.click(screen.getByRole("button", { name: "Add medication" }));

    expect(onSubmitDraft).toHaveBeenCalledTimes(1);
    const body = onSubmitDraft.mock.calls[0][0];
    // The Inbox's own Keep private decides, so a collected body always says.
    expect(body).toEqual({ ...sent, exclude_from_processing: false });
    expect(body).toMatchObject({
      member_id: "person-1",
      kind: "medication",
      name: "Metformin",
      dose: 500,
      started_on: today(),
    });
    expect(body.schedule.tz).toBe(resolvedTimeZone());
    expect(body).not.toHaveProperty("frequency");
    expect(body).not.toHaveProperty("reminder_days_before");
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(state.addSupplement).not.toHaveBeenCalled();
    expect(state.createCustomSupplement).not.toHaveBeenCalled();
  });

  it("collects a catalogue pick from the Search tab, coded, with no write", async () => {
    const user = userEvent.setup();
    state.searchSupplementCatalog.mockResolvedValue({ items: [coded], scope: "full" as const });
    const onSubmitDraft = vi.fn();
    renderAdd({ onSubmitDraft });
    await user.click(await screen.findByRole("button", { name: /Magnesium/ }));
    await user.click(screen.getByRole("button", { name: "Add medication" }));

    expect(onSubmitDraft).toHaveBeenCalledTimes(1);
    expect(onSubmitDraft.mock.calls[0][0]).toMatchObject({
      member_id: "person-1",
      kind: "medication",
      name: "Magnesium",
      dose: 200,
      dose_unit: "mg",
      form: "tablet",
      supplement_class: "mineral",
      unii_code: "I38ZP9992A",
      unii_display: "Magnesium",
    });
    expect(state.addSupplement).not.toHaveBeenCalled();
  });

  it("reopens a collected draft on its fields and hands it back unchanged", async () => {
    const user = userEvent.setup();
    state.searchSupplementCatalog.mockResolvedValue({ items: [coded], scope: "full" as const });
    const onSubmitDraft = vi.fn();
    const view = renderAdd({ onSubmitDraft });
    await user.click(await screen.findByRole("button", { name: /Magnesium/ }));
    await user.click(screen.getByRole("button", { name: "Add medication" }));
    const first = onSubmitDraft.mock.calls[0][0] as SupplementCreateBody;

    // The host closes it, then reopens it on that draft to edit it ("Edit New medication").
    view.rerenderWith({ onSubmitDraft, open: false });
    view.rerenderWith({ onSubmitDraft, open: true, draft: first });
    expect(screen.queryByRole("tablist")).toBeNull();
    expect(value("Name")).toBe("Magnesium");
    expect(value("Dose")).toBe("200");
    await user.click(screen.getByRole("button", { name: "Add medication" }));

    expect(onSubmitDraft).toHaveBeenCalledTimes(2);
    // Coded identity and the start date survive the round trip.
    expect(onSubmitDraft.mock.calls[1][0]).toEqual(first);
    expect(state.addSupplement).not.toHaveBeenCalled();
  });

  // A reopened draft IS the item: no catalogue to wander back to. Twin: Android
  // ui/SupplementsScreen.kt and iOS Screens/SupplementDialogs.swift `reopened`.
  it("opens a named draft on its own fields with no Search or Custom tab, a fresh one on Search", () => {
    const named = renderAdd({ onSubmitDraft: vi.fn(), draft: { name: "Metformin", dose: 500, dose_unit: "mg" } });
    expect(screen.queryByRole("tablist")).toBeNull();
    expect(screen.queryByRole("tab", { name: "Search" })).toBeNull();
    expect(screen.queryByRole("button", { name: "← Back to search" })).toBeNull();
    expect(value("Name")).toBe("Metformin");
    expect(value("Dose")).toBe("500");
    // No search on offer, so the description doesn't promise one.
    expect(screen.getByRole("dialog", { description: "Details are encrypted." })).toBeTruthy();
    named.unmount();

    // No draft (a fresh "New medication"), or one whose name is blank: both tabs, on Search.
    for (const draft of [undefined, { name: "  " }]) {
      const fresh = renderAdd({ onSubmitDraft: vi.fn(), draft });
      expect(screen.getByRole("tab", { name: "Search" }).getAttribute("aria-selected")).toBe("true");
      expect(screen.getByRole("tab", { name: "Custom" })).toBeTruthy();
      expect(
        screen.getByRole("dialog", { description: "Search common medications or enter your own. Details are encrypted." }),
      ).toBeTruthy();
      fresh.unmount();
    }
  });

  // A filing's own Keep private decides for everything in it: a private filing adds no record,
  // so a collected medication is never private, and the editor doesn't ask.
  it("never collects a private medication, whatever the family's default, and doesn't ask", async () => {
    state.unitUsage.mockResolvedValue({ default_private: true });
    const user = userEvent.setup();
    // The page still takes the family's default …
    const page = openAdd("medication");
    await user.click(screen.getByRole("tab", { name: "Custom" }));
    await waitFor(() =>
      expect(screen.getByRole("switch", { name: "Keep private" }).getAttribute("aria-checked")).toBe("true"),
    );
    page.unmount();

    // … a draft host gets a medication that isn't private, from either tab, with no switch —
    // even with that default already read.
    state.searchSupplementCatalog.mockResolvedValue({ items: [coded], scope: "full" as const });
    const onSubmitDraft = vi.fn();
    const usage = { default_private: true };
    const custom = renderAdd({ onSubmitDraft, usage });
    await user.click(screen.getByRole("tab", { name: "Custom" }));
    expect(screen.queryByRole("switch", { name: "Keep private" })).toBeNull();
    await user.type(screen.getByLabelText("Name"), "Estradiol");
    noDose();
    await user.click(screen.getByRole("button", { name: "Add medication" }));
    custom.unmount();

    renderAdd({ onSubmitDraft, usage });
    await user.click(await screen.findByRole("button", { name: /Magnesium/ }));
    expect(screen.queryByRole("switch", { name: "Keep private" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Add medication" }));

    expect(onSubmitDraft).toHaveBeenCalledTimes(2);
    for (const [body] of onSubmitDraft.mock.calls) expect(body.exclude_from_processing).toBe(false);
  });

  it("changes a medication for a draft host without offering Keep private", () => {
    const page = openEdit(supplement({}));
    expect(screen.getByRole("switch", { name: "Keep private" })).toBeTruthy();
    page.unmount();
    renderEdit({ supplement: supplement({}), onSubmitDraft: vi.fn() });
    expect(screen.getByLabelText("Name")).toBeTruthy();
    expect(screen.queryByRole("switch", { name: "Keep private" })).toBeNull();
  });

  // As on Android and iOS: a reopened draft's class follows a rename unless it was chosen by hand —
  // a class the saved name gives anyway is no choice at all.
  it("lets a reopened draft's class follow a rename unless it was chosen by hand", async () => {
    const user = userEvent.setup();
    const rename = async (draft: Partial<SupplementCreateBody>) => {
      const onSubmitDraft = vi.fn();
      const view = renderAdd({ onSubmitDraft, draft });
      await user.clear(screen.getByLabelText("Name"));
      await user.type(screen.getByLabelText("Name"), "Vitamin D");
      await user.click(screen.getByRole("button", { name: "Add medication" }));
      view.unmount();
      return onSubmitDraft.mock.calls[0][0].supplement_class;
    };
    // A medication's default class is "other" whatever its name says (a medication is never
    // classed by supplement rules): an unchosen class stays the default after a rename …
    expect(await rename({ name: "Metformin", supplement_class: "other" })).toBe("other");
    // … and a class picked by hand stays.
    expect(await rename({ name: "Metformin", supplement_class: "antidiabetic" })).toBe("antidiabetic");
  });

  it("dates a new item from the draft's start date", async () => {
    const user = userEvent.setup();
    const onSubmitDraft = vi.fn();
    renderAdd({ onSubmitDraft, draft: { started_on: "2026-10-01" } });
    // A draft with no name starts on Search, as the dialog always does.
    expect(screen.getByRole("tab", { name: "Search" }).getAttribute("aria-selected")).toBe("true");
    await user.click(screen.getByRole("tab", { name: "Custom" }));
    await user.type(screen.getByLabelText("Name"), "Amoxicillin");
    noDose();
    await user.click(screen.getByRole("button", { name: "Add medication" }));
    expect(onSubmitDraft.mock.calls[0][0]).toMatchObject({ name: "Amoxicillin", started_on: "2026-10-01" });
  });

  it("collects an edit: the API's update body, no write", async () => {
    const user = userEvent.setup();
    const edit = async () => {
      await user.clear(screen.getByLabelText("Dose"));
      await user.type(screen.getByLabelText("Dose"), "4");
      await user.click(screen.getByRole("button", { name: "Save changes" }));
    };
    const page = openEdit(supplement({}));
    await edit();
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledTimes(1));
    const sent = updateBody();
    page.unmount();
    state.updateSupplement.mockClear();

    const onSubmitDraft = vi.fn();
    const onOpenChange = vi.fn();
    renderEdit({ supplement: supplement({}), onSubmitDraft, onOpenChange });
    expect(screen.getByRole("heading", { name: "Edit medication" })).toBeTruthy();
    await edit();

    expect(onSubmitDraft).toHaveBeenCalledTimes(1);
    const body = onSubmitDraft.mock.calls[0][0];
    // The API's PATCH leaves an untouched schedule and class out; a draft host compares the whole
    // body with the as-edited record, so it always carries them.
    expect(body).toMatchObject(sent);
    expect(body.schedule).toBeTruthy();
    expect(body).toMatchObject({ name: "Metformin", dose: 4, dose_unit: "mg" });
    expect(body).not.toHaveProperty("member_id");
    expect(body).not.toHaveProperty("frequency");
    expect(body).not.toHaveProperty("reminder_days_before");
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(state.updateSupplement).not.toHaveBeenCalled();
  });

  it("keeps an edit in progress across host re-renders and reseeds when reopened", async () => {
    const user = userEvent.setup();
    const onSubmitDraft = vi.fn();
    const metformin = supplement({});
    const view = renderEdit({ supplement: metformin, onSubmitDraft, open: false });
    view.rerenderWith({ supplement: metformin, onSubmitDraft, open: true });
    expect(value("Dose")).toBe("500");
    await user.clear(screen.getByLabelText("Dose"));
    await user.type(screen.getByLabelText("Dose"), "4");

    // The host hands over a new object for the same record while the dialog is open.
    view.rerenderWith({ supplement: { ...metformin, doses_today: 1 }, onSubmitDraft, open: true });
    expect(value("Dose")).toBe("4");

    view.rerenderWith({ supplement: metformin, onSubmitDraft, open: false });
    view.rerenderWith({ supplement: { ...metformin, dose: 850 }, onSubmitDraft, open: true });
    expect(value("Dose")).toBe("850");
  });

  it("renders no trigger for a host that opens it", () => {
    const add = renderAdd({ onSubmitDraft: vi.fn(), open: false });
    expect(screen.queryByRole("button", { name: "Add medication" })).toBeNull();
    add.unmount();
    renderEdit({ supplement: supplement({}), onSubmitDraft: vi.fn(), open: false });
    expect(screen.queryByRole("button", { name: "Edit" })).toBeNull();
  });
});
