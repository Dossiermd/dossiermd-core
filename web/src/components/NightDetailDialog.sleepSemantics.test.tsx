import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { NightDetailDialog } from "./NightDetailDialog";
import type { SleepEntry } from "@/lib/types";
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ role: "owner", canEdit: true, canManage: true, isOwner: true }) }));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { is_demo: false } }) }));
vi.mock("@/lib/api", () => ({ api: { listMeasurements: vi.fn(async () => []) } }));
const night = (over: Partial<SleepEntry> = {}): SleepEntry => ({ id: "s", member_id: "p", night_of: "2026-07-02", source: "manual",
  sleep_start: "2026-07-01T23:00:00Z", sleep_end: "2026-07-02T07:00:00Z", duration_min: null, duration_basis: "unknown",
  in_bed_min: 480, latency_min: 60, awakenings: 4, quality: 4, journal: "Late coffee", stages: null, ...over } as SleepEntry);
function show(e: SleepEntry) {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
 <MemoryRouter><NightDetailDialog entry={e} familyId="f" onOpenChange={vi.fn()} onEdit={vi.fn()} onDelete={vi.fn()}/></MemoryRouter>
  </QueryClientProvider>);
}
it("keeps the manual interval distinct with observations intact", () => {
  show(night());
  expect(screen.getByText(/^In bed /)).toBeTruthy();
  expect(screen.getByText("Time asleep isn't known from bed and wake times alone.")).toBeTruthy();
  expect(screen.getByText("Sleep efficiency unavailable — awake time wasn't measured.")).toBeTruthy();
  for (const t of ["60 min", "4 times", "Late coffee"])
    expect(screen.getByText(t)).toBeTruthy();
  expect(screen.queryByText("100%")).toBeNull();
});
it.each(["reported", "device"] as const)("labels %s asleep and gates exact efficiency", basis => {
  show(night({ duration_min: 420, duration_basis: basis }));
  expect(screen.getByText(basis === "reported" ? "Reported asleep" : "Recorded asleep")).toBeTruthy();
  if (basis === "reported")
    expect(screen.getByText("Sleep efficiency unavailable — awake time wasn't measured.")).toBeTruthy();
  else
    expect(screen.getByText("87.5%")).toBeTruthy();
});
it("shows an inconsistent imported total unchanged and excludes it", () => {
  show(night({ duration_min: 600, duration_basis: "device" }));
  expect(screen.getByText("10h")).toBeTruthy();
  expect(screen.getByText("Recorded asleep time exceeds time in bed — excluded from calculations.")).toBeTruthy();
  expect(screen.queryByText("100%")).toBeNull();
});
it("labels an old unqualified total as legacy", () => {
  show(night({ duration_min: 480, duration_basis: undefined }));
  expect(screen.getByText("Earlier recorded total 8h")).toBeTruthy();
});
