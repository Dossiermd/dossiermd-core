// TWIN: Android ui/OnboardingGoals.kt ↔ iOS UI/OnboardingGoals.swift — change all three
// together. Pinned by tests/fixtures/onboarding_goals_v1.json (onboardingGoals.test.ts ↔
// OnboardingGoalsTest.kt ↔ OnboardingGoalsTests.swift).
//
// The onboarding goal registry: which goals the wizard offers and which follow-up steps a set of
// ticked goals produces. Pure — no I/O — so the offline viewer's build can reach it safely.

/** The four goals, in the fixed order the wizard shows them and runs their steps. */
export const GOAL_IDS = ["condition", "family", "documents", "everyday"] as const;
export type GoalId = (typeof GOAL_IDS)[number];

export type FollowUpKey =
  | "medication"
  | "lab"
  | "relatives"
  | "invite"
  | "moreDocuments"
  | "emailIn"
  | "device"
  | "targets";

export interface GoalContext {
  /** Owner/admin role: needed for device, invite and Email-in steps. */
  canManage: boolean;
  /** One-person unit: the "family" goal is hidden. */
  soloMembers: boolean;
  /** One-login unit: nobody to invite, so the invite step is dropped. */
  soloUsers: boolean;
  /** The `email_in` operator flag. */
  emailInEnabled: boolean;
  /** The `medications`, `labs` and `documents` flags: each step needs its own page switched on. */
  medicationsEnabled: boolean;
  labsEnabled: boolean;
  documentsEnabled: boolean;
}

export const GOAL_COPY: Record<GoalId, { title: string; blurb: string }> = {
  condition: {
    title: "Manage a condition",
    blurb: "Keep medications and lab results in one place.",
  },
  family: {
    title: "Track my family",
    blurb: "Add relatives and see your family history.",
  },
  documents: {
    title: "Store documents",
    blurb: "Keep files and forwarded email together.",
  },
  everyday: {
    title: "Track everyday health",
    blurb: "Connect a device and set daily targets.",
  },
};

export const GOAL_FOLLOW_UPS: Record<GoalId, FollowUpKey[]> = {
  condition: ["medication", "lab"],
  family: ["relatives", "invite"],
  documents: ["moreDocuments", "emailIn"],
  everyday: ["device", "targets"],
};

/** Keep only known goal ids, once each, in registry order. Anything but an array is `[]`. */
export function normalizeGoals(raw: unknown): GoalId[] {
  if (!Array.isArray(raw)) return [];
  return GOAL_IDS.filter((id) => raw.includes(id));
}

function stepAllowed(key: FollowUpKey, ctx: GoalContext): boolean {
  switch (key) {
    case "medication":
      return ctx.medicationsEnabled;
    case "lab":
      return ctx.labsEnabled;
    case "moreDocuments":
      return ctx.documentsEnabled;
    case "device":
      return ctx.canManage;
    case "invite":
      return ctx.canManage && !ctx.soloUsers;
    case "emailIn":
      return ctx.canManage && ctx.emailInEnabled;
    default:
      return true;
  }
}

/** The goals this user is offered: those that lead to at least one step. "family" is hidden on a
 *  one-person unit. */
export function availableGoals(ctx: GoalContext): GoalId[] {
  return GOAL_IDS.filter((id) => !(id === "family" && ctx.soloMembers) && followUpKeys([id], ctx).length > 0);
}

/** The follow-up steps for the ticked goals: goal order, once each, minus steps this user can't do. */
export function followUpKeys(goals: GoalId[], ctx: GoalContext): FollowUpKey[] {
  return GOAL_IDS.filter((id) => goals.includes(id)).flatMap((id) =>
    GOAL_FOLLOW_UPS[id].filter((key) => stepAllowed(key, ctx)),
  );
}
