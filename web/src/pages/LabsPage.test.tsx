import { sessionEpoch } from "@/lib/api";
import { FeatureFlagProvider } from "@/lib/featureFlags";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { demoLabPanels, demoMe, demoMembers, demoUnit } from "../../.storybook/withApp";
import type { LabPanel } from "@/lib/types";
import { LAB_DISCLAIMER, RANGE_CAVEAT } from "@/lib/labs";
import { ActiveMemberProvider } from "@/providers/ActiveMemberProvider";
import { AuthContext } from "@/providers/AuthProvider";
import { UnitContext } from "@/providers/UnitProvider";
import { LabsPage } from "./LabsPage";
import { completeHistoryOf } from "@/lib/historyPage";

// Regression: Home's "Open panel" links to `/labs?member=<id>&panel=<id>`, but the page ignored
// `panel` and opened at the top of every panel the person has. The named panel is the one the
// reader came for: scrolled to and marked.

const older: LabPanel = {
  ...demoLabPanels[0],
  id: "panel_old",
  panel_name: "Full blood count",
  panel_type: "cbc",
  collected_on: "2026-01-05",
};

function renderLabs(route: string, panels: LabPanel[] = [...demoLabPanels, older]) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } },
  });
  qc.setQueryData(["members", "fam_demo"], demoMembers);
  qc.setQueryData(["feature-flags", demoMe.id, sessionEpoch(), demoUnit.id], { labs: true });
  qc.setQueryData(["lab-panels", "fam_demo", "mem_self"], completeHistoryOf(panels));
  // Every read not seeded stays pending — nothing here may reach the network.
  vi.spyOn(globalThis, "fetch").mockImplementation(() => new Promise<Response>(() => {}));
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[route]}>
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
          <UnitContext.Provider value={{ units: [demoUnit], activeUnit: demoUnit, setActiveUnitId: () => {} }}><FeatureFlagProvider>
            <ActiveMemberProvider>
              <LabsPage />
            </ActiveMemberProvider>
          </FeatureFlagProvider></UnitContext.Provider>
        </AuthContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("LabsPage deep link to one panel", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("scrolls to and marks the panel the link names", async () => {
    const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
    renderLabs("/labs?member=mem_self&panel=panel_old");
    await screen.findByRole("region", { name: /^Results for Full blood count/ });
    const linked = document.querySelector('[aria-current="true"]');
    expect(linked?.textContent).toContain("Full blood count");
    expect(linked?.textContent).not.toContain("Lipid panel");
    expect(scroll.mock.contexts).toContain(linked);
  });

  it("formats the full-precision previous result with the lab display helper", async () => {
    const result = { ...demoLabPanels[0].results[0], analyte: "hba1c", unit: "%",
      flag: "high" as const, ref_low: 4.05, ref_high: 6.45 };
    renderLabs("/labs?member=mem_self", [
      { ...older, collected_on: "2026-10-16", results: [{ ...result, value: 8.1 }] },
      { ...older, id: "previous", results: [{ ...result, value: 62 / 10.929 + 2.15 }] },
    ]);
    expect(await screen.findByText(/ · was 7\.8 %/)).toBeTruthy();
  });

  // The chart sits below every panel, so without the scroll a click on the strip seems to do nothing.
  it("brings the trend chart on screen when an out-of-range result is chosen", async () => {
    const result = { ...demoLabPanels[0].results[0], analyte: "potassium", value: 6.9, flag: "high" as const };
    renderLabs("/labs?member=mem_self", [{ ...older, results: [result] }]);
    let answerTrend!: (response: Response) => void;
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => new Promise<Response>((resolve) => {
      if (String(input instanceof Request ? input.url : input).includes("/lab-results")) answerTrend = resolve;
    }));
    const strip = await screen.findByRole("button", { name: /Potassium/ });
    const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
    fireEvent.click(strip);
    const target = scroll.mock.contexts[0] as HTMLElement;
    const panel = screen.getByRole("region", { name: /^Results for Full blood count/ });
    expect(panel.compareDocumentPosition(target) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(await screen.findByText("In chart")).toBeTruthy();
    // The waiting line is far shorter than the chart, so the page scrolls once more when it is drawn.
    const waiting = scroll.mock.calls.length;
    await act(async () => { answerTrend(Response.json([])); });
    await waitFor(() => expect(scroll.mock.calls.length).toBe(waiting + 1));
  });

  it("marks nothing without a panel in the link", async () => {
    renderLabs("/labs?member=mem_self");
    await screen.findByRole("region", { name: /^Results for Full blood count/ });
    expect(document.querySelector('[aria-current="true"]')).toBeNull();
  });
});

// Our suggestion is labelled wherever a result's range is shown, and a
// movement is only judged when both results share one range.
describe("LabsPage reference range sources", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  const potassium = (over: Partial<LabPanel["results"][number]>) => ({
    ...demoLabPanels[0].results[0], analyte: "potassium", unit: "mmol/L", value: 6.9,
    ref_low: 3.5, ref_high: 5.1, flag: "high" as const, ...over,
  });

  it("labels a suggested range and leaves the report's unlabelled", async () => {
    renderLabs("/labs?member=mem_self", [
      { ...older, collected_on: "2026-10-16", results: [
        potassium({ id: "k", ref_source: "suggested" }),
        potassium({ id: "na", analyte: "sodium", value: 150, ref_low: 135, ref_high: 145, ref_source: "report" }),
      ] },
    ]);
    await screen.findByRole("region", { name: /^Results for Full blood count/ });
    expect(screen.getAllByText("3.5–5.1 (suggested)").length).toBeGreaterThan(0);
    expect(screen.getByText(/Reference 3\.5–5\.1 \(suggested\) · /)).toBeTruthy();
    expect(screen.getAllByText("135–145").length).toBeGreaterThan(0);
    expect(screen.queryByText(/135–145 \(suggested\)/)).toBeNull();
  });

  it("states a movement only when both results share one range", async () => {
    const panels = (previousRange: { ref_low: number; ref_high: number }) => [
      { ...older, collected_on: "2026-10-16", results: [potassium({ id: "now", value: 5.8 })] },
      { ...older, id: "previous", results: [potassium({ id: "before", value: 6.9, ...previousRange })] },
    ];
    renderLabs("/labs?member=mem_self", panels({ ref_low: 3.5, ref_high: 5.1 }));
    expect(await screen.findByText("Improving")).toBeTruthy();
    cleanup();
    renderLabs("/labs?member=mem_self", panels({ ref_low: 3.6, ref_high: 5.2 }));
    await screen.findByText(/Reference 3\.5–5\.1 · /);
    expect(screen.queryByText("Improving")).toBeNull();
    expect(screen.queryByText("Worsening")).toBeNull();
    expect(screen.queryByText("Unchanged")).toBeNull();
  });

  it("says a critical flag comes from the report itself, and closes on the lab disclaimer", async () => {
    renderLabs("/labs?member=mem_self", [
      { ...older, results: [potassium({ id: "k", flag: "critical_high", report_flag: "critical_high", ref_source: "report" })] },
    ]);
    expect(await screen.findByText(
      `A critical flag means the report itself marked the result critical. ${RANGE_CAVEAT} Your clinician's reading takes precedence.`,
    )).toBeTruthy();
    expect(screen.getByText(LAB_DISCLAIMER)).toBeTruthy();
    expect(screen.queryByText(/general reference range/)).toBeNull();
  });

  it("tells an earlier result under another range apart from no earlier result", async () => {
    renderLabs("/labs?member=mem_self", [
      { ...older, collected_on: "2026-10-16", results: [
        potassium({ id: "k-now", value: 5.8 }),
        potassium({ id: "na-now", analyte: "sodium", value: 150, ref_low: 135, ref_high: 145 }),
      ] },
      { ...older, id: "previous", results: [potassium({ id: "k-before", value: 6.9, ref_low: 3.6, ref_high: 5.2 })] },
    ]);
    expect(await screen.findByText(
      `Compared with each analyte's previous result: 1 with no earlier result to compare and 1 not comparable with the earlier result. ${RANGE_CAVEAT}`,
    )).toBeTruthy();
  });

  // A range's identity is (low, high, suggested). Our suggestion beside the report's
  // printed range, with the same numbers, is still another range: no movement is claimed.
  it("never compares a result judged against our suggestion with one judged against the report's range", async () => {
    renderLabs("/labs?member=mem_self", [
      { ...older, collected_on: "2026-10-16", results: [
        potassium({ id: "k-now", value: 5.8, ref_source: "report" }),
        potassium({ id: "na-now", analyte: "sodium", value: 150, ref_low: 135, ref_high: 145 }),
      ] },
      { ...older, id: "previous", results: [potassium({ id: "k-before", value: 6.9, ref_source: "suggested" })] },
    ]);
    expect(await screen.findByText(
      `Compared with each analyte's previous result: 1 with no earlier result to compare and 1 not comparable with the earlier result. ${RANGE_CAVEAT}`,
    )).toBeTruthy();
    expect(screen.queryByText("Improving")).toBeNull();
    expect(screen.queryByText("Worsening")).toBeNull();
    expect(screen.queryByText("Unchanged")).toBeNull();
  });

  // A value that crossed to the other side of the ONE range both results share, the same distance
  // out (130 low → 150 high under 135–145), has no honest direction: never "Unchanged" beside
  // "High". It is still compared with the earlier result, so it is not "not comparable" either.
  it("says a result crossed to the other side of a shared range, and claims no direction", async () => {
    renderLabs("/labs?member=mem_self", [
      { ...older, collected_on: "2026-10-16", results: [
        potassium({ id: "k-now", value: 5.8 }),
        potassium({ id: "na-now", analyte: "sodium", value: 150, ref_low: 135, ref_high: 145 }),
      ] },
      { ...older, id: "previous", results: [
        potassium({ id: "na-before", analyte: "sodium", value: 130, ref_low: 135, ref_high: 145, flag: "low" }),
      ] },
    ]);
    expect(await screen.findByText(
      `Compared with each analyte's previous result: 1 now on the other side of its range and 1 with no earlier result to compare. ${RANGE_CAVEAT}`,
    )).toBeTruthy();
    expect(screen.queryByText("Unchanged")).toBeNull();
    expect(screen.queryByText("Improving")).toBeNull();
    expect(screen.queryByText("Worsening")).toBeNull();
    expect(screen.queryByText(/not comparable/)).toBeNull();
  });

  // Alone, the crossing says nothing about movement: no "unchanged since" clause.
  it("claims no movement for a lone result that crossed its range", async () => {
    renderLabs("/labs?member=mem_self", [
      { ...older, collected_on: "2026-10-16", results: [
        potassium({ id: "na-now", analyte: "sodium", value: 150, ref_low: 135, ref_high: 145 }),
      ] },
      { ...older, id: "previous", results: [
        potassium({ id: "na-before", analyte: "sodium", value: 130, ref_low: 135, ref_high: 145, flag: "low" }),
      ] },
    ]);
    expect(await screen.findByText("Sodium is high.")).toBeTruthy();
    expect(screen.queryByText(/Everything in range/)).toBeNull();
    expect(screen.queryByText(/unchanged since/)).toBeNull();
    expect(screen.queryByText("Unchanged")).toBeNull();
  });

  // "Everything in range except" needs something else in range to be true.
  it("keeps the exception wording only when another result is in range", async () => {
    renderLabs("/labs?member=mem_self", [
      { ...older, collected_on: "2026-10-16", results: [
        potassium({ id: "na-now", analyte: "sodium", value: 150, ref_low: 135, ref_high: 145 }),
        potassium({ id: "k-now", value: 4.2, flag: "normal" }),
      ] },
    ]);
    expect(await screen.findByText("Everything in range except Sodium — high.")).toBeTruthy();
  });

  it("explains where flags come from when nothing can be compared yet", async () => {
    renderLabs("/labs?member=mem_self", [
      { ...older, results: [potassium({ id: "k", ref_low: null, ref_high: null, flag: "indeterminate" })] },
    ]);
    expect(await screen.findByText(
      "Reference ranges come from the lab report, or from a suggested range you accept, when you record a panel. Flags appear here once a result has one.",
    )).toBeTruthy();
  });
});
