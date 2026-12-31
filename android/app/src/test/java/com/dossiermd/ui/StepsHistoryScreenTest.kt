package com.dossiermd.ui

import androidx.compose.ui.test.getUnclippedBoundsInRoot
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.dossiermd.data.MeasurementOut
import com.dossiermd.ui.theme.ThemeMode
import java.time.Instant
import java.time.LocalDate
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** A metric that is one total per day: the figures lead, and nothing is said that only fits a reading. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class StepsHistoryScreenTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val previousZone = DateFormatPrefs.timeZone
    private val today = LocalDate.of(2026, 8, 30)
    private val rows = (0L until 90L).map { back ->
        val steps = if (back == 0L) 1988.0 else if (back == 24L) 32139.0 else 3000.0 + (back * 977) % 5200
        """{"id":"s$back","member_id":"mem-1","metric_type":"steps","unit":"steps","value":$steps,"source":"health_app","measured_at":"${today.minusDays(back)}T12:00:00Z"}"""
    }

    @Before fun setup() {
        DateFormatPrefs.timeZone = "UTC"
        ActivePerson.memberId = null
        api = FakeApi()
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"sex":"male","birth_year":1963}]""")
        val json = canonicalReadingsJson(rows.joinToString(prefix = "[", postfix = "]"))
        api.on("families/$FAMILY_ID/measurements", json)
        api.on("families/$FAMILY_ID/metric-ranges", "[]")
        val readings = rows.map { com.google.gson.Gson().fromJson(it, MeasurementOut::class.java) }
        val values = readings.map { it.value }
        api.onSummaryPolicies(FAMILY_ID, readings = readings, totals = { _, _ -> com.dossiermd.data.DailyTotalsSummaryOut(days_logged = 90, total = values.sum(),
            mean = values.average(), min = values.min(), max = values.max(), first = values.last(), last = values.first(),
            histogram = listOf(2, 14, 31, 27, 12, 3, 0, 1).mapIndexed { i, count -> com.dossiermd.data.HistogramBin(lo = i * 4000.0, hi = (i + 1) * 4000.0, count = count) },
            by_weekday = listOf(5210.4, 4876.0, 6032.6, 5544.0, 4390.0, 7911.0, 3127.0).mapIndexed { i, mean -> com.dossiermd.data.WeekdayStat(mean = mean, n = 12, weekday = i) }) }) { _, _ -> null }
        api.on("families/$FAMILY_ID/measurements/daily", """{"coverage":{"complete":false,"rebuilding":false},"days":[]}""")
    }
    @After fun teardown() { api.stop(); DateFormatPrefs.timeZone = previousZone }

    private fun render(theme: ThemeMode = ThemeMode.LIGHT, fontScale: Float = 1f, heightDp: Int = 1500, ready: String = "Best day") {
        val vm = testViewModel(api.repository())
        compose.renderScreen(heightDp = heightDp, theme = theme, fontScale = fontScale) {
            MeasurementsScreen(vm, testSession(onboarding = mapOf("measurements" to "done")), preselectMetric = "steps",
                currentDay = today, currentTimeMillis = Instant.parse("2026-08-30T17:20:00Z").toEpochMilli(),
                onLogReading = { _, _, _ -> })
        }
        compose.awaitText(ready)
        compose.waitUntil(20_000) { compose.countOf("Loading activity") == 0 }
    }

    @Test fun `the figures come before the ways to type one in`() {
        render()
        compose.shows("1,988")
        compose.shows("Today so far")
        compose.shows("32,139 steps")
        compose.shows("6,033") // Wednesday's average, without a tap
        val best = compose.onNodeWithText("Best day").getUnclippedBoundsInRoot()
        val log = compose.onNodeWithText("Log steps").getUnclippedBoundsInRoot()
        assertTrue("the figures lead", best.bottom < log.top)
        for (wrong in listOf("No reference range", "blood-pressure", "12:00", "summar", "Your full history")) {
            assertEquals(wrong, 0, compose.countOf(wrong))
        }
        compose.capture("measurements-steps-history")
    }

    @Test fun `without the server's sum the newest reading stands as a reading`() {
        api.onSummaryUnavailable(FAMILY_ID)
        render(ready = "Latest · 08/30/2026")
        compose.shows("1,988")
        assertEquals(0, compose.countOf("Today so far"))
        assertEquals(0, compose.countOf("Unit needs review"))
    }

    @Test fun `a refresh never shows a lone reading for the day's total`() {
        render()
        val held = ControlledResponse()
        api.onMethodResponse("families/$FAMILY_ID/measurements", "GET") { held.respond(canonicalReadingsJson(rows.joinToString(prefix = "[", postfix = "]"))) }
        compose.onNodeWithText("Refresh readings").performScrollTo().performClick()
        compose.waitUntilShowing(5_000) { held.isPending }
        compose.awaitText("Refreshing…")
        assertEquals(0, compose.countOf("Latest ·"))
        held.release()
        compose.awaitText("Today so far")
    }

    @Test fun `dark and large text`() {
        render(ThemeMode.DARK, fontScale = 1.6f, heightDp = 2300)
        compose.capture("measurements-steps-history-dark-large")
    }

    @Test fun `a fallback says only what it leaves out`() {
        assertNull(coverageFallbackNote(rebuilding = true, clamped = false, sampled = false))
        assertEquals("Preparing your full history. Until it's ready, this chart shows the last year.",
            coverageFallbackNote(rebuilding = true, clamped = true, sampled = true))
        assertEquals("Your full history can't be shown right now. This chart shows a sample of your readings.",
            coverageFallbackNote(rebuilding = false, clamped = false, sampled = true))
    }

    @Test fun `a typed step count keeps its time and a synced total has none`() {
        fun at(source: String) = readingWhen(MeasurementOut(id = "x", member_id = "m", metric_type = "steps",
            measured_at = "2026-08-29T12:00:00Z", value = 5.0, source = source))
        assertTrue("12:00" in at("manual"))
        assertTrue("12:00" !in at("health_app"))
    }

    @Test fun `blood pressure lines up too`() {
        val bins = listOf(2, 6, 9, 5, 2).mapIndexed { i, count -> com.dossiermd.data.HistogramBin(lo = 110.0 + i * 5, hi = 115.0 + i * 5, count = count) }
        val s = contractSummary("bp_components").copy(n = 24, analytics_tier = "full", mean = 124.2, median = 124.0, p25 = 119.0, p75 = 129.0, sd = 6.1,
            latest = com.dossiermd.data.LatestReadingOut("r", "2026-08-30T08:00:00Z", 121.0, 78.0), min = 112.0, max = 134.0, histogram = bins,
            value2 = com.dossiermd.data.PairedSummary(mean = 79.0, min = 71.0, max = 88.0),
            trend = com.dossiermd.data.SummaryTrendOut("per_reading", -3.4, 12, 12),
            bp_below_stage1 = com.dossiermd.data.BpBelowStage1Out(24, 16, 66.7),
            verdicts = listOf(com.dossiermd.data.MeasurementVerdictOut(basis = "window_mean")))
        compose.renderScreen(heightDp = 760, theme = ThemeMode.DARK) {
            androidx.compose.foundation.layout.Column { MetricAnalyticsPanel(SummaryState.Ready(s), "blood_pressure", null, "mmHg", cumulative = false) }
        }
        compose.capture("measurements-analytics-blood-pressure-dark")
    }
}
