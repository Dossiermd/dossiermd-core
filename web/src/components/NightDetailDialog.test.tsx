import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Measurement, SleepEntry } from "@/lib/types";
import { NightDetailDialog } from "./NightDetailDialog";

/**
 * The night-detail Overnight row (wake-ups / resting
 * heart rate / breaths per minute) needs THIS opened night's own overnight sensors, not the
 * page's single most-recent-wearable-night score. Twin: Android `SleepScreen.kt`
 * `SleepNightDestination` (fixed the same way, same gate on `hrMin != null`).
 */

const state = vi.hoisted(() => ({ listMeasurements: vi.fn() }));

vi.mock("@/lib/api", () => ({
  api: { listMeasurements: state.listMeasurements },
}));

// The dialog's Edit/Delete actions sit behind WriteGate, which reads the active unit role
// and the signed-in user (for the demo-mode disabled state, irrelevant here).
vi.mock("@/providers/UnitProvider", () => ({
  useUnit: () => ({ activeUnit: { id: "family-1", role: "owner" }, units: [], isLoading: false }),
}));
vi.mock("@/providers/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "usr-1", is_demo: false } }),
}));

const START = "2026-02-15T23:12:00Z";
const END = "2026-02-16T07:04:00Z";

function entry(partial: Partial<SleepEntry> = {}): SleepEntry {
  return {
    id: "sl-1",
    member_id: "mem-1",
    night_of: "2026-02-16",
    sleep_start: START,
    sleep_end: END,
    duration_min: 472,
    quality: 4,
    latency_min: 12,
    awakenings: 3,
    nocturia: 0,
    journal: null,
    stages: null,
    source: "device",
    ...partial,
  } as SleepEntry;
}

function series(metric_type: string, values: number[]): Measurement[] {
  const s = new Date(START).getTime();
  const step = (new Date(END).getTime() - s) / values.length;
  return values.map((v, i) => ({
    id: `${metric_type}-${i}`,
    member_id: "mem-1",
    metric_type,
    unit: metric_type === "heart_rate" ? "bpm" : "/min",
    measured_at: new Date(s + i * step).toISOString(),
    value: v,
    canonical_value: v, canonical_value2: null, canonical_unit: metric_type === "heart_rate" ? "bpm" : "/min", canonical_status: "ready", canonical_version: 1,
    value2: null,
    notes: null,
    source: "device",
    source_id: null,
    source_label: null,
  })) as Measurement[];
}

function renderDialog(e: SleepEntry) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <NightDetailDialog
        entry={e}
        familyId="family-1"
        onOpenChange={() => {}}
        onEdit={() => {}}
        onDelete={() => {}}
      />
    </QueryClientProvider>,
  );
}

describe("NightDetailDialog Overnight row", () => {
  beforeEach(() => vi.clearAllMocks());

  it("shows wake-ups / resting heart rate / breaths per minute once this night scored a resting HR", async () => {
    state.listMeasurements.mockImplementation((_familyId: string, q: { metric_type?: string }) => {
      if (q.metric_type === "heart_rate") {
        return Promise.resolve(series("heart_rate", [58, 60, 62, 59, 57, 61, 60, 58, 63, 59, 56]));
      }
      if (q.metric_type === "respiratory_rate") {
        return Promise.resolve(series("respiratory_rate", [16, 17, 16, 16, 17]));
      }
      return Promise.resolve([]);
    });

    renderDialog(entry());

    await waitFor(() => expect(screen.getByText("Resting heart rate")).toBeTruthy());
    const text = document.body.textContent ?? "";
    expect(text).toContain("56 bpm"); // min of the mocked overnight HR series
    expect(screen.getByText("Breaths per minute")).toBeTruthy();
    expect(text).toContain("16.4");
    expect(screen.getByText("Wake-ups")).toBeTruthy();
    // Not duplicated in the generic facts grid once the dedicated row shows it.
    expect(screen.queryByText("Times you woke")).toBeNull();
  });

  it("keeps the old facts (no dedicated Overnight row) when there's no overnight HR for this night", async () => {
    state.listMeasurements.mockResolvedValue([]);

    renderDialog(entry());

    await waitFor(() => expect(state.listMeasurements).toHaveBeenCalled());
    expect(screen.queryByText("Resting heart rate")).toBeNull();
    expect(screen.getByText("Times you woke")).toBeTruthy();
  });

  it("never scores a manual night against sensors it never had", () => {
    renderDialog(entry({ source: "manual", sleep_start: null, sleep_end: null }));
    expect(state.listMeasurements).not.toHaveBeenCalled();
    expect(screen.queryByText("Resting heart rate")).toBeNull();
  });
});

it("overnight_samples_and_resp_average_are_canonical",async()=>{
 const respiratory=series("respiratory_rate",[12,18,999]).map((m,i)=>({...m,unit:i===0?"/min":i===1?null:"cups",canonical_value:i===2?null:m.value,canonical_unit:i===2?null:"/min",canonical_status:i===2?"unconvertible" as const:"ready" as const}));
 state.listMeasurements.mockImplementation((_f:string,q:{metric_type?:string})=>Promise.resolve(q.metric_type==="heart_rate"?series("heart_rate",[60,80,60,80,60,80,60,80,60,80,60]):q.metric_type==="respiratory_rate"?respiratory:[]));renderDialog(entry());
 await waitFor(()=>expect(screen.getByText("Breaths per minute").nextElementSibling?.textContent).toBe("15.0"));expect(screen.getByText(/1 excluded from calculations/)).toBeTruthy();
});
it("keeps night details when all sensor observations need review",async()=>{
 state.listMeasurements.mockResolvedValue(series("heart_rate",[999]).map(m=>({...m,unit:"Hz",canonical_value:null,canonical_unit:null,canonical_status:"unconvertible"})));renderDialog(entry());
 expect(await screen.findByText(/Sensor corroboration unavailable/)).toBeTruthy();expect(screen.getByText("7h 52m")).toBeTruthy();expect(screen.queryByText("Resting heart rate")).toBeNull();
});
