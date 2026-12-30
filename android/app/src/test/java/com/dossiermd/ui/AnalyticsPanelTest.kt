package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.BpBelowStage1Out
import com.dossiermd.data.HourStat
import com.dossiermd.data.LatestReadingOut
import com.dossiermd.data.MeasurementVerdictOut
import com.dossiermd.data.PairedSummary
import com.dossiermd.data.RangePercentagesOut
import com.dossiermd.data.SeriesSummaryOut
import com.dossiermd.data.WeekdayStat
import java.util.Locale
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * The statistics panel and the glucose card show the server's complete summary and nothing else. The
 * vectors are the server's own answers. TWIN: web MetricAnalyticsPanel.test.tsx, iOS AnalyticsPanelTests.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class AnalyticsPanelTest {
    @get:Rule val compose = createComposeRule()

    private fun series(metric: String, tier: String = "full", n: Int = 5) =
        SeriesSummaryOut(metric_type = metric, n = n, n_total = n, analytics_count = n, analytics_tier = tier)

    private fun shares(within: Double) = RangePercentagesOut(below = 100 - within, within = within, above = 0.0, denominator = 5.0)

    private fun latest(value: Double, value2: Double? = null) = LatestReadingOut("r", "2026-10-16T08:00:00Z", value, value2)

    private fun tiles(s: SeriesSummaryOut, unit: String? = null, sparse: Boolean = false, minor: Boolean = false) =
        metricInsightTiles(s.metric_type, s, unit, sparse, minor)

    private fun bp(sys: Double, dia: Double?, below: Double? = 100.0, judged: Boolean = true) = series("blood_pressure").copy(
        mean = sys, value2 = dia?.let { PairedSummary(mean = it) },
        bp_below_stage1 = BpBelowStage1Out(5, 5, below).takeIf { dia != null },
        verdicts = if (judged) listOf(MeasurementVerdictOut(basis = "window_mean")) else emptyList(),
    )

    private fun panel(s: SummaryState, metric: String, unit: String?, cumulative: Boolean = false) = compose.renderScreen {
        Column(Modifier.verticalScroll(rememberScrollState())) { MetricAnalyticsPanel(s, metric, null, unit, cumulative) }
    }

    // --- what the panel may show ---------------------------------------------------------------

    @Test fun theResponseDecidesWhatThePanelShows() {
        fun content(s: SeriesSummaryOut) = analyticsPanelContent(SummaryState.Ready(s), s.unit)
        assertTrue(content(contractSummary("complete")) is PanelContent.Figures)
        assertEquals(PanelContent.Nothing, content(contractSummary("sparse_urgent")))
        assertEquals(PanelContent.Nothing, content(series("weight", "hidden", 0)))
        assertEquals(PanelContent.Message(listOf(SUMMARY_UNAVAILABLE, "1 excluded from calculations — Unit needs review.")),
            content(contractSummary("excluded_only")))
        assertEquals(PanelContent.Message(listOf(SUMMARY_UNAVAILABLE)), analyticsPanelContent(SummaryState.Unavailable(), "kg"))
        assertEquals(PanelContent.Message(listOf(SUMMARY_UNSUPPORTED)), analyticsPanelContent(SummaryState.Unsupported(), "kg"))
    }

    @Test fun anUnreadableSummaryShowsNoFigure() {
        panel(SummaryState.Unavailable(), "blood_glucose", "mmol/L")
        compose.onNodeWithText(SUMMARY_UNAVAILABLE).assertExists()
        compose.onNodeWithText("Analytics").assertDoesNotExist()
        compose.onNodeWithText("Average").assertDoesNotExist()
    }

    @Test fun thePanelShowsTheServersFigures() {
        panel(SummaryState.Ready(contractSummary("complete").copy(median = 7.0, p25 = 5.0, p75 = 10.0)), "blood_glucose", "mmol/L")
        for (text in listOf("5 readings", "7.6 mmol/L", "3.9–12 mmol/L", SUMMARY_TIME_WEIGHTED, "Below 0% · In range 75% · Above 25%")) {
            compose.onNodeWithText(text).assertExists()
        }
        compose.onNodeWithText("More statistics", substring = true).performScrollTo().performClick()
        compose.onNodeWithText("7 mmol/L").assertExists()
        compose.onNodeWithText("5–10 mmol/L").assertExists()
    }

    @Test fun anEdgeTheServerCouldNotReadIsNeverWithinRange() {
        for (case in listOf("unavailable_personal_edge", "glucose_high_only")) {
            assertNull(case, contractSummary(case).percentages)
            assertTrue(case, tiles(contractSummary(case).copy(metric_type = "respiratory_rate")).isEmpty())
            assertNull(case, glucoseTargetLine(contractSummary(case), "mmol/L"))
        }
        panel(SummaryState.Ready(contractSummary("unavailable_personal_edge")), "blood_glucose", "mmol/L")
        compose.onNodeWithText("5 readings").assertExists()
        compose.onNodeWithText("In range", substring = true).assertDoesNotExist()
    }

    @Test fun aCumulativePanelReadsDayTotals() {
        panel(SummaryState.Ready(contractSummary("cumulative_uneven")), "other", "L", cumulative = true)
        for (text in listOf("5 days", "16 L", "30 L", "80 L", "Below 20% · In range 60% · Above 20%", SUMMARY_SHARE_OF_LOGGED_DAYS)) {
            compose.onNodeWithText(text).assertExists()
        }
    }

    @Test fun theCountIsTheResponses() {
        assertEquals("4,032 readings", analyticsCountLine(series("heart_rate", n = 4032), false))
        assertEquals("1 reading", analyticsCountLine(series("heart_rate", n = 1), false))
        assertEquals("5 days", analyticsCountLine(contractSummary("cumulative_uneven"), true))
        assertEquals("0 days", analyticsCountLine(series("steps", n = 3), true))
    }

    // --- key figures and insights --------------------------------------------------------------

    @Test fun anExtremeReadingIsNamedBesideTheAverageItPulls() {
        val s = series("weight").copy(mean = 118.0, median = 82.6, p25 = 82.4, p75 = 83.0, min = 82.0, max = 260.0)
        assertEquals("Extreme readings pull this average up. The median, 82.6 kg, is a steadier guide.", extremeAverageNote(s, "kg"))
        assertEquals("Extreme readings pull this average down. The median, 82.6, is a steadier guide.",
            extremeAverageNote(s.copy(mean = 71.0, min = 13.0, max = 83.0), null))
        assertNull(extremeAverageNote(s.copy(mean = 82.6, max = 84.0), "kg"))
        assertNull(extremeAverageNote(s.copy(median = null), "kg"))
    }

    @Test fun bloodPressureKeyFiguresArePairs() {
        val s = contractSummary("bp_components")
        assertEquals(listOf("Latest" to "110/— mmHg", "Range" to "85/55–130/95 mmHg"), bpKeyFigureTiles(s, "mmHg"))
        val prev = Locale.getDefault()
        try {
            // Twinned copy: a German phone still prints "118.5", as web and iOS do.
            Locale.setDefault(Locale.GERMANY)
            assertEquals("Latest" to "118.5/72 mmHg",
                bpKeyFigureTiles(s.copy(latest = latest(118.5, 72.0)), "mmHg").first())
        } finally {
            Locale.setDefault(prev)
        }
    }

    @Test fun bloodPressureInsightsNeedAPairAndTheServersOwnVerdict() {
        // A mean of 119.5 is 120, "Elevated", not a truncated 119 "Normal".
        assertEquals(listOf("Average BP" to "120/79 mmHg", "Category" to "Elevated", "Below 130/80" to "100%"),
            tiles(bp(119.5, 79.0), "mmHg"))
        assertEquals(listOf("Average BP" to "120/79 mmHg", "Below 130/80" to "67%"), tiles(bp(119.5, 79.0, 66.7, judged = false), "mmHg"))
        // The stages are adults' cut-points.
        assertEquals(listOf("Average BP" to "120/79 mmHg"), tiles(bp(119.5, 79.0), "mmHg", minor = true))
        // No diastolic at all: no invented "/0", no share and no category.
        assertEquals(listOf("Average BP" to "122/— mmHg"), tiles(bp(121.5, null), "mmHg"))
        assertEquals(listOf("Average BP", "Category"), tiles(bp(119.5, 79.0), sparse = true).map { it.first })
    }

    @Test fun aShareIsTheServersAndASparseWindowHasNone() {
        val range = testDelivered("/min", 12.0, 20.0)
        val rate = series("respiratory_rate").copy(resolved_range = range, percentages = shares(66.7))
        assertEquals(listOf("Within your range (12–20)" to "67%"), tiles(rate))
        assertTrue(tiles(rate, sparse = true).isEmpty())
        val inr = series("inr").copy(resolved_range = testDelivered(null, 2.0, 3.0), percentages = shares(80.0),
            latest = latest(2.55))
        assertEquals(listOf("In range (2–3)" to "80%"), tiles(inr))
        assertTrue(tiles(inr, sparse = true).isEmpty())
    }

    @Test fun aFigureStandsOnce() {
        fun figures(s: SeriesSummaryOut, unit: String?, cumulative: Boolean = false) = panelFigures(s.metric_type, s, unit, cumulative, false, false)
        val heart = series("heart_rate").copy(mean = 72.4, min = 58.0, max = 110.0, latest = latest(70.0))
        assertEquals(("Average" to "72.4 bpm") to listOf("Latest" to "70 bpm", "Range" to "58–110 bpm"), figures(heart, "bpm"))
        val weight = series("weight").copy(mean = 79.5, first = 80.0, last = 78.9, min = 78.9, max = 80.0, latest = latest(78.9))
        assertEquals(("Average" to "79.5 kg") to listOf("Net change" to "-1.1 kg", "Latest" to "78.9 kg", "Range" to "78.9–80 kg"), figures(weight, "kg"))
        val inr = series("inr").copy(mean = 2.5, min = 2.0, max = 3.0, latest = latest(2.55))
        assertEquals("Latest" to "2.55", figures(inr, null).second.first())
        val pressure = bp(119.5, 79.0).copy(min = 110.0, max = 130.0, latest = latest(118.0, 78.0))
        assertEquals("Average BP" to "120/79 mmHg", figures(pressure, "mmHg").first)
        assertEquals(listOf("Category", "Below 130/80", "Latest", "Range"), figures(pressure, "mmHg").second.map { it.first })
        assertEquals("16 L", figures(contractSummary("cumulative_uneven"), "L", cumulative = true).first?.second)
    }

    @Test fun aChildsBmiHasNoAdultCategory() {
        val bmi = series("bmi").copy(latest = latest(16.0))
        assertTrue(tiles(bmi, minor = true).isEmpty())
        assertEquals(listOf("Category" to "Underweight"), tiles(bmi))
    }

    @Test fun patternsWeightEachHourByItsReadings() {
        val parts = partOfDayFromSummary(listOf(HourStat(hour = 6, mean = 5.0, n = 288), HourStat(hour = 7, mean = 15.0, n = 2)))
        assertEquals((288 * 5.0 + 2 * 15.0) / 290, parts[1].mean, 1e-9)
        assertEquals(listOf(0, 290, 0, 0), parts.map { it.count })
        val week = weekdayFromSummary(listOf(WeekdayStat(mean = 7.0, n = 3, weekday = 6)))
        assertEquals("Sun" to 7.0, week.last().label to week.last().mean)
        assertEquals(0, week.first().count)
    }

    // --- glucose -------------------------------------------------------------------------------

    @Test fun eachGlucoseUnitReadsItsOwnConsensusTable() {
        val s = contractSummary("complete")
        val mmol = glucoseBandRows(s, "mmol/L")
        assertEquals(listOf("Very low (<3)", "Low (3–3.9)", "In range (3.9–10)", "High (10–13.9)", "Very high (>13.9)"), mmol.map { it.label })
        assertEquals(listOf(0.0, 0.0, 75.0, 25.0, 0.0), mmol.map { it.percent })
        // Its own table, never the converted other one: 10 mmol/L is above 180 mg/dL.
        val mg = glucoseBandRows(s, "mg/dL")
        assertEquals(listOf("Very low (<54)", "Low (54–70)", "In range (70–180)", "High (180–250)", "Very high (>250)"), mg.map { it.label })
        assertEquals(74.916, mg[2].percent, 1e-3)
        assertTrue(glucoseBandRows(s.copy(consensus_distributions = emptyMap()), "mmol/L").isEmpty())
        assertEquals("Personal target 3.9–10 mmol/L: 75% in target", glucoseTargetLine(s, "mmol/L"))
        assertNull(glucoseTargetLine(s.copy(analytics_tier = "sparse"), "mmol/L"))
    }

    @Test fun theGlucoseCardShowsTheServersCompleteFigures() {
        // The same count, average, GMI, CV and time in range the web card shows for this answer.
        val s = contractSummary("complete").copy(n = 25_920)
        compose.renderScreen { Column(Modifier.verticalScroll(rememberScrollState())) { GlucoseAnalyticsCard(SummaryState.Ready(s), "mmol/L") } }
        for (text in listOf("25,920", "7.6 mmol/L", "6.6%", "40.0%", "75.0%", "25.0%")) compose.onNodeWithText(text).assertExists()
    }

    @Test fun aGlucoseCardWithoutASummaryHasNoFigures() {
        var retries = 0
        compose.renderScreen { Column { GlucoseAnalyticsCard(SummaryState.Unavailable(), "mmol/L", onRetry = { retries++ }) } }
        compose.onNodeWithText(SUMMARY_UNAVAILABLE).assertExists()
        compose.onNodeWithText("Average").assertDoesNotExist()
        compose.onNodeWithText("Try again").performClick()
        compose.runOnIdle { assertEquals(1, retries) }
    }
}
