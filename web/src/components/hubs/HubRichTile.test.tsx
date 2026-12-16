import { ResolvedFlagFixture } from "@/test/ResolvedFlagFixture";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
vi.mock("@/providers/AuthProvider", async original => ({
  ...await original<typeof import("@/providers/AuthProvider")>(), useAuth: () => ({ user: {id: "user-a"} }) }));
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: false }) }));
import { demoMembers } from "../../../.storybook/withApp";
import { resetOfflineState } from "@/lib/offlineState";
import type { HubTile as HubTileConfig } from "@/lib/hubTypes";
import { api, NetworkError } from "@/lib/api";
import { setUserMeasurementPrefs } from "@/lib/utils";
import { resolvedBand, summaryResponseFor } from "@/test/measurementSummaryFixtures";
import { makeInApp, tileKindFlag } from "./HubRichTile";

afterEach(() => { cleanup(); vi.restoreAllMocks(); resetOfflineState(); });

const member = demoMembers[0];
function mount(node: ReactNode, seed: (qc: QueryClient) => void) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } } });
  seed(qc);
  return render(
    <QueryClientProvider client={qc}><ResolvedFlagFixture familyId="fam_demo" userId="user-a">
      <MemoryRouter>{node}</MemoryRouter>
    </ResolvedFlagFixture></QueryClientProvider>,
  );
}
const inApp = makeInApp({ familyId: "fam_demo", member, recordId: "rec_condition", range: { preset: "90d" } });
const tile = (t: Record<string, unknown>) => ({ width: "half", height: "short", title: null, window: null, ...t }) as unknown as HubTileConfig;

describe("makeInApp", () => {
  it("leaves resolver-backed kinds to the resolver", () => {
    expect(inApp(tile({ id: "s", kind: "stat" }))).toBeUndefined();
    expect(inApp(tile({ id: "o", kind: "overlay" }))).toBeUndefined();
  });

  it("renders a hub's own medications, filtered to the ones it picked (the hub regimen gap)", () => {
    mount(inApp(tile({ id: "m", kind: "medications", supplement_ids: ["sup_a"] })), (qc) =>
      qc.setQueryData(["supplements", "fam_demo", member.id, "medication"], [
        { id: "sup_a", name: "Metformin", frequency: "daily", active: true, course_complete: false, started_on: "2026-01-01" },
        { id: "sup_b", name: "Sertraline", frequency: "daily", active: true, course_complete: false, started_on: "2026-01-01" },
      ]),
    );
    expect(screen.getByText("Metformin")).toBeTruthy();
    expect(screen.queryByText("Sertraline")).toBeNull();
  });

  it("shows only the documents linked to the hub's condition", () => {
    mount(inApp(tile({ id: "d", kind: "documents" })), (qc) =>
      qc.setQueryData(["documents", "fam_demo", { memberId: member.id }], [
        { id: "d1", filename: "clinic-letter.pdf", document_date: "2026-09-01", linked_record_ids: ["rec_condition"] },
        { id: "d2", filename: "unrelated.pdf", document_date: null, linked_record_ids: [] },
      ]),
    );
    expect(screen.getByText("clinic-letter.pdf")).toBeTruthy();
    expect(screen.queryByText("unrelated.pdf")).toBeNull();
  });

  it("shows a failed medication read with retry, never an empty regimen", async () => {
    vi.spyOn(api, "listSupplements").mockRejectedValue(new NetworkError());
    mount(inApp(tile({ id: "m", kind: "medications", supplement_ids: [] })), () => {});
    expect(await screen.findByText("Couldn't load this tile")).toBeTruthy();
    expect(screen.queryByText("No current medications.")).toBeNull();
    expect(screen.getByRole("button", { name: /try again/i })).toBeTruthy();
  });

  it("does not call a failed assessment read empty", async () => {
    vi.spyOn(api, "listAssessments").mockRejectedValue(new NetworkError());
    mount(inApp(tile({ id: "a", kind: "assessment", questionnaire_key: "act" })), () => {});
    expect(await screen.findByText("Couldn't load this tile")).toBeTruthy();
    expect(screen.queryByText(/Nothing taken yet/)).toBeNull();
  });

  it("withholds annual checks when events failed, and retries", async () => {
    const read = vi.spyOn(api, "listEvents").mockRejectedValue(new NetworkError());
    mount(inApp(tile({ id: "s", kind: "screening", keys: ["diabetic_eye_screening"] })), () => {});
    expect(await screen.findByText("Couldn't load this tile")).toBeTruthy();
    expect(screen.queryByText(/Diabetic eye screening/)).toBeNull();
    read.mockResolvedValue([]);
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    expect(await screen.findByText(/Diabetic eye screening/)).toBeTruthy();
  });

  it("still renders an empty regimen when the medication read landed empty", () => {
    mount(inApp(tile({ id: "m", kind: "medications", supplement_ids: [] })), (qc) =>
      qc.setQueryData(["supplements", "fam_demo", member.id, "medication"], []),
    );
    expect(screen.getByText("No current medications.")).toBeTruthy();
  });

  it("applies the tile's own historical range to glucose analytics", async () => {
    vi.spyOn(api, "listMeasurements").mockResolvedValue([{ unit: "mmol/L" }] as never);
    const read = vi.spyOn(api, "getMeasurementsSummary").mockResolvedValue([]);
    mount(inApp(tile({ id: "g", kind: "glucose", window: { preset: null, start: "2026-08-01", end: "2026-08-07" } })), () => {});
    // No complete summary for this exact scope is "unavailable", never an all-clear.
    await screen.findByText("Measurement summary unavailable.");
    expect(read).toHaveBeenCalledWith("fam_demo", expect.objectContaining({ start: "2026-08-01T00:00:00.000Z", end: "2026-08-08T00:00:00.000Z", tz: "UTC", agp_slots: 48 }));
  });

  it("shows the glucose tile in the account's Measurements-page unit ([hubs][units])", async () => {
    // A US account reads glucose in mg/dL on its Measurements page; the hub tile used to show
    // the canonical mmol/L summary as it came.
    setUserMeasurementPrefs("metric", "US");
    try {
      vi.spyOn(api, "listMeasurements").mockResolvedValue([{ unit: "mmol/L" }] as never);
      const target = resolvedBand("mmol/L", { low: 3.9, high: 10 }, "Condition-based target");
      vi.spyOn(api, "getMeasurementsSummary").mockImplementation((_family, opts) => {
        const url = new URL("http://test/measurements/summary");
        for (const [k, v] of Object.entries(opts as Record<string, unknown>)) if (v != null) url.searchParams.set(k, String(v));
        const [row] = summaryResponseFor(url, { blood_glucose: target });
        return Promise.resolve([{ ...row, n: 5, analytics_tier: "full",
          percentages: { below: 0, within: 75, above: 25, denominator: 3600, denominator_unit: "seconds" } }] as never);
      });
      mount(inApp(tile({ id: "g", kind: "glucose" })), () => {});
      expect(await screen.findByText("Condition-based target 70.3–180.2 mg/dL")).toBeTruthy();
    } finally {
      setUserMeasurementPrefs(null, null);
    }
  });

  it("shows a failed glucose probe as unavailable with retry", async () => {
    vi.spyOn(api, "listMeasurements").mockRejectedValue(new NetworkError());
    mount(inApp(tile({ id: "g", kind: "glucose" })), () => {});
    expect(await screen.findByText("Couldn't load this tile")).toBeTruthy();
    expect(screen.queryByText("No glucose readings recorded yet.")).toBeNull();
  });

  it("shows a failed food read as unavailable with retry", async () => {
    vi.spyOn(api, "listFoodEntries").mockRejectedValue(new NetworkError());
    mount(inApp(tile({ id: "c", kind: "carbs" })), () => {});
    expect(await screen.findByText("Couldn't load this tile")).toBeTruthy();
    expect(screen.queryByText("Not enough days of carbs logged yet.")).toBeNull();
  });

  it("requests dated episodes only inside the chosen historical window", async () => {
    const read = vi.spyOn(api, "listEpisodes").mockResolvedValue(historyPageOf([]));
    mount(inApp(tile({ id: "e", kind: "episodes", kinds: [], window: { preset: null, start: "2026-08-01", end: "2026-08-07" } })), () => {});
    await screen.findByText("No episodes in this window.");
    expect(read).toHaveBeenCalledWith("fam_demo", expect.objectContaining({ start: "2026-08-01", end: "2026-08-07" }), expect.objectContaining({ cursor: null }));
  });

  it("requests the selected carbohydrate period instead of a fixed fortnight", async () => {
    const read = vi.spyOn(api, "listFoodEntries").mockResolvedValue(historyPageOf([]));
    mount(inApp(tile({ id: "c", kind: "carbs", window: { preset: null, start: "2026-08-01", end: "2026-08-07" } })), () => {});
    await screen.findByText("Not enough days of carbs logged yet.");
    expect(read).toHaveBeenCalledWith("fam_demo", member.id, "2026-08-01", "2026-08-07", expect.objectContaining({ cursor: null }));
  });

  it("names the fixed periods of analyses whose APIs cannot accept historical bounds", () => {
    mount(<>{inApp(tile({ id: "t", kind: "triggers", pack: "migraine" }))}{inApp(tile({ id: "s", kind: "stand_test" }))}</>, (qc) => {
      qc.setQueryData(["condition-pack-catalog", "fam_demo"], { packs: [] });
      qc.setQueryData(["trigger-analysis", "fam_demo", member.id, "migraine"], null);
      qc.setQueryData(["orthostatic-summary", "fam_demo", member.id], null);
    });
    expect(screen.getByText(/Trigger analysis uses the last 180 days/)).toBeTruthy();
    expect(screen.getByText(/Stand-test summary uses all recorded tests/)).toBeTruthy();
  });

  it("maps kinds to the feature flags that gate them", () => {
    expect(tileKindFlag("triggers")).toBe("trigger_finder");
    expect(tileKindFlag("mood")).toBe("journal");
    expect(tileKindFlag("documents")).toBe("documents");
    expect(tileKindFlag("stat")).toBeNull();
  });
});

import {setUserTimeZone} from "@/lib/utils";
import { historyPageOf } from "@/lib/historyPage";
beforeEach(() => setUserTimeZone("UTC"));
afterEach(() => setUserTimeZone(undefined));
