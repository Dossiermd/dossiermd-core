import { QueryClient, QueryClientProvider, QueryObserver } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import { ApiError, sessionEpoch } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import type { MedicalRecord } from "@/lib/types";
import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";
import { RecordDetailDialog } from "./RecordDetailDialog";
import { PageHeader } from "./PageHeader";
import { RouteFocusProvider, RouteFocusFallback } from "./RouteFocus";

const state = vi.hoisted(() => ({
  repairCatalogRecord: vi.fn(), updateRecord: vi.fn(), epoch: 1, explanations: false,
  unit: { id: "f1", role: "member" }, user: { id: "u1", is_demo: false },
}));
vi.mock("@/lib/api", async (original) => ({
  ...await original<typeof import("@/lib/api")>(), sessionIdentity: () => state.epoch,
  api: { repairCatalogRecord: state.repairCatalogRecord, updateRecord: state.updateRecord,
    unitUsage: async () => ({ preferred_taxonomy: "icd10" }),
    conditionCatalog: async (_f: string, { q }: { q: string }) => ({ concepts: q === "Peanut" ? [peanut] : [] }),
    featureFlags: async () => ({ record_explanations: state.explanations }),
    recordExplanationSource: async () => ({ source: null, latest_result_id: null }),
    recordExplanationCapability: async () => ({ available: false }),
  },
}));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: state.user }) }));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: state.unit }) }));
vi.mock("@/lib/useHubs", () => ({ useMemberHubs: () => ({ data: [] }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
// The record's linked documents ride the canonical read view for every role.
vi.mock("@/components/RecordDocumentLinks", () => ({
  RecordDocumentLinks: ({ familyId, recordId }: { familyId: string; recordId: string }) => (
    <p>Linked documents for {familyId}/{recordId}</p>
  ),
}));
const peanut = { label: "Peanut allergy", icd10: "Z91.010", snomed: "", loinc: "", category: "Allergy" };
const record: MedicalRecord = {
  id: "r1", member_id: "m1", record_type: "allergy", date_precision: "day", occurred_year: null, occurred_on: "2020-04-03",
  occurred_on_approximate: false, ended_on: null, title: "Tree nut allergy", body: null, details: null,
  exclude_from_processing: true, is_hereditary: false, inheritance_pattern: null,
  code_system: "icd10", code: "Z91.011", code_display: "Tree nut allergy", catalog_repair_status: "available",
};
const corrected: MedicalRecord = { ...record, code: "Z91.018", catalog_repair_status: null };
const action = () => screen.getByRole("button", { name: "Correct catalogue code" });
function open(initial: MedicalRecord = record) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  qc.setQueryData(["feature-flags", state.user.id, sessionEpoch(), state.unit.id], { record_explanations: state.explanations });
  const close = vi.fn();
  const view = (r: MedicalRecord | null, f: string) => <QueryClientProvider client={qc}>
    <MemoryRouter><RouteFocusProvider><RouteFocusFallback /><PageHeader title="Records" />
      <FeatureFlagProvider><RecordDetailDialog familyId={f} record={r} onOpenChange={close} /></FeatureFlagProvider>
    </RouteFocusProvider></MemoryRouter>
  </QueryClientProvider>;
  const rendered = render(view(initial, "f1"));
  return { qc, close, change: (r: MedicalRecord | null, f = "f1") => rendered.rerender(view(r, f)), unmount: rendered.unmount };
}
async function tabTo(user: ReturnType<typeof userEvent.setup>, target: HTMLElement) {
  const dialog = screen.getByRole("dialog");
  for (let step = 0; step < 30 && document.activeElement !== target; step++) {
    await user.tab(); expect(dialog.contains(document.activeElement)).toBe(true);
  }
  expect(document.activeElement).toBe(target);
}
async function accessible() {
  expect((await axe.run(screen.getByRole("dialog"), { rules: {
    "color-contrast": { enabled: false }, region: { enabled: false },
  } })).violations).toEqual([]);
}
beforeEach(() => {
  vi.clearAllMocks(); state.repairCatalogRecord.mockReset(); state.updateRecord.mockReset();
  state.epoch = 1; state.unit = { id: "f1", role: "member" }; state.user = { id: "u1", is_demo: false };
  state.explanations = false;
});
afterEach(() => { cleanup(); state.unit = { id: "f1", role: "member" }; });

it.each(["removed", "hidden"] as const)("a nested reader with a %s launcher falls back to the record dialog title", async missing => {
  state.explanations = true;
  const user = userEvent.setup(); open();
  const parent = screen.getByRole("dialog", { name: /Tree nut allergy/ });
  const title = within(parent).getByRole("heading", { name: /Tree nut allergy/ });
  const launcher = await within(parent).findByRole("button", { name: "Understand this record" });
  await user.click(launcher);
  await screen.findByRole("button", { name: "Show original" });
  const container = launcher.parentElement!;
  if (missing === "removed") launcher.remove(); else launcher.hidden = true;
  await user.keyboard("{Escape}");
  await waitFor(() => expect(document.activeElement).toBe(title));
  expect(parent.contains(document.activeElement)).toBe(true);
  expect(state.updateRecord).not.toHaveBeenCalled();
  launcher.hidden = false; if (missing === "removed") container.append(launcher);
});

describe("account date formatting", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-06-22T12:00:00Z"));
    setUserFormatPreferences({ country: "GB", timezone: "Asia/Kathmandu" }, { locale: "en-US", timezone: "America/New_York" });
  });
  afterEach(() => { cleanup(); clearUserFormatPreferences(); vi.useRealTimers(); });

  it.each([
    // The canonical range label: " – " between the ends, and an undated record says so.
    { occurred_on: "2026-06-22", ended_on: "2026-06-23", occurred_on_approximate: true, gb: "~22/06/2026 – 23/06/2026", us: "~06/22/2026 – 06/23/2026" },
    { occurred_on: null, ended_on: null, occurred_on_approximate: false, gb: "Date unknown", us: "Date unknown" },
    { occurred_on: "2026-02-29", ended_on: "bad-date", occurred_on_approximate: false, gb: "Date unavailable – Date unavailable", us: "Date unavailable – Date unavailable" },
    { occurred_on: null, ended_on: "2026-06-23", occurred_on_approximate: false, gb: "Date unknown – 23/06/2026", us: "Date unknown – 06/23/2026" },
  ])("formats the mounted record period without shifting civil dates: $occurred_on", ({ gb, us, ...dates }) => {
    open({
      ...record, title: "Condition", record_type: "condition", details: {}, exclude_from_processing: false,
      code_system: null, code: null, code_display: null, catalog_repair_status: null, ...dates,
    });
    const period = () => screen.queryByText("When")?.nextElementSibling?.textContent ?? null;
    expect(period()).toBe(gb);
    act(() => setUserFormatPreferences({ country: "US", timezone: "Asia/Kathmandu" }, { locale: "en-GB", timezone: "UTC" }));
    expect(period()).toBe(us);
  });
});

it.each(["{Enter}", " "])("keyboard %s explicitly corrects a private record", async key => {
  const user = userEvent.setup(); state.repairCatalogRecord.mockResolvedValue(corrected);
  const { qc, close } = open();
  for (const name of ["records", "hubs", "hub-data", "record-explanations", "record-explanation-source"]) {
    qc.setQueryData([name, "f1", "m1"], name === "records" ? [record] : []);
  }
  const dialog = await screen.findByRole("dialog");
  const closeButton = within(dialog).getByRole("button", { name: /^Close$/ });
  await tabTo(user, closeButton); await user.tab(); expect(dialog.contains(document.activeElement)).toBe(true);
  await user.tab({ shift: true }); expect(document.activeElement).toBe(closeButton);
  await tabTo(user, action()); expect(state.repairCatalogRecord).not.toHaveBeenCalled(); await user.keyboard(key);
  await waitFor(() => expect(state.repairCatalogRecord).toHaveBeenCalledExactlyOnceWith("f1", "r1"));
  await waitFor(() => expect(close).toHaveBeenCalledWith(false));
  expect(qc.getQueryData(["records", "f1", "m1"])).toEqual([corrected]);
  for (const name of ["records", "hubs", "hub-data", "record-explanations", "record-explanation-source"]) {
    expect(qc.getQueryState([name, "f1", "m1"])?.isInvalidated).toBe(true);
  }
  expect(state.updateRecord).not.toHaveBeenCalled();
});
it("keyboard retry retains focus and announces correction failure", async () => {
  const user = userEvent.setup(); let fail!: (error: Error) => void;
  state.repairCatalogRecord.mockImplementationOnce(() => new Promise((_resolve, reject) => { fail = reject; }));
  const { close } = open(); const button = action(); await tabTo(user, button); await user.keyboard("{Enter}");
  await waitFor(() => expect(button.hasAttribute("disabled")).toBe(true));
  const status = screen.getByRole("status", { name: "Catalogue correction" });
  expect(status.getAttribute("aria-live")).toBe("polite"); expect(status.getAttribute("aria-atomic")).toBe("true");
  expect(status.textContent).toBe("Correcting catalogue code…");
  await user.keyboard("{Enter}"); expect(state.repairCatalogRecord).toHaveBeenCalledTimes(1);
  expect(toast.success).not.toHaveBeenCalled(); await accessible();
  await act(async () => { fail(new Error("Synthetic transport failure")); });
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toBe("Couldn't correct the code. Try again."); expect(alert.getAttribute("aria-atomic")).toBe("true");
  expect(button.hasAttribute("disabled")).toBe(false); expect(document.activeElement).toBe(button);
  expect(screen.getByRole("dialog").textContent).toContain("Z91.011"); expect(close).not.toHaveBeenCalled();
  await accessible(); state.repairCatalogRecord.mockResolvedValueOnce(corrected); await user.keyboard(" ");
  await waitFor(() => expect(state.repairCatalogRecord).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(close).toHaveBeenCalledWith(false)); expect(state.updateRecord).not.toHaveBeenCalled();
});
it("needs review has no automatic correction", () => {
  open({ ...record, catalog_repair_status: "needs_review" });
  expect(screen.getByText("This code may need review")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Correct catalogue code" })).toBeNull();
  expect(state.repairCatalogRecord).not.toHaveBeenCalled();
});
it("409 keeps the record with an unresolved notice", async () => {
  state.repairCatalogRecord.mockRejectedValue(new ApiError(409, "ambiguous", { code: "catalog_repair_ambiguous" }));
  const { close } = open(); await userEvent.click(action());
  expect(await screen.findByText("This code may need review")).toBeTruthy();
  expect(screen.getByRole("dialog").textContent).toContain("Z91.011"); expect(close).not.toHaveBeenCalled();
  expect(toast.success).not.toHaveBeenCalled();
});
it.each(["viewer", "demo", "legacy"])("%s has no enabled repair or implicit request", async mode => {
  if (mode === "viewer") state.unit.role = "viewer";
  if (mode === "demo") state.user.is_demo = true;
  open(mode === "legacy" ? { ...record, catalog_repair_status: undefined } : record);
  const button = screen.queryByRole("button", { name: "Correct catalogue code" });
  if (mode === "demo") expect(button?.hasAttribute("disabled")).toBe(true); else expect(button).toBeNull();
  const user = userEvent.setup(); for (let i = 0; i < 6; i++) { await user.tab(); expect(document.activeElement).not.toBe(button); }
  expect(state.repairCatalogRecord).not.toHaveBeenCalled();
});
it("editing keeps the draft and requires save or discard before correction", async () => {
  open(); const user = userEvent.setup(); await user.click(screen.getByRole("button", { name: /^Edit$/ }));
  await user.type(screen.getByLabelText("Notes"), "Keep my draft");
  expect(screen.getByText("Save or discard your changes before correcting the code.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Correct catalogue code" })).toBeNull();
  expect(state.repairCatalogRecord).not.toHaveBeenCalled(); expect(screen.getByLabelText("Notes")).toHaveProperty("value", "Keep my draft");
  await user.click(screen.getByRole("button", { name: "Cancel" })); expect(action()).toBeTruthy();
});
it.each(["record", "member", "family", "session", "unmount", "closed"])("discards late success after %s changes", async mode => {
  let finish!: (r: MedicalRecord) => void;
  state.repairCatalogRecord.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  const { change, qc, close, unmount } = open(); await userEvent.click(action());
  if (mode === "record") change({ ...record, id: "r2", title: "Another record" });
  if (mode === "member") change({ ...record, member_id: "m2" });
  if (mode === "family") { state.unit.id = "f2"; change(record, "f2"); }
  if (mode === "session") { state.epoch++; qc.clear(); }
  if (mode === "unmount") unmount(); if (mode === "closed") change(null);
  await act(async () => { finish(corrected); });
  expect(close).not.toHaveBeenCalled(); expect(toast.success).not.toHaveBeenCalled();
  expect(qc.getQueryData(["records", "f1", "m1"])).toBeUndefined();
});
it("a failed refresh retains the old record and offers safe retry", async () => {
  state.repairCatalogRecord.mockResolvedValue(corrected); const { qc, close } = open();
  qc.setQueryData(["records", "f1", "m1"], [record]);
  vi.spyOn(qc, "invalidateQueries").mockRejectedValueOnce(new Error("Synthetic refresh failure"));
  await userEvent.click(action());
  expect((await screen.findByRole("alert")).textContent).toBe("Couldn't correct the code. Try again.");
  expect(qc.getQueryData(["records", "f1", "m1"])).toEqual([record]);
  expect(close).not.toHaveBeenCalled(); expect(toast.success).not.toHaveBeenCalled();
});


it("keeps a newer edit and privacy change returned by the active refresh", async () => {
  const { qc, close } = open();
  const newer = { ...corrected, body: "Changed on another device", exclude_from_processing: false };
  qc.setQueryData(["records", "f1", "m1"], [record]);
  const observer = new QueryObserver(qc, {
    queryKey: ["records", "f1", "m1"], queryFn: async () => [newer], staleTime: Infinity,
  });
  const unsubscribe = observer.subscribe(() => {});
  state.repairCatalogRecord.mockResolvedValue(corrected);
  try {
    await userEvent.click(action());
    await waitFor(() => expect(close).toHaveBeenCalledWith(false));
    expect(qc.getQueryData(["records", "f1", "m1"])).toEqual([newer]);
  } finally { unsubscribe(); }
});


describe("linked documents", () => {
  it("shows the record's linked documents to a read-only viewer, outside the write gate", () => {
    state.unit = { id: "f1", role: "viewer" };
    open({ ...record, catalog_repair_status: null });
    expect(screen.getByText("Linked documents for f1/r1")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Edit/ })).toBeNull();
  });

  it("asks nothing while closed", () => {
    open(null as unknown as MedicalRecord);
    expect(screen.queryByText(/Linked documents for/)).toBeNull();
  });
});

describe("the canonical editor's PATCH", () => {
  const edit = async (initial: MedicalRecord = { ...record, catalog_repair_status: null }) => {
    open(initial); await userEvent.click(screen.getByRole("button", { name: /^Edit$/ }));
  };
  const saveButton = () => screen.getByRole("button", { name: /^Save$/ }) as HTMLButtonElement;

  it("keeps the saved code on an untouched save and sends every date field", async () => {
    state.updateRecord.mockResolvedValue(record);
    await edit();
    await userEvent.click(saveButton());
    await waitFor(() => expect(state.updateRecord).toHaveBeenCalledTimes(1));
    const body = JSON.parse(JSON.stringify(state.updateRecord.mock.calls[0][2]));
    expect(body).toMatchObject({ date_precision: "day", occurred_on: "2020-04-03", occurred_year: null,
      occurred_on_approximate: false, ended_on: null });
    for (const key of ["code_system", "code", "code_display"]) expect(body).not.toHaveProperty(key);
  });

  it("a material rename of a coded record waits for a choice; free text clears all three", async () => {
    state.updateRecord.mockResolvedValue(record);
    await edit();
    const input = screen.getByRole("combobox", { name: "Allergy" });
    await userEvent.clear(input); await userEvent.type(input, "Cashew allergy");
    expect(screen.getByRole("alert").textContent).toBe("This name changed. Choose a matching code, or save as free text.");
    expect(saveButton().disabled).toBe(true);
    await userEvent.click(screen.getByRole("button", { name: "Save as free text" }));
    expect(saveButton().disabled).toBe(false);
    await userEvent.click(saveButton());
    await waitFor(() => expect(state.updateRecord).toHaveBeenCalledTimes(1));
    expect(JSON.parse(JSON.stringify(state.updateRecord.mock.calls[0][2])))
      .toMatchObject({ title: "Cashew allergy", code_system: null, code: null, code_display: null });
  });

  it("choosing a code after a rename replaces it", async () => {
    state.updateRecord.mockResolvedValue(record);
    await edit();
    const input = screen.getByRole("combobox", { name: "Allergy" });
    await userEvent.clear(input); await userEvent.type(input, "Peanut");
    await userEvent.click(screen.getByRole("button", { name: "Choose a matching code" }));
    expect(document.activeElement).toBe(input);
    await userEvent.type(input, " ");
    fireEvent.mouseDown(await screen.findByRole("option", { name: /Peanut allergy/ }));
    await waitFor(() => expect(saveButton().disabled).toBe(false));
    await userEvent.click(saveButton());
    await waitFor(() => expect(state.updateRecord).toHaveBeenCalledTimes(1));
    expect(state.updateRecord.mock.calls[0][2]).toMatchObject({ title: "Peanut allergy", code_system: "icd10", code: "Z91.010", code_display: "Peanut allergy" });
  });

  it("shows and edits a year record as a year, never a day", async () => {
    state.updateRecord.mockResolvedValue(record);
    const year: MedicalRecord = { ...record, catalog_repair_status: null, date_precision: "year", occurred_on: null,
      occurred_year: 2015, occurred_on_approximate: true };
    open(year);
    expect(screen.getByText("Around 2015")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: /^Edit$/ }));
    expect(screen.getByRole("radio", { name: "Year only" }).getAttribute("aria-checked")).toBe("true");
    expect(screen.getByLabelText("Year")).toHaveProperty("value", "2015");
    await userEvent.click(saveButton());
    await waitFor(() => expect(state.updateRecord).toHaveBeenCalledTimes(1));
    expect(JSON.parse(JSON.stringify(state.updateRecord.mock.calls[0][2]))).toMatchObject({
      date_precision: "year", occurred_on: null, occurred_year: 2015, occurred_on_approximate: true, ended_on: null });
  });
});

// The reserved onset keys inside `details` are never printed as raw rows; the
// typed onset reads as one canonical "Age at onset" row.
describe("onset in the record detail", () => {
  const condition: MedicalRecord = {
    ...record, record_type: "condition", title: "Glaucoma", is_hereditary: true, code_system: null, code: null,
    code_display: null, catalog_repair_status: null, exclude_from_processing: false,
    details: { onset_age_years: "42", onset_age_precision: "approximate" },
    onset_age_years: 42, onset_age_precision: "approximate",
  };
  it("shows the typed onset once and hides the reserved detail keys", () => {
    open(condition);
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText("Onset around age 42")).toBeTruthy();
    expect(within(dialog).queryByText(/Onset Age Years|Onset Age Precision/)).toBeNull();
    expect(within(dialog).queryByText("approximate")).toBeNull();
  });
  it("says unknown on a condition without an onset, and nothing on an allergy", () => {
    open({ ...condition, details: null, onset_age_years: null, onset_age_precision: "unknown" });
    expect(within(screen.getByRole("dialog")).getByText("Onset age unknown")).toBeTruthy();
    cleanup();
    open(record);
    expect(within(screen.getByRole("dialog")).queryByText(/Onset/)).toBeNull();
  });
});
