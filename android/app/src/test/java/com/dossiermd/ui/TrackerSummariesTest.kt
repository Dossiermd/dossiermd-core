package com.dossiermd.ui

import com.dossiermd.data.*
import com.dossiermd.ui.theme.Tone
import java.time.LocalDate
import java.time.ZoneId
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

// Robolectric only for the loadTrackerSummary(...) cases below, which go through a real
// DossierMDRepository (FakeApi.repository() needs RuntimeEnvironment.getApplication()); the pure
// xSummary()/trackerVisible()/trackerRoute() tests above run unaffected under it.
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class TrackerSummariesTest {
    private val today = LocalDate.of(2026, 9, 29)
    private val utc = ZoneId.of("UTC")

    @Test fun sleep() {
        assertEquals(TrackerSummary("Nothing logged yet", hasData = false), sleepSummary(emptyList(), today))
        val nights = listOf(night("2026-09-28", 420.0), night("2026-09-29", 372.0))
        val s = sleepSummary(nights, today)
        assertEquals("Avg 6h 36m · 2 nights", s.status)
        assertEquals("6h 12m", s.value)
        assertEquals("last night", s.unit)
        assertTrue(s.hasData)
    }

    @Test fun exercise() {
        assertFalse(exerciseSummary(emptyList(), null, today).hasData)
        val goal = WorkoutGoalOut(member_id = "mem-1", weekly_sessions_target = 3, weekly_active_minutes_target = 150)
        val s = exerciseSummary(listOf(workout("2026-09-28", 45.0), workout("2026-09-29", 50.0), workout("2026-09-10", 30.0)), goal, today)
        assertEquals("2 of 3 sessions this week", s.status)
        assertEquals("95", s.value)
        assertEquals("min this week", s.unit)
    }

    @Test fun regimenSaysWhenAdherenceCannotBeScored() {
        assertEquals("Nothing active", regimenSummary(emptyList()).status)
        val s = regimenSummary(listOf(regimen("a", adherence = null), regimen("b", adherence = null)))
        assertEquals("2 active · Building history", s.status) // aggregate: neutral word
        assertEquals(null, s.value)
        val scored = regimenSummary(listOf(regimen("a", adherence = 0.9), regimen("b", adherence = 0.94)))
        assertEquals("92%", scored.value)
    }

    @Test fun regimenAllAsNeededReadsAsNeededNeverNoHistory() {
        // A list of only as-needed regimens must never wear ADHERENCE_NO_HISTORY, which is
        // reserved for a SCHEDULED regimen the server would not score.
        val s = regimenSummary(listOf(regimen("a", adherence = null, frequency = "as_needed")))
        assertEquals("1 active · As needed", s.status)
        assertEquals(null, s.value)
    }

    @Test fun regimenMixOfAsNeededAndUnscoredScheduledStaysNoHistory() {
        // A scheduled regimen the server hasn't scored yet must still read "Not enough
        // history", even alongside an as-needed one — "As needed" is only for an all-PRN list.
        val s = regimenSummary(listOf(
            regimen("a", adherence = null, frequency = "as_needed"),
            regimen("b", adherence = null, frequency = "daily"),
        ))
        assertEquals("2 active · Building history", s.status) // aggregate: neutral word
    }

    @Test fun regimenWeightsByExpectedDosesNotByRegimenCount() {
        // A twice-daily med at 50% and a weekly one at 100% weight by the doses each SCHEDULE
        // expected over the 30-day window — 58 : 4 (the weekly one is anchored on today, so its
        // weekday falls on -7, -14, -21 and -28; doses still due today don't count yet) — the same
        // weight RegimenAdherenceCard combines regimens with (scoredDoses). Not an unweighted
        // mean of the two percentages (which would read 75%): (29 + 4) / 62 = 53.2%.
        val s = regimenSummary(listOf(
            regimen("a", adherence = 0.5, frequency = "twice_daily"),
            regimen("b", adherence = 1.0, frequency = "weekly"),
        ))
        assertEquals("53%", s.value)
    }

    @Test fun regimenExcludesInactiveAndFinishedCourses() {
        val s = regimenSummary(listOf(
            regimen("a", adherence = 0.9),
            regimen("b", adherence = 0.8, active = false),
            regimen("c", adherence = 0.7, courseComplete = true),
        ))
        assertEquals("1 active · 30 days", s.status)
        assertEquals("90%", s.value)
    }

    @Test fun episodesCountThisMonthAndFlagOngoing() {
        val s = episodesSummary(listOf(episode("2026-09-02T10:00:00Z", "migraine", ended = true), episode("2026-09-27T10:00:00Z", "migraine", ended = false),
            episode("2026-08-20T10:00:00Z", "migraine", ended = true)), today, utc)
        assertEquals("Migraine · 2 this month", s.status)
        assertEquals("1 ongoing" to Tone.OCHRE, s.tag)
    }

    // "newest" is by parsed instant, not the raw started_at string — the raw string would pick
    // the "headache" row (lexicographically last) though "migraine" is the true latest instant.
    @Test fun episodesPicksNewestByInstantNotRawString() {
        val rows = listOf(
            episode("2026-09-27T20:00:00+05:00", "migraine", ended = true), // = 2026-09-27T15:00Z
            episode("2026-09-29T02:00:00+05:00", "headache", ended = true), // = 2026-09-28T21:00Z; raw string sorts LAST
            episode("2026-09-28T23:00:00Z", "migraine", ended = true), // the true latest instant
        )
        val s = episodesSummary(rows, today, utc)
        assertEquals("Migraine · 3 this month", s.status)
    }

    @Test fun conditionalTrackersHideOnlyOnASuccessfulEmptyRead() {
        assertFalse(trackerVisible(TrendTracker.CYCLE, Result.success(TrackerSummary("x", hasData = false))))
        assertTrue(trackerVisible(TrendTracker.CYCLE, Result.failure(java.io.IOException())))
        assertFalse(trackerVisible(TrendTracker.CYCLE, null))
        assertTrue(trackerVisible(TrendTracker.SLEEP, Result.success(TrackerSummary("x", hasData = false))))
        assertTrue(trackerVisible(TrendTracker.SLEEP, null))
    }

    @Test fun intimacyRowAppearsOnlyOnceADayIsLoggedAndShowsOnlyACount() {
        val day = CycleLogOut(id = "c1", member_id = "m", logged_on = "2026-10-01", sexual_activity = "protected")
        val period = day.copy(id = "c2", logged_on = "2026-10-02", sexual_activity = null, flow = "heavy")
        assertFalse(TrendTracker.INTIMACY.core)
        assertFalse(intimacySummary(emptyList()).hasData)
        assertFalse(intimacySummary(listOf(period)).hasData) // a period day is not an intimacy day
        val some = intimacySummary(listOf(day, day.copy(id = "c3", logged_on = "2026-10-03")))
        assertTrue(some.hasData)
        assertEquals("2 days logged in the last year", some.status)
        assertFalse(some.status.contains("protected"))
        assertFalse(trackerVisible(TrendTracker.INTIMACY, Result.success(intimacySummary(emptyList()))))
        assertEquals("intimacy/mem-1", trackerRoute(TrendTracker.INTIMACY, "mem-1") { true })
    }

    @Test fun routesOpenTheSelectedPerson() {
        val all: (String) -> Boolean = { true }
        assertEquals("sleep/mem-1", trackerRoute(TrendTracker.SLEEP, "mem-1", all))
        assertEquals("medications/mem-1", trackerRoute(TrendTracker.REGIMEN, "mem-1", all))
        assertEquals("supplements/mem-1", trackerRoute(TrendTracker.REGIMEN, "mem-1") { it != "medications" })
        assertEquals("newborn", trackerRoute(TrendTracker.NEWBORN, "mem-1", all))
        assertEquals("all-entries", trackerRoute(TrendTracker.ALL_ENTRIES, "mem-1", all))
    }

    @Test fun nutrition() {
        assertEquals(TrackerSummary("Nothing logged yet", hasData = false), nutritionSummary(emptyList(), today))
        val s = nutritionSummary(listOf(food("2026-09-28", 1800.0), food("2026-09-29", 2200.0)), today)
        assertEquals("Avg 2,000 kcal · 30 days", s.status)
        assertEquals("2,200", s.value)
        assertEquals("kcal today", s.unit)
        assertTrue(s.hasData)
    }

    @Test fun journal() {
        assertEquals(TrackerSummary("Nothing logged yet", hasData = false), journalSummary(emptyList(), today))
        val s = journalSummary(listOf(journal("2026-09-28", mood = 3), journal("2026-09-29", mood = 4)), today)
        assertEquals("Mood avg 3.5 · 2 entries", s.status)
        assertEquals("Good", s.value) // mood 4 -> MOODS label
        assertEquals("today", s.unit)
        assertTrue(s.hasData)
    }

    @Test fun assessments() {
        assertEquals(TrackerSummary("No questionnaires taken", hasData = false), assessmentsSummary(emptyList(), emptyMap()))
        val rows = listOf(
            assessment("phq9", "2026-08-15", score = 12, maxScore = 27, interpretation = "Moderate depression", severity = "moderate"),
            assessment("phq9", "2026-09-01", score = 8, maxScore = 27, interpretation = "Mild depression", severity = "mild"),
        )
        val s = assessmentsSummary(rows, mapOf("phq9" to "PHQ-9"))
        assertEquals("PHQ-9 · ${fmtShortDate("2026-09-01")}", s.status)
        assertEquals("8", s.value)
        assertEquals("of 27", s.unit)
        assertEquals(listOf(12.0, 8.0), s.points)
        assertEquals("Mild depression" to Tone.OCHRE, s.tag)
        assertTrue(s.hasData)
    }

    // loadTrackerSummary(ASSESSMENTS, ...): the questionnaire-catalog read is a LABEL lookup only —
    // assessmentsSummary already falls back to the raw key when a name is missing from the map — so
    // a failed catalog read must degrade the label, not fail the whole tracker (unlike CYCLE above,
    // where the equivalent default is a false clinical claim).
    @Test fun assessmentsTrackerDegradesTheLabelNotTheWholeSummaryWhenTheCatalogReadFails() {
        val api = FakeApi()
            .on(
                "families/$FAMILY_ID/assessments",
                """[{"id":"a1","member_id":"mem-1","questionnaire_key":"phq9","taken_on":"2026-09-01","score":8,"max_score":27,"answers":{},"created_at":"2026-09-01T00:00:00Z"}]""",
            )
            .on("families/$FAMILY_ID/questionnaire-catalog", "boom", statusCode = 500)
        try {
            val s = runBlocking { loadTrackerSummary(TrendTracker.ASSESSMENTS, api.repository(), testSession(), "mem-1", null, today, 0L) }
            assertEquals("PHQ9 · ${fmtShortDate("2026-09-01")}", s.status) // raw key uppercased, not the catalog's "PHQ-9"
            assertTrue(s.hasData)
        } finally { api.stop() }
    }

    @Test fun treatments() {
        assertFalse(treatmentsSummary(emptyList(), today).hasData)
        assertEquals("No treatment in progress", treatmentsSummary(emptyList(), today).status)
        val s = treatmentsSummary(listOf(treatmentCycle("FOLFOX", "2026-09-20", lengthDays = 14, cyclesPlanned = 6)), today)
        assertEquals("FOLFOX · C1D10", s.status)
        assertEquals("In 5 days", s.value)
        assertEquals("next treatment", s.unit)
        assertTrue(s.hasData)
    }

    // Cycles exist but all are finished (completed/stopped): a successful read that found nothing
    // CURRENT — the boundary a conditional tracker row's visibility rests on — so hasData is
    // true even though there is nothing to show a "next treatment" figure for.
    @Test fun treatmentsWithOnlyFinishedCyclesReportsNoCurrentTreatmentButHasData() {
        val s = treatmentsSummary(listOf(treatmentCycle("FOLFOX", "2026-01-01", lengthDays = 14, cyclesPlanned = 6, status = "completed")), today)
        assertEquals("No treatment in progress", s.status)
        assertEquals(null, s.value)
        assertTrue(s.hasData)
    }

    @Test fun cycle() {
        assertEquals(TrackerSummary("No days logged", hasData = false), cycleSummary(emptyList(), emptyList(), null, today))
        val s = cycleSummary(listOf(cycleLog("2026-09-01", flow = "medium")), emptyList(), null, today)
        assertEquals("Day 29 · Luteal · Period estimated today", s.status)
        assertEquals(null, s.value)
        assertEquals(null, s.unit)
        assertTrue(s.hasData)
    }

    // A person on ovulation-suppressing contraception must never be told "Fertile window" — the
    // same logs, read mid-cycle, land in the fertile window WITHOUT the preference but must not
    // WITH it (cycleOptionsFor is the shared derivation the Cycle screen and this summary both use).
    @Test fun cycleSuppressesOvulationHidesFertileWindow() {
        val logs = listOf(cycleLog("2026-09-01", flow = "medium"))
        val midCycle = LocalDate.of(2026, 9, 12)
        val withoutPref = cycleSummary(logs, emptyList(), null, midCycle)
        assertEquals("Day 12 · Fertile window · Next period estimated in 17 days", withoutPref.status)
        val suppressed = cycleSummary(
            logs, emptyList(), CyclePreferenceOut(member_id = "mem-1", suppresses_ovulation = true), midCycle,
        )
        assertEquals("Day 12 · Follicular · Next period estimated in 17 days", suppressed.status)
    }

    // loadTrackerSummary(CYCLE, ...) is the orchestration layer ABOVE cycleSuppressesOvulationHidesFertileWindow:
    // it used to default a FAILED pregnancies/cyclePreference read to emptyList()/null — exactly the
    // inputs `cycleSummary` treats as "not pregnant, no suppression" — which could show "Fertile
    // window" to someone who IS pregnant, postpartum, or on ovulation-suppressing contraception, but
    // whose secondary read merely failed. Both reads must now fail the whole summary instead
    // (TrendsScreen's trackerRow already renders that failure as "Summary unavailable").
    @Test fun cycleTrackerFailsRatherThanAssumingNotPregnantWhenThePregnanciesReadFails() {
        val api = FakeApi()
            .on("families/$FAMILY_ID/cycle-logs", """[{"id":"c1","member_id":"mem-1","logged_on":"2026-09-01","flow":"medium"}]""")
            .on("families/$FAMILY_ID/pregnancies", "boom", statusCode = 500)
            .on("families/$FAMILY_ID/cycle-preference", """{"member_id":"mem-1"}""")
        try {
            assertThrows(Exception::class.java) {
                runBlocking { loadTrackerSummary(TrendTracker.CYCLE, api.repository(), testSession(), "mem-1", null, today, 0L) }
            }
        } finally { api.stop() }
    }

    @Test fun cycleTrackerFailsRatherThanAssumingNoSuppressionWhenThePreferenceReadFails() {
        val api = FakeApi()
            .on("families/$FAMILY_ID/cycle-logs", """[{"id":"c1","member_id":"mem-1","logged_on":"2026-09-01","flow":"medium"}]""")
            .on("families/$FAMILY_ID/pregnancies", "[]")
            .on("families/$FAMILY_ID/cycle-preference", "boom", statusCode = 500)
        try {
            assertThrows(Exception::class.java) {
                runBlocking { loadTrackerSummary(TrendTracker.CYCLE, api.repository(), testSession(), "mem-1", null, today, 0L) }
            }
        } finally { api.stop() }
    }

    // Pregnancy switched off by the OPERATOR: /pregnancies refuses (404 behind require_flag), and
    // there is no pregnancy to know, so the cycle row still summarises — never "Summary unavailable".
    @Test fun cycleTrackerSummarisesWhenTheOperatorHasSwitchedPregnancyOff() {
        val api = FakeApi()
            .on("families/$FAMILY_ID/cycle-logs", """[{"id":"c1","member_id":"mem-1","logged_on":"2026-09-01","flow":"medium"}]""")
            .on("families/$FAMILY_ID/pregnancies", """{"detail":"Not Found"}""", statusCode = 404)
            .on("families/$FAMILY_ID/cycle-preference", """{"member_id":"mem-1"}""")
        try {
            val session = testSession(featureFlags = mapOf("cycle" to true, "pregnancy" to false))
            val s = runBlocking { loadTrackerSummary(TrendTracker.CYCLE, api.repository(), session, "mem-1", null, today, 0L) }
            assertEquals("Day 29 · Luteal · Period estimated today", s.status)
            assertTrue(api.requests.none { it == "GET families/$FAMILY_ID/pregnancies" })
        } finally { api.stop() }
    }

    // Hidden only by the PERSON (hidden_features), a pregnancy still exists and pauses the predictions.
    @Test fun cycleTrackerStillReadsAPregnancyThePersonHasHidden() {
        val api = FakeApi()
            .on("families/$FAMILY_ID/cycle-logs", """[{"id":"c1","member_id":"mem-1","logged_on":"2026-09-01","flow":"medium"}]""")
            .on(
                "families/$FAMILY_ID/pregnancies",
                """[{"id":"p1","member_id":"mem-1","started_on":"2026-05-01","last_period_date":"2026-05-01","active":true}]""",
            )
            .on("families/$FAMILY_ID/cycle-preference", """{"member_id":"mem-1"}""")
        try {
            val session = testSession().let { it.copy(me = it.me.copy(hidden_features = listOf("pregnancy"))) }
            val s = runBlocking { loadTrackerSummary(TrendTracker.CYCLE, api.repository(), session, "mem-1", null, today, 0L) }
            assertTrue(api.requests.any { it == "GET families/$FAMILY_ID/pregnancies" })
            assertEquals("a pregnancy pauses the cycle's predictions", "Pregnant", s.status)
        } finally { api.stop() }
    }

    @Test fun pregnancy() {
        assertEquals(TrackerSummary("No active pregnancy", hasData = false), pregnancySummary(emptyList(), today))
        val s = pregnancySummary(listOf(pregnancy(active = true, lastPeriodDate = today.minusDays(140).toString())), today)
        assertEquals("Week 20 · trimester 2 · Estimated due date in 140 days", s.status)
        assertEquals(null, s.value)
        assertEquals(null, s.unit)
        assertTrue(s.hasData)
    }

    @Test fun newborn() {
        val nowMs = java.time.Instant.parse("2026-09-29T12:00:00Z").toEpochMilli()
        assertEquals(TrackerSummary("Nothing logged yet", hasData = false), newbornSummary(emptyList(), nowMs, today, utc))
        val logs = listOf(newborn("nursing", "2026-09-29T09:00:00Z"), newborn("diaper", "2026-09-29T10:00:00Z"))
        val s = newbornSummary(logs, nowMs, today, utc)
        assertEquals("Last feed 3 h ago", s.status)
        assertEquals("1", s.value)
        assertEquals("feeds today", s.unit)
        assertTrue(s.hasData)
    }

    @Test fun growth() {
        val toddler = member(birthDate = today.minusYears(5).toString())
        assertFalse(growthSummary(null, emptyList(), today).hasData)
        assertFalse(growthSummary(toddler, emptyList(), today).hasData)
        assertFalse(growthSummary(member(birthDate = today.minusYears(30).toString()), listOf(weight("2026-09-01T00:00:00Z", 70.0)), today).hasData)
        val s = growthSummary(toddler, listOf(weight("2026-09-01T00:00:00Z", 18.0), weight("2026-09-20T00:00:00Z", 19.2)), today)
        assertEquals("Percentile charts", s.status)
        assertEquals("19.2", s.value)
        assertEquals("kg", s.unit)
        assertTrue(s.hasData)
    }

    // "newest" is by parsed instant, not the raw measured_at string. String order agrees with
    // instant order on the date prefix ("…-27" < "…-28" < "…-29") but disagrees within a day once
    // offsets differ — the same mixed-offset trap TrendMetricRowsTest pins for readings.
    @Test fun growthPicksNewestByInstantNotRawString() {
        val toddler = member(birthDate = today.minusYears(5).toString())
        val s = growthSummary(
            toddler,
            listOf(
                weight("2026-09-27T20:00:00+05:00", 60.0), // = 2026-09-27T15:00Z, earliest
                weight("2026-09-29T02:00:00+05:00", 65.0), // = 2026-09-28T21:00Z; raw string sorts LAST
                weight("2026-09-28T23:00:00Z", 70.0), // the true latest instant
            ),
            today,
        )
        assertEquals("70", s.value)
    }

    // An adult's Growth summary must not read a year of weights at all — growthSummary would
    // discard them anyway, but not before a family-wide decrypt on every Trends visit.
    @Test fun growthTrackerMakesNoWeightsReadForAnAdult() {
        val api = FakeApi()
            .on(
                "families/$FAMILY_ID/measurements",
                """[{"id":"m1","member_id":"mem-1","metric_type":"weight","measured_at":"2026-09-01T00:00:00Z","value":70.0,"unit":"kg"}]""",
            )
        try {
            val adult = member(birthDate = today.minusYears(30).toString())
            val s = runBlocking { loadTrackerSummary(TrendTracker.GROWTH, api.repository(), testSession(), "mem-1", adult, today, 0L) }
            assertFalse(s.hasData)
            assertTrue(api.requests.none { it == "GET families/$FAMILY_ID/measurements" })
        } finally { api.stop() }
    }

    private fun night(day: String, durationMin: Double) =
        SleepEntryOut(id = day, member_id = "mem-1", night_of = day, duration_min = durationMin)

    private fun workout(day: String, minutes: Double) =
        WorkoutSessionOut(id = day, member_id = "mem-1", performed_on = day, duration_min = minutes)

    private fun regimen(id: String, adherence: Double?, active: Boolean = true, courseComplete: Boolean = false, frequency: String = "daily") =
        SupplementOut(id = id, member_id = "mem-1", name = id, adherence_30d = adherence, active = active, course_complete = courseComplete, frequency = frequency)

    private fun episode(startedAt: String, kind: String, ended: Boolean) = EpisodeOut(
        id = startedAt, member_id = "mem-1", started_at = startedAt, kind = kind,
        ended_at = if (ended) startedAt else null,
    )

    private fun food(day: String, calories: Double) =
        FoodEntryOut(id = day, member_id = "mem-1", logged_on = day, meal = "lunch", name = "food", nutrients = Nutrients(calories = calories))

    private fun journal(day: String, mood: Int?) =
        JournalEntryOut(id = day, member_id = "mem-1", entry_date = day, text = "", mood = mood)

    private fun assessment(
        key: String,
        takenOn: String,
        score: Int,
        maxScore: Int,
        interpretation: String? = null,
        severity: String? = null,
        bandSeverity: String? = null,
    ) = AssessmentOut(
        id = "$key-$takenOn", member_id = "mem-1", questionnaire_key = key, taken_on = takenOn, score = score, max_score = maxScore,
        interpretation = interpretation, severity = severity, band_severity = bandSeverity, answers = emptyMap(), created_at = "${takenOn}T00:00:00Z",
    )

    private fun treatmentCycle(regimen: String, startedOn: String, lengthDays: Int, cyclesPlanned: Int?, status: String = "active") =
        TreatmentCycleOut(
            id = "$regimen-$startedOn", member_id = "mem-1", started_on = startedOn, cycle_length_days = lengthDays,
            cycles_planned = cyclesPlanned, status = status, regimen = regimen,
        )

    private fun cycleLog(day: String, flow: String? = null, bbt: Double? = null) =
        CycleLogOut(id = day, member_id = "mem-1", logged_on = day, flow = flow, bbt = bbt)

    private fun pregnancy(active: Boolean?, lastPeriodDate: String? = null, startedOn: String = "2026-01-01") =
        PregnancyOut(id = "p1", member_id = "mem-1", last_period_date = lastPeriodDate, started_on = startedOn, active = active)

    private fun newborn(kind: String, startedAt: String) =
        NewbornLogOut(id = startedAt, member_id = "mem-1", kind = kind, started_at = startedAt)

    private fun member(birthDate: String?) =
        MemberDto(id = "mem-1", display_name = "Kid", birth_date = birthDate)

    private fun weight(at: String, value: Double, unit: String? = "kg") =
        canonicalReadingFixture(MeasurementOut(id = at, member_id = "mem-1", metric_type = "weight", measured_at = at, value = value, unit = unit))
}
