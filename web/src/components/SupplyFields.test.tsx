import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { DoseSchedule } from "@/lib/doseSchedule";
import type { Schemas } from "@/lib/schema";
import { SUPPLY_COPY } from "@/lib/supply";
import type { Supplement } from "@/lib/types";
import { AddSupplementDialog, supplementAsEdited } from "./AddSupplementDialog";
import { supplyBody, supplyDraft, supplyFieldErrors } from "./SupplyFields";

// The add/edit dialog's "Track supply" section.
// These read the request body the dialog sends.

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
    status: number; detail?: unknown;
    constructor(status = 0, message = "", detail?: unknown) { super(message); this.status = status; this.detail = detail; }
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

const schedule = (patch: Partial<DoseSchedule> = {}): DoseSchedule => ({
  pattern: "daily", every: 1, weekdays: [], month_day: null, cycle_on: null, cycle_off: null,
  anchor_date: "2026-11-01", slots: [{ time: null, label: null }], remind: false, tz: null, ...patch,
});

const SUPPLY: Schemas["SupplyOut"] = {
  unit: "tablet", per_dose: 1, pack_size: 30, warn_days: 7, warn_left: 5, on_hand: 23, status: "ok",
  as_needed: false, runs_out_on: "2026-11-27", enough_until: "2026-11-26", days_left: 12,
  beyond_horizon: false, counted_at: "2026-11-01T09:00:00Z", last_refill_at: null, as_of: "2026-11-15",
};

const supplement = (patch: Partial<Supplement> = {}): Supplement => ({
  id: "supp-1", member_id: "person-1", active: true, frequency: "daily", schedule: schedule(), due_today: true,
  is_course: false, course_complete: false, days_remaining: null, started_on: "2026-11-01", ended_on: null,
  name: "Metformin", brand: null, dose: 500, dose_unit: "mg", form: "tablet", timing: null, intake_timing: null,
  kind: "medication", route: null, prescriber: null, source_url: null, notes: null, storage: null, nutrients: {},
  supplement_class: null, code_system: null, unii_code: null, unii_display: null, exclude_from_processing: false,
  taken_today: false, doses_today: 0, target_per_day: 1, adherence_30d: null, reminder_event_id: null,
  reminder_times: [], supply: null, ...patch,
});
const tracked = supplement({ supply: SUPPLY });

function wrap(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false }, queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}
const openEdit = (s: Supplement, onSubmitDraft?: (body: object) => void) =>
  wrap(<AddSupplementDialog familyId="family-1" memberId="person-1" supplement={s} open onOpenChange={() => {}}
    onSubmitDraft={onSubmitDraft} />);
const save = () => fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
const updateBody = () => state.updateSupplement.mock.calls[0][2] as Record<string, unknown>;
const createBody = () => state.addSupplement.mock.calls[0][1] as Record<string, unknown>;
const field = (label: string) => screen.getByLabelText(label) as HTMLInputElement;

beforeEach(() => {
  state.addSupplement.mockReset().mockResolvedValue({});
  state.updateSupplement.mockReset().mockResolvedValue({});
  state.searchSupplementCatalog.mockReset().mockResolvedValue({ items: [], scope: "full" as const });
  state.createCustomSupplement.mockReset().mockResolvedValue({});
  state.unitUsage.mockReset().mockResolvedValue({ default_private: false });
});
afterEach(cleanup);

describe("the supply draft's request", () => {
  const settings = { unit: "tablet", per_dose: 1, pack_size: 30, warn_days: 7, warn_left: 5 };

  it("a new item sends nothing until tracking is on, then every setting and the count", () => {
    const draft = supplyDraft(null);
    expect(supplyBody(draft, "Tablet", false)).toBeUndefined();
    const on = { ...draft, track: true, fields: { ...draft.fields, on_hand: "30" } };
    // The unit follows the form until one is picked; blank pack size / warn-left go as null
    // (the server's defaults: the first count, 5 × per dose).
    expect(supplyBody(on, "Tablet", false)).toEqual({
      unit: "tablet", per_dose: 1, pack_size: null, warn_days: 7, warn_left: null, on_hand: 30,
    });
    expect(supplyBody(on, null, false)).toMatchObject({ unit: "dose" });
  });

  it("an untouched tracked item sends no supply at all", () => {
    expect(supplyBody(supplyDraft(SUPPLY), "tablet", false)).toBeUndefined();
  });

  it("switching tracking off sends null; an untracked item switched off sends nothing", () => {
    expect(supplyBody({ ...supplyDraft(SUPPLY), track: false }, "tablet", false)).toBeNull();
    expect(supplyBody(supplyDraft(null), "tablet", false)).toBeUndefined();
  });

  it("a settings change sends all five settings and no count unless the count's value changed", () => {
    const draft = supplyDraft(SUPPLY);
    const changed = { ...draft, fields: { ...draft.fields, per_dose: "2" } };
    expect(supplyBody(changed, "tablet", false)).toEqual({ ...settings, per_dose: 2 });
    const counted = { ...changed, fields: { ...changed.fields, on_hand: "24" } };
    expect(supplyBody(counted, "tablet", false)).toEqual({ ...settings, per_dose: 2, on_hand: 24 });
  });

  // Review minor 3: a no-op edit must not reach the server, which would record a count, clear the
  // item's alerts and start a new alert episode.
  it("compares by value: a count put back, or 1 written as 1.0, sends nothing", () => {
    const draft = supplyDraft(SUPPLY);
    const same = { ...draft, fields: { ...draft.fields, on_hand: "23.0", per_dose: "1,0", pack_size: " 30 ", warn_left: "5.00" } };
    expect(supplyBody(same, "tablet", false)).toBeUndefined();
    expect(supplyBody(same, "tablet", true)).toBeUndefined();
    // A real settings change still sends the settings, but an unchanged count stays out.
    expect(supplyBody({ ...same, fields: { ...same.fields, warn_days: "10" } }, "tablet", false))
      .toEqual({ ...settings, warn_days: 10 });
  });

  // Review minor 2: the server's amount can exceed what a person may type (a count plus refills).
  it("never checks an unchanged count that isn't needed", () => {
    const big = supplyDraft({ ...SUPPLY, on_hand: 100030 });
    expect(big.fields.on_hand).toBe("100030");
    expect(supplyFieldErrors(big, "tablet", false)).toEqual({});
    expect(supplyBody({ ...big, fields: { ...big.fields, per_dose: "2" } }, "tablet", false))
      .toEqual({ ...settings, per_dose: 2 });
    // Once the person changes it, it is theirs to fix.
    expect(supplyFieldErrors({ ...big, fields: { ...big.fields, on_hand: "100031" } }, "tablet", false))
      .toEqual({ on_hand: SUPPLY_COPY.err_quantity });
  });

  it("the threshold the pattern hides keeps the value the editor opened on", () => {
    const draft = supplyDraft(SUPPLY);
    const typed = { ...draft, fields: { ...draft.fields, per_dose: "2", warn_left: "abc" } };
    // Scheduled: warn-left is hidden, so a stray edit there is neither sent nor an error.
    expect(supplyBody(typed, "tablet", false)).toEqual({ ...settings, per_dose: 2 });
    expect(supplyFieldErrors(typed, "tablet", false)).toEqual({});
    expect(supplyFieldErrors(typed, "tablet", true)).toEqual({ warn_left: SUPPLY_COPY.err_warn_left });
  });

  it("starting tracking, or changing the unit, needs a count", () => {
    const start = { ...supplyDraft(null), track: true };
    expect(supplyFieldErrors(start, "tablet", false)).toEqual({ on_hand: SUPPLY_COPY.err_on_hand_required });
    const draft = supplyDraft(SUPPLY);
    // A tracked item keeps its count unless the unit changes.
    expect(supplyFieldErrors({ ...draft, fields: { ...draft.fields, on_hand: "" } }, "tablet", false)).toEqual({});
    expect(supplyFieldErrors({ ...draft, unit: "ml", fields: { ...draft.fields, on_hand: "" } }, "tablet", false))
      .toEqual({ on_hand: SUPPLY_COPY.err_on_hand_required });
  });

  it("reports each field's own problem", () => {
    const draft = supplyDraft(SUPPLY);
    const bad = { ...draft, fields: { ...draft.fields, per_dose: "0", warn_days: "91" } };
    expect(supplyFieldErrors(bad, "tablet", false)).toEqual({
      per_dose: SUPPLY_COPY.err_per_dose, warn_days: SUPPLY_COPY.err_warn_days,
    });
  });
});

describe("the edit dialog's Track supply section", () => {
  it("sends supply:null when tracking is switched off", async () => {
    openEdit(tracked);
    fireEvent.click(screen.getByRole("switch", { name: SUPPLY_COPY.switch_label }));
    save();
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledOnce());
    expect(updateBody().supply).toBeNull();
  });

  it("sends no supply, and so no on_hand, when the section is untouched", async () => {
    openEdit(tracked);
    expect(field(SUPPLY_COPY.field_on_hand).value).toBe("23");
    save();
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledOnce());
    expect("supply" in updateBody()).toBe(false);
  });

  it("sends the settings without on_hand when only a setting changed", async () => {
    openEdit(tracked);
    fireEvent.change(field(SUPPLY_COPY.field_per_dose), { target: { value: "2" } });
    save();
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledOnce());
    expect(updateBody().supply).toEqual({ unit: "tablet", per_dose: 2, pack_size: 30, warn_days: 7, warn_left: 5 });
  });

  it("sends nothing when the count is typed over and put back", async () => {
    openEdit(tracked);
    fireEvent.change(field(SUPPLY_COPY.field_on_hand), { target: { value: "2" } });
    fireEvent.change(field(SUPPLY_COPY.field_on_hand), { target: { value: "23" } });
    fireEvent.change(field(SUPPLY_COPY.field_per_dose), { target: { value: "1.0" } });
    save();
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledOnce());
    expect("supply" in updateBody()).toBe(false);
  });

  it("an untouched amount over 100000 neither errors nor blocks Save", async () => {
    openEdit(supplement({ supply: { ...SUPPLY, on_hand: 100030 } }));
    expect(field(SUPPLY_COPY.field_on_hand).value).toBe("100030");
    expect(screen.queryByText(SUPPLY_COPY.err_quantity)).toBeNull();
    save();
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledOnce());
    expect("supply" in updateBody()).toBe(false);
  });

  it("records a count when the person changed the number", async () => {
    openEdit(tracked);
    fireEvent.change(field(SUPPLY_COPY.field_on_hand), { target: { value: "40" } });
    save();
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledOnce());
    expect(updateBody().supply).toMatchObject({ on_hand: 40 });
  });

  it("asks for a new count when the unit changes", async () => {
    openEdit(tracked);
    fireEvent.change(screen.getByLabelText(SUPPLY_COPY.field_unit), { target: { value: "ml" } });
    expect(field(SUPPLY_COPY.field_on_hand).value).toBe("");
    expect(screen.getByText(SUPPLY_COPY.err_on_hand_required)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Save changes" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(field(SUPPLY_COPY.field_on_hand), { target: { value: "150" } });
    save();
    await waitFor(() => expect(state.updateSupplement).toHaveBeenCalledOnce());
    expect(updateBody().supply).toMatchObject({ unit: "ml", on_hand: 150 });
  });

  it("labels the threshold by pattern", () => {
    openEdit(tracked);
    expect(screen.getByLabelText("Warn me 7 days before it runs out")).toBeTruthy();
    expect(screen.queryByLabelText(SUPPLY_COPY.field_warn_left)).toBeNull();
    fireEvent.change(screen.getByLabelText("Warn me 7 days before it runs out"), { target: { value: "0" } });
    expect(screen.getByLabelText("Warn me when it runs out")).toBeTruthy();
    cleanup();
    openEdit(supplement({ schedule: schedule({ pattern: "as_needed", slots: [] }), supply: { ...SUPPLY, as_needed: true } }));
    expect(field(SUPPLY_COPY.field_warn_left).value).toBe("5");
    expect(screen.getByText(SUPPLY_COPY.settings_hint)).toBeTruthy();
  });

  it("a draft host's editor never lets a hidden supply block Save", async () => {
    // A stored amount no person could type, and (synthetically) a per-dose the editor would refuse:
    // neither may stop the Inbox's "Change a medication", which neither shows nor sends supply.
    const collected = vi.fn();
    openEdit(supplement({ supply: { ...SUPPLY, on_hand: 250000, per_dose: 1500 } }), collected);
    const save = screen.getByRole("button", { name: "Save changes" }) as HTMLButtonElement;
    expect(save.disabled).toBe(false);
    fireEvent.click(save);
    await waitFor(() => expect(collected).toHaveBeenCalledOnce());
    expect("supply" in collected.mock.calls[0][0]).toBe(false);
  });

  it("a draft host's editor has no supply section and its body carries no supply", async () => {
    const collected = vi.fn();
    openEdit(tracked, collected);
    expect(screen.queryByText(SUPPLY_COPY.section_title)).toBeNull();
    save();
    await waitFor(() => expect(collected).toHaveBeenCalledOnce());
    expect("supply" in collected.mock.calls[0][0]).toBe(false);
    expect(state.updateSupplement).not.toHaveBeenCalled();
    // The Inbox compares the body with the record as edited: supply is not a change there.
    expect(supplementAsEdited(tracked).supply).toEqual(SUPPLY);
  });
});

describe("the add dialog's Track supply section", () => {
  it("starts tracking with the count, the unit following the form", async () => {
    wrap(<AddSupplementDialog familyId="family-1" memberId="person-1" kind="medication" open onOpenChange={() => {}} />);
    await userEvent.setup().click(screen.getByRole("tab", { name: "Custom" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Ibuprofen" } });
    fireEvent.click(screen.getByRole("checkbox", { name: "Dose not known" }));
    fireEvent.click(screen.getByRole("button", { name: SUPPLY_COPY.section_title }));
    fireEvent.click(screen.getByRole("switch", { name: SUPPLY_COPY.switch_label }));
    const add = screen.getByRole("button", { name: "Add medication" }) as HTMLButtonElement;
    expect(add.disabled).toBe(true);
    fireEvent.change(field(SUPPLY_COPY.field_on_hand), { target: { value: "24" } });
    fireEvent.click(add);
    await waitFor(() => expect(state.addSupplement).toHaveBeenCalledOnce());
    expect(createBody().supply).toEqual({ unit: "dose", per_dose: 1, pack_size: null, warn_days: 7, warn_left: null, on_hand: 24 });
  });

  it("sends no supply while tracking stays off", async () => {
    wrap(<AddSupplementDialog familyId="family-1" memberId="person-1" kind="medication" open onOpenChange={() => {}} />);
    await userEvent.setup().click(screen.getByRole("tab", { name: "Custom" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Ibuprofen" } });
    fireEvent.click(screen.getByRole("checkbox", { name: "Dose not known" }));
    fireEvent.click(screen.getByRole("button", { name: "Add medication" }));
    await waitFor(() => expect(state.addSupplement).toHaveBeenCalledOnce());
    expect("supply" in createBody()).toBe(false);
  });

  it("a draft host's add form has no supply section", async () => {
    wrap(<AddSupplementDialog familyId="family-1" memberId="person-1" kind="medication" open onOpenChange={() => {}}
      onSubmitDraft={() => {}} />);
    await userEvent.setup().click(screen.getByRole("tab", { name: "Custom" }));
    expect(screen.queryByText(SUPPLY_COPY.section_title)).toBeNull();
  });
});
