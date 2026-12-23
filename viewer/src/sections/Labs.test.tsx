/**
 * Labs, against a real fixture archive.
 *
 * A lab value is meaningless without its range and its flag, so those are what this pins —
 * using the app's own vocabulary (`FLAG_LABEL`/`referenceText`), which is the point of
 * importing it rather than re-spelling it.
 */
import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ingest } from "~/data/loader";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { FIXTURES } from "~/test/fixtures";
import { renderSection } from "~/test/render";
import { PER_POINT_RANGES_SPOKEN, RANGES_DIFFER_NOTE, SOME_SUGGESTED_NOTE } from "@/lib/labs";
import { setUserTimeZone } from "@/lib/utils";
import { analyteSeries, LabPanelDetail, LabsIndex } from "./Labs";

const [LIPID, HBA1C, EARLIER_LIPID] = FIXTURES.lab_panels;
const INR_PANELS = [1.1, 1.3].map((value, index) => ({
  ...HBA1C,
  id: `inr-panel-${index}`,
  collected_on: `2026-01-0${index + 1}`,
  results: [{
    ...HBA1C.results[0],
    id: `inr-result-${index}`,
    analyte: "inr",
    value,
    unit: "",
    ref_low: 0.8,
    ref_high: 1.2,
  }],
}));

beforeEach(() => {
  resetArchive();
  localStorage.clear();
  deliverFixtureArchive();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const whiskers = (root: Element) => root.querySelectorAll('[data-testid="point-range"]');
const bandRects = (root: Element) => root.querySelectorAll('rect[class="fill-success/10"]');

function showPanel(id: string) {
  return renderSection(<LabPanelDetail />, { route: `/labs/${id}`, path: "/labs/:panelId" });
}

describe("the labs index", () => {
  it("lists panels newest first and flags the ones out of range", () => {
    renderSection(<LabsIndex />, { route: "/labs" });
    const links = screen.getAllByRole("link");
    expect(links.map((a) => a.getAttribute("href"))).toEqual([
      `/labs/${HBA1C.id}`,
      `/labs/${LIPID.id}`,
      `/record-explanations?source=lab_panel:${LIPID.id}`,
      `/labs/${EARLIER_LIPID.id}`,
      `/record-explanations?source=lab_panel:${EARLIER_LIPID.id}`,
    ]);
    expect(screen.getAllByRole("link", { name: /Lipid panel/ })[0].textContent).toContain(
      "2 out of range",
    );
  });

  it("sends a search result straight to that panel", () => {
    renderSection(<LabsIndex />, { route: `/labs?panel=${LIPID.id}`, path: "/labs" });
    expect(screen.getByTestId("route").textContent).toBe(`/labs/${LIPID.id}`);
  });
});

describe("one panel", () => {
  it("shows each analyte with its value, reference and flag", () => {
    showPanel(LIPID.id);
    expect(screen.getByText("5.4 mmol/L")).toBeTruthy();
    // referenceText's one-sided form, from the app's own helper.
    expect(screen.getByText("≤ 5")).toBeTruthy();
    expect(screen.getByText("≥ 1")).toBeTruthy();
    expect(screen.getAllByText("High")).toHaveLength(2);
    expect(screen.getByText("Normal")).toBeTruthy();
  });

  it("labels a suggested reference range, and only a suggested one", () => {
    ingest(["lab_panels", 1, { rows: [{
      ...LIPID,
      id: "aa000000-0000-4000-8000-0000000000fe",
      results: [
        { ...LIPID.results[0], id: "src-suggested", ref_low: 3.5, ref_high: 5.1, ref_source: "suggested" },
        { ...LIPID.results[0], id: "src-report", analyte: "sodium", ref_low: 135, ref_high: 145, ref_source: "report" },
        { ...LIPID.results[0], id: "src-old", analyte: "chloride", ref_low: 98, ref_high: 107 },
      ],
    }] }]);
    showPanel("aa000000-0000-4000-8000-0000000000fe");
    expect(screen.getByText("3.5–5.1 (suggested)")).toBeTruthy();
    expect(screen.getByText("135–145")).toBeTruthy();
    expect(screen.getByText("98–107")).toBeTruthy();
    expect(screen.getAllByText(/\(suggested\)/)).toHaveLength(1);
  });

  it("says so when an analyte has only ever been measured once", () => {
    showPanel(LIPID.id);
    fireEvent.click(screen.getByRole("button", { name: "Ldl" }));
    expect(
      screen.getByText(/Ldl was measured once in this archive/),
    ).toBeTruthy();
  });

  it("charts an analyte across the panels that measured it, with both axes titled", () => {
    // A second HbA1c draw, delivered as an extra shard part exactly as a real archive would.
    ingest([
      "lab_panels",
      1,
      {
        rows: [
          {
            ...HBA1C,
            id: "aa000000-0000-4000-8000-0000000000ff",
            collected_on: "2026-01-08",
            results: [{ ...HBA1C.results[0], id: "ab00-1", value: 44, flag: "high" }],
          },
        ],
      },
    ]);
    showPanel(HBA1C.id);
    fireEvent.click(screen.getByRole("button", { name: "Hba1c" }));
    // Prefix match: the name now continues with the period, extent and direction.
    expect(screen.getByRole("img", { name: /^Hba1c over time[.—]/ })).toBeTruthy();
    expect(screen.getByText("Hba1c (%)")).toBeTruthy();
    expect(screen.getByText("Date")).toBeTruthy();
  });

  it("explains itself when the archive lists no such panel", () => {
    showPanel("00000000-0000-4000-8000-00000000dead");
    expect(screen.getByText("This archive has no panel with that address")).toBeTruthy();
  });

  it.each(["", null])("charts two dimensionless INR draws with unit %s and their range", (unit) => {
    const panels = INR_PANELS.map((panel) => ({
      ...panel, results: panel.results.map((result) => ({ ...result, unit })),
    }));
    const series = analyteSeries(panels, HBA1C.member_id, "inr");
    expect(series.points.map((point) => point.value)).toEqual([1.1, 1.3]);
    expect([series.refLow, series.refHigh]).toEqual([0.8, 1.2]);
    expect(series.excluded).toBe(0);

    ingest(["lab_panels", 1, { rows: panels }]);
    showPanel(panels[1].id);
    fireEvent.click(screen.getByRole("button", { name: "Inr" }));
    expect(screen.getByRole("img", { name: /^Inr over time[.—]/ })).toBeTruthy();
    expect(screen.queryByText(/Inr was measured once/)).toBeNull();
  });

  it("excludes and counts a united INR draw without losing the two dimensionless draws", () => {
    const incompatible = {
      ...INR_PANELS[0],
      id: "incompatible-inr",
      collected_on: "2025-12-31",
      results: [{ ...INR_PANELS[0].results[0], id: "incompatible-result", unit: "mg/dL" }],
    };
    const panels = [incompatible, ...INR_PANELS];
    const series = analyteSeries(panels, HBA1C.member_id, "inr");
    expect(series.points.map((point) => point.value)).toEqual([1.1, 1.3]);
    expect([series.refLow, series.refHigh]).toEqual([0.8, 1.2]);
    expect(series.excluded).toBe(1);

    ingest(["lab_panels", 1, { rows: panels }]);
    showPanel(INR_PANELS[1].id);
    fireEvent.click(screen.getByRole("button", { name: "Inr" }));
    expect(screen.getByText(/1 result in another unit is not shown/)).toBeTruthy();
  });
});

it("uses the separate lab glucose and HbA1c factors",()=>{
  const make=(analyte:string,value:number,unit:string)=>({...HBA1C,results:[{...HBA1C.results[0],analyte,value,unit}]});
  const glucose=analyteSeries([make("glucose_fasting",90.08,"mg/dL")],HBA1C.member_id,"glucose_fasting");
  expect(glucose.unit).toBe("mmol/L");
  expect(glucose.points[0].value).toBeCloseTo(5,12);
  const hba=analyteSeries([make("hba1c",48,"mmol/mol")],HBA1C.member_id,"hba1c");
  expect(hba.unit).toBe("%");
  expect(hba.points[0].value).toBeCloseTo(48/10.929+2.15,12);
});


describe("lab trend conversion and display", () => {
  it("converts HbA1c with lab factors, excludes incompatible points and retains source rows and flags", () => {
    ingest(["lab_panels", 1, { rows: [
      { ...HBA1C, id: "alias-panel", collected_on: "2026-01-08",
        results: [{ ...HBA1C.results[0], id: "alias-result", value: 62, unit: "mmol/mol", flag: "critical_low" }] },
      { ...HBA1C, id: "incompatible", collected_on: "2026-01-09",
        results: [{ ...HBA1C.results[0], id: "bad-result", value: 999, unit: "bananas" }] },
    ] }]);
    showPanel("alias-panel");
    expect(screen.getByText("62 mmol/mol")).toBeTruthy();
    expect(screen.getByText("Critical low")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Hba1c" }));
    expect(screen.getByText("Hba1c (%)")).toBeTruthy();
    const label = screen.getByRole("img", { name: /Hba1c over time/ }).getAttribute("aria-label");
    expect(label).toContain("7.8 %");
    expect(label).toContain("2 points");
    expect(screen.getByText(/1 result in another unit is not shown/)).toBeTruthy();
    expect(screen.getByText(/2 results converted to %/)).toBeTruthy();
    expect(screen.getByText("Critical low")).toBeTruthy();
  });

  it.each(["μmol/L", "U/L"])("recognises creatinine aliases without coercing %s", (secondUnit) => {
    ingest(["lab_panels", 1, { rows: [78, 79].map((value, i) => ({
      ...HBA1C, id: `creatinine-${i}`, collected_on: `2026-01-0${8 + i}`,
      results: [{ ...HBA1C.results[0], id: `creatinine-result-${i}`, analyte: "creatinine",
        value, unit: i === 0 ? "umol/L" : secondUnit, ref_low: 60, ref_high: 100, flag: "critical_low" }],
    })) }]);
    showPanel("creatinine-1");
    expect(screen.getByText(`79 ${secondUnit}`)).toBeTruthy();
    expect(screen.getByText("Critical low")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Creatinine" }));
    if (secondUnit === "U/L") {
      expect(screen.queryByRole("img")).toBeNull();
      expect(screen.getByText(/was measured once/)).toBeTruthy();
      expect(screen.getByText(/1 result in another unit is not shown/)).toBeTruthy();
    } else {
      expect(screen.getByRole("img", { name: /^(Creatinine|Custom) over time/ }).getAttribute("aria-label")).toContain("2 points");
      expect(screen.queryByText(/another unit/)).toBeNull();
    }
  });

  it("does not call an entirely incompatible series measured once", () => {
    ingest(["lab_panels", 1, { rows: [{ ...HBA1C, id: "bad-creatinine",
      results: [{ ...HBA1C.results[0], analyte: "creatinine", value: 78, unit: "U/L" }],
    }] }]);
    showPanel("bad-creatinine");
    fireEvent.click(screen.getByRole("button", { name: "Creatinine" }));
    expect(screen.queryByText(/was measured once/)).toBeNull();
    expect(screen.getByText(/No numeric Creatinine results in a compatible unit/)).toBeTruthy();
    expect(screen.getByText(/1 result in another unit is not shown/)).toBeTruthy();
  });

  it("shows each plotted result's own range and never the range of a result it leaves out", () => {
    // The plotted results are the fixture's 38 mmol/mol (≤ 42 mmol/mol,
    // converted to %) and this 7 % (4–6 %); the newest, in bananas, is left out with its range.
    ingest(["lab_panels", 1, { rows: [
      { ...HBA1C, id: "older-reference", collected_on: "2026-07-08",
        results: [{ ...HBA1C.results[0], id: "older-reference-result", value: 7, unit: "%",
          ref_low: 4, ref_high: 6 }] },
      { ...HBA1C, id: "latest-incompatible", collected_on: "2026-07-09",
        results: [{ ...HBA1C.results[0], id: "latest-incompatible-result", value: 999,
          unit: "bananas", ref_low: 100, ref_high: 200 }] },
    ] }]);
    const { container } = showPanel("latest-incompatible");
    fireEvent.click(screen.getByRole("button", { name: "Hba1c" }));
    const label = screen.getByRole("img", { name: /Hba1c over time/ }).getAttribute("aria-label") ?? "";
    expect(label.endsWith(PER_POINT_RANGES_SPOKEN)).toBe(true);
    expect(whiskers(container)).toHaveLength(2);
    expect(bandRects(container)).toHaveLength(0);
    expect(screen.getByText(RANGES_DIFFER_NOTE)).toBeTruthy();
    // 100–200 bananas never joins the axis: the stated extent stays in single-digit %.
    const [, high] = label.match(/, [\d.]+ % to ([\d.]+) %/) ?? [];
    expect(Number(high)).toBeLessThan(10);
    expect(screen.getByText(/1 result in another unit is not shown/)).toBeTruthy();
  });

  it("keeps one shaded reference range when every plotted result shares it", () => {
    ingest(["lab_panels", 1, { rows: INR_PANELS }]);
    const { container } = showPanel(INR_PANELS[1].id);
    fireEvent.click(screen.getByRole("button", { name: "Inr" }));
    expect(bandRects(container)).toHaveLength(1);
    expect(whiskers(container)).toHaveLength(0);
    expect(screen.getByText(/^reference range 0\.8–1\.2$/)).toBeTruthy();
    expect(screen.queryByText(RANGES_DIFFER_NOTE)).toBeNull();
  });

  it("shows each result with its own range when the reports' ranges differ", () => {
    const panels = INR_PANELS.map((panel, i) => ({
      ...panel, results: panel.results.map((result) => ({ ...result, ref_low: 0.8 + i / 10, ref_high: 1.2 + i / 10 })),
    }));
    ingest(["lab_panels", 1, { rows: panels }]);
    const { container } = showPanel(panels[1].id);
    fireEvent.click(screen.getByRole("button", { name: "Inr" }));
    expect(bandRects(container)).toHaveLength(0);
    expect(whiskers(container)).toHaveLength(2);
    expect(screen.getByText(RANGES_DIFFER_NOTE)).toBeTruthy();
    expect(screen.queryByText(SOME_SUGGESTED_NOTE)).toBeNull();
    expect(screen.queryByText(/^reference range/)).toBeNull();
  });

  it("captions per-result ranges that all agree, so the whiskers never go unexplained", () => {
    const panels = INR_PANELS.map((panel) => ({
      ...panel, results: panel.results.map((result) => ({ ...result, ref_low: null, ref_high: 1.2 })),
    }));
    ingest(["lab_panels", 1, { rows: panels }]);
    const { container } = showPanel(panels[1].id);
    fireEvent.click(screen.getByRole("button", { name: "Inr" }));
    expect(bandRects(container)).toHaveLength(0);
    expect(whiskers(container)).toHaveLength(2);
    expect(screen.getByText(PER_POINT_RANGES_SPOKEN)).toBeTruthy();
    expect(screen.queryByText(RANGES_DIFFER_NOTE)).toBeNull();
  });

  it("calls a shared suggested range a suggested range, and flags suggested whiskers", () => {
    const suggested = INR_PANELS.map((panel) => ({
      ...panel, results: panel.results.map((result) => ({ ...result, ref_source: "suggested" as const })),
    }));
    ingest(["lab_panels", 1, { rows: suggested }]);
    const view = showPanel(suggested[1].id);
    fireEvent.click(screen.getByRole("button", { name: "Inr" }));
    expect(screen.getByText(/^suggested range 0\.8–1\.2$/)).toBeTruthy();
    view.unmount();

    const mixed = suggested.map((panel, i) => i === 0 ? panel : {
      ...panel, results: panel.results.map((result) => ({ ...result, ref_source: "report" as const })),
    });
    ingest(["lab_panels", 1, { rows: mixed }]);
    const { container } = showPanel(mixed[1].id);
    fireEvent.click(screen.getByRole("button", { name: "Inr" }));
    expect(whiskers(container)).toHaveLength(2);
    expect(screen.getByText(RANGES_DIFFER_NOTE)).toBeTruthy();
    expect(screen.getByText(SOME_SUGGESTED_NOTE)).toBeTruthy();
  });

  it.each([false, true])("breaks same-date custom-unit ties by panel ID (reversed: %s)", (reversed) => {
    const rows = [
      { ...HBA1C, id: "f0000000-0000-4000-8000-000000000001", collected_on: "2026-01-08",
        results: [{ ...HBA1C.results[0], id: "tie-mg", analyte: "custom", value: 1,
          unit: "mg/L", ref_low: 0.5, ref_high: 1.5 }] },
      { ...HBA1C, id: "90000000-0000-4000-8000-000000000002", collected_on: "2026-01-08",
        results: [{ ...HBA1C.results[0], id: "tie-ug", analyte: "custom", value: 2,
          unit: "ug/L", ref_low: 100, ref_high: 200 }] },
      { ...HBA1C, id: "80000000-0000-4000-8000-000000000003", collected_on: "2026-01-07",
        results: [{ ...HBA1C.results[0], id: "tie-older", analyte: "custom", value: 0.8,
          unit: "mg/L", ref_low: null, ref_high: null }] },
    ];
    ingest(["lab_panels", 1, { rows: reversed ? [...rows].reverse() : rows }]);
    // The excluded result must remain visible in the original panel table.
    showPanel(rows[1].id);
    expect(screen.getByText("2 ug/L")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Custom" }));
    const label = screen.getByRole("img", { name: /Custom over time/ }).getAttribute("aria-label");
    expect(label).toContain("2 points");
    expect(label).toContain("Values 0.8 mg/L to 1 mg/L.");
    expect(screen.getByText("Custom (mg/L)")).toBeTruthy();
    // The older result has no range, so the 0.5–1.5 mg/L range is drawn at its own result only —
    // and the left-out µg/L result's 100–200 never is.
    expect(screen.queryByText(/reference range 0.5–1.5/)).toBeNull();
    expect(whiskers(document.body)).toHaveLength(1);
    expect(screen.getByText(RANGES_DIFFER_NOTE)).toBeTruthy();
    expect(screen.getByText("1 result in another unit is not shown.")).toBeTruthy();
  });

  it.each(["UTC", "America/New_York", "Pacific/Auckland"])("keeps a medication that starts or stops on an edge day in %s", (zone) => {
    setUserTimeZone(zone);
    try {
      ingest(["lab_panels", 1, { rows: INR_PANELS }]);
      const base = { ...FIXTURES.supplements[0], active: true };
      ingest(["supplements", 1, { rows: [
        { ...base, id: "edge-start", name: "Starts last day", started_on: "2026-01-02", ended_on: null, spans: undefined },
        { ...base, id: "edge-stop", name: "Stops first day", started_on: "2025-12-01", ended_on: "2026-01-01", spans: undefined },
      ] }]);
      showPanel("inr-panel-1");
      fireEvent.click(screen.getByRole("button", { name: "Inr" }));
      const chart = document.body.textContent + [...document.querySelectorAll("[aria-label]")].map((e) => e.getAttribute("aria-label")).join(" ");
      expect(chart).toContain("Starts last day");
      expect(chart).toContain("Stops first day");
    } finally { setUserTimeZone(undefined); }
  });

  it.each(["mg/L", null])("uses the newest custom unit %s and excludes incompatible older units", (unit) => {
    ingest(["lab_panels", 1, { rows: ["other", unit, unit].map((u, i) => ({
      ...HBA1C, id: `custom-${i}`, collected_on: `2026-01-0${7 + i}`,
      results: [{ ...HBA1C.results[0], analyte: "custom", id: `custom-result-${i}`,
        value: 0.004 + i * 0.001, unit: u, ref_low: null, ref_high: null }],
    })) }]);
    showPanel("custom-2");
    fireEvent.click(screen.getByRole("button", { name: "Custom" }));
    const label = screen.getByRole("img", { name: /^(Creatinine|Custom) over time/ }).getAttribute("aria-label");
    expect(label).toContain("2 points");
    expect(label).toContain("0.005");
    expect(screen.getByText(/1 result in another unit is not shown/)).toBeTruthy();
  });
});
