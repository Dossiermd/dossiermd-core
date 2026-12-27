package com.dossiermd.ui

import com.dossiermd.data.EventOut
import com.dossiermd.data.FoodEntryOut
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.NewbornLogOut
import com.dossiermd.data.Nutrients
import com.dossiermd.data.NutritionGoalOut
import com.dossiermd.data.PregnancyOut
import com.dossiermd.data.SleepEntryOut
import com.dossiermd.data.TreatmentCycleOut
import com.dossiermd.data.WorkoutSessionOut
import com.dossiermd.data.DailyTotalsSummaryOut
import com.dossiermd.data.SeriesSummaryOut
import com.dossiermd.ui.theme.Tone
import java.time.Instant
import java.time.LocalDate
import java.time.LocalTime
import java.time.ZoneId
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class TodayDataTest {
    private val today = LocalDate.of(2026, 9, 29)

    private fun night(nightOf: String, durationMin: Double?) =
        SleepEntryOut(id = nightOf, member_id = "mem-1", night_of = nightOf, duration_min = durationMin)

    private fun steps(at: String, value: Double) =
        canonicalReadingFixture(MeasurementOut(id = at, member_id = "mem-1", metric_type = "steps", measured_at = at, value = value))

    private fun hydration(at: String, litres: Double) =
        canonicalReadingFixture(MeasurementOut(id = at, member_id = "mem-1", metric_type = "other", measured_at = at, value = litres*1000,
            unit = "ml", custom_metric = "hydration"))

    private fun goal(waterMl: Int = 2000, calorieTarget: Int = 2000) =
        NutritionGoalOut(member_id = "mem-1", water_target_ml = waterMl, calorie_target = calorieTarget)

    private fun event(id: String, memberId: String, scheduledFor: String, status: String = "scheduled") =
        EventOut(id = id, member_id = memberId, event_type = "reminder", scheduled_for = scheduledFor,
            status = status, title = "Event $id")

    private fun food(loggedOn: String, kcal: Double) =
        FoodEntryOut(id = "$loggedOn:$kcal", member_id = "mem-1", logged_on = loggedOn, meal = "snack",
            name = "Food", nutrients = Nutrients(calories = kcal))

    private fun session(performedOn: String, minutes: Int) =
        WorkoutSessionOut(id = performedOn, member_id = "mem-1", performed_on = performedOn, duration_min = minutes.toDouble())

    private fun treatmentCycle(startedOn: String, cycleLengthDays: Int, status: String = "active", cyclesPlanned: Int? = null) =
        TreatmentCycleOut(id = startedOn, member_id = "mem-1", started_on = startedOn, cycle_length_days = cycleLengthDays,
            status = status, regimen = "chemo", cycles_planned = cyclesPlanned)

    private fun pregnancy(lastPeriodDate: String, active: Boolean = true) =
        PregnancyOut(id = "p1", member_id = "mem-1", started_on = lastPeriodDate, last_period_date = lastPeriodDate, active = active)

    private fun newbornLog(kind: String, startedAt: String, diaper: String? = null) =
        NewbornLogOut(id = "$kind:$startedAt", member_id = "mem-1", kind = kind, started_at = startedAt, diaper = diaper)

    // --- sleep ---------------------------------------------------------------------------

    @Test fun bedWakeAndLegacyNightsAreLoggedWithoutAnAsleepTargetVerdict() {
        for (duration in listOf(null, 480.0)) {
            val row = night(today.toString(), duration).copy(sleep_start = "2026-09-28T23:00:00Z", sleep_end = "2026-09-29T07:00:00Z")
            val tile = sleepTile(listOf(row), today, "mem-1")!!
            assertEquals("Time in bed 8h", tile.value)
            assertEquals("Time in bed — asleep time not recorded", tile.note)
            assertNull(tile.dotTone)
        }
        val untimed = sleepTile(listOf(night(today.toString(), 480.0)), today, "mem-1")!!
        assertEquals("Asleep time not recorded", untimed.value)
        assertEquals("Asleep time not recorded", untimed.note)
    }

    @Test fun sleepTileSaysWhenLastNightIsMissing() {
        val tile = sleepTile(listOf(night("2026-09-27", 420.0)), LocalDate.of(2026, 9, 29), "mem-1")!!
        assertEquals("—", tile.value)
        assertEquals("No night logged yet", tile.note)
        assertNull(sleepTile(emptyList(), LocalDate.of(2026, 9, 29), "mem-1"))
    }

    @Test fun sleepTileComparesWithTheTarget() {
        val tile = sleepTile(listOf(night("2026-09-29", 442.0).copy(duration_basis = "reported")), LocalDate.of(2026, 9, 29), "mem-1")!!
        assertEquals("7h 22m", tile.value)
        assertEquals("38 min under your target", tile.note) // SLEEP_TARGET_MIN = 480
        assertEquals(Tone.OCHRE, tile.dotTone)
    }

    // --- steps -----------------------------------------------------------------------------

    /** The figures are the complete summaries' daily totals, never a sampled mean. */
    @Test fun stepsTileUsesCompleteDailySummaries() {
        val london = ZoneId.of("Europe/London")
        // Poison drawing points: a raw mean (or a sum of these) would not be 16 / 15.
        val poison = listOf(steps("2026-09-28T23:30:00Z", 500.0), steps("2026-09-29T12:00:00Z", 3404.0),
            steps("2026-09-27T12:00:00Z", 6000.0))
        fun ready(totals: DailyTotalsSummaryOut?, n: Int) = SummaryState.Ready(SeriesSummaryOut(metric_type = "steps", n = n,
            complete = true, policy_version = 1, canonical_version = 1, daily_totals = totals))
        val window = ready(DailyTotalsSummaryOut(days_logged = 5, total = 80.0, mean = 16.0, min = 5.0, max = 30.0, first = 5.0, last = 15.0), 10)
        val today = ready(DailyTotalsSummaryOut(days_logged = 1, total = 15.0, mean = 15.0, min = 15.0, max = 15.0, first = 15.0, last = 15.0), 5)
        val tile = stepsTile(poison, LocalDate.of(2026, 9, 29), london, "mem-1", window, today)!!
        assertEquals(fmtFigure(15.0), tile.value)
        assertEquals("steps", tile.unit)
        assertEquals("Usually ${fmtFigure(16.0)} a day · per logged day", tile.note)
        // No total for today yet is not zero steps: a phone sends today's from noon.
        assertEquals("—", stepsTile(poison, LocalDate.of(2026, 9, 29), london, "mem-1", window, ready(null, 0))!!.value)
        val unavailable = stepsTile(poison, LocalDate.of(2026, 9, 29), london, "mem-1")!!
        assertEquals("—", unavailable.value)
        assertEquals(SUMMARY_UNAVAILABLE, unavailable.note)
    }

    @Test fun stepsTileNullsWithNoRecentReadings() {
        assertNull(stepsTile(emptyList(), today, ZoneId.of("UTC"), "mem-1"))
        assertNull(stepsTile(listOf(steps("2026-09-10T12:00:00Z", 500.0)), today, ZoneId.of("UTC"), "mem-1"))
    }

    // --- water -----------------------------------------------------------------------------

    @Test fun waterUsesTheGoalWhenKnown() {
        val tile = waterTile(listOf(hydration("2026-09-29T09:00:00Z", 0.5), hydration("2026-09-29T12:00:00Z", 0.3)),
            goal(waterMl = 2000), LocalDate.of(2026, 9, 29), ZoneId.of("UTC"), "mem-1")!!
        assertEquals("0.8", tile.value)
        assertEquals("of 2.0 L", tile.unit)
        assertEquals(0.4f, tile.progress!!, 0.001f)
    }

    /** The phone sends today's water from noon: until then there is no figure, not zero. */
    @Test fun waterTileShowsADashUntilThePhonesTotalForTodayArrives() {
        val yesterday = hydration("2026-09-28T12:00:00Z", 1.5)
        val day = LocalDate.of(2026, 9, 29)
        fun value(hour: Int, vararg rows: MeasurementOut, phone: String = "UTC") =
            waterTile(rows.toList(), null, day, ZoneId.of("UTC"), "mem-1", day.atTime(hour, 0).toInstant(java.time.ZoneOffset.UTC), ZoneId.of(phone))!!.value
        val fromPhone = yesterday.copy(source = "health_app", source_app = null)
        assertEquals("—", value(11, fromPhone))
        assertEquals("a day without water is zero once noon has passed", fmtLitres(0.0), value(12, fromPhone))
        assertEquals(fmtLitres(0.0), value(11, yesterday.copy(source = "manual")))
        assertEquals("the phone's own noon counts, not the account's", "—", value(15, fromPhone, phone = "America/New_York"))
        assertEquals("a later glass by hand that day changes nothing", "—",
            value(11, fromPhone, hydration("2026-09-28T18:00:00Z", 0.2).copy(source = "manual")))
        val old = fromPhone.copy(measured_at = "2026-09-15T12:00:00Z")
        val early = day.atTime(9, 0).toInstant(java.time.ZoneOffset.UTC)
        assertFalse("a phone that stopped sending is not waited for", phoneWaterAwaited(listOf(old), day, ZoneId.of("UTC"), early, ZoneId.of("UTC")))
        assertEquals(fmtLitres(0.3), value(11, fromPhone, hydration("2026-09-29T08:00:00Z", 0.3)))
    }

    private fun fmtLitres(value: Double) = String.format(java.util.Locale.getDefault(), "%.1f", value)

    @Test fun waterTileNullsWithNoRecentReadings() {
        assertNull(waterTile(emptyList(), goal(), today, ZoneId.of("UTC"), "mem-1"))
    }

    // --- food ------------------------------------------------------------------------------

    @Test fun foodTileShowsTodaysCaloriesAgainstTheGoal() {
        val entries = listOf(food("2026-09-29", 520.0), food("2026-09-29", 380.0), food("2026-09-28", 300.0))
        val tile = foodTile(entries, goal(calorieTarget = 1800), today, "mem-1")!!
        assertEquals(fmtFigure(900.0), tile.value)
        assertEquals("of 1800", tile.unit)
        assertEquals("2 meals", tile.note)
    }

    @Test fun foodTileNullsWithNoRecentEntries() {
        assertNull(foodTile(emptyList(), goal(), today, "mem-1"))
        assertNull(foodTile(listOf(food("2026-09-10", 300.0)), goal(), today, "mem-1"))
    }

    // --- glucose ---------------------------------------------------------------------------

    @Test fun glucoseTileSaysTheClockTimeToday() {
        val tile = glucoseTile(5.6, "mmol/L", "2026-09-29T10:15:00Z", today, ZoneId.of("UTC"), "mem-1")!!
        assertEquals(fmtFigure(5.6), tile.value)
        assertEquals("mmol/L", tile.unit)
        assertEquals("at ${fmtTime(LocalTime.of(10, 15))}", tile.note)
    }

    @Test fun glucoseTileSaysTheShortDateWhenNotToday() {
        val tile = glucoseTile(5.6, "mmol/L", "2026-09-28T10:15:00Z", today, ZoneId.of("UTC"), "mem-1")!!
        assertEquals(fmtShortDate("2026-09-28"), tile.note)
    }

    @Test fun glucoseTileUsesTheLocalDayAcrossTheUtcBoundary() {
        // 21:00Z on the 28th is 02:00 the NEXT day at UTC+05:00 — still "today", and the clock time
        // must read in the local zone, not the UTC date the instant was stamped on.
        val tile = glucoseTile(5.6, "mmol/L", "2026-09-28T21:00:00Z", today, ZoneId.of("+05:00"), "mem-1")!!
        assertEquals("at ${fmtTime(LocalTime.of(2, 0))}", tile.note)
    }

    @Test fun glucoseTileNullsWithNoRecentReading() {
        assertNull(glucoseTile(null, null, null, today, ZoneId.of("UTC"), "mem-1"))
        assertNull(glucoseTile(5.6, "mmol/L", "2026-09-10T10:00:00Z", today, ZoneId.of("UTC"), "mem-1"))
    }

    // --- exercise --------------------------------------------------------------------------

    @Test fun exerciseTileShowsTodaysMinutesAndThisWeeksSessionCount() {
        val sessions = listOf(session("2026-09-29", 30), session("2026-09-28", 20), session("2026-09-20", 45))
        val tile = exerciseTile(sessions, today, "mem-1")!!
        assertEquals("30 min", tile.value)
        assertEquals("2 this week", tile.note)
    }

    @Test fun exerciseTileNullsWithNoRecentSessions() {
        assertNull(exerciseTile(emptyList(), today, "mem-1"))
    }

    // --- coming up -------------------------------------------------------------------------

    @Test fun comingUpIsThisPersonsNextThreeScheduledEvents() {
        val events = listOf(event("e1", "mem-1", "2026-09-30"), event("e2", "mem-2", "2026-09-29"),
            event("e3", "mem-1", "2026-09-28"), event("e4", "mem-1", "2026-10-02", status = "completed"),
            event("e5", "mem-1", "2026-10-05"), event("e6", "mem-1", "2026-10-09"), event("e7", "mem-1", "2026-10-12"))
        assertEquals(listOf("e1", "e5", "e6"), comingUp(events, "mem-1", LocalDate.of(2026, 9, 29)).map { it.id })
    }

    // --- treatment day ---------------------------------------------------------------------

    @Test fun treatmentDayLabelOnTheInfusionDay() {
        val cycles = listOf(treatmentCycle("2026-08-18", 21))
        assertEquals("Treatment day · C3D1", treatmentDayLabel(cycles, today))
    }

    @Test fun treatmentDayLabelIsNullOffTheInfusionDay() {
        val cycles = listOf(treatmentCycle("2026-08-18", 21))
        assertNull(treatmentDayLabel(cycles, LocalDate.of(2026, 9, 28)))
    }

    @Test fun treatmentDayLabelIgnoresANonActiveCycle() {
        val cycles = listOf(treatmentCycle("2026-08-18", 21, status = "paused"))
        assertNull(treatmentDayLabel(cycles, today))
    }

    // --- pregnancy -------------------------------------------------------------------------

    @Test fun pregnancyCardShowsWeekTrimesterAndDueCountdown() {
        val lmp = today.minusDays(168).toString()
        val card = pregnancyCard(listOf(pregnancy(lmp)), today)!!
        assertEquals("Week 24 · trimester 2", card.title)
        assertEquals("Estimated due date in 112 days", card.body)
    }

    @Test fun pregnancyCardNullsWithNoActivePregnancy() {
        assertNull(pregnancyCard(emptyList(), today))
        assertNull(pregnancyCard(listOf(pregnancy(today.minusDays(168).toString(), active = false)), today))
    }

    // --- newborn ---------------------------------------------------------------------------

    @Test fun newbornCardShowsLastFeedAndDaySummary() {
        val nowMs = Instant.parse("2026-09-29T12:00:00Z").toEpochMilli()
        val logs = listOf(
            newbornLog("nursing", "2026-09-29T09:50:00Z"),
            newbornLog("bottle", "2026-09-29T06:00:00Z"),
            newbornLog("diaper", "2026-09-29T07:00:00Z", diaper = "wet"),
            newbornLog("diaper", "2026-09-28T07:00:00Z", diaper = "wet"), // yesterday — excluded from today's totals
        )
        val card = newbornCard(logs, nowMs, today, ZoneId.of("UTC"))!!
        assertEquals("Last feed 2 h 10 m ago", card.title)
        assertEquals("2 feeds · 1 nappies today", card.body)
    }

    @Test fun newbornCardNullsWithNoLogs() {
        assertNull(newbornCard(emptyList(), 0L, today, ZoneId.of("UTC")))
    }

    @Test fun newbornCardNullsWithNoFeedYet() {
        val logs = listOf(newbornLog("diaper", "2026-09-29T07:00:00Z", diaper = "wet"))
        val nowMs = Instant.parse("2026-09-29T12:00:00Z").toEpochMilli()
        assertNull(newbornCard(logs, nowMs, today, ZoneId.of("UTC")))
    }
}
