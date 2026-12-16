package com.dossiermd.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.ui.design.DossierShell
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

/**
 * Today's figures open the tracker they came from, for the person they belong to, on the exact
 * metric — what Home's metric cards pinned (a card that dropped its person or its metric opened the
 * wrong series). Home's weight and resting-heart-rate cards are gone with its dashboard grid; those
 * series are Trends rows now, which open `measurements/{member}?metric={key}` the same way.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class HomeMetricNavigationTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private lateinit var repo: DossierMDRepository
    private val base = "families/$FAMILY_ID"
    private val today = LocalDate.of(2026, 9, 7)
    private var previousZone: String? = null
    @Before fun setup() {
        previousZone = DateFormatPrefs.timeZone
        DateFormatPrefs.timeZone = "UTC"
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true},{"id":"mem-2","display_name":"Robert Ellison"}]""")
        api.on("$base/measurements", "[]")
        api.onQuery("$base/measurements", mapOf("metric_type" to "blood_pressure"), canonicalReadingsJson("""[
            {"id":"bp1","member_id":"mem-2","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-05T08:00:00Z","value":132,"value2":85},
            {"id":"bp2","member_id":"mem-2","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-06T08:00:00Z","value":138,"value2":86},
            {"id":"bp3","member_id":"mem-2","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-07T08:00:00Z","value":142,"value2":88}]
        """))
        api.onQuery("$base/measurements", mapOf("metric_type" to "steps"), canonicalReadingsJson("""[
            {"id":"st1","member_id":"mem-2","metric_type":"steps","unit":"steps","measured_at":"2026-09-06T18:00:00Z","value":8120},
            {"id":"st2","member_id":"mem-2","metric_type":"steps","unit":"steps","measured_at":"2026-09-07T09:00:00Z","value":4180}]
        """))
        // The steps tile (today 4,180) and the household check's "elevated" read the summary.
        api.onSummaryPolicies(FAMILY_ID, totals = testStepsTotals(listOf(8120.0, 4180.0))) { _, metric ->
            if (metric == "blood_pressure") testGeneralBpRange() else null
        }
        api.on("$base/sleep-entries", """[{"id":"s1","member_id":"mem-2","night_of":"2026-09-05","duration_min":390},{"id":"s2","member_id":"mem-2","night_of":"2026-09-06","duration_min":420},{"id":"s3","member_id":"mem-2","night_of":"2026-09-07","duration_min":414}]""")
        api.on("$base/nutrition-goal", """{"member_id":"mem-2"}""")
        api.on("$base/cycle-preference", """{"member_id":"mem-2"}""")
        repo = api.repository()
    }
    @After fun cleanup() {
        api.stop()
        compose.clearSessionStore(repo.tokens)
        ActivePerson.clear()
        DateFormatPrefs.timeZone = previousZone
    }

    @Test fun cardsKeepSelectedPersonAndExactMetric() = exercise(false)
    @Test fun darkDoubleTextCardsKeepAllDestinationsReachable() = exercise(true)

    private fun exercise(large: Boolean) {
        val opened = mutableListOf<String>()
        val session = testSession()
        val vm = compose.loggedInTestViewModel(repo, session)
        compose.runOnIdle { ActivePerson.memberId = "mem-2" }
        compose.renderScreen(widthDp = 412, heightDp = 892, theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            DossierShell(tabDestinations(), Dest.Home.route, {}, {}) { padding ->
                Box(Modifier.fillMaxSize().padding(padding)) {
                    TodayScreen(vm, session, today, onOpen = { opened += it }, onQuickLog = { _, _ -> }, onLogReading = {})
                }
            }
        }
        compose.awaitText("142/88")
        // The household check is its own read, independent of the day's figures; wait for its
        // resolved attribution rather than capturing "Checking household blood pressure…".
        compose.awaitText("Robert · 3 of 3 outside your range")
        compose.awaitText("4,180")
        compose.awaitText("Sleep · last night")
        compose.awaitText("target 90–120")
        compose.capture(if (large) "home-metric-targets-dark-large" else "home-metric-targets-light")
        fun click(label: String) {
            val button = hasClickAction() and hasAnyDescendant(hasText(label, substring = false))
            compose.onNode(button, useUnmergedTree = true).performScrollTo().performClick()
        }
        click("142/88")
        click("Steps")
        click("Sleep · last night")
        if (large) compose.capture("home-metric-targets-dark-large-lower")
        assertEquals(
            listOf("measurements/mem-2?metric=blood_pressure", "measurements/mem-2?metric=steps", "sleep/mem-2"),
            opened,
        )
        assertFalse(api.requests.any { it.startsWith("POST ") || it.startsWith("PUT ") })
    }
}
