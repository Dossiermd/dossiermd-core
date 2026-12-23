package com.dossiermd.ui

import org.junit.Assert.*
import org.junit.Test

/** Twin: iOS WorkoutSaveRequirementTests.swift; UI coverage verifies the actual pending body. */
class WorkoutSaveRequirementTest {
    @Test fun durationOnlyActivitiesNeedNoExerciseSets() {
        listOf("walking", "running", "cycling", "swimming", "rowing", "hiit", "yoga", "pilates", "sport", "other").forEach {
            assertNull(it, workoutSaveRequirement(it, 60, emptyList()))
        }
    }

    @Test fun strengthAndRoutinesStillRequireExerciseSets() {
        assertEquals("Add an exercise with at least one set.", workoutSaveRequirement("strength_training", 60, emptyList()))
        assertEquals("Add an exercise with at least one set.", workoutSaveRequirement("walking", 60, emptyList(), routine = true))
        assertEquals("Add at least one set to each exercise.", workoutSaveRequirement("walking", 60, listOf(0)))
        assertNull(workoutSaveRequirement("strength_training", null, listOf(1)))
    }

    @Test fun missingOrZeroDurationExplainsDisabledAction() {
        listOf(null, 0, -1).forEach {
            assertEquals("Enter a duration greater than zero or add an exercise with a set.", workoutSaveRequirement("walking", it, emptyList()))
        }
    }

    @Test fun aLiveClockPastThreeHoursNeedsATypedLengthWithinIt() {
        assertEquals(2400L, liveWorkoutSeconds(2400, ""))
        assertEquals(10800L, liveWorkoutSeconds(10800, ""))
        assertEquals(null, liveWorkoutSeconds(10801, ""))
        assertEquals(2400L, liveWorkoutSeconds(82800, "40"))
        assertEquals(12600L, liveWorkoutSeconds(12630, "3:30"))
        assertEquals(4500L, liveWorkoutSeconds(82800, "1:15 "))
        assertEquals(null, liveWorkoutSeconds(82800, "45:30"))
        assertEquals(3730L, liveWorkoutSeconds(82800, "1:02:10"))
        assertEquals(82800L, liveWorkoutSeconds(82800, "23:00:00"))
        assertEquals(null, liveWorkoutSeconds(82800, "23:00:01"))
        assertEquals(null, liveWorkoutSeconds(82800, "0"))
        assertEquals(null, liveWorkoutSeconds(82800, "abc"))
        assertEquals("The clock ran for 23h 5m. How long was the workout?", realLengthPrompt(83100))
    }

    @Test fun anEditOpensOnTheLengthTheCardShows() {
        val start = "2026-07-19T18:00:00"; val end = "2026-07-19T18:50:00Z"
        assertEquals("50:00", sessionDurationInputW(start, end, 45.0, "manual"))
        assertEquals("45:00", sessionDurationInputW(start, end, 45.0, "strava"))
        assertEquals("45:00", sessionDurationInputW(null, null, 45.0, "manual"))
    }

    @Test fun aTypedLengthMovesTheRecordedEndNeverStravas() {
        val start = "2026-07-19T18:00:00.600"; val end = "2026-07-20T17:00:00Z"
        val corrected = correctedEndedAt(start, end, "manual", 2700)
        assertEquals("2026-07-19T18:45:00.600Z", corrected)
        assertEquals(2700.0, sessionDurationSecondsK(start, corrected, 45.0, 0), 0.0)
        assertEquals(end, correctedEndedAt(start, end, "strava", 2700))
        assertEquals(end, correctedEndedAt(start, end, "manual", null))
        assertNull(correctedEndedAt(start, null, "manual", 2700))
    }

    @Test fun anEditShowsTheRoutesMovingTimeThenTheTypedLengthThenTheSpan() {
        val start = "2026-07-19T18:00:00Z"; val end = "2026-07-19T19:00:00Z"
        assertEquals(1800, editedWorkoutSeconds(start, end, 1800, ""))
        assertEquals(0, editedWorkoutSeconds(start, end, 0, "45"))
        assertEquals(2700, editedWorkoutSeconds(start, end, null, "45"))
        assertEquals(3600, editedWorkoutSeconds(start, end, null, ""))
        assertEquals(null, editedWorkoutSeconds(start, end, null, "abc"))
    }
}
