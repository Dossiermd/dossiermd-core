import { describe, expect, it } from "vitest";
import fixture from "../../../tests/fixtures/onboarding_goals_v1.json";
import {
  GOAL_COPY,
  GOAL_FOLLOW_UPS,
  GOAL_IDS,
  availableGoals,
  followUpKeys,
  normalizeGoals,
  type GoalContext,
  type GoalId,
} from "./onboardingGoals";

// TWIN: shared vectors tests/fixtures/onboarding_goals_v1.json ↔ Android OnboardingGoalsTest.kt
// ↔ iOS OnboardingGoalsTests.swift.

describe("onboarding goal registry", () => {
  it("pins the ids, copy and follow-up table", () => {
    expect([...GOAL_IDS]).toEqual(fixture.goal_ids);
    expect(GOAL_COPY).toEqual(fixture.copy);
    expect(GOAL_FOLLOW_UPS).toEqual(fixture.follow_ups);
  });

  it.each(fixture.normalize)("normalizeGoals: $id", (row) => {
    expect(normalizeGoals(row.input)).toEqual(row.expected);
  });

  it.each(fixture.available)("availableGoals: $id", (row) => {
    expect(availableGoals(row.ctx as GoalContext)).toEqual(row.expected);
  });

  it.each(fixture.follow_up_keys)("followUpKeys: $id", (row) => {
    expect(followUpKeys(row.goals as GoalId[], row.ctx as GoalContext)).toEqual(row.expected);
  });
});
