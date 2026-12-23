// The edit dialog's soft confirmation (an unusual value, or a reversed blood pressure): the
// concern shows as soon as it applies, the first "Save" acknowledges it without writing, and
// only then does the button read "Save anyway" — the click that saves. A button labelled
// "Save anyway" that did NOT save lost genuine readings when the user dismissed the dialog.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { INVALID_DECIMAL_FORMS, VALID_DECIMAL_FORMS } from "@/test/decimalForms";
import { EditMeasurementDialog } from "./EditMeasurementDialog";
import { ApiError } from "@/lib/api";
import { clearUserFormatPreferences, DECIMAL_HINT, setUserFormatPreferences } from "@/lib/utils";
import { indexBounds } from "@/lib/measurementBounds";
import { setRealtimeStreamLive } from "@/lib/realtime";
import type { Measurement } from "@/lib/types";

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-19T08:05:00Z"));
});

const state = vi.hoisted(() => ({ updateMeasurement: vi.fn() }));

vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {
    constructor(public status: number, message: string, public detail?: unknown) { super(message); }
  },
  api: { updateMeasurement: state.updateMeasurement },
}));

vi.mock("@/lib/useMeasurementBounds", () => ({
  useMeasurementBounds: () => indexBounds(undefined),
}));

const reading = (over: Partial<Measurement>): Measurement =>
  ({
    id: "r1",
    member_id: "m1",
    metric_type: "weight",
    value: 82,
    value2: null,
    unit: "kg",
    measured_at: "2026-09-01T08:00:00Z",
    notes: null,
    ...over,
  }) as Measurement;

function edit(measurement: Measurement) {
  const onSaved = vi.fn();
  const onClose = vi.fn();
  const qc = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={qc}>
      <EditMeasurementDialog familyId="fam1" measurement={measurement} onClose={onClose} onSaved={onSaved} />
    </QueryClientProvider>,
  );
  return { qc, onSaved, onClose };
}

describe("EditMeasurementDialog soft confirmation", () => {
  beforeEach(() => {
    state.updateMeasurement.mockReset();
    state.updateMeasurement.mockResolvedValue({});
  });
  afterEach(() => {
    cleanup();
    setRealtimeStreamLive(false);
  });

  it("a reversed blood pressure: Save acknowledges, then 'Save anyway' saves", async () => {
    edit(reading({ metric_type: "blood_pressure", value: 120, value2: 80, unit: "mmHg" }));
    fireEvent.change(screen.getByLabelText("Diastolic"), { target: { value: "130" } });
    expect(screen.getByText(/did you swap them\?/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Save anyway/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    expect(state.updateMeasurement).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: /^Save anyway$/ }));
    await waitFor(() => expect(state.updateMeasurement).toHaveBeenCalledTimes(1));
  });

  it("an unusual value asks the same way, and an edit afterwards asks again", () => {
    edit(reading({}));
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "350" } });
    expect(screen.getByText(/outside the usual entry range/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    expect(screen.getByRole("button", { name: /^Save anyway$/ })).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "360" } });
    expect(screen.getByRole("button", { name: /^Save$/ })).toBeTruthy();
    expect(state.updateMeasurement).not.toHaveBeenCalled();
  });

  it("an ordinary edit saves on the first click", async () => {
    edit(reading({}));
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "81.5" } });
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    await waitFor(() => expect(state.updateMeasurement).toHaveBeenCalledTimes(1));
  });

  it("edits a cached canonical response without copying output fields into PATCH", async () => {
    edit(reading({ metric_type: "blood_glucose", value: 90.091, unit: "mg/dL",
      canonical_value: 5, canonical_value2: null, canonical_unit: "mmol/L",
      canonical_status: "ready", canonical_version: 1 }));
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "100" } });
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    await waitFor(() => expect(state.updateMeasurement).toHaveBeenCalledTimes(1));
    const body = state.updateMeasurement.mock.calls[0][2];
    expect(body).toMatchObject({ value: 100, unit: "mg/dL" });
    expect(Object.keys(body).some((key) => key.startsWith("canonical_"))).toBe(false);
  });
});

describe("registry edit refusals", () => {
  it("keeps blank hints and rejects negative changes to either built-in value", () => {
    edit(reading({ metric_type: "blood_pressure", value: 120, value2: 80, unit: "mmHg" }));
    for (const [label, original] of [["Systolic", "120"], ["Diastolic", "80"]]) {
      const input = screen.getByLabelText(label) as HTMLInputElement;
      fireEvent.change(input, { target: { value: "-5" } });
      expect(input.value).toBe(original);
      fireEvent.change(input, { target: { value: "" } });
      expect(input.placeholder).toBe("Tap to enter");
      expect(input.value).toBe("");
    }
    expect(state.updateMeasurement).not.toHaveBeenCalled();
  });

  beforeEach(() => { state.updateMeasurement.mockReset(); state.updateMeasurement.mockResolvedValue({}); });
  afterEach(() => { cleanup(); setRealtimeStreamLive(false); });

  // DECIMAL_FORM_CASE D01.value
  // DECIMAL_FORM_CASE D01.value2
  it.each(VALID_DECIMAL_FORMS)("commaAndDotReachTheRealSave %s", async (raw, expected) => {
    edit(reading({ metric_type: "blood_glucose", value: 6, unit: "mmol/L" }));
    const field = screen.getByLabelText("Value");
    fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field);
    expect(field).toHaveProperty("value", raw);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    const anyway = screen.queryByRole("button", { name: "Save anyway" }); if (anyway) fireEvent.click(anyway);
    await waitFor(() => expect(state.updateMeasurement).toHaveBeenCalledTimes(1));
    expect(state.updateMeasurement.mock.calls[0][2].value).toBe(expected);
  });
  it.each(["Systolic", "Diastolic"])("malformedNonblankBlocksTheRealSave %s", label => {
    edit(reading({ metric_type: "blood_pressure", value: 120.5, value2: 80.5, unit: "mmHg" }));
    for (const raw of INVALID_DECIMAL_FORMS.filter(raw => raw !== "−6" && raw !== "1E-7")) {
      fireEvent.change(screen.getByLabelText(label), { target: { value: raw } });
      fireEvent.click(screen.getByRole("button", { name: "Save" }));
      expect(state.updateMeasurement).not.toHaveBeenCalled();
      expect(screen.getByLabelText(label)).toHaveProperty("value", raw);
    }
  });
  it("serializes an intentional diastolic clear as null", async () => {
    edit(reading({ metric_type: "blood_pressure", value: 120, value2: 80, unit: "mmHg" }));
    fireEvent.change(screen.getByLabelText("Diastolic"), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(state.updateMeasurement).toHaveBeenCalledTimes(1));
    expect(JSON.parse(JSON.stringify(state.updateMeasurement.mock.calls[0][2]))).toHaveProperty("value2", null);
  });
  it.each([80, null])("omits untouched diastolic %s from the serialized patch", async (value2) => {
    edit(reading({ metric_type: "blood_pressure", value: 120, value2, unit: "mmHg" }));
    fireEvent.change(screen.getByLabelText("Systolic"), { target: { value: "121" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(state.updateMeasurement).toHaveBeenCalledTimes(1));
    expect(JSON.parse(JSON.stringify(state.updateMeasurement.mock.calls[0][2]))).not.toHaveProperty("value2");
  });
  it("keeps the typed comma decimal in the unusual edit prompt", () => {
    edit(reading({ metric_type: "temperature", value: 37, unit: "°C" }));
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "41,5" } });
    expect(screen.getByRole("status").textContent).toBe("41,5 °C is outside the usual entry range of 35–40 °C. Check the value and unit before saving.");
  });
  it("preserves pasted comma decimals and saves the parsed edit", async () => {
    edit(reading({ metric_type: "blood_glucose", value: 6, unit: "mmol/L" }));
    const field = screen.getByLabelText("Value");
    fireEvent.change(field, { target: { value: "6,2" } });
    expect(field.getAttribute("type")).toBe("text");
    expect(field.getAttribute("inputmode")).toBe("decimal");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(state.updateMeasurement).toHaveBeenCalledWith("fam1", "r1", expect.objectContaining({ value: 6.2 })));
  });
  it.each([1e-7, 1e21])("expands %s so an unchanged custom pair saves", async (value) => {
    edit(reading({ metric_type: "other", custom_metric: "Trace", value, value2: value, unit: "cups" }));
    expect((screen.getByLabelText("Systolic") as HTMLInputElement).value).not.toMatch(/e/i);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(state.updateMeasurement).toHaveBeenCalledWith("fam1", "r1", expect.objectContaining({ value })));
    expect(state.updateMeasurement.mock.calls[0][2]).not.toHaveProperty("value2");
  });
  it("keeps invalid punctuation with an associated hint", () => {
    edit(reading({}));
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "1.234,5" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByRole("alert").textContent).toBe(DECIMAL_HINT);
    expect(screen.getByLabelText("Value")).toHaveProperty("value", "1.234,5");
    expect(screen.getByLabelText("Value").getAttribute("aria-describedby")).toContain("ed-error");
    expect(state.updateMeasurement).not.toHaveBeenCalled();
  });
  it("refuses a stale unit without changing it, then accepts a corrected retry", async () => {
    edit(reading({ unit: "cups" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByRole("alert").textContent).toBe("Choose a supported unit for Weight: kg, lb, st, g. Your entry is still here.");
    expect(screen.getByLabelText("Unit")).toHaveProperty("value", "cups");
    expect(state.updateMeasurement).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText("Unit"), { target: { value: "kg" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(state.updateMeasurement).toHaveBeenCalledTimes(1));
  });
  it("uses canonical bounds for a blank unit", () => {
    edit(reading({ unit: "  " }));
    expect(screen.getByLabelText("Unit")).toHaveProperty("value", "kg");
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "651" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByRole("alert").textContent).toBe("Enter Weight between 0.2 and 650 kg.");
  });
  it.each(["Kilogrammes", "lbs"])("accepts stored %s", async (unit) => {
    edit(reading({ unit })); fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(state.updateMeasurement).toHaveBeenCalledTimes(1));
  });
  it("retains paired values, notes and time on server hard refusal and retries", async () => {
    state.updateMeasurement.mockRejectedValueOnce(new ApiError(422, "refused", { code: "measurement_value_out_of_bounds", metric_type: "blood_pressure", field: "value2", entered_unit: "mmHg", allowed_units: ["mmHg", "kPa"], min: 10, max: 220 }));
    const { onSaved, onClose, qc } = edit(reading({ metric_type: "blood_pressure", value: 120, value2: 80, unit: "mmHg", notes: "resting" }));
    qc.setQueryData(["measurements", "fam1", "probe"], []);
    fireEvent.change(screen.getByLabelText("Diastolic"), { target: { value: "81,2" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Enter Blood pressure between 10 and 220 mmHg.");
    expect(screen.getByLabelText("Diastolic")).toHaveProperty("value", "81,2");
    expect(screen.getByLabelText("Notes")).toHaveProperty("value", "resting");
    expect(onSaved).not.toHaveBeenCalled(); expect(onClose).not.toHaveBeenCalled();
    expect(qc.getQueryState(["measurements", "fam1", "probe"])?.isInvalidated).toBe(false);
    const first = state.updateMeasurement.mock.calls[0][2];
    fireEvent.change(screen.getByLabelText("Diastolic"), { target: { value: "82,2" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    expect(state.updateMeasurement.mock.calls[1][2]).toEqual({ ...first, value2: 82.2 });
  });
  it("formats a server unsupported refusal and keeps the comma draft", async () => {
    state.updateMeasurement.mockRejectedValueOnce(new ApiError(422, "refused", { code: "measurement_unit_unsupported", metric_type: "blood_glucose", field: "unit", entered_unit: "mmol/L", allowed_units: ["mmol/L", "mg/dL"] }));
    const { onSaved } = edit(reading({ metric_type: "blood_glucose", value: 6, unit: "mmol/L" }));
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "6,2" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Choose a supported unit for Blood glucose: mmol/L, mg/dL. Your entry is still here.");
    expect(screen.getByLabelText("Value")).toHaveProperty("value", "6,2");
    expect(screen.getByRole("dialog")).toBeTruthy(); expect(onSaved).not.toHaveBeenCalled();
  });
  it("unusual wins over swap; Go back resets acknowledgement", () => {
    edit(reading({ metric_type: "blood_pressure", value: 220, value2: 220, unit: "mmHg" }));
    expect(screen.getByRole("status").textContent).toMatch(/^220 mmHg is outside/);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    fireEvent.click(screen.getByRole("button", { name: "Go back" }));
    expect(screen.getByRole("button", { name: "Save" })).toBeTruthy();
    expect(screen.getByLabelText("Systolic")).toHaveProperty("value", "220");
    expect(state.updateMeasurement).not.toHaveBeenCalled();
  });
  it("allows a real 41.5 °C fever after acknowledgement", async () => {
    edit(reading({ metric_type: "temperature", value: 41.5, unit: "°C" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(state.updateMeasurement).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Save anyway" }));
    await waitFor(() => expect(state.updateMeasurement).toHaveBeenCalledTimes(1));
  });
});

afterEach(() => vi.useRealTimers());

describe("EditMeasurementDialog in the account's time zone", () => {
  beforeEach(() => {
    state.updateMeasurement.mockReset();
    state.updateMeasurement.mockResolvedValue({});
    setUserFormatPreferences({ country: "NZ", timezone: "Pacific/Auckland" }, { locale: "en-US", timezone: "UTC" });
  });
  afterEach(() => { cleanup(); clearUserFormatPreferences(); });

  const saved = async () => {
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    await waitFor(() => expect(state.updateMeasurement).toHaveBeenCalledTimes(1));
    return state.updateMeasurement.mock.calls[0][2].measured_at;
  };

  it("shows and saves the date and time on the account's clock", async () => {
    // 01:30 on 2 September in Auckland.
    edit(reading({ measured_at: "2026-09-01T13:30:00Z" }));
    expect(screen.getByLabelText("Date")).toHaveProperty("value", "2026-09-02");
    expect(screen.getByLabelText("Time")).toHaveProperty("value", "01:30");
    fireEvent.change(screen.getByLabelText("Time"), { target: { value: "02:45" } });
    expect(await saved()).toBe("2026-09-01T14:45:00.000Z");
  });

  it("keeps the exact instant when the date and time are left alone", async () => {
    edit(reading({ measured_at: "2026-09-01T13:30:42Z" }));
    fireEvent.change(screen.getByLabelText("Value"), { target: { value: "81" } });
    expect(await saved()).toBe("2026-09-01T13:30:42Z");
  });

  it("judges the future on the account's clock, and needs a date", () => {
    // Now is 21:05 on 19 October in Auckland.
    edit(reading({}));
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "2026-10-19" } });
    fireEvent.change(screen.getByLabelText("Time"), { target: { value: "21:10" } });
    fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
    expect(state.updateMeasurement).not.toHaveBeenCalled();
    for (const value of ["", "12026-10-19"]) {
      fireEvent.change(screen.getByLabelText("Date"), { target: { value } });
      fireEvent.click(screen.getByRole("button", { name: /^Save$/ }));
      expect(screen.getByRole("alert").textContent).toBe("Enter a valid date.");
    }
    expect(state.updateMeasurement).not.toHaveBeenCalled();
  });
});
