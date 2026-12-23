package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.dossiermd.data.MeasurementOut
import com.google.gson.Gson
import java.time.Instant
import java.time.temporal.ChronoUnit
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import okhttp3.mockwebserver.MockResponse
import org.junit.After
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** The person page's glucose card over a dense history, which reads each chosen window itself. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class PersonGlucoseAnalyticsTest {
    @get:Rule val compose = createComposeRule()
    private val api = FakeApi()
    private val wider = CountDownLatch(1)
    @After fun close() { wider.countDown(); api.stop(); OfflineState.markOnline() }

    private fun rows(count: Int) = Gson().toJson((1..count).map {
        canonicalReadingFixture(MeasurementOut("g$it", "m", "blood_glucose", "mmol/L",
            Instant.now().minus(it.toLong(), ChronoUnit.HOURS).toString(), 6.0, source = "manual"))
    })

    @Test fun anotherWindowsFiguresNeverStandUnderTheChosenOne() {
        var reads = 0
        api.onMethodResponse("families/$FAMILY_ID/measurements", "GET") {
            val first = synchronized(api) { reads++ == 0 }
            if (!first) wider.await(30, TimeUnit.SECONDS)
            MockResponse().setHeader("Content-Type", "application/json").setBody(rows(if (first) 3 else 7))
        }
        val repo = api.repository()
        compose.renderScreen { PersonGlucoseAnalytics(repo, FAMILY_ID, "m", 0) }
        compose.awaitText("3 included")
        compose.onNodeWithText("90D").performClick()
        compose.waitUntil(10_000) { api.requestUrls.count { it.contains("metric_type=blood_glucose") } == 2 }
        compose.onNodeWithText("3 included", substring = true).assertDoesNotExist()
        wider.countDown()
        compose.awaitText("7 included")
    }
}
