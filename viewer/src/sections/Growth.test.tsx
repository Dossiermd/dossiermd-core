import { cleanup, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as series from "~/data/series";
import { ingest } from "~/data/loader";
import { deliverFixtureArchive, deliverCanonicalFixtureArchive, resetArchive } from "~/test/archive";
import { FIXTURES, MAYA, THEO } from "~/test/fixtures";
import { renderSection, showMember } from "~/test/render";
import { Growth } from "./Growth";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

const show = () => renderSection(<Growth />, { route: "/growth" });

/** Did anything inject a shard script for this dataset? */
function requested(key: string): boolean {
  return document.head.querySelector(`script[src^='viewer/data/${key}-']`) != null;
}

describe("growth", () => {
  it("plots a child's weight and length against the reference curves", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.getByRole("heading", { name: "Weight-for-age" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Length/height-for-age" })).toBeTruthy();
    // Theo's readings sit on the WHO 50th centile at 12, 18 and 24 months.
    expect(screen.getAllByText("50th percentile").length).toBeGreaterThan(1);
  });

  it("titles both axes", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.getByText("Weight-for-age (kg)")).toBeTruthy();
    expect(screen.getAllByText("Date").length).toBeGreaterThan(0);
  });

  it("shades no static band — a growth reference moves with age", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.queryByText(/your range \d/)).toBeNull();
    // The reference IS given, at the age of the newest reading.
    expect(screen.getByText(/At that age the reference runs 9.7 \(3rd percentile\)/)).toBeTruthy();
  });

  it("rebuilds legacy day buckets from complete checked readings", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(requested("measurements")).toBe(true);
    expect(requested("measurements_daily")).toBe(true);
  });

  it("asks for a full date of birth rather than inventing one", () => {
    deliverFixtureArchive();
    showMember(MAYA);
    show();
    expect(screen.getByText(/only a birth year/)).toBeTruthy();
  });

  it("doesn't claim a birth year the archive doesn't have", () => {
    deliverFixtureArchive();
    ingest([
      "members",
      0,
      {
        rows: FIXTURES.members.map((m) =>
          m.id === MAYA ? { ...m, birth_year: null, birth_date: null } : m,
        ),
      },
    ]);
    showMember(MAYA);
    show();
    expect(
      screen.getByText(
        /Growth percentiles need a full date of birth; this archive records no date of birth for them\./,
      ),
    ).toBeTruthy();
    expect(screen.queryByText(/only a birth year/)).toBeNull();
  });

  it("says so plainly when nobody has a reading the curves cover", () => {
    deliverFixtureArchive({}, ["measurements", "measurements_daily"]);
    showMember(THEO);
    show();
    expect(screen.getByText(/no weight, length, head-circumference or BMI readings/)).toBeTruthy();
  });
});

it("body_growth_and_weight_goal_use_canonical_inputs",()=>{
  deliverCanonicalFixtureArchive({},["measurements","measurements_daily"]);
  const base=FIXTURES.measurements_daily.find(b=>b.member_id===THEO && b.metric_type==="weight")!;
  ingest(["measurements_daily",0,{rows:[
    {...base,unit:"kg",count:1,total:10,min:10,max:10,first:10,last:10},
    {...base,day:"2026-07-21",unit:"unknown",last:999},
  ]}]);
  showMember(THEO);
  show();
  expect(screen.getByText(/Latest 10 kg/)).toBeTruthy();
  expect(screen.queryByText(/999 kg/)).toBeNull();
});


it("nullable_growth_last_has_no_percentile_or_zero", () => {
  deliverCanonicalFixtureArchive({}, ["measurements", "measurements_daily"]);
  const base = FIXTURES.measurements_daily.find(b => b.member_id === THEO && b.metric_type === "weight");
  if (!base) throw new Error("Growth fixture must contain weight");
  ingest(["measurements_daily", 0, {rows: [base]}]);
  const convert = series.bucketAsDaily;
  const spy = vi.spyOn(series, "bucketAsDaily").mockImplementation((...args) => {
    const bucket = convert(...args);
    return bucket ? {...bucket, last: null} : null;
  });
  try {
    showMember(THEO);
    show();
    expect(screen.getByText(/Latest — kg/)).toBeTruthy();
    expect(screen.queryByText("50th percentile")).toBeNull();
    expect(screen.queryByText(/Latest 0 kg/)).toBeNull();
  } finally {
    spy.mockRestore();
  }
});

it("schema4_excluded_bucket_has_no_growth_percentile_or_zero_point", () => {
  deliverCanonicalFixtureArchive({}, ["measurements", "measurements_daily"]);
  const base = FIXTURES.measurements_daily.find(b => b.member_id === THEO && b.metric_type === "weight");
  if (!base) throw new Error("Growth fixture must contain weight");
  ingest(["measurements_daily", 0, { rows: [{ ...base,
    count: 0, n_total: 1, excluded_unconvertible: 1,
    total: null, min: null, max: null, first: null, last: null,
    unavailable_reason: "no_convertible_values",
  }] }]);
  showMember(THEO);
  show();
  expect(screen.queryByRole("heading", { name: "Weight-for-age" })).toBeNull();
  expect(screen.queryByText(/percentile$/)).toBeNull();
  expect(screen.queryByText(/Latest 0 kg/)).toBeNull();
});

it("withholds the latest growth percentile when a mixed bucket may end in an excluded original", () => {
  deliverCanonicalFixtureArchive({}, ["measurements", "measurements_daily"]);
  const base = FIXTURES.measurements_daily.find(b => b.member_id === THEO && b.metric_type === "weight")!;
  ingest(["measurements_daily",0,{ rows: [base, { ...base, day: "2020-07-01", count: 1, n_total: 2,
    total: 10, min: 10, max: 10, first: 10, last: 10, excluded_unconvertible: 1 }] }]);
  showMember(THEO);
  show();
  expect(screen.getByText(/Latest growth reading unavailable/)).toBeTruthy();
  expect(screen.queryByText(/Latest 10 kg/)).toBeNull();
});

it("refuses an entered-unit schema4 growth cache instead of reconverting it", () => {
  deliverCanonicalFixtureArchive({}, ["measurements", "measurements_daily"]);
  const base = FIXTURES.measurements_daily.find(b => b.member_id === THEO && b.metric_type === "weight")!;
  ingest(["measurements_daily",0,{ rows: [{ ...base, unit: "lb", count: 1, total: 22.0462262185,
    min: 22.0462262185, max: 22.0462262185, first: 22.0462262185, last: 22.0462262185 }] }]);
  showMember(THEO);
  show();
  expect(screen.queryByRole("heading", { name: "Weight-for-age" })).toBeNull();
});
