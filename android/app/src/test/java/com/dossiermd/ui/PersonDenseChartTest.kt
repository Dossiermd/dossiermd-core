package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.MeasurementDailyOut
import com.dossiermd.data.MeasurementDailyResponse
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.RollupCoverage
import java.time.Instant
import java.time.ZoneOffset
import java.time.temporal.ChronoUnit
import org.junit.After
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** The person page's chart over a history too dense to be read whole. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class PersonDenseChartTest {
    @get:Rule val compose = createComposeRule()
    private val api = FakeApi()
    @After fun close() { api.stop(); OfflineState.markOnline() }

    private val now = Instant.now().truncatedTo(ChronoUnit.HOURS)
    private fun bucket(at: Instant, grain: String, count: Int) = at.atOffset(ZoneOffset.UTC).let {
        MeasurementDailyOut("m", "heart_rate", day = it.toLocalDate().toString(), grain = grain, hour = if (grain == "hour") it.hour else -1,
            count = count, n_total = count, mean = 70.0, min = 60.0, max = 80.0, total = 70.0 * count, unit = "bpm")
    }

    private fun show(count: Int = 1440) {
        api.onSummaryPolicies(FAMILY_ID) { _, _ -> null }
        val repo = api.repository()
        val latest = canonicalReadingFixture(MeasurementOut("r", "m", "heart_rate", "bpm", now.toString(), 71.0, source = "device"))
        compose.renderScreen {
            MeasurementsBody(listOf(latest), emptyList(), false, repo, FAMILY_ID, "m", {}, {}, null, days = listOf(bucket(now, "day", count)))
        }
    }

    @Test fun aLightlyLoggedSeriesKeepsItsReadings() {
        api.on("families/$FAMILY_ID/measurements", com.google.gson.Gson().toJson((0L..5L).map {
            canonicalReadingFixture(MeasurementOut("r$it", "m", "heart_rate", "bpm", now.minus(it, ChronoUnit.HOURS).toString(), 70.0 + it, source = "manual"))
        }))
        show(count = 30)
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Loading chart…").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("mean", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Add another reading to see a trend.").assertDoesNotExist()
        assertTrue(api.requests.none { it.endsWith("/measurements/daily") })
    }

    @Test fun oneDayOfReadingsIsDrawnByTheHour() {
        api.on("families/$FAMILY_ID/measurements/daily", com.google.gson.Gson().toJson(MeasurementDailyResponse(
            coverage = RollupCoverage(complete = true),
            days = (0L..5L).map { bucket(now.minus(it, ChronoUnit.HOURS), "hour", 240) })))
        show()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("hourly mean", substring = true).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Add another reading to see a trend.").assertDoesNotExist()
        assertTrue(api.requests.none { it == "GET families/$FAMILY_ID/measurements" })
    }
}
