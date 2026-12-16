package com.dossiermd.ui

import com.dossiermd.data.*
import org.junit.Assert.*
import org.junit.Test
import java.time.LocalDate

class ExercisePresentationTest {
    @Test fun `millisecond truncation keeps the boundary pace identical across twins`() {
        val seconds = sessionDurationSecondsK("2026-10-16T10:00:00.000600Z",
            "2026-10-16T10:32:27.400400Z", null, 0)
        assertEquals(1947.4, seconds, 1e-9)
        assertEquals("6:15 /km", formatPaceW(5200.0, seconds))
    }

    @Test fun `report pace needs supplied seconds while old minutes remain visible`() {
        val old = ReportWorkoutItem(performed_on = "2026-10-16", activity_type = "running",
            duration_minutes = 33, distance_km = 5.2)
        assertTrue(reportWorkoutLine(old).contains("33m"))
        assertFalse(reportWorkoutLine(old).contains("/km"))
        assertTrue(reportWorkoutLine(old.copy(duration_seconds = 1950.0)).contains("32m 30s"))
        assertTrue(reportWorkoutLine(old.copy(duration_seconds = 1950.0)).contains("6:15 /km"))
        assertFalse(reportWorkoutLine(old.copy(duration_seconds = 0.0)).contains("/km"))
        assertTrue(reportWorkoutLine(old.copy(duration_seconds = 0.0)).contains("0s"))
    }

    private val day = LocalDate.of(2026,9,6)
    private fun session(id: String, date: String, sets: List<WorkoutSetDto>) = WorkoutSessionOut(id, "member", date,
        exercises = listOf(WorkoutExerciseDto(name = "Squat", sets = sets)))

    @Test fun `record keeps winning set date and reps together and ignores uncounted sets`() {
        val rows = listOf(
            session("old","2026-08-01", listOf(WorkoutSetDto(weight=100.0,reps=3))),
            session("recent","2026-09-01", listOf(WorkoutSetDto(weight=80.0,reps=12),
                WorkoutSetDto(weight=200.0,reps=1,completed=false), WorkoutSetDto(weight=250.0,reps=1,set_type="warmup"))))
        assertEquals(ExerciseRecordRow("Squat","2026-08-01",100.0,3), exerciseRecordRows(rows).single())
    }

    @Test fun `weekly trend counts zero weeks and excludes future and outside-window workouts`() {
        val rows = listOf(session("valid","2026-09-01",listOf(WorkoutSetDto(weight=50.0,reps=10))),
            session("old","2025-01-01",listOf(WorkoutSetDto(weight=100.0,reps=10))),
            session("future","2026-09-07",listOf(WorkoutSetDto(weight=100.0,reps=10))))
        val values = exerciseWeeklyTotals(rows,day,false)
        assertEquals(500.0,values.sum(),0.0)
        assertTrue(values.dropLast(1).all { it == 0.0 })
        assertEquals(500.0,values.last(),0.0)
    }

    @Test fun `weekly distance uses canonical GPS summary fallback`() {
        val row = WorkoutSessionOut("route","member","2026-09-01", activity_type="running",total_distance_m=5000.0)
        assertEquals(5000.0, exerciseWeeklyTotals(listOf(row),day,true).sum(),0.0)
    }

    @Test fun `view taxonomy remains canonical rather than copying mock activity labels`() {
        assertEquals("cardio",activityView("swimming"))
        assertEquals("classes",activityView("pilates"))
        assertEquals("sport",activityView("other"))
        assertEquals("strength",activityView("unclassified"))
        assertEquals("yoga",defaultActivityForView("classes"))
    }
    @Test fun `seconds remain exact through pace PRs load calories and totals`() {
        val run = WorkoutSessionOut("seconds", "member", "2026-09-01", activity_type = "running",
            duration_min = 32.5, total_distance_m = 5200.0)
        assertEquals("32m 30s", formatDurationW(sessionDurationSeconds(run)))
        assertEquals("6:15 /km", formatPaceW(5200.0, sessionDurationSeconds(run)))
        assertEquals(375.0, cardioPRs(listOf(run)).fastestPaceSecPerKm!!, 1e-9)
        assertEquals(195.0, sessionLoad(run), 1e-9)
        assertEquals(238.875, 6 * 3.5 * 70 / 200 * sessionMinutes(run), 1e-9)
        assertEquals(65.0, activityBreakdown(listOf(run, run)).single().second, 1e-9)
        val faster = run.copy(duration_min = 32.499)
        assertEquals(32.499 * 60 / 5.2, cardioPRs(listOf(run, faster)).fastestPaceSecPerKm!!, 1e-9)
        assertEquals(1949.94, cardioPRs(listOf(faster)).longestDurationSec, 1e-9)
        assertEquals(32.499, activityBreakdown(listOf(faster)).single().second, 1e-9)
        assertNull(cardioPRs(listOf(run.copy(total_distance_m = 399.999))).fastestPaceSecPerKm)
        assertEquals(375.0, cardioPRs(listOf(run.copy(total_distance_m = 400.0, duration_min = 2.5))).fastestPaceSecPerKm!!, 1e-9)
        assertNull(cardioPRs(listOf(run.copy(moving_seconds = 0))).fastestPaceSecPerKm)
        assertEquals("1m", formatDurationW(59.6))
        assertEquals("1h 0m", formatDurationW(3599.6))
        assertEquals("6:15 /km", formatPaceW(1000.0, 374.5))
        assertEquals("6:15 /mi", formatPaceForSystem(1609.344, 374.5, "imperial"))
        assertEquals("1m", formatDurationW(60)) // set editor Int overload
        assertEquals("1:00 /km", formatPaceForSystem(1000.0, 60, "metric"))
        assertEquals("32m 30s", formatSessionDurationW(32.5))
        assertEquals("50 min", formatSessionDurationW(50.0))
        val setsOnly = run.copy(duration_min = null, exercises = listOf(WorkoutExerciseDto(name = "Run", sets = listOf(
            WorkoutSetDto(set_type = "warmup", duration_seconds = 1900), WorkoutSetDto(duration_seconds = 50),
            WorkoutSetDto(duration_seconds = 900, completed = false), WorkoutSetDto(duration_seconds = -10),
        ))))
        assertEquals(1950.0, sessionDurationSeconds(setsOnly), 1e-9)
        for (invalid in listOf(Double.NaN, Double.POSITIVE_INFINITY, Double.NEGATIVE_INFINITY)) {
            assertEquals(1950.0, sessionDurationSeconds(setsOnly.copy(source = "strava", duration_min = invalid)), 1e-9)
        }
        val clock = run.copy(duration_min = null, started_at = "2026-10-16T10:00:00Z", ended_at = "2026-10-16T10:32:30.250Z")
        assertEquals("32m 30s", formatDurationW(sessionDurationSeconds(clock)))
        assertEquals(65.00833333333334, listOf(clock, clock).sumOf { sessionMinutes(it) }, 1e-9)
        assertEquals("32m 30s", formatDurationW(workoutFinishSecondsW(1950, "40", 900)))
        assertEquals("32m 30s", formatDurationW(workoutFinishSecondsW(null, "32:30", 900)))
        assertEquals("32m 30s", formatDurationW(workoutFinishSecondsW(null, "", 1950)))
    }

    @Test fun old_and_new_report_duration_payloads_decode() {
        val gson = com.google.gson.Gson()
        val old = gson.fromJson("""{"performed_on":"2026-10-16","activity_type":"running","duration_minutes":33}""", ReportWorkoutItem::class.java)
        assertEquals(33, old.duration_minutes)
        assertNull(old.duration_seconds)
        val precise = gson.fromJson("""{"performed_on":"2026-10-16","activity_type":"running","duration_minutes":33,"duration_seconds":1950.25}""", ReportWorkoutItem::class.java)
        assertEquals(1950.25, precise.duration_seconds!!, 1e-9)
        val zero = gson.fromJson("""{"performed_on":"2026-10-16","activity_type":"running","duration_minutes":33,"duration_seconds":0}""", ReportWorkoutItem::class.java)
        assertEquals(0.0, zero.duration_seconds!!, 1e-9)
        val missing = gson.fromJson("""{"performed_on":"2026-10-16","activity_type":"running","duration_minutes":null,"duration_seconds":null}""", ReportWorkoutItem::class.java)
        assertNull(missing.duration_minutes)
        assertNull(missing.duration_seconds)
    }
}
