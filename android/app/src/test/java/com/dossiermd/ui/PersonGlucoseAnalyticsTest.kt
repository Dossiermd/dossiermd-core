package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** The person page's glucose card reads the server's summary of each window chosen on it. TWIN: iOS. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class PersonGlucoseAnalyticsTest {
    @get:Rule val compose = createComposeRule()
    private val api = FakeApi()
    private val wider = CountDownLatch(1)
    @After fun close() { wider.countDown(); api.stop(); OfflineState.markOnline() }

    @Test fun anotherWindowsFiguresNeverStandUnderTheChosenOne() {
        var reads = 0
        api.onSummaryRead(FAMILY_ID) {
            val first = synchronized(api) { reads++ == 0 }
            if (!first) wider.await(30, TimeUnit.SECONDS)
            contractSummary("complete").copy(n = if (first) 4032 else 25_920)
        }
        val repo = api.repository()
        compose.renderScreen { PersonGlucoseAnalytics(repo, FAMILY_ID, "m", "mmol/L", 0) }
        compose.awaitText("4032")
        compose.onNodeWithText("90D").performClick()
        compose.waitUntil(10_000) { api.requestUrls.count { it.contains("/measurements/summary") } == 2 }
        compose.onNodeWithText("4032").assertDoesNotExist()
        wider.countDown()
        compose.awaitText("25920")
        // Never the readings themselves, however many there are.
        assertEquals(emptyList<String>(), api.requests.filter { it.endsWith("/measurements") })
        assertTrue(api.requestUrls.all { it.contains("agp_slots=48") })
    }
}
