import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { MedicalRecord } from "@/lib/types";
import { clearUserFormatPreferences, formatDate, setUserFormatPreferences } from "@/lib/utils";
import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { PersonTimeline } from "./PersonTimeline";

vi.mock("@/components/RecordDetailDialog", () => ({ RecordDetailDialog: () => null }));
vi.mock("@/components/EventDetailDialog", () => ({ EventDetailDialog: () => null }));
vi.mock("@/components/DocumentViewer", () => ({ DocumentViewer: ({ trigger }: { trigger: ReactNode }) => <>{trigger}</> }));
vi.mock("@/components/DicomSeriesViewer", () => ({ DicomSeriesViewer: () => null }));
vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return { ...actual, api: { ...actual.api, listRecords: vi.fn(), listEvents: vi.fn(), listLabPanels: vi.fn(),
    listDocuments: vi.fn(), listCollections: vi.fn(), listEpisodes: vi.fn() } };
});

const row = (id: string, overrides: Partial<MedicalRecord>): MedicalRecord => ({
  id, member_id: "m1", record_type: "condition", date_precision: "day", occurred_on: null, occurred_year: null,
  occurred_on_approximate: false, ended_on: null, title: id, body: null, exclude_from_processing: false,
  is_hereditary: false, inheritance_pattern: null, code_system: null, code: null, code_display: null, details: null,
  ...overrides,
});
const records = [
  row("Asthma", { occurred_on: "2015-06-01" }),
  row("Knee replacement", { record_type: "procedure", date_precision: "year", occurred_year: 2015, details: { outcome: "Successful" } }),
  row("Questions", { record_type: "note", date_precision: "year", occurred_year: 2015, occurred_on_approximate: true }),
  row("Old fracture", { record_type: "incident", date_precision: "year", occurred_year: 1998 }),
  row("Childhood eczema", { date_precision: "unknown" }),
];

function timeline() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(<QueryClientProvider client={client}><ResolvedFlagFixture familyId="f1">
    <MemoryRouter><PersonTimeline familyId="f1" memberId="m1" memberName="Robin" /></MemoryRouter>
  </ResolvedFlagFixture></QueryClientProvider>);
}

beforeEach(() => {
  vi.mocked(api.listRecords).mockResolvedValue(records);
  for (const read of [api.listEvents, api.listLabPanels, api.listDocuments, api.listCollections, api.listEpisodes]) {
    vi.mocked(read).mockResolvedValue([] as never);
  }
});
afterEach(() => { cleanup(); clearUserFormatPreferences(); });

it("lists a year-only record inside its year, apart from the dated entries, without a day", async () => {
  timeline();
  const year = await screen.findByRole("region", { name: "Entries from 2015" });
  expect(within(year).getByRole("heading", { name: "2015" })).toBeTruthy();
  const yearOnly = within(year).getByRole("group", { name: "Year only: 2015" });
  // Input order is kept inside the year; no fabricated 1 January sorts them.
  const titles = within(yearOnly).getAllByRole("button").map((b) => b.textContent ?? "");
  expect(titles[0]).toContain("Knee replacement");
  expect(titles[1]).toContain("Questions");
  expect(yearOnly.textContent).toContain("Around 2015");
  expect(year.textContent).not.toContain(formatDate("2015-01-01", { year: "numeric", month: "short", day: "numeric" }));
  // The dated entry stays on the spine, outside the year-only list.
  expect(within(yearOnly).queryByText("Asthma")).toBeNull();
  expect(within(year).getByText("Asthma")).toBeTruthy();
});

it("sorts year groups by year and keeps undated records under Date unknown", async () => {
  timeline();
  const unknown = await screen.findByRole("region", { name: "Date unknown" });
  expect(within(unknown).getByText("Childhood eczema")).toBeTruthy();
  const headings = screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent);
  expect(headings).toEqual(["2015", "1998", "Date unknown"]);
});

it("names notes and procedures in their own words, never Active or Other", async () => {
  timeline();
  const year = await screen.findByRole("region", { name: "Entries from 2015" });
  const knee = within(year).getByText("Knee replacement").closest("button")!;
  expect(knee.textContent).toContain("Procedure");
  expect(knee.textContent).toContain("Successful");
  const note = within(year).getByText("Questions").closest("button")!;
  expect(note.textContent).toContain("Note");
  for (const el of [knee, note]) {
    expect(el.textContent).not.toMatch(/Active|Other/);
  }
});

it("never moves a stored day when the account zone changes", async () => {
  for (const timezone of ["Europe/London", "Asia/Kathmandu"]) {
    setUserFormatPreferences({ country: "GB", timezone }, { locale: "en-US", timezone: "America/New_York" });
    vi.mocked(api.listRecords).mockResolvedValue([row("Clock change", { occurred_on: "2024-03-31" })]);
    timeline();
    const entry = (await screen.findByText("Clock change")).closest("button")!;
    expect(entry.textContent).toContain(formatDate("2024-03-31", { year: "numeric", month: "short", day: "numeric" }));
    expect(entry.textContent).toContain("31");
    cleanup();
  }
});
