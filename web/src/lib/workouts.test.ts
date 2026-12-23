import { afterAll, beforeAll, describe, expect, it } from "vitest";
import {
  ACTIVITY_LABELS,
  ACTIVITY_TYPES,
  EXERCISE_VIEWS,
  HR_ZONES,
  KG_PLATES,
  MEASUREMENT_LABELS,
  MUSCLE_LANDMARKS,
  SET_FIELDS,
  SET_TYPE_LABELS,
  SET_TYPE_SHORT,
  KG_PER_LB,
  LB_PLATES,
  activeMinutes,
  activityBreakdown,
  activityLabel,
  activityView,
  acwr,
  acwrLabel,
  addDays,
  avgSessionRpe,
  bestE1RM,
  cardioPRs,
  countedSetCount,
  cumulativeDistances,
  defaultActivityForView,
  displayToKg,
  elevationStats,
  emptySet,
  estimate1RM,
  exerciseNames,
  exercisePRs,
  exerciseProgression,
  exerciseVolume,
  formatDistance,
  formatDuration,
  formatMinSec,
  formatPace,
  formatPaceIn,
  formatWeight,
  haversineM,
  hrZoneBounds,
  isCountedSet,
  isStrength,
  kgToDisplay,
  metCalories,
  movingTimeLabel,
  muscleSetStatus,
  parseMinSec,
  plateBreakdown,
  platesPerSide,
  progressTrendBaseline,
  progressionHint,
  recentExercises,
  resolveMaxHr,
  rirToRpe,
  routeDistanceM,
  routeSplits,
  routineToExercises,
  rpeToRir,
  sessionDistanceM,
  sessionDurationMinutes,
  liveWorkoutSeconds,
  realLengthPrompt,
  sessionDurationInput,
  sessionDurationSeconds,
  sessionElapsedSeconds,
  sessionLoad,
  sessionPrCount,
  sessionSpanForSave,
  sessionToExercises,
  sessionVolume,
  setPRBadges,
  setVolume,
  setsByMuscle,
  startOfWeek,
  trainingDays,
  usesReps,
  volumeByMuscle,
  warmupLadder,
  weeklyGoalStreak,
  weightUnitLabel,
  workoutStreak,
  zoneDistribution,
  zoneForBpm,
  workoutSaveRequirement,
} from "./workouts";
import type {
  ExerciseCatalogItem,
  RoutePoint,
  SetType,
  WorkoutExercise,
  WorkoutRoutine,
  WorkoutSession,
  WorkoutSet,
} from "./types";

// --- minimal object factories (only fields the logic reads matter) ---
function makeSet(o: Partial<WorkoutSet> = {}): WorkoutSet {
  return {
    set_type: "working",
    completed: true,
    weight: null,
    reps: null,
    distance_m: null,
    duration_seconds: null,
    rpe: null,
    rir: null,
    note: null,
    ...o,
  };
}
function makeExercise(o: Partial<WorkoutExercise> = {}): WorkoutExercise {
  return {
    catalog_item_id: null,
    name: "Bench Press",
    measurement_type: "weight_reps",
    superset_group: null,
    rest_seconds: null,
    note: null,
    sets: [],
    ...o,
  };
}
function makeSession(o: Partial<WorkoutSession> = {}): WorkoutSession {
  return {
    id: "s1",
    member_id: "m1",
    performed_on: "2026-07-01",
    activity_type: "strength_training",
    status: "completed",
    started_at: null,
    ended_at: null,
    source: "manual",
    position: 0,
    title: null,
    notes: null,
    exercises: [],
    ...o,
  };
}
function makeCatalogItem(o: Partial<ExerciseCatalogItem> = {}): ExerciseCatalogItem {
  return {
    id: "c1",
    name: "Bench Press",
    measurement_type: "weight_reps",
    category: "strength",
    primary_muscles: ["chest"],
    secondary_muscles: [],
    equipment: null,
    mechanic: null,
    force: null,
    met: 6,
    default_unit: null,
    is_distance_based: false,
    verified: true,
    is_custom: false,
    ...o,
  };
}

describe("workout activity types", () => {
  it("offers the distinct workout types the picker exposes", () => {
    // resistance(strength)/bodyweight/aerobic(cardio)/mixed/crossfit + more.
    for (const key of ["strength_training", "bodyweight", "crossfit", "cardio", "mixed", "functional"]) {
      expect(ACTIVITY_TYPES).toContain(key);
      expect(ACTIVITY_LABELS[key]).toBeTruthy();
    }
  });

  it("falls back to a humanised label for unknown types", () => {
    expect(activityLabel("crossfit")).toBe("CrossFit / WOD");
    expect(activityLabel("kite_surfing")).toBe("kite surfing");
  });
});

// Regression: addDays()/startOfWeek() previously parsed local-midnight but formatted via
// toISOString (UTC). Under a positive-offset timezone (UTC+, most of the world) addDays("…",1)
// returned the SAME day, so TrainingCalendarCard's `for (d=…; d<=end; d=addDays(d,1))` loop never
// terminated → the Exercise page hung/OOM'd. We force a UTC+ zone here so this catches the bug
// regardless of the CI runner's own timezone (the fix does all arithmetic in UTC).
describe("ISO date helpers are timezone-safe", () => {
  const orig = process.env.TZ;
  beforeAll(() => {
    process.env.TZ = "Asia/Kolkata"; // UTC+5:30
  });
  afterAll(() => {
    process.env.TZ = orig;
  });

  it("addDays advances by whole calendar days (would stall under the old bug)", () => {
    expect(addDays("2026-07-04", 1)).toBe("2026-07-05");
    expect(addDays("2026-12-31", 1)).toBe("2027-01-01");
    expect(addDays("2026-03-01", -1)).toBe("2026-02-28");
  });

  it("a date-walk loop terminates in a bounded number of steps", () => {
    let d = "2026-07-01";
    let steps = 0;
    while (d <= "2026-07-10" && steps < 1000) {
      d = addDays(d, 1);
      steps++;
    }
    expect(steps).toBe(10); // 1000 (the guard) if addDays failed to advance
  });

  it("startOfWeek returns the Monday of the week", () => {
    expect(startOfWeek("2026-07-04")).toBe("2026-06-29"); // Saturday → that week's Monday
    expect(startOfWeek("2026-06-29")).toBe("2026-06-29"); // Monday → itself
    expect(startOfWeek("2026-07-05")).toBe("2026-06-29"); // Sunday → prior Monday
  });
});

describe("measurement-type predicates + tables", () => {
  it("isStrength true only for the three weighted lift types", () => {
    expect(isStrength("weight_reps")).toBe(true);
    expect(isStrength("weighted_bodyweight")).toBe(true);
    expect(isStrength("assisted_bodyweight")).toBe(true);
    expect(isStrength("bodyweight_reps")).toBe(false);
    expect(isStrength("duration")).toBe(false);
    expect(isStrength("distance_duration")).toBe(false);
  });

  it("usesReps reflects whether SET_FIELDS includes reps", () => {
    expect(usesReps("weight_reps")).toBe(true);
    expect(usesReps("bodyweight_reps")).toBe(true);
    expect(usesReps("reps_only")).toBe(true);
    expect(usesReps("duration")).toBe(false); // duration-only, no reps
    expect(usesReps("distance_duration")).toBe(false);
  });

  it("SET_FIELDS + labels cover every measurement type", () => {
    for (const mt of Object.keys(MEASUREMENT_LABELS)) {
      expect(SET_FIELDS[mt as keyof typeof SET_FIELDS]).toBeTruthy();
      expect(MEASUREMENT_LABELS[mt as keyof typeof MEASUREMENT_LABELS]).toBeTruthy();
    }
    expect(SET_FIELDS.distance_duration).toEqual(["distance_m", "duration_seconds"]);
  });

  it("set-type label tables are complete", () => {
    for (const st of ["warmup", "working", "drop", "failure", "amrap"] as SetType[]) {
      expect(SET_TYPE_LABELS[st]).toBeTruthy();
      expect(SET_TYPE_SHORT[st]).toBeTruthy();
    }
    expect(SET_TYPE_SHORT.warmup).toBe("W");
  });
});

describe("activityView + defaultActivityForView", () => {
  it("routes activity types to the right view", () => {
    expect(activityView("running")).toBe("cardio");
    expect(activityView("hiit")).toBe("cardio");
    expect(activityView("yoga")).toBe("classes");
    expect(activityView("mobility")).toBe("classes");
    expect(activityView("sport")).toBe("sport");
    expect(activityView("mixed")).toBe("sport");
    expect(activityView("strength_training")).toBe("strength"); // catch-all
    expect(activityView("weird_unknown")).toBe("strength");
  });

  it("is case-insensitive and handles null/undefined", () => {
    expect(activityView("RUNNING")).toBe("cardio");
    expect(activityView(null)).toBe("strength");
    expect(activityView(undefined)).toBe("strength");
    expect(activityView("")).toBe("strength");
  });

  it("defaultActivityForView pre-fills a sensible type per view", () => {
    expect(defaultActivityForView("cardio")).toBe("cardio");
    expect(defaultActivityForView("classes")).toBe("yoga");
    expect(defaultActivityForView("sport")).toBe("sport");
    expect(defaultActivityForView("strength")).toBe("strength_training");
    expect(defaultActivityForView("overview")).toBe("strength_training"); // default arm
    expect(EXERCISE_VIEWS[0].key).toBe("overview");
  });
});

describe("set counting + volume", () => {
  it("isCountedSet requires completed and non-warmup", () => {
    expect(isCountedSet(makeSet({ completed: true, set_type: "working" }))).toBe(true);
    expect(isCountedSet(makeSet({ completed: false, set_type: "working" }))).toBe(false);
    expect(isCountedSet(makeSet({ completed: true, set_type: "warmup" }))).toBe(false);
  });

  it("setVolume is weight×reps for counted sets, else 0", () => {
    expect(setVolume(makeSet({ weight: 100, reps: 5 }))).toBe(500);
    expect(setVolume(makeSet({ weight: 100, reps: 5, completed: false }))).toBe(0);
    expect(setVolume(makeSet({ weight: 0, reps: 5 }))).toBe(0); // zero weight
    expect(setVolume(makeSet({ weight: 100, reps: 0 }))).toBe(0); // zero reps
    expect(setVolume(makeSet({ weight: null, reps: null }))).toBe(0); // missing
  });

  it("exercise/session volume sums counted sets", () => {
    const ex = makeExercise({
      sets: [
        makeSet({ weight: 100, reps: 5 }), // 500
        makeSet({ weight: 50, reps: 10, set_type: "warmup" }), // excluded
        makeSet({ weight: 60, reps: 5 }), // 300
      ],
    });
    expect(exerciseVolume(ex)).toBe(800);
    const ws = makeSession({ exercises: [ex, makeExercise({ sets: [makeSet({ weight: 10, reps: 10 })] })] });
    expect(sessionVolume(ws)).toBe(900);
    expect(sessionVolume(makeSession())).toBe(0); // no exercises
  });

  it("countedSetCount counts completed non-warmup sets across exercises", () => {
    const ws = makeSession({
      exercises: [
        makeExercise({ sets: [makeSet(), makeSet({ set_type: "warmup" }), makeSet({ completed: false })] }),
        makeExercise({ sets: [makeSet(), makeSet()] }),
      ],
    });
    expect(countedSetCount(ws)).toBe(3);
  });
});

describe("estimate1RM + bestE1RM", () => {
  it("guards non-positive inputs", () => {
    expect(estimate1RM(0, 5)).toBe(0);
    expect(estimate1RM(100, 0)).toBe(0);
    expect(estimate1RM(-5, 5)).toBe(0);
  });

  it("returns the weight itself at 1 rep", () => {
    expect(estimate1RM(100, 1)).toBe(100);
  });

  it("Epley: weight×(1+r/30), reps capped at 12", () => {
    expect(estimate1RM(100, 10)).toBeCloseTo(100 * (1 + 10 / 30), 6);
    // Above 12 reps is capped at 12 → same as 12 reps.
    expect(estimate1RM(100, 20)).toBeCloseTo(estimate1RM(100, 12), 6);
  });

  it("Brzycki formula path", () => {
    expect(estimate1RM(100, 10, "brzycki")).toBeCloseTo(100 * (36 / (37 - 10)), 6);
  });

  it("bestE1RM picks the max over matching counted sets", () => {
    const ws = makeSession({
      exercises: [
        makeExercise({
          name: "Squat",
          sets: [makeSet({ weight: 100, reps: 5 }), makeSet({ weight: 120, reps: 3 })],
        }),
        makeExercise({ name: "Bench", sets: [makeSet({ weight: 200, reps: 1 })] }),
      ],
    });
    expect(bestE1RM(ws, "Squat")).toBeCloseTo(Math.max(estimate1RM(100, 5), estimate1RM(120, 3)), 6);
    expect(bestE1RM(ws, "Nonexistent")).toBe(0); // no matching exercise
    // Skips uncounted / missing weight/reps.
    const ws2 = makeSession({
      exercises: [makeExercise({ name: "X", sets: [makeSet({ weight: 100, reps: 5, completed: false })] })],
    });
    expect(bestE1RM(ws2, "X")).toBe(0);
  });
});

describe("metCalories", () => {
  it("guards non-positive inputs", () => {
    expect(metCalories(0, 70, 30)).toBe(0);
    expect(metCalories(6, 0, 30)).toBe(0);
    expect(metCalories(6, 70, 0)).toBe(0);
  });
  it("computes the MET formula", () => {
    expect(metCalories(6, 70, 30)).toBeCloseTo((6 * 3.5 * 70) / 200 * 30, 6);
  });
});

describe("session duration + distance", () => {
  it("Strava moving duration beats elapsed without changing manual precedence", () => {
    const ws = makeSession({
      source: "strava", duration_min: 30,
      started_at: "2026-10-05T10:00:00Z", ended_at: "2026-10-05T11:00:00Z",
    });
    expect(sessionDurationMinutes(ws)).toBe(30);
    expect(sessionDurationMinutes({ ...ws, source: "manual" })).toBe(60);
    expect(sessionDurationMinutes({ ...ws, duration_min: 0 })).toBe(0);
    expect(sessionDurationMinutes({ ...ws, duration_min: null })).toBe(60);
  });

  it("route moving duration is explicitly estimated without a vendor duration", () => {
    expect(movingTimeLabel("strava", 30)).toBe("Moving");
    expect(movingTimeLabel("strava", 0)).toBe("Moving");
    expect(movingTimeLabel("strava", null)).toBe("Moving (estimated)");
    expect(movingTimeLabel("device", 30)).toBe("Moving (estimated)");
  });

  it("keeps Strava moving 1830 s exact for duration and load", () => {
    // TWIN: TwinLogicTest.kt / TwinLogicTests.swift; route seconds precede every source.
    const ws = makeSession({
      source: "strava", moving_seconds: 1830, duration_min: 30.5,
      started_at: "2026-10-05T10:00:00Z", ended_at: "2026-10-05T11:00:00Z",
      exercises: [makeExercise({ sets: [makeSet({ rpe: 6 })] })],
    });
    expect(sessionDurationMinutes(ws)).toBe(30.5);
    expect(sessionLoad(ws)).toBe(183);
    expect(sessionLoad({ ...ws, duration_min: 0 })).toBe(183);
    expect(sessionLoad({ ...ws, moving_seconds: null, duration_min: 0 })).toBe(0);
    expect(sessionLoad({ ...ws, duration_min: null })).toBe(183);
    expect(sessionLoad({ ...ws, moving_seconds: null, duration_min: null })).toBe(360);
    expect(sessionLoad({ ...ws, source: "manual" })).toBe(183);
    expect(sessionLoad({ ...ws, moving_seconds: null, source: "manual" })).toBe(360);
  });

  it("sums logged completed durations when nothing else is present", () => {
    const ws = makeSession({
      exercises: [
        makeExercise({ sets: [makeSet({ duration_seconds: 120 }), makeSet({ duration_seconds: 60, completed: false })] }),
      ],
    });
    expect(sessionDurationMinutes(ws)).toBe(2); // 120s completed only → 2 min
  });

  it("uses the started/ended span when no set durations", () => {
    const ws = makeSession({
      started_at: "2026-07-01T10:00:00Z",
      ended_at: "2026-07-01T10:45:00Z",
    });
    expect(sessionDurationMinutes(ws)).toBe(45);
  });

  // Duration precedence: live span > payload duration_min > summed duration sets > 0.
  it("started/ended span beats duration_min beats set durations", () => {
    const both = makeSession({
      started_at: "2026-07-01T10:00:00Z",
      ended_at: "2026-07-01T10:45:00Z",
      duration_min: 30,
      exercises: [makeExercise({ sets: [makeSet({ duration_seconds: 600 })] })],
    });
    expect(sessionDurationMinutes(both)).toBe(45); // span wins over everything
    const retro = makeSession({
      duration_min: 27.5,
      exercises: [makeExercise({ sets: [makeSet({ duration_seconds: 600 })] })],
    });
    expect(sessionDurationMinutes(retro)).toBe(27.5); // duration_min beats set sum
    expect(sessionDurationMinutes(makeSession({ duration_min: 0 }))).toBe(0); // non-positive ignored
  });

  it("a retrospective workout with only duration_min counts (weekly ring)", () => {
    expect(sessionDurationMinutes(makeSession({ duration_min: 40 }))).toBe(40);
  });

  it("returns 0 with no durations and no/invalid span", () => {
    expect(sessionDurationMinutes(makeSession())).toBe(0);
    // ended before started → non-positive span → 0
    const ws = makeSession({ started_at: "2026-07-01T11:00:00Z", ended_at: "2026-07-01T10:00:00Z" });
    expect(sessionDurationMinutes(ws)).toBe(0);
  });

  it("sessionDistanceM sums completed distances", () => {
    const ws = makeSession({
      exercises: [makeExercise({ sets: [makeSet({ distance_m: 1000 }), makeSet({ distance_m: 500, completed: false })] })],
    });
    expect(sessionDistanceM(ws)).toBe(1000);
    expect(sessionDistanceM(makeSession())).toBe(0);
  });

  it("sessionDistanceM falls back to the Tier-0 route summary when sets carry no distance", () => {
    // GPS-imported/recorded sessions have no distance sets — only total_distance_m.
    expect(sessionDistanceM(makeSession({ total_distance_m: 5230 }))).toBe(5230);
    // Set-level distances win over the summary when both exist.
    const both = makeSession({
      total_distance_m: 9999,
      exercises: [makeExercise({ sets: [makeSet({ distance_m: 1000 })] })],
    });
    expect(sessionDistanceM(both)).toBe(1000);
  });
});

describe("formatting helpers", () => {
  it("formatDuration", () => {
    expect(formatDuration(null)).toBe("—");
    expect(formatDuration(0)).toBe("—");
    expect(formatDuration(-5)).toBe("—");
    expect(formatDuration(45)).toBe("45s"); // seconds only
    expect(formatDuration(90)).toBe("1m 30s"); // minutes + seconds
    expect(formatDuration(120)).toBe("2m"); // whole minutes, no seconds
    expect(formatDuration(3661)).toBe("1h 1m"); // hours path
  });

  it("formatDistance", () => {
    expect(formatDistance(null)).toBe("—");
    expect(formatDistance(0)).toBe("—");
    expect(formatDistance(500)).toBe("500 m");
    expect(formatDistance(1500)).toBe("1.50 km"); // km path
    expect(formatDistance(1000)).toBe("1.00 km"); // boundary
  });

  it("formatPace", () => {
    expect(formatPace(0, 300)).toBe("—");
    expect(formatPace(1000, 0)).toBe("—");
    // 1km in 300s → 5:00 /km
    expect(formatPace(1000, 300)).toBe("5:00 /km");
    // pads seconds
    expect(formatPace(1000, 305)).toBe("5:05 /km");
  });
});

describe("rpe/rir conversions", () => {
  it("rpeToRir and rirToRpe are clamped at 0", () => {
    expect(rpeToRir(8)).toBe(2);
    expect(rpeToRir(10)).toBe(0);
    expect(rpeToRir(11)).toBe(0); // clamp
    expect(rpeToRir(7.6)).toBe(2); // rounds
    expect(rirToRpe(2)).toBe(8);
    expect(rirToRpe(11)).toBe(0); // clamp
  });
});

describe("heart-rate zones", () => {
  it("resolveMaxHr: override wins, else age-based, else null", () => {
    expect(resolveMaxHr(190, 1990, 2026)).toBe(190); // override
    expect(resolveMaxHr(0, 1990, 2026)).toBe(220 - (2026 - 1990)); // 184
    expect(resolveMaxHr(null, 1990, 2026)).toBe(184);
    expect(resolveMaxHr(null, null, 2026)).toBeNull();
    expect(resolveMaxHr(null, 1899, 2026)).toBeNull(); // birthYear too old
    expect(resolveMaxHr(null, 2030, 2026)).toBeNull(); // birthYear >= currentYear
  });

  it("hrZoneBounds without resting HR uses fraction of max", () => {
    const b = hrZoneBounds(200);
    expect(b).toHaveLength(5);
    expect(b[0]).toMatchObject({ zone: 1, low: 100, high: 120 }); // 0.5..0.6 of 200
    expect(b[4].high).toBe(200);
  });

  it("hrZoneBounds with valid resting HR uses Karvonen reserve", () => {
    const b = hrZoneBounds(200, 50); // reserve 150
    // zone1 low = 50 + 0.5*150 = 125
    expect(b[0].low).toBe(125);
    // invalid resting (>= max) treated as 0
    const b2 = hrZoneBounds(200, 250);
    expect(b2[0].low).toBe(100);
  });

  it("zoneForBpm returns 1-5 or 0 below zone 1", () => {
    const b = hrZoneBounds(200); // z1 low=100, z5 low=180
    expect(zoneForBpm(99, b)).toBe(0);
    expect(zoneForBpm(100, b)).toBe(1); // exactly at z1 low
    expect(zoneForBpm(185, b)).toBe(5);
  });

  it("zoneDistribution counts per zone, ignoring below-zone-1", () => {
    const b = hrZoneBounds(200);
    const dist = zoneDistribution([50, 100, 185, 185], b);
    expect(dist).toEqual([1, 0, 0, 0, 2]); // 50 ignored, 100→z1, two 185→z5
    expect(HR_ZONES).toHaveLength(5);
  });
});

describe("activeMinutes", () => {
  it("doubles vigorous minutes", () => {
    const ws = makeSession({ started_at: "2026-07-01T10:00:00Z", ended_at: "2026-07-01T10:30:00Z" });
    expect(activeMinutes(ws, false)).toBe(30);
    expect(activeMinutes(ws, true)).toBe(60);
  });
});

describe("routine/session → editor exercises + emptySet", () => {
  it("routineToExercises maps targets to starting, uncompleted sets", () => {
    const r: WorkoutRoutine = {
      id: "r1",
      name: "Push",
      activity_type: "strength_training",
      member_id: "m1",
      notes: null,
      shared: false,
      exercises: [
        {
          catalog_item_id: "c1",
          name: "Bench",
          measurement_type: "weight_reps",
          superset_group: null,
          rest_seconds: 90,
          sets: [{ set_type: "working", weight: 100, reps: 5, distance_m: null, duration_seconds: null }],
        },
      ],
    };
    const out = routineToExercises(r);
    expect(out[0].name).toBe("Bench");
    expect(out[0].note).toBeNull();
    expect(out[0].sets[0].completed).toBe(false);
    expect(out[0].sets[0].weight).toBe(100);
    expect(out[0].sets[0].rpe).toBeNull();
  });

  it("routineToExercises defaults missing set values to null", () => {
    const r = {
      id: "r",
      name: "n",
      activity_type: "x",
      member_id: null,
      notes: null,
      shared: false,
      exercises: [
        {
          catalog_item_id: null,
          name: "E",
          measurement_type: "reps_only" as const,
          superset_group: null,
          rest_seconds: null,
          sets: [{ set_type: "working" as const, weight: null, reps: null, distance_m: null, duration_seconds: null }],
        },
      ],
    } as WorkoutRoutine;
    const out = routineToExercises(r);
    expect(out[0].sets[0].weight).toBeNull();
  });

  it("sessionToExercises clones structure, clears id + completed", () => {
    const ws = makeSession({
      exercises: [
        makeExercise({ note: "keep", sets: [makeSet({ id: "x1", weight: 100, reps: 5, completed: true })] }),
      ],
    });
    const out = sessionToExercises(ws);
    expect(out[0].note).toBe("keep");
    expect(out[0].sets[0].completed).toBe(false);
    expect(out[0].sets[0].id).toBeUndefined();
    expect(out[0].sets[0].weight).toBe(100); // value kept
  });

  it("emptySet defaults to a completed working set", () => {
    expect(emptySet()).toMatchObject({ set_type: "working", completed: true, weight: null });
    expect(emptySet("warmup").set_type).toBe("warmup");
  });
});

describe("exercise names + progression + PRs", () => {
  it("exerciseNames returns distinct trimmed names, alphabetical", () => {
    const sessions = [
      makeSession({ exercises: [makeExercise({ name: "Squat" }), makeExercise({ name: " Bench " })] }),
      makeSession({ exercises: [makeExercise({ name: "Squat" }), makeExercise({ name: "" })] }),
    ];
    expect(exerciseNames(sessions)).toEqual(["Bench", "Squat"]); // trimmed, deduped, blank skipped
    expect(exerciseNames([])).toEqual([]);
  });

  it("exerciseProgression is oldest-first, skips sessions without the exercise", () => {
    const sessions = [
      makeSession({ performed_on: "2026-07-05", exercises: [makeExercise({ name: "Squat", sets: [makeSet({ weight: 120, reps: 3 })] })] }),
      makeSession({ performed_on: "2026-07-01", exercises: [makeExercise({ name: "Squat", sets: [makeSet({ weight: 100, reps: 5 }), makeSet({ weight: 90, reps: 8 })] })] }),
      makeSession({ performed_on: "2026-07-03", exercises: [makeExercise({ name: "Bench" })] }), // no Squat
    ];
    const prog = exerciseProgression(sessions, "Squat");
    expect(prog.map((p) => p.date)).toEqual(["2026-07-01", "2026-07-05"]); // sorted, Bench-only skipped
    expect(prog[0].topWeight).toBe(100);
    expect(prog[0].topReps).toBe(8);
    expect(prog[0].volume).toBe(100 * 5 + 90 * 8);
    expect(prog[0].e1rm).toBeGreaterThan(0);
  });

  it("exerciseProgression skips uncounted sets (found stays false)", () => {
    const sessions = [
      makeSession({ exercises: [makeExercise({ name: "Squat", sets: [makeSet({ weight: 100, reps: 5, completed: false })] })] }),
    ];
    expect(exerciseProgression(sessions, "Squat")).toEqual([]);
  });

  it("exercisePRs tracks all-time bests", () => {
    const sessions = [
      makeSession({ exercises: [makeExercise({ name: "Squat", sets: [makeSet({ weight: 100, reps: 5 }), makeSet({ weight: 120, reps: 2 })] })] }),
      makeSession({ exercises: [makeExercise({ name: "Squat", sets: [makeSet({ weight: 80, reps: 12 })] })] }),
    ];
    const prs = exercisePRs(sessions, "Squat");
    expect(prs.hasWeight).toBe(true);
    expect(prs.bestWeight).toBe(120);
    expect(prs.bestWeightReps).toBe(2); // reps of the heaviest set
    expect(prs.bestReps).toBe(12);
    expect(prs.bestRepsWeight).toBe(80);
    expect(prs.bestVolume).toBe(80 * 12); // best single-session volume: 960 > session1's 740
    expect(prs.bestE1RM).toBeGreaterThan(0);
  });

  it("exercisePRs on bodyweight (no weight) leaves hasWeight false", () => {
    const sessions = [makeSession({ exercises: [makeExercise({ name: "Pullup", sets: [makeSet({ reps: 10 })] })] })];
    const prs = exercisePRs(sessions, "Pullup");
    expect(prs.hasWeight).toBe(false);
    expect(prs.bestWeight).toBe(0);
    expect(prs.bestReps).toBe(10);
    expect(prs.bestRepsWeight).toBe(0);
  });
});

describe("setPRBadges", () => {
  const prior = { bestWeight: 100, bestWeightReps: 5, bestE1RM: 120, bestVolume: 1000, bestReps: 8, bestRepsWeight: 60, hasWeight: true };

  it("returns [] for uncounted sets", () => {
    expect(setPRBadges(makeSet({ completed: false, weight: 200, reps: 5 }), prior)).toEqual([]);
  });

  it("awards Weight PR when beating prior best weight", () => {
    expect(setPRBadges(makeSet({ weight: 110, reps: 1 }), prior)).toContain("Weight PR");
  });

  it("awards e1RM PR when estimate beats prior e1RM", () => {
    // weight 105 x 10 reps → e1rm ~140 > 120
    expect(setPRBadges(makeSet({ weight: 105, reps: 10 }), prior)).toContain("e1RM PR");
  });

  it("awards Rep PR when beating prior rep best", () => {
    expect(setPRBadges(makeSet({ weight: 40, reps: 12 }), prior)).toContain("Rep PR");
  });

  it("does not badge without prior data (first-ever set)", () => {
    const fresh = { bestWeight: 0, bestWeightReps: 0, bestE1RM: 0, bestVolume: 0, bestReps: 0, bestRepsWeight: 0, hasWeight: false };
    expect(setPRBadges(makeSet({ weight: 100, reps: 5 }), fresh)).toEqual([]);
  });
});

describe("sessionPrCount", () => {
  const history = [
    makeSession({
      id: "old",
      performed_on: "2026-06-01",
      exercises: [makeExercise({ sets: [makeSet({ weight: 100, reps: 5 })] })],
    }),
  ];

  it("counts badges vs strictly-prior sessions only", () => {
    const s = makeSession({
      id: "new",
      performed_on: "2026-07-01",
      // Weight PR (110 > 100) + e1RM PR (110×5 beats 100×5) = 2 badges.
      exercises: [makeExercise({ sets: [makeSet({ weight: 110, reps: 5 })] })],
    });
    expect(sessionPrCount(s, [...history, s])).toBe(2);
  });

  it("never compares a session against itself and gives a first-ever session 0", () => {
    const first = makeSession({
      id: "only",
      performed_on: "2026-07-01",
      exercises: [makeExercise({ sets: [makeSet({ weight: 200, reps: 5 })] })],
    });
    expect(sessionPrCount(first, [first])).toBe(0);
  });
});

describe("GPS route math", () => {
  const p = (lat: number, lng: number, o: Partial<RoutePoint> = {}): RoutePoint => ({ lat, lng, ...o });

  it("haversineM is 0 for identical points and positive otherwise", () => {
    expect(haversineM(p(0, 0), p(0, 0))).toBe(0);
    // ~1 degree of latitude ≈ 111 km
    expect(haversineM(p(0, 0), p(1, 0))).toBeGreaterThan(110000);
    expect(haversineM(p(0, 0), p(1, 0))).toBeLessThan(112000);
  });

  it("routeDistanceM and cumulativeDistances agree on totals", () => {
    const pts = [p(0, 0), p(0, 0.01), p(0, 0.02)];
    const total = routeDistanceM(pts);
    expect(total).toBeGreaterThan(0);
    const cum = cumulativeDistances(pts);
    expect(cum[0]).toBe(0);
    expect(cum).toHaveLength(3);
    expect(cum[2]).toBeCloseTo(total, 6); // last cumulative == total
    expect(cumulativeDistances([])).toEqual([]); // empty
    expect(routeDistanceM([p(0, 0)])).toBe(0); // single point
  });

  it("elevationStats with hysteresis threshold", () => {
    const pts = [p(0, 0, { ele: 100 }), p(0, 0, { ele: 105 }), p(0, 0, { ele: 101 }), p(0, 0, { ele: 110 })];
    const s = elevationStats(pts);
    // 100→105 gain 5 (>=2), 105→101 loss 4 (>=2), 101→110 gain 9
    expect(s.gain).toBe(14);
    expect(s.loss).toBe(4);
    expect(s.min).toBe(100);
    expect(s.max).toBe(110);
  });

  it("elevationStats ignores sub-threshold noise + null elevations", () => {
    const pts = [p(0, 0, { ele: 100 }), p(0, 0, { ele: 101 }), p(0, 0, { ele: null })];
    const s = elevationStats(pts);
    expect(s.gain).toBe(0); // +1 < threshold 2
    expect(s.loss).toBe(0);
    expect(s.min).toBe(100);
    const empty = elevationStats([]);
    expect(empty).toEqual({ gain: 0, loss: 0, min: null, max: null });
  });

  it("routeSplits returns [] for <2 points", () => {
    expect(routeSplits([])).toEqual([]);
    expect(routeSplits([p(0, 0)])).toEqual([]);
  });

  it("routeSplits produces per-unit splits with pace + a partial tail", () => {
    // ~2.2 km along the equator with 1 timestamp per point.
    const pts: RoutePoint[] = [
      p(0, 0, { t: 0 }),
      p(0, 0.01, { t: 300 }),
      p(0, 0.02, { t: 600 }),
    ];
    const splits = routeSplits(pts, 1000);
    expect(splits.length).toBeGreaterThanOrEqual(1);
    expect(splits[0].km).toBe(1);
    expect(splits[0].pace).toMatch(/\/km$/);
  });

  it("routeSplits shows — for a split with no timing", () => {
    const pts: RoutePoint[] = [p(0, 0), p(0, 0.02)]; // no timestamps, ~2.2km
    const splits = routeSplits(pts, 1000);
    expect(splits.some((s) => s.pace === "—")).toBe(true);
  });

  it("routeSplits emits a final partial-tail split (>5m leftover)", () => {
    // Fine-grained points so a full unit split fires AND a timed remainder tail is pushed.
    const pts: RoutePoint[] = [];
    for (let i = 0; i <= 15; i++) pts.push(p(0, i * 0.001, { t: i * 60 })); // ~1.67km total, per-100m-ish
    const splits = routeSplits(pts, 1000);
    expect(splits.length).toBe(2); // one full km + a partial tail
    expect(splits[1].km).toBe(2);
    expect(splits[1].pace).toMatch(/\/km$/); // tail has timing
    expect(splits[1].distanceM).toBeGreaterThan(5);
  });
});

describe("platesPerSide", () => {
  it("loads greedily from the largest plate per side", () => {
    // 100kg total, 20kg bar → 40kg/side → 20 + 15 + 5 = 40, remainder 0
    const r = platesPerSide(100);
    expect(r.remainder).toBe(0);
    const totalPerSide = r.perSide.reduce((t, x) => t + x.plate * x.count, 0);
    expect(totalPerSide).toBe(40);
  });

  it("reports an unreachable remainder", () => {
    // 101kg total, 20 bar → 40.5/side; smallest plate 1.25 → remainder 0.5
    const r = platesPerSide(101);
    expect(r.remainder).toBeCloseTo(0.5, 2);
  });

  it("clamps negative side (total below bar) to zero", () => {
    const r = platesPerSide(10, 20);
    expect(r.perSide).toEqual([]);
    expect(r.remainder).toBe(0);
  });

  it("KG_PLATES is largest-first", () => {
    expect(KG_PLATES[0]).toBe(25);
    expect(KG_PLATES[KG_PLATES.length - 1]).toBe(1.25);
  });
});

describe("muscle volume + sets landmarks", () => {
  it("volumeByMuscle maps via catalog id then name, sorted desc", () => {
    const catalog = [
      makeCatalogItem({ id: "c1", name: "Bench", primary_muscles: ["chest"] }),
      makeCatalogItem({ id: "c2", name: "Row", primary_muscles: ["back"] }),
    ];
    const sessions = [
      makeSession({
        exercises: [
          makeExercise({ catalog_item_id: "c1", name: "Bench", sets: [makeSet({ weight: 100, reps: 5 })] }), // 500 chest
          makeExercise({ catalog_item_id: null, name: "row", sets: [makeSet({ weight: 100, reps: 10 })] }), // by name → back 1000
        ],
      }),
    ];
    const v = volumeByMuscle(sessions, catalog);
    expect(v[0]).toEqual({ muscle: "back", volume: 1000 }); // sorted desc
    expect(v[1]).toEqual({ muscle: "chest", volume: 500 });
  });

  it("volumeByMuscle skips zero-volume exercises and unmatched names", () => {
    const sessions = [
      makeSession({ exercises: [makeExercise({ name: "Unknown", sets: [makeSet({ weight: 10, reps: 10 })] })] }),
    ];
    expect(volumeByMuscle(sessions, [])).toEqual([]); // no catalog match → no muscles
  });

  it("setsByMuscle credits primary 1.0 and secondary 0.5, skips cardio + unmatched", () => {
    const catalog = [makeCatalogItem({ id: "c1", name: "Bench", primary_muscles: ["chest", "cardio"], secondary_muscles: ["triceps"] })];
    const sessions = [
      makeSession({
        exercises: [
          makeExercise({ catalog_item_id: "c1", name: "Bench", sets: [makeSet(), makeSet(), makeSet({ set_type: "warmup" })] }), // 2 hard sets
          makeExercise({ name: "NoMatch", sets: [makeSet()] }),
        ],
      }),
    ];
    const s = setsByMuscle(sessions, catalog);
    const byMuscle = Object.fromEntries(s.map((x) => [x.muscle, x.sets]));
    expect(byMuscle.chest).toBe(2);
    expect(byMuscle.triceps).toBe(1); // 2 * 0.5
    expect(byMuscle.cardio).toBeUndefined(); // cardio excluded
  });

  it("setsByMuscle skips a secondary 'cardio' tag too", () => {
    const catalog = [makeCatalogItem({ id: "c1", primary_muscles: ["chest"], secondary_muscles: ["cardio", "triceps"] })];
    const sessions = [makeSession({ exercises: [makeExercise({ catalog_item_id: "c1", sets: [makeSet()] })] })];
    const byMuscle = Object.fromEntries(setsByMuscle(sessions, catalog).map((x) => [x.muscle, x.sets]));
    expect(byMuscle.cardio).toBeUndefined(); // secondary cardio skipped
    expect(byMuscle.triceps).toBe(0.5);
  });

  it("setsByMuscle skips exercises with no hard sets", () => {
    const catalog = [makeCatalogItem({ id: "c1", primary_muscles: ["chest"] })];
    const sessions = [makeSession({ exercises: [makeExercise({ catalog_item_id: "c1", sets: [makeSet({ completed: false })] })] })];
    expect(setsByMuscle(sessions, catalog)).toEqual([]);
  });

  it("muscleSetStatus classifies vs landmarks", () => {
    // chest: mev 8, mrv 22
    expect(muscleSetStatus("chest", 5)).toBe("low");
    expect(muscleSetStatus("chest", 8)).toBe("optimal"); // at MEV
    expect(muscleSetStatus("chest", 22)).toBe("optimal"); // at MRV
    expect(muscleSetStatus("chest", 30)).toBe("high");
    expect(muscleSetStatus("Chest", 5)).toBe("low"); // case-insensitive
    expect(muscleSetStatus("nonmuscle", 5)).toBe("unknown");
    expect(MUSCLE_LANDMARKS.chest.mev).toBe(8);
  });
});

describe("training consistency", () => {
  it("trainingDays returns distinct performed_on dates", () => {
    const sessions = [makeSession({ performed_on: "2026-07-01" }), makeSession({ performed_on: "2026-07-01" }), makeSession({ performed_on: "2026-07-02" })];
    expect(trainingDays(sessions)).toEqual(new Set(["2026-07-01", "2026-07-02"]));
  });

  it("workoutStreak: empty data", () => {
    expect(workoutStreak([], "2026-07-10")).toEqual({ current: 0, longest: 0 });
  });

  it("workoutStreak counts current run from today", () => {
    const sessions = ["2026-07-08", "2026-07-09", "2026-07-10"].map((d) => makeSession({ performed_on: d }));
    const r = workoutStreak(sessions, "2026-07-10");
    expect(r.current).toBe(3);
    expect(r.longest).toBe(3);
  });

  it("workoutStreak counts from yesterday when today not trained yet", () => {
    const sessions = ["2026-07-08", "2026-07-09"].map((d) => makeSession({ performed_on: d }));
    // today 07-10 not trained → count back from 07-09
    expect(workoutStreak(sessions, "2026-07-10").current).toBe(2);
  });

  it("workoutStreak longest spans a gap", () => {
    const sessions = ["2026-07-01", "2026-07-02", "2026-07-05", "2026-07-06", "2026-07-07"].map((d) => makeSession({ performed_on: d }));
    const r = workoutStreak(sessions, "2026-07-20"); // no current streak
    expect(r.current).toBe(0);
    expect(r.longest).toBe(3);
  });
});

describe("cardioPRs", () => {
  it("empty input yields zeros / null pace", () => {
    expect(cardioPRs([])).toEqual({
      longestDistanceM: 0,
      fastestPaceSecPerKm: null,
      mostElevationM: 0,
      longestDurationSec: 0,
      biggestWeekM: 0,
    });
  });

  it("uses Tier-0 route summary fields when present", () => {
    const sessions = [
      makeSession({ performed_on: "2026-07-01", total_distance_m: 5000, moving_seconds: 1500, elevation_gain_m: 50 }),
      makeSession({ performed_on: "2026-07-02", total_distance_m: 10000, moving_seconds: 3600, elevation_gain_m: 120 }),
    ];
    const prs = cardioPRs(sessions);
    expect(prs.longestDistanceM).toBe(10000);
    expect(prs.mostElevationM).toBe(120);
    expect(prs.longestDurationSec).toBe(3600);
    expect(prs.fastestPaceSecPerKm).toBeCloseTo(1500 / 5, 6); // faster of the two: 300 s/km
    // both in the same Mon-Sun week (2026-07-01/02) → summed
    expect(prs.biggestWeekM).toBe(15000);
  });

  it("keeps the max when later sessions are smaller (non-update branches)", () => {
    const sessions = [
      makeSession({ performed_on: "2026-07-01", total_distance_m: 10000, moving_seconds: 3600, elevation_gain_m: 120 }),
      makeSession({ performed_on: "2026-07-08", total_distance_m: 2000, moving_seconds: 600, elevation_gain_m: 10 }),
    ];
    const prs = cardioPRs(sessions);
    expect(prs.longestDistanceM).toBe(10000); // first stays best
    expect(prs.mostElevationM).toBe(120);
    expect(prs.longestDurationSec).toBe(3600);
    // pace: 2000m/600s = 300 s/km is faster than 10000/3600 = 360 → best is 300
    expect(prs.fastestPaceSecPerKm).toBeCloseTo(300, 6);
  });

  it("ignores pace for sub-400m efforts", () => {
    const sessions = [makeSession({ total_distance_m: 300, moving_seconds: 120 })];
    expect(cardioPRs(sessions).fastestPaceSecPerKm).toBeNull();
    expect(cardioPRs(sessions).longestDistanceM).toBe(300);
  });

  it("falls back to decrypted session fields when no summary", () => {
    const ws = makeSession({
      exercises: [makeExercise({ sets: [makeSet({ distance_m: 5000, duration_seconds: 1500 })] })],
    });
    const prs = cardioPRs([ws]);
    expect(prs.longestDistanceM).toBe(5000);
    expect(prs.longestDurationSec).toBe(25 * 60); // 1500s → 25 min → 1500s
  });
});

describe("unit system (kg ↔ lb display)", () => {
  it("kgToDisplay rounds metric to 0.25 kg and imperial to 0.5 lb", () => {
    expect(kgToDisplay(82.6, "metric")).toBe(82.5);
    expect(kgToDisplay(82.63, "metric")).toBe(82.75); // nearest 0.25
    // 100 kg = 220.462 lb → nearest 0.5 = 220.5
    expect(kgToDisplay(100, "imperial")).toBe(220.5);
    expect(kgToDisplay(20.41, "imperial")).toBe(45); // a 45 lb bar reads 45
  });

  it("displayToKg converts entered display units back to canonical kg", () => {
    expect(displayToKg(100, "metric")).toBe(100);
    // TWIN: Android / iOS TwinLogic tests. Already-canonical kg must not be rounded.
    expect(displayToKg(0.0021, "metric")).toBe(0.0021);
    expect(displayToKg(0.0000001, "metric")).toBe(0.0000001);
    expect(displayToKg(45, "imperial")).toBeCloseTo(45 * KG_PER_LB, 3);
    // round-trip: enter 225 lb, store kg, display again → 225 lb
    expect(kgToDisplay(displayToKg(225, "imperial"), "imperial")).toBe(225);
  });

  it("weightUnitLabel + formatWeight", () => {
    expect(weightUnitLabel("metric")).toBe("kg");
    expect(weightUnitLabel("imperial")).toBe("lb");
    expect(formatWeight(80, "metric")).toBe("80 kg");
    expect(formatWeight(displayToKg(180, "imperial"), "imperial")).toBe("180 lb");
  });
});

describe("plateBreakdown (both unit systems)", () => {
  it("metric loads a 20 kg bar from standard kg plates", () => {
    const r = plateBreakdown(100, "metric"); // 40/side → 25+15
    expect(r.unit).toBe("kg");
    expect(r.bar).toBe(20);
    expect(r.remainder).toBe(0);
    expect(r.perSide.reduce((t, p) => t + p.plate * p.count, 0)).toBe(40);
  });

  it("imperial loads a 45 lb bar in lb", () => {
    // 225 lb total (a plate per side): (225-45)/2 = 90 lb/side → 45+45
    const r = plateBreakdown(225 * KG_PER_LB, "imperial");
    expect(r.unit).toBe("lb");
    expect(r.bar).toBe(45);
    expect(r.perSide[0]).toEqual({ plate: 45, count: 2 });
    expect(r.remainder).toBeCloseTo(0, 2);
    expect(LB_PLATES[0]).toBe(45);
    expect(LB_PLATES[LB_PLATES.length - 1]).toBe(2.5);
  });

  // The REAL input path: the editor stores displayToKg(entered lb) (3 dp canonical kg), which
  // round-trips fractionally BELOW the entered value (225 lb → 102.058 kg → 224.99938 lb).
  // The pre-greedy snap to the 0.5 lb display grid must absorb that, or the greedy loop
  // drops a big plate (225 lb read "45+35+10 per side" instead of 2×45).
  it("imperial: snaps the stored-kg round-trip so exact plate loads survive displayToKg", () => {
    const r225 = plateBreakdown(displayToKg(225, "imperial"), "imperial");
    expect(r225.perSide).toEqual([{ plate: 45, count: 2 }]);
    expect(r225.remainder).toBe(0);
    for (const [lb, perSide] of [
      [135, [{ plate: 45, count: 1 }]],
      [185, [{ plate: 45, count: 1 }, { plate: 25, count: 1 }]],
      [315, [{ plate: 45, count: 3 }]],
      [405, [{ plate: 45, count: 4 }]],
    ] as const) {
      const r = plateBreakdown(displayToKg(lb, "imperial"), "imperial");
      expect(r.perSide).toEqual(perSide);
      expect(r.remainder).toBe(0);
    }
  });

  it("metric: snaps the target to the 0.25 kg display grid before loading", () => {
    // A float-noisy stored value a hair under 100 kg still loads the exact 40 kg/side.
    const r = plateBreakdown(99.999, "metric");
    expect(r.perSide.reduce((t, p) => t + p.plate * p.count, 0)).toBe(40);
    expect(r.remainder).toBe(0);
  });

  it("reports a non-loadable remainder", () => {
    // 101 kg → 40.5/side; smallest kg plate 1.25 → 0.5 left
    expect(plateBreakdown(101, "metric").remainder).toBeCloseTo(0.5, 2);
    // 226 lb → 90.5/side; smallest lb plate 2.5 → 0.5 lb left
    expect(plateBreakdown(displayToKg(226, "imperial"), "imperial").remainder).toBeCloseTo(0.5, 1);
  });
});

describe("warmupLadder", () => {
  it("metric: bar×10 then 40/60/80% rounded to 2.5 kg, inside (bar, working)", () => {
    const steps = warmupLadder(100, "metric");
    expect(steps).toEqual([
      { weightKg: 20, reps: 10 }, // bar
      { weightKg: 40, reps: 8 },
      { weightKg: 60, reps: 5 },
      { weightKg: 80, reps: 3 },
    ]);
  });

  it("drops steps at/below the bar and at/above the working weight", () => {
    // working 40 kg: 40% = 16 → ≤ bar dropped; 60% = 25 kept; 80% = 32.5 kept
    expect(warmupLadder(40, "metric")).toEqual([
      { weightKg: 20, reps: 10 },
      { weightKg: 25, reps: 5 },
      { weightKg: 32.5, reps: 3 },
    ]);
    // working at/below the bar → no steps at all
    expect(warmupLadder(20, "metric")).toEqual([]);
    expect(warmupLadder(0, "metric")).toEqual([]);
  });

  it("imperial: computes in lb with 5 lb steps off a 45 lb bar, returns canonical kg", () => {
    const workingKg = 225 * KG_PER_LB; // 225 lb working
    const steps = warmupLadder(workingKg, "imperial");
    // bar 45×10, then 40% of 225 = 90, 60% = 135, 80% = 180 (all multiples of 5 lb)
    const lbs = steps.map((s) => Math.round(s.weightKg / KG_PER_LB));
    expect(lbs).toEqual([45, 90, 135, 180]);
    expect(steps.map((s) => s.reps)).toEqual([10, 8, 5, 3]);
  });
});

describe("weeklyGoalStreak", () => {
  const week = (monday: string, n: number) =>
    Array.from({ length: n }, (_, i) => makeSession({ performed_on: addDays(monday, i) }));

  it("counts consecutive on-target weeks back from the current week when it meets target", () => {
    const sessions = [
      ...week("2026-06-29", 3), // two weeks ago
      ...week("2026-07-06", 3), // last week
      ...week("2026-07-13", 3), // current week (today Wed 07-15)
    ];
    expect(weeklyGoalStreak(sessions, 3, "2026-07-15")).toBe(3);
  });

  it("skips an in-progress current week that hasn't hit target yet", () => {
    const sessions = [...week("2026-06-29", 3), ...week("2026-07-06", 3), ...week("2026-07-13", 1)];
    expect(weeklyGoalStreak(sessions, 3, "2026-07-15")).toBe(2); // counts from last week
  });

  it("breaks on a below-target week and handles empty history", () => {
    const sessions = [...week("2026-06-22", 3), ...week("2026-07-06", 3)]; // gap week 06-29
    expect(weeklyGoalStreak(sessions, 3, "2026-07-15")).toBe(1);
    expect(weeklyGoalStreak([], 3, "2026-07-15")).toBe(0);
    // non-positive target falls back to 3
    expect(weeklyGoalStreak(sessions, 0, "2026-07-15")).toBe(1);
  });
});

describe("session load + ACWR", () => {
  const ratedSession = (d: string, mins: number, rpe: number | null) =>
    makeSession({
      performed_on: d,
      duration_min: mins,
      exercises: [makeExercise({ sets: [makeSet({ weight: 100, reps: 5, rpe })] })],
    });

  it("avgSessionRpe averages completed working/failure/amrap sets, fallback 6", () => {
    const ws = makeSession({
      exercises: [
        makeExercise({
          sets: [
            makeSet({ rpe: 8 }),
            makeSet({ rpe: 9, set_type: "failure" }),
            makeSet({ rpe: 10, set_type: "warmup" }), // excluded (warmup)
            makeSet({ rpe: 10, set_type: "drop" }), // excluded (drop)
            makeSet({ rpe: 10, completed: false }), // excluded (incomplete)
          ],
        }),
      ],
    });
    expect(avgSessionRpe(ws)).toBeCloseTo(8.5, 6);
    expect(avgSessionRpe(makeSession())).toBe(6); // fallback
  });

  it("sessionLoad = minutes × avg RPE, 0 without a duration", () => {
    expect(sessionLoad(ratedSession("2026-07-01", 60, 8))).toBe(480);
    expect(sessionLoad(makeSession({ exercises: [makeExercise({ sets: [makeSet({ rpe: 8 })] })] }))).toBe(0);
  });

  it("sessionLoad keeps the unrounded float product (canonical — Android drops its int rounding)", () => {
    const ws = makeSession({
      duration_min: 45,
      exercises: [makeExercise({ sets: [makeSet({ rpe: 7 }), makeSet({ rpe: 8 })] })],
    });
    expect(sessionLoad(ws)).toBeCloseTo(337.5, 6); // 45 min × avg RPE 7.5 — never rounded
  });

  it("acwr: acute 7d vs chronic 28d/4, building under 21 days of history", () => {
    const today = "2026-07-28";
    const sessions = [
      ratedSession("2026-07-01", 60, 6), // 28d window edge (starts the history clock)
      ratedSession("2026-07-10", 60, 6),
      ratedSession("2026-07-17", 60, 6),
      ratedSession("2026-07-24", 60, 6), // acute window (last 7 days)
      ratedSession("2026-07-27", 60, 6), // acute window
    ];
    const r = acwr(sessions, today);
    expect(r.building).toBe(false); // history since 07-01 (> 21 days)
    expect(r.acute).toBe(720); // 2 × 360
    expect(r.chronic).toBe(450); // 5 × 360 / 4
    expect(r.ratio).toBeCloseTo(1.6, 2);
  });

  it("acwr flags a building baseline and a <1 chronic as null ratio", () => {
    const r = acwr([ratedSession("2026-07-26", 60, 6)], "2026-07-28");
    expect(r.building).toBe(true);
    expect(r.ratio).not.toBeNull(); // ratio computes; display gate is `building`
    expect(acwr([], "2026-07-28")).toEqual({ acute: 0, chronic: 0, ratio: null, building: true });
  });

  it("acwrLabel bands + baseline line", () => {
    expect(acwrLabel(null, false)).toBe("Building your baseline");
    expect(acwrLabel(1.0, true)).toBe("Building your baseline");
    expect(acwrLabel(0.5, false)).toMatch(/^Easy week/);
    expect(acwrLabel(1.0, false)).toMatch(/^Productive zone/);
    expect(acwrLabel(1.3, false)).toMatch(/^Productive zone/); // inclusive upper bound
    expect(acwrLabel(1.4, false)).toMatch(/^Ramping fast/);
    expect(acwrLabel(1.6, false)).toMatch(/^Spike/);
  });
});

describe("progressionHint", () => {
  it("suggests +2.5 kg when all working sets share a weight and every reps ≥ 8", () => {
    const sets = [makeSet({ weight: 80, reps: 8 }), makeSet({ weight: 80, reps: 9 })];
    const h = progressionHint(sets, "metric");
    expect(h).toEqual({ kind: "add_weight", lastWeightKg: 80, newWeightKg: 82.5, sets: 2, minReps: 8 });
  });

  it("suggests +5 lb (in kg) under imperial", () => {
    const w = 100 * KG_PER_LB; // an even 100 lb
    const h = progressionHint([makeSet({ weight: w, reps: 10 })], "imperial");
    expect(h?.kind).toBe("add_weight");
    if (h?.kind === "add_weight") {
      expect(h.newWeightKg).toBeCloseTo(105 * KG_PER_LB, 2);
    }
  });

  it("suggests a rep when uniform weight but reps below 8", () => {
    const sets = [makeSet({ weight: 80, reps: 8 }), makeSet({ weight: 80, reps: 6 })];
    expect(progressionHint(sets, "metric")).toEqual({
      kind: "add_rep",
      lastWeightKg: 80,
      sets: 2,
      minReps: 6,
    });
  });

  it("null for mixed weights, no working sets, or warmup/incomplete-only", () => {
    expect(progressionHint([makeSet({ weight: 80, reps: 8 }), makeSet({ weight: 85, reps: 8 })], "metric")).toBeNull();
    expect(progressionHint([], "metric")).toBeNull();
    expect(progressionHint([makeSet({ weight: 80, reps: 8, set_type: "warmup" })], "metric")).toBeNull();
    expect(progressionHint([makeSet({ weight: 80, reps: 8, completed: false })], "metric")).toBeNull();
    expect(progressionHint([makeSet({ weight: null, reps: 8 })], "metric")).toBeNull();
  });
});

describe("sessionSpanForSave", () => {
  it("live mode stamps the run from startedAtMs to now", () => {
    const t0 = Date.UTC(2026, 6, 20, 10, 0, 0);
    const t1 = Date.UTC(2026, 6, 20, 10, 45, 0);
    expect(sessionSpanForSave(true, t0, undefined, null, t1)).toEqual({
      started_at: "2026-07-20T10:00:00.000Z",
      ended_at: "2026-07-20T10:45:00.000Z",
    });
  });

  it("EDIT preserves the existing recorded span (regression: a title-fix edit must not wipe a live session's duration)", () => {
    const session = makeSession({
      started_at: "2026-07-19T18:00:00Z",
      ended_at: "2026-07-19T18:50:00Z",
    });
    expect(sessionSpanForSave(false, null, session)).toEqual({
      started_at: "2026-07-19T18:00:00Z",
      ended_at: "2026-07-19T18:50:00Z",
    });
    // an edited retrospective session keeps its (null) span explicit — the PUT is a full replace
    expect(sessionSpanForSave(false, null, makeSession())).toEqual({
      started_at: null,
      ended_at: null,
    });
  });

  it("a fresh retrospective log sends neither key", () => {
    expect(sessionSpanForSave(false, null, undefined)).toEqual({});
    expect(sessionSpanForSave(true, null, undefined)).toEqual({}); // live but never started
  });
});

// TWIN vectors: Android WorkoutSaveRequirementTest.kt / iOS WorkoutSaveRequirementTests.swift.
describe("workout length corrections", () => {
  it("trusts a live clock up to three hours, then needs a typed length within it", () => {
    for (const [elapsed, typed, seconds] of [
      [2400, "", 2400], [10800, "", 10800], [10801, "", null], [82800, "40", 2400], [82800, "1:02:10", 3730],
      [12630, "3:30", 12600], [82800, "1:15 ", 4500], [82800, "45:30", null],
      [82800, "23:00:00", 82800], [82800, "23:00:01", null], [82800, "0", null], [82800, "abc", null],
    ] as const) expect(liveWorkoutSeconds(elapsed, typed), `${elapsed} ${typed}`).toBe(seconds);
    expect(realLengthPrompt(83100)).toBe("The clock ran for 23h 5m. How long was the workout?");
  });

  it("opens an edit on the length the card shows", () => {
    const span = { started_at: "2026-07-19T18:00:00", ended_at: "2026-07-19T18:50:00Z" };
    expect(sessionDurationInput(makeSession({ ...span, duration_min: 45 }))).toBe("50:00");
    expect(sessionDurationInput(makeSession({ ...span, duration_min: 45, source: "strava" }))).toBe("45:00");
    expect(sessionDurationInput(makeSession({ duration_min: 45 }))).toBe("45:00");
    expect(sessionDurationInput(makeSession({ duration_min: 0 }))).toBe("0:00");
    expect(sessionDurationInput(makeSession())).toBe("");
  });

  it("a typed length moves the recorded end, never Strava's", () => {
    const span = { started_at: "2026-07-19T18:00:00", ended_at: "2026-07-20T17:00:00Z" };
    expect(sessionSpanForSave(false, null, makeSession(span), 2700))
      .toEqual({ started_at: span.started_at, ended_at: "2026-07-19T18:45:00.000Z" });
    expect(sessionSpanForSave(false, null, makeSession({ ...span, source: "strava" }), 2700)).toEqual(span);
    expect(sessionSpanForSave(false, null, makeSession({ ...span, ended_at: null }), 2700))
      .toEqual({ ...span, ended_at: null });
  });
});

describe("progressTrendBaseline", () => {
  // Mirrors the Kotlin TwinLogicTest vectors: the trend chip compares latest vs
  // the closest point ≥ 30 days older, falling back to the earliest point.
  const pt = (date: string) => ({ date, e1rm: 100, topWeight: 80, volume: 1000, topReps: 8 });

  it("prefers the closest point at least 30 days older than the latest", () => {
    const pts = [pt("2026-05-01"), pt("2026-06-15"), pt("2026-07-14"), pt("2026-07-20")];
    expect(progressTrendBaseline(pts)?.date).toBe("2026-06-15"); // closest ≤ 2026-06-20
  });

  it("falls back to the earliest point when everything is recent", () => {
    const recent = [pt("2026-07-10"), pt("2026-07-20")];
    expect(progressTrendBaseline(recent)?.date).toBe("2026-07-10");
    // a single point compares against itself (flat → renders "up")
    expect(progressTrendBaseline([pt("2026-07-20")])?.date).toBe("2026-07-20");
  });

  it("is undefined only with no history at all", () => {
    expect(progressTrendBaseline([])).toBeUndefined();
  });
});

describe("mm:ss parse/format + unit-aware pace", () => {
  it("parseMinSec accepts mm:ss and plain minutes", () => {
    expect(parseMinSec("27:35")).toBe(27 * 60 + 35);
    expect(parseMinSec("0:45")).toBe(45);
    expect(parseMinSec("27")).toBe(27 * 60);
    expect(parseMinSec("27.5")).toBe(1650);
    expect(parseMinSec("  5:05 ")).toBe(305); // trimmed
  });

  // Canonical superset semantics, pinned to the Android twin (parseDurationToSecondsW):
  // h:mm:ss works, and mm:ss seconds may exceed 59 ("1:90" = 150 s).
  it("parseMinSec accepts h:mm:ss and mm:ss with seconds over 59 (twin semantics)", () => {
    expect(parseMinSec("1:02:10")).toBe(3600 + 2 * 60 + 10);
    expect(parseMinSec("0:00:30")).toBe(30);
    expect(parseMinSec("5:75")).toBe(5 * 60 + 75); // seconds > 59 allowed
    expect(parseMinSec("1:90")).toBe(150);
  });

  it("parseMinSec rejects invalid input", () => {
    expect(parseMinSec("")).toBeNull();
    expect(parseMinSec("abc")).toBeNull();
    expect(parseMinSec("-3")).toBeNull();
    expect(parseMinSec("-1:30")).toBeNull(); // negative parts
    expect(parseMinSec("1:2:3:4")).toBeNull(); // too many parts
    expect(parseMinSec("1:")).toBeNull();
  });

  it("formatMinSec renders m:ss and round-trips", () => {
    expect(formatMinSec(1655)).toBe("27:35");
    expect(formatMinSec(45)).toBe("0:45");
    expect(formatMinSec(null)).toBe("");
    expect(formatMinSec(0)).toBe("");
    expect(parseMinSec(formatMinSec(1655))).toBe(1655);
  });

  it("formatPaceIn: min/km metric, min/mi imperial", () => {
    expect(formatPaceIn(1000, 300, "metric")).toBe("5:00 /km");
    expect(formatPaceIn(0, 300, "imperial")).toBe("—");
    // 1 mile in 480 s → 8:00 /mi
    expect(formatPaceIn(1609.344, 480, "imperial")).toBe("8:00 /mi");
    // matches the metric twin for the same input
    expect(formatPaceIn(1000, 305, "metric")).toBe(formatPace(1000, 305));
  });
});

describe("recentExercises", () => {
  it("returns distinct exercises, most recent session first, capped", () => {
    const sessions = [
      makeSession({
        performed_on: "2026-07-01",
        exercises: [makeExercise({ name: "Squat" }), makeExercise({ name: "Old Move" })],
      }),
      makeSession({
        performed_on: "2026-07-10",
        exercises: [
          makeExercise({ name: "Bench", catalog_item_id: "c9" }),
          makeExercise({ name: "squat" }), // dedupes case-insensitively vs older Squat
        ],
      }),
    ];
    const r = recentExercises(sessions);
    expect(r.map((x) => x.name)).toEqual(["Bench", "squat", "Old Move"]);
    expect(r[0].catalog_item_id).toBe("c9");
    expect(recentExercises(sessions, 1)).toHaveLength(1);
    expect(recentExercises([])).toEqual([]);
  });
});

describe("activityBreakdown", () => {
  it("aggregates minutes + counts per activity_type, sorted desc", () => {
    const sessions = [
      makeSession({ activity_type: "running", started_at: "2026-07-01T10:00:00Z", ended_at: "2026-07-01T10:30:00Z" }),
      makeSession({ activity_type: "running", started_at: "2026-07-02T10:00:00Z", ended_at: "2026-07-02T10:20:00Z" }),
      makeSession({ activity_type: "yoga", started_at: "2026-07-03T10:00:00Z", ended_at: "2026-07-03T11:00:00Z" }),
    ];
    const b = activityBreakdown(sessions);
    expect(b[0]).toEqual({ activity: "yoga", minutes: 60, sessions: 1 }); // most minutes first
    expect(b[1]).toEqual({ activity: "running", minutes: 50, sessions: 2 });
    expect(activityBreakdown([])).toEqual([]);
  });
});

describe("exact duration seconds", () => {
/* WORKOUT_SECONDS_VECTORS_V1_BEGIN
[
{"name":"route wins","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":40,"moving_seconds":1950,"source":"strava","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"route zero wins","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":40,"moving_seconds":0,"source":"strava","completed_set_seconds":0,"seconds":0,"available":true},
{"name":"vendor moving","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":32.5,"moving_seconds":null,"source":"strava","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"vendor zero","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":0,"moving_seconds":null,"source":"strava","completed_set_seconds":0,"seconds":0,"available":true},
{"name":"manual span","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":40,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"manual fractional","started_at":null,"ended_at":null,"duration_min":32.5,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"subsecond","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30.250Z","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950.25,"available":true},
{"name":"missing","started_at":null,"ended_at":null,"duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":0,"available":false},
{"name":"reversed span fallback","started_at":"2026-10-16T10:32:30Z","ended_at":"2026-10-16T10:00:00Z","duration_min":32.5,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"bad span fallback","started_at":"not-a-date","ended_at":"2026-10-16T10:32:30Z","duration_min":32.5,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"completed sets","started_at":null,"ended_at":null,"duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":1950,"seconds":1950,"available":true},
{"name":"negative route fallback","started_at":null,"ended_at":null,"duration_min":32.5,"moving_seconds":-1,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"negative vendor fallback","started_at":"2026-10-16T10:00:00Z","ended_at":"2026-10-16T10:32:30Z","duration_min":-1,"moving_seconds":null,"source":"strava","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"invalid end fallback","started_at":"2026-10-16T10:00:00Z","ended_at":"not-a-date","duration_min":32.5,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"epoch zero","started_at":"1970-01-01T00:00:00Z","ended_at":"1970-01-01T00:32:30Z","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"London spring","started_at":"2026-03-29T00:45:00+00:00","ended_at":"2026-03-29T02:17:30+01:00","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"London autumn","started_at":"2026-10-25T01:45:00+01:00","ended_at":"2026-10-25T01:17:30+00:00","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"Kathmandu","started_at":"2026-10-16T10:00:00+05:45","ended_at":"2026-10-16T10:32:30+05:45","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"naive UTC across London spring","started_at":"2026-03-29T00:45:00","ended_at":"2026-03-29T01:17:30","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"naive start offset end","started_at":"2026-10-16T10:00:00","ended_at":"2026-10-16T11:32:30+01:00","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"offset start naive end","started_at":"2026-10-16T15:45:00+05:45","ended_at":"2026-10-16T10:32:30","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1950,"available":true},
{"name":"editor minutes round trip","started_at":null,"ended_at":null,"duration_min":8.416666666666666,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":505,"available":true,"distance_m":2000,"pace":"4:13 /km"},
{"name":"millisecond pace boundary","started_at":"2026-10-16T10:00:00.000600Z","ended_at":"2026-10-16T10:32:27.400400Z","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":1947.4,"available":true,"distance_m":5200,"pace":"6:15 /km"},
{"name":"negative epoch millisecond floor","started_at":"1969-12-31T23:59:59.999600Z","ended_at":"1970-01-01T00:00:00.000400Z","duration_min":null,"moving_seconds":null,"source":"manual","completed_set_seconds":0,"seconds":0.001,"available":true}
]
WORKOUT_SECONDS_VECTORS_V1_END */
  const vectors = [
    {"name": "route wins", "started_at": "2026-10-16T10:00:00Z", "ended_at": "2026-10-16T10:32:30Z", "duration_min": 40, "moving_seconds": 1950, "source": "strava", "completed_set_seconds": 0, "seconds": 1950, "available": true},
    {"name": "route zero wins", "started_at": "2026-10-16T10:00:00Z", "ended_at": "2026-10-16T10:32:30Z", "duration_min": 40, "moving_seconds": 0, "source": "strava", "completed_set_seconds": 0, "seconds": 0, "available": true},
    {"name": "vendor moving", "started_at": "2026-10-16T10:00:00Z", "ended_at": "2026-10-16T10:32:30Z", "duration_min": 32.5, "moving_seconds": null, "source": "strava", "completed_set_seconds": 0, "seconds": 1950, "available": true},
    {"name": "vendor zero", "started_at": "2026-10-16T10:00:00Z", "ended_at": "2026-10-16T10:32:30Z", "duration_min": 0, "moving_seconds": null, "source": "strava", "completed_set_seconds": 0, "seconds": 0, "available": true},
    {"name": "manual span", "started_at": "2026-10-16T10:00:00Z", "ended_at": "2026-10-16T10:32:30Z", "duration_min": 40, "moving_seconds": null, "source": "manual", "completed_set_seconds": 0, "seconds": 1950, "available": true},
    {"name": "manual fractional", "started_at": null, "ended_at": null, "duration_min": 32.5, "moving_seconds": null, "source": "manual", "completed_set_seconds": 0, "seconds": 1950, "available": true},
    {"name": "subsecond", "started_at": "2026-10-16T10:00:00Z", "ended_at": "2026-10-16T10:32:30.250Z", "duration_min": null, "moving_seconds": null, "source": "manual", "completed_set_seconds": 0, "seconds": 1950.25, "available": true},
    {"name": "missing", "started_at": null, "ended_at": null, "duration_min": null, "moving_seconds": null, "source": "manual", "completed_set_seconds": 0, "seconds": 0, "available": false},
    {"name": "reversed span fallback", "started_at": "2026-10-16T10:32:30Z", "ended_at": "2026-10-16T10:00:00Z", "duration_min": 32.5, "moving_seconds": null, "source": "manual", "completed_set_seconds": 0, "seconds": 1950, "available": true},
    {"name": "bad span fallback", "started_at": "not-a-date", "ended_at": "2026-10-16T10:32:30Z", "duration_min": 32.5, "moving_seconds": null, "source": "manual", "completed_set_seconds": 0, "seconds": 1950, "available": true},
    {"name": "completed sets", "started_at": null, "ended_at": null, "duration_min": null, "moving_seconds": null, "source": "manual", "completed_set_seconds": 1950, "seconds": 1950, "available": true},
    {"name": "negative route fallback", "started_at": null, "ended_at": null, "duration_min": 32.5, "moving_seconds": -1, "source": "manual", "completed_set_seconds": 0, "seconds": 1950, "available": true},
    {"name": "negative vendor fallback", "started_at": "2026-10-16T10:00:00Z", "ended_at": "2026-10-16T10:32:30Z", "duration_min": -1, "moving_seconds": null, "source": "strava", "completed_set_seconds": 0, "seconds": 1950, "available": true},
    {"name": "invalid end fallback", "started_at": "2026-10-16T10:00:00Z", "ended_at": "not-a-date", "duration_min": 32.5, "moving_seconds": null, "source": "manual", "completed_set_seconds": 0, "seconds": 1950, "available": true},
    {"name": "epoch zero", "started_at": "1970-01-01T00:00:00Z", "ended_at": "1970-01-01T00:32:30Z", "duration_min": null, "moving_seconds": null, "source": "manual", "completed_set_seconds": 0, "seconds": 1950, "available": true},
    {"name": "London spring", "started_at": "2026-03-29T00:45:00+00:00", "ended_at": "2026-03-29T02:17:30+01:00", "duration_min": null, "moving_seconds": null, "source": "manual", "completed_set_seconds": 0, "seconds": 1950, "available": true},
    {"name": "London autumn", "started_at": "2026-10-25T01:45:00+01:00", "ended_at": "2026-10-25T01:17:30+00:00", "duration_min": null, "moving_seconds": null, "source": "manual", "completed_set_seconds": 0, "seconds": 1950, "available": true},
    {"name": "Kathmandu", "started_at": "2026-10-16T10:00:00+05:45", "ended_at": "2026-10-16T10:32:30+05:45", "duration_min": null, "moving_seconds": null, "source": "manual", "completed_set_seconds": 0, "seconds": 1950, "available": true},
    {"name": "naive UTC across London spring", "started_at": "2026-03-29T00:45:00", "ended_at": "2026-03-29T01:17:30", "duration_min": null, "moving_seconds": null, "source": "manual", "completed_set_seconds": 0, "seconds": 1950, "available": true},
    {"name": "naive start offset end", "started_at": "2026-10-16T10:00:00", "ended_at": "2026-10-16T11:32:30+01:00", "duration_min": null, "moving_seconds": null, "source": "manual", "completed_set_seconds": 0, "seconds": 1950, "available": true},
    {"name": "offset start naive end", "started_at": "2026-10-16T15:45:00+05:45", "ended_at": "2026-10-16T10:32:30", "duration_min": null, "moving_seconds": null, "source": "manual", "completed_set_seconds": 0, "seconds": 1950, "available": true},
    {"name": "editor minutes round trip", "started_at": null, "ended_at": null, "duration_min": 8.416666666666666, "moving_seconds": null, "source": "manual", "completed_set_seconds": 0, "seconds": 505, "available": true, "distance_m": 2000, "pace": "4:13 /km"},
    {"name": "millisecond pace boundary", "started_at": "2026-10-16T10:00:00.000600Z", "ended_at": "2026-10-16T10:32:27.400400Z", "duration_min": null, "moving_seconds": null, "source": "manual", "completed_set_seconds": 0, "seconds": 1947.4, "available": true, "distance_m": 5200, "pace": "6:15 /km"},
    {"name": "negative epoch millisecond floor", "started_at": "1969-12-31T23:59:59.999600Z", "ended_at": "1970-01-01T00:00:00.000400Z", "duration_min": null, "moving_seconds": null, "source": "manual", "completed_set_seconds": 0, "seconds": 0.001, "available": true},
  ];
  it.each(vectors)("$name", (v) => {
    const ws = makeSession({ ...v, exercises: [makeExercise({ sets: [makeSet({ duration_seconds: v.completed_set_seconds })] })] });
    expect(sessionDurationSeconds(ws)).toBe(v.seconds);
    expect(sessionDurationMinutes(ws)).toBe(v.seconds / 60);
    if (v.distance_m != null) expect(formatPace(v.distance_m, sessionDurationSeconds(ws))).toBe(v.pace);
  });
  it("sums only completed positive finite durations, including warmups", () => {
    const ws = makeSession({ exercises: [makeExercise({ sets: [
      makeSet({ duration_seconds: 1900, set_type: "warmup" }), makeSet({ duration_seconds: 50 }),
      makeSet({ duration_seconds: 900, completed: false }), makeSet({ duration_seconds: -10 }),
      makeSet({ duration_seconds: NaN }), makeSet({ duration_seconds: Infinity }),
    ] })] });
    expect(sessionDurationSeconds(ws)).toBe(1950);
    expect(sessionDurationMinutes(ws)).toBe(32.5);
  });
  it("normalises Strava editor minutes before pace formatting", () => {
    const ws = makeSession({ source: "strava", duration_min: 505 / 60 });
    expect(sessionDurationSeconds(ws)).toBe(505);
    expect(formatPace(2000, sessionDurationSeconds(ws))).toBe("4:13 /km");
  });
  it.each([NaN, Infinity, -Infinity, -0.000001])("skips invalid historical numbers: %s", (invalid) => {
    expect(sessionDurationSeconds(makeSession({ moving_seconds: invalid, source: "strava", duration_min: invalid,
      started_at: "2026-10-16T10:00:00Z", ended_at: "2026-10-16T10:32:30Z" }))).toBe(1950);
  });
});

describe("unrounded exercise arithmetic", () => {
  it("keeps seconds through pace, PR order, calories and aggregation", () => {
    const run = makeSession({ duration_min: 32.5, total_distance_m: 5200,
      exercises: [makeExercise({ sets: [makeSet({ rpe: 6 })] })] });
    expect(formatDuration(sessionDurationSeconds(run))).toBe("32m 30s");
    expect(formatDistance(5200)).toBe("5.20 km");
    expect(formatPace(5200, sessionDurationSeconds(run))).toBe("6:15 /km");
    expect(cardioPRs([run]).fastestPaceSecPerKm).toBe(375);
    expect(sessionLoad(run)).toBe(195);
    expect(metCalories(6, 70, sessionDurationMinutes(run))).toBeCloseTo(238.875, 9);
    expect(activeMinutes(run, true)).toBe(65);
    expect(activityBreakdown([run, run])[0].minutes).toBe(65);
    const faster = makeSession({ duration_min: 32.499, total_distance_m: 5200 });
    expect(cardioPRs([run, faster]).fastestPaceSecPerKm).toBeCloseTo(32.499 * 60 / 5.2, 10);
    expect(cardioPRs([faster]).longestDurationSec).toBeCloseTo(1949.94, 10);
    expect(activityBreakdown([faster])[0].minutes).toBe(32.499);
    expect(cardioPRs([makeSession({ duration_min: 1, total_distance_m: 399.999 })]).fastestPaceSecPerKm).toBeNull();
    expect(cardioPRs([makeSession({ duration_min: 2.5, total_distance_m: 400 })]).fastestPaceSecPerKm).toBe(375);
    expect(cardioPRs([makeSession({ moving_seconds: 0, duration_min: 32.5, total_distance_m: 5200 })]).fastestPaceSecPerKm).toBeNull();
  });
  it("rounds total display seconds before decomposing them", () => {
    expect(formatDuration(59.6)).toBe("1m");
    expect(formatDuration(3599.6)).toBe("1h 0m");
    expect(formatPace(1000, 374.5)).toBe("6:15 /km");
    expect(formatPaceIn(1609.344, 374.5, "imperial")).toBe("6:15 /mi");
  });
  it("retains fractional full and partial split times", () => {
    const points: RoutePoint[] = [
      { lat: 0, lng: 0, t: 0 }, { lat: 0, lng: 0.01, t: 400.25 },
      { lat: 0, lng: 0.015, t: 600.5 },
    ];
    const [full, tail] = routeSplits(points);
    expect(full.seconds).toBe(400.25);
    expect(tail.seconds).toBe(200.25);
    expect(tail.pace).toBe(formatPace(tail.distanceM, 200.25));
    for (const times of [[undefined, undefined, undefined], [1, 1, 1], [10, 5, 0]]) {
      expect(routeSplits(points.map((p, i) => ({ ...p, t: times[i] }))).every((s) => s.pace === "—")).toBe(true);
    }
    expect(routeSplits([{ lat: 0, lng: 0, t: 0 }, { lat: 0, lng: 0.00001, t: 1 }])).toEqual([]);
  });
});

describe("elapsed span is UTC, never device-local (review r2)", () => {
  const previousTz = process.env.TZ;
  beforeAll(() => {
    // A naive timestamp read in the device zone gave "Elapsed: 1h 32m" in London (BST) for a
    // 32m 30s session; every elapsed label must use sessionElapsedSeconds.
    process.env.TZ = "Europe/London";
  });
  afterAll(() => {
    if (previousTz === undefined) delete process.env.TZ;
    else process.env.TZ = previousTz;
  });
  it("reads a naive start as UTC against an offset end", () => {
    expect(
      sessionElapsedSeconds({ started_at: "2026-10-16T10:00:00", ended_at: "2026-10-16T11:32:30+01:00" }),
    ).toBe(1950);
    expect(
      sessionElapsedSeconds({ started_at: "2026-10-16T10:00:00", ended_at: "2026-10-16T10:32:30" }),
    ).toBe(1950);
  });
  it("is zero for a missing, unparseable or reversed span", () => {
    expect(sessionElapsedSeconds({ started_at: null, ended_at: "2026-10-16T10:32:30Z" })).toBe(0);
    expect(sessionElapsedSeconds({ started_at: "nope", ended_at: "2026-10-16T10:32:30Z" })).toBe(0);
    expect(
      sessionElapsedSeconds({ started_at: "2026-10-16T10:32:30Z", ended_at: "2026-10-16T10:00:00Z" }),
    ).toBe(0);
  });
});

// same vectors in WorkoutDurationEntryTest.kt / WorkoutDurationEntryTests.swift.
describe("decimal duration entry", () => {
  it.each([["6,2",372],["6.2",372],["2:29",149],["1:02:10",3730],["35791394:07",2147483647],["596523:14:07",2147483647]] as const)("keeps seconds for %s", (raw,n) => expect(parseMinSec(raw)).toBe(n));
  it.each(["1e3","1,234,5","1 234","Infinity", ...["35791394.2", "35791394,2", "2147483647:00", "596523:14:08", "9223372036854775807:00", "0:9223372036854775807", "9".repeat(308) + ".5", "9".repeat(308) + ",5", "9".repeat(308) + ":00"]])("refuses overflow or malformed %s without throwing", raw => { expect(() => parseMinSec(raw)).not.toThrow(); expect(parseMinSec(raw)).toBeNull(); });
});

// TWIN: Android WorkoutSaveRequirementTest.kt ↔ iOS WorkoutSaveRequirementTests.swift, same cases.
describe("workoutSaveRequirement", () => {
  it("lets a duration stand alone outside the strength view", () => {
    for (const a of ["walking", "running", "cycling", "swimming", "rowing", "hiit", "yoga", "pilates", "sport", "other"]) {
      expect(workoutSaveRequirement(a, 60, [])).toBeNull();
    }
  });
  it("still needs sets for strength workouts, routines and any exercise added", () => {
    expect(workoutSaveRequirement("strength_training", 60, [])).toBe("Add an exercise with at least one set.");
    expect(workoutSaveRequirement("walking", 60, [], true)).toBe("Add an exercise with at least one set.");
    expect(workoutSaveRequirement("walking", 60, [0])).toBe("Add at least one set to each exercise.");
    expect(workoutSaveRequirement("walking", 60, [1, 0])).toBe("Add at least one set to each exercise.");
    expect(workoutSaveRequirement("strength_training", null, [1])).toBeNull();
  });
  it("asks for a duration when there is nothing else", () => {
    for (const seconds of [null, 0, -1]) {
      expect(workoutSaveRequirement("walking", seconds, []))
        .toBe("Enter a duration greater than zero or add an exercise with a set.");
    }
  });
});
