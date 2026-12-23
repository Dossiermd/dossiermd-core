package com.dossiermd.ui

/** Twin: iOS UI/WorkoutSaveRequirement.swift ↔ web lib/workouts.ts. Duration-only activities need no strength sets. */
internal fun workoutSaveRequirement(
    activity: String,
    durationSeconds: Int?,
    setCounts: List<Int>,
    routine: Boolean = false,
): String? = when {
    setCounts.isNotEmpty() -> if (setCounts.all { it > 0 }) null else "Add at least one set to each exercise."
    routine || activityView(activity) == "strength" -> "Add an exercise with at least one set."
    (durationSeconds ?: 0) > 0 -> null
    else -> "Enter a duration greater than zero or add an exercise with a set."
}
