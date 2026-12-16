package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.design.UNDO_WINDOW_MS
import java.time.LocalDate
import com.dossiermd.data.SupplementOut
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class QuickDoseVisibleOnChecklistTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val day = LocalDate.of(2026, 9, 7)
    private val med = """{"id":"metformin","member_id":"mem-1","kind":"medication","active":true,"name":"Metformin","dose":500,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-08-01"}"""
    private val supp = """{"id":"vitd","member_id":"mem-1","kind":"supplement","active":true,"name":"Vitamin D","dose":1000,"dose_unit":"IU","frequency":"daily","target_per_day":1,"started_on":"2026-08-01"}"""

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = "dose"
        OfflineState.markOnline()
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
            .on("$base/supplements", "[$med,$supp]")
            .onQuery("$base/supplements", mapOf("kind" to "medication"), "[$med]")
            .onQuery("$base/supplements", mapOf("kind" to "supplement"), "[$supp]")
            .on("$base/supplement-intakes", "[]")
            .on("$base/members/mem-1/trigger-analysis", """{"status":"locked","findings":[]}""")
            .onMethod("$base/supplements/vitd/log", "POST", intake("vitd"))
            .onMethod("$base/supplements/metformin/log", "POST", intake("metformin"))
    }

    @After fun teardown() {
        compose.mainClock.autoAdvance = true
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
        OfflineState.markOnline()
    }

    private fun intake(id: String) = """{"id":"srv-$id","supplement_id":"$id","member_id":"mem-1","taken_on":"2026-09-07","taken_at":"2026-09-07T08:00:00Z"}"""

    private fun logViaSheet(name: String, id: String, onOpenItem: (SupplementOut) -> Unit = {}) {
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            SupplementsScreen(vm, testSession(), kind = "medication", preselectMemberId = "mem-1", day = day,
                captureInstant = { "2026-09-07T12:00:00Z" }, onOpenItem = onOpenItem)
        }
        compose.waitUntil(20_000) { compose.onAllNodesWithText(name).fetchSemanticsNodes().isNotEmpty() }
        compose.onAllNodesWithText(name).onFirst().performScrollTo().performClick()
        compose.waitForIdle()
        api.on("$base/supplement-intakes", "[${intake(id)}]")
        compose.onNodeWithText("Log dose").performScrollTo().performClick()
        compose.mainClock.advanceTimeBy(UNDO_WINDOW_MS + 1_000)
        compose.waitUntil(20_000) { api.requests.count { it == "POST $base/supplements/$id/log" } == 1 }
    }

    private fun heading() = compose.onAllNodesWithText("Supplements logged today", ignoreCase = true)

    /**
     * The reported bug: "＋ → Dose" lands on the medication screen ("Doses today") and its sheet logs
     * either kind, but the screen reads medications only. A supplement logged there said "1 of 1
     * today" in the sheet and was nowhere on the screen behind it.
     */
    @Test fun aSupplementLoggedFromTheSheetShowsOnDosesToday() {
        logViaSheet("Vitamin D", "vitd")
        compose.waitUntil(20_000) { heading().fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithContentDescription("Vitamin D 1000 IU", substring = true, useUnmergedTree = true).assertExists()
        // It is not a medication dose: the screen's own count must not move.
        compose.onNodeWithText("0 of 1 taken", substring = true).assertExists()
    }

    @Test fun aLoggedSupplementRowOpensItsOwnRegimen() {
        var opened: String? = null
        logViaSheet("Vitamin D", "vitd", onOpenItem = { opened = it.id })
        compose.waitUntil(20_000) { heading().fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithContentDescription("Open Vitamin D", substring = true, useUnmergedTree = true).performClick()
        compose.waitForIdle()
        assertEquals("vitd", opened)
    }

    @Test fun aMedicationDoseStaysInTheChecklistAndAnUntakenSupplementIsNotListed() {
        logViaSheet("Metformin", "metformin")
        compose.waitUntil(20_000) { compose.onAllNodesWithText("1 of 1 taken", substring = true).fetchSemanticsNodes().isNotEmpty() }
        assertTrue(heading().fetchSemanticsNodes().isEmpty())
    }

    /** Hidden supplements are not read at all, so hiding the page keeps its doses off this screen. */
    @Test fun aHiddenSupplementsPageIsNeitherReadNorShown() {
        PendingAdd.target = null
        api.on("$base/supplement-intakes", "[${intake("vitd")}]")
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            SupplementsScreen(vm, testSession(featureFlags = TEST_FEATURE_FLAGS + ("supplements" to false)),
                kind = "medication", preselectMemberId = "mem-1", day = day, captureInstant = { "2026-09-07T12:00:00Z" })
        }
        compose.awaitText("Metformin 500 mg")
        assertTrue(api.requestUrls.none { it.contains("kind=supplement") })
        assertTrue(heading().fetchSemanticsNodes().isEmpty())
    }
}
