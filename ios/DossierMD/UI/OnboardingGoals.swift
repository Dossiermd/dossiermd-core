import Foundation

// TWIN: web/src/lib/onboardingGoals.ts ↔ Android ui/OnboardingGoals.kt — change all three
// together. Pinned by tests/fixtures/onboarding_goals_v1.json (OnboardingGoalsTests.swift ↔
// onboardingGoals.test.ts ↔ OnboardingGoalsTest.kt).
//
// The onboarding goal registry: which goals the wizard offers and which follow-up steps a set of
// ticked goals produces. Pure — no I/O.

/// The four goals, in the fixed order the wizard shows them and runs their steps.
let GOAL_IDS: [String] = ["condition", "family", "documents", "everyday"]

/// Follow-up step keys; the strings are the shared fixture's.
enum FollowUpKey {
    static let medication = "medication"
    static let lab = "lab"
    static let relatives = "relatives"
    static let invite = "invite"
    static let moreDocuments = "moreDocuments"
    static let emailIn = "emailIn"
    static let device = "device"
    static let targets = "targets"
}

struct GoalContext: Equatable {
    /// Owner/admin role: needed for device, invite and Email-in steps.
    let canManage: Bool
    /// One-person unit: the "family" goal is hidden.
    let soloMembers: Bool
    /// One-login unit: nobody to invite, so the invite step is dropped.
    let soloUsers: Bool
    /// The `email_in` operator flag.
    let emailInEnabled: Bool
    /// The `medications`, `labs` and `documents` flags: each step needs its own page switched on.
    let medicationsEnabled: Bool
    let labsEnabled: Bool
    let documentsEnabled: Bool
}

struct GoalCopy: Equatable {
    let title: String
    let blurb: String
}

let GOAL_COPY: [String: GoalCopy] = [
    "condition": GoalCopy(title: "Manage a condition", blurb: "Keep medications and lab results in one place."),
    "family": GoalCopy(title: "Track my family", blurb: "Add relatives and see your family history."),
    "documents": GoalCopy(title: "Store documents", blurb: "Keep files and forwarded email together."),
    "everyday": GoalCopy(title: "Track everyday health", blurb: "Connect a device and set daily targets."),
]

let GOAL_FOLLOW_UPS: [String: [String]] = [
    "condition": [FollowUpKey.medication, FollowUpKey.lab],
    "family": [FollowUpKey.relatives, FollowUpKey.invite],
    "documents": [FollowUpKey.moreDocuments, FollowUpKey.emailIn],
    "everyday": [FollowUpKey.device, FollowUpKey.targets],
]

/// Keep only known goal ids, once each, in registry order. Anything but an array is empty.
func normalizeGoals(_ raw: Any?) -> [String] {
    guard let list = raw as? [Any] else { return [] }
    let strings = Set(list.compactMap { $0 as? String })
    return GOAL_IDS.filter { strings.contains($0) }
}

/// The goals this user is offered: those that lead to at least one step. "family" is hidden on a
/// one-person unit.
func availableGoals(_ ctx: GoalContext) -> [String] {
    GOAL_IDS.filter { !($0 == "family" && ctx.soloMembers) && !followUpKeys([$0], ctx).isEmpty }
}

private func stepAllowed(_ key: String, _ ctx: GoalContext) -> Bool {
    switch key {
    case FollowUpKey.medication: return ctx.medicationsEnabled
    case FollowUpKey.lab: return ctx.labsEnabled
    case FollowUpKey.moreDocuments: return ctx.documentsEnabled
    case FollowUpKey.device: return ctx.canManage
    case FollowUpKey.invite: return ctx.canManage && !ctx.soloUsers
    case FollowUpKey.emailIn: return ctx.canManage && ctx.emailInEnabled
    default: return true
    }
}

/// The follow-up steps for the ticked goals: goal order, once each, minus steps this user can't do.
func followUpKeys(_ goals: [String], _ ctx: GoalContext) -> [String] {
    GOAL_IDS.filter { goals.contains($0) }.flatMap { id in
        (GOAL_FOLLOW_UPS[id] ?? []).filter { stepAllowed($0, ctx) }
    }
}
