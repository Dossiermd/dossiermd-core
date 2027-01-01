// A reversed blood pressure (120/130) and a unit-confusion weight (a "260" typed
// after 82.5 kg) were saved silently. The dialog now asks for a SOFT confirmation first — it
// never blocks, but the first Save surfaces the concern and only the second commits.
//
// A reading whose response was lost (a timeout, a dropped connection, a proxy
// 502 after the server committed) looks exactly like one that never ran, so the person presses
// Save again. Without an Idempotency-Key that second press is a second reading, and without an
// explicit measured_at each attempt was stamped with the server's "now" at the time it arrived.
import { pickMeasurement, pickedMeasurement } from "@/test/pickMeasurement";
import { useRef, useState } from "react";
import { DialogFocusScope } from "@dossiermd/shared/ui/focus";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { VALID_DECIMAL_FORMS, INVALID_DECIMAL_FORMS } from "@/test/decimalForms";
import { AddMeasurementDialog } from "./AddMeasurementDialog";
import { ApiError } from "@/lib/api";
import { DECIMAL_HINT, formatClock, setUserTimeZone } from "@/lib/utils";
import { indexBounds } from "@/lib/measurementBounds";
import { resolvedBand, summaryCase } from "@/test/measurementSummaryFixtures";
import { watchOneRefetch } from "@/test/ownEcho";
import { handleFamilyEvent, setRealtimeStreamLive } from "@/lib/realtime";
import type { Member } from "@/lib/types";

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-19T08:05:00Z"));
});

const state = vi.hoisted(() => ({
  createMeasurement: vi.fn(),
  listMeasurements: vi.fn(),
  listLatestMeasurements: vi.fn(),
  getMeasurementsSummary: vi.fn(),
  setMetricRange: vi.fn(),
  // When the series' previous reading was taken (the dialog's own limit=1 fetch).
  prevAt: "",
  epoch: 1,
  navigate: vi.fn(),
}));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {
    constructor(public status: number, message: string, public detail?: unknown, public isApiResponse = false) { super(message); }
  },
  sessionEpoch: () => state.epoch,
  LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared",
  api: {
    createMeasurement: state.createMeasurement, listMeasurements: state.listMeasurements,
    listLatestMeasurements: state.listLatestMeasurements,
    getMeasurementsSummary: state.getMeasurementsSummary, setMetricRange: state.setMetricRange,
  },
}));

const DAY = 86_400_000;
// Only weight has a history here: 82.5 kg, taken at `state.prevAt`.
const serveHistory = async (_f: string, q: { metric_type?: string }) =>
  q.metric_type === "weight"
    ? [{ id: "p", member_id: "m1", metric_type: "weight", value: 82.5, unit: "kg", measured_at: state.prevAt, canonical_value:82.5,canonical_value2:null,canonical_unit:"kg",canonical_status:"ready",canonical_version:1 }]
    : [];

const authState = vi.hoisted(() => ({
  user: { unit_system: "metric", country: "GB" } as Record<string, unknown>,
}));
// The success toast links to the chart (useNavigate), and these tests render without a router.
vi.mock("react-router-dom", async (orig) => ({
  ...(await orig<typeof import("react-router-dom")>()),
  useNavigate: () => state.navigate,
}));

vi.mock("@/providers/AuthProvider", () => ({
  useAuth: () => ({ user: authState.user }),
}));

vi.mock("@/lib/useMeasurementBounds", () => ({
  useMeasurementBounds: () => indexBounds(undefined),
}));

const member = { id: "m1", display_name: "Alex", is_self: true } as Member;

type Call = [string, Record<string, unknown>, { idempotencyKey?: string } | undefined];
const calls = () => state.createMeasurement.mock.calls as Call[];

function open(extra: Record<string, unknown> = {}) {
  const qc = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={qc}>
      <AddMeasurementDialog familyId="fam1" member={member} {...extra} />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: /Log measurement/ }));
  return qc;
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  state.epoch = 1;
  state.navigate.mockClear();
  setUserTimeZone("UTC");
  state.createMeasurement.mockReset();
  state.createMeasurement.mockResolvedValue({ id: "new" });
  state.listMeasurements.mockReset();
  state.listLatestMeasurements.mockReset();
  state.listLatestMeasurements.mockResolvedValue([]);
  state.listMeasurements.mockImplementation(serveHistory);
  state.getMeasurementsSummary.mockReset();
  state.getMeasurementsSummary.mockRejectedValue(new Error("no summary"));
  state.setMetricRange.mockReset();
  state.setMetricRange.mockResolvedValue({});
  state.prevAt = new Date().toISOString();
  localStorage.clear();
  authState.user = { id: "u1", unit_system: "metric", country: "GB" };
  vi.mocked(toast.success).mockClear();
});
afterEach(() => { setRealtimeStreamLive(false); setUserTimeZone(null); vi.useRealTimers(); });

describe("AddMeasurementDialog soft confirmations", () => {
  it("asks before saving a blood pressure entered systolic/diastolic reversed", async () => {
    state.createMeasurement.mockResolvedValue({});
    open();
    pickMeasurement("blood_pressure");
    fireEvent.change(screen.getByLabelText("Systolic"), { target: { value: "120" } });
    fireEvent.change(screen.getByLabelText("Diastolic"), { target: { value: "130" } });
    // The concern is shown up front; the button still reads plain "Save" — a button labelled
    // "Save anyway" must save (the label follows the action, not the other way round).
    expect(screen.getByText(/swap/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Save anyway/ })).toBeNull();
    // First click acknowledges (no commit yet); the button then reads "Save anyway".
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    expect(state.createMeasurement).not.toHaveBeenCalled();
    // Second click — on "Save anyway" — commits.
    fireEvent.click(screen.getByRole("button", { name: /^Save anyway$/ }));
    await waitFor(() => expect(state.createMeasurement).toHaveBeenCalledTimes(1));
  });

  it("an edit after the acknowledgement asks again, and the button reads Save again", () => {
    open();
    pickMeasurement("blood_pressure");
    fireEvent.change(screen.getByLabelText("Systolic"), { target: { value: "120" } });
    fireEvent.change(screen.getByLabelText("Diastolic"), { target: { value: "130" } });
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    expect(screen.getByRole("button", { name: /^Save anyway$/ })).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Diastolic"), { target: { value: "125" } });
    expect(screen.getByRole("button", { name: /^Save$/ })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    expect(state.createMeasurement).not.toHaveBeenCalled();
  });

  it("asks 'did you mean lb?' before saving a weight that jumped from the last reading", async () => {
    state.createMeasurement.mockResolvedValue({});
    open();
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "181" } });
    // The dialog fetched the series' own newest reading — all-time, one row.
    expect(await screen.findByText(/Did you mean 181 lb\?/)).toBeTruthy();
    expect(state.listMeasurements).toHaveBeenCalledWith("fam1", {
      member_id: "m1",
      metric_type: "weight",
      limit: 1,
    });
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    expect(state.createMeasurement).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: /^Save anyway$/ })).toBeTruthy();
  });

  it("does not nag for an ordinary weight change", async () => {
    state.createMeasurement.mockResolvedValue({});
    open();
    // A slip first, so the previous reading has provably landed before the ordinary value.
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "181" } });
    await screen.findByText(/Did you mean 181 lb\?/);
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "83.2" } });
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    await waitFor(() => expect(state.createMeasurement).toHaveBeenCalledTimes(1));
  });

  it("never compares a switched-to metric against the old series' reading (a first height is no 'big change')", async () => {
    state.createMeasurement.mockResolvedValue({});
    open();
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "181" } });
    await screen.findByText(/Did you mean 181 lb\?/);
    pickMeasurement("height");
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "175" } });
    expect(screen.queryByText(/big change/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    await waitFor(() => expect(state.createMeasurement).toHaveBeenCalledTimes(1));
  });

  it("allows for the time since the last reading — a 5.5 kg change over a month commits on the first Save", async () => {
    state.prevAt = new Date(Date.now() - 30 * DAY).toISOString();
    state.createMeasurement.mockResolvedValue({});
    open();
    // A move a month can't explain proves the previous reading has landed...
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "260" } });
    await screen.findByText(/Save it if it's right/);
    // ...and one it can is not questioned.
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "88" } });
    expect(screen.queryByText(/big change/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    await waitFor(() => expect(state.createMeasurement).toHaveBeenCalledTimes(1));
  });

  it("still offers the other unit when the last reading is two months old", async () => {
    state.prevAt = new Date(Date.now() - 60 * DAY).toISOString();
    open();
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "181" } });
    expect(await screen.findByText(/Did you mean 181 lb\?/)).toBeTruthy();
  });

  it("costs no request for a metric the check doesn't cover", async () => {
    open();
    await waitFor(() => expect(state.listMeasurements).toHaveBeenCalled());
    pickMeasurement("blood_pressure");
    fireEvent.change(screen.getByLabelText("Systolic"), { target: { value: "120" } });
    await new Promise((r) => setTimeout(r, 0));
    expect(
      state.listMeasurements.mock.calls.some(([, q]) => q?.metric_type === "blood_pressure"),
    ).toBe(false);
  });

  // The save refreshes through the shared own-write path — what the server's
  // `measurements` event would reach (every measurement view of the family, the dashboard probe
  // included), so the event's echo can be absorbed instead of refetching everything again.
  it("a save refreshes every measurement view of the family, not only this person's", async () => {
    state.createMeasurement.mockResolvedValue({});
    const qc = open();
    qc.setQueryData(["measurements", "fam1", "dashboard-probe"], []);
    qc.setQueryData(["measurements", "fam2", "m9"], []);
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "82" } });
    // Once the previous reading has landed, so the Save commits rather than acknowledges.
    await waitFor(() => expect(qc.getQueryState(["measurements", "fam1", "m1", "prev", "weight"])?.status).toBe("success"));
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    await waitFor(() => expect(state.createMeasurement).toHaveBeenCalledTimes(1));
    await waitFor(() =>
      expect(qc.getQueryState(["measurements", "fam1", "dashboard-probe"])?.isInvalidated).toBe(true),
    );
    expect(qc.getQueryState(["measurements", "fam2", "m9"])?.isInvalidated).toBe(false);
  });

  it("defaults the glucose unit from the account country, not the imperial toggle", () => {
    authState.user = { id: "u1", unit_system: "imperial", country: "GB" };
    open();
    pickMeasurement("blood_glucose");
    // A UK account gets mmol/L even on imperial (previously mg/dL from the toggle).
    expect((screen.getByLabelText("Unit") as HTMLInputElement).value).toBe("mmol/L");
    authState.user = { id: "u1", unit_system: "metric", country: "US" };
  });

  it("defaults the glucose unit to mg/dL for a US account", () => {
    authState.user = { id: "u1", unit_system: "metric", country: "US" };
    open();
    pickMeasurement("blood_glucose");
    expect((screen.getByLabelText("Unit") as HTMLInputElement).value).toBe("mg/dL");
    authState.user = { id: "u1", unit_system: "metric", country: "GB" };
  });

  it("Escape in the custom-name field closes the suggestions, not the whole dialog", () => {
    open({ knownCustom: ["Ketones"] });
    pickMeasurement("other");
    const name = screen.getByLabelText("Measurement name");
    fireEvent.focus(name);
    fireEvent.change(name, { target: { value: "Ke" } });
    expect(screen.getByRole("listbox")).toBeTruthy();
    fireEvent.keyDown(name, { key: "Escape" });
    // The dialog is still open — the field did not eat the whole form — and the list is closed.
    expect(screen.getByRole("dialog")).toBeTruthy();
    expect(screen.queryByRole("listbox")).toBeNull();
    // With nothing left to close, the next Escape closes the dialog as usual.
    fireEvent.keyDown(name, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  // The U9 guard must not outlive the popover it guards: it stuck on after a keyboard user
  // tabbed out of the name field, or switched the metric away from Other, and every later
  // Escape — in any field, in any later opening of the dialog — was swallowed.
  it("Escape still closes the dialog after tabbing out of the name field", () => {
    open({ knownCustom: ["Ketones"] });
    pickMeasurement("other");
    const name = screen.getByLabelText("Measurement name");
    fireEvent.focus(name);
    fireEvent.change(name, { target: { value: "Ke" } });
    fireEvent.blur(name); // Tab: focus leaves, no pointer event
    fireEvent.focus(screen.getByLabelText("Value"));
    fireEvent.keyDown(screen.getByLabelText("Value"), { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("Escape still closes the dialog after switching the metric away from Other", () => {
    open({ knownCustom: ["Ketones"] });
    pickMeasurement("other");
    const name = screen.getByLabelText("Measurement name");
    fireEvent.focus(name);
    fireEvent.change(name, { target: { value: "Ke" } });
    pickMeasurement("weight");
    fireEvent.keyDown(screen.getByLabelText("Value"), { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    // ...and in the next opening too.
    fireEvent.click(screen.getByRole("button", { name: /Log measurement/ }));
    fireEvent.keyDown(screen.getByLabelText("Value"), { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });


});

describe("AddMeasurementDialog retries", () => {
  it("a saved reading refreshes the readings and the bell once each", async () => {
    const qc = open();
    const readings = watchOneRefetch(qc, "fam1", "measurements");
    const bell = watchOneRefetch(qc, "fam1", "notifications");
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "83.2" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calls()).toHaveLength(1));
    await Promise.all([readings(), bell()]);
  });

  it("response loss keeps the editor and Retry acknowledges an ids-only replay", async () => {
    state.createMeasurement.mockRejectedValueOnce(new Error("response lost"))
      .mockResolvedValueOnce({ id: "saved-1", idempotent_replay: true });
    open();
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "83.2" } });
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "Fictional seated reading" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByText("We couldn't confirm whether this was saved. Your details are still here.");
    const first = structuredClone(calls()[0]);
    expect(screen.getByLabelText("Value")).toHaveProperty("value", "83.2");
    expect(screen.getByLabelText("Value").matches(":disabled")).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(calls()).toHaveLength(2));
    expect(calls()[1]).toEqual(first);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(toast.success).toHaveBeenCalledTimes(1);
  });

  it.each(["Close", "Cancel", "Escape"])("hide_reopen_retains_uncertain_attempt via %s", async (close) => {
    state.createMeasurement.mockRejectedValueOnce(new Error("response lost"));
    open({ defaultMetric: "other", defaultCustom: "Fictional custom" });
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "1.2" } });
    fireEvent.change(screen.getByLabelText("Unit"), { target: { value: "points" } });
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "Fictional note" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByRole("button", { name: "Retry" });
    const first = structuredClone(calls()[0]);
    if (close === "Escape") fireEvent.keyDown(screen.getByLabelText("Value"), { key: "Escape" });
    else fireEvent.click(screen.getByRole("button", { name: close }));
    await screen.findByText("This save hasn't been confirmed. Leave this form?");
    fireEvent.click(screen.getByRole("button", { name: "Keep editing" }));
    expect(screen.getByLabelText("Notes")).toHaveProperty("value", "Fictional note");
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: /Log measurement/ }));
    expect(pickedMeasurement()).toBe("other:Fictional custom");
    expect(screen.getByLabelText("Unit")).toHaveProperty("value", "points");
    expect(screen.getByLabelText("Notes")).toHaveProperty("value", "Fictional note");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(calls()).toHaveLength(2));
    expect(calls()[1]).toEqual(first);
  });

  it("controlled initial opening preserves reminder defaults and confirms host close", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const ui = (isOpen: boolean) => <QueryClientProvider client={qc}>
      <AddMeasurementDialog familyId="fam1" member={member} defaultMetric="other" defaultCustom="Fictional custom" hideTrigger open={isOpen} onOpenChange={vi.fn()} />
    </QueryClientProvider>;
    const view = render(ui(true));
    expect(pickedMeasurement()).toBe("other:Fictional custom");
    expect(screen.getByLabelText("Date")).toHaveProperty("value", "2026-10-16");
    state.createMeasurement.mockRejectedValueOnce(new Error("response lost"));
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "10" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByRole("button", { name: "Retry" });
    view.rerender(ui(false));
    fireEvent.click(await screen.findByRole("button", { name: "Keep editing" }));
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  });

  it("another person never gets a tile for this person's own series", () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const ui = (m: Member) => <QueryClientProvider client={qc}>
      <AddMeasurementDialog familyId="fam1" member={m} open hideTrigger defaultMetric="other" defaultCustom="Ketones" />
    </QueryClientProvider>;
    const view = render(ui(member));
    expect(pickedMeasurement()).toBe("other:Ketones");
    view.rerender(ui({ ...member, id: "m2", display_name: "Maya" }));
    expect(screen.queryByRole("radio", { name: "Ketones" })).toBeNull();
    expect(pickedMeasurement()).toBe("other");
  });

  it("an own series last logged long ago is in the list, with its unit", async () => {
    state.listLatestMeasurements.mockResolvedValue([{ id: "k", member_id: "m1", metric_type: "other", custom_metric: "Ketones", value: 1.4, unit: "mmol/L", source: "home_test", measured_at: "2026-01-02T08:00:00Z" }]);
    open();
    await screen.findByRole("radio", { name: "Ketones" });
    pickMeasurement("other:Ketones");
    expect(screen.getByLabelText(/^Unit/)).toHaveProperty("value", "mmol/L");
  });

  it("choosing the measurement already chosen closes the list and keeps the value", () => {
    open();
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "82" } });
    pickMeasurement("weight");
    expect(screen.queryByRole("combobox", { name: "Search measurements" })).toBeNull();
    expect(screen.getByLabelText("Value")).toHaveProperty("value", "82");
    expect(document.activeElement).toBe(screen.getByRole("radio", { checked: true }));
  });

  it("double_submit_before_rerender sends once", async () => {
    let finish!: (v: unknown) => void;
    state.createMeasurement.mockImplementationOnce(() => new Promise((r) => { finish = r; }));
    open();
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "83.2" } });
    const form = screen.getByRole("button", { name: "Save" }).closest("form")!;
    await act(async () => { fireEvent.submit(form); fireEvent.submit(form); });
    expect(calls()).toHaveLength(1);
    await act(async () => { finish({ id: "saved-1" }); });
  });

  it.each(["session", "unit"])("late_success_after_%s_change_is_ignored", async (change) => {
    let finish!: (v: unknown) => void;
    state.createMeasurement.mockImplementationOnce(() => new Promise((r) => { finish = r; }));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const onSaved = vi.fn();
    const ui = (familyId: string) => <QueryClientProvider client={qc}>
      <AddMeasurementDialog familyId={familyId} member={member} onSaved={onSaved} />
    </QueryClientProvider>;
    const view = render(ui("fam1"));
    fireEvent.click(screen.getByRole("button", { name: /Log measurement/ }));
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "83.2" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calls()).toHaveLength(1));
    qc.setQueryData(["measurements", "fam1", "probe"], []);
    qc.setQueryData(["measurements", "fam2", "probe"], []);
    setRealtimeStreamLive(true);
    handleFamilyEvent(qc, "fam1", "measurements", true);
    qc.setQueryData(["notifications", "fam1"], []);
    handleFamilyEvent(qc, "fam1", "notifications", true);
    setRealtimeStreamLive(false);
    if (change === "session") {
      state.epoch++;
      authState.user = { ...authState.user, id: "u2" };
    }
    view.rerender(ui(change === "unit" ? "fam2" : "fam1"));
    await act(async () => { finish({ id: "saved-1" }); });
    expect(toast.success).not.toHaveBeenCalled();
    expect(onSaved).not.toHaveBeenCalled();
    expect(state.navigate).not.toHaveBeenCalled();
    for (const f of ["fam1", "fam2"]) {
      expect(qc.getQueryState(["measurements", f, "probe"])?.isInvalidated).toBe(false);
    }
    // The bell is the family's, whoever is on screen now.
    expect(qc.getQueryState(["notifications", "fam1"])?.isInvalidated).toBe(true);
    expect(screen.getByLabelText("Value")).toHaveProperty("value", "");
  });

  it("freezes account-zone time, paired values and notes across Retry", async () => {
    setUserTimeZone("Asia/Kathmandu");
    state.createMeasurement.mockRejectedValueOnce(new Error("response lost"));
    open({ defaultMetric: "blood_pressure" });
    fireEvent.change(screen.getByLabelText("Systolic"), { target: { value: "120" } });
    fireEvent.change(screen.getByLabelText("Diastolic"), { target: { value: "80" } });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-16" } });
    fireEvent.change(screen.getByLabelText("Time"), { target: { value: "08:15" } });
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "Fictional paired reading" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByRole("button", { name: "Retry" });
    expect(calls()[0][1]).toMatchObject({
      measured_at: "2026-10-16T02:30:00.000Z", value: 120, value2: 80,
      notes: "Fictional paired reading", unit: "mmHg",
    });
    setUserTimeZone("Europe/London");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(calls()).toHaveLength(2));
    expect(calls()[1]).toEqual(calls()[0]);
  });

  it("six elapsed days parks the original attempt without sending or rotating its key", async () => {
    state.createMeasurement.mockRejectedValueOnce(new Error("response lost"));
    open();
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "83.2" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByRole("button", { name: "Retry" });
    vi.setSystemTime(new Date("2026-10-22T12:00:00Z"));
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByText("This attempt is too old to retry safely. Check your saved history before starting a new entry.");
    expect(calls()).toHaveLength(1);
    expect(screen.getByLabelText("Value")).toHaveProperty("value", "83.2");
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });

  const save = async (n: number) => {
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(state.createMeasurement).toHaveBeenCalledTimes(n));
  };
  // An ordinary change from the 82.5 kg history, once that history has landed — so every Save
  // here commits rather than acknowledging a soft prompt.
  const typeOrdinary = async (qc: QueryClient, value: string, who = "m1") => {
    await waitFor(() =>
      expect(qc.getQueryState(["measurements", "fam1", who, "prev", "weight"])?.status).toBe("success"),
    );
    fireEvent.change(screen.getByLabelText("Value"), { target: { value } });
  };

  it("aMeasurementRetryReusesTheKey", async () => {
    state.createMeasurement.mockReset();
    state.createMeasurement.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "m1" });
    const qc = open();
    await typeOrdinary(qc, "82.9");
    await save(1);
    await screen.findByRole("button", { name: "Retry" });
    vi.setSystemTime(new Date("2026-10-16T13:00:00Z"));
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(calls()).toHaveLength(2));

    const [first, retry] = calls();
    expect(first[2]?.idempotencyKey).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(retry[2]?.idempotencyKey).toBe(first[2]?.idempotencyKey);
    // "Now" is the moment of the first Save, sent explicitly and unchanged on the retry.
    expect(typeof first[1].measured_at).toBe("string");
    expect(retry[1].measured_at).toBe(first[1].measured_at);
  });

  it("aNewReadingAfterASaveGetsANewKey", async () => {
    const qc = open();
    await typeOrdinary(qc, "82.9");
    await save(1);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Save" })).toBeNull());

    fireEvent.click(screen.getByRole("button", { name: /log measurement/i }));
    await typeOrdinary(qc, "83.1");
    await save(2);
    const [first, second] = calls();
    expect(second[2]?.idempotencyKey).toBeTruthy();
    expect(second[2]?.idempotencyKey).not.toBe(first[2]?.idempotencyKey);
  });

  it("an uncertain reading locks person, metric and every editable detail", async () => {
    state.createMeasurement.mockRejectedValueOnce(new Error("response lost"));
    const sam = { id: "m2", display_name: "Sam" } as Member;
    const qc = open({ members: [member, sam] });
    await typeOrdinary(qc, "82.9");
    await save(1);
    await screen.findByRole("button", { name: "Retry" });
    for (const tile of screen.getAllByRole("radio")) expect(tile.matches(":disabled")).toBe(true);
    for (const label of ["Person", "Value", "Unit", "Date", "Time", "Notes"]) {
      expect(screen.getByLabelText(label).matches(":disabled")).toBe(true);
    }
    expect(screen.getByRole("button", { name: "Now" }).matches(":disabled")).toBe(true);
    fireEvent.submit(screen.getByRole("button", { name: "Save" }).closest("form")!);
    expect(calls()).toHaveLength(1);
  });

  // W2A resolves the frozen attempt before a different person/metric can start a new create.
  // Keep the original key-isolation regressions through that explicit acknowledgement.
  it("a retry for a different person is a new reading, under a new key", async () => {
    state.createMeasurement.mockRejectedValueOnce(new Error("response lost"))
      .mockResolvedValueOnce({ id: "first", idempotent_replay: true });
    const sam = { id: "m2", display_name: "Sam" } as Member;
    const qc = open({ members: [member, sam] });
    await typeOrdinary(qc, "82.9");
    await save(1);
    await screen.findByRole("button", { name: "Retry" });
    expect(screen.getByLabelText("Person").matches(":disabled")).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(calls()[1]).toEqual(calls()[0]);

    fireEvent.click(screen.getByRole("button", { name: /Log measurement/ }));
    fireEvent.change(screen.getByLabelText("Person"), { target: { value: "m2" } });
    await typeOrdinary(qc, "82.9", "m2");
    await save(3);
    const [first, , second] = calls();
    expect(first[1].member_id).toBe("m1");
    expect(second[1].member_id).toBe("m2");
    expect(second[2]?.idempotencyKey).toBeTruthy();
    expect(second[2]?.idempotencyKey).not.toBe(first[2]?.idempotencyKey);
  });

  it("a save after switching metric is a new reading, under a new key", async () => {
    state.createMeasurement.mockRejectedValueOnce(new Error("response lost"))
      .mockResolvedValueOnce({ id: "first", idempotent_replay: true });
    const qc = open();
    await typeOrdinary(qc, "82.9");
    await save(1);
    await screen.findByRole("button", { name: "Retry" });
    for (const tile of screen.getAllByRole("radio")) expect(tile.matches(":disabled")).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(calls()[1]).toEqual(calls()[0]);

    fireEvent.click(screen.getByRole("button", { name: /Log measurement/ }));
    pickMeasurement("height");
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "175" } });
    await save(3);
    const [first, , second] = calls();
    expect(first[1].metric_type).toBe("weight");
    expect(second[1].metric_type).toBe("height");
    expect(second[2]?.idempotencyKey).toBeTruthy();
    expect(second[2]?.idempotencyKey).not.toBe(first[2]?.idempotencyKey);
  });

  // A keyed replay answers with the id alone ({id, idempotent_replay}); the confirmation must
  // still say what was logged rather than reading series fields the reply doesn't carry.
  it("names the series it logged when the save was a replay", async () => {
    state.createMeasurement.mockResolvedValue({ id: "m1", idempotent_replay: true });
    const qc = open();
    await typeOrdinary(qc, "82.9");
    await save(1);
    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith("Weight logged for Alex", expect.anything()),
    );
  });
});

describe("registry entry refusals", () => {
  it("keeps blank hints and rejects negative typing before registry validation", () => {
    open();
    pickMeasurement("blood_pressure");
    expect(screen.getAllByPlaceholderText("Tap to enter")).toHaveLength(2);
    for (const label of ["Systolic", "Diastolic"]) {
      const input = screen.getByLabelText(label) as HTMLInputElement;
      fireEvent.change(input, { target: { value: "-5" } });
      expect(input.value).toBe("");
      fireEvent.change(input, { target: { value: "80,2" } });
      fireEvent.change(input, { target: { value: "−5" } });
      expect(input.value).toBe("80,2");
    }
    expect(calls()).toHaveLength(0);
  });

  it("retains zero weight for the registry refusal and signed custom values", () => {
    open();
    const input = screen.getByLabelText("Value") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "0" } });
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    expect(input.value).toBe("0");
    expect(screen.getByRole("alert").textContent).toBe("Enter Weight between 0.2 and 650 kg.");
    expect(calls()).toHaveLength(0);
    pickMeasurement("other");
    fireEvent.change(input, { target: { value: "-2,5" } });
    expect(input.value).toBe("-2,5");
  });

  const fill = (metric = "blood_glucose", value = "6,2") => {
    pickMeasurement(metric);
    fireEvent.change(screen.getByLabelText(metric === "blood_pressure" ? "Systolic" : "Value"), { target: { value } });
  };
  it("pasted comma decimals remain text and save numerically", async () => {
    open(); fill();
    const field = screen.getByLabelText("Value");
    expect(field.getAttribute("type")).toBe("text");
    expect(field.getAttribute("inputmode")).toBe("decimal");
    expect(field).toHaveProperty("value", "6,2");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calls()[0]?.[1].value).toBe(6.2));
  });
  it.each(["1.234,5", "1,2.3"])("refuses %s with the hint and keeps the text", (raw) => {
    open(); fill("blood_glucose", raw);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByRole("alert").textContent).toBe(DECIMAL_HINT);
    expect(screen.getByLabelText("Value")).toHaveProperty("value", raw);
    expect(screen.getByLabelText("Value").getAttribute("aria-invalid")).toBe("true");
    expect(state.createMeasurement).not.toHaveBeenCalled();
  });
  it("validates the paired comma decimal too", async () => {
    open(); fill("blood_pressure", "120,5");
    fireEvent.change(screen.getByLabelText("Diastolic"), { target: { value: "80,2" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calls()[0]?.[1]).toMatchObject({ value: 120.5, value2: 80.2 }));
  });
  it("refuses the exact hard boundary overflow inline before confirmation", () => {
    open(); fill("blood_glucose", "1081.0920001");
    fireEvent.change(screen.getByLabelText("Unit"), { target: { value: "mg/dL" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByRole("alert").textContent).toBe("Enter Blood glucose between 5.40546 and 1081.092 mg/dL.");
    expect(state.createMeasurement).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Value")).toHaveProperty("value", "1081.0920001");
  });
  it("uses selected-unit soft copy; Go back keeps the draft and Save anyway writes once", async () => {
    open(); fill("blood_glucose", "999");
    fireEvent.change(screen.getByLabelText("Unit"), { target: { value: "mg/dL" } });
    expect(screen.getByRole("status").textContent).toBe("999 mg/dL is outside the usual entry range of 54.0546–360.364 mg/dL. Check the value and unit before saving.");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    fireEvent.click(screen.getByRole("button", { name: "Go back" }));
    expect(screen.getByLabelText("Value")).toHaveProperty("value", "999");
    expect(state.createMeasurement).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    fireEvent.click(screen.getByRole("button", { name: "Save anyway" }));
    await waitFor(() => expect(calls()).toHaveLength(1));
  });
  it("unusual wins over swapped BP, and urgent possible values remain loggable", async () => {
    open(); fill("blood_pressure", "220");
    fireEvent.change(screen.getByLabelText("Diastolic"), { target: { value: "220" } });
    expect(screen.getByRole("status").textContent).toMatch(/^220 mmHg is outside/);
    expect(screen.queryByText(/did you swap/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    fireEvent.click(screen.getByRole("button", { name: "Save anyway" }));
    await waitFor(() => expect(calls()).toHaveLength(1));
  });
  it("keeps the typed comma decimal in the unusual add prompt", () => {
    open({ defaultMetric: "temperature" });
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "41,5" } });
    expect(screen.getByText("41,5 °C is outside the usual entry range of 35–40 °C. Check the value and unit before saving.")).toBeTruthy();
    expect(state.createMeasurement).not.toHaveBeenCalled();
  });
  it("a server unit refusal retains the full draft and retry key without success effects", async () => {
    state.createMeasurement.mockRejectedValueOnce(new ApiError(422, "refused", { code: "measurement_unit_unsupported", metric_type: "blood_glucose", field: "unit", entered_unit: "mmol/L", allowed_units: ["mmol/L", "mg/dL"] }, true));
    const qc = open(); fill();
    qc.setQueryData(["measurements", "fam1", "probe"], []);
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-09-01" } });
    fireEvent.change(screen.getByLabelText("Time"), { target: { value: "10:12" } });
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "after lunch" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Check the highlighted details and try again.");
    expect(screen.getByText("Choose a supported unit for Blood glucose: mmol/L, mg/dL. Your entry is still here.")).toBeTruthy();
    expect(screen.getByLabelText("Unit").getAttribute("aria-describedby")).toBe("ms-error");
    expect(screen.getByLabelText("Value")).toHaveProperty("value", "6,2");
    expect(screen.getByLabelText("Notes")).toHaveProperty("value", "after lunch");
    expect(screen.getByLabelText("Date")).toHaveProperty("value", "2026-09-01");
    expect(screen.getByLabelText("Time")).toHaveProperty("value", "10:12");
    expect(screen.getByRole("dialog")).toBeTruthy();
    expect(toast.success).not.toHaveBeenCalled();
    expect(qc.getQueryState(["measurements", "fam1", "probe"])?.isInvalidated).toBe(false);
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "6,3" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calls()).toHaveLength(2));
    expect(calls()[1][2]?.idempotencyKey).toBe(calls()[0][2]?.idempotencyKey);
    expect(calls()[1][1]).toMatchObject({ ...calls()[0][1], value: 6.3 });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });
  it.each([["lbs", "lb"], ["Kilogrammes", "kg"], ["cups", "kg"]])("a remembered %s becomes %s", (stored, expected) => {
    localStorage.setItem("mm.unit.weight", stored); open();
    expect(screen.getByLabelText("Unit")).toHaveProperty("value", expected);
  });
});

it("previous_excluded_reading_cannot_drive_jump_warning", async () => {
  state.listMeasurements.mockResolvedValue([{id:"excluded",member_id:"m1",metric_type:"weight",value:82.5,unit:"kg",measured_at:"2026-10-16T08:00:00Z",canonical_status:"unconvertible",canonical_version:1,canonical_value:null}]);
  const qc=open();
  fireEvent.change(screen.getByLabelText("Value"),{target:{value:"181"}});
  await waitFor(()=>expect(qc.getQueryState(["measurements","fam1","m1","prev","weight"])?.status).toBe("success"));
  expect(screen.queryByText(/Did you mean 181 lb/)).toBeNull();
});

// DECIMAL_FORM_CASE D01.value
// DECIMAL_FORM_CASE D01.value2
describe("measurement decimal real-save matrix", () => {
  it.each(VALID_DECIMAL_FORMS)("commaAndDotReachTheRealSave %s", async (raw, expected) => {
    open();
    pickMeasurement("blood_glucose");
    const field = screen.getByLabelText("Value");
    fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field);
    expect(field).toHaveProperty("value", raw);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    const anyway = screen.queryByRole("button", { name: "Save anyway" }); if (anyway) fireEvent.click(anyway);
    await waitFor(() => expect(state.createMeasurement).toHaveBeenCalledTimes(1));
    expect(calls()[0][1]).toMatchObject({ member_id: "m1", metric_type: "blood_glucose", value: expected, unit: "mmol/L" });
  });
  it.each(["Systolic", "Diastolic"])("malformedNonblankBlocksTheRealSave %s", label => {
    open();
    pickMeasurement("blood_pressure");
    fireEvent.change(screen.getByLabelText("Systolic"), { target: { value: "120,5" } });
    fireEvent.change(screen.getByLabelText("Diastolic"), { target: { value: "80,5" } });
    for (const raw of INVALID_DECIMAL_FORMS.filter(raw => raw !== "−6" && raw !== "1E-7")) {
      fireEvent.change(screen.getByLabelText(label), { target: { value: raw } });
      fireEvent.click(screen.getByRole("button", { name: "Save" }));
      expect(state.createMeasurement).not.toHaveBeenCalled();
      expect(screen.getByLabelText(label)).toHaveProperty("value", raw);
    }
  });
});

it("associates the paired values with one visible group hint", () => {
  open();
  pickMeasurement("blood_pressure");
  expect(screen.getAllByText(DECIMAL_HINT)).toHaveLength(1);
  for (const label of ["Systolic", "Diastolic"]) {
    const described = screen.getByLabelText(label).getAttribute("aria-describedby")!.split(/\s+/);
    expect(described.map(id => document.getElementById(id)?.textContent)).toContain(DECIMAL_HINT);
  }
});

afterEach(() => vi.useRealTimers());


it("untouched controlled Cancel restores its launcher once without submitting", async () => {
  function Controlled() {
    const [shown, setShown] = useState(false);
    const launcher = useRef<HTMLButtonElement>(null);
    return <DialogFocusScope returnFocusRef={launcher}>
      <button ref={launcher} onClick={() => setShown(true)}>Record reading</button>
      <AddMeasurementDialog familyId="fam1" member={member} hideTrigger open={shown} onOpenChange={setShown} />
    </DialogFocusScope>;
  }
  const qc = new QueryClient({defaultOptions: {queries: {retry: false}}});
  render(<QueryClientProvider client={qc}><Controlled /></QueryClientProvider>);
  const launcher = screen.getByRole("button", {name: "Record reading"});
  launcher.focus(); fireEvent.click(launcher);
  const returned = vi.fn(); launcher.addEventListener("focus", returned);
  const cancel = screen.getByRole("button", {name: "Cancel"});
  expect(cancel.getAttribute("type")).toBe("button");
  fireEvent.click(cancel);
  await waitFor(() => expect(document.activeElement).toBe(launcher));
  expect(returned).toHaveBeenCalledTimes(1); expect(calls()).toHaveLength(0);
  expect(screen.queryByRole("dialog")).toBeNull();
});

// ---- Keep-open single readings and the day sheet ----
const lost = () => new Error("response lost");
function fillDayRow(index: number, time: string, value: string, value2?: string) {
  const row = within(screen.getByRole("group", { name: `Reading ${index}` }));
  fireEvent.change(row.getByLabelText("Time"), { target: { value: time } });
  fireEvent.change(row.getByLabelText(value2 === undefined ? "Value" : "Systolic"), { target: { value } });
  if (value2 !== undefined) fireEvent.change(row.getByLabelText("Diastolic"), { target: { value: value2 } });
}
const keys = () => calls().map((c) => c[2]?.idempotencyKey);

describe("keep-open single reading", () => {
  it("keeps scope and focuses the next blank reading after acknowledgement", async () => {
    const onSaved = vi.fn();
    const onOpenChange = vi.fn();
    open({ defaultMetric: "other", defaultCustom: "Ketones & AM", onSaved, onOpenChange });
    fireEvent.change(screen.getByLabelText("Unit"), { target: { value: "mmol/L" } });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-15" } });
    fireEvent.change(screen.getByLabelText("Time"), { target: { value: "08:15" } });
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "1.2" } });
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "Fictional note" } });
    fireEvent.click(screen.getByRole("button", { name: "Save & add another" }));
    await waitFor(() => expect(calls()).toHaveLength(1));
    await waitFor(() => expect(screen.getByLabelText("Time")).toHaveProperty("value", "08:16"));
    expect(calls()[0][1]).toMatchObject({ custom_metric: "Ketones & AM", unit: "mmol/L", value: 1.2,
      measured_at: "2026-10-15T08:15:00.000Z", notes: "Fictional note" });
    expect(pickedMeasurement()).toBe("other:Ketones & AM");
    expect(screen.getByLabelText("Unit")).toHaveProperty("value", "mmol/L");
    expect(screen.getByLabelText("Date")).toHaveProperty("value", "2026-10-15");
    expect(screen.getByLabelText("Value")).toHaveProperty("value", "");
    expect(screen.getByLabelText("Notes")).toHaveProperty("value", "");
    expect(document.activeElement).toBe(screen.getByLabelText("Value"));
    expect(screen.getByText("Reading saved. Add the next reading.")).toBeTruthy();
    expect(onSaved).toHaveBeenCalledTimes(1);
    expect(onOpenChange).not.toHaveBeenCalledWith(false);
    expect(toast.success).not.toHaveBeenCalled();
    // The next reading is sent at its generated instant, under a new key.
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "1.3" } });
    fireEvent.click(screen.getByRole("button", { name: "Save & add another" }));
    await waitFor(() => expect(calls()).toHaveLength(2));
    expect(calls()[1][1]).toMatchObject({ measured_at: "2026-10-15T08:16:00.000Z", value: 1.3, unit: "mmol/L" });
    expect(keys()[1]).not.toBe(keys()[0]);
  });

  it("uses the chart unit over the remembered unit and retains it after another", async () => {
    localStorage.setItem("mm.unit.weight", "kg");
    state.listMeasurements.mockResolvedValue([]);
    open({ defaultMetric: "weight", initialUnit: "lb" });
    expect(screen.getByLabelText("Unit")).toHaveProperty("value", "lb");
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "160" } });
    fireEvent.click(screen.getByRole("button", { name: "Save & add another" }));
    await waitFor(() => expect(calls()).toHaveLength(1));
    expect(calls()[0][1]).toMatchObject({ metric_type: "weight", unit: "lb", value: 160 });
    await waitFor(() => expect(screen.getByLabelText("Value")).toHaveProperty("value", ""));
    expect(screen.getByLabelText("Unit")).toHaveProperty("value", "lb");
  });

  it("omitted or null initialUnit keeps the remembered unit; opening writes no preference", () => {
    localStorage.setItem("mm.unit.weight", "kg");
    open({ defaultMetric: "weight", initialUnit: null });
    expect(screen.getByLabelText("Unit")).toHaveProperty("value", "kg");
    localStorage.clear();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(localStorage.getItem("mm.unit.weight")).toBeNull();
  });

  it("an explicit empty initialUnit opens a custom series unitless", () => {
    open({ defaultMetric: "other", defaultCustom: "Ketones & AM", initialUnit: "" });
    expect(screen.getByLabelText("Unit")).toHaveProperty("value", "");
  });

  it("later parent default changes do not overwrite an open draft; a fresh opening adopts them", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    state.listMeasurements.mockResolvedValue([]);
    const ui = (u: string) => <QueryClientProvider client={qc}>
      <AddMeasurementDialog familyId="fam1" member={member} defaultMetric="weight" initialUnit={u} />
    </QueryClientProvider>;
    const view = render(ui("lb"));
    fireEvent.click(screen.getByRole("button", { name: /Log measurement/ }));
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "160" } });
    view.rerender(ui("kg"));
    expect(screen.getByLabelText("Unit")).toHaveProperty("value", "lb");
    expect(screen.getByLabelText("Value")).toHaveProperty("value", "160");
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: /Log measurement/ }));
    expect(screen.getByLabelText("Unit")).toHaveProperty("value", "kg");
  });

  it("ten kept-open saves have ten distinct keys and the retained person", async () => {
    const sam = { id: "m2", display_name: "Sam" } as Member;
    open({ members: [member, sam], defaultMetric: "heart_rate" });
    fireEvent.change(screen.getByLabelText("Person"), { target: { value: "m2" } });
    for (let i = 0; i < 10; i++) {
      fireEvent.change(screen.getByLabelText("Value"), { target: { value: String(60 + i) } });
      fireEvent.click(screen.getByRole("button", { name: "Save & add another" }));
      await waitFor(() => expect(calls()).toHaveLength(i + 1));
      await waitFor(() => expect(screen.getByLabelText("Value")).toHaveProperty("value", ""));
    }
    expect(new Set(keys()).size).toBe(10);
    expect(calls().every((c) => c[1].member_id === "m2" && c[1].metric_type === "heart_rate")).toBe(true);
    expect(screen.getByLabelText("Person")).toHaveProperty("value", "m2");
  });

  it("unknown Retry preserves the disposition and advances once", async () => {
    const onSaved = vi.fn();
    state.createMeasurement.mockRejectedValueOnce(lost()).mockResolvedValueOnce({ id: "r1", idempotent_replay: true });
    open({ defaultMetric: "heart_rate", onSaved });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-15" } });
    fireEvent.change(screen.getByLabelText("Time"), { target: { value: "08:15" } });
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "70" } });
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "Fictional" } });
    fireEvent.click(screen.getByRole("button", { name: "Save & add another" }));
    await screen.findByRole("button", { name: "Retry" });
    // Nothing advanced on the failure; the draft is intact.
    expect(screen.getByLabelText("Time")).toHaveProperty("value", "08:15");
    expect(screen.getByLabelText("Value")).toHaveProperty("value", "70");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(calls()).toHaveLength(2));
    expect(calls()[1]).toEqual(calls()[0]);
    await waitFor(() => expect(screen.getByLabelText("Time")).toHaveProperty("value", "08:16"));
    expect(screen.queryByRole("dialog")).not.toBeNull();
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  const SERVER_NOW = Date.parse("2026-10-14T09:30:00Z");
  const future = async (loc = ["body", "measured_at"]) => {
    const { ApiError: Err } = await import("@/lib/api");
    const refusal = new Err(422, "Value error, measured_at cannot be in the future", [{ loc, msg: "Value error", type: "value_error" }], true);
    return Object.assign(refusal, { serverTimeMs: SERVER_NOW });
  };

  it("a fast clock's reading taken now is saved with the server's time, under the same key", async () => {
    state.createMeasurement.mockRejectedValueOnce(await future()).mockResolvedValueOnce({ id: "r1" });
    const onOpenChange = vi.fn();
    open({ defaultMetric: "heart_rate", onOpenChange });
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "70" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(calls()).toHaveLength(2);
    expect(calls()[0][1].measured_at).toBeTruthy();
    const { measured_at, ...rest } = calls()[1][1];
    expect(rest).toEqual({ ...calls()[0][1], measured_at: undefined });
    expect(Math.abs(Date.parse(measured_at as string) - SERVER_NOW)).toBeLessThan(5_000);
    expect(keys()[1]).toBe(keys()[0]);
  });

  it("the reading after a corrected one starts from the server's time", async () => {
    state.createMeasurement.mockRejectedValueOnce(await future()).mockResolvedValue({ id: "r1" });
    open({ defaultMetric: "heart_rate" });
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "70" } });
    fireEvent.click(screen.getByRole("button", { name: "Save & add another" }));
    await waitFor(() => expect(screen.getByLabelText("Date")).toHaveProperty("value", "2026-10-14"));
    // The one after that too, though the server took this time as it was.
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "71" } });
    fireEvent.click(screen.getByRole("button", { name: "Save & add another" }));
    await waitFor(() => expect(calls()).toHaveLength(3));
    await waitFor(() => expect(screen.getByLabelText("Value")).toHaveProperty("value", ""));
    expect(screen.getByLabelText("Date")).toHaveProperty("value", "2026-10-14");
    // The clock was set right meanwhile: the server takes its time, and the next one follows it.
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-15" } });
    fireEvent.change(screen.getByLabelText("Time"), { target: { value: "08:15" } });
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "72" } });
    fireEvent.click(screen.getByRole("button", { name: "Save & add another" }));
    await waitFor(() => expect(screen.getByLabelText("Time")).toHaveProperty("value", "08:16"));
    expect(screen.getByLabelText("Date")).toHaveProperty("value", "2026-10-15");
  });

  it("a corrected time whose answer was lost is sent again unchanged", async () => {
    state.createMeasurement.mockRejectedValueOnce(await future()).mockRejectedValueOnce(new TypeError("lost")).mockResolvedValueOnce({ id: "r1" });
    open({ defaultMetric: "heart_rate" });
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "70" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(calls()).toHaveLength(3));
    expect(calls()[2]).toEqual(calls()[1]);
  });

  it.each([
    ["a time typed in", ["body", "measured_at"], true],
    ["another refused field", ["body", "value"], false],
  ])("never restamps %s", async (_what, loc, typed) => {
    state.createMeasurement.mockRejectedValueOnce(await future(loc));
    open({ defaultMetric: "heart_rate" });
    if (typed) {
      fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-15" } });
      fireEvent.change(screen.getByLabelText("Time"), { target: { value: "08:15" } });
    }
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "70" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByRole("alert");
    expect(screen.queryByText(/Check the date and time set on this device/) !== null).toBe(typed);
    expect(calls()).toHaveLength(1);
  });

  it("a 422 does not advance, and the correction keeps the key", async () => {
    const { ApiError: Err } = await import("@/lib/api");
    state.createMeasurement.mockRejectedValueOnce(new Err(422, "bad", { code: "x" }, true)).mockResolvedValueOnce({ id: "r1" });
    open({ defaultMetric: "heart_rate" });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-15" } });
    fireEvent.change(screen.getByLabelText("Time"), { target: { value: "08:15" } });
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "70" } });
    fireEvent.click(screen.getByRole("button", { name: "Save & add another" }));
    await screen.findByText(/Check the highlighted details/);
    expect(screen.getByLabelText("Time")).toHaveProperty("value", "08:15");
    expect(screen.getByLabelText("Value")).toHaveProperty("value", "70");
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "71" } });
    fireEvent.click(screen.getByRole("button", { name: "Save & add another" }));
    await waitFor(() => expect(calls()).toHaveLength(2));
    expect(keys()[1]).toBe(keys()[0]);
    await waitFor(() => expect(screen.getByLabelText("Time")).toHaveProperty("value", "08:16"));
  });

  it("ordinary Save still closes", async () => {
    const onOpenChange = vi.fn();
    open({ defaultMetric: "heart_rate", onOpenChange });
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "70" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(toast.success).toHaveBeenCalledTimes(1);
  });

  it("the soft confirmation resets for each BP pair and names the tap that sends", async () => {
    open({ defaultMetric: "blood_pressure" });
    fireEvent.change(screen.getByLabelText("Systolic"), { target: { value: "70" } });
    fireEvent.change(screen.getByLabelText("Diastolic"), { target: { value: "90" } });
    fireEvent.click(screen.getByRole("button", { name: "Save & add another" }));
    expect(calls()).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "Save anyway & add another" }));
    await waitFor(() => expect(calls()).toHaveLength(1));
    await waitFor(() => expect(screen.getByLabelText("Systolic")).toHaveProperty("value", ""));
    fireEvent.change(screen.getByLabelText("Systolic"), { target: { value: "70" } });
    fireEvent.change(screen.getByLabelText("Diastolic"), { target: { value: "90" } });
    expect(screen.getByRole("button", { name: "Save & add another" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Save & add another" }));
    expect(calls()).toHaveLength(1);
  });

  it("a session change cannot advance or close for the next owner", async () => {
    let finish!: (v: unknown) => void;
    state.createMeasurement.mockImplementationOnce(() => new Promise((r) => { finish = r; }));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const onSaved = vi.fn();
    const ui = () => <QueryClientProvider client={qc}><AddMeasurementDialog familyId="fam1" member={member} defaultMetric="heart_rate" onSaved={onSaved} /></QueryClientProvider>;
    const view = render(ui());
    fireEvent.click(screen.getByRole("button", { name: /Log measurement/ }));
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "70" } });
    fireEvent.click(screen.getByRole("button", { name: "Save & add another" }));
    await waitFor(() => expect(calls()).toHaveLength(1));
    state.epoch++;
    authState.user = { ...authState.user, id: "u2" };
    view.rerender(ui());
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "88" } });
    await act(async () => { finish({ id: "late" }); });
    expect(onSaved).not.toHaveBeenCalled();
    expect(screen.queryByText("Reading saved. Add the next reading.")).toBeNull();
    expect(screen.getByLabelText("Value")).toHaveProperty("value", "88");
  });

  it("advances across midnight in the account zone and clamps to now", async () => {
    setUserTimeZone("Europe/London");
    open({ defaultMetric: "heart_rate" });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-15" } });
    fireEvent.change(screen.getByLabelText("Time"), { target: { value: "23:59" } });
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "70" } });
    fireEvent.click(screen.getByRole("button", { name: "Save & add another" }));
    await waitFor(() => expect(screen.getByLabelText("Time")).toHaveProperty("value", "00:00"));
    expect(screen.getByLabelText("Date")).toHaveProperty("value", "2026-10-16");
    expect(calls()[0][1].measured_at).toBe("2026-10-15T22:59:00.000Z");
    // A reading at now advances to now, never into the future.
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "71" } });
    fireEvent.click(screen.getByRole("button", { name: "Save & add another" }));
    await waitFor(() => expect(calls()).toHaveLength(2));
    await waitFor(() => expect(screen.getByLabelText("Time")).toHaveProperty("value", "13:00"));
    expect(screen.getByLabelText("Date")).toHaveProperty("value", "2026-10-16");
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "72" } });
    fireEvent.click(screen.getByRole("button", { name: "Save & add another" }));
    await waitFor(() => expect(calls()).toHaveLength(3));
    expect(calls()[2][1].measured_at).toBe("2026-10-16T12:00:00.000Z");
  });

  it("refuses a DST-gap time inline and asks which repeated hour", async () => {
    setUserTimeZone("Europe/London");
    vi.setSystemTime(new Date("2026-10-26T12:00:00Z"));
    open({ defaultMetric: "heart_rate" });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-03-29" } });
    fireEvent.change(screen.getByLabelText("Time"), { target: { value: "01:30" } });
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "70" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByText("This time doesn't exist in your timezone. Choose another time.")).toBeTruthy();
    expect(calls()).toHaveLength(0);
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-25" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByText("Choose the time offset for this repeated hour.")).toBeTruthy();
    expect(calls()).toHaveLength(0);
    const offset = screen.getByLabelText("Time offset") as HTMLSelectElement;
    // The repeated-hour choices read in the account's clock format (never a raw HH:mm).
    expect([...offset.options].map((o) => o.text)).toEqual(["Choose…", `${formatClock("01:30")} UTC+01:00`, `${formatClock("01:30")} UTC+00:00`]);
    fireEvent.change(offset, { target: { value: String(Date.parse("2026-10-25T01:30:00Z")) } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calls()).toHaveLength(1));
    expect(calls()[0][1].measured_at).toBe("2026-10-25T01:30:00.000Z");
  });
});

describe("day sheet", () => {
  it("a saved row refreshes the readings and the bell once each", async () => {
    const qc = open({ initialMode: "day", defaultMetric: "heart_rate" });
    const readings = watchOneRefetch(qc, "fam1", "measurements");
    const bell = watchOneRefetch(qc, "fam1", "notifications");
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-15" } });
    fillDayRow(1, "08:00", "70");
    fireEvent.click(screen.getByRole("button", { name: "Save readings" }));
    await waitFor(() => expect(calls()).toHaveLength(1));
    await Promise.all([readings(), bell()]);
  });

  it("preflights all rows before dispatch and keeps distinct equal readings", async () => {
    open({ initialMode: "day", defaultMetric: "heart_rate" });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-15" } });
    fillDayRow(1, "08:00", "70");
    fireEvent.click(screen.getByRole("button", { name: "Add row" }));
    fireEvent.click(screen.getByRole("button", { name: "Save readings" }));
    expect(calls()).toHaveLength(0);
    expect(screen.getByText("Enter a time for this reading.")).toBeTruthy();
    fillDayRow(2, "08:00", "70");
    fireEvent.click(screen.getByRole("button", { name: "Save readings" }));
    await waitFor(() => expect(calls()).toHaveLength(2));
    expect(calls()[0][1]).toEqual(calls()[1][1]);
    expect(calls()[0][2]?.idempotencyKey).not.toBe(calls()[1][2]?.idempotencyKey);
    expect(calls()[0][1]).toMatchObject({ member_id: "m1", metric_type: "heart_rate", value: 70, measured_at: "2026-10-15T08:00:00.000Z" });
    await screen.findByText("2 of 2 readings saved.");
    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("partial response loss: Retry resends only the lost row's body and key, five resources overall", async () => {
    const onSaved = vi.fn();
    state.createMeasurement
      .mockResolvedValueOnce({ id: "reading-1" }).mockResolvedValueOnce({ id: "reading-2" })
      .mockResolvedValueOnce({ id: "reading-3" }).mockRejectedValueOnce(lost())
      .mockResolvedValueOnce({ id: "reading-4", idempotent_replay: true }).mockResolvedValueOnce({ id: "reading-5" });
    open({ initialMode: "day", defaultMetric: "heart_rate", onSaved });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-15" } });
    for (let i = 2; i <= 5; i++) fireEvent.click(screen.getByRole("button", { name: "Add row" }));
    for (let i = 1; i <= 5; i++) fillDayRow(i, `08:0${i}`, String(70 + i));
    fireEvent.click(screen.getByRole("button", { name: "Save readings" }));
    await screen.findByText("3 of 5 readings saved. Retry the remaining 2.");
    expect(calls()).toHaveLength(4);
    const row1 = within(screen.getByRole("group", { name: "Reading 1" }));
    expect(row1.getByLabelText("Value").matches(":disabled")).toBe(true);
    expect(within(screen.getByRole("group", { name: "Reading 4" })).getByLabelText("Value").matches(":disabled")).toBe(true);
    expect(within(screen.getByRole("group", { name: "Reading 5" })).getByLabelText("Value")).toHaveProperty("value", "75");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByText("5 of 5 readings saved.");
    expect(calls()).toHaveLength(6);
    expect(calls()[4]).toEqual(calls()[3]);
    expect(new Set(keys()).size).toBe(5);
    expect(calls().slice(4).map((c) => c[1].value)).toEqual([74, 75]);
    expect(onSaved).toHaveBeenCalledTimes(5);
    expect(screen.queryByRole("dialog")).not.toBeNull();
  });

  it("holds the cursor while a row is on the wire; double submit sends one row", async () => {
    let finish!: (v: unknown) => void;
    state.createMeasurement.mockImplementationOnce(() => new Promise((r) => { finish = r; }));
    open({ initialMode: "day", defaultMetric: "heart_rate" });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-15" } });
    fireEvent.click(screen.getByRole("button", { name: "Add row" }));
    fillDayRow(1, "08:00", "70");
    fillDayRow(2, "08:05", "71");
    const form = screen.getByRole("button", { name: "Save readings" }).closest("form")!;
    await act(async () => { fireEvent.submit(form); fireEvent.submit(form); });
    expect(calls()).toHaveLength(1);
    await act(async () => { finish({ id: "a" }); });
    await waitFor(() => expect(calls()).toHaveLength(2));
  });

  it("an invalid hundredth row sends nothing and Add row stops at 100", async () => {
    open({ initialMode: "day", defaultMetric: "heart_rate" });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-15" } });
    // Built cheaply: every edit re-renders every row, so the sheet is filled while it grows (a
    // row is filled before the next is added), the one Add row button is reused, and the newest
    // row is found by a plain selector — a role query per row walks and style-checks the whole
    // DOM. Querying and filling the full 100-row sheet row by row took ~30 s locally and timed
    // out under the CI coverage run.
    const addRow = screen.getByRole("button", { name: "Add row" });
    for (let i = 1; i <= 100; i++) {
      if (i > 1) fireEvent.click(addRow);
      if (i === 100) break; // the hundredth row stays blank: the only invalid row
      const shown = document.querySelectorAll<HTMLFieldSetElement>("fieldset[id^='msd-']");
      const row = shown[shown.length - 1];
      expect(row.querySelector("legend")?.textContent).toBe(`Reading ${i}`);
      fireEvent.change(within(row).getByLabelText("Time"), { target: { value: `0${Math.floor(i / 60)}:${String(i % 60).padStart(2, "0")}` } });
      fireEvent.change(within(row).getByLabelText("Value"), { target: { value: "70" } });
    }
    expect(screen.getByRole("button", { name: "Add row" }).matches(":disabled")).toBe(true);
    expect(screen.getAllByRole("group", { name: /^Reading \d+$/ })).toHaveLength(100);
    fireEvent.click(screen.getByRole("button", { name: "Save readings" }));
    expect(calls()).toHaveLength(0);
    const last = within(screen.getByRole("group", { name: "Reading 100" }));
    expect(document.activeElement).toBe(last.getByLabelText("Time"));
  }, 30_000);

  it("removing an unsent row keeps the others; a reversed BP row asks before it sends", async () => {
    open({ initialMode: "day", defaultMetric: "blood_pressure" });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-15" } });
    fireEvent.click(screen.getByRole("button", { name: "Add row" }));
    fireEvent.click(screen.getByRole("button", { name: "Add row" }));
    fireEvent.click(screen.getByRole("button", { name: "Remove reading 2" }));
    expect(screen.queryByRole("group", { name: "Reading 3" })).toBeNull();
    fillDayRow(1, "08:00", "120", "80");
    fillDayRow(2, "09:00", "70", "90");
    fireEvent.click(screen.getByRole("button", { name: "Save readings" }));
    expect(calls()).toHaveLength(0);
    expect(within(screen.getByRole("group", { name: "Reading 2" })).getByRole("status").textContent).toBeTruthy();
    expect(within(screen.getByRole("group", { name: "Reading 1" })).queryByRole("status")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Save readings anyway" }));
    await waitFor(() => expect(calls()).toHaveLength(2));
    expect(calls().map((c) => [c[1].value, c[1].value2, c[1].unit])).toEqual([[120, 80, "mmHg"], [70, 90, "mmHg"]]);
  });

  it("refuses gap and future rows before any send", () => {
    setUserTimeZone("Europe/London");
    vi.setSystemTime(new Date("2026-10-26T12:00:00Z"));
    open({ initialMode: "day", defaultMetric: "heart_rate" });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-03-29" } });
    fillDayRow(1, "01:30", "70");
    fireEvent.click(screen.getByRole("button", { name: "Save readings" }));
    expect(screen.getByText("This time doesn't exist in your timezone. Choose another time.")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-26" } });
    fillDayRow(1, "23:00", "70");
    fireEvent.click(screen.getByRole("button", { name: "Save readings" }));
    expect(screen.getByText("Measurement time can't be in the future.")).toBeTruthy();
    expect(calls()).toHaveLength(0);
  });

  it("keeps the custom raw name and the chart unit on every row; header freezes after sending", async () => {
    open({ initialMode: "day", defaultMetric: "other", defaultCustom: "Ketones & AM", initialUnit: "mmol/L" });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-15" } });
    fireEvent.click(screen.getByRole("button", { name: "Add row" }));
    fillDayRow(1, "08:00", "1.1");
    fillDayRow(2, "09:00", "1.2");
    fireEvent.click(screen.getByRole("button", { name: "Save readings" }));
    await waitFor(() => expect(calls()).toHaveLength(2));
    expect(calls().every((c) => c[1].custom_metric === "Ketones & AM" && c[1].unit === "mmol/L")).toBe(true);
    expect(screen.getByLabelText("Unit").matches(":disabled")).toBe(true);
    expect(screen.getByLabelText("Date").matches(":disabled")).toBe(true);
  });

  it("hide and reopen keep an interrupted run; a session change stops the tail", async () => {
    state.createMeasurement.mockRejectedValueOnce(lost());
    open({ initialMode: "day", defaultMetric: "heart_rate" });
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-15" } });
    fireEvent.click(screen.getByRole("button", { name: "Add row" }));
    fillDayRow(1, "08:00", "70");
    fillDayRow(2, "09:00", "71");
    fireEvent.click(screen.getByRole("button", { name: "Save readings" }));
    await screen.findByRole("button", { name: "Retry" });
    expect(calls()).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: /Log measurement/ }));
    expect(within(screen.getByRole("group", { name: "Reading 2" })).getByLabelText("Value")).toHaveProperty("value", "71");
    state.epoch++;
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(calls()).toHaveLength(1);
  });
});

it("day sheet: a 422 row is corrected under its key and the cursor resumes", async () => {
  const { ApiError: Err } = await import("@/lib/api");
  state.createMeasurement.mockResolvedValueOnce({ id: "a" }).mockRejectedValueOnce(new Err(422, "bad", { code: "x" }, true))
    .mockResolvedValue({ id: "b" });
  open({ initialMode: "day", defaultMetric: "heart_rate" });
  fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-15" } });
  fireEvent.click(screen.getByRole("button", { name: "Add row" }));
  fireEvent.click(screen.getByRole("button", { name: "Add row" }));
  fillDayRow(1, "08:00", "70");
  fillDayRow(2, "09:00", "71");
  fillDayRow(3, "10:00", "72");
  fireEvent.click(screen.getByRole("button", { name: "Save readings" }));
  await screen.findByText(/Check the highlighted details/);
  expect(calls()).toHaveLength(2);
  const row2 = within(screen.getByRole("group", { name: "Reading 2" }));
  fireEvent.change(row2.getByLabelText("Value"), { target: { value: "75" } });
  fireEvent.click(screen.getByRole("button", { name: "Save readings" }));
  await screen.findByText("3 of 3 readings saved.");
  expect(calls()).toHaveLength(4);
  expect(keys()[2]).toBe(keys()[1]);
  expect(calls()[2][1].value).toBe(75);
  expect(new Set(keys()).size).toBe(3);
});

// A host person switch never carries one person's readings
// to the next, and never drops an unconfirmed row's frozen body and key. Alice's sheet is held
// (with a warning) until its unconfirmed rows are answered; then Bob gets a blank sheet.
it("a member switch holds unconfirmed day rows for their person, then hands Bob a blank sheet", async () => {
  state.createMeasurement.mockResolvedValueOnce({ id: "a1" }).mockRejectedValueOnce(lost());
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const bob = { id: "m2", display_name: "Bob" } as Member;
  const ui = (who: Member) => <QueryClientProvider client={qc}>
    <AddMeasurementDialog familyId="fam1" member={who} defaultMetric="heart_rate" initialMode="day" />
  </QueryClientProvider>;
  const view = render(ui(member));
  fireEvent.click(screen.getByRole("button", { name: /Log measurement/ }));
  fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-15" } });
  fireEvent.click(screen.getByRole("button", { name: "Add row" }));
  fireEvent.click(screen.getByRole("button", { name: "Add row" }));
  fillDayRow(1, "08:00", "71");
  fillDayRow(2, "09:00", "72");
  fillDayRow(3, "10:00", "73");
  fireEvent.click(screen.getByRole("button", { name: "Save readings" }));
  await screen.findByRole("button", { name: "Retry" });
  expect(calls()).toHaveLength(2);
  const lostCall = structuredClone(calls()[1]);
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  fireEvent.click(await screen.findByRole("button", { name: "Leave form" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  view.rerender(ui(bob));
  fireEvent.click(screen.getByRole("button", { name: /Log measurement/ }));
  // Held: still Alice's sheet, said plainly, with the unconfirmed row's original attempt.
  expect(screen.getByText(/These readings for Alex aren't confirmed yet/)).toBeTruthy();
  expect(screen.getByText(/For Alex\./)).toBeTruthy();
  expect(within(screen.getByRole("group", { name: "Reading 2" })).getByLabelText("Value")).toHaveProperty("value", "72");
  expect(calls()).toHaveLength(2);
  state.createMeasurement.mockResolvedValueOnce({ id: "a2", idempotent_replay: true }).mockResolvedValueOnce({ id: "a3" });
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() => expect(calls()).toHaveLength(4));
  expect(calls()[2]).toEqual(lostCall); // same body, same key, still Alice
  expect(calls()[3][1]).toMatchObject({ member_id: "m1", value: 73 });
  // Nothing left to answer: Bob's own blank sheet.
  await waitFor(() => expect(screen.queryByText(/aren't confirmed yet/)).toBeNull());
  await waitFor(() => expect(screen.queryByRole("group", { name: "Reading 2" })).toBeNull());
  expect(within(screen.getByRole("group", { name: "Reading 1" })).getByLabelText("Value")).toHaveProperty("value", "");
  state.createMeasurement.mockResolvedValue({ id: "b1" });
  fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-15" } });
  fillDayRow(1, "11:00", "64");
  fireEvent.click(screen.getByRole("button", { name: "Save readings" }));
  await waitFor(() => expect(calls()).toHaveLength(5));
  expect(calls()[4][1]).toMatchObject({ member_id: "m2", value: 64 });
});

it("a member switch with no unconfirmed rows drops the previous person's rows at once", async () => {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const bob = { id: "m2", display_name: "Bob" } as Member;
  const ui = (who: Member) => <QueryClientProvider client={qc}>
    <AddMeasurementDialog familyId="fam1" member={who} defaultMetric="heart_rate" initialMode="day" />
  </QueryClientProvider>;
  const view = render(ui(member));
  fireEvent.click(screen.getByRole("button", { name: /Log measurement/ }));
  fireEvent.click(screen.getByRole("button", { name: "Add row" }));
  fillDayRow(1, "08:00", "71");
  view.rerender(ui(bob));
  expect(screen.queryByRole("group", { name: "Reading 2" })).toBeNull();
  expect(within(screen.getByRole("group", { name: "Reading 1" })).getByLabelText("Value")).toHaveProperty("value", "");
  expect(screen.getByText(/For Bob\./)).toBeTruthy();
  expect(calls()).toHaveLength(0);
});

it("a member switch clears the single form's typed values", () => {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const bob = { id: "m2", display_name: "Bob" } as Member;
  const ui = (who: Member) => <QueryClientProvider client={qc}>
    <AddMeasurementDialog familyId="fam1" member={who} defaultMetric="heart_rate" />
  </QueryClientProvider>;
  const view = render(ui(member));
  fireEvent.click(screen.getByRole("button", { name: /Log measurement/ }));
  fireEvent.change(screen.getByLabelText("Value"), { target: { value: "71" } });
  fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "Alice note" } });
  view.rerender(ui(bob));
  expect(screen.getByLabelText("Value")).toHaveProperty("value", "");
  expect(screen.getByLabelText("Notes")).toHaveProperty("value", "");
});

// A row that needs review (its key spent) is skipped, never a wall.
it("a spent row is left for history review while the cursor finishes the others", async () => {
  const { ApiError: Err } = await import("@/lib/api");
  state.createMeasurement.mockResolvedValueOnce({ id: "a" }).mockRejectedValueOnce(new Err(409, "conflict", undefined, true))
    .mockResolvedValue({ id: "c" });
  open({ initialMode: "day", defaultMetric: "heart_rate" });
  fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-15" } });
  fireEvent.click(screen.getByRole("button", { name: "Add row" }));
  fireEvent.click(screen.getByRole("button", { name: "Add row" }));
  fillDayRow(1, "08:00", "70");
  fillDayRow(2, "09:00", "71");
  fillDayRow(3, "10:00", "72");
  fireEvent.click(screen.getByRole("button", { name: "Save readings" }));
  await screen.findByText("2 of 3 readings confirmed. 1 entry needs review.");
  expect(calls()).toHaveLength(3);
  expect(calls()[2][1].value).toBe(72);
  expect(screen.queryByText(/Retry the remaining/)).toBeNull();
});

// A series with no personal range offers to choose one from the log dialog, pre-filled
// from the delivered suggestion. It never gates Save and leaves the reading draft untouched.
describe("range offer in the log dialog", () => {
  const serveNoRange = () => state.getMeasurementsSummary.mockImplementation(async (_f: string, opts: Record<string, unknown>) => [{
    ...summaryCase("complete"), member_id: opts.member_id, metric_type: opts.metric_type, custom_metric: null,
    unit: "kg", window_start: opts.start, window_end_exclusive: opts.end, tz: opts.tz ?? "UTC",
    resolved_range: null, suggested_range: resolvedBand("kg", { low: 55, high: 85 }, "General reference"),
    profile: [], daily_totals: null, latest: null, trend: null, verdicts: [], urgency: null,
  }]);

  it("offers a range while Save stays enabled, and saving it keeps the draft", async () => {
    serveNoRange();
    open();
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "82" } });
    expect(await screen.findByText("No range set yet")).toBeTruthy();
    expect((screen.getByRole("button", { name: /^Save$/ }) as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Choose a range for Weight" }));
    const low = await screen.findByLabelText(/^Low/);
    expect(low).toHaveProperty("value", "55");
    fireEvent.click(screen.getByRole("button", { name: /Save range/ }));
    await waitFor(() => expect(state.setMetricRange).toHaveBeenCalledTimes(1));
    const [family, body] = state.setMetricRange.mock.calls[0] as [string, Record<string, unknown>];
    expect(family).toBe("fam1");
    expect(body).toMatchObject({ member_id: "m1", metric_type: "weight", low: 55, high: 85 });
    expect("favorite" in body).toBe(false);
    // The range editor closes; the reading dialog and its typed value are still there, and the
    // range form's submit did not bubble into the reading form and save it.
    await waitFor(() => expect(screen.queryByLabelText(/^Low/)).toBeNull());
    expect(screen.getByLabelText("Value")).toHaveProperty("value", "82");
    expect(state.createMeasurement).not.toHaveBeenCalled();
  });

  it("is disabled while the reading's save is pending", async () => {
    serveNoRange();
    state.createMeasurement.mockReturnValue(new Promise(() => {}));
    open();
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "82" } });
    const choose = await screen.findByRole("button", { name: "Choose a range for Weight" });
    expect(choose.matches(":disabled")).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    await waitFor(() => expect(state.createMeasurement).toHaveBeenCalledTimes(1));
    // Disabled by the dialog's own fieldset while the write is in flight (`:disabled`, not the attribute).
    await waitFor(() => expect(screen.getByRole("button", { name: "Choose a range for Weight" }).matches(":disabled")).toBe(true));
  });

  it("is not offered in the day sheet", async () => {
    serveNoRange();
    open({ initialMode: "day", defaultMetric: "heart_rate" });
    fillDayRow(1, "08:00", "70");
    expect(screen.queryByText("No range set yet")).toBeNull();
    expect(screen.queryByRole("button", { name: /Choose a range/ })).toBeNull();
  });

  it("is not offered while the policy is unavailable", async () => {
    open();
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "82" } });
    expect(await screen.findByText("Target comparison unavailable")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Choose a range/ })).toBeNull();
  });
});
