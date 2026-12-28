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

import { EPISODE_KINDS } from "@/lib/episodes";
import { EpisodesPage } from "./EpisodesPage";
// DECIMAL_FORM_CASE D19.hours
it("commaAndDotReachTheRealSave / malformedNonblankBlocksTheRealSave", async () => {
  const save = vi.spyOn(api, "createEpisode").mockResolvedValue({} as never);
  for (const [raw, n] of valid) {
    mount(<EpisodesPage />, [[["episodes", "f", "m"], []], [["sleep", "f", "m"], []], [["measurements", "f", "m"], []]]);
    fireEvent.click(screen.getAllByRole("button", { name: "Log episode" })[0]);
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "Migraine" } });
    fireEvent.click(screen.getByRole("tab", { name: "Hours" }));
    for (const bad of raw === valid[0][0] ? invalid : []) { const field = replace("Duration", bad); submit("Save episode"); expect(field.getAttribute("aria-invalid")).toBe("true"); expect(save).not.toHaveBeenCalled(); }
    replace("Duration", raw); submit("Save episode"); await waitFor(() => expect(save).toHaveBeenCalledOnce());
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
    fireEvent.click(screen.getByRole("tab", { name: "Hours" }));
    replace("Duration", "2"); submit("Save episode");
    await waitFor(() => expect(save).toHaveBeenCalledOnce());
    expect(save.mock.calls[0][1]).toMatchObject({ started_at: "2026-10-18T19:30:00.000Z", ended_at: "2026-10-18T21:30:00.000Z" });
  } finally { setUserTimeZone(null); }
});

it("names the months of the frequency chart", async () => {
  const { completeHistoryOf } = await import("@/lib/historyPage");
  mount(<EpisodesPage />, [[["episodes", "f", "m"], completeHistoryOf([
    { id: "e1", member_id: "m", kind: "migraine", started_at: "2026-10-05T06:00:00Z", ended_at: "2026-10-05T07:00:00Z", fields: {} },
    { id: "e2", member_id: "m", kind: "migraine", started_at: "2026-09-05T06:00:00Z", ended_at: "2026-09-05T07:00:00Z", fields: {} },
  ])], [["sleep", "f", "m"], []], [["measurements", "f", "m"], []]]);
  for (const month of ["May", "Jun", "Jul", "Aug", "Sep", "Oct"]) expect(screen.getByText(month)).toBeTruthy();
  expect(screen.getByText(/Aug 2026: 0 episodes, Sep 2026: 1 episode, Oct 2026: 1 episode/)).toBeTruthy();
});

const HYPO = {
  id: "h1", member_id: "m", kind: "hypo", severity: 4, notes: "Shaky\nafter a run",
  started_at: "2026-10-05T06:00:20Z", ended_at: "2026-10-05T06:20:20Z", fields: { supplement_id: "s-1", place: "gym" },
};
async function openPage(...episodes: object[]) {
  const { completeHistoryOf } = await import("@/lib/historyPage");
  mount(<EpisodesPage />, [[["episodes", "f", "m"], completeHistoryOf(episodes as never[])], [["sleep", "f", "m"], []], [["measurements", "f", "m"], []]]);
}

it("opens an episode's details on a tap, and deletes only from there after a confirmation", async () => {
  const del = vi.spyOn(api, "deleteEpisode").mockResolvedValue(undefined as never);
  await openPage(HYPO);
  fireEvent.click(screen.getByRole("button", { name: /^Hypo.* · 4\/10/ }));
  const dialog = screen.getByRole("dialog", { name: "Hypo (low blood sugar)" });
  for (const text of ["Maya", "20 m", "4/10 · Moderate", "gym"]) expect(dialog.textContent).toContain(text);
  expect(dialog.textContent).not.toContain("s-1");
  fireEvent.click(screen.getByRole("button", { name: "Delete episode" }));
  expect(del).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Delete" }));
  await waitFor(() => expect(del).toHaveBeenCalledWith("f", "h1"));
});

it("sends only what was edited, and nothing when nothing was", async () => {
  const update = vi.spyOn(api, "updateEpisode").mockResolvedValue({} as never);
  await openPage(HYPO);
  const edit = () => { fireEvent.click(screen.getByRole("button", { name: /^Hypo.* · 4\/10/ })); fireEvent.click(screen.getByRole("button", { name: "Edit" })); };
  edit();
  expect((screen.getByLabelText("Duration", { exact: true }) as HTMLInputElement).value).toBe("20");
  submit("Save changes");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(update).not.toHaveBeenCalled();
  edit(); replace("Duration", "45"); submit("Save changes");
  await waitFor(() => expect(update).toHaveBeenCalledWith("f", "h1", { ended_at: "2026-10-05T06:45:20.000Z" }));
});

it("saves 20 minutes from one tap and refuses more than 30 days before it is sent", async () => {
  const save = vi.spyOn(api, "createEpisode").mockResolvedValue({} as never);
  await openPage();
  fireEvent.click(screen.getAllByRole("button", { name: "Log episode" })[0]);
  const kind = screen.getByRole("combobox");
  fireEvent.focus(kind);
  expect(screen.getAllByRole("option")).toHaveLength(EPISODE_KINDS.length);
  fireEvent.change(kind, { target: { value: "Hypo (low blood sugar)" } });
  for (const [raw, unit] of [["720.1", "Hours"], ["1000000000000", "Hours"], ["43201", "Minutes"]]) {
    fireEvent.click(screen.getByRole("tab", { name: unit })); replace("Duration", raw); submit("Save episode");
    expect(screen.getByText("Enter 720 hours (30 days) or less.")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Save episode" }) as HTMLButtonElement).disabled).toBe(true);
  }
  fireEvent.click(screen.getByRole("button", { name: "20 min" })); submit("Save episode");
  await waitFor(() => expect(save).toHaveBeenCalledOnce());
  const body = save.mock.calls[0][1];
  expect(body.kind).toBe("hypo");
  expect(Date.parse(String(body.ended_at)) - Date.parse(String(body.started_at))).toBe(20 * 60_000);
});

it("reads the glucose around a hypo only when asked, and says when there is none", async () => {
  const list = vi.spyOn(api, "listMeasurements").mockResolvedValue([] as never);
  const glucose = () => list.mock.calls.filter(([, query]) => query?.metric_type === "blood_glucose");
  await openPage(HYPO);
  fireEvent.click(screen.getByRole("button", { name: /^Hypo.* · 4\/10/ }));
  expect(glucose()).toEqual([]);
  fireEvent.click(screen.getByRole("button", { name: "View glucose readings around this episode" }));
  expect(await screen.findByText("No glucose readings were recorded in this time.")).toBeTruthy();
  expect(glucose()[0]).toMatchObject(["f", {
    member_id: "m", metric_type: "blood_glucose", start: "2026-10-05T05:00:20.000Z", end: "2026-10-05T07:20:20.000Z",
  }]);
});

it("keeps the kind when Enter is pressed as an edit opens, and prefers the exact name", async () => {
  await openPage({ ...HYPO, kind: "flu" });
  fireEvent.click(screen.getByRole("button", { name: /^Flu · 4\/10/ }));
  fireEvent.click(screen.getByRole("button", { name: "Edit" }));
  const kind = screen.getByRole("combobox") as HTMLInputElement;
  fireEvent.focus(kind); fireEvent.keyDown(kind, { key: "Enter" });
  expect(kind.value).toBe("Flu");
  fireEvent.change(kind, { target: { value: "FLU" } }); fireEvent.keyDown(kind, { key: "Enter" });
  expect(kind.value).toBe("Flu");
});
