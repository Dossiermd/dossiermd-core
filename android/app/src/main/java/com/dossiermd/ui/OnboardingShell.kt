package com.dossiermd.ui

// TWIN: web GettingStartedWizard screen order ↔ iOS Screens/Onboarding.swift — change together.
//
// The pure decisions behind the getting-started wizard's shell: which screens follow the five
// base steps, what the goal gate shows, and when leaving a form must ask first. No I/O.

const val GOAL_GATE_KEY = "goals"
const val RECAP_KEY = "recap"

/** Every screen key in order: the base steps, the goal gate, one screen per follow-up step the
 *  ticked goals produce (none for zero goals, or when every step is filtered out), then the recap. */
fun wizardKeys(baseKeys: List<String>, goals: List<String>, ctx: GoalContext): List<String> =
    baseKeys + GOAL_GATE_KEY + followUpKeys(goals, ctx) + RECAP_KEY

/** The goals ticked on the gate: the stored ones, known ids only, and only those on offer. */
fun gateSelection(stored: Any?, ctx: GoalContext): List<String> {
    val offered = availableGoals(ctx)
    return normalizeGoals(stored).filter { it in offered }
}

/** Tick or untick [id]; the result stays in registry order. An id not on offer changes nothing. */
fun toggleGoal(selected: List<String>, id: String, ctx: GoalContext): List<String> {
    if (id !in availableGoals(ctx)) return selected
    val next = if (id in selected) selected - id else selected + id
    return GOAL_IDS.filter { it in next }
}

/** Do the goals differ from what is stored (so the gate needs to PATCH)? Order-insensitive. */
fun goalsChanged(stored: Any?, selected: List<String>): Boolean =
    normalizeGoals(stored).toSet() != selected.toSet()

/** Leaving the current form (Skip, Next over typed input, sheet dismiss) asks "Discard what you've
 *  typed?" only when the form holds unsaved input. An unconfirmed save has its own, higher-priority
 *  prompt (`FormLeaveConfirmation`), so the discard prompt never shows beside it. */
fun needsDiscardConfirm(dirty: Boolean, unresolved: Boolean): Boolean = dirty && !unresolved

/** May the sheet slide away (swipe, back, scrim)? Not while the current form holds typed input, an
 *  unconfirmed save is open, or a save is in flight: Material3 hides the sheet BEFORE it tells us,
 *  so "Keep editing" would otherwise leave the sheet gone with the typed text inside. Such an exit
 *  is refused and routed through the wizard's guard instead. */
fun sheetHideBlocked(dirty: Boolean, unresolved: Boolean, busy: Boolean): Boolean = dirty || unresolved || busy

/** Where Replay setup starts: on the screen holding an unresolved attempt ([heldKey], its locked
 *  form and Retry), else the first screen. A key that is not on the list falls back to the first. */
fun replayStartStep(keys: List<String>, heldKey: String?): Int =
    keys.indexOf(heldKey).coerceAtLeast(0)

const val DISCARD_TITLE = "Discard what you've typed?"
const val DISCARD_CONFIRM = "Discard"
const val DISCARD_KEEP = "Keep editing"
