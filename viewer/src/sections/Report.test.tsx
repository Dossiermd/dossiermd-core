/**
 * The report, end to end: archive rows → `buildReport` → web's own `ReportView`.
 *
 * A smoke test on purpose. `buildReport` has its own unit tests (`~/data/report`) and
 * `ReportView` is web's; what nothing else covers is that the two MEET — that the shape one
 * produces is the shape the other renders, with real archive rows in between.
 */
import { setUserTimeZone } from "@/lib/utils";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ingest } from "~/data/loader";
import { FIXTURES, MAYA } from "~/test/fixtures";
import { DATASET_KEYS, type DatasetKey } from "~/data/contract";
import type { LoadedRows } from "~/data/datasets";
import { buildReport, VIEWER_REPORT_SECTIONS } from "~/data/report";
import { deliverFixtureArchive, fixtureBoot, resetArchive } from "~/test/archive";
import { renderSection } from "~/test/render";
import { datasetsForSections, Report, REPORT_DATASETS, REPORT_SECTION_DATASETS } from "./Report";
import { ReportView } from "@/components/ReportView";

beforeEach(() => {
  resetArchive();
  setUserTimeZone("Asia/Kathmandu");
  localStorage.clear();
  deliverFixtureArchive();
});
afterEach(() => {
  vi.restoreAllMocks();
  setUserTimeZone(undefined);
  cleanup();
  resetArchive();
});

/** Open the page. Building is an explicit act, so most cases ask for it straight away. */
function show({ build = true } = {}) {
  const result = renderSection(<Report />, { route: "/report" });
  if (build) fireEvent.click(screen.getByRole("button", { name: "Build report" }));
  return result;
}

/** Build a report over a recording stand-in for the rows, and report which datasets it
 *  actually touched. A Proxy is the only way to ask that question without trusting a comment:
 *  the answer comes from `buildReport` itself, not from reading it. */
function datasetsReadBy(sections: readonly string[]): DatasetKey[] {
  const touched = new Set<DatasetKey>();
  const empty = Object.fromEntries(DATASET_KEYS.map((key) => [key, []]));
  const spy = new Proxy(empty, {
    get(target, prop: string) {
      if ((DATASET_KEYS as readonly string[]).includes(prop)) touched.add(prop as DatasetKey);
      return target[prop as keyof typeof target];
    },
  }) as LoadedRows;
  buildReport(spy, { sections: [...sections], memberIds: [] });
  return [...touched];
}

const sorted = (keys: readonly string[]) => [...keys].sort();

describe("what a report declares it reads", () => {
  it("declares exactly the datasets buildReport touches", () => {
    // Both directions: a dataset read but not declared would never be loaded (an empty
    // section in a printed report); one declared but never read would be loaded for nothing.
    expect(sorted(REPORT_DATASETS)).toEqual(sorted(datasetsReadBy(VIEWER_REPORT_SECTIONS)));
  });

  it("declares the right datasets per SECTION, so an unticked section costs nothing", () => {
    for (const section of VIEWER_REPORT_SECTIONS) {
      expect({ section, keys: sorted(datasetsForSections([section])) }).toEqual({
        section,
        keys: sorted(datasetsReadBy([section])),
      });
    }
  });

  it("covers every report section, including the two an archive can't fill", () => {
    // A missing key would silently contribute no datasets rather than failing loudly.
    for (const section of VIEWER_REPORT_SECTIONS) {
      expect(REPORT_SECTION_DATASETS[section]).toBeDefined();
    }
    expect(REPORT_SECTION_DATASETS.hereditary).toEqual([]);
    expect(REPORT_SECTION_DATASETS.triggers).toEqual([]);
  });
});

const HOLD =
  "A complete preview is not available here yet. Edit the sections to print a report without documents.";
const printButton = () => screen.getByRole("button", { name: "Print / Save PDF" }) as HTMLButtonElement;
/** Untick every checked section except the named one, then build. */
function buildOnly(label: string) {
  const sections = screen.getByRole("group", { name: "Sections" });
  const keep = within(sections).getByRole("checkbox", { name: label });
  for (const checkbox of within(sections).getAllByRole("checkbox") as HTMLInputElement[]) {
    if (checkbox.checked && checkbox !== keep) fireEvent.click(checkbox);
  }
  fireEvent.click(screen.getByRole("button", { name: "Build report" }));
}

describe("printing the offline report", () => {
  it("holds viewer printing while selected document metadata is invisible", () => {
    const print = vi.spyOn(window, "print").mockImplementation(() => {});
    show();
    const documents = screen.getByRole("checkbox", { name: "Documents" }) as HTMLInputElement;
    expect(documents.checked).toBe(true);
    // The report also carries analytics panels with their own role=status, so find the hold
    // by its copy and check it IS the announced status.
    const status = screen.getByText(HOLD);
    expect(status.getAttribute("role")).toBe("status");
    expect(status.getAttribute("aria-live")).toBe("polite");
    // The ONE print action: ReportView's built-in button is suppressed.
    expect(screen.getAllByRole("button", { name: /Print/ })).toHaveLength(1);
    const button = printButton();
    expect(button.disabled).toBe(true);
    fireEvent.click(button);
    expect(print).not.toHaveBeenCalled();
    // Documents stays selected and its rows intact — never silently deselected.
    expect((screen.getByRole("checkbox", { name: "Documents" }) as HTMLInputElement).checked).toBe(true);
    const report = buildReport(FIXTURES, { memberIds: [MAYA], sections: ["documents"] });
    expect(report.sections).toEqual(["documents"]);
    expect(report.documents.map((row) => row.filename)).toEqual([
      "referral-2026-07.pdf", "lipid-panel-2026-05.pdf", "knee-mri-0001.dcm",
    ]);
  });

  it("prints one complete records-only report after explicit review", () => {
    const print = vi.spyOn(window, "print").mockImplementation(() => {});
    show({ build: false });
    buildOnly("Conditions & records");
    expect(screen.getByRole("heading", { name: "Active conditions" })).toBeTruthy();
    expect(screen.queryByText(/A complete preview is not available here yet/)).toBeNull();
    expect(print).not.toHaveBeenCalled();
    const button = printButton();
    expect(button.disabled).toBe(false);
    fireEvent.click(button);
    expect(print).toHaveBeenCalledTimes(1);
  });

  it("prints a report whose selected documents section is empty", () => {
    resetArchive();
    deliverFixtureArchive({}, ["documents"]);
    const print = vi.spyOn(window, "print").mockImplementation(() => {});
    show();
    expect((screen.getByRole("checkbox", { name: "Documents" }) as HTMLInputElement).checked).toBe(true);
    expect(screen.getByRole("heading", { name: "Active conditions" })).toBeTruthy();
    expect(screen.queryByText(HOLD)).toBeNull();
    expect(printButton().disabled).toBe(false);
    fireEvent.click(printButton());
    expect(print).toHaveBeenCalledTimes(1);
  });

  it("refuses to print while a selected dataset is loading or failed to read", () => {
    resetArchive();
    ingest(["boot", 0, fixtureBoot()]);
    for (const [key, rows] of Object.entries(FIXTURES)) if (key !== "records" && rows.length) ingest([key, 0, { rows }]);
    const print = vi.spyOn(window, "print").mockImplementation(() => {});
    show({ build: false });
    buildOnly("Conditions & records");
    expect(screen.getByText("Assembling the report…")).toBeTruthy();
    expect(printButton().disabled).toBe(true);
    fireEvent.click(printButton());
    act(() => {
      document.head.querySelector("script[src$='records-000.js']")!.dispatchEvent(new Event("error"));
    });
    expect(screen.getByText(/couldn.t be\s+read \(records\)/)).toBeTruthy();
    expect(printButton().disabled).toBe(true);
    fireEvent.click(printButton());
    expect(print).not.toHaveBeenCalled();
  });

  it("holds Print after an edit until the report is explicitly rebuilt", () => {
    const print = vi.spyOn(window, "print").mockImplementation(() => {});
    show({ build: false });
    buildOnly("Conditions & records");
    expect(printButton().disabled).toBe(false);
    // A section edit discards the built report and its Print.
    fireEvent.click(screen.getByRole("checkbox", { name: "Lab / test results" }));
    expect(screen.queryByRole("button", { name: "Print / Save PDF" })).toBeNull();
    expect(screen.getByText("Nothing has been read yet")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Build report" }));
    expect(screen.getByRole("heading", { name: "Lab / test results" })).toBeTruthy();
    expect(printButton().disabled).toBe(false);
    // So does a person edit.
    fireEvent.click(screen.getByRole("checkbox", { name: "Theo Rivera" }));
    expect(screen.queryByRole("button", { name: "Print / Save PDF" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Build report" }));
    expect(printButton().disabled).toBe(false);
    expect(print).not.toHaveBeenCalled();
  });

  it("never prints on its own, on mount or after building", () => {
    const print = vi.spyOn(window, "print").mockImplementation(() => {});
    show({ build: false });
    expect(screen.queryByRole("button", { name: "Print / Save PDF" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Build report" }));
    expect(print).not.toHaveBeenCalled();
  });
});

describe("the offline report", () => {
  it("waits for the shard containing the newest excluded observation before reporting counts", () => {
    resetArchive();
    const boot = fixtureBoot();
    boot.datasets = boot.datasets.map(d => d.key === "measurements" ? { ...d, rows: 2, files: ["measurements-000.js","measurements-001.js"] } : d);
    ingest(["boot",0,boot]);
    for (const [key, rows] of Object.entries(FIXTURES)) if (key !== "measurements" && rows.length) ingest([key,0,{rows}]);
    const m = FIXTURES.measurements[0];
    ingest(["measurements",0,{ rows: [m] }]);
    show();
    expect(screen.getByText("Assembling the report…")).toBeTruthy();
    expect(screen.queryByText(/eligible readings/)).toBeNull();
    act(() => ingest(["measurements",1,{ rows: [{ ...m, id: "latest-excluded", value: 999, unit: "cups", measured_at: "2026-07-21T07:00:00Z" }] }]));
    expect(screen.getAllByText(/1 eligible readings · 1 excluded/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/Summary unavailable/).length).toBeGreaterThan(0);
    expect(screen.queryByText("In range")).toBeNull();
  });
  it.each([undefined, null])("shows legacy report minutes without inferring pace (seconds %s)", (duration_seconds) => {
    const report = buildReport(Object.fromEntries(DATASET_KEYS.map((key) => [key, []])) as LoadedRows,
      { sections: ["exercise"], memberIds: [] });
    report.exercise = [{ performed_on: "2026-10-16", activity_type: "running", title: "Old run",
      duration_seconds, duration_minutes: 33, distance_km: 5.2, exercises: [] }];
    render(<ReportView report={report} showPrint={false} metaLine="" />);
    expect(screen.getByText(/33m/)).toBeTruthy();
    expect(screen.queryByText(/\/km/)).toBeNull();
  });

  it("reads nothing until the reader asks for it", () => {
    show({ build: false });
    // The pickers are there immediately…
    expect(screen.getByRole("checkbox", { name: "Lab / test results" })).toBeTruthy();
    // …but no part of the archive has been opened, and the page says so.
    expect(screen.getByText("Nothing has been read yet")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Active conditions" })).toBeNull();
  });

  it("renders the archive's own records, labs and measurements", () => {
    show();
    expect(screen.getByRole("heading", { name: "Active conditions" })).toBeTruthy();
    expect(screen.getByText("Asthma")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Lab / test results" })).toBeTruthy();
    expect(screen.getAllByText(/Lipid panel/)).toHaveLength(2);
    expect(screen.getByRole("heading", { name: /Measurements & vitals/ })).toBeTruthy();
    expect(screen.getAllByText("Weight").length).toBeGreaterThan(0);
  });

  it("is dated from the export, not from today", () => {
    show();
    // The fixture archive was exported on 2026-07-21.
    expect(screen.getByText(/From an archive exported/).textContent).toContain("2026");
  });

  it("drops a section the reader unticks", () => {
    show();
    fireEvent.click(screen.getByRole("checkbox", { name: "Lab / test results" }));
    // An edit discards the built report; it is rebuilt only on request.
    fireEvent.click(screen.getByRole("button", { name: "Build report" }));
    expect(screen.queryByRole("heading", { name: "Lab / test results" })).toBeNull();
    // …and the rest of the report is untouched.
    expect(screen.getByRole("heading", { name: "Active conditions" })).toBeTruthy();
  });

  it("covers the person the shell is showing, and lets the reader add another", () => {
    show();
    // Scope defaults to the archive's own person, so the second person starts unticked.
    const theo = screen.getByRole("checkbox", { name: "Theo Rivera" }) as HTMLInputElement;
    expect(theo.checked).toBe(false);
    fireEvent.click(theo);
    fireEvent.click(screen.getByRole("button", { name: "Build report" }));
    expect(screen.getAllByText(/Maya Rivera, Theo Rivera/).length).toBeGreaterThan(0);
  });

  it("opens with the safe sections ticked and every sensitive one unticked", () => {
    show({ build: false });
    const box = (name: string) => (screen.getByRole("checkbox", { name }) as HTMLInputElement).checked;
    expect(box("Conditions & records")).toBe(true);
    expect(box("Documents")).toBe(true);
    expect(box("Treatment cycles")).toBe(true);
    expect(box("Food diary")).toBe(false);
    expect(box("Assessment scores")).toBe(false);
    expect(box("Menstrual cycle")).toBe(false);
  });

  it("says nothing rather than guessing at the sections a server computes", () => {
    show();
    expect(screen.queryByRole("heading", { name: "Hereditary risk" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Trigger patterns" })).toBeNull();
  });
});


it("names the archive's all-history measurement window through the canonical report renderer", () => {
  show();
  // The archive's own account zone governs its dates (account format context): the fixture's Zurich.
  expect(screen.getByText(/All history.*Europe\/Zurich/)).toBeTruthy();
});

it("archive rows reach the shared printable report with honest legacy and fallback labels", () => {
  ingest(["sleep_entries", 0, { rows: [{ ...FIXTURES.sleep_entries[0], duration_basis: undefined,
    duration_min: 480, sleep_start: "2026-07-01T23:00:00Z", sleep_end: "2026-07-02T07:00:00Z" }] }]);
  show();
  expect(screen.getByText("Time in bed — asleep time not recorded")).toBeTruthy();
  expect(screen.getByText("0 eligible asleep nights · 1 timed nights")).toBeTruthy();
  expect(screen.getByText("Earlier recorded total 8h")).toBeTruthy();
  expect(screen.queryByText("Counselling notes")).toBeNull();
  expect(screen.queryByText("Combined oral contraceptive")).toBeNull();
});

it("a mixed offline report averages reported/device totals separately from time in bed", () => {
  const u = { ...FIXTURES.sleep_entries[0], duration_basis: undefined, duration_min: 480,
    sleep_start: "2026-07-01T23:00:00Z", sleep_end: "2026-07-02T07:00:00Z" };
  ingest(["sleep_entries", 0, { rows: [u,
    { ...u, id: "r", night_of: "2026-07-19", duration_basis: "reported", duration_min: 420 },
    { ...u, id: "d", night_of: "2026-07-20", duration_basis: "device", duration_min: 390 },
  ] }]);
  show();
  expect(screen.getByText("Avg time asleep")).toBeTruthy();
  expect(screen.getByText("6h 45m")).toBeTruthy();
  expect(screen.getByText("2 eligible asleep nights · 3 timed nights")).toBeTruthy();
  expect(screen.getByText("Reported asleep 7h")).toBeTruthy();
  expect(screen.getByText("Recorded asleep 6h 30m")).toBeTruthy();
});

it("keeps an evidence-backed repaired Oura night established in the printable archive report", () => {
  ingest(["sleep_entries", 0, { rows: [{ ...FIXTURES.sleep_entries[0], source: "device", source_app: "Oura",
    duration_basis: "device", duration_min: 180, legacy_duration_min: 180,
    sleep_start: "2026-07-01T23:00:00Z", sleep_end: "2026-07-02T07:00:00Z" }] }]);
  show();
  expect(screen.getByText("Recorded asleep 3h")).toBeTruthy();
  expect(screen.getByText("Earlier recorded total 3h")).toBeTruthy();
  expect(screen.queryByText(/asleep time not established/i)).toBeNull();
});
