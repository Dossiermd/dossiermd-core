package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.DailyTotalsSummaryOut
import com.dossiermd.data.MeasurementDailyOut
import com.dossiermd.data.MeasurementOut
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import org.junit.After
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** A dense steps tile takes its headline, the account's day total, from the server's summary. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class DenseStepsTileTest {
    @get:Rule val compose = createComposeRule()
    private val api = FakeApi()
    private val answer = CountDownLatch(1)
    @After fun close() { answer.countDown(); api.stop(); OfflineState.markOnline() }

    private fun days(steps: Double) = listOf("2026-11-04", "2026-11-05").map {
        MeasurementDailyOut("m", "steps", day = it, grain = "day", hour = -1, count = 90, n_total = 90, mean = steps / 90, min = 1.0, max = 200.0,
            total = steps, unit = "steps")
    }

    @Test fun theTotalIsOnlyUnavailableOnceAskedForAndIsReadAgainWhenTheDayChanges() {
        var total = 8214.0
        api.onMethodResponse("families/$FAMILY_ID/measurements/summary", "GET") { request ->
            answer.await(30, TimeUnit.SECONDS)
            summaryPolicyResponse(request, { _, _ -> DailyTotalsSummaryOut(days_logged = 1, first = total, last = total, max = total, mean = total, min = total, total = total) }) { _, _ -> null }
        }
        val repo = api.repository()
        val rows = listOf(canonicalReadingFixture(MeasurementOut("s", "m", "steps", "steps", "2026-11-05T08:00:00Z", 12.0, source = "manual")))
        var history by mutableStateOf(days(8214.0))
        compose.renderScreen { MeasurementSparklines(rows, onPick = {}, repo = repo, familyId = FAMILY_ID, days = history) }
        compose.waitUntil(10_000) { api.requests.any { it.endsWith("/measurements/summary") } }
        compose.onNodeWithText(DAY_TOTAL_UNAVAILABLE).assertDoesNotExist()
        answer.countDown()
        compose.awaitText("8,214")
        total = 5000.0
        history = days(5000.0)
        compose.awaitText("5,000")
    }
}
