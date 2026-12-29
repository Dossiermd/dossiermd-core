import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { formatDate } from "@/lib/utils";
import { deliverFixtureArchive, fixtureBoot, resetArchive } from "~/test/archive";
import { ingest } from "~/data/loader";
import { FIXTURES, THEO } from "~/test/fixtures";
import { renderSection, showMember } from "~/test/render";
import { ConditionRedirect, HubsIndex, HubView } from "./Hubs";
import registry from "../../../tests/fixtures/measurement_registry_v1.json";
import type { TileResult } from "@/lib/hubTypes";
import type { SeriesBand } from "@/lib/types";
import { bandFixture, summaryFixture } from "@/components/measurementSummary.fixtures";
import { clinicalPolicyMetadata } from "~/test/clinical";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
  vi.useRealTimers();
});

const HUB = "r:0a0b0101-0000-4000-8000-000000000101:0";
const ASTHMA = FIXTURES.records[0].id;
const index = () => renderSection(<HubsIndex />, { route: "/hubs" });
const hub = (id: string) => renderSection(<HubView />, { route: `/hubs/${encodeURIComponent(id)}`, path: "/hubs/:hubId" });

/** A COMPLETE summary snapshot (versions, tier, estimates, egress target) unless `legacy`,
 *  a pre-policy export the viewer must show as unavailable rather than re-derive. */
function glucoseSnapshots(unit = "mmol/L", mean = 7, bands: SeriesBand[] = [],
  { legacy = false, within }: { legacy?: boolean; within?: number } = {}) {
  const policy = legacy ? {} : {
    policy_version: 1, canonical_version: 1, complete: true, analytics_tier: "full" as const, analytics_count: 10,
    glucose_estimates: { gmi_percent: 6.3, cv_population_percent: 20 },
    resolved_range: { unit, low: 3.9, high: 10, target: null, value2_low: null, value2_high: null,
      states: { low: "available", high: "available", target: "absent", value2_low: "absent", value2_high: "absent" },
      sources: { low: "shared", high: "shared", target: "none", value2_low: "none", value2_high: "none" },
      lo_inclusive: true, hi_inclusive: true, lo2_inclusive: true, hi2_inclusive: true, label: "Shared target" },
    ...(within == null ? {} : { range_method: "per_reading",
      percentages: { below: 0, within, above: 100 - within, denominator: 10, denominator_unit: "readings" } }),
  };
  return FIXTURES.hub_data.map(row => ({ ...row,
    hub: { ...row.hub, tiles: [...row.hub.tiles, { id: "glucose", kind: "glucose" as const, width: "full" as const, height: "tall" as const }] },
    data: { ...row.data, tiles: [...row.data.tiles, {
      tile_id: "glucose", kind: "glucose", status: "ok", window: row.data.window,
      glucose_summary: { ...summaryFixture({ metric_type: "blood_glucose", custom_metric: null, n: 10,
        start: row.data.window.start, end: row.data.window.end,
        unit, mean, min: 4, max: 12, first: 6, last: 7, sd_population: 1.4, mixed_units: false,
        bands, profile: [], ...policy }), n_total: 10, excluded_unconvertible: 0 },
    } as TileResult] },
  }));
}

describe("the hub index", () => {
  it("lists the archive's hubs, each linking by its encoded id", () => {
    deliverFixtureArchive();
    index();
    const link = screen.getByRole("link", { name: /Asthma/ });
    expect(link.getAttribute("href")).toBe(`/hubs/${encodeURIComponent(HUB)}`);
  });

  it("names hubs that were hidden in the app without opening them", () => {
    deliverFixtureArchive();
    index();
    expect(screen.getByText("Hidden in the app")).toBeTruthy();
    expect(screen.getByText(/Old migraine hub/)).toBeTruthy();
    expect(screen.queryByRole("link", { name: /Old migraine hub/ })).toBeNull();
  });

  it("shows only the selected person's", () => {
    deliverFixtureArchive();
    showMember(THEO);
    index();
    expect(screen.getByText("No saved dashboards in this archive.")).toBeTruthy();
  });

  it("says so plainly when the archive holds none", () => {
    deliverFixtureArchive({}, ["hub_data", "hubs"]);
    index();
    expect(screen.getByText("No saved dashboards in this archive.")).toBeTruthy();
    expect(screen.getByText("Saved dashboards as they were when this archive was made.")).toBeTruthy();
    expect(screen.queryByText(/each condition the app recognised/)).toBeNull();
  });

  it.each(["loading", "missing", "error"] as const)("does not describe %s archive data as empty", (state) => {
    const boot = fixtureBoot();
    if (state === "missing") boot.datasets = boot.datasets.filter((d) => d.key !== "hub_data");
    ingest(["boot", 0, boot]);
    index();
    if (state === "error") {
      const script = document.querySelector("script[src*='hub_data']")!;
      fireEvent.error(script);
    }
    expect(screen.queryByText("No saved dashboards in this archive.")).toBeNull();
    expect(screen.getByText(state === "loading" ? "Loading hubs…" : "These saved dashboards couldn't be loaded.")).toBeTruthy();
  });
});

describe("one hub", () => {
  it("shows a pre-policy glucose snapshot as unavailable, never re-banded from its bands", () => {
    deliverFixtureArchive({}, ["hub_data"]);
    ingest(["hub_data", 0, { rows: glucoseSnapshots("mmol/L", 15, [
      bandFixture({ count: 0 }), bandFixture({ count: 0 }), bandFixture({ count: 10 }),
    ], { legacy: true }) }]);
    hub(HUB);
    expect(screen.getByText("Measurement summary unavailable.")).toBeTruthy();
    expect(screen.queryByText("GMI")).toBeNull();
    expect(screen.getByText("66.5 kg")).toBeTruthy();
  });
  it("renders zero in target from an exported complete high-glucose snapshot", () => {
    deliverFixtureArchive({}, ["hub_data"]);
    ingest(["hub_data", 0, { rows: glucoseSnapshots("mmol/L", 15,
      [0, 0, 0, 0, 10].map(count => bandFixture({ count })), { within: 0 },
    ) }]);
    hub(HUB);
    expect(screen.getByText((_, node) => node?.tagName === "P" && node.textContent === "0% in target")).toBeTruthy();
  });
  it("withholds glucose arithmetic for registry99 while preserving exported stats, notes and windows", () => {
    const boot = fixtureBoot();
    deliverFixtureArchive({ manifest: { ...boot.manifest, schema_version: 4,
      measurement_units: { ...registry, registry_version: 99 } } }, ["hub_data"]);
    ingest(["hub_data",0,{ rows: glucoseSnapshots() }]);
    hub(HUB);
    expect(screen.queryByText("GMI")).toBeNull();
    expect(screen.queryByText("Variability")).toBeNull();
    expect(screen.getByText("This tile couldn't be loaded.")).toBeTruthy();
    expect(screen.getByText("66.5 kg")).toBeTruthy();
    expect(screen.getByText("Ask about the new inhaler.")).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: "30D" }));
    expect(screen.getByText(new RegExp(formatDate("2026-06-21T09:15:00+00:00")))).toBeTruthy();
    expect(screen.queryByText("GMI")).toBeNull();
  });
  it.each(["manifest", "boot"])("withholds glucose verdicts for future policy metadata in %s", where => {
    const boot = fixtureBoot();
    deliverFixtureArchive({ manifest: { ...boot.manifest, schema_version: 4, measurement_units: registry,
      ...(where === "manifest" ? { measurement_policy_version: 99 } : {}) },
      ...(where === "boot" ? { measurement_policy_version: 99 } : {}) }, ["hub_data"]);
    ingest(["hub_data",0,{ rows: glucoseSnapshots() }]);
    hub(HUB);
    expect(screen.queryByText("GMI")).toBeNull();
    expect(screen.queryByText("Variability")).toBeNull();
    expect(screen.getByText("This tile couldn't be loaded.")).toBeTruthy();
    expect(screen.getByText("66.5 kg")).toBeTruthy();
  });
  it("refuses schema4 glucose summaries outside the exported canonical unit", () => {
    const boot = fixtureBoot();
    deliverFixtureArchive({ manifest: { ...boot.manifest, schema_version: 4, measurement_units: registry } }, ["hub_data"]);
    ingest(["hub_data",0,{ rows: glucoseSnapshots("mg/dL", 126.1274) }]);
    hub(HUB);
    expect(screen.queryByText("GMI")).toBeNull();
    expect(screen.getByText("This tile couldn't be loaded.")).toBeTruthy();
    expect(screen.getByText("66.5 kg")).toBeTruthy();
  });
  it.each(["schema4", "legacy-bundled", "legacy-no-descriptor"])("keeps checked glucose snapshots readable: %s", variant => {
    const boot = fixtureBoot();
    deliverFixtureArchive({ manifest: { ...boot.manifest, schema_version: variant === "schema4" ? 4 : 3,
      ...(variant === "legacy-no-descriptor" ? {} : { measurement_units: registry }) } }, ["hub_data"]);
    ingest(["hub_data",0,{ rows: glucoseSnapshots() }]);
    hub(HUB);
    expect(screen.getByText("GMI")).toBeTruthy();
    expect(screen.getByText("Variability")).toBeTruthy();
    expect(screen.getByText("7.0")).toBeTruthy();
  });
  it("shows a US archive's glucose tile in mg/dL, the unit its Measurements section reads ([hubs][units])", () => {
    const boot = fixtureBoot();
    const ctx = boot.viewer_context!;
    deliverFixtureArchive({ manifest: { ...boot.manifest, schema_version: 4, measurement_units: registry },
      viewer_context: { ...ctx, user: { ...ctx.user, country: "US" } } }, ["hub_data"]);
    ingest(["hub_data", 0, { rows: glucoseSnapshots() }]);
    hub(HUB);
    // The canonical 7.0 mmol/L snapshot, projected once: 7.0 × 18.0182.
    const avg = screen.getByText("Avg glucose").parentElement!;
    expect(avg.textContent).toContain("126.1");
    expect(avg.textContent).toContain("mg/dL");
    expect(screen.queryByText("7.0")).toBeNull();
  });
  it("reads the exported version-1 policy metadata and keeps glucose readable", () => {
    const boot = fixtureBoot();
    const meta = clinicalPolicyMetadata();
    deliverFixtureArchive({ manifest: { ...boot.manifest, schema_version: 6, measurement_units: registry, ...meta }, ...meta }, ["hub_data"]);
    ingest(["hub_data", 0, { rows: glucoseSnapshots() }]);
    hub(HUB);
    expect(screen.getByText("GMI")).toBeTruthy();
    expect(screen.getByText("7.0")).toBeTruthy();
  });
  it("offers the 14D window only when the archive saved it", () => {
    deliverFixtureArchive({}, ["hub_data"]);
    ingest(["hub_data", 0, { rows: FIXTURES.hub_data }]);
    hub(HUB);
    expect(screen.queryByRole("tab", { name: "14D" })).toBeNull();
    cleanup();
    resetArchive();
    deliverFixtureArchive({}, ["hub_data"]);
    const fourteen = FIXTURES.hub_data.filter((r) => r.window === "30d").map((r) => ({ ...r, window: "14d" as const }));
    ingest(["hub_data", 0, { rows: [...FIXTURES.hub_data, ...fourteen] }]);
    hub(HUB);
    fireEvent.click(screen.getByRole("tab", { name: "14D" }));
    expect(screen.getByRole("tab", { name: "14D" }).getAttribute("aria-selected")).toBe("true");
  });
  it("keeps a nonfinite supported glucose snapshot unavailable", () => {
    const boot = fixtureBoot();
    deliverFixtureArchive({ manifest: { ...boot.manifest, schema_version: 4, measurement_units: registry } }, ["hub_data"]);
    ingest(["hub_data",0,{ rows: glucoseSnapshots("mmol/L", Infinity) }]);
    hub(HUB);
    expect(screen.queryByText("GMI")).toBeNull();
    expect(screen.queryByText("Variability")).toBeNull();
    expect(screen.getByText("Measurement summary unavailable.")).toBeTruthy();
  });
  it("keeps the exported unit and window and never reconstructs a corrupt snapshot", () => {
    const snapshots = FIXTURES.hub_data.map(row => ({ ...row, data: { ...row.data,
      tiles: row.data.tiles.map(tile => tile.kind === "stat" || tile.kind === "chart" ? { ...tile, status: "unavailable", reason: "internal_error", series: null, stat: null } : tile),
    } }));
    deliverFixtureArchive({}, ["hub_data"]);
    ingest(["hub_data",0,{ rows: snapshots }]);
    hub(HUB);
    expect(screen.queryByText("66.5 kg")).toBeNull();
    expect(screen.getAllByText(/unavailable|couldn.t/i).length).toBeGreaterThan(0);
    expect(document.head.querySelector("script[src^='viewer/data/measurements-']")).toBeNull();
    fireEvent.click(screen.getByRole("tab", { name: "30D" }));
    expect(screen.getByText(new RegExp(formatDate("2026-06-21T09:15:00+00:00")))).toBeTruthy();
  });
  it("renders the resolver's empty adherence response as unavailable analysis", () => {
    const snapshots = FIXTURES.hub_data.map((row) => ({
      ...row,
      hub: { ...row.hub, tiles: [{ id: "a", kind: "adherence" as const, height: "tall" as const, width: "full" as const, supplement_ids: [] }] },
      data: { ...row.data, tiles: [{ tile_id: "a", kind: "adherence" as const, status: "empty" as const, window: row.data.window, supplements: [], intakes: [] }] },
    }));
    ingest(["boot", 0, fixtureBoot()]);
    for (const [key, rows] of Object.entries(FIXTURES)) {
      if (rows.length) ingest([key, 0, { rows: key === "hub_data" ? snapshots : rows }]);
    }
    const { container } = hub(HUB);
    expect(screen.getByText("No schedule to measure against")).toBeTruthy();
    const cell = container.querySelector("[data-tile-id='a']")!;
    expect(cell.getAttribute("data-presentation")).toBe("unavailable");
    expect(cell.className).not.toContain("min-h-[28rem]");
    expect(screen.queryByText("No data in this window yet.")).toBeNull();
  });
  it.each([false, true])("renders compact archived empty tiles or a zero-tile layout (%s), without write actions", (zeroTiles) => {
    const snapshots = FIXTURES.hub_data.map((row) => ({
      ...row,
      hub: { ...row.hub, tiles: zeroTiles ? [] : [{ id: "i", kind: "insulin" as const, height: "tall" as const, width: "full" as const }] },
      data: { ...row.data, tiles: zeroTiles ? [] : [{ tile_id: "i", kind: "insulin" as const, status: "ok" as const, window: row.data.window, doses: [] }] },
    }));
    ingest(["boot", 0, fixtureBoot()]);
    for (const [key, rows] of Object.entries(FIXTURES)) {
      if (rows.length) ingest([key, 0, { rows: key === "hub_data" ? snapshots : rows }]);
    }
    const { container } = hub(HUB);
    expect(screen.getByText(zeroTiles ? "This hub has no tiles yet" : "No insulin doses recorded in this period.")).toBeTruthy();
    if (!zeroTiles) {
      const cell = container.querySelector("[data-tile-id='i']")!;
      expect(cell.getAttribute("data-presentation")).toBe("empty");
      expect(cell.className).not.toContain("min-h-[28rem]");
    }
    expect(screen.queryByRole("button", { name: /Record insulin|Add your first tile|Customize/ })).toBeNull();
  });
  it("keeps archived low lab stat/compare tiles visible and accessible", () => {
    const snapshots = FIXTURES.hub_data.map((row) => ({
      ...row,
      hub: { ...row.hub, tiles: [
        { id: "s", kind: "stat" as const, title: "Latest PSA", ref: { domain: "lab" as const, key: "psa" }, stat: "latest" as const, compare: "none" as const, width: "half" as const, height: "short" as const },
        { id: "c", kind: "compare" as const, refs: [{ domain: "lab" as const, key: "psa" }], stat: "mean" as const, mode: "previous_period" as const, width: "half" as const, height: "short" as const },
      ] },
      data: { ...row.data, tiles: [
        { tile_id: "s", kind: "stat" as const, status: "ok" as const, window: row.data.window, stat: { stat: "latest" as const, value: 0.004, unit: "ng/mL", n: 5 } },
        { tile_id: "c", kind: "compare" as const, status: "ok" as const, window: row.data.window, compare: { stat: "mean" as const, window_a: row.data.window, window_b: row.data.window, rows: [
          { ref: { domain: "lab" as const, key: "psa" }, label: "PSA", a: 0.004, b: 0.002, a_n: 5, b_n: 5, unit: "ng/mL", withheld: false },
        ] } },
      ] },
    }));
    ingest(["boot", 0, fixtureBoot()]);
    for (const [key, rows] of Object.entries(FIXTURES)) {
      if (rows.length) ingest([key, 0, { rows: key === "hub_data" ? snapshots : rows }]);
    }
    hub(HUB);
    expect(screen.getByText("0.004 ng/mL")).toBeTruthy();
    expect(screen.getByRole("group", { name: "Latest PSA: 0.004 ng/mL" })).toBeTruthy();
    expect(screen.getByText("0.004 ng/mL · n = 5")).toBeTruthy();
    expect(screen.getByRole("img", { name: "PSA: before 0.004 ng/mL (5 readings), after 0.002 ng/mL (5 readings)" })).toBeTruthy();
  });
  it("keeps screening status anchored to the export when opened years later", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2030-07-21T09:15:00Z"));
    const snapshots = FIXTURES.hub_data.map((row) => ({
      ...row,
      hub: { ...row.hub, tiles: [{ id: "screen", kind: "screening" as const, width: "half" as const, height: "short" as const, keys: ["diabetic_eye_screening"] }] },
      data: { ...row.data, tiles: [{ tile_id: "screen", kind: "screening" as const, status: "ok" as const, window: row.data.window, events: [{ id: "eye", member_id: row.hub.member_id, event_type: "screening", title: "Diabetic eye screening", screening_key: "diabetic_eye_screening", status: "completed", scheduled_for: "2026-04-01", completed_on: "2026-04-01" }] }] },
    }));
    ingest(["boot", 0, fixtureBoot()]);
    for (const [key, rows] of Object.entries(FIXTURES)) {
      if (rows.length) ingest([key, 0, { rows: key === "hub_data" ? snapshots : rows }]);
    }
    hub(HUB);
    expect(screen.getByText("Up to date")).toBeTruthy();
    expect(screen.queryByText("Overdue")).toBeNull();
  });
  it("renders the app's own tiles over the default 90-day window", () => {
    deliverFixtureArchive();
    hub(HUB);
    expect(screen.getByRole("heading", { name: "Asthma", level: 1 })).toBeTruthy();
    expect(screen.getByText("66.5 kg")).toBeTruthy();
    expect(screen.getByText("Ask about the new inhaler.")).toBeTruthy();
    expect(screen.getByText("Not enough overlapping days yet — 10 of 14.")).toBeTruthy();
    expect(screen.getByRole("tab", { name: "90D", selected: true })).toBeTruthy();
  });

  it("switches between the four windows the exporter resolved", () => {
    deliverFixtureArchive();
    hub(HUB);
    fireEvent.click(screen.getByRole("tab", { name: "30D" }));
    expect(screen.getByText(new RegExp(formatDate("2026-06-21T09:15:00+00:00")))).toBeTruthy();
  });

  it("opens a record's first hub from a star saved before hubs", () => {
    deliverFixtureArchive();
    hub(ASTHMA);
    expect(screen.getByRole("heading", { name: "Asthma", level: 1 })).toBeTruthy();
  });

  it("sends the old /condition address to the hub route", () => {
    deliverFixtureArchive();
    renderSection(<ConditionRedirect />, { route: `/condition/${ASTHMA}`, path: "/condition/:id" });
    expect(screen.getByTestId("route").textContent).toBe(`/hubs/${ASTHMA}`);
  });
});


it.each([true, undefined])("reads a restricted or legacy orphaned layout (%s)", (inherited) => {
  const snapshots = FIXTURES.hub_data.map((row) => ({ ...row,
    hub: { ...row.hub, record_id: null, inherited_private: inherited,
      tiles: [{ id: "private-note", kind: "note", text: "Preserved layout note" }] },
    data: { ...row.data, tiles: [{ tile_id: "private-note", kind: "note", status: "ok", window: row.data.window }] },
  }));
  ingest(["boot", 0, fixtureBoot()]);
  for (const [key, rows] of Object.entries(FIXTURES)) {
    if (rows.length) ingest([key, 0, { rows: key === "hub_data" ? snapshots : rows }]);
  }
  hub(HUB);
  expect(screen.getByText("Private-source layout")).toBeTruthy();
  expect(screen.getByText("Preserved layout note")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Share|Create link/ })).toBeNull();
});
