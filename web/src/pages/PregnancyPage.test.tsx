import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, waitFor, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, NetworkError } from "@/lib/api";
import { addDaysIso } from "@/lib/cycle";
import type { Member, Pregnancy } from "@/lib/types";
import { today, setUserTimeZone } from "@/lib/utils";
import { PregnancyPage } from "./PregnancyPage";
import { historyPageOf } from "@/lib/historyPage";
import { UNCONFIRMED_WRITE_MESSAGE } from "@/lib/writeOutcome";

/**
 * Failed reads on the Pregnancy page. Queries do not retry, so a REJECTED read is not loading: a failed
 * people read left the person `""`, the pregnancy read disabled (so forever `isPending`), and the
 * skeleton on screen for good. A failed logs or appointments read likewise said "No logs yet." /
 * "No upcoming appointments." about reads that never answered.
 */
vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "f1", name: "Doe", role: "owner" } }),
}));
vi.mock("@/providers/AuthProvider", () => ({ useAuth: () => ({ user: { id: "u1" } }) }));
vi.mock("@/providers/ActiveMemberProvider", () => ({
  useActiveMember: () => ({ activeMemberId: "", adoptMember: () => {}, setPageNavigator: () => {} }),
}));
vi.mock("@/lib/api", async (original) => {
  const actual = await original<typeof import("@/lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      listMembers: vi.fn(),
      listPregnancies: vi.fn(),
      listPregnancyLogs: vi.fn(),
      listMeasurements: vi.fn(),
      listEvents: vi.fn(),
      listCycle: vi.fn(),
      unitUsage: vi.fn(),
      createPregnancy: vi.fn(),
      updatePregnancy: vi.fn(),
    },
  };
});

const jane = { id: "m1", display_name: "Jane Doe", is_self: true, user_id: "u1" } as Member;
const pregnancy = {
  id: "p1",
  member_id: "m1",
  active: true,
  started_on: addDaysIso(today(), -120),
  last_period_date: addDaysIso(today(), -120),
  due_date: addDaysIso(today(), 160),
  ended_on: null,
  notes: null,
} as Pregnancy;

function page() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <PregnancyPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.mocked(api.listMembers).mockResolvedValue([jane] as never);
  vi.mocked(api.listPregnancies).mockResolvedValue(historyPageOf([pregnancy] as never));
  vi.mocked(api.listPregnancyLogs).mockResolvedValue(historyPageOf([] as never));
  vi.mocked(api.listMeasurements).mockResolvedValue([] as never);
  vi.mocked(api.listEvents).mockResolvedValue([] as never);
  vi.mocked(api.listCycle).mockResolvedValue([] as never);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("PregnancyPage over failed reads", () => {
  it("offers Try again when the people read failed, instead of a skeleton that never ends", async () => {
    vi.mocked(api.listMembers).mockRejectedValue(new Error("network unavailable"));
    page();
    const retry = await screen.findByRole("button", { name: "Try again" });
    expect(screen.getByText(/We can't tell you about the people in this household yet/)).toBeTruthy();

    vi.mocked(api.listMembers).mockResolvedValue([jane] as never);
    await userEvent.click(retry);
    expect((await screen.findAllByText(/second trimester/i)).length).toBeGreaterThan(0);
  });

  it("does not say 'No logs yet.' when the logs read failed", async () => {
    vi.mocked(api.listPregnancyLogs).mockRejectedValue(new Error("network unavailable"));
    page();
    expect(await screen.findByText(/We can't tell you about this pregnancy's logs yet/)).toBeTruthy();
    expect(screen.queryByText("No logs yet.")).toBeNull();
  });

  it("does not say 'No upcoming appointments.' when the calendar read failed", async () => {
    vi.mocked(api.listEvents).mockRejectedValue(new Error("network unavailable"));
    page();
    expect(await screen.findByText(/We can't tell you about upcoming appointments yet/)).toBeTruthy();
    expect(screen.queryByText("No upcoming appointments.")).toBeNull();
  });

  it("says there are none once those reads landed empty", async () => {
    page();
    expect(await screen.findByText("No logs yet.")).toBeTruthy();
    expect(await screen.findByText("No upcoming appointments.")).toBeTruthy();
  });
});

/** The value shown above a "This pregnancy" tile's label. */
const tile = (label: string) => screen.getByText(label).previousElementSibling?.textContent;

describe("PregnancyPage 'This pregnancy' tiles over failed reads", () => {
  it("aFailedBpReadIsNotNeverMeasured", async () => {
    vi.mocked(api.listMeasurements).mockImplementation(async (_f, params) => {
      if (params?.metric_type === "blood_pressure") throw new NetworkError();
      return [] as never;
    });
    page();
    expect(
      await screen.findByText(/We can't tell you about this pregnancy's readings yet/),
    ).toBeTruthy();
    expect(tile("Latest BP")).toBe("Couldn't load");
    // The reads that landed empty still say "never measured".
    expect(tile("Glucose")).toBe("—");
    expect(tile("Weight gain")).toBe("—");

    // Try again re-reads only what failed; once it lands, the tile tells the truth again.
    vi.mocked(api.listMeasurements).mockResolvedValue([] as never);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await vi.waitFor(() => expect(tile("Latest BP")).toBe("—"));
    expect(screen.queryByText(/this pregnancy's readings/)).toBeNull();
  });

  it("theFetalHeartRateTileReadsARealMetricType", async () => {
    // The server's MetricType has no "fetal_heart_rate": asking for it is a 422 every time. The
    // tile reads fetal heart rate from the custom ("other") series, so that is what is fetched.
    vi.mocked(api.listMeasurements).mockImplementation(async (_f, params) => {
      if (params?.metric_type === "fetal_heart_rate") throw new ApiError(422, "invalid metric_type");
      if (params?.metric_type !== "other") return [] as never;
      return [
        {
          id: "r1",
          member_id: "m1",
          metric_type: "other",
          custom_metric: "Fetal heart rate",
          canonical_status: "custom", canonical_version: 1,
          value: 142,
          value2: null,
          unit: "bpm",
          measured_at: `${addDaysIso(today(), -1)}T09:00:00Z`,
        },
      ] as never;
    });
    page();
    await screen.findByText("Fetal heart rate");
    expect(await screen.findByText("142 bpm")).toBeTruthy();
    expect(screen.queryByText(/this pregnancy's readings/)).toBeNull();
  });
});

it("pregnancy_weight_gain_uses_kg_and_excludes_review_rows", async () => {
  vi.mocked(api.listPregnancies).mockResolvedValue(historyPageOf([{ ...pregnancy, started_on: "2026-10-01" }] as never));
  const rows = [
    { id:"w1",metric_type:"weight",measured_at:"2026-10-02T12:00:00Z",value:70,unit:"kg",canonical_value:70,canonical_unit:"kg",canonical_status:"ready",canonical_version:1 },
    { id:"bad",metric_type:"weight",measured_at:"2026-10-03T12:00:00Z",value:999,unit:"cups",canonical_value:null,canonical_unit:null,canonical_status:"unconvertible",canonical_version:1 },
    { id:"w2",metric_type:"weight",measured_at:"2026-10-04T12:00:00Z",value:158.73282877311186,unit:"lb",canonical_value:72,canonical_unit:"kg",canonical_status:"ready",canonical_version:1 },
  ];
  vi.mocked(api.listMeasurements).mockImplementation(async (_f,params)=>params?.metric_type==="weight"?rows as never:[]);page();
  expect(await screen.findByText("+2.0 kg")).toBeTruthy();expect(screen.getByText(/1 excluded from calculations/)).toBeTruthy();cleanup();
  vi.mocked(api.listMeasurements).mockImplementation(async (_f,params)=>params?.metric_type==="weight"?rows.slice(0,2) as never:[]);page();
  await screen.findByText(/1 excluded from calculations/);expect(tile("Weight gain")).toBe("—");cleanup();
  vi.mocked(api.listMeasurements).mockImplementation(async (_f,params)=>params?.metric_type==="weight"?[rows[1]] as never:[]);page();
  await screen.findByText(/1 excluded from calculations/);expect(tile("Weight gain")).toBe("—");
});

it("keys pregnancy calendar reads by the captured zone and includes its first local evening", async () => {
  vi.mocked(api.listPregnancies).mockResolvedValue(historyPageOf([{...pregnancy, started_on: "2026-10-16"}]));
  vi.mocked(api.listMeasurements).mockImplementation(async (_f, p) => p?.metric_type === "weight" ? [
    {canonical_value: 60, canonical_value2: null, canonical_unit: "kg", canonical_status: "ready", canonical_version: 1, id: "first", member_id: "m1", metric_type: "weight", value: 60, value2: null, custom_metric: null, unit: "kg", source: "manual", notes: null, measured_at: "2026-10-15T18:30:00Z"},
    {canonical_value: 65, canonical_value2: null, canonical_unit: "kg", canonical_status: "ready", canonical_version: 1, id: "last", member_id: "m1", metric_type: "weight", value: 65, value2: null, custom_metric: null, unit: "kg", source: "manual", notes: null, measured_at: "2026-10-16T10:00:00Z"},
  ] : []);
  setUserTimeZone("Asia/Kathmandu");
  try {
    page();
    await waitFor(() => expect(api.listMeasurements).toHaveBeenCalledWith("f1", expect.objectContaining({start: "2026-10-15T18:15:00.000Z", tz: "Asia/Kathmandu"})));
    expect(await screen.findByText("+5.0 kg")).toBeTruthy();
  } finally {setUserTimeZone(undefined);}
});

// A new pregnancy follows the family's "Private by default", read afresh when the form shows.
// TWIN: Android PregnancyActionRetryTest, iOS CreateFormWriteRetryTests.
describe("Keep private on a pregnancy", () => {
  const toggle = () => screen.getByRole("switch", { name: "Keep private" }) as HTMLButtonElement;
  const start = () => screen.getByRole("button", { name: "Start tracking" }) as HTMLButtonElement;
  async function form() {
    vi.mocked(api.createPregnancy).mockReset().mockRejectedValue(new NetworkError());
    vi.mocked(api.listPregnancies).mockResolvedValue(historyPageOf([] as never));
    page();
    fireEvent.change(await screen.findByLabelText("Estimated due date"), { target: { value: addDaysIso(today(), 100) } });
  }
  async function sent() {
    await waitFor(() => expect(start().disabled).toBe(false));
    fireEvent.click(start());
    await waitFor(() => expect(api.createPregnancy).toHaveBeenCalledOnce());
    return JSON.parse(JSON.stringify(vi.mocked(api.createPregnancy).mock.calls[0][1]));
  }

  it("holds, private, until the setting answers", async () => {
    let answer!: (usage: { default_private: boolean }) => void;
    vi.mocked(api.unitUsage).mockReturnValue(new Promise((ok) => { answer = ok; }) as never);
    await form();
    expect([toggle().getAttribute("aria-checked"), toggle().disabled, start().disabled]).toEqual(["true", true, true]);
    answer({ default_private: true });
    expect(await sent()).toMatchObject({ exclude_from_processing: true });
  });

  it("leaves an \"off\" nobody chose to the server, and keeps showing it after a lost save", async () => {
    vi.mocked(api.unitUsage).mockResolvedValue({ default_private: false } as never);
    await form();
    await waitFor(() => expect(toggle().getAttribute("aria-checked")).toBe("false"));
    expect(await sent()).not.toHaveProperty("exclude_from_processing");
    await screen.findByRole("button", { name: "Retry" });
    expect(toggle().getAttribute("aria-checked")).toBe("false");
  });

  it("sends an \"off\" the person chose", async () => {
    vi.mocked(api.unitUsage).mockResolvedValue({ default_private: true } as never);
    await form();
    await waitFor(() => expect(toggle().disabled).toBe(false));
    fireEvent.click(toggle());
    expect(await sent()).toMatchObject({ exclude_from_processing: false });
  });

  it("changes a tracked pregnancy, and does not call a lost answer a refusal", async () => {
    vi.mocked(api.listPregnancies).mockResolvedValue(historyPageOf([{ ...pregnancy, exclude_from_processing: true }] as never));
    vi.mocked(api.updatePregnancy).mockReset().mockRejectedValueOnce(new NetworkError()).mockResolvedValue({} as never);
    page();
    await waitFor(() => expect(toggle().getAttribute("aria-checked")).toBe("true"));
    fireEvent.click(toggle());
    expect(await screen.findByText(UNCONFIRMED_WRITE_MESSAGE)).toBeTruthy();
    expect(toggle().getAttribute("aria-checked")).toBe("true");

    vi.mocked(api.listPregnancies).mockResolvedValue(historyPageOf([{ ...pregnancy, exclude_from_processing: false }] as never));
    fireEvent.click(toggle());
    await waitFor(() => expect([toggle().getAttribute("aria-checked"), toggle().disabled]).toEqual(["false", false]));
    expect(vi.mocked(api.updatePregnancy).mock.calls.map((call) => call[2])).toEqual([
      { exclude_from_processing: false }, { exclude_from_processing: false },
    ]);
  });
});
