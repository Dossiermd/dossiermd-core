package com.dossiermd.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.padding
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.SupplementOut
import com.dossiermd.ui.design.DossierShell
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PeopleTailoredSummaryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    @Before fun setup() {
        // The cards show ages, so the birth years follow the real year and the ages stay the same.
        val year = todayDate().year
        api = FakeApi().strict().on("$base/members", """[
          {"id":"mem-2","display_name":"Robert Ellison","relationship_label":"Father","birth_year":${year - 68}},
          {"id":"mem-1","display_name":"Maya Ellison","is_self":true,"birth_year":${year - 39}},
          {"id":"child","display_name":"Theo Ellison","relationship_label":"Son","birth_year":${year - 7}},
          {"id":"linked","display_name":"Nadia Ellison","linked_unit_name":"Other household"}]""")
        api.on("$base/notifications", """[{"id":"notice","member_id":"mem-2","read":false}]""")
        api.on("$base/measurements", "[]").on("$base/records", "[]")
        for ((id, metric, value) in listOf(Triple("mem-2", "blood_pressure", "142"), Triple("mem-1", "weight", "71.2"), Triple("child", "height", "126"))) {
            val unit = when(metric) { "blood_pressure" -> "mmHg"; "weight" -> "kg"; else -> "cm" }
            val second = if(metric == "blood_pressure") ",\"value2\":88" else ""
            api.onQuery("$base/measurements", mapOf("member_id" to id, "metric_type" to metric),
                canonicalReadingsJson("""[{"id":"$id-reading","member_id":"$id","metric_type":"$metric","value":$value$second,"unit":"$unit","measured_at":"2026-09-01T08:00:00Z"}]"""))
        }
        api.on("$base/sleep-entries", """[{"id":"night","member_id":"mem-1","night_of":"2026-09-01","duration_min":408,"source":"manual"}]""")
        api.on("$base/supplements", """[
          {"id":"dose","member_id":"mem-2","name":"Example medicine","kind":"medication","active":true,"target_per_day":3,"doses_today":1},
          {"id":"private","member_id":"mem-2","name":"Example medicine","kind":"medication","active":true,"target_per_day":8,"doses_today":0,"exclude_from_processing":true}]""")
    }
    @After fun cleanup() { api.stop() }
    private fun getCount(path: String) = api.requests.count { it == "GET $path" }

    private fun awaitGet(path: String, atLeast: Int = 1) {
        compose.waitUntil(10_000) { getCount(path) >= atLeast }
    }

    /**
     * [visibleCards] is how many person cards the viewport actually composes.
     *
     * The directory is a `LazyColumn`, so a card below the fold issues none of its reads. At a 2×
     * font scale the header's action wraps onto its own row and the "Add a person" footer takes a
     * band of its own, which is enough to push Theo's card out of a 412×900 viewport — so the
     * enlarged case legitimately sees one fewer per-card read, not a missing one.
     */
    private fun awaitPeopleReads(visibleCards: Int = 3) {
        awaitGet("$base/members")
        awaitGet("$base/notifications")
        awaitGet("$base/measurements", atLeast = visibleCards)
        awaitGet("$base/sleep-entries")
        awaitGet("$base/supplements", atLeast = visibleCards - 1)
    }

    private fun assertReadAudit() {
        api.assertNoUnmatchedRequests()
        val writes = api.requests.filterNot { it.startsWith("GET ") }
        Assert.assertTrue("Expected only GET requests, got: ${writes.joinToString()}", writes.isEmpty())
    }
    private fun render(large: Boolean = false) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 412, heightDp = 892, theme = if(large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if(large) 2f else 1f) {
            DossierShell(tabDestinations(), MORE_ROUTE, {}, {}) { insets ->
                Box(Modifier.padding(insets)) { PeopleScreen(vm, testSession(), {}, {}, {}) }
            }
        }
        compose.awaitText("142/88 mmHg")
        compose.waitUntil { compose.onAllNodesWithText("2", substring = false).fetchSemanticsNodes().isNotEmpty() }
        awaitPeopleReads()
    }
    @Test fun bedWakeOnlyNightIsShownAsLoggedInBedTime() {
        api.on("$base/sleep-entries", """[{"id":"night","member_id":"mem-1","night_of":"2026-09-01",
            "sleep_start":"2026-08-31T23:00:00Z","sleep_end":"2026-09-01T07:00:00Z","duration_basis":"unknown"}]""")
        render()
        compose.awaitText("Time in bed 8h")
        compose.onNodeWithText("None yet").assertDoesNotExist()
    }

    @Test fun legacyCachedTotalCannotBeShownAsAsleep() {
        render()
        compose.awaitText("Asleep time not recorded")
        compose.onNodeWithText(fmtDuration(408.0)).assertDoesNotExist()
    }

    @Test fun populatedDirectoryUsesActualPersonSpecificFactsAndShell() {
        render()
        compose.awaitText("71.2 kg")
        compose.awaitText("Asleep time not recorded")
        compose.awaitText("126 cm")
        compose.waitUntil { compose.onAllNodesWithText("Loading…", substring = false).fetchSemanticsNodes().isEmpty() }
        compose.capture("people-tailored-facts-light")
        compose.onNodeWithText("REMINDERS").assertDoesNotExist()
        Assert.assertFalse(api.requestUrls.any { it.contains("member_id=linked") })
        assertReadAudit()
    }
    @Test fun enlargedFactsRemainReadableAndFailureDoesNotBecomeZero() {
        api.on("$base/supplements", "{}", statusCode = 503)
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = ThemeMode.DARK, fontScale = 2f) { PeopleScreen(vm, testSession(), {}, {}, {}) }
        compose.awaitText("142/88 mmHg")
        compose.awaitText("Unavailable")
        // Each non-self card legitimately has this label; scope the assertion to Robert's card.
        val failedDoseCard = hasText("Robert Ellison") and hasText("DOSES DUE") and hasText("Unavailable")
        compose.waitUntil { compose.onAllNodes(failedDoseCard).fetchSemanticsNodes().size == 1 }
        compose.onNode(failedDoseCard).performScrollTo().assertIsDisplayed()
        compose.onNode(
            hasText("Unavailable") and hasParent(hasAnyChild(hasText("DOSES DUE"))) and
                hasAnyAncestor(hasClickAction() and hasAnyDescendant(hasText("Robert Ellison"))),
            useUnmergedTree = true,
        ).assertIsDisplayed()
        compose.waitUntil { compose.onAllNodesWithText("Loading…", substring = false).fetchSemanticsNodes().isEmpty() }
        awaitPeopleReads(visibleCards = 2)
        compose.capture("people-tailored-facts-dark-large-error")
        Assert.assertFalse(api.requests.any { it.startsWith("POST ") })
        assertReadAudit()
    }
    @Test fun dueCountsUseServerTargetsAndExcludePrivateCompletedOtherPeopleAndDisabledKinds() {
        fun row(id: String) = SupplementOut(id = id, member_id = "mem-2", name = "Fixture medicine", kind = "medication", target_per_day = 3, doses_today = 1)
        val rows = listOf(row("valid"), row("private").copy(exclude_from_processing = true), row("done").copy(course_complete = true),
            row("other").copy(member_id = "other"), row("prn").copy(target_per_day = null), row("over").copy(doses_today = 8),
            row("supp").copy(kind = "supplement"))
        Assert.assertEquals(2, peopleDosesDue(rows, "mem-2", true, false))
        Assert.assertEquals(4, peopleDosesDue(rows, "mem-2", true, true))
        Assert.assertEquals(0, peopleDosesDue(rows, "mem-2", false, false))
    }
}
