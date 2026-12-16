package com.dossiermd.ui

import android.content.Intent
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.MainActivity
import com.dossiermd.navRouteFromIntent
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** OS ingress must reach the real Measurements screen with its selected series intact.
 *  TWIN: iOS LoginDestinationTests.testPendingMeasurementSelectorsReachRouteBuilder. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class PendingMeasurementNavigationTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"

    @Before fun setup() {
        ActivePerson.memberId = "mem-2"
        PendingNav.route = null
        PendingAdd.target = null
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true},{"id":"mem-2","display_name":"Robert Ellison"}]""")
            .on("$base/notifications", "[]").on("$base/usage", "{}")
            .on("$base/measurements", "[]").on("$base/metric-ranges", "[]")
    }

    @After fun teardown() {
        api.stop()
        ActivePerson.clear()
        PendingNav.route = null
        PendingAdd.target = null
    }

    @Test fun bareMetricIntentKeepsTheActivePersonAndRequestedSeries() =
        open("measurements?metric=blood_glucose&next=settings", "mem-2")

    @Test fun scopedMetricIntentKeepsItsPersonAndRequestedSeries() =
        open("measurements/mem-1?metric=blood_glucose&next=settings", "mem-1")

    private fun open(route: String, member: String) {
        val vm = compose.loggedInTestViewModel(api.repository())
        compose.runOnIdle { ActivePerson.memberId = "mem-2" }
        compose.renderScreen {
            MainShell(vm, AuthState.LoggedIn(testSession()), foregroundServices = false, initialDestination = "home")
        }
        compose.waitUntil(20_000) {
            compose.onAllNodes((hasText("Today") or hasContentDescription("Today")) and isSelected())
                .fetchSemanticsNodes().size == 1
        }
        compose.runOnIdle {
            // The same intent adapter MainActivity uses, then the production pending-nav consumer.
            PendingNav.route = navRouteFromIntent(Intent().putExtra(MainActivity.EXTRA_NAV_ROUTE, route))
        }
        compose.awaitText("Blood glucose")
        compose.waitUntil(20_000) {
            api.requestUrls.any {
                val url = it.toHttpUrl()
                url.encodedPath == "/$base/measurements" &&
                    url.queryParameter("member_id") == member && url.queryParameter("metric_type") == "blood_glucose"
            }
        }
        compose.onNode((hasText("Track") or hasContentDescription("Track")) and isSelected()).assertExists()
        compose.runOnIdle {
            assertNull(PendingNav.route)
            assertEquals(member, ActivePerson.memberId)
        }
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }
}
