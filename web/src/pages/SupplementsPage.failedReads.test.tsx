import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, NetworkError, SESSION_ENDED_EVENT } from "@/lib/api";
import { addDaysIso } from "@/lib/cycle";
import type { Member, Supplement, SupplementIntake } from "@/lib/types";
import { formatDate, today } from "@/lib/utils";
import { SupplementsPage } from "./SupplementsPage";

/**
 * Failed reads and dose keys on the Supplements/Medications page. Queries do not retry, so a REJECTED read is not
 * loading: a failed stack read said "No medications yet", a failed today's-doses read said
 * "0/1 today", and a failed intake-history read painted every day as missed — and tapping a day
 * then filed a duplicate dose, because "none logged" was a failed read. A dose retried after a
 * lost response was a second dose, since nothing sent an Idempotency-Key.
 */
let globalMember = "m1";
let globalFamily = "f1";
vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: globalFamily, name: "Doe", role: "owner" } }),
}));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));
vi.mock("@/providers/ActiveMemberProvider", () => ({
  useActiveMember: () => ({
    activeMemberId: globalMember,
    adoptMember: () => {},
    setPageNavigator: () => {},
  }),
}));
vi.mock("@/lib/featureFlags", () => ({ useFeatureFlags: () => () => false }));
vi.mock("@/lib/onboarding", () => ({ useShouldShowSetup: () => false }));
vi.mock("@/components/PageSetup", () => ({ PageSetup: () => null }));
vi.mock("@/components/AddSupplementDialog", () => ({ AddSupplementDialog: () => null }));
vi.mock("@/components/MedChangeCard", () => ({ MedChangeCard: () => null }));
vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      listMembers: vi.fn(),
      listSupplements: vi.fn(),
      listSupplementIntakes: vi.fn(),
      logSupplement: vi.fn(),
      deleteSupplementIntake: vi.fn(),
    },
  };
});

const jane = { id: "m1", display_name: "Jane Doe", is_self: true, user_id: "u1" } as Member;
const vitD = {
  id: "s1",
  member_id: "m1",
  name: "Vitamin D3",
  kind: "supplement",
  active: true,
  course_complete: false,
  frequency: "daily",
  target_per_day: 1,
  started_on: addDaysIso(today(), -10),
  ended_on: null,
  adherence_30d: 0.8,
} as Supplement;
const yesterday = addDaysIso(today(), -1);

/** Today's doses are read by member + date; the intake history by supplement. */
function intakes(opts: { todays?: () => Promise<unknown>; history?: () => Promise<unknown> }) {
  vi.mocked(api.listSupplementIntakes).mockImplementation(((
    _familyId: string,
    params?: { supplement_id?: string },
  ) =>
    params?.supplement_id
      ? (opts.history ?? (() => Promise.resolve([])))()
      : (opts.todays ?? (() => Promise.resolve([])))()) as never);
}

function page() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const tree = () => (
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <SupplementsPage />
      </MemoryRouter>
    </QueryClientProvider>
  );
  const view = render(tree());
  return {client, redraw: () => view.rerender(tree())};
}

const fail = () => Promise.reject(new Error("network unavailable"));

/** A heatmap cell's accessible name: the day, then what was taken on it. */
const cellName = (day: string, status: string) =>
  `${formatDate(day, { weekday: "long", month: "long", day: "numeric" })} — ${status}`;

/** The heatmap cell for `day`, whatever its count currently reads. */
async function dayCell(day: string): Promise<HTMLButtonElement> {
  const prefix = cellName(day, "");
  const [cell] = await screen.findAllByRole("button", { name: (n) => n.startsWith(prefix) });
  return cell as HTMLButtonElement;
}

beforeEach(() => {
  globalMember = "m1"; globalFamily = "f1";
  // restoreAllMocks does not clear a module-mock vi.fn — the key tests read its call list.
  vi.mocked(api.logSupplement).mockReset();
  vi.mocked(api.deleteSupplementIntake).mockReset();
  vi.mocked(api.listMembers).mockResolvedValue([jane] as never);
  vi.mocked(api.listSupplements).mockResolvedValue([vitD] as never);
  intakes({});
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

// The inspection and logging cases walk several reads over the whole page, heatmap included; each
// role query over ~30 day cells is slow in jsdom, so they take ~5 s alone and time out at the 5 s
// default when the suite runs in parallel.
describe("SupplementsPage over failed reads", { timeout: 20_000 }, () => {
  it("does not say 'No supplements yet' when the stack read failed", async () => {
    vi.mocked(api.listSupplements).mockRejectedValue(new Error("network unavailable"));
    page();
    const retry = await screen.findByRole("button", { name: "Try again" });
    expect(screen.getByText(/We can't tell you about this person's supplements yet/)).toBeTruthy();
    expect(screen.queryByText(/No supplements yet/)).toBeNull();

    vi.mocked(api.listSupplements).mockResolvedValue([vitD] as never);
    await userEvent.click(retry);
    expect((await screen.findAllByText("Vitamin D3")).length).toBeGreaterThan(0);
  });

  it("does not say 'No supplements yet' when the people read failed", async () => {
    globalMember = "";
    vi.mocked(api.listMembers).mockRejectedValue(new Error("network unavailable"));
    page();
    expect(
      await screen.findByText(/We can't tell you about the people in this household yet/),
    ).toBeTruthy();
    expect(screen.queryByText(/No supplements yet/)).toBeNull();
  });

  it("does not say '0/1 today' when today's doses failed, and holds the one-tap log", async () => {
    intakes({ todays: fail });
    page();
    expect(await screen.findByText(/We can't tell you about today's doses yet/)).toBeTruthy();
    expect(screen.queryByText("0/1 today")).toBeNull();
    expect((screen.getByRole("button", { name: /Log dose/ }) as HTMLButtonElement).disabled).toBe(
      true,
    );
  });

  it("aFailedIntakeReadDisablesTheHeatmap: no day can be tapped, and nothing is logged", async () => {
    intakes({ history: fail });
    page();
    expect(await screen.findByText(/Dose history is unavailable. Try again./)).toBeTruthy();
    // No day cell is offered at all — a tap would have "backfilled" a dose over a failed read.
    expect(screen.queryByRole("button", { name: /— 0\/1 taken/ })).toBeNull();
    expect(api.logSupplement).not.toHaveBeenCalled();
  });

  it("offers the heatmap once the intake history landed", async () => {
    intakes({
      history: () =>
        Promise.resolve([
          { id: "i1", supplement_id: "s1", taken_on: yesterday, taken_at: null } as SupplementIntake,
        ]),
    });
    page();
    expect((await screen.findAllByRole("button", { name: /— 1 taken · 1 expected/ })).length).toBe(1);
  });


  it("aDoseRetryReusesTheKey: a retry after a lost response sends the same key; the next dose a new one", async () => {
    vi.mocked(api.logSupplement)
      .mockRejectedValueOnce(new NetworkError("offline"))
      .mockResolvedValue({ id: "i9" } as never);
    page();
    const log = await screen.findByRole("button", { name: /Log dose/ });
    await waitFor(() => expect((log as HTMLButtonElement).disabled).toBe(false));

    await userEvent.click(log);
    await waitFor(() => expect(api.logSupplement).toHaveBeenCalledTimes(1));
    // The lost answer locks the row's one-tap log; only the inline Retry resends it.
    const retry = await screen.findByRole("button", { name: "Retry" });
    expect((log as HTMLButtonElement).disabled).toBe(true);
    await userEvent.click(retry);
    await waitFor(() => expect(api.logSupplement).toHaveBeenCalledTimes(2));
    await waitFor(() => expect((log as HTMLButtonElement).disabled).toBe(false));
    await userEvent.click(log);
    await waitFor(() => expect(api.logSupplement).toHaveBeenCalledTimes(3));

    const keys = vi.mocked(api.logSupplement).mock.calls.map((c) => c[3]?.idempotencyKey);
    expect(keys[0]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(keys[1]).toBe(keys[0]);
    expect(keys[2]).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(keys[2]).not.toBe(keys[0]);
  });


  it("holds the one-tap log when today's re-read after a dose fails, instead of '0/1 today'", async () => {
    // The dose landed; the re-read that should show it did not. The cached "0/1 today" is known
    // to be out of date, and a second tap would be a second dose.
    let reads = 0;
    intakes({ todays: () => (++reads === 1 ? Promise.resolve([]) : fail()) });
    vi.mocked(api.logSupplement).mockResolvedValue({ id: "i9" } as never);
    page();
    const log = (await screen.findByRole("button", { name: /Log dose/ })) as HTMLButtonElement;
    await waitFor(() => expect(log.disabled).toBe(false));
    await userEvent.click(log);

    expect(await screen.findByText(/We can't tell you about today's doses yet/)).toBeTruthy();
    expect(screen.queryByText("0/1 today")).toBeNull();
    expect(log.disabled).toBe(true);
    expect(api.logSupplement).toHaveBeenCalledTimes(1);
  });

  it("offers no day to tap when the history re-read failed over a landed history", async () => {
    let reads = 0;
    intakes({ history: () => (++reads === 1 ? Promise.resolve([]) : fail()) });
    vi.mocked(api.logSupplement).mockResolvedValue({ id: "i9" } as never);
    page();
    await dayCell(yesterday);
    const log = (await screen.findByRole("button", { name: /Log dose/ })) as HTMLButtonElement;
    await waitFor(() => expect(log.disabled).toBe(false));
    // Any dose re-reads every supplements query; this time the history does not answer.
    await userEvent.click(log);

    expect(await screen.findByText(/Dose history is unavailable. Try again./)).toBeTruthy();
    // The cached cells would choose add vs remove from a history the server could not confirm.
    expect(screen.queryAllByRole("button", { name: /— 0\/1 taken/ })).toHaveLength(0);
    expect(api.logSupplement).toHaveBeenCalledTimes(1);
  });

  it("aDoseKeyIsSpentOnceTheDoseIsConfirmed: the next dose after a lost-but-landed one is not a replay", async () => {
    const twiceDaily = { ...vitD, frequency: "twice_daily", target_per_day: 2 } as Supplement;
    const fishOil = { ...vitD, id: "s2", name: "Fish oil" } as Supplement;
    vi.mocked(api.listSupplements).mockResolvedValue([twiceDaily, fishOil] as never);
    let todays: SupplementIntake[] = [];
    intakes({ todays: () => Promise.resolve(todays) });
    vi.mocked(api.logSupplement)
      .mockRejectedValueOnce(new NetworkError("offline"))
      .mockResolvedValue({ id: "i9" } as never);
    page();
    const [logD, logFish] = (await screen.findAllByRole("button", {
      name: /Log dose/,
    })) as HTMLButtonElement[];
    await waitFor(() => expect(logD.disabled).toBe(false));
    await userEvent.click(logD);
    await waitFor(() => expect(api.logSupplement).toHaveBeenCalledTimes(1));

    // The morning dose DID land. Another row's dose is its own attempt and re-reads today.
    todays = [
      { id: "i1", supplement_id: "s1", taken_on: today(), taken_at: new Date().toISOString() },
    ] as SupplementIntake[];
    await waitFor(() => expect(logFish.disabled).toBe(false));
    expect(logD.disabled).toBe(true);
    await userEvent.click(logFish);
    expect(await screen.findByText("1/2 today")).toBeTruthy();

    // Seeing the dose in a read does not confirm the attempt: its Retry replays the morning key.
    await userEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(api.logSupplement).toHaveBeenCalledTimes(3));
    // The evening dose is a new dose: replaying the morning key would log nothing.
    await waitFor(() => expect(logD.disabled).toBe(false));
    await userEvent.click(logD);
    await waitFor(() => expect(api.logSupplement).toHaveBeenCalledTimes(4));
    const calls = vi.mocked(api.logSupplement).mock.calls;
    expect(calls[2][1]).toBe("s1");
    expect(calls[2][3]?.idempotencyKey).toBe(calls[0][3]?.idempotencyKey);
    expect(calls[3][1]).toBe("s1");
    expect(calls[3][3]?.idempotencyKey).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(calls[3][3]?.idempotencyKey).not.toBe(calls[0][3]?.idempotencyKey);
  });

  it("inspects without a second write while a row dose is in flight", async () => {
    // The row's dose is its own request: the history still reads "0/1" while it is in flight, and
    // a tap there would back-fill a second dose under a different key.
    vi.mocked(api.logSupplement).mockImplementation(() => new Promise(() => {}));
    page();
    const log = (await screen.findByRole("button", { name: /Log dose/ })) as HTMLButtonElement;
    await waitFor(() => expect(log.disabled).toBe(false));
    const cell = await dayCell(today());
    await waitFor(() => expect(cell.disabled).toBe(false));
    await userEvent.click(log);
    await waitFor(() => expect(api.logSupplement).toHaveBeenCalledTimes(1));

    await userEvent.click(cell);
    expect(await screen.findByRole("dialog")).toBeTruthy();
    expect(screen.queryByRole("button", {name: "Remove this entry"})).toBeNull();
    expect(api.logSupplement).toHaveBeenCalledTimes(1);
    expect(api.deleteSupplementIntake).not.toHaveBeenCalled();
  });

  it("holdsLogDoseUntilTheReReadAfterAnEarlierDose: an 'Earlier…' dose holds Log dose until it shows", async () => {
    // The dose landed; until today's re-read answers, "0/1 today" is out of date and a tap on
    // Log dose would be a second dose.
    let reads = 0;
    intakes({ todays: () => (++reads === 1 ? Promise.resolve([]) : new Promise(() => {})) });
    vi.mocked(api.logSupplement).mockResolvedValue({ id: "i9" } as never);
    page();
    const log = (await screen.findByRole("button", { name: /Log dose/ })) as HTMLButtonElement;
    await waitFor(() => expect(log.disabled).toBe(false));
    await userEvent.click(screen.getByRole("button", { name: /Earlier/ }));
    await userEvent.click(screen.getByRole("button", { name: "Log" }));
    await waitFor(() => expect(api.logSupplement).toHaveBeenCalledTimes(1));
    // The dose landed (the form closed) and the re-read went out.
    await waitFor(() => expect(screen.queryByLabelText("When the dose was taken")).toBeNull());
    await waitFor(() => expect(reads).toBe(2));

    expect(log.disabled).toBe(true);
  });


  it.each(["person", "item", "family"])("closes inspection on %s change and ignores a late removal completion", async context => {
    let finish!: () => void;
    intakes({history: () => Promise.resolve([{id: "intake-0802", supplement_id: "s1", taken_on: yesterday, taken_at: null}])});
    vi.mocked(api.deleteSupplementIntake).mockImplementation(() => new Promise(resolve => {finish = resolve;}));
    const {client, redraw} = page();
    await userEvent.click(await dayCell(yesterday));
    fireEvent.click(await screen.findByRole("button", {name: "Remove this entry"}));
    fireEvent.click(within(screen.getByRole("dialog", {name: "Remove this entry?"})).getByRole("button", {name: "Remove this entry"}));
    await waitFor(() => expect(api.deleteSupplementIntake).toHaveBeenCalledTimes(1));
    const invalidate = vi.spyOn(client, "invalidateQueries");
    if (context === "person") globalMember = "m2";
    if (context === "family") globalFamily = "f2";
    if (context === "item") {
      vi.mocked(api.listSupplements).mockResolvedValue([{...vitD, id: "s2", name: "Another regimen"}]);
      await act(async () => { await client.invalidateQueries({queryKey: ["supplements", "f1", "m1", "supplement"]}); });
    }
    redraw();
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    invalidate.mockClear();
    await act(async () => { finish(); });
    expect(invalidate).not.toHaveBeenCalled();
    expect(api.logSupplement).not.toHaveBeenCalled();
  });
  it("closes inspection on session retirement and suppresses the late completion", async () => {
    let finish!: () => void;
    intakes({history: () => Promise.resolve([{id: "intake-0802", supplement_id: "s1", taken_on: yesterday, taken_at: null}])});
    vi.mocked(api.deleteSupplementIntake).mockImplementation(() => new Promise(resolve => {finish = resolve;}));
    const {client} = page();
    await userEvent.click(await dayCell(yesterday));
    fireEvent.click(await screen.findByRole("button", {name: "Remove this entry"}));
    fireEvent.click(within(screen.getByRole("dialog", {name: "Remove this entry?"})).getByRole("button", {name: "Remove this entry"}));
    await waitFor(() => expect(api.deleteSupplementIntake).toHaveBeenCalledTimes(1));
    const invalidate = vi.spyOn(client, "invalidateQueries");
    fireEvent(window, new Event(SESSION_ENDED_EVENT));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    invalidate.mockClear();
    await act(async () => { finish(); });
    expect(invalidate).not.toHaveBeenCalled(); expect(api.logSupplement).not.toHaveBeenCalled();
  });

  it("does not publish a late history read after switching families", async () => {
    let finish!: (rows: SupplementIntake[]) => void;
    intakes({history: () => globalFamily === "f1" ? new Promise(resolve => {finish = resolve;}) : Promise.resolve([])});
    const {redraw} = page();
    await screen.findByText("Loading…");
    globalFamily = "f2"; redraw();
    await dayCell(yesterday);
    await act(async () => { finish([{id: "late", supplement_id: "s1", member_id: "m1", taken_on: yesterday, dose: "2.5 mg"} as SupplementIntake]); });
    expect(screen.queryByText("2.5 mg")).toBeNull(); expect(screen.queryByRole("dialog")).toBeNull();
    expect(api.logSupplement).not.toHaveBeenCalled(); expect(api.deleteSupplementIntake).not.toHaveBeenCalled();
  });

});
