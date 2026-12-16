import { cleanup, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { toWorkoutSession } from "~/data/datasets";
import { ingest } from "~/data/loader";
import { sessionDurationMinutes } from "@/lib/workouts";
import { deliverFixtureArchive, resetArchive } from "~/test/archive";
import { FIXTURES, THEO } from "~/test/fixtures";
import { expectNoAxeViolations } from "~/test/axe";
import { renderSection, showMember } from "~/test/render";
import {
  ExerciseCardio,
  ExerciseClasses,
  ExerciseOverview,
  ExerciseSport,
  ExerciseStrength,
} from "./Exercise";

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

describe("route precedence in workout tables", () => {
  it.each([
    { view: "overview", moving: 1950, expected: "32m 30s" },
    { view: "overview", moving: 0, expected: "0s" },
    { view: "classes", moving: 1950, expected: "32m 30s" },
    { view: "classes", moving: 0, expected: "0s" },
  ])("keeps route $moving seconds ahead of vendor zero in $view", ({ view, moving, expected }) => {
    deliverFixtureArchive({}, ["workouts"]);
    ingest(["workouts", 0, { rows: [{ ...FIXTURES.workouts[0], title: "Route precedence",
      activity_type: "yoga", source: "strava", duration_min: 0, moving_seconds: moving,
      started_at: null, ended_at: null, exercises: [] }] }]);
    renderSection(view === "classes" ? <ExerciseClasses /> : <ExerciseOverview />,
      { route: view === "classes" ? "/exercise/classes" : "/exercise" });
    const row = screen.getByText("Route precedence").closest("tr")!;
    expect(row.children[view === "classes" ? 4 : 3].textContent).toBe(expected);
  });
});

describe("the exercise overview", () => {
  const show = () => renderSection(<ExerciseOverview />, { route: "/exercise" });

  it("spans every activity, and counts consistency against the export", () => {
    deliverFixtureArchive();
    show();
    // Both fixture sessions — a lift and a run — are on the Overview.
    expect(screen.getAllByText("Push day").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Lakeside loop").length).toBeGreaterThan(0);
    expect(screen.getByText("Days trained")).toBeTruthy();
    expect(screen.getByText("Streak at export")).toBeTruthy();
  });

  it("draws the load gauge with a described picture, not a bare graphic", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByRole("img", { name: /training load/i })).toBeTruthy();
  });

  it("lists the targets and the plan the archive carries", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText("Sessions a week")).toBeTruthy();
    expect(screen.getByText("Two-day split")).toBeTruthy();
    // A plan day pointing at a routine names it; a day pointing at nothing is a rest day.
    expect(screen.getByText("Mon").closest("li")?.textContent).toContain("Push day");
    expect(screen.getByText("Thu").closest("li")?.textContent).toContain("Rest");
  });

  it("says so plainly when the archive holds none", () => {
    deliverFixtureArchive({}, ["workouts"]);
    show();
    expect(screen.getByText("No workouts in this archive")).toBeTruthy();
  });

  it("shows only the selected person's", () => {
    deliverFixtureArchive();
    showMember(THEO);
    show();
    expect(screen.getByText("No workouts in this archive")).toBeTruthy();
  });
});

describe("the strength view", () => {
  const show = () => renderSection(<ExerciseStrength />, { route: "/exercise/strength" });

  it("routes only resistance sessions here", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getAllByText("Push day").length).toBeGreaterThan(0);
    expect(screen.queryByText("Lakeside loop")).toBeNull();
  });

  it("boards the best lifts and lists their hard sets", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText("1RM board")).toBeTruthy();
    const bench = screen
      .getAllByText("Bench Press")
      .map((el) => el.closest("tr"))
      .find((row): row is HTMLTableRowElement => row != null);
    // One completed working set of the three logged (a warm-up and an unfinished set don't
    // count) — the app's own `isCountedSet` — at 47.5 kg.
    expect(bench?.textContent).toContain("48 kg");
    expect(bench?.textContent).toContain("285 kg");
  });

  it("explains the body map it cannot draw, rather than drawing an empty one", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText(/needs the\s+exercise catalog/)).toBeTruthy();
  });

  it("shows the routines that belong to this view", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByRole("heading", { name: "Saved routines" })).toBeTruthy();
  });

  it("says so plainly when the archive holds none", () => {
    deliverFixtureArchive({}, ["workouts"]);
    show();
    expect(screen.getByText("No strength sessions in this archive")).toBeTruthy();
  });

  it("has no accessibility violations", async () => {
    deliverFixtureArchive();
    const { container } = show();
    await expectNoAxeViolations(container);
  });
});

describe("the cardio view", () => {
  const show = () => renderSection(<ExerciseCardio />, { route: "/exercise/cardio" });

  it.each([
    { source: "strava", duration: 30, moving: 1800, expected: "30m Moving" },
    { source: "strava", duration: null, moving: 1800, expected: "30m Moving (estimated)" },
    { source: "device", duration: 30, moving: 1800, expected: "30m Moving (estimated)" },
    { source: "strava", duration: 0, moving: 0, expected: "0s Moving" },
    { source: "strava", duration: 0, moving: null, expected: "0s Moving" },
    { source: "strava", duration: null, moving: null, expected: "—" },
  ])("labels cardio time for $source / $duration / $moving", ({ source, duration, moving, expected }) => {
    deliverFixtureArchive({}, ["workouts"]);
    ingest(["workouts", 0, { rows: [{ ...FIXTURES.workouts[0], activity_type: "cycling", source,
      has_route: true, duration_min: duration, moving_seconds: moving,
      started_at: null, ended_at: null, exercises: [] }] }]);
    show();
    const row = screen.getByText(FIXTURES.workouts[0].title!).closest("tr")!;
    expect(row.children[4].textContent).toBe(expected);
  });

  it("reads the Tier-0 route summary the shards do carry", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText("Lakeside loop")).toBeTruthy();
    // The one run is also every distance personal best (longest, and the biggest week), so
    // the figure appears on both tiles and on its own row.
    expect(screen.getAllByText("5.24 km").length).toBe(3);
    expect(screen.getAllByText("42 m").length).toBe(2);
  });

  it("says where the GPS track itself lives", () => {
    deliverFixtureArchive();
    show();
    expect(screen.getByText(/deliberately left out of the viewer/)).toBeTruthy();
    expect(screen.getByText("data/workouts.json")).toBeTruthy();
  });

  it("keeps lifting off this view", () => {
    deliverFixtureArchive();
    show();
    expect(screen.queryByText("Push day")).toBeNull();
  });
});

describe("the classes and sport views", () => {
  it("says so plainly when there are no classes", () => {
    deliverFixtureArchive();
    renderSection(<ExerciseClasses />, { route: "/exercise/classes" });
    expect(screen.getByText("No classes in this archive")).toBeTruthy();
  });

  it("says so plainly when there is no sport", () => {
    deliverFixtureArchive();
    renderSection(<ExerciseSport />, { route: "/exercise/sport" });
    expect(screen.getByText("No sport sessions in this archive")).toBeTruthy();
  });
});

it("keeps workout provenance through the archive adapter and every exercise view", () => {
  const activities = ["running", "strength_training", "yoga", "sport"];
  const components = [ExerciseCardio, ExerciseStrength, ExerciseClasses, ExerciseSport];
  for (let index = 0; index < activities.length; index++) {
    resetArchive();
    deliverFixtureArchive({}, ["workouts"]);
    ingest(["workouts", 0, { rows: [{ ...FIXTURES.workouts[0], source: "oura", source_app: "Oura",
      external_id: "oura:offline", activity_type: activities[index] }] }]);
    const View = components[index];
    renderSection(<View />, { route: "/exercise" });
    expect(screen.getAllByText("Device · Oura").length).toBeGreaterThan(0);
    cleanup();
  }
});

it("a typed-in workout shows no provider even when it carries a source_app", () => {
  deliverFixtureArchive({}, ["workouts"]);
  ingest(["workouts", 0, { rows: [{ ...FIXTURES.workouts[0], source: "manual", source_app: "Oura" }] }]);
  renderSection(<ExerciseOverview />, { route: "/exercise" });
  expect(screen.queryByText(/Oura/)).toBeNull();
});

it("shows provider provenance on the overview", () => {
  deliverFixtureArchive({}, ["workouts"]);
  ingest(["workouts", 0, { rows: [{ ...FIXTURES.workouts[0], source: "oura", source_app: "Oura" }] }]);
  renderSection(<ExerciseOverview />, { route: "/exercise" });
  expect(screen.getAllByText("Device · Oura").length).toBeGreaterThan(0);
});

it("labels an Oura elapsed fallback as elapsed, never moving", () => {
  deliverFixtureArchive({}, ["workouts"]);
  ingest(["workouts", 0, { rows: [{ ...FIXTURES.workouts[0], activity_type: "running", source: "oura",
    source_app: "Oura", has_route: false, total_distance_m: 5000, moving_seconds: null,
    started_at: "2024-01-15T08:00:00Z", ended_at: "2024-01-15T09:00:00Z", elapsed_seconds: 3600 }] }]);
  renderSection(<ExerciseCardio />, { route: "/exercise/cardio" });
  expect(screen.getByRole("columnheader", { name: "Time" })).toBeTruthy();
  expect(screen.queryByRole("columnheader", { name: "Moving" })).toBeNull();
  expect(screen.getByText(/elapsed$/)).toBeTruthy();
});

it("retains a pre-existing duration-only workout through the archive adapter", () => {
  const session = toWorkoutSession({
    ...FIXTURES.workouts[0],
    started_at: null,
    ended_at: null,
    duration_min: 45,
    exercises: [],
  });
  expect(session.duration_min).toBe(45);
  expect(sessionDurationMinutes(session)).toBe(45);
});

it.each([
  ["overview", "running", ExerciseOverview],
  ["cardio", "running", ExerciseCardio],
  ["strength", "strength_training", ExerciseStrength],
  ["classes", "yoga", ExerciseClasses],
  ["sport", "sport", ExerciseSport],
] as const)("shows Strava elapsed time separately on the %s session view", (view, activity, View) => {
  deliverFixtureArchive({}, ["workouts"]);
  ingest(["workouts", 0, { rows: [{ ...FIXTURES.workouts[0], activity_type: activity,
    source: "strava", source_app: "Strava", duration_min: 30, moving_seconds: 1800,
    has_route: false, elapsed_seconds: 3600,
    started_at: "2026-07-20T08:00:00Z", ended_at: "2026-07-20T09:00:00Z" }] }]);
  renderSection(<View />, { route: `/exercise/${view}` });
  expect(screen.getByText("Elapsed: 1h 0m")).toBeTruthy();
  if (view === "cardio") expect(screen.getByText("30m Moving")).toBeTruthy();
});

it.each(["device", "manual"])("keeps the Strava elapsed label off %s session rows", (source) => {
  deliverFixtureArchive({}, ["workouts"]);
  ingest(["workouts", 0, { rows: [{ ...FIXTURES.workouts[0], activity_type: "running", source,
    started_at: "2026-07-20T08:00:00Z", ended_at: "2026-07-20T09:00:00Z" }] }]);
  renderSection(<ExerciseCardio />, { route: "/exercise/cardio" });
  expect(screen.queryByText(/^Elapsed:/)).toBeNull();
});

it("shows the exact clock duration and pace without route moving seconds", () => {
  deliverFixtureArchive({}, ["workouts"]);
  ingest(["workouts", 0, { rows: [{ ...FIXTURES.workouts[0],
    id: "seconds-run", title: "Seconds run", activity_type: "running",
    source: "manual", has_route: false, moving_seconds: null,
    started_at: "2026-07-20T10:00:00Z", ended_at: "2026-07-20T10:32:30Z",
    duration_min: null, total_distance_m: 5200, exercises: [],
  }] }]);
  showMember(FIXTURES.workouts[0].member_id);
  renderSection(<ExerciseCardio />, { route: "/exercise/cardio" });
  expect(screen.getAllByText(/32m 30s/).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/6:15 \/km/).length).toBeGreaterThan(0);
});

it("retains fractional seconds in the cardio session row's pace", () => {
  deliverFixtureArchive({}, ["workouts"]);
  ingest(["workouts", 0, { rows: [{ ...FIXTURES.workouts[0],
    id: "fractional-run", title: "Fractional run", activity_type: "running",
    source: "manual", has_route: false, moving_seconds: null,
    started_at: "2026-07-20T10:00:00Z", ended_at: "2026-07-20T10:32:27.490Z",
    duration_min: null, total_distance_m: 5200, exercises: [],
  }] }]);
  showMember(FIXTURES.workouts[0].member_id);
  renderSection(<ExerciseCardio />, { route: "/exercise/cardio" });
  expect(screen.getByText("Fractional run").closest("tr")!.textContent).toContain("6:15 /km");
});
