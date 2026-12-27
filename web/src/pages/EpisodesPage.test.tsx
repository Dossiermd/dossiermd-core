import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { setUserTimeZone } from "@/lib/utils";
import type { Member } from "@/lib/types";
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u", is_demo: false, hidden_features: [] } }) }));
vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: { id: "f" } }) }));
vi.mock("@/lib/memberRoute", () => ({ useMemberRoute: () => ({ activeMember: "m" }) }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: true }) }));
const member = { id: "m", display_name: "Maya", is_self: true, sex: "female", birth_year: 1990 } as Member;
const valid = [["6,2", 6.2], ["6.2", 6.2], [" 6,2 ", 6.2], [",5", .5], [".5", .5], ["6,", 6], ["6.", 6], ["1,234", 1.234]] as const;
const invalid = ["1,234,567", "1.234,5", "1,234.5", "1 234", "1\u00a0234", "1\u202f234", "1'234", "6,,2", "6..2", "1e3", "1E-7", "0x10", "NaN", "Infinity", "+", ",", "−6", "６.２"];
function mount(node: React.ReactNode, data: [unknown[], unknown][] = []) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } } });
  qc.setQueryData(["members", "f"], [member]);
  for (const [key, value] of data) qc.setQueryData(key, value);
  // Keep the captured save separate from subsequent reads of this fictional fixture.
  vi.spyOn(qc, "invalidateQueries").mockResolvedValue();
  return render(<QueryClientProvider client={qc}><MemoryRouter>{node}</MemoryRouter></QueryClientProvider>);
}
function replace(label: string, raw: string) {
  const field = screen.getByLabelText(label, { exact: true });
  fireEvent.change(field, { target: { value: raw } }); fireEvent.blur(field);
  expect((field as HTMLInputElement).value).toBe(raw);
  return field;
}
function submit(label: string) { fireEvent.submit(screen.getByRole("button", { name: label }).closest("form")!); }
beforeEach(() => { vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-10-19T08:05:00Z")); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.useRealTimers(); });

import { EpisodesPage } from "./EpisodesPage";
// DECIMAL_FORM_CASE D19.hours
it("commaAndDotReachTheRealSave / malformedNonblankBlocksTheRealSave", async () => {
  const save = vi.spyOn(api, "createEpisode").mockResolvedValue({} as never);
  for (const [raw, n] of valid) {
    mount(<EpisodesPage />, [[["episodes", "f", "m"], []], [["sleep", "f", "m"], []], [["measurements", "f", "m"], []]]);
    fireEvent.click(screen.getAllByRole("button", { name: "Log episode" })[0]);
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "Migraine" } });
    for (const bad of raw === valid[0][0] ? invalid : []) { const field = replace("Duration in hours", bad); submit("Save episode"); expect(field.getAttribute("aria-invalid")).toBe("true"); expect(save).not.toHaveBeenCalled(); }
    replace("Duration in hours", raw); submit("Save episode"); await waitFor(() => expect(save).toHaveBeenCalledOnce());
    const body = save.mock.calls[0][1]; expect(Date.parse(String(body.ended_at)) - Date.parse(String(body.started_at))).toBe(Math.round(n * 60) * 60000);
    cleanup(); save.mockClear();
  }
});

it("names the ongoing or resolved choice for a screen reader", () => {
  mount(<EpisodesPage />, [[["episodes", "f", "m"], []], [["sleep", "f", "m"], []], [["measurements", "f", "m"], []]]);
  fireEvent.click(screen.getAllByRole("button", { name: "Log episode" })[0]);
  expect(screen.getByRole("tablist", { name: "Status" })).toBeTruthy();
});

it("opens on the account's time now and saves the typed time in the account zone", async () => {
  setUserTimeZone("Pacific/Auckland");
  try {
    const save = vi.spyOn(api, "createEpisode").mockResolvedValue({} as never);
    mount(<EpisodesPage />, [[["episodes", "f", "m"], []], [["sleep", "f", "m"], []], [["measurements", "f", "m"], []]]);
    fireEvent.click(screen.getAllByRole("button", { name: "Log episode" })[0]);
    // 08:05 UTC on 19 October is 21:05 in Auckland.
    expect(screen.getByDisplayValue("21:05")).toBeTruthy();
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "Migraine" } });
    fireEvent.change(screen.getByDisplayValue("21:05"), { target: { value: "08:30" } });
    replace("Duration in hours", "2"); submit("Save episode");
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0][1]).toMatchObject({ started_at: "2026-10-18T19:30:00.000Z", ended_at: "2026-10-18T21:30:00.000Z" });
  } finally { setUserTimeZone(null); }
});

it("names the months of the frequency chart, and each episode's delete button", async () => {
  const { completeHistoryOf } = await import("@/lib/historyPage");
  mount(<EpisodesPage />, [[["episodes", "f", "m"], completeHistoryOf([
    { id: "e1", member_id: "m", kind: "migraine", started_at: "2026-10-05T06:00:00Z", ended_at: "2026-10-05T07:00:00Z", fields: {} },
    { id: "e2", member_id: "m", kind: "migraine", started_at: "2026-09-05T06:00:00Z", ended_at: "2026-09-05T07:00:00Z", fields: {} },
  ])], [["sleep", "f", "m"], []], [["measurements", "f", "m"], []]]);
  for (const month of ["May", "Jun", "Jul", "Aug", "Sep", "Oct"]) expect(screen.getByText(month)).toBeTruthy();
  expect(screen.getByText(/Sep 2026: 1, Oct 2026: 1/)).toBeTruthy();
  const names = screen.getAllByRole("button", { name: /^Delete Migraine, / }).map((b) => b.getAttribute("aria-label"));
  expect(new Set(names).size).toBe(2);
});
