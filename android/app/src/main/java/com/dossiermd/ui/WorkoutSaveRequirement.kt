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

/** A live clock that has run longer than this may have been forgotten, so Finish asks for the real
 *  length instead of saving the clock. Twin: iOS UI/WorkoutSaveRequirement.swift ↔ web lib/workouts.ts. */
internal const val LIVE_CLOCK_CHECK_SECONDS = 3 * 3600L
internal const val REAL_LENGTH_ERROR = "Enter a time no longer than the clock ran, such as 45 or 1:15."

internal fun realLengthPrompt(elapsedSeconds: Long): String =
    "The clock ran for ${formatDurationW(elapsedSeconds.toDouble())}. How long was the workout?"

/** A live workout's length: its clock, or past the check the typed length (above zero, at most the
 *  clock); null while that is still to be entered. Two parts read as h:mm: after a clock of over
 *  three hours "3:30" means hours, and a mm:ss reading would save minutes. */
internal fun liveWorkoutSeconds(elapsedSeconds: Long, typed: String): Long? {
    if (elapsedSeconds <= LIVE_CLOCK_CHECK_SECONDS) return elapsedSeconds
    return parseDurationToSecondsW(if (typed.count { it == ':' } == 1) "$typed:00" else typed)?.toLong()?.takeIf { it in 1..elapsedSeconds }
}

/** The recorded start-to-end length in seconds, or 0 when there is none. */
internal fun recordedSpanSeconds(startedAt: String?, endedAt: String?): Double =
    sessionDurationSecondsK(startedAt, endedAt, null, 0)

/** What an edit's Duration field opens on: the recorded length the workout's card shows, so a typed
 *  correction replaces it. Twin: web lib/workouts.ts sessionDurationInput. */
internal fun sessionDurationInputW(startedAt: String?, endedAt: String?, durationMin: Double?, source: String?): String {
    val span = if (source == "strava" && durationMin != null) 0.0 else recordedSpanSeconds(startedAt, endedAt)
    if (span > 0) return formatMmSsW(Math.round(span).toInt())
    return durationMin?.let { if (it == 0.0) "0:00" else formatMmSsW(Math.round(it * 60).toInt()) } ?: ""
}

/** The length an edited workout will show: a route's moving time, else the typed length, else (an
 *  empty field) the recorded span; null for an unreadable one. */
internal fun editedWorkoutSeconds(startedAt: String?, endedAt: String?, movingSeconds: Int?, typed: String): Int? =
    movingSeconds ?: if (typed.isBlank()) recordedSpanSeconds(startedAt, endedAt).toInt() else parseDurationToSecondsW(typed)

/** The end to save with an edit: a typed length moves it, because the recorded span is what every
 *  surface shows; Strava's own duration already wins over its span, which is kept.
 *  Twin: web lib/workouts.ts sessionSpanForSave. */
internal fun correctedEndedAt(startedAt: String?, endedAt: String?, source: String?, typedSeconds: Int?): String? {
    if (startedAt == null || typedSeconds == null || typedSeconds <= 0 || source == "strava") return endedAt
    if (recordedSpanSeconds(startedAt, endedAt) <= 0) return endedAt
    val start = runCatching { java.time.OffsetDateTime.parse(startedAt).toInstant() }
        .getOrElse { java.time.LocalDateTime.parse(startedAt).toInstant(java.time.ZoneOffset.UTC) }
    return start.plusSeconds(typedSeconds.toLong()).toString()
}
