// TWIN: Android ui/OnboardingGoals.kt ↔ iOS UI/OnboardingGoals.swift — change all three
// together. Pinned by tests/fixtures/onboarding_goals_v1.json (onboardingGoals.test.ts ↔
// OnboardingGoalsTest.kt ↔ OnboardingGoalsTests.swift).
//
// What first-run setup asks a person to pick from, and the first steps Home then suggests.
// Pure — no I/O — so the offline viewer's build can reach it safely.

/** The four goals, in the fixed order setup shows them. */
export const GOAL_IDS = ["condition", "family", "documents", "everyday"] as const;
export type GoalId = (typeof GOAL_IDS)[number];

/** The `onboarding` key of Home's first steps: "done" once setup put the list there, "skipped" once hidden. */
export const FIRST_STEPS_KEY = "first_steps";

export type FirstStepKey = "medication" | "lab" | "person" | "document" | "device" | "reading";

/** What decides which steps a person can do. */
export interface StepContext {
  /** May the person connect devices for the family? */
  canManage: boolean;
  /** A one-person space: nobody to add. */
  soloMembers: boolean;
  medicationsEnabled: boolean;
  labsEnabled: boolean;
  documentsEnabled: boolean;
}

export const GOAL_COPY: Record<GoalId, { title: string; blurb: string }> = {
  condition: { title: "Manage a condition", blurb: "Medicines, results, appointments" },
  family: { title: "Track my family", blurb: "Children, partner, parents" },
  documents: { title: "Store documents", blurb: "Letters, reports, scans" },
  everyday: { title: "Track everyday health", blurb: "Weight, sleep, activity" },
};

export const FIRST_STEP_COPY: Record<FirstStepKey, { title: string; blurb: string }> = {
  medication: { title: "Add a medicine", blurb: "With reminders, if you want them" },
  lab: { title: "Add a lab result", blurb: "Type one in, or upload the report" },
  person: { title: "Add a family member", blurb: "A child, partner or parent" },
  document: { title: "Upload a document", blurb: "A letter, report or scan" },
  device: { title: "Connect a device", blurb: "Bring in readings from a watch or a scale" },
  reading: { title: "Log a reading", blurb: "Weight, blood pressure or glucose" },
};

export const GOAL_STEPS: Record<GoalId, FirstStepKey[]> = {
  condition: ["medication", "lab"],
  family: ["person"],
  documents: ["document"],
  everyday: ["device", "reading"],
};

/** What a short list is topped up with, in this order. */
const GENERAL_STEPS: FirstStepKey[] = ["reading", "document", "medication", "lab"];
const STEPS_WANTED = 4;

/** Keep only known goal ids, once each, in registry order. Anything but an array is `[]`. */
export function normalizeGoals(raw: unknown): GoalId[] {
  if (!Array.isArray(raw)) return [];
  return GOAL_IDS.filter((id) => raw.includes(id));
}

/** The goals this person is offered. "family" is hidden in a one-person space. */
export function availableGoals(soloMembers: boolean): GoalId[] {
  return GOAL_IDS.filter((id) => !(id === "family" && soloMembers));
}

function stepAllowed(key: FirstStepKey, ctx: StepContext): boolean {
  switch (key) {
    case "medication":
      return ctx.medicationsEnabled;
    case "lab":
      return ctx.labsEnabled;
    case "document":
      return ctx.documentsEnabled;
    case "device":
      return ctx.canManage;
    case "person":
      return !ctx.soloMembers;
    default:
      return true;
  }
}

/** Home's first steps: those of the picked goals, topped up to four with general ones, minus what
 *  this person can't do. */
export function firstStepKeys(goals: unknown, ctx: StepContext): FirstStepKey[] {
  const picked = normalizeGoals(goals).flatMap((id) => GOAL_STEPS[id]).filter((key) => stepAllowed(key, ctx));
  const more = GENERAL_STEPS.filter((key) => !picked.includes(key) && stepAllowed(key, ctx));
  return [...picked, ...more.slice(0, Math.max(0, STEPS_WANTED - picked.length))];
}
