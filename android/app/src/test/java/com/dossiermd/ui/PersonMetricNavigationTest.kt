package com.dossiermd.ui

import androidx.compose.material3.Text
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.navigation.*
import androidx.navigation.compose.*
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class PersonMetricNavigationTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() {
        api = FakeApi()
        val base = "families/$FAMILY_ID"
        api.on("$base/members/mem-1", """{"id":"mem-1","display_name":"Robert Ellison","sex":"male","birth_date":"1958-04-03"}""")
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison"},{"id":"mem-2","display_name":"Maya Ellison","is_self":true}]""")
        api.on("$base/measurements", canonicalReadingsJson("""[
            {"id":"bp1","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-08-01T08:00:00Z","value":128,"value2":82},
            {"id":"bp2","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-08-02T08:00:00Z","value":132,"value2":84},
            {"id":"g1","member_id":"mem-1","metric_type":"blood_glucose","unit":"mmol/L","measured_at":"2026-08-01T08:00:00Z","value":6.8},
            {"id":"g2","member_id":"mem-1","metric_type":"blood_glucose","unit":"mmol/L","measured_at":"2026-08-02T08:00:00Z","value":7.4}]
        """))
        api.on("$base/metric-ranges", "[]")
        // The card's "systolic range 90–120" is the summary's delivered general reference.
        api.onSummaryPolicies(FAMILY_ID) { _, metric -> testGeneralRange(metric) }
        api.on("$base/lab-panels", "[]")
    }
    @After fun cleanup() { api.stop(); ActivePerson.clear() }
    @Test fun profileCardsReplacePreviousPersonAndMetric() = navigate(false)
    @Test fun profileCardsKeepExactTargetsAtDoubleText() = navigate(true)
    private fun navigate(large: Boolean) {
        val vm = compose.loggedInTestViewModel(api.repository())
        compose.runOnIdle { ActivePerson.memberId = "mem-2" }
        lateinit var nav: NavHostController
        compose.renderScreen(widthDp=412, heightDp=892, fontScale=if(large) 2f else 1f,
            theme=if(large) ThemeMode.DARK else ThemeMode.LIGHT) {
            nav = rememberNavController()
            NavHost(nav, startDestination="measurements/mem-2?metric=weight") {
                composable("measurements/{memberId}?metric={metric}", arguments=listOf(
                    navArgument("memberId") { type=NavType.StringType },
                    navArgument("metric") { type=NavType.StringType; nullable=true; defaultValue=null },
                )) { Text("Measurement destination") }
                composable("person/{memberId}") {
                    PersonScreen(vm, testSession(), "mem-1", {},
                        onOpenMeasurements={ fail("Metric card used the generic callback") },
                        onOpenMetric={ member, metric -> nav.navigate(personMetricRoute(member, metric)) },
                        today=java.time.LocalDate.of(2026,9,7))
                }
            }
        }
        compose.runOnIdle {
            assertEquals("mem-2", nav.currentBackStackEntry?.arguments?.getString("memberId"))
            assertEquals("weight", nav.currentBackStackEntry?.arguments?.getString("metric"))
            nav.navigate("person/mem-1")
        }
        for ((label, metric) in listOf("Blood pressure" to "blood_pressure", "Blood glucose" to "blood_glucose")) {
            compose.awaitText("132/84  mmHg")
            compose.awaitText("7.4  mmol/L")
            // The stories draw on the readings alone; the ranges read only decorates them, and it
            // is still in flight on a slow runner. This golden is about the targets, so wait for them.
            compose.awaitText("systolic range 90–120")
            // Each tile's range is its own read: the glucose one can still be in flight when the
            // blood-pressure one has landed, and a golden taken then shows glucose without its band
            // plus the "Targets unavailable" banner (CI, 2026-11-05).
            compose.awaitText("range 3.9–7.8")
            // The vital STORIES lead the tab, above the Snapshot tiles and the Measurements
            // card's metric chips — which carry the same metric name, so take the first.
            val card = hasClickAction() and hasAnyDescendant(hasText(label))
            compose.onAllNodes(card, useUnmergedTree=true).onFirst().performScrollTo()
            if (metric == "blood_pressure") compose.capture(if(large) "person-metric-targets-dark-large" else "person-metric-targets-light")
            compose.onAllNodes(card, useUnmergedTree=true).onFirst().performClick()
            compose.runOnIdle {
                assertEquals("mem-1", nav.currentBackStackEntry?.arguments?.getString("memberId"))
                assertEquals(metric, nav.currentBackStackEntry?.arguments?.getString("metric"))
                assertEquals("mem-2", ActivePerson.memberId)
                nav.popBackStack()
            }
        }
        assertFalse(api.requests.any { it.startsWith("POST ") || it.startsWith("PATCH ") || it.startsWith("DELETE ") })
    }
    @Test fun failedVitalsOfferExactProfileChartAndLabRecovery() {
        api.on("families/$FAMILY_ID/measurements", "{}", statusCode = 503)
        api.on("families/$FAMILY_ID/lab-panels", "{}", statusCode = 503)
        val vm = testViewModel(api.repository())
        var metricTarget: Pair<String, String>? = null
        var labTarget: String? = null
        compose.renderScreen(theme = ThemeMode.DARK, fontScale = 2f) {
            PersonScreen(vm, testSession(), "mem-1", {},
                onOpenMetric = { member, metric -> metricTarget = member to metric },
                onOpenLabs = { labTarget = it })
        }
        compose.awaitText(com.dossiermd.ui.design.sectionReadError("this person's measurements"))
        // The labs section is its own read, and the golden below includes its recovery action: wait for it
        // before scrolling and capturing, not only for the vitals' failure text.
        compose.awaitText("Open lab results")
        compose.onNodeWithText("Open blood pressure chart").performScrollTo().assertIsEnabled()
        compose.capture("person-vitals-failure-recovery-dark-large")
        compose.onNodeWithText("Open blood pressure chart").performClick()
        compose.runOnIdle { assertEquals("mem-1" to "blood_pressure", metricTarget) }
        compose.onNodeWithText("Open lab results").performScrollTo().performClick()
        compose.runOnIdle { assertEquals("mem-1", labTarget) }
        assertTrue(api.requests.none { it.startsWith("POST ") })
    }

    @Test fun customMetricRouteEncodesReservedCharacters() {
        val route = personMetricRoute("person / one", "other:Glucose & ketones")
        assertEquals("measurements/person%20%2F%20one?metric=other%3AGlucose%20%26%20ketones", route)
    }
    @Test fun legacyMeasurementCallbackStillReceivesCardClicks() {
        var opened = 0
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            PersonScreen(vm, testSession(), "mem-1", {}, onOpenMeasurements={ assertEquals("mem-1", it); opened++ })
        }
        compose.awaitText("132/84  mmHg")
        compose.onAllNodes(hasClickAction() and hasAnyDescendant(hasText("Blood pressure")), useUnmergedTree=true)
            .onFirst().performScrollTo().performClick()
        compose.runOnIdle { assertEquals(1, opened) }
    }
}
