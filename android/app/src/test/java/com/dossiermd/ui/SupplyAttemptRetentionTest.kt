package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isNotEnabled
import androidx.compose.ui.test.isPopup
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import java.time.LocalDate
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * A refill whose answer was lost stays held, frozen under its Idempotency-Key, when
 * the person switches scope or leaves the regimen screen and comes back (the bell and Today's
 * "Running low" rows open the item in a separate screen). Held per screen scope, it was erased by
 * either move, and tapping Refilled again sent a FRESH key: the server stored the refill twice and
 * on hand read high, so the refill alert came late. TWIN: iOS keeps the attempt in the
 * session-wide `CreateSubmitStore` (SupplyPanelTests.swift).
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class SupplyAttemptRetentionTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val stock = "$base/supplements/s1/stock"
    private val day = LocalDate.of(2026, 9, 7)
    private val supply = """{"unit":"tablet","per_dose":1,"pack_size":30,"warn_days":7,"warn_left":5,"on_hand":23,"status":"ok","as_needed":false,"runs_out_on":"2026-09-30","enough_until":"2026-09-29","days_left":23,"beyond_horizon":false,"counted_at":"2026-09-01T09:00:00Z","last_refill_at":null,"as_of":"2026-09-07"}"""
    private fun item(supplyJson: String = supply) =
        """{"id":"s1","member_id":"mem-1","kind":"medication","active":true,"name":"Metformin","frequency":"daily","target_per_day":1,"started_on":"2026-09-01","supply":$supplyJson}"""

    @Before
    fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        OfflineState.markOnline()
        api = FakeApi()
            .on(
                "$base/members",
                """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true},
                    {"id":"mem-2","display_name":"Robert Ellison"}]""",
            )
            .onQuery("$base/supplements", mapOf("kind" to "medication"), "[${item()}]")
            .on("$base/supplement-intakes", "[]")
            .on("$base/members/mem-1/trigger-analysis", """{"status":"locked","findings":[]}""")
            .loseResponses(stock, "POST", times = 1)
            .onMethod(stock, "POST", item(supply.replace("\"on_hand\":23", "\"on_hand\":53")))
    }

    @After
    fun teardown() {
        api.stop()
        ActivePerson.memberId = null
        OfflineState.markOnline()
    }

    @androidx.compose.runtime.Composable
    private fun Screen(vm: MainViewModel) = SupplementsScreen(
        vm,
        testSession(),
        kind = "medication",
        preselectMemberId = "mem-1",
        day = day,
        captureInstant = { "2026-09-07T12:00:00Z" },
    )

    /** The item's detail, where its supply panel is. */
    private fun openItem() {
        compose.awaitText("All regimens")
        compose.onNodeWithText("All regimens").performClick()
        compose.awaitText("Metformin")
        compose.onNodeWithText("Metformin", substring = false).performScrollTo().performClick()
        compose.awaitText(SUPPLY_COPY.action_refill)
    }

    /** A refill sent and its answer lost: the attempt is unresolved. */
    private fun loseARefill() {
        compose.onNodeWithText(SUPPLY_COPY.action_refill).performScrollTo().performClick()
        compose.awaitText(SUPPLY_COPY.refill_button)
        compose.onNodeWithText(SUPPLY_COPY.refill_button).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Cancel").performClick()
    }

    private fun switchTo(from: String, to: String) {
        compose.onNodeWithContentDescription("Showing $from. Switch person").performClick()
        compose.onNode(hasText(to, substring = false) and hasAnyAncestor(isPopup())).performClick()
        compose.waitUntil(5_000) {
            compose.onAllNodesWithContentDescription("Showing $to. Switch person").fetchSemanticsNodes().isNotEmpty()
        }
    }

    /** Reopened (from the OTHER button), the attempt shows frozen; Retry resends its key. */
    private fun reopenAndRetry() {
        compose.onNodeWithText(SUPPLY_COPY.action_count).performScrollTo().performClick()
        compose.awaitText(SUPPLY_COPY.refill_title)
        compose.onNode(hasText(SUPPLY_COPY.refill_field) and (hasSetTextAction() or isNotEnabled()))
            .assertIsNotEnabled().assert(hasText("30"))
        compose.onNodeWithText("Retry").performClick()
        compose.waitUntil(10_000) { api.requestIdempotencyKeys.count { it.first == stock } == 2 }
        compose.awaitText("53 tablets left")
        val keys = api.requestIdempotencyKeys.filter { it.first == stock }.map { it.second }
        assertEquals("one attempt, one key: $keys", 2, keys.size)
        assertEquals("Retry reused the lost refill's key", keys[0], keys[1])
        val bodies = api.requestBodies.filter { it.first == "POST" && it.second == stock }.map { it.third }
        assertEquals(List(2) { """{"kind":"refill","quantity":30.0}""" }, bodies)
    }

    @Test fun aLostRefillSurvivesASwitchOfPersonAndBack() {
        // Signed in before the screen is shown, as the app only ever shows it.
        val vm = compose.loggedInTestViewModel(api.repository(), testSession())
        compose.renderScreen { Screen(vm) }
        openItem()
        loseARefill()
        // Back to the list, where the person chip is, and away to Robert.
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("All regimens")
        switchTo("Maya Ellison", "Robert Ellison")
        switchTo("Robert Ellison", "Maya Ellison")
        openItem()
        reopenAndRetry()
    }

    @Test fun aLostRefillSurvivesLeavingTheScreenAndComingBack() {
        // Signed in before the screen is shown, as the app only ever shows it.
        val vm = compose.loggedInTestViewModel(api.repository(), testSession())
        var shown by mutableStateOf(true)
        compose.renderScreen { if (shown) Screen(vm) }
        openItem()
        loseARefill()
        // Back out of the screen (or open the item from the bell: another screen entirely)…
        compose.runOnIdle { shown = false }
        compose.waitForIdle()
        compose.onNodeWithText(SUPPLY_COPY.action_count).assertDoesNotExist()
        // …and in again.
        compose.runOnIdle { shown = true }
        openItem()
        reopenAndRetry()
    }
}
