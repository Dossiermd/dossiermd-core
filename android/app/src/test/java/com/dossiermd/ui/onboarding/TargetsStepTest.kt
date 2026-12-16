package com.dossiermd.ui.onboarding

import com.dossiermd.data.MetricRangeOut
import com.dossiermd.data.NutritionGoalOut
import com.dossiermd.data.WeightGoalOut
import com.dossiermd.data.WorkoutGoalOut
import com.dossiermd.ui.RecapItem
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

// TWIN: web TargetsStep.test.tsx ↔ iOS OnboardingStepsTests.swift.
class TargetsStepTest {
    @Test fun blankFieldsSendNothingAndAreNotProblems() {
        for (f in TargetField.entries) assertEquals(TargetCheck(null, null), checkTarget(f, "  "))
    }

    @Test fun wholeNumberFieldsAcceptOnlyDigitsInRange() {
        assertEquals(1900.0, checkTarget(TargetField.CALORIES, "1900").value!!, 0.0)
        assertEquals(21.0, checkTarget(TargetField.WORKOUTS, "21").value!!, 0.0)
        assertNull(checkTarget(TargetField.WORKOUTS, "22").value)
        assertNull(checkTarget(TargetField.WORKOUTS, "0").value)
        assertNull(checkTarget(TargetField.CALORIES, "20001").value)
        assertNull(checkTarget(TargetField.CALORIES, "19.5").value)
        assertNull(checkTarget(TargetField.STEPS, "8,000").value)
        assertEquals("Enter a whole number of steps, up to 100000.", checkTarget(TargetField.STEPS, "100001").problem)
        assertEquals(8000.0, checkTarget(TargetField.STEPS, "8000").value!!, 0.0)
    }

    @Test fun sleepHoursAreValidFourToFourteenAndAcceptACommaDecimal() {
        assertEquals(7.5, checkTarget(TargetField.SLEEP, "7,5").value!!, 0.0)
        assertEquals(4.0, checkTarget(TargetField.SLEEP, "4").value!!, 0.0)
        assertEquals(14.0, checkTarget(TargetField.SLEEP, "14").value!!, 0.0)
        for (bad in listOf("3.9", "14.5", "abc")) {
            val c = checkTarget(TargetField.SLEEP, bad)
            assertNull(bad, c.value)
            assertEquals("Enter a number between 4 and 14 hours.", c.problem)
        }
    }

    @Test fun hoursBecomeMinutesAndTheMemberPatchCarriesOnlyThatField() {
        assertEquals(450, sleepTargetMinutes(7.5))
        assertEquals(480, sleepTargetMinutes(8.0))
        assertEquals("""{"sleep_target_min":450}""", sleepTargetJson(7.5))
    }

    @Test fun weightMustBeAboveZero() {
        assertEquals(165.5, checkTarget(TargetField.WEIGHT, "165,5").value!!, 0.0)
        assertEquals("Enter a weight above zero.", checkTarget(TargetField.WEIGHT, "0").problem)
        assertNull(checkTarget(TargetField.WEIGHT, "-3").value)
    }

    @Test fun weightFollowsTheAccountUnits() {
        assertEquals("lb", targetWeightUnit("imperial"))
        assertEquals("kg", targetWeightUnit("metric"))
        assertEquals("kg", targetWeightUnit(null))
    }

    @Test fun theUnderAdultSentenceIsPlain() {
        assertEquals("Weight goals aren't offered for children, so this one was skipped.", CHILD_WEIGHT_NOTE)
    }

    @Test fun nutritionPutKeepsEverythingButTheCalories() {
        val g = NutritionGoalOut("m", 2000, 100, 250, 67, 1800, "us", mapOf("fiber" to 30.0), listOf("a"))
        val body = nutritionGoalWithCalories(g, 1900)
        assertEquals(1900, body.calorie_target)
        assertEquals(100, body.protein_g); assertEquals(250, body.carbs_g); assertEquals(67, body.fat_g)
        assertEquals(1800, body.water_target_ml); assertEquals("us", body.dri_preset)
        assertEquals(mapOf("fiber" to 30.0), body.nutrient_targets)
    }

    @Test fun workoutPutKeepsEverythingButTheSessions() {
        val g = WorkoutGoalOut("m", 3, 150, 40, 5000, 180, 55)
        val body = workoutGoalWithSessions(g, 4)
        assertEquals(4, body.weekly_sessions_target)
        assertEquals(150, body.weekly_active_minutes_target); assertEquals(40, body.weekly_sets_target)
        assertEquals(5000, body.weekly_distance_m_target); assertEquals(180, body.max_hr_override); assertEquals(55, body.resting_hr)
    }

    @Test fun weightGoalAndChartTargetBodies() {
        val goal = weightGoalBody(165.5, "lb", "2026-11-04")
        assertEquals(165.5, goal.target_value, 0.0); assertEquals("lb", goal.unit)
        assertNull(goal.start_value); assertEquals("2026-11-04", goal.start_date); assertNull(goal.target_date)
        assertEquals(true, goal.active)
        val range = weightChartTarget("self", 165.5, "lb")
        assertEquals("weight", range.metric_type); assertEquals("lb", range.unit); assertEquals(165.5, range.target!!, 0.0)
        assertNull(range.low); assertNull(range.high)
    }

    @Test fun stepsAreARangeWithATargetOnly() {
        val r = stepsTarget("self", 8000.0)
        assertEquals("steps", r.metric_type); assertEquals("steps", r.unit); assertEquals(8000.0, r.target!!, 0.0)
        assertNull(r.low); assertNull(r.high); assertNull(r.custom_metric)
    }

    @Test fun replayKeepsAnExistingWeightGoalsStartAndDate() {
        val existing = WeightGoalOut("self", 80.0, "kg", start_value = 92.0, start_date = "2026-01-02", target_date = "2026-12-31")
        val goal = weightGoalBody(75.0, "kg", "2026-11-04", existing)
        assertEquals(75.0, goal.target_value, 0.0)
        assertEquals(92.0, goal.start_value!!, 0.0); assertEquals("2026-01-02", goal.start_date); assertEquals("2026-12-31", goal.target_date)
    }

    @Test fun replayKeepsABandInTheSameUnitAndChangesOnlyTheTarget() {
        val steps = MetricRangeOut("r1", "self", "steps", unit = "steps", low = 6000.0, high = 20000.0, target = 7000.0)
        val r = stepsTarget("self", 8000.0, listOf(steps))
        assertEquals(6000.0, r.low!!, 0.0); assertEquals(20000.0, r.high!!, 0.0); assertEquals(8000.0, r.target!!, 0.0)
        // A band in another unit is not carried over: its numbers would mean something else.
        val lb = MetricRangeOut("r2", "self", "weight", unit = "lb", low = 150.0, high = 190.0)
        val w = weightChartTarget("self", 75.0, "kg", listOf(lb, steps))
        assertNull(w.low); assertNull(w.high); assertEquals(75.0, w.target!!, 0.0)
        // Another person's row never leaks in.
        assertNull(stepsTarget("other", 8000.0, listOf(steps)).low)
    }

    @Test fun eachSavedFieldIsARecapItem() {
        assertEquals(RecapItem("target", "calories", "Daily calories: 1900 kcal", "nutrition"), targetRecap(TargetField.CALORIES, 1900.0, "kg", "s"))
        assertEquals(RecapItem("target", "weight", "Weight goal: 165.5 lb", "measurements/s"), targetRecap(TargetField.WEIGHT, 165.5, "lb", "s"))
        assertEquals("Weight goal: 70 kg", targetRecap(TargetField.WEIGHT, 70.0, "kg", "s").label)
        assertEquals(RecapItem("target", "workouts", "Workouts per week: 4", "exercise"), targetRecap(TargetField.WORKOUTS, 4.0, "kg", "s"))
        assertEquals(RecapItem("target", "steps", "Daily steps: 8000", "measurements/s"), targetRecap(TargetField.STEPS, 8000.0, "kg", "s"))
        assertEquals(RecapItem("target", "sleep", "Sleep target: 7.5 hours", "sleep"), targetRecap(TargetField.SLEEP, 7.5, "kg", "s"))
    }
}
