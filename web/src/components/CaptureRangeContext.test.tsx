// The one capture comparison (manual, voice, document) reads the DELIVERED server
// policy of the draft's person/series/proposed date. TWIN: Android CaptureRangeRedesignTest /
// SummaryConsumersTest ↔ iOS SummaryConsumersTests (same vectors).
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { CaptureDraft, ResolvedRange } from "@/lib/measurementSummary";
import { resolvedBand, summaryResponseFor } from "@/test/measurementSummaryFixtures";
import { setUserTimeZone } from "@/lib/utils";
import type { Member, SeriesSummary } from "@/lib/types";
import { CAPTURE_UNAVAILABLE, CaptureRangeContext, captureComparison } from "./CaptureRangeContext";

const WIDE = resolvedBand("mmol/L", { low: 3.9, high: 10 }, "Personal target");
const PERSONAL = resolvedBand("mmol/L", { low: 5, high: 8 }, "Personal target");
const BP = resolvedBand("mmHg", { low: 90, high: 120, value2_low: 60, value2_high: 80 }, "Personal target");

function servePolicies(policies: Partial<Record<string, ResolvedRange>>) {
  return vi.spyOn(api, "getMeasurementsSummary").mockImplementation(async (_family, opts) => {
    const url = new URL("http://test/measurements/summary");
    for (const [k, v] of Object.entries(opts ?? {})) if (v != null) url.searchParams.set(k, String(v));
    return summaryResponseFor(url, policies);
  });
}

const glucose = (value: number, unit = "mmol/L", over: Partial<CaptureDraft> = {}): CaptureDraft => ({
  memberId: "p1", metric: "blood_glucose", customMetric: null, unit, measuredAt: "2026-10-16T12:00:00Z",
  value, value2: null, ...over,
});

function renderDraft(draft: CaptureDraft | null) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><CaptureRangeContext familyId="f1" draft={draft} /></QueryClientProvider>);
}

beforeEach(() => setUserTimeZone("UTC"));
afterEach(() => { cleanup(); vi.restoreAllMocks(); setUserTimeZone(undefined); });

describe("CaptureRangeContext", () => {
  it("compares glucose 9 with the delivered range, and names its label", async () => {
    servePolicies({ blood_glucose: WIDE });
    renderDraft(glucose(9));
    expect(await screen.findByText("Within your range")).toBeTruthy();
    expect(screen.getByText("Personal target 3.9–10 mmol/L")).toBeTruthy();
  });

  it("calls the same 9 above a delivered personal target", async () => {
    servePolicies({ blood_glucose: PERSONAL });
    renderDraft(glucose(9));
    expect(await screen.findByText("Above your range")).toBeTruthy();
    expect(screen.getByText("Personal target 5–8 mmol/L")).toBeTruthy();
  });

  it("asks for the label-only policy of the draft's person, series and account date", async () => {
    setUserTimeZone("Europe/London");
    const read = servePolicies({ blood_glucose: WIDE });
    renderDraft(glucose(9, "mmol/L", { measuredAt: "2026-10-16T22:30:00Z" }));
    await screen.findByText("Within your range");
    expect(read).toHaveBeenCalledWith("f1", expect.objectContaining({
      member_id: "p1", metric_type: "blood_glucose", start: "2026-10-15T23:00:00.000Z",
      end: "2026-10-16T23:00:00.000Z", tz: "Europe/London", hist_bins: 12, agp_slots: 0 }));
  });

  it("says the comparison is unavailable without a delivered policy, never a default band", async () => {
    servePolicies({});
    renderDraft(glucose(25));
    expect(await screen.findByText(CAPTURE_UNAVAILABLE)).toBeTruthy();
    expect(screen.queryByText("Above your range")).toBeNull();
  });

  it("renders nothing for a blank or invalid entry", () => {
    const { container } = renderDraft(null);
    expect(container.textContent).toBe("");
  });

  it("judges a blood-pressure draft on both values", async () => {
    servePolicies({ blood_pressure: BP });
    renderDraft({ memberId: "p1", metric: "blood_pressure", customMetric: null, unit: "mmHg",
      measuredAt: "2026-10-16T12:00:00Z", value: 85, value2: 95 });
    expect(await screen.findByText("Above your range")).toBeTruthy();
    expect(screen.getByText("Personal target 90–120/60–80 mmHg")).toBeTruthy();
  });
});

describe("captureComparison (pure)", () => {
  const ready = (range: ResolvedRange, draft: CaptureDraft) => {
    const url = new URL("http://test/measurements/summary");
    const day = draft.measuredAt.slice(0, 10);
    url.searchParams.set("member_id", draft.memberId);
    url.searchParams.set("metric_type", draft.metric);
    url.searchParams.set("start", `${day}T00:00:00.000Z`);
    const next = new Date(Date.parse(`${day}T00:00:00Z`) + 86_400_000).toISOString();
    url.searchParams.set("end", next);
    url.searchParams.set("tz", "UTC");
    const [summary] = summaryResponseFor(url, { [draft.metric]: range });
    return { status: "ready" as const, summary };
  };

  it("includes exact edges and refuses adjacent values, in either unit", () => {
    for (const [value, unit, status] of [
      [3.9, "mmol/L", "normal"], [10, "mmol/L", "normal"], [3.8999999, "mmol/L", "low"], [10.0000001, "mmol/L", "high"],
      [180.182, "mg/dL", "normal"], [162.1638, "mg/dL", "normal"],
    ] as const) {
      const draft = glucose(value, unit);
      expect(captureComparison(draft, ready(WIDE, draft)).status, `${value} ${unit}`).toBe(status);
    }
    const mg = glucose(162.1638, "mg/dL");
    expect(captureComparison(mg, ready(PERSONAL, mg))).toEqual({ status: "high", band: "Personal target 90.1–144.1 mg/dL" });
  });

  it("never calls a blood pressure with a missing partner Normal", () => {
    const draft: CaptureDraft = { memberId: "p1", metric: "blood_pressure", customMetric: null, unit: "mmHg",
      measuredAt: "2026-10-16T12:00:00Z", value: 110, value2: null };
    expect(captureComparison(draft, ready(BP, draft)).status).toBeNull();
    expect(captureComparison({ ...draft, value: 110, value2: 95 }, ready(BP, draft)).status).toBe("high");
  });

  it("names the delivered range's own unit when the draft has none", () => {
    const draft: CaptureDraft = { ...glucose(9), unit: null };
    expect(captureComparison(draft, ready(WIDE, draft))).toEqual({ status: "normal", band: "Personal target 3.9–10 mmol/L" });
  });

  it("refuses a stale person's policy", () => {
    const draft = glucose(9);
    expect(captureComparison({ ...draft, memberId: "p2" }, ready(WIDE, draft)).status).toBeNull();
  });
});

it("never blocks: the comparison is informational even while the policy is pending", async () => {
  vi.spyOn(api, "getMeasurementsSummary").mockReturnValue(new Promise(() => {}));
  renderDraft(glucose(9));
  await waitFor(() => expect(screen.getByText(CAPTURE_UNAVAILABLE)).toBeTruthy());
});

// With a delivered policy and no personal bound, the capture line offers the canonical
// range editor, pre-filled from the delivered suggestion. TWIN: Android/iOS offer tests.
describe("range offer", () => {
  const alex = { id: "p1", display_name: "Alex", is_self: true } as Member;
  const BP_SUGGESTED = resolvedBand("mmHg", { low: 90, high: 120, value2_low: 60, value2_high: 80 }, "General reference");
  const bpDraft: CaptureDraft = { memberId: "p1", metric: "blood_pressure", customMetric: null, unit: "mmHg",
    measuredAt: "2026-10-16T12:00:00Z", value: 118, value2: 76 };

  function serve(resolved: ResolvedRange | null, suggested: ResolvedRange | null) {
    return vi.spyOn(api, "getMeasurementsSummary").mockImplementation(async (_family, opts) => {
      const url = new URL("http://test/measurements/summary");
      for (const [k, v] of Object.entries(opts ?? {})) if (v != null) url.searchParams.set(k, String(v));
      const [row] = summaryResponseFor(url, {});
      return [{ ...row, resolved_range: resolved, suggested_range: suggested } as SeriesSummary];
    });
  }

  function renderOffer(draft: CaptureDraft | null, props: { offerRangeFor?: Member; compact?: boolean } = {}) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    return render(<QueryClientProvider client={qc}>
      <CaptureRangeContext familyId="f1" draft={draft} {...props} />
    </QueryClientProvider>);
  }

  it("offers 'No range set yet' and a named button, and the editor opens on the suggestion", async () => {
    serve(null, BP_SUGGESTED);
    renderOffer(bpDraft, { offerRangeFor: alex });
    expect(await screen.findByText("No range set yet")).toBeTruthy();
    expect(screen.queryByText(CAPTURE_UNAVAILABLE)).toBeNull();
    const button = screen.getByRole("button", { name: "Choose a range for Blood pressure" });
    expect(button.textContent).toContain("Choose a range");
    fireEvent.click(button);
    expect(await screen.findByLabelText(/Systolic low/)).toHaveProperty("value", "90");
    expect(screen.getByLabelText(/Systolic high/)).toHaveProperty("value", "120");
    expect(screen.getByLabelText(/Diastolic low/)).toHaveProperty("value", "60");
    expect(screen.getByLabelText(/Diastolic high/)).toHaveProperty("value", "80");
  });

  it("opens blank for a series whose policy carries no suggestion", async () => {
    serve(null, null);
    renderOffer(bpDraft, { offerRangeFor: alex });
    fireEvent.click(await screen.findByRole("button", { name: "Choose a range for Blood pressure" }));
    expect(await screen.findByLabelText(/Systolic low/)).toHaveProperty("value", "");
  });

  it("treats an all-empty resolved range as no range", async () => {
    serve(resolvedBand("mmHg", {}), BP_SUGGESTED);
    renderOffer(bpDraft, { offerRangeFor: alex });
    expect(await screen.findByText("No range set yet")).toBeTruthy();
  });

  it("keeps today's line without offerRangeFor", async () => {
    serve(null, BP_SUGGESTED);
    const { container } = renderOffer(bpDraft);
    expect(await screen.findByText(CAPTURE_UNAVAILABLE)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Choose a range/ })).toBeNull();
    // A review row has no offer to replace, so it is no live region (no chatter as rows load).
    expect(container.querySelector("[aria-live]")).toBeNull();
  });

  // Saving a range unmounts the focused "Choose a range" button, so the verdict that
  // replaces it must be announced. The offer and the verdict share ONE polite live region (the
  // same element). TWIN: Android CaptureRangeRedesignTest ↔ iOS CaptureRangeContext announcement.
  it("announces the verdict that replaces the offer from the same polite live region", async () => {
    let personal: ResolvedRange | null = null;
    vi.spyOn(api, "getMeasurementsSummary").mockImplementation(async (_family, opts) => {
      const url = new URL("http://test/measurements/summary");
      for (const [k, v] of Object.entries(opts ?? {})) if (v != null) url.searchParams.set(k, String(v));
      const [row] = summaryResponseFor(url, {});
      return [{ ...row, resolved_range: personal, suggested_range: BP_SUGGESTED } as SeriesSummary];
    });
    const save = vi.spyOn(api, "setMetricRange").mockImplementation(async () => {
      personal = BP;
      return {} as never;
    });
    renderOffer(bpDraft, { offerRangeFor: alex });
    const region = (await screen.findByText("No range set yet")).closest("[aria-live]");
    expect(region?.getAttribute("aria-live")).toBe("polite");
    expect(region?.getAttribute("aria-atomic")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: "Choose a range for Blood pressure" }));
    await screen.findByLabelText(/Systolic low/);
    fireEvent.click(screen.getByRole("button", { name: /Save range/ }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    const verdict = await screen.findByText("Within your range");
    expect(verdict.closest("[aria-live]")).toBe(region);
    expect(screen.queryByRole("button", { name: /Choose a range/ })).toBeNull();
  });

  it("is not offered in a compact row", async () => {
    serve(null, BP_SUGGESTED);
    renderOffer(bpDraft, { offerRangeFor: alex, compact: true });
    expect(await screen.findByText(CAPTURE_UNAVAILABLE)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Choose a range/ })).toBeNull();
  });

  it("is not offered while the policy is pending, or when it failed", async () => {
    vi.spyOn(api, "getMeasurementsSummary").mockReturnValue(new Promise(() => {}));
    const pending = renderOffer(bpDraft, { offerRangeFor: alex });
    await waitFor(() => expect(screen.getByText(CAPTURE_UNAVAILABLE)).toBeTruthy());
    expect(screen.queryByRole("button", { name: /Choose a range/ })).toBeNull();
    pending.unmount();
    vi.restoreAllMocks();
    vi.spyOn(api, "getMeasurementsSummary").mockRejectedValue(new Error("offline"));
    renderOffer(bpDraft, { offerRangeFor: alex });
    await waitFor(() => expect(screen.getByText(CAPTURE_UNAVAILABLE)).toBeTruthy());
    expect(screen.queryByRole("button", { name: /Choose a range/ })).toBeNull();
  });

  it("shows the verdict, not the offer, once the person has a bound", async () => {
    serve(BP, BP_SUGGESTED);
    renderOffer(bpDraft, { offerRangeFor: alex });
    expect(await screen.findByText("Within your range")).toBeTruthy();
    expect(screen.queryByText("No range set yet")).toBeNull();
    expect(screen.queryByRole("button", { name: /Choose a range/ })).toBeNull();
  });

  it("is not offered for a cumulative series (its line would stay unavailable after saving)", async () => {
    serve(null, BP_SUGGESTED);
    const steps: CaptureDraft = { memberId: "p1", metric: "steps", customMetric: null, unit: "steps",
      measuredAt: "2026-10-16T12:00:00Z", value: 4000, value2: null };
    const first = renderOffer(steps, { offerRangeFor: alex });
    await waitFor(() => expect(screen.getByText(CAPTURE_UNAVAILABLE)).toBeTruthy());
    expect(screen.queryByRole("button", { name: /Choose a range/ })).toBeNull();
    first.unmount();
    const energy: CaptureDraft = { memberId: "p1", metric: "other", customMetric: "active energy", unit: "kcal",
      measuredAt: "2026-10-16T12:00:00Z", value: 300, value2: null };
    renderOffer(energy, { offerRangeFor: alex });
    await waitFor(() => expect(screen.getByText(CAPTURE_UNAVAILABLE)).toBeTruthy());
    expect(screen.queryByRole("button", { name: /Choose a range/ })).toBeNull();
  });

  it("is not offered when the summary carries daily totals", async () => {
    vi.spyOn(api, "getMeasurementsSummary").mockImplementation(async (_family, opts) => {
      const url = new URL("http://test/measurements/summary");
      for (const [k, v] of Object.entries(opts ?? {})) if (v != null) url.searchParams.set(k, String(v));
      const [row] = summaryResponseFor(url, {});
      return [{ ...row, resolved_range: null, suggested_range: BP_SUGGESTED, daily_totals: [] } as unknown as SeriesSummary];
    });
    renderOffer(bpDraft, { offerRangeFor: alex });
    await waitFor(() => expect(screen.getByText(CAPTURE_UNAVAILABLE)).toBeTruthy());
    expect(screen.queryByRole("button", { name: /Choose a range/ })).toBeNull();
  });
});
