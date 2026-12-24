import { metricDefinition, metricValueOrNull } from "@/lib/units";
/**
 * The canonical recent-reading row: the Measurements page and the person-page card
 * render the SAME row — formatted reading, humanised source, date AND time, a blood-pressure-aware
 * in-range dot and optional, write-gated edit/delete — plus the same "View all" link.
 */
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { demoMe, demoUnit } from "../../.storybook/withApp";
import type { Measurement, SeriesSummary, Unit } from "@/lib/types";
import { readingStatus, summaryForScope, SUMMARY_UNAVAILABLE, type SummaryState } from "@/lib/measurementSummary";
import { resolvedBand, scopeFor, summaryCase } from "@/test/measurementSummaryFixtures";
import { formatDateTime } from "@/lib/utils";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { RecentReadingRow, ViewAllReadingsLink } from "./RecentReadingRow";

vi.mock("@/components/ReadingDocument", () => ({
  ReadingDocument: ({ documentId }: { documentId: string }) => <span>document {documentId}</span>,
}));

const AT = "2026-08-25T07:42:00.000Z";

// The dot is the reading's own canonical values against the DELIVERED server policy.
const policyFor = (s: SeriesSummary): SummaryState => summaryForScope(s, scopeFor(s));
const NO_POLICY: SummaryState = { status: "unavailable", message: SUMMARY_UNAVAILABLE };
const glucoseSummary = summaryCase("complete");
const bpSummary = summaryCase("bp_components");
const weightSummary = {
  ...glucoseSummary, metric_type: "weight", unit: "kg", profile: [],
  resolved_range: resolvedBand("kg", { low: 50, high: 100 }, "Personal target"),
} as SeriesSummary;
// Inside each case's own response window.
const GLUCOSE_AT = "2026-10-16T12:00:00.000Z";
const BP_AT = "2026-10-10T12:00:00.000Z";

function reading(over: Partial<Measurement> = {}): Measurement {
  return {
    id: "r1",
    member_id: "mem_self",
    metric_type: "weight",
    custom_metric: null,
    measured_at: AT,
    value: 80,
    value2: null,
    unit: "kg",
    notes: null,
    source: "manual",
    canonical_value: metricValueOrNull(over.metric_type ?? "weight", over.value ?? 80, over.unit ?? "kg", metricDefinition(over.metric_type ?? "weight")?.canonical_unit),
    canonical_value2: over.value2 ?? null,
    canonical_unit: metricDefinition(over.metric_type ?? "weight")?.canonical_unit ?? null,
    canonical_status: (over.metric_type === "other" ? "custom" : "ready"), canonical_version:1,
    ...over,
  };
}

function wrap(node: ReactNode, unit: Unit = demoUnit) {
  return render(
    <MemoryRouter>
      <AuthContext.Provider
        value={{
          user: demoMe,
          loading: false,
          sessionUnverified: false,
          login: async () => null,
          completeTwofa: async () => {},
          loginWithPasskey: async () => {},
          logout: () => {},
          refreshUser: async () => {},
        }}
      >
        <UnitContext.Provider value={{ units: [unit], activeUnit: unit, setActiveUnitId: () => {} }}>
          {node}
        </UnitContext.Provider>
      </AuthContext.Provider>
    </MemoryRouter>,
  );
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("RecentReadingRow", () => {
  it("renders an original with no source without inventing provenance or an empty badge", () => {
    const payload = JSON.parse(JSON.stringify(reading()));
    delete payload.source;
    payload.source_app = "Companion";
    const { container } = wrap(<RecentReadingRow reading={payload} policy={NO_POLICY} />);
    expect(screen.getByText("80 kg")).toBeTruthy();
    expect(screen.getByText(formatDateTime(AT))).toBeTruthy();
    expect(screen.queryByText(/Manual|undefined|Companion/)).toBeNull();
    expect(container.querySelector("span.border.rounded-full")).toBeNull();
  });

  it("shows the formatted reading, the humanised source, the date AND time, and the note", () => {
    wrap(<RecentReadingRow reading={reading({ notes: "after run" })} policy={NO_POLICY} />);
    expect(screen.getByText("80 kg")).toBeTruthy();
    // "Manual", never the raw enum "manual".
    expect(screen.getByText("Manual")).toBeTruthy();
    expect(screen.getByText(`${formatDateTime(AT)} · after run`)).toBeTruthy();
  });

  it("says which document a reading came from, and only for one that has a document", () => {
    const { unmount } = wrap(<RecentReadingRow reading={reading({ document_id: null })} policy={NO_POLICY} />);
    expect(screen.queryByText("document doc-1")).toBeNull();
    unmount();
    wrap(<RecentReadingRow reading={reading({ source: "lab_import", document_id: "doc-1" })} policy={NO_POLICY} />);
    expect(screen.getByText("document doc-1")).toBeTruthy();
  });

  const bpReading = (value: number, value2: number) =>
    reading({ member_id: bpSummary.member_id!, measured_at: BP_AT, metric_type: "blood_pressure", value, value2, unit: "mmHg" });

  it("judges a blood pressure on both values — 118/95 is out of range", () => {
    wrap(<RecentReadingRow reading={bpReading(118, 95)} policy={policyFor(bpSummary)} />);
    expect(screen.queryByTitle("Within your range")).toBeNull();
    expect(screen.getByTitle("Above your range")).toBeTruthy();
  });

  it("control: 118/76 is in range", () => {
    wrap(<RecentReadingRow reading={bpReading(118, 76)} policy={policyFor(bpSummary)} />);
    expect(screen.getByTitle("Within your range")).toBeTruthy();
  });

  it("judges a single-value metric on its delivered band, and shows no dot without a policy", () => {
    const weight = (value: number) => reading({ member_id: weightSummary.member_id!, measured_at: GLUCOSE_AT, value });
    expect(readingStatus(weight(130), policyFor(weightSummary))).toBe("high");
    wrap(<RecentReadingRow reading={weight(130)} policy={policyFor(weightSummary)} />);
    expect(screen.getByTitle("Above your range")).toBeTruthy();
    cleanup();
    // No delivered policy: no dot, never a local default band.
    wrap(<RecentReadingRow reading={weight(130)} policy={NO_POLICY} />);
    expect(screen.queryByTitle("Above your range")).toBeNull();
    expect(screen.queryByTitle("Within your range")).toBeNull();
  });

  // Review FW-ROW-BAND-UNIT: one band in the series' first unit judged every row, so a mg/dL row
  // sat against a mmol/L band. Each row is judged in its own unit, as the data table does.
  it("judges each reading in its own unit — 5.5 mmol/L and 100 mg/dL are both in range", () => {
    const glucose = (id: string, value: number, unit: string) =>
      reading({ id, member_id: glucoseSummary.member_id!, measured_at: GLUCOSE_AT, metric_type: "blood_glucose", value, unit });
    const policy = policyFor(glucoseSummary);
    wrap(
      <>
        <RecentReadingRow reading={glucose("g1", 5.5, "mmol/L")} policy={policy} />
        <RecentReadingRow reading={glucose("g2", 100, "mg/dL")} policy={policy} />
      </>,
    );
    expect(screen.getAllByTitle("Within your range")).toHaveLength(2);
    expect(screen.queryByTitle("Above your range")).toBeNull();
  });

  it("offers only the actions it is given, and disables delete while that reading is being deleted", () => {
    const onDelete = vi.fn();
    wrap(<RecentReadingRow reading={reading()} policy={NO_POLICY} onDelete={onDelete} />);
    expect(screen.queryByRole("button", { name: "Edit measurement" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Delete measurement" }));
    expect(onDelete).toHaveBeenCalledTimes(1);
    cleanup();
    const onEdit = vi.fn();
    wrap(<RecentReadingRow reading={reading()} policy={NO_POLICY} onEdit={onEdit} onDelete={onDelete} deleting />);
    fireEvent.click(screen.getByRole("button", { name: "Edit measurement" }));
    expect(onEdit).toHaveBeenCalledTimes(1);
    const del = screen.getByRole("button", { name: "Delete measurement" }) as HTMLButtonElement;
    expect(del.disabled).toBe(true);
  });

  it("shows a viewer no write actions", () => {
    wrap(
      <RecentReadingRow reading={reading()} policy={NO_POLICY} onEdit={() => {}} onDelete={() => {}} />,
      { ...demoUnit, role: "viewer" },
    );
    expect(screen.queryByRole("button", { name: "Edit measurement" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete measurement" })).toBeNull();
  });
});

describe("ViewAllReadingsLink", () => {
  it("states a total only when it is exact, and opens the data table on this series", () => {
    wrap(<ViewAllReadingsLink memberId="mem_self" seriesKey="other:mood" total={14} />);
    const exact = screen.getByRole("link", { name: "View all 14 readings in the data table →" });
    expect(exact.getAttribute("href")).toBe("/measurements/table?member=mem_self&metric=other%3Amood");
    cleanup();
    wrap(<ViewAllReadingsLink memberId="mem_self" seriesKey="weight" total={null} />);
    const open = screen.getByRole("link", { name: "View all readings in the data table →" });
    expect(open.getAttribute("href")).toBe("/measurements/table?member=mem_self&metric=weight");
  });
});

it("measurement_status_and_value_sort_use_checked_values", () => {
  wrap(<RecentReadingRow reading={reading({ value: 999, canonical_status: "unconvertible", canonical_version: 1,
    member_id: weightSummary.member_id!, measured_at: GLUCOSE_AT })} policy={policyFor(weightSummary)} />);
  expect(screen.getByText("999 kg")).toBeTruthy();
  expect(screen.getByText("Unit needs review — excluded from calculations")).toBeTruthy();
  expect(screen.queryByTitle("Within your range")).toBeNull();
});
