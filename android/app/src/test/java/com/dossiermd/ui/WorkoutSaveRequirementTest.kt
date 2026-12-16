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
}
