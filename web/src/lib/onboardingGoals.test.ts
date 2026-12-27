import { describe, expect, it } from "vitest";
import fixture from "../../../tests/fixtures/onboarding_goals_v1.json";
import {
  FIRST_STEP_COPY, GOAL_COPY, GOAL_IDS, GOAL_STEPS, availableGoals, firstStepKeys, normalizeGoals,
} from "./onboardingGoals";

// TWIN: shared vectors tests/fixtures/onboarding_goals_v1.json ↔ Android OnboardingGoalsTest.kt
// ↔ iOS OnboardingGoalsTests.swift.

describe("onboarding goal registry", () => {
  it("pins the ids, copy and step table", () => {
    expect([...GOAL_IDS]).toEqual(fixture.goal_ids);
    expect(GOAL_COPY).toEqual(fixture.copy);
    expect(FIRST_STEP_COPY).toEqual(fixture.step_copy);
    expect(GOAL_STEPS).toEqual(fixture.goal_steps);
  });

  it.each(fixture.normalize)("normalizeGoals: $id", (row) => {
    expect(normalizeGoals(row.input)).toEqual(row.expected);
  });

  it.each(fixture.available)("availableGoals: $id", (row) => {
    expect(availableGoals(row.soloMembers)).toEqual(row.expected);
  });

  it.each(fixture.first_steps)("firstStepKeys: $id", (row) => {
    expect(firstStepKeys(row.goals, row.ctx)).toEqual(row.expected);
  });
});
