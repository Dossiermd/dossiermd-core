package com.dossiermd.ui

// TWIN: web/src/lib/onboardingGoals.ts ↔ iOS UI/OnboardingGoals.swift — change all three
// together. Pinned by tests/fixtures/onboarding_goals_v1.json (OnboardingGoalsTest.kt ↔
// onboardingGoals.test.ts ↔ OnboardingGoalsTests.swift).
//
// The onboarding goal registry: which goals the wizard offers and which follow-up steps a set of
// ticked goals produces. Pure — no I/O.

/** The four goals, in the fixed order the wizard shows them and runs their steps. */
val GOAL_IDS: List<String> = listOf("condition", "family", "documents", "everyday")

/** Follow-up step keys; the strings are the shared fixture's. */
object FollowUpKey {
    const val MEDICATION = "medication"
    const val LAB = "lab"
    const val RELATIVES = "relatives"
    const val INVITE = "invite"
    const val MORE_DOCUMENTS = "moreDocuments"
    const val EMAIL_IN = "emailIn"
    const val DEVICE = "device"
    const val TARGETS = "targets"
}

data class GoalContext(
    /** Owner/admin role: needed for device, invite and Email-in steps. */
    val canManage: Boolean,
    /** One-person unit: the "family" goal is hidden. */
    val soloMembers: Boolean,
    /** One-login unit: nobody to invite, so the invite step is dropped. */
    val soloUsers: Boolean,
    /** The `email_in` operator flag. */
    val emailInEnabled: Boolean,
    /** The `medications`, `labs` and `documents` flags: each step needs its own page switched on. */
    val medicationsEnabled: Boolean,
    val labsEnabled: Boolean,
    val documentsEnabled: Boolean,
)

data class GoalCopy(val title: String, val blurb: String)

val GOAL_COPY: Map<String, GoalCopy> = mapOf(
    "condition" to GoalCopy("Manage a condition", "Keep medications and lab results in one place."),
    "family" to GoalCopy("Track my family", "Add relatives and see your family history."),
    "documents" to GoalCopy("Store documents", "Keep files and forwarded email together."),
    "everyday" to GoalCopy("Track everyday health", "Connect a device and set daily targets."),
)

val GOAL_FOLLOW_UPS: Map<String, List<String>> = mapOf(
    "condition" to listOf(FollowUpKey.MEDICATION, FollowUpKey.LAB),
    "family" to listOf(FollowUpKey.RELATIVES, FollowUpKey.INVITE),
    "documents" to listOf(FollowUpKey.MORE_DOCUMENTS, FollowUpKey.EMAIL_IN),
    "everyday" to listOf(FollowUpKey.DEVICE, FollowUpKey.TARGETS),
)

/** Keep only known goal ids, once each, in registry order. Anything but a list is empty. */
fun normalizeGoals(raw: Any?): List<String> {
    if (raw !is List<*>) return emptyList()
    return GOAL_IDS.filter { it in raw }
}

/** The goals this user is offered: those that lead to at least one step. "family" is hidden on a
 *  one-person unit. */
fun availableGoals(ctx: GoalContext): List<String> =
    GOAL_IDS.filter { !(it == "family" && ctx.soloMembers) && followUpKeys(listOf(it), ctx).isNotEmpty() }

private fun stepAllowed(key: String, ctx: GoalContext): Boolean = when (key) {
    FollowUpKey.MEDICATION -> ctx.medicationsEnabled
    FollowUpKey.LAB -> ctx.labsEnabled
    FollowUpKey.MORE_DOCUMENTS -> ctx.documentsEnabled
    FollowUpKey.DEVICE -> ctx.canManage
    FollowUpKey.INVITE -> ctx.canManage && !ctx.soloUsers
    FollowUpKey.EMAIL_IN -> ctx.canManage && ctx.emailInEnabled
    else -> true
}

/** The follow-up steps for the ticked goals: goal order, once each, minus steps this user can't do. */
fun followUpKeys(goals: List<String>, ctx: GoalContext): List<String> =
    GOAL_IDS.filter { it in goals }.flatMap { id ->
        (GOAL_FOLLOW_UPS[id] ?: emptyList()).filter { stepAllowed(it, ctx) }
    }
