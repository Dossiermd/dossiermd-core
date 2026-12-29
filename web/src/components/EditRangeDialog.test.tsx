// An inverted reference band (low > high) was rejected only by a transient toast (easy
// to miss — this audit's own reviewer missed it) with no inline message and no invalid state on
// the fields. It now shows an inline error and marks the inputs aria-invalid, and never saves.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { INVALID_DECIMAL_FORMS } from "@/test/decimalForms";
import { watchOneRefetch } from "@/test/ownEcho";
import { EditRangeDialog } from "./EditRangeDialog";
import { resolvedBand } from "@/test/measurementSummaryFixtures";
import type { Member, MetricRange, MetricType } from "@/lib/types";
import { DECIMAL_HINT } from "@/lib/utils";

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-19T08:05:00Z"));
});

const state = vi.hoisted(() => ({ setMetricRange: vi.fn(), deleteMetricRange: vi.fn() }));

vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {},
  api: { setMetricRange: state.setMetricRange, deleteMetricRange: state.deleteMetricRange },
}));

const member = { id: "m1", display_name: "Alex", is_self: true } as Member;

function open() {
  const qc = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={qc}>
      <EditRangeDialog familyId="fam1" member={member} metric="weight" unit="kg" />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: /Edit range/ }));
  return qc;
}

describe("EditRangeDialog inverted band", () => {
  beforeEach(() => {
    state.setMetricRange.mockClear();
    state.deleteMetricRange.mockClear();
  });

  it("shows an inline error, marks the fields invalid, and does not save when low > high", () => {
    open();
    fireEvent.change(screen.getByLabelText(/Low/), { target: { value: "120" } });
    fireEvent.change(screen.getByLabelText(/High/), { target: { value: "80" } });
    fireEvent.click(screen.getByRole("button", { name: /Save range/ }));
    // LITERAL, byte-identical with Android/iOS `rangeBandError` (R-RANGE).
    expect(screen.getByRole("alert").textContent).toBe("The low value must be less than the high value.");
    expect(screen.getByLabelText(/Low/).getAttribute("aria-invalid")).toBe("true");
    expect(state.setMetricRange).not.toHaveBeenCalled();
  });

  it("saves a valid band and reads the ranges again once", async () => {
    state.setMetricRange.mockResolvedValue({});
    const onceOnly = watchOneRefetch(open(), "fam1", "metric-ranges");
    fireEvent.change(screen.getByLabelText(/Low/), { target: { value: "60" } });
    fireEvent.change(screen.getByLabelText(/High/), { target: { value: "90" } });
    fireEvent.click(screen.getByRole("button", { name: /Save range/ }));
    await waitFor(() => expect(state.setMetricRange).toHaveBeenCalledTimes(1));
    await onceOnly();
  });

  it("compares and saves comma decimals with the strict parser", async () => {
    state.setMetricRange.mockResolvedValue({});
    open();
    fireEvent.change(screen.getByLabelText(/Low/), { target: { value: "6,2" } });
    fireEvent.change(screen.getByLabelText(/High/), { target: { value: "5." } });
    expect(screen.getByRole("alert").textContent).toBe("The low value must be less than the high value.");
    fireEvent.click(screen.getByRole("button", { name: /Save range/ }));
    expect(state.setMetricRange).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText(/High/), { target: { value: "7,8" } });
    fireEvent.change(screen.getByLabelText(/Target/), { target: { value: "6,5" } });
    fireEvent.click(screen.getByRole("button", { name: /Save range/ }));
    await waitFor(() => expect(state.setMetricRange).toHaveBeenCalledWith("fam1", expect.objectContaining({
      low: 6.2, high: 7.8, target: 6.5,
    })));
  });

  it.each(["abc", "1e3", "1.2.3", "1,234.5", "-", "0x10", "Infinity", "1.234,5"])("blocks an invalid low draft %s instead of clearing the bound", async (raw) => {
    state.setMetricRange.mockResolvedValue({});
    open();
    fireEvent.change(screen.getByLabelText(/Low/), { target: { value: raw } });
    fireEvent.change(screen.getByLabelText(/High/), { target: { value: "5" } });
    expect(screen.getByLabelText(/Low/)).toHaveProperty("value", raw);
    expect(screen.getByRole("button", { name: /Save range/ })).toHaveProperty("disabled", true);
    expect(screen.getByLabelText(/Low/).getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByLabelText(/High/).getAttribute("aria-invalid")).toBeNull();
    expect(within(screen.getByLabelText(/Low/).parentElement!).getByRole("alert").textContent).toBe(DECIMAL_HINT);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Save range/ }));
      fireEvent.submit(screen.getByLabelText(/Low/).closest("form")!);
    });
    expect(state.setMetricRange).not.toHaveBeenCalled();
  });

  it.each(["High", "Target"])("marks only an invalid %s and recovers when cleared", async (label) => {
    open();
    const field = screen.getByLabelText(new RegExp(label));
    fireEvent.change(field, { target: { value: "1e3" } });
    expect(screen.getByRole("button", { name: /Save range/ })).toHaveProperty("disabled", true);
    expect(field.getAttribute("aria-invalid")).toBe("true");
    expect(within(field.parentElement!).getByRole("alert").textContent).toBe(DECIMAL_HINT);
    expect(screen.getByLabelText(/Low/).getAttribute("aria-invalid")).toBeNull();
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Save range/ }));
      fireEvent.submit(field.closest("form")!);
    });
    expect(state.setMetricRange).not.toHaveBeenCalled();
    fireEvent.change(field, { target: { value: "" } });
    expect(field.getAttribute("aria-invalid")).toBeNull();
    expect(screen.getByRole("button", { name: /Save range/ })).toHaveProperty("disabled", false);
  });

  it("saves blank optional bounds as null", async () => {
    state.setMetricRange.mockResolvedValue({});
    open();
    fireEvent.change(screen.getByLabelText(/Low/), { target: { value: "   " } });
    fireEvent.change(screen.getByLabelText(/High/), { target: { value: "" } });
    expect(screen.getByLabelText(/Low/).getAttribute("aria-invalid")).toBeNull();
    expect(screen.getByRole("button", { name: /Save range/ })).toHaveProperty("disabled", false);
    fireEvent.click(screen.getByRole("button", { name: /Save range/ }));
    await waitFor(() => expect(state.setMetricRange).toHaveBeenCalledWith("fam1", expect.objectContaining({
      low: null, high: null, target: null,
    })));
  });
});

// The paired (blood-pressure) band errors name the inverted half. The copy is a twin: Android
// `rangeBandError` (TwinLogicTest) and iOS (TwinLogicTests) pin the same three literals, and the
// web diastolic line has drifted once already ("The diastolic low must be …").
describe("EditRangeDialog blood-pressure band errors", () => {
  beforeEach(() => state.setMetricRange.mockClear());

  function openBp(override?: MetricRange) {
    const qc = new QueryClient({
      defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
    });
    render(
      <QueryClientProvider client={qc}>
        <EditRangeDialog familyId="fam1" member={member} metric="blood_pressure" unit="mmHg" override={override} />
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: /Edit range/ }));
  }

  it("shares one full-width decimal hint while keeping each bound's error beside its field", () => {
    openBp();
    const hint = screen.getByText(DECIMAL_HINT);
    const fields = screen.getAllByRole("textbox");
    expect(fields).toHaveLength(5);
    for (const field of fields) {
      expect(field.getAttribute("aria-describedby")?.split(/\s+/)).toContain(hint.id);
      expect(field.parentElement?.contains(hint)).toBe(false);
    }
    expect(hint.parentElement?.className).not.toContain("grid-cols-2");
    const low = screen.getByLabelText("Systolic low (mmHg)");
    fireEvent.change(low, { target: { value: "1e3" } });
    const error = within(low.parentElement!).getByRole("alert");
    expect(error.textContent).toBe(DECIMAL_HINT);
    expect(low.getAttribute("aria-describedby")?.split(/\s+/)).toContain(error.id);
    expect(screen.getByLabelText("Diastolic high (mmHg)").getAttribute("aria-describedby")).toBe(hint.id);
    expect(screen.getByRole("button", { name: "Save range" })).toHaveProperty("disabled", true);
  });

  it.each(["Systolic low (mmHg)", "Systolic high (mmHg)", "Diastolic low (mmHg)", "Diastolic high (mmHg)", "Target (optional) (mmHg)"])("announces the decimal guidance once for invalid %s and restores its shared association", (label) => {
    openBp();
    const field = screen.getByLabelText(label);
    const hint = screen.getByText(DECIMAL_HINT);
    const original = (field as HTMLInputElement).value;
    fireEvent.change(field, { target: { value: "1e3" } });
    const error = within(field.parentElement!).getByRole("alert");
    expect(error.textContent).toBe(DECIMAL_HINT);
    expect(screen.getByRole("textbox", { name: label, description: DECIMAL_HINT })).toBe(field);
    expect(field.getAttribute("aria-describedby")).toBe(error.id);
    expect(field.getAttribute("aria-invalid")).toBe("true");
    for (const other of screen.getAllByRole("textbox").filter(other => other !== field)) {
      expect(other.getAttribute("aria-describedby")).toBe(hint.id);
      expect(screen.getAllByRole("textbox", { description: DECIMAL_HINT })).toContain(other);
    }
    expect(screen.getByRole("button", { name: "Save range" })).toHaveProperty("disabled", true);
    fireEvent.submit(field.closest("form")!);
    expect(state.setMetricRange).not.toHaveBeenCalled();
    for (const value of [original, ""]) {
      fireEvent.change(field, { target: { value } });
      expect(field.getAttribute("aria-describedby")).toBe(hint.id);
      expect(screen.getByRole("textbox", { name: label, description: DECIMAL_HINT })).toBe(field);
      expect(field.getAttribute("aria-invalid")).toBeNull();
      expect(within(field.parentElement!).queryByRole("alert")).toBeNull();
    }
  });


  // DECIMAL_FORM_CASE D02.low
  // DECIMAL_FORM_CASE D02.high
  // DECIMAL_FORM_CASE D02.target
  // DECIMAL_FORM_CASE D02.v2Low
  // DECIMAL_FORM_CASE D02.v2High
  it("commaAndDotReachTheRealSave with all five range fields", async () => {
    state.setMetricRange.mockResolvedValue({}); openBp();
    for (const [label, value] of [["Systolic low (mmHg)", "104,2"], ["Systolic high (mmHg)", "126,2"],
      ["Diastolic low (mmHg)", "64,2"], ["Diastolic high (mmHg)", "86,2"], ["Target (optional) (mmHg)", "115,2"]]) {
      const field = screen.getByLabelText(label);
      for (const raw of INVALID_DECIMAL_FORMS) {
        fireEvent.change(field, { target: { value: raw } });
        fireEvent.submit(field.closest("form")!);
        expect(state.setMetricRange).not.toHaveBeenCalled();
        expect(field).toHaveProperty("value", raw);
      }
      fireEvent.change(field, { target: { value } }); fireEvent.blur(field);
      expect(field).toHaveProperty("value", value);
    }
    fireEvent.click(screen.getByRole("button", { name: "Save range" }));
    await waitFor(() => expect(state.setMetricRange).toHaveBeenCalledTimes(1));
    expect(state.setMetricRange.mock.calls[0][1]).toMatchObject({ low: 104.2, high: 126.2, target: 115.2, value2_low: 64.2, value2_high: 86.2 });
  });
  it.each(["Diastolic low", "Diastolic high"])("blocks an unparseable %s without replacing the stored band", async (label) => {
    openBp({
      id: "r1", member_id: "m1", metric_type: "blood_pressure", custom_metric: null,
      unit: "mmHg", low: 100, high: 130, target: null, value2_low: 65, value2_high: 85, favorite: false,
    } as MetricRange);
    const field = screen.getByLabelText(`${label} (mmHg)`);
    fireEvent.change(field, { target: { value: "1e3" } });
    expect(field).toHaveProperty("value", "1e3");
    expect(screen.getByRole("button", { name: /Save range/ })).toHaveProperty("disabled", true);
    expect(field.getAttribute("aria-invalid")).toBe("true");
    expect(within(field.parentElement!).getByRole("alert").textContent).toBe(DECIMAL_HINT);
    for (const other of ["Systolic low", "Systolic high", "Diastolic low", "Diastolic high"]) {
      if (other !== label) expect(screen.getByLabelText(`${other} (mmHg)`).getAttribute("aria-invalid")).toBeNull();
    }
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Save range/ }));
      fireEvent.submit(field.closest("form")!);
    });
    expect(state.setMetricRange).not.toHaveBeenCalled();
  });

  it("an inverted systolic band names the systolic half", () => {
    openBp();
    fireEvent.change(screen.getByLabelText("Systolic low (mmHg)"), { target: { value: "130" } });
    fireEvent.change(screen.getByLabelText("Systolic high (mmHg)"), { target: { value: "90" } });
    expect(screen.getByRole("alert").textContent).toBe("Systolic low must be less than systolic high.");
    expect(screen.getByLabelText("Systolic low (mmHg)").getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByLabelText("Systolic high (mmHg)").getAttribute("aria-invalid")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: /Save range/ }));
    expect(state.setMetricRange).not.toHaveBeenCalled();
  });

  it("an inverted diastolic band names the diastolic half and marks only its fields", () => {
    openBp();
    fireEvent.change(screen.getByLabelText("Systolic low (mmHg)"), { target: { value: "90" } });
    fireEvent.change(screen.getByLabelText("Systolic high (mmHg)"), { target: { value: "130" } });
    fireEvent.change(screen.getByLabelText("Diastolic low (mmHg)"), { target: { value: "90" } });
    fireEvent.change(screen.getByLabelText("Diastolic high (mmHg)"), { target: { value: "60" } });
    expect(screen.getByRole("alert").textContent).toBe("Diastolic low must be less than diastolic high.");
    expect(screen.getByLabelText("Diastolic low (mmHg)").getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByLabelText("Diastolic high (mmHg)").getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByLabelText("Systolic low (mmHg)").getAttribute("aria-invalid")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Save range/ }));
    expect(state.setMetricRange).not.toHaveBeenCalled();
  });
});

// Lockstep with the Android/iOS range editors (R-RANGE): PUT /metric-ranges REPLACES the row, so
// an editor that prefilled or sent no diastolic band would wipe one set elsewhere.
describe("EditRangeDialog blood-pressure diastolic band", () => {
  beforeEach(() => state.setMetricRange.mockClear());

  it("prefills an overridden diastolic band and saves it back", async () => {
    state.setMetricRange.mockResolvedValue({});
    const override = {
      id: "r1",
      member_id: "m1",
      metric_type: "blood_pressure",
      custom_metric: null,
      unit: "mmHg",
      low: 100,
      high: 130,
      target: null,
      value2_low: 65,
      value2_high: 85,
      favorite: false,
    } as MetricRange;
    const qc = new QueryClient({
      defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
    });
    render(
      <QueryClientProvider client={qc}>
        <EditRangeDialog
          familyId="fam1"
          member={member}
          metric="blood_pressure"
          unit="mmHg"
          override={override}
        />
      </QueryClientProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: /Edit range/ }));
    expect((screen.getByLabelText(/Diastolic low/) as HTMLInputElement).value).toBe("65");
    expect((screen.getByLabelText(/Diastolic high/) as HTMLInputElement).value).toBe("85");
    fireEvent.click(screen.getByRole("button", { name: /Save range/ }));
    await waitFor(() =>
      expect(state.setMetricRange).toHaveBeenCalledWith(
        "fam1",
        expect.objectContaining({ low: 100, high: 130, value2_low: 65, value2_high: 85 }),
      ),
    );
  });
});

function renderEditor(props: Partial<React.ComponentProps<typeof EditRangeDialog>> & { metric?: MetricType; unit?: string | null } = {}) {
  const qc = new QueryClient({ defaultOptions: { mutations: { retry: false }, queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <EditRangeDialog familyId="fam1" member={member} metric="blood_glucose" unit="mmol/L" {...props} />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: /Edit range/ }));
  return qc;
}
const mine = (over: Partial<MetricRange>): MetricRange =>
  ({
    id: "r1", member_id: "m1", metric_type: "blood_glucose", custom_metric: null, unit: "mmol/L",
    low: null, high: null, target: null, value2_low: null, value2_high: null, favorite: false, ...over,
  }) as MetricRange;
// The confirm dialog's destructive button repeats the action's name ("Remove my range").
const confirmRemove = () => {
  const dialog = screen.getByText("Remove your range?").closest('[role="dialog"]') as HTMLElement;
  fireEvent.click(within(dialog).getByRole("button", { name: "Remove my range" }));
};
const NO_LIMIT = "Leave a field blank for no limit on that side.";

// The fallback band is display text, so the note prints it like a reading
// ("70.3–140.5 mg/dL"); the fields still open on the full-precision band, as before. Only when NO
// suggestion was delivered (summary unavailable / older server).
describe("EditRangeDialog built-in fallback", () => {
  it("rounds the converted band in the note and keeps the fields at full precision", () => {
    renderEditor({ unit: "mg/dL" });
    expect(screen.getByText(/^Suggested: 70\.3–140\.5 mg\/dL — General adult reference\. This is general information, not medical advice\. Use the range your clinician gave you if you have one\.$/)).toBeTruthy();
    expect((screen.getByLabelText(/Low/) as HTMLInputElement).value).toBe("70.27098");
    expect((screen.getByLabelText(/High/) as HTMLInputElement).value).toBe("140.54196");
  });

  it.each([
    ["by birth year", { birth_date: null }],
    ["with a stale birth date", { birth_date: "1990-01-01" }],
    ["who died on an unrecorded date", { birth_date: null, is_deceased: true, deceased_on: null }],
  ])("never offers a known child the built-in adult band: %s", (_, over) => {
    renderEditor({ member: { ...member, birth_year: new Date().getFullYear() - 6, ...over } as Member });
    expect(screen.queryByText(/^Suggested:/)).toBeNull();
    expect((screen.getByLabelText(/Low/) as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText(/High/) as HTMLInputElement).value).toBe("");
  });

  it("does not show the built-in band note once the person already has bounds", () => {
    renderEditor({ unit: "mg/dL", override: mine({ high: 200 }) });
    expect(screen.queryByText(/^Suggested:/)).toBeNull();
    expect((screen.getByLabelText(/Low/) as HTMLInputElement).value).toBe("");
  });
});

// User-owned ranges: the editor opens on the DELIVERED suggestion (converted into the
// shown unit), names its source, and the two actions replace the old "Use built-in default" switch.
describe("EditRangeDialog suggested range and removal", () => {
  beforeEach(() => {
    state.setMetricRange.mockReset();
    state.deleteMetricRange.mockReset();
    state.setMetricRange.mockResolvedValue({});
    state.deleteMetricRange.mockResolvedValue(undefined);
  });
  const general = resolvedBand("mmol/L", { low: 3.9, high: 7.8 }, "General reference");
  const condition = resolvedBand("mmol/L", { low: 3.9, high: 10 }, "Condition-based target");

  it("opens on the suggestion in the shown unit and states its source and the blank-field rule", () => {
    renderEditor({ unit: "mg/dL", suggested: condition });
    expect(screen.getByText(/^Suggested: 70\.3–180\.2 mg\/dL — Based on a condition in this person's record\./)).toBeTruthy();
    expect((screen.getByLabelText(/Low/) as HTMLInputElement).value).toBe("70.27098");
    expect(screen.getByText(NO_LIMIT)).toBeTruthy();
    expect(screen.queryByRole("switch")).toBeNull();
  });

  it("states a one-sided suggestion too: the note shows whenever an edge is available", () => {
    // The person set the high edge; the suggestion offers only the low one (summary case glucose_high_only).
    renderEditor({ suggested: resolvedBand("mmol/L", { low: 3.9 }, "General reference") });
    expect(screen.getByText(/^Suggested: ≥ 3\.9 mmol\/L — General adult reference\. This is general information/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Use suggested range" })).toBeTruthy();
  });

  it("never falls back to the built-in band when a delivery said there is no suggestion", () => {
    renderEditor({ suggested: null });
    expect((screen.getByLabelText(/Low/) as HTMLInputElement).value).toBe("");
    expect(screen.queryByText(/^Suggested:/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Use suggested range" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Remove my range" })).toBeNull();
  });

  it("Use suggested range sends both pairs for blood pressure", async () => {
    renderEditor({
      metric: "blood_pressure", unit: "mmHg",
      suggested: resolvedBand("mmHg", { low: 90, high: 120, value2_low: 60, value2_high: 80 }),
    });
    fireEvent.click(screen.getByRole("button", { name: "Use suggested range" }));
    await waitFor(() => expect(state.setMetricRange).toHaveBeenCalledTimes(1));
    expect(state.setMetricRange.mock.calls[0][1]).toMatchObject({
      metric_type: "blood_pressure", unit: "mmHg", low: 90, high: 120, value2_low: 60, value2_high: 80,
    });
  });

  it("Use suggested range PUTs the suggestion's canonical values as received", async () => {
    renderEditor({ suggested: general });
    fireEvent.click(screen.getByRole("button", { name: "Use suggested range" }));
    await waitFor(() => expect(state.setMetricRange).toHaveBeenCalledTimes(1));
    expect(state.setMetricRange).toHaveBeenCalledWith("fam1", {
      member_id: "m1", metric_type: "blood_glucose", custom_metric: null, unit: "mmol/L",
      low: 3.9, high: 7.8, target: null, value2_low: null, value2_high: null,
    });
  });

  it("Use suggested range keeps every component already set, the target included, and fills only the rest", async () => {
    renderEditor({ suggested: general, override: mine({ low: 4.5, target: 5.5 }) });
    fireEvent.click(screen.getByRole("button", { name: "Use suggested range" }));
    await waitFor(() => expect(state.setMetricRange).toHaveBeenCalledTimes(1));
    expect(state.setMetricRange.mock.calls[0][1]).toMatchObject({ low: 4.5, high: 7.8, target: 5.5, unit: "mmol/L" });
  });

  it("is not offered once every suggested side is already set", () => {
    renderEditor({ suggested: general, override: mine({ low: 4.5, high: 7 }) });
    expect(screen.queryByRole("button", { name: "Use suggested range" })).toBeNull();
    expect(screen.getByRole("button", { name: "Remove my range" })).toBeTruthy();
  });

  it("Remove my range DELETEs a row that is not a favourite", async () => {
    renderEditor({ suggested: general, override: mine({ low: 4.5, high: 7 }) });
    fireEvent.click(screen.getByRole("button", { name: "Remove my range" }));
    confirmRemove();
    await waitFor(() => expect(state.deleteMetricRange).toHaveBeenCalledWith("fam1", "r1"));
    expect(state.setMetricRange).not.toHaveBeenCalled();
  });

  // Removing can delete a range a clinician gave the person, with no undo: it asks first.
  it("Remove my range asks first and does nothing until confirmed", () => {
    renderEditor({ suggested: general, override: mine({ low: 4.5, high: 7 }) });
    fireEvent.click(screen.getByRole("button", { name: "Remove my range" }));
    expect(screen.getByText("Remove your range?")).toBeTruthy();
    expect(screen.getByText("Readings will no longer be compared with a range until you choose one again.")).toBeTruthy();
    expect(state.deleteMetricRange).not.toHaveBeenCalled();
    expect(state.setMetricRange).not.toHaveBeenCalled();
  });

  it("Keep it dismisses the confirmation without removing anything", async () => {
    renderEditor({ suggested: general, override: mine({ low: 4.5, high: 7 }) });
    fireEvent.click(screen.getByRole("button", { name: "Remove my range" }));
    fireEvent.click(screen.getByRole("button", { name: "Keep it" }));
    await waitFor(() => expect(screen.queryByText("Remove your range?")).toBeNull());
    expect(state.deleteMetricRange).not.toHaveBeenCalled();
    expect(state.setMetricRange).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Remove my range" })).toBeTruthy();
  });

  it("Remove my range PUTs every bound null for a favourite, so the star survives", async () => {
    renderEditor({ suggested: general, override: mine({ low: 4.5, high: 7, target: 5.5, favorite: true }) });
    fireEvent.click(screen.getByRole("button", { name: "Remove my range" }));
    confirmRemove();
    await waitFor(() => expect(state.setMetricRange).toHaveBeenCalledTimes(1));
    expect(state.setMetricRange).toHaveBeenCalledWith("fam1", {
      member_id: "m1", metric_type: "blood_glucose", custom_metric: null, unit: "mmol/L",
      low: null, high: null, target: null, value2_low: null, value2_high: null,
    });
    expect(state.deleteMetricRange).not.toHaveBeenCalled();
  });

  it("a favourite-only row carries no range to remove", () => {
    renderEditor({ suggested: null, override: mine({ favorite: true }) });
    expect(screen.queryByRole("button", { name: "Remove my range" })).toBeNull();
  });

  // Pre-fill rule (owner-approved; Android/iOS mirror it): empty fields open on the suggestion
  // ONLY while the person has no personal bound. A high-only "≤ 10" must not reopen with a low.
  it("leaves a side the person left blank empty once they have any personal bound", () => {
    renderEditor({ suggested: general, override: mine({ high: 10 }) });
    expect((screen.getByLabelText(/Low/) as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText(/High/) as HTMLInputElement).value).toBe("10");
    expect(screen.getByRole("button", { name: "Use suggested range" })).toBeTruthy();
  });

  it("a target-only range also keeps both sides blank", () => {
    renderEditor({ suggested: general, override: mine({ target: 5.5 }) });
    expect((screen.getByLabelText(/Low/) as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText(/High/) as HTMLInputElement).value).toBe("");
  });

  it("a favourite-only row still opens on the suggestion", () => {
    renderEditor({ suggested: general, override: mine({ favorite: true }) });
    expect((screen.getByLabelText(/Low/) as HTMLInputElement).value).toBe("3.9");
  });

  it("Use suggested range converts a kept value from the override's unit into the suggestion's", async () => {
    // The person's low was saved in mg/dL; the suggestion is canonical mmol/L; the page shows mmol/L.
    renderEditor({ suggested: general, override: mine({ low: 90, unit: "mg/dL" }) });
    fireEvent.click(screen.getByRole("button", { name: "Use suggested range" }));
    await waitFor(() => expect(state.setMetricRange).toHaveBeenCalledTimes(1));
    const body = state.setMetricRange.mock.calls[0][1];
    expect(body.unit).toBe("mmol/L");
    expect(body.low).toBeCloseTo(4.995, 2);
    expect(body.high).toBe(7.8);
  });

  it("refetches the summary (resolved range and suggestion) after a save", async () => {
    const qc = renderEditor({ suggested: general });
    const spy = vi.spyOn(qc, "invalidateQueries");
    fireEvent.click(screen.getByRole("button", { name: /Save range/ }));
    await waitFor(() => expect(spy).toHaveBeenCalledWith({ queryKey: ["measurements", "fam1"] }));
    expect(spy).toHaveBeenCalledWith({ queryKey: ["metric-ranges", "fam1"] });
  });

  it("a field cleared from the suggestion saves as null — there is no fallback to fill it", async () => {
    renderEditor({ suggested: general });
    fireEvent.change(screen.getByLabelText(/High/), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: /Save range/ }));
    await waitFor(() => expect(state.setMetricRange).toHaveBeenCalledWith("fam1", expect.objectContaining({ low: 3.9, high: null })));
  });
});

afterEach(() => vi.useRealTimers());
