package com.dossiermd.ui

// TWIN: web/src/lib/onboardingGoals.ts ↔ iOS UI/OnboardingGoals.swift — change all three
// together. Pinned by tests/fixtures/onboarding_goals_v1.json (OnboardingGoalsTest.kt ↔
// onboardingGoals.test.ts ↔ OnboardingGoalsTests.swift).
//
// What first-run setup asks a person to pick from, and the first steps Today then suggests. Pure — no I/O.

/** The four goals, in the fixed order setup shows them. */
val GOAL_IDS: List<String> = listOf("condition", "family", "documents", "everyday")

/** The `onboarding` key of Today's first steps: "done" once setup put the list there, "skipped" once hidden. */
const val FIRST_STEPS_KEY = "first_steps"

data class GoalCopy(val title: String, val blurb: String)

val GOAL_COPY: Map<String, GoalCopy> = mapOf(
    "condition" to GoalCopy("Manage a condition", "Medicines, results, appointments"),
    "family" to GoalCopy("Track my family", "Children, partner, parents"),
    "documents" to GoalCopy("Store documents", "Letters, reports, scans"),
    "everyday" to GoalCopy("Track everyday health", "Weight, sleep, activity"),
)

val FIRST_STEP_COPY: Map<String, GoalCopy> = mapOf(
    "medication" to GoalCopy("Add a medicine", "With reminders, if you want them"),
    "lab" to GoalCopy("Add a lab result", "Type one in, or upload the report"),
    "person" to GoalCopy("Add a family member", "A child, partner or parent"),
    "document" to GoalCopy("Upload a document", "A letter, report or scan"),
    "device" to GoalCopy("Connect a device", "Bring in readings from a watch or a scale"),
    "reading" to GoalCopy("Log a reading", "Weight, blood pressure or glucose"),
)

val GOAL_STEPS: Map<String, List<String>> = mapOf(
    "condition" to listOf("medication", "lab"),
    "family" to listOf("person"),
    "documents" to listOf("document"),
    "everyday" to listOf("device", "reading"),
)

/** What a short list is topped up with, in this order. */
private val GENERAL_STEPS = listOf("reading", "document", "medication", "lab")
private const val STEPS_WANTED = 4

/** What decides which steps a person can do. */
data class StepContext(
    /** May the person connect devices for the family? */
    val canManage: Boolean,
    /** A one-person space: nobody to add. */
    val soloMembers: Boolean,
    val medicationsEnabled: Boolean,
    val labsEnabled: Boolean,
    val documentsEnabled: Boolean,
)

/** Keep only known goal ids, once each, in registry order. Anything but a list is empty. */
fun normalizeGoals(raw: Any?): List<String> {
    if (raw !is List<*>) return emptyList()
    return GOAL_IDS.filter { it in raw }
}

/** The goals this person is offered. "family" is hidden in a one-person space. */
fun availableGoals(soloMembers: Boolean): List<String> = GOAL_IDS.filter { !(it == "family" && soloMembers) }

private fun stepAllowed(key: String, ctx: StepContext): Boolean = when (key) {
    "medication" -> ctx.medicationsEnabled
    "lab" -> ctx.labsEnabled
    "document" -> ctx.documentsEnabled
    "device" -> ctx.canManage
    "person" -> !ctx.soloMembers
    else -> true
}

/** Today's first steps: those of the picked goals, topped up to four with general ones, minus what this person can't do. */
fun firstStepKeys(goals: List<String>, ctx: StepContext): List<String> {
    val picked = normalizeGoals(goals).flatMap { GOAL_STEPS.getValue(it) }.filter { stepAllowed(it, ctx) }
    val more = GENERAL_STEPS.filter { it !in picked && stepAllowed(it, ctx) }
    return picked + more.take((STEPS_WANTED - picked.size).coerceAtLeast(0))
}
