import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { NUTRIENT_COPY, NUTRIENT_UPPER_LIMITS, UPPER_LIMIT_VERSION } from "@/lib/nutrition";
import type { HubTile, TileResult } from "@/lib/hubTypes";
import { HubCopy, tileStatusMessage, type HubTilePresentation } from "@/lib/hubs";
import { HubTileView } from "./HubTileView";

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
});
afterEach(() => { cleanup(); vi.useRealTimers(); });

it.each(["en-GB", "de-DE"])("preserves low lab number tiles in visible and accessible text (%s)", (numberLocale) => {
  const value = numberLocale === "de-DE" ? "0,004" : "0.004";
  render(<HubTileView memberId="m" numberLocale={numberLocale}
    tile={{ id: "psa", kind: "stat", title: "Latest PSA", ref: { domain: "lab", key: "psa" }, stat: "latest", compare: "previous_period", width: "half", height: "short" }}
    result={{ tile_id: "psa", kind: "stat", status: "ok", window: { start: "2026-09-01", end: "2026-09-30" },
      stat: { stat: "latest", value: 0.004, unit: "ng/mL", n: 5, previous: 0.002, previous_n: 5, delta: 0.002 } }} />);
  expect(screen.getByText(`${value} ng/mL`)).toBeTruthy();
  expect(screen.getByRole("group", { name: `Latest PSA: ${value} ng/mL` })).toBeTruthy();
  const previous = numberLocale === "de-DE" ? "0,002" : "0.002";
  expect(screen.getByText(`+${previous} ng/mL`)).toBeTruthy();
  expect(screen.getByText(/Previous period:/).textContent).toContain(`${previous} ng/mL`);
});

it.each(["en-GB", "de-DE"])("preserves lab compare bars and their accessible names (%s)", (numberLocale) => {
  const a = numberLocale === "de-DE" ? "0,004" : "0.004";
  const b = numberLocale === "de-DE" ? "0,002" : "0.002";
  const window = { start: "2026-09-01", end: "2026-09-30" };
  render(<HubTileView memberId="m" numberLocale={numberLocale}
    tile={{ id: "cmp", kind: "compare", title: "PSA comparison", refs: [{ domain: "lab", key: "psa" }], stat: "mean", width: "half", height: "short", mode: "previous_period" }}
    result={{ tile_id: "cmp", kind: "compare", status: "ok", window,
      compare: { stat: "mean", window_a: window, window_b: window, rows: [
        { ref: { domain: "lab", key: "psa" }, label: "PSA", a: 0.004, b: 0.002, a_n: 5, b_n: 5, unit: "ng/mL", delta: -0.002, withheld: false },
      ] } }} />);
  expect(screen.getByText(`${a} ng/mL · n = 5`)).toBeTruthy();
  expect(screen.getByText(`${b} ng/mL · n = 5`)).toBeTruthy();
  expect(screen.getByText(`Change: −${b} ng/mL`)).toBeTruthy();
  expect(screen.getByRole("img", { name: `PSA: before ${a} ng/mL (5 readings), after ${b} ng/mL (5 readings)` })).toBeTruthy();
});

it.each([
  ["hba1c", 7.8229801445694935, "%", "7.8 %"],
  ["hba1c", 62.5, "mmol/mol", "63 mmol/mol"],
  ["ldl", 1.005, "mmol/L", "1.01 mmol/L"],
] as const)("uses the identified analyte's display precision for %s %s %s", (key, value, unit, expected) => {
  const window = { start: "2026-09-01", end: "2026-09-30" };
  render(<HubTileView memberId="m" numberLocale="en-GB"
    tile={{ id: "v", kind: "stat", title: "Lab value", ref: { domain: "lab", key }, stat: "latest", compare: "none", width: "half", height: "short" }}
    result={{ tile_id: "v", kind: "stat", status: "ok", window, stat: { stat: "latest", value, unit, n: 5 } }} />);
  expect(screen.getByText(expected)).toBeTruthy();
  expect(screen.getByRole("group", { name: `Lab value: ${expected}` })).toBeTruthy();
  render(<HubTileView memberId="m" numberLocale="en-GB"
    tile={{ id: "c", kind: "compare", refs: [{ domain: "lab", key }], stat: "mean", mode: "previous_period", width: "half", height: "short" }}
    result={{ tile_id: "c", kind: "compare", status: "ok", window, compare: { stat: "mean", window_a: window, window_b: window, rows: [
      { ref: { domain: "lab", key }, label: "Lab comparison", a: value, b: value, unit, a_n: 5, b_n: 5, withheld: false },
    ] } }} />);
  expect(screen.getAllByText(`${expected} · n = 5`)).toHaveLength(2);
  expect(screen.getByRole("img", { name: `Lab comparison: before ${expected} (5 readings), after ${expected} (5 readings)` })).toBeTruthy();
});

it("keeps non-lab compare values on existing hub formatting", () => {
  const window = { start: "2026-09-01", end: "2026-09-30" };
  render(<HubTileView memberId="m" numberLocale="de-DE"
    tile={{ id: "c", kind: "compare", refs: [{ domain: "measurement", key: "weight" }], stat: "mean", mode: "previous_period", width: "half", height: "short" }}
    result={{ tile_id: "c", kind: "compare", status: "ok", window, compare: { stat: "mean", window_a: window, window_b: window, rows: [
      { ref: { domain: "measurement", key: "weight" }, label: "Weight", a: 82.04, b: 80, a_n: 5, b_n: 5, unit: "kg", withheld: false },
    ] } }} />);
  expect(screen.getByText("82 kg · n = 5")).toBeTruthy();
  expect(screen.getByRole("img", { name: "Weight: before 82 kg (5 readings), after 80 kg (5 readings)" })).toBeTruthy();
});

it("keeps the existing formatting for a non-lab number tile", () => {
  render(<HubTileView memberId="m" tile={{ id: "v", kind: "stat", ref: { domain: "measurement", key: "weight" }, stat: "latest", compare: "none", width: "half", height: "short" }}
    result={{ tile_id: "v", kind: "stat", status: "ok", window: { start: "2026-09-01", end: "2026-09-30" }, stat: { stat: "latest", value: 82.04, unit: "kg", n: 5 } }} />);
  expect(screen.getByText("82 kg")).toBeTruthy();
});

it("uses lab precision for a zero HbA1c change", () => {
  render(<HubTileView memberId="m" numberLocale="en-GB"
    tile={{ id: "s", kind: "stat", ref: { domain: "lab", key: "hba1c" }, stat: "latest", compare: "previous_period", width: "half", height: "short" }}
    result={{ tile_id: "s", kind: "stat", status: "ok", window: { start: "2026-09-01", end: "2026-09-30" },
      stat: { stat: "latest", value: 6.24, unit: "%", n: 5, previous: 6.24, previous_n: 5, delta: 0 } }} />);
  expect(screen.getByText("±0.0 %")).toBeTruthy();
});
it("shows unavailable when a completed answer lacks a newer layout tile", () => {
  render(<HubTileView memberId="m" tile={{ id: "new", kind: "note", text: "New plan", width: "half", height: "short" }} result={undefined} loading={false} />);
  expect(screen.getByText(tileStatusMessage("unavailable", null, null)!)).toBeTruthy();
  expect(screen.queryByText("New plan")).toBeNull();
  expect(screen.queryByRole("status")).toBeNull();
});
it("waits for the first answer while it is loading", () => {
  render(<HubTileView memberId="m" tile={{ id: "new", kind: "note", text: "New plan", width: "half", height: "short" }} result={undefined} loading />);
  expect(screen.queryByText(tileStatusMessage("unavailable", null, null)!)).toBeNull();
});
it("does not bypass a missing result with the live rich renderer", () => {
  const live = vi.fn(() => <p>Live medication list</p>);
  render(<HubTileView memberId="m" tile={{ id: "new", kind: "medications", width: "half", height: "short" }} result={undefined} inApp={live} />);
  expect(screen.getByText(tileStatusMessage("unavailable", null, null)!)).toBeTruthy();
  expect(live).not.toHaveBeenCalled();
});
it("accepts the contract's optional screening keys", () => {
  render(<HubTileView
    memberId="m"
    subject={{ birth_date: "1980-01-01", sex: "female" }}
    tile={{ id: "s", kind: "screening", width: "half", height: "short" } as HubTile}
    result={{ tile_id: "s", kind: "screening", status: "ok", window: { start: "2026-09-01", end: "2026-09-30" }, events: [] } as TileResult}
  />);
  expect(screen.getByText("Screening needs the person's age, sex and selected checks.")).toBeTruthy();
});

const PRESENTATION_WINDOW = { start: "2026-10-01T00:00:00Z", end: "2026-10-16T23:59:59Z" };

it("reports first-read failure and retains safe resolver content on a failed refresh", () => {
  const report = vi.fn();
  const tile: HubTile = { id: "n", kind: "note", text: "Maya's saved plan", width: "half", height: "tall" };
  const { rerender } = render(<HubTileView tile={tile} memberId="maya" result={undefined} failed onPresentation={report} />);
  expect(report).toHaveBeenLastCalledWith("error");
  expect(screen.getByText(HubCopy.tileReadError)).toBeTruthy();
  expect(screen.queryByText("Maya's saved plan")).toBeNull();
  expect(screen.queryByText(/No data/)).toBeNull();
  const result: TileResult = { tile_id: "n", kind: "note", status: "ok", window: PRESENTATION_WINDOW };
  rerender(<HubTileView tile={tile} memberId="maya" result={result} failed onPresentation={report} />);
  expect(report).toHaveBeenLastCalledWith("error");
  expect(screen.getByText(HubCopy.tileReadError)).toBeTruthy();
  expect(screen.getByText("Maya's saved plan")).toBeTruthy();
  rerender(<HubTileView tile={tile} memberId="maya" result={{ ...result, status: "forbidden" }} failed onPresentation={report} />);
  expect(report).toHaveBeenLastCalledWith("unavailable");
  expect(screen.queryByText("Maya's saved plan")).toBeNull();
  expect(screen.getByText("You don't have access to this.")).toBeTruthy();
});

it.each(["forbidden", "unavailable", "insufficient", "future_status"])("never invokes a live renderer for resolver %s", (status) => {
  const live = vi.fn(() => <p>Private source</p>);
  const report = vi.fn();
  render(<HubTileView memberId="mem" tile={{ id: "d", kind: "documents", height: "tall", width: "full" }}
    result={{ tile_id: "d", kind: "documents", status, reason: "private_item", window: PRESENTATION_WINDOW } as TileResult}
    inApp={live} onPresentation={report} />);
  expect(live).not.toHaveBeenCalled();
  expect(screen.queryByText("Private source")).toBeNull();
  expect(screen.getByText(tileStatusMessage(status, "private_item", null)!)).toBeTruthy();
  expect(report).toHaveBeenLastCalledWith("unavailable");
});

it.each([
  ["stat", {}, {}, "unavailable"],
  ["stat", {}, { stat: { stat: "latest", value: 0, n: 1 } }, "populated"],
  ["stat", {}, { stat: { stat: "latest", value: null, n: 0 } }, "empty"],
  ["chart", {}, {}, "unavailable"],
  ["chart", {}, { series: { series: [] } }, "empty"],
  ["overlay", {}, { series: { series: [] } }, "empty"],
  ["correlation", {}, {}, "unavailable"],
  ["compare", {}, {}, "unavailable"],
  ["compare", {}, { compare: { stat: "mean", rows: [], window_a: PRESENTATION_WINDOW, window_b: PRESENTATION_WINDOW } }, "unavailable"],
  ["sleep", {}, {}, "unavailable"],
  ["sleep", {}, { sleep_entries: [] }, "empty"],
  ["mood", {}, { mood_points: [{ entry_date: "2026-10-10", mood: null }] }, "empty"],
  ["mood", {}, { mood_points: [{ entry_date: "2026-10-10", mood: 0 }] }, "populated"],
  ["appointments", {}, { events: [{ id: "e", event_type: "supplement", scheduled_for: "2026-10-10" }] }, "empty"],
  ["episodes", { kinds: ["migraine"] }, { episodes: [{ id: "e", kind: "other", started_at: "2026-10-10" }] }, "empty"],
  ["assessment", { questionnaire_key: "phq9" }, { assessments: [{ id: "a", questionnaire_key: "gad7", score: 0, taken_on: "2026-10-10" }] }, "empty"],
  ["assessment", { questionnaire_key: "phq9" }, { assessments: [{ id: "a", questionnaire_key: "phq9", score: 0, taken_on: "2026-10-10" }] }, "populated"],
  ["adherence", {}, { supplements: [], intakes: [] }, "unavailable"],
  ["adherence", {}, { supplements: [{ id: "s", name: "As needed", frequency: "as_needed" }], intakes: [] }, "unavailable"],
  ["note", { text: "   " }, {}, "empty"],
  ["note", { text: "Maya's plan" }, {}, "populated"],
  ["glucose", {}, {}, "unavailable"],
  ["insulin", {}, {}, "unavailable"],
  ["carbs", {}, {}, "unavailable"],
  ["triggers", {}, {}, "unavailable"],
  ["triggers", {}, { trigger_analysis: { status: "locked", attacks_logged: 1, attacks_needed: 5, findings: [] } }, "unavailable"],
  ["stand_test", {}, {}, "unavailable"],
  ["stand_test", {}, { orthostatic: { count: 0 } }, "empty"],
  ["stand_test", {}, { orthostatic: { count: 1, threshold: 30 } }, "populated"],
  ["documents", {}, {}, "unavailable"],
  ["documents", {}, { documents: [] }, "empty"],
  ["medications", {}, {}, "unavailable"],
  ["medications", {}, { supplements: [] }, "empty"],
  ["screening", { keys: ["diabetic_eye_screening"] }, { events: [] }, "unavailable"],
] as const)("reports the rendered content of %s (%j, %j) as %s", (kind, config, payload, expected) => {
  const report = vi.fn();
  render(<HubTileView memberId="mem" onPresentation={report} asOfDate="2026-10-16"
    tile={{ id: "t", kind, ...config } as HubTile}
    result={{ tile_id: "t", kind, status: "ok", window: PRESENTATION_WINDOW, ...payload } as unknown as TileResult} />);
  expect(report).toHaveBeenLastCalledWith(expected);
  expect(screen.getAllByRole("group")[0].getAttribute("aria-busy")).toBe("false");
});

it.each(["ok", "client", "empty"] as const)("shows unavailable adherence analysis for a real %s no-schedule response", (status) => {
  const report = vi.fn();
  render(<HubTileView memberId="maya" onPresentation={report}
    tile={{ id: "a", kind: "adherence", width: "half", height: "tall", supplement_ids: [] }}
    result={{ tile_id: "a", kind: "adherence", status, window: PRESENTATION_WINDOW, supplements: [], intakes: [] }} />);
  expect(report).toHaveBeenLastCalledWith("unavailable");
  expect(screen.getByText("No schedule to measure against")).toBeTruthy();
  expect(screen.queryByText(tileStatusMessage("empty", null, null)!)).toBeNull();
});

it("does not treat a missing adherence payload as a known absent schedule", () => {
  const report = vi.fn();
  render(<HubTileView memberId="maya" onPresentation={report}
    tile={{ id: "a", kind: "adherence", width: "half", height: "tall", supplement_ids: [] }}
    result={{ tile_id: "a", kind: "adherence", status: "empty", window: PRESENTATION_WINDOW }} />);
  expect(report).toHaveBeenLastCalledWith("unavailable");
  expect(screen.queryByText("No schedule to measure against")).toBeNull();
  expect(screen.getByText("This tile couldn't be loaded.")).toBeTruthy();
});

it.each([
  ["insulin", { doses: [] }, HubCopy.noInsulin],
  ["carbs", { carb_days: [] }, HubCopy.noCarbs],
  ["lab_trend", { lab_results: [], series: { series: [] } }, HubCopy.noLabs],
  ["documents", { documents: [] }, HubCopy.noDocuments],
] as const)("uses compact static %s empty copy without a write action", (kind, payload, text) => {
  for (const status of ["ok", "empty"] as const) {
    const report = vi.fn();
    const view = render(<HubTileView memberId="mem" onPresentation={report} tile={{ id: kind, kind } as HubTile}
      result={{ tile_id: kind, kind, status, window: PRESENTATION_WINDOW, ...payload } as unknown as TileResult} />);
    expect(screen.getByText(text)).toBeTruthy();
    expect(report).toHaveBeenLastCalledWith("empty");
    expect(screen.queryByRole("button")).toBeNull();
    view.unmount();
  }
});

it.each([
  ["insulin", { doses: [{ id: "d", member_id: "mem", kind: "insulin", amount: 4, unit: "units", taken_at: "2026-10-16T12:00:00Z", name: "Insulin" }] }, "4 units"],
  ["carbs", { carb_days: [{ day: "2026-10-16", carbs_g: 0 }] }, "0 g"],
] as const)("shows one %s observation as populated text", (kind, payload, text) => {
  const report = vi.fn();
  render(<HubTileView memberId="mem" onPresentation={report} tile={{ id: kind, kind, height: "tall", width: "half" }}
    result={{ tile_id: kind, kind, status: "ok", window: PRESENTATION_WINDOW, ...payload } as unknown as TileResult} />);
  expect(report).toHaveBeenLastCalledWith("populated");
  expect(screen.getByText(text, { exact: false })).toBeTruthy();
  expect(screen.queryByText(/Not enough|No insulin doses|No carbohydrate entries/)).toBeNull();
});

it("retains nonnumeric lab records and exclusion notes without claiming no results", () => {
  const report = vi.fn();
  render(<HubTileView memberId="mem" onPresentation={report} tile={{ id: "lab", kind: "lab_trend", analyte: "psa", height: "tall", width: "half" }}
    result={{ tile_id: "lab", kind: "lab_trend", status: "ok", window: PRESENTATION_WINDOW,
      lab_results: [{ id: "r", value_text: "Detected", flag: "abnormal" }],
      series: { series: [{ ref: { domain: "lab", key: "psa" }, label: "PSA", unit: "ng/mL", grain: "raw", points: [], excluded: 1 }] },
    } as unknown as TileResult} />);
  expect(report).toHaveBeenLastCalledWith("unavailable");
  expect(screen.getByText(HubCopy.noNumericLabs)).toBeTruthy();
  expect(screen.getByText("Detected")).toBeTruthy();
  expect(screen.getByText("1 result in a unit that couldn't be converted was left out.")).toBeTruthy();
  expect(screen.queryByText(HubCopy.noLabs)).toBeNull();
});

it("forwards exact resolved bounds and ignores a late live report after a member/window switch", () => {
  const report = vi.fn();
  let publish!: (state: HubTilePresentation) => void;
  const live = vi.fn((_tile, callback) => { publish = callback; return <p>Live source</p>; });
  const result: TileResult = { tile_id: "i", kind: "insulin", status: "client", window: PRESENTATION_WINDOW };
  const draw = (memberId: string, resolved = result) => <HubTileView tile={{ id: "i", kind: "insulin", height: "tall", width: "half" }}
    memberId={memberId} result={resolved} inApp={live} onPresentation={report} />;
  const { rerender } = render(draw("maya"));
  expect(live).toHaveBeenLastCalledWith(expect.anything(), expect.any(Function), PRESENTATION_WINDOW);
  const late = publish;
  act(() => publish("populated"));
  rerender(draw("alex", { ...result, window: { ...PRESENTATION_WINDOW, start: "2026-10-10T00:00:00Z" } }));
  expect(report).toHaveBeenLastCalledWith("loading");
  act(() => late("empty"));
  expect(report).toHaveBeenLastCalledWith("loading");
});

it.each(["chart", "overlay", "lab_trend"] as const)("counts only numeric %s points and preserves one zero-valued result", (kind) => {
  const report = vi.fn();
  const tile = { id: "s", kind, title: "PSA", analyte: "psa", height: "tall", width: "half" } as HubTile;
  const result = { tile_id: "s", kind, status: "ok", window: PRESENTATION_WINDOW,
    series: { series: [{ ref: { domain: "lab", key: "psa" }, label: "PSA", unit: "ng/mL", grain: "raw", points: [{ t: "2026-10-10", v: null }] }] },
    ...(kind === "lab_trend" ? { lab_results: [] } : {}),
  } as unknown as TileResult;
  const { rerender } = render(<HubTileView tile={tile} result={result} memberId="mem" onPresentation={report} />);
  expect(report).toHaveBeenLastCalledWith("empty");
  expect(screen.queryByRole("img")).toBeNull();
  expect(screen.queryByRole("table")).toBeNull();
  rerender(<HubTileView tile={tile} memberId="mem" onPresentation={report} result={{
    ...result, series: { series: [{ ...result.series!.series[0], points: [{ t: "2026-10-10", v: 0 }] }] },
  }} />);
  expect(report).toHaveBeenLastCalledWith("populated");
  expect(screen.queryByText(HubCopy.noLabs)).toBeNull();
});

it("treats a known missing document condition as unavailable before starting a live read", () => {
  const live = vi.fn(() => <p>Documents</p>);
  const report = vi.fn();
  render(<HubTileView memberId="mem" recordId={null} inApp={live} onPresentation={report}
    tile={{ id: "d", kind: "documents", width: "half", height: "tall" }}
    result={{ tile_id: "d", kind: "documents", status: "empty", window: PRESENTATION_WINDOW, documents: [] }} />);
  expect(screen.getByText(HubCopy.documentNeedsCondition)).toBeTruthy();
  expect(screen.queryByText(HubCopy.noDocuments)).toBeNull();
  expect(report).toHaveBeenLastCalledWith("unavailable");
  expect(live).not.toHaveBeenCalled();
});

it("clears an old live report when resolver authority is withdrawn and restored", () => {
  const report = vi.fn();
  let publish!: (state: HubTilePresentation) => void;
  const live = (_tile: HubTile, callback?: (state: HubTilePresentation) => void) => {
    publish = callback!; return <p>Live content</p>;
  };
  const draw = (status: TileResult["status"]) => <HubTileView memberId="mem" onPresentation={report} inApp={live}
    tile={{ id: "i", kind: "insulin", width: "half", height: "tall" }}
    result={{ tile_id: "i", kind: "insulin", status, window: PRESENTATION_WINDOW }} />;
  const { rerender } = render(draw("client"));
  const late = publish;
  act(() => publish("populated"));
  rerender(draw("forbidden"));
  expect(report).toHaveBeenLastCalledWith("unavailable");
  expect(screen.queryByText("Live content")).toBeNull();
  rerender(draw("client"));
  expect(report).toHaveBeenLastCalledWith("loading");
  act(() => late("empty"));
  expect(report).toHaveBeenLastCalledWith("loading");
});

// A nutrition stat's mean is a goal summary, never a daily upper-limit
// verdict. The tile says it is recorded food only and compares the ORIGINAL day totals only after
// an explicit adult choice. Twins: Android/iOS hub tile tests.
it("labels a nutrition stat food-only and compares its daily totals, not the mean", () => {
  const window = { start: "2026-10-01", end: "2026-10-16" };
  const meta = {
    basis: "food_only" as const, reference_version: UPPER_LIMIT_VERSION, complete: true,
    references: NUTRIENT_UPPER_LIMITS as unknown as never[],
    days: [
      { day: "2026-10-15", nutrients: { vitamin_d_iu: 5000 }, assessments: {} },
      { day: "2026-10-16", nutrients: { vitamin_d_iu: 0 }, assessments: {} },
    ],
  };
  render(<HubTileView memberId="m" subject={{ birth_date: "1980-01-02", birth_year: 1980, sex: "female" }}
    tile={{ id: "d", kind: "stat", title: "Vitamin D", ref: { domain: "nutrition", key: "vitamin_d_iu" }, stat: "mean", compare: "none", width: "half", height: "short" }}
    result={{ tile_id: "d", kind: "stat", status: "ok", window,
      stat: { stat: "mean", value: 2500, unit: "IU", n: 2, nutrient_interpretation: meta } }} />);
  expect(screen.getByText(NUTRIENT_COPY.foodOnlyScope)).toBeTruthy();
  expect(screen.getByText(NUTRIENT_COPY.supplementsExcluded)).toBeTruthy();
  expect(screen.queryByText(/Above the reference upper limit —/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: NUTRIENT_COPY.referenceTitle }));
  fireEvent.click(screen.getByRole("radio", { name: NUTRIENT_COPY.adultChoice }));
  // The 2500 mean is below 4000; the 5000 day still shows as the one exception.
  expect(screen.getAllByText(/Above the reference upper limit —/)).toHaveLength(1);
});

it("keeps non-nutrition stat tiles free of the food-only block", () => {
  render(<HubTileView memberId="m"
    tile={{ id: "w", kind: "stat", title: "Weight", ref: { domain: "measurement", key: "weight" }, stat: "latest", compare: "none", width: "half", height: "short" }}
    result={{ tile_id: "w", kind: "stat", status: "ok", window: { start: "2026-10-01", end: "2026-10-16" },
      stat: { stat: "latest", value: 70, unit: "kg", n: 3 } }} />);
  expect(screen.queryByText(NUTRIENT_COPY.foodOnlyScope)).toBeNull();
});
