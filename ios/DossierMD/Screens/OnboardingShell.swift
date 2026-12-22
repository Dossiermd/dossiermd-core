import Foundation

// TWIN: web GettingStartedWizard screen order ↔ Android ui/OnboardingShell.kt — change together.
//
// The pure decisions behind the getting-started wizard's shell: which screens follow the five
// base steps, what the goal gate shows, and when leaving a form must ask first. No I/O.

let GOAL_GATE_KEY = "goals"
let RECAP_KEY = "recap"

/// Every screen key in order: the base steps, the goal gate, one screen per follow-up step the
/// ticked goals produce (none for zero goals, or when every step is filtered out), then the recap.
func wizardKeys(_ baseKeys: [String], _ goals: [String], _ ctx: GoalContext) -> [String] {
    baseKeys + [GOAL_GATE_KEY] + followUpKeys(goals, ctx) + [RECAP_KEY]
}

/// The goals ticked on the gate: the stored ones, known ids only, and only those on offer.
func gateSelection(_ stored: Any?, _ ctx: GoalContext) -> [String] {
    let offered = availableGoals(ctx)
    return normalizeGoals(stored).filter { offered.contains($0) }
}

/// Tick or untick `id`; the result stays in registry order. An id not on offer changes nothing.
func toggleGoal(_ selected: [String], _ id: String, _ ctx: GoalContext) -> [String] {
    if !availableGoals(ctx).contains(id) { return selected }
    let next = selected.contains(id) ? selected.filter { $0 != id } : selected + [id]
    return GOAL_IDS.filter { next.contains($0) }
}

/// Do the goals differ from what is stored (so the gate needs to PATCH)? Order-insensitive.
func goalsChanged(_ stored: Any?, _ selected: [String]) -> Bool {
    Set(normalizeGoals(stored)) != Set(selected)
}

/// Leaving the current form (Skip, Next over typed input, sheet dismiss) asks "Discard what you've
/// typed?" only when the form holds unsaved input. An unconfirmed save has its own, higher-priority
/// prompt ("This save hasn't been confirmed"), so the discard prompt never shows beside it.
func needsDiscardConfirm(dirty: Bool, unresolved: Bool) -> Bool { dirty && !unresolved }

/// Where Replay setup starts: on the screen holding an unresolved attempt (`heldKey`, its locked
/// form and Retry), else the first screen. A key that is not on the list falls back to the first.
/// TWIN: Android `replayStartStep` (ui/OnboardingShell.kt).
func replayStartStep(_ keys: [String], _ heldKey: String?) -> Int {
    heldKey.flatMap { keys.firstIndex(of: $0) } ?? 0
}

let DISCARD_TITLE = "Discard what you've typed?"
let DISCARD_CONFIRM = "Discard"
let DISCARD_KEEP = "Keep editing"
