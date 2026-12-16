import { act, cleanup, fireEvent, screen } from "@testing-library/react";
import { clearUserFormatPreferences, setUserFormatPreferences } from "@/lib/utils";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ingest } from "~/data/loader";
import { deliverFixtureArchive, fixtureBoot, resetArchive } from "~/test/archive";
import registry from "../../../tests/fixtures/measurement_registry_v1.json";
import { FIXTURES, MAYA, THEO } from "~/test/fixtures";
import { renderSection, showMember } from "~/test/render";
import { Sleep } from "./Sleep";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
  clearUserFormatPreferences();
});

const show = () => renderSection(<Sleep />, { route: "/sleep" });

/** Did anything inject a shard script for this dataset? */
function requested(key: string): boolean {
  return document.head.querySelector(`script[src^='viewer/data/${key}-']`) != null;
}

/** The "Nights" STAT TILE as "<value><label>" — the section heading shares its name, so the
 *  tile is the one that is a paragraph. */
function nightsTile(): string | undefined {
  const label = screen.getAllByText("Nights").find((el) => el.tagName === "P");
  return label?.closest("div")?.textContent ?? undefined;
}

const [FIRST_NIGHT] = FIXTURES.sleep_entries;

it.each([3,4])("overnight_samples_and_resp_average_are_canonical (schema %i)", schema => {
  const boot = fixtureBoot();
  deliverFixtureArchive({ ...boot, manifest: { ...boot.manifest, schema_version: schema, measurement_units: registry } });
  const base = FIXTURES.measurements[0];
  const sensors = Array.from({ length: 12 }, (_, i) => ({ ...base, id: `sensor-${i}`, member_id: MAYA,
    metric_type: "oxygen_saturation", measured_at: new Date(Date.UTC(2026,6,18,23,0)+i*30*60_000).toISOString(),
    unit: i%2 ? "percent" : "%", value: 96, canonical_value: 96, canonical_value2: null,
    canonical_unit: "%", canonical_status: "ready", canonical_version: 1,
  }));
  const at = sensors[0].measured_at;
  const respiration = [
    { ...sensors[0], id: "resp-12", metric_type: "respiratory_rate", measured_at: at, unit: "/min", value: 12, canonical_value: 12, canonical_unit: "/min" },
    { ...sensors[0], id: "resp-18", metric_type: "respiratory_rate", measured_at: at, unit: "", value: 18, canonical_value: 18, canonical_unit: "/min" },
    { ...sensors[0], id: "resp-excluded", metric_type: "respiratory_rate", measured_at: at, unit: "cups", value: 999, canonical_value: null, canonical_unit: null, canonical_status: "unconvertible" },
  ];
  ingest(["measurements",0,{ rows: [...sensors, ...respiration] }]);
  show();
  fireEvent.click(screen.getByRole("button", { name: "18/07/2026" }));
  expect(screen.getByText(/Respiratory rate: 15 \/min/)).toBeTruthy();
  expect(screen.getByText(/1 reading excluded from calculations/)).toBeTruthy();
  cleanup();
  ingest(["measurements",0,{ rows: sensors.map(m => ({ ...m, unit: "fraction", canonical_value: null, canonical_status: "unconvertible" })) }]);
  show();
  fireEvent.click(screen.getByRole("button", { name: "18/07/2026" }));
  expect(screen.queryByText(/^\d+\/100$/)).toBeNull();
  expect(screen.getByText(/Corroboration unavailable/)).toBeTruthy();
});

it("withholds a stage-only score when every recorded corroborating sensor needs review", () => {
  deliverFixtureArchive({}, ["sleep_entries"]);
  ingest(["sleep_entries",0,{ rows: [{ ...FIRST_NIGHT, stages: [{ stage: "deep", start: FIRST_NIGHT.sleep_start, end: FIRST_NIGHT.sleep_end }] }] }]);
  ingest(["measurements",0,{ rows: Array.from({length:12}, (_,i) => ({ ...FIXTURES.measurements[0],
    id: `rejected-${i}`, member_id: MAYA, metric_type: i%2 ? "heart_rate" : "oxygen_saturation",
    unit: i%2 ? "Hz" : "fraction", value: i%2 ? 60 : 96,
    measured_at: new Date(Date.UTC(2026,6,18,23,0)+i*20*60_000).toISOString(),
  })) }]);
  show();
  fireEvent.click(screen.getByRole("button", {name:"18/07/2026"}));
  expect(screen.queryByText(/^\d+\/100$/)).toBeNull();
  expect(screen.getByText(/Corroboration unavailable/)).toBeTruthy();
});

describe("sleep", () => {
  it("formats a computed schedule clock without changing the storage-clock arithmetic", () => {
    deliverFixtureArchive({}, ["sleep_entries"]);
    ingest(["sleep_entries", 0, { rows: [18, 19, 20].map(day => ({ ...FIRST_NIGHT,
      id: `timed-${day}`, night_of: `2026-07-${day}`, sleep_start: `2026-07-${day}T22:40:00Z`,
      sleep_end: `2026-07-${day + 1}T06:20:00Z`,
    })) }]);
    show();
    act(() => setUserFormatPreferences({ country: "US", timezone: "UTC" }));
    expect(screen.getByText("10:40 PM")).toBeTruthy();
    expect(screen.getByText("6:20 AM")).toBeTruthy();
    act(() => setUserFormatPreferences({ country: "GB", timezone: "UTC" }));
    expect(screen.getByText("22:40")).toBeTruthy();
    expect(screen.getByText("06:20")).toBeTruthy();
  });
  it("summarises the window with the app's own averages", () => {
    deliverFixtureArchive();
    show();
    // 460 + 410 + 480 over three nights = 450 min = "7h 30m", via `summarise`/`fmtDuration`.
    expect(screen.getByText("7h 30m")).toBeTruthy();
    expect(screen.getByText("4.0/5")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Nights" })).toBeTruthy();
  });

  it("counts the window back from the archive's newest night, not from today", () => {
    // `sleepWindow` counts calendar days from an anchor day. Anchored on "today" — its default,
    // and what the live app wants — every night of this July 2026 fixture falls outside a
    // 30-night window the moment the archive is a month old.
    deliverFixtureArchive();
    show();
    expect(nightsTile()).toBe("3Nights");
  });

  it("counts a night logged twice as one night", () => {
    // A wearable syncing a night that was already typed in must not read as two nights —
    // `summarise` counts DISTINCT `night_of`, and this is what pins it here.
    deliverFixtureArchive({}, ["sleep_entries"]);
    ingest([
      "sleep_entries",
      0,
      {
        rows: [FIRST_NIGHT, { ...FIRST_NIGHT, id: "aa000000-0000-4000-8000-0000000000f2" }],
      },
    ]);
    show();
    expect(nightsTile()).toBe("1Nights");
  });

  it("titles both axes of the trend chart", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText("Asleep time (hours)")).toBeTruthy();
    expect(screen.getByText("Night")).toBeTruthy();
  });

  it("switches the plotted metric", () => {
    deliverFixtureArchive();
    show();
    fireEvent.click(screen.getByRole("tab", { name: "Quality" }));
    expect(screen.getByText("Quality (1–5)")).toBeTruthy();
  });

  it("names the source in words, and leaves a typed-in night unlabelled", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getAllByText("Device")).toHaveLength(2);
    expect(screen.queryByText("device")).toBeNull();
    const manual = screen.getByRole("button", { name: "20/07/2026" }).closest("tr");
    expect(manual?.textContent).not.toContain("manual");
    expect(manual?.textContent).toContain("—");
  });

  it("reads no readings until a night is opened", () => {
    deliverFixtureArchive();
    show();
    // The nights list is a summary; pulling overnight heart rate to draw it would defeat the
    // whole shard economy.
    expect(requested("measurements")).toBe(false);
    // Dates render in the archive's own format (`formatDate`) — country CH → DMY, independent of jsdom.
    fireEvent.click(screen.getByRole("button", { name: "18/07/2026" }));
    expect(requested("measurements")).toBe(true);
    // The fixture carries no overnight sensors, and the page says so rather than inventing one.
    expect(screen.getByText(/nothing to corroborate the recorded quality with/)).toBeTruthy();
  });

  it("scores overnight sensors only for a night a wearable recorded", () => {
    // A typed-in night can carry clock times too. The live app gates the sensor read on
    // `device`/`health_app`, so those times must not turn into a "sensor" score here either —
    // and nothing is read off disk for it.
    deliverFixtureArchive({}, ["sleep_entries"]);
    ingest([
      "sleep_entries",
      0,
      {
        rows: [
          { ...FIRST_NIGHT, id: "aa000000-0000-4000-8000-0000000000f3", source: "manual" },
        ],
      },
    ]);
    show();
    fireEvent.click(screen.getByRole("button", { name: "18/07/2026" }));
    expect(screen.getByText(/logged by hand rather than recorded by a wearable/)).toBeTruthy();
    expect(requested("measurements")).toBe(false);
  });

  it("carries the disclaimer, the coverage caveat and the blood-oxygen note", () => {
    // 12 SpO2 readings inside the first night, two of them desaturated: one sensor, so the
    // score is `partial`, and enough time below 90% to raise `concern`.
    deliverFixtureArchive();
    ingest([
      "measurements",
      1,
      {
        rows: Array.from({ length: 12 }, (_, i) => ({
          ...FIXTURES.measurements[0],
          id: `0a0b2000-0000-4000-8000-0000000020${String(i).padStart(2, "0")}`,
          member_id: MAYA,
          metric_type: "oxygen_saturation",
          unit: "%",
          measured_at: new Date(
            Date.UTC(2026, 6, 18, 23, 0) + i * 30 * 60_000,
          ).toISOString(),
          value: i < 2 ? 88 : 96,
        })),
      },
    ]);
    show();
    fireEvent.click(screen.getByRole("button", { name: "18/07/2026" }));
    // The headline is the app's own, so it hedges for a one-sensor night instead of claiming
    // "strong recovery signals" off a single signal.
    expect(screen.getByText(/^\d+\/100$/)).toBeTruthy();
    expect(screen.getByText(/based on SpO2 only/)).toBeTruthy();
    expect(screen.getByText(/30% of the overnight sensor set was recorded/)).toBeTruthy();
    // The two lines the viewer used to drop.
    expect(screen.getByText(/A wellness estimate, not a diagnosis/)).toBeTruthy();
    expect(screen.getByText(/Blood-oxygen dipped below 90% for part of the night/)).toBeTruthy();
  });

  it("says so plainly when the archive holds none", () => {
    deliverFixtureArchive({}, ["sleep_entries"]);
    show();
    expect(screen.getByText("No sleep in this archive")).toBeTruthy();
  });

  it("shows only the selected person's", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.getByText("No sleep in this archive")).toBeTruthy();
  });
});

it("shows the recorded provider using measurement provenance wording", () => {
  deliverFixtureArchive({}, ["sleep_entries"]);
  ingest(["sleep_entries", 0, { rows: [{ ...FIRST_NIGHT, source: "device", source_app: "Oura" }] }]);
  show();
  expect(screen.getByText("Device · Oura")).toBeTruthy();
});

it("a typed-in night shows no provider even when it carries a source_app", () => {
  deliverFixtureArchive({}, ["sleep_entries"]);
  ingest(["sleep_entries", 0, { rows: [{ ...FIRST_NIGHT, source: "manual", source_app: "Oura" }] }]);
  show();
  expect(screen.queryByText(/Oura/)).toBeNull();
  expect(screen.getAllByText("—").length).toBeGreaterThan(0);
});

it("renders an old archive as time in bed and labels its preserved legacy total",()=>{
 deliverFixtureArchive({},["sleep_entries"]);
 ingest(["sleep_entries",0,{rows:[{...FIRST_NIGHT,duration_basis:undefined,duration_min:480,
 sleep_start:"2026-07-01T23:00:00Z",sleep_end:"2026-07-02T07:00:00Z"}]}]);show();
 expect(screen.getByText("Time in bed — asleep time not recorded")).toBeTruthy();
 expect(screen.getByText("8h")).toBeTruthy();
 fireEvent.click(screen.getByRole("button",{name:"18/07/2026"}));
 expect(screen.getByText("Earlier recorded total 8h")).toBeTruthy();
 expect(screen.getByText("Time asleep isn't known from bed and wake times alone.")).toBeTruthy();
 expect(FIRST_NIGHT.duration_min).toBe(460);
});

it("keeps the manual fallback chart and observations without loading sensor shards", () => {
  deliverFixtureArchive({}, ["sleep_entries"]);
  ingest(["sleep_entries", 0, { rows: [{ ...FIRST_NIGHT, source: "manual", duration_basis: undefined,
    duration_min: 480, sleep_start: "2026-07-01T23:00:00Z", sleep_end: "2026-07-02T07:00:00Z",
    latency_min: 60, awakenings: 4 }] }]);
  show();
  expect(screen.getByText("Time in bed — asleep time not recorded")).toBeTruthy();
  expect(screen.getByText("Time in bed (hours)")).toBeTruthy();
  expect(screen.getByText("0 eligible asleep nights · 1 timed nights")).toBeTruthy();
  expect(nightsTile()).toBe("1Nights");
  fireEvent.click(screen.getByRole("button", { name: "18/07/2026" }));
  expect(screen.getByText("Time asleep isn't known from bed and wake times alone.")).toBeTruthy();
  expect(screen.queryByText(/100%/)).toBeNull();
  expect(requested("measurements")).toBe(false);
});

it("retains device stages and truthful efficiency", () => {
  deliverFixtureArchive({}, ["sleep_entries"]);
  ingest(["sleep_entries", 0, { rows: [{ ...FIRST_NIGHT, duration_basis: "device", duration_min: 420,
    sleep_start: "2026-07-17T23:00:00Z", sleep_end: "2026-07-18T07:00:00Z", stages: [
      { stage: "awake", start: "2026-07-17T23:00:00Z", end: "2026-07-18T00:00:00Z" },
      { stage: "light", start: "2026-07-18T00:00:00Z", end: "2026-07-18T07:00:00Z" },
    ] }] }]);
  show();
  fireEvent.click(screen.getByRole("button", { name: "18/07/2026" }));
  expect(screen.getByText("87.5% sleep efficiency")).toBeTruthy();
  expect(screen.getByRole("img", { name: /sleep stages/i })).toBeTruthy();
});
