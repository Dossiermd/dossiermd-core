import Foundation

// TWIN: web/src/lib/onboardingGoals.ts ↔ Android ui/OnboardingGoals.kt — change all three
// together. Pinned by tests/fixtures/onboarding_goals_v1.json (OnboardingGoalsTests.swift ↔
// onboardingGoals.test.ts ↔ OnboardingGoalsTest.kt).
//
// What first-run setup asks a person to pick from, and the first steps Me then suggests. Pure — no I/O.

/// The four goals, in the fixed order setup shows them.
let GOAL_IDS: [String] = ["condition", "family", "documents", "everyday"]

/// The `onboarding` key of the first steps: "done" once setup put the list there, "skipped" once hidden.
let FIRST_STEPS_KEY = "first_steps"

struct GoalCopy: Equatable {
    let title: String
    let blurb: String
}

let GOAL_COPY: [String: GoalCopy] = [
    "condition": GoalCopy(title: "Manage a condition", blurb: "Medicines, results, appointments"),
    "family": GoalCopy(title: "Track my family", blurb: "Children, partner, parents"),
    "documents": GoalCopy(title: "Store documents", blurb: "Letters, reports, scans"),
    "everyday": GoalCopy(title: "Track everyday health", blurb: "Weight, sleep, activity"),
]

let FIRST_STEP_COPY: [String: GoalCopy] = [
    "medication": GoalCopy(title: "Add a medicine", blurb: "With reminders, if you want them"),
    "lab": GoalCopy(title: "Add a lab result", blurb: "Type one in, or upload the report"),
    "person": GoalCopy(title: "Add a family member", blurb: "A child, partner or parent"),
    "document": GoalCopy(title: "Upload a document", blurb: "A letter, report or scan"),
    "device": GoalCopy(title: "Connect a device", blurb: "Bring in readings from a watch or a scale"),
    "reading": GoalCopy(title: "Log a reading", blurb: "Weight, blood pressure or glucose"),
]

let GOAL_STEPS: [String: [String]] = [
    "condition": ["medication", "lab"],
    "family": ["person"],
    "documents": ["document"],
    "everyday": ["device", "reading"],
]

/// What a short list is topped up with, in this order.
private let GENERAL_STEPS = ["reading", "document", "medication", "lab"]
private let STEPS_WANTED = 4

/// What decides which steps a person can do.
struct StepContext: Equatable {
    /// May the person connect devices for the family?
    let canManage: Bool
    /// A one-person space: nobody to add.
    let soloMembers: Bool
    let medicationsEnabled: Bool
    let labsEnabled: Bool
    let documentsEnabled: Bool
}

/// Keep only known goal ids, once each, in registry order. Anything but an array is empty.
func normalizeGoals(_ raw: Any?) -> [String] {
    guard let list = raw as? [Any] else { return [] }
    let strings = Set(list.compactMap { $0 as? String })
    return GOAL_IDS.filter { strings.contains($0) }
}

/// The goals this person is offered. "family" is hidden in a one-person space.
func availableGoals(soloMembers: Bool) -> [String] {
    GOAL_IDS.filter { !($0 == "family" && soloMembers) }
}

private func stepAllowed(_ key: String, _ ctx: StepContext) -> Bool {
    switch key {
    case "medication": return ctx.medicationsEnabled
    case "lab": return ctx.labsEnabled
    case "document": return ctx.documentsEnabled
    case "device": return ctx.canManage
    case "person": return !ctx.soloMembers
    default: return true
    }
}

/// The first steps: those of the picked goals, topped up to four with general ones, minus what this person can't do.
func firstStepKeys(_ goals: [String], _ ctx: StepContext) -> [String] {
    let picked = normalizeGoals(goals).flatMap { GOAL_STEPS[$0] ?? [] }.filter { stepAllowed($0, ctx) }
    let more = GENERAL_STEPS.filter { !picked.contains($0) && stepAllowed($0, ctx) }
    return picked + more.prefix(max(0, STEPS_WANTED - picked.count))
}
