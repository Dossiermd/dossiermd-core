import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ReportView } from "@/components/ReportView";
import { ReportPrintPage } from "@/pages/ReportPrintPage";
import { api } from "@/lib/api";
import type { Report } from "@/lib/types";

vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "family-1", role: "owner" } }),
}));

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function baseReport(overrides: Partial<Report> = {}): Report {
  return {
    member_name: "Maya Rivera",
    generated_at: "2026-10-20T12:00:00Z",
    expires_at: "2026-11-03T12:00:00Z",
    sections: ["labs", "measurements"],
    window_days: 90,
    profile: null,
    records: [],
    measurements: [],
    labs: [
      {
        panel_type: "lipids",
        panel_name: "Lipid panel",
        collected_on: "2026-10-15",
        fasting: true,
        results: [
          {
            analyte: "LDL cholesterol",
            value: 3.8,
            value_text: null,
            unit: "mmol/L",
            ref_low: 0,
            ref_high: 3.0,
            ref_source: null,
            flag: "high",
          },
        ],
      },
    ],
    immunizations: [],
    hereditary: [],
    supplements: [],
    treatments: [],
    lifestyle: null,
    nutrition: [],
    exercise: [],
    sleep: null,
    assessments: [],
    documents: [],
    cycle: null,
    triggers: [],
    nutrition_note: "",
    measurement_summaries: [],
    hub: null,
    ...overrides,
  };
}

describe("Track 4: Doctor report print CSS and ReportView UX", () => {
  it("keeps @media print free of blanket section/rounded-lg break-inside: avoid and enforces exact print color + heading break-after", () => {
    const css = readFileSync(resolve(__dirname, "../index.css"), "utf8");
    const printIdx = css.indexOf("@media print");
    expect(printIdx).toBeGreaterThan(-1);
    const printBlock = css.slice(printIdx, css.indexOf("/* Readable rendering", printIdx));
    expect(printBlock).toContain("color: hsl(var(--foreground));");
    expect(printBlock).toContain("print-color-adjust: exact;");
    expect(printBlock).toContain("break-after: avoid;");
    expect(printBlock).not.toMatch(/section,\s*\.rounded-md,\s*\.rounded-lg/);
  });

  it("wraps ReportView lab tables in horizontal overflow containers and allows multi-row panel pagination in print", () => {
    const { container } = render(
      <ReportView report={baseReport()} metaLine="Generated 20 Oct 2026 · DossierMD" forPrint showPrint={false} />,
    );
    const table = container.querySelector("table");
    expect(table).toBeTruthy();
    expect(table?.parentElement?.className).toContain("overflow-x-auto");
    expect(table?.parentElement?.className).toContain("print:overflow-visible");
    const panelCard = table?.parentElement?.parentElement;
    expect(panelCard?.className).toContain("print:break-inside-auto");
  });

  it("styles measurement count and unconvertible exclusion notices in ReportView", () => {
    render(
      <ReportView
        report={baseReport({
          measurement_counts: { included: 4, excluded: 1, total: 5 },
          measurement_excluded_unconvertible: 1,
        })}
        metaLine="Generated 20 Oct 2026"
        forPrint
        showPrint={false}
      />,
    );
    const counts = screen.getByText("4 included of 5 readings.");
    expect(counts.className).toContain("text-xs");
    const excluded = screen.getByText(/1 excluded from calculations — Unit needs review\./);
    expect(excluded.className).toContain("text-xs");
  });

  it("exposes role=alert and a Try again button when ReadPrint fails to load a report", async () => {
    const spy = vi.spyOn(api, "getMemberReport").mockRejectedValue(new Error("network"));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={["/reports/print?member=mem-1&sections=records"]}>
          <ReportPrintPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Couldn't assemble this report.");
    const retry = screen.getByRole("button", { name: "Try again" });
    fireEvent.click(retry);
    await waitFor(() => expect(spy).toHaveBeenCalledTimes(2));
  });
});
