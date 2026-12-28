package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.google.gson.Gson
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.time.LocalDate

/** Pinning a metric from Me or a person's snapshot says when it failed, and the star sends it again. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class MetricPinRetryTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val path = "$base/metric-ranges/favorite"
    private val gson = Gson()
    private val star = hasContentDescription("Pin ", substring = true) and hasClickAction()

    @Before fun setup() {
        val member = MemberDto("mem-1", "Maya Ellison", is_self = true, user_id = "user-1")
        api = FakeApi().withEmptyAssessments(); ActivePerson.memberId = "mem-1"
        api.on("$base/members", gson.toJson(listOf(member)))
        api.on("$base/members/mem-1", gson.toJson(member))
        api.on("$base/measurements", """[{"id":"w1","member_id":"mem-1","metric_type":"weight","value":70,"unit":"kg","measured_at":"2026-09-06T08:00:00Z"}]""")
        api.onMethod(path, "PUT", "{}", 503)
    }
    @After fun close() { api.stop(); ActivePerson.memberId = null }

    /** By its own action, as MeasurementAnnotationFavoriteRetryTest does: the row re-lays out as reads land. */
    private fun tapStar() = compose.onNode(star)
        .performSemanticsAction(androidx.compose.ui.semantics.SemanticsActions.OnClick) { click -> click() }

    private fun exercise() {
        compose.waitUntil(10_000) { compose.onAllNodes(star).fetchSemanticsNodes().isNotEmpty() }
        compose.settleFakeApi()
        tapStar()
        compose.waitUntil(5_000) { api.requests.any { it == "PUT $path" } }
        compose.awaitText(FAVORITE_FAILED)
        api.onMethod(path, "PUT", 
            """{"id":"range-1","member_id":"mem-1","metric_type":"weight","unit":"kg","favorite":true}""", 200)
        tapStar()
        // The failure goes as soon as the star is tapped, so wait for the write itself too.
        compose.waitUntilShowing(20_000) {
            api.requests.count { it == "PUT $path" } == 2 && compose.countOf(FAVORITE_FAILED) == 0
        }
        val writes = api.requestBodies.filter { it.first == "PUT" && it.second == path }
        assertEquals(2, writes.size)
        assertEquals(writes[0].third, writes[1].third)
        assertTrue(gson.fromJson(writes[1].third, MetricRangeFavorite::class.java).favorite)
    }

    @Test fun aFailedPinOnThePersonPageIsSaidAndSentAgain() {
        // Three metrics fill the cards at the top, so the weight has a tile with a star.
        fun reading(id: String, metric: String, value: Int, unit: String) =
            """{"id":"$id","member_id":"mem-1","metric_type":"$metric","value":$value,"unit":"$unit","measured_at":"2026-09-06T08:00:00Z"}"""
        api.on("$base/measurements", "[" + listOf(
            reading("h1", "heart_rate", 62, "bpm"), reading("o1", "oxygen_saturation", 98, "%"),
            reading("t1", "respiratory_rate", 14, "breaths/min"), reading("w1", "weight", 70, "kg"),
        ).joinToString() + "]")
        val vm = testViewModel(api.repository())
        compose.renderScreen { PersonScreen(vm, testSession(), "mem-1", {}, showHouseholdRail = false) }
        exercise()
    }

    @Test fun aFailedPinOnMeIsSaidAndSentAgain() {
        val vm = compose.loggedInTestViewModel(api.repository())
        compose.renderScreen { MeScreen(vm, testSession(), {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, today = LocalDate.of(2026, 9, 7), hour = 14, onOpenMemberSection = { _, _ -> }) }
        compose.awaitText("More about your health")
        // The disclosure closes again once the roster names whose page this is.
        compose.awaitText("Maya Ellison")
        compose.settleFakeApi()
        compose.onNodeWithText("More about your health").performScrollTo().performClick()
        exercise()
    }
}
