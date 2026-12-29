package com.dossiermd.ui

import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextReplacement
import com.dossiermd.data.StockEventOut
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.SupplyOut
import com.google.gson.Gson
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

/**
 * The regimen card's supply block (ui/SupplyPanel.kt) — TWIN: web `SupplyPanel.test.tsx` ↔ iOS
 * `SupplyPanelTests.swift`. The line and caption for every role; Refilled / Count… for writers in
 * one keyed dialog whose lost answer is retried under the same Idempotency-Key and reopens frozen;
 * offline nothing is sent or queued; the history in each row's own unit with ✕ only on
 * removable rows for writers; a 404 on removal is done; and the Today "Running low" rows.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class SupplyPanelTest {
    @get:Rule val compose = createComposeRule()
    private val api = FakeApi().strict()
    private val base = "families/$FAMILY_ID"
    private val stock = "$base/supplements/s1/stock"
    private val gson = Gson()

    private val supply = SupplyOut(
        unit = "tablet", per_dose = 1.0, pack_size = 30.0, warn_days = 7, warn_left = 5.0, on_hand = 23.0, status = "ok",
        as_needed = false, runs_out_on = "2026-11-27", enough_until = "2026-11-26", days_left = 12,
        beyond_horizon = false, counted_at = "2026-11-01T09:00:00Z", last_refill_at = null, as_of = "2026-11-15",
    )
    private val item = SupplementOut(id = "s1", member_id = "mem-1", kind = "medication", name = "Metformin", supply = supply)

    @Before fun setup() {
        OfflineState.markOnline()
        DateFormatPrefs.apply(AccountFormatPreferences(country = "GB", timezone = "UTC"))
    }
    @After fun teardown() { api.stop(); OfflineState.markOnline(); DateFormatPrefs.clear() }

    private var changed = 0
    private fun render(editable: Boolean, supplement: SupplementOut = item) {
        val repo = api.repository()
        compose.renderScreen { SupplyPanel(repo, FAMILY_ID, supplement, editable) { changed++ } }
    }
    private fun field(label: String) = compose.onNode(hasSetTextAction() and hasText(label))

    @Test fun everyRoleReadsTheLineAndCaptionButOnlyAWriterGetsTheActions() {
        render(editable = false)
        compose.awaitText("23 tablets left · enough until ${fmtShortDay("2026-11-26")}")
        compose.awaitText("Counted ${fmtShortDay("2026-11-01T09:00:00Z")}")
        compose.onNodeWithText(SUPPLY_COPY.action_refill).assertDoesNotExist()
        compose.onNodeWithText(SUPPLY_COPY.action_count).assertDoesNotExist()
        compose.onNodeWithText(SUPPLY_COPY.action_history).assertExists()
        assertTrue("reading the card reads nothing: ${api.requests}", api.requests.isEmpty())
    }

    @Test fun anItemThatDoesNotTrackSupplyShowsNoBlock() {
        render(editable = true, supplement = item.copy(supply = null))
        compose.waitForIdle()
        compose.onNodeWithText(SUPPLY_COPY.action_refill).assertDoesNotExist()
        compose.onNodeWithText(SUPPLY_COPY.action_history).assertDoesNotExist()
    }

    @Test fun anOutSupplyIsNeverDated() {
        render(editable = false, supplement = item.copy(supply = supply.copy(status = "out", on_hand = 0.0, days_left = 0)))
        compose.awaitText("Out of supply · refill or update the count")
    }

    @Test fun aRefillOpensOnTheRefillSizeAndACountOpensEmpty() {
        render(editable = true)
        compose.onNodeWithText(SUPPLY_COPY.action_refill).performClick()
        compose.awaitText(SUPPLY_COPY.refill_title)
        compose.awaitText("Metformin · tablets")
        field(SUPPLY_COPY.refill_field).assert(hasText("30"))
        compose.onNodeWithText("Cancel").performClick()
        compose.onNodeWithText(SUPPLY_COPY.action_count).performClick()
        compose.awaitText(SUPPLY_COPY.count_title)
        field(SUPPLY_COPY.count_field).assert(
            androidx.compose.ui.test.SemanticsMatcher.expectValue(
                androidx.compose.ui.semantics.SemanticsProperties.EditableText, androidx.compose.ui.text.AnnotatedString(""),
            ),
        )
        compose.onNodeWithText(SUPPLY_COPY.count_button).assertIsNotEnabled()
        // A count may be 0; a refill must add something.
        field(SUPPLY_COPY.count_field).performTextReplacement("0")
        compose.onNodeWithText(SUPPLY_COPY.count_button).assert(androidx.compose.ui.test.isEnabled())
        assertTrue(api.requests.isEmpty())
    }

    @Test fun aLostRefillAnswerReopensFrozenAndIsRetriedUnderTheSameKey() {
        val answered = item.copy(supply = supply.copy(on_hand = 53.0, last_refill_at = "2026-11-16T08:00:00Z"))
        api.loseResponses(stock, "POST", times = 1).onMethod(stock, "POST", gson.toJson(answered))
        render(editable = true)
        compose.onNodeWithText(SUPPLY_COPY.action_refill).performClick()
        compose.awaitText(SUPPLY_COPY.refill_button)
        compose.onNodeWithText(SUPPLY_COPY.refill_button).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Cancel").performClick()
        compose.onNodeWithText("Leave form").performClick()
        // Reopened from the OTHER button, the unresolved attempt shows as it was sent.
        compose.onNodeWithText(SUPPLY_COPY.action_count).performClick()
        compose.awaitText(SUPPLY_COPY.refill_title)
        // Locked while the outcome is unknown: the amount is the frozen one and cannot be edited.
        compose.onNode(hasText(SUPPLY_COPY.refill_field) and (hasSetTextAction() or androidx.compose.ui.test.isNotEnabled()))
            .assertIsNotEnabled().assert(hasText("30"))
        compose.onNodeWithText("Retry").performClick()
        compose.awaitText("53 tablets left · enough until ${fmtShortDay("2026-11-26")}")
        compose.onNodeWithText(SUPPLY_COPY.refill_title).assertDoesNotExist()
        val keys = api.requestIdempotencyKeys.filter { it.first == stock }.map { it.second }
        assertEquals("one attempt, one key: $keys", 2, keys.size)
        assertEquals(keys[0], keys[1])
        val bodies = api.requestBodies.filter { it.first == "POST" && it.second == stock }.map { it.third }
        assertEquals(List(2) { """{"kind":"refill","quantity":30.0,"expected_unit":"tablet"}""" }, bodies)
        assertEquals(1, changed)
    }

    // The attempt is held by the HOST's form memory (RegimenContent passes
    // its own), so a person who leaves the item — another item in two-pane, Back on a phone, both of
    // which dispose this panel — and comes back finds the unresolved refill frozen, with Retry under
    // the same key.
    @Test fun anUnresolvedAttemptSurvivesThePanelLeavingAndReopensFrozenUnderItsKey() {
        val answered = item.copy(supply = supply.copy(on_hand = 53.0, last_refill_at = "2026-11-16T08:00:00Z"))
        api.loseResponses(stock, "POST", times = 1).onMethod(stock, "POST", gson.toJson(answered))
        val repo = api.repository()
        val shown = androidx.compose.runtime.mutableStateOf(true)
        compose.renderScreen {
            val memory = rememberCreateFormMemory(repo, FAMILY_ID, "supply-panel-test")
            if (shown.value) SupplyPanel(repo, FAMILY_ID, item, editable = true, memory = memory) { changed++ }
        }
        compose.onNodeWithText(SUPPLY_COPY.action_refill).performClick()
        compose.awaitText(SUPPLY_COPY.refill_button)
        compose.onNodeWithText(SUPPLY_COPY.refill_button).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Cancel").performClick()
        compose.onNodeWithText("Leave form").performClick()
        // The person leaves the item: the panel is disposed. Then comes back.
        compose.runOnIdle { shown.value = false }
        compose.onNodeWithText(SUPPLY_COPY.action_count).assertDoesNotExist()
        compose.runOnIdle { shown.value = true }
        compose.onNodeWithText(SUPPLY_COPY.action_count).performClick()
        compose.awaitText(SUPPLY_COPY.refill_title)
        compose.onNode(hasText(SUPPLY_COPY.refill_field) and (hasSetTextAction() or androidx.compose.ui.test.isNotEnabled()))
            .assertIsNotEnabled().assert(hasText("30"))
        compose.onNodeWithText("Retry").performClick()
        compose.awaitText("53 tablets left · enough until ${fmtShortDay("2026-11-26")}")
        val keys = api.requestIdempotencyKeys.filter { it.first == stock }.map { it.second }
        assertEquals("one attempt, one key: $keys", 2, keys.size)
        assertEquals(keys[0], keys[1])
        assertEquals(1, changed)
    }

    // A refill refused because tracking was switched off elsewhere leads with the
    // server's own sentence (web `supplyRefusalMessage`), ahead of the spent-key recovery copy.
    @Test fun aRefillRefusedBecauseTrackingWasSwitchedOffSaysSoInTheServersWords() {
        val message = "Supply tracking is off for this item."
        api.onMethod(stock, "POST", """{"detail":{"code":"supply_not_tracked","message":"$message"}}""", statusCode = 409)
        render(editable = true)
        compose.onNodeWithText(SUPPLY_COPY.action_refill).performClick()
        compose.awaitText(SUPPLY_COPY.refill_button)
        compose.onNodeWithText(SUPPLY_COPY.refill_button).performClick()
        compose.awaitText("$message $KEYED_WRITE_SPENT")
        assertEquals(0, changed)
    }

    // 30 typed as tablets must not be recorded as 30 ml. TWIN: web SupplyPanel.test.tsx / iOS SupplyPanelTests.
    @Test fun aUnitChangedElsewhereIsRefusedAndTheCheckedAmountGoesUnderTheSameKey() {
        val message = "This item is now counted in another unit. Check the amount, then save again."
        api.onMethod(stock, "POST", """{"detail":{"code":"supply_unit_changed","message":"$message","unit":"ml"}}""", statusCode = 409)
        render(editable = true)
        compose.onNodeWithText(SUPPLY_COPY.action_refill).performClick()
        compose.awaitText(stockDialogDescription(item.name, "tablet"))
        compose.onNodeWithText(SUPPLY_COPY.refill_button).performClick()
        compose.awaitText(message)
        compose.awaitText(stockDialogDescription(item.name, "ml"))
        compose.onNodeWithText("Retry").assertDoesNotExist()
        api.onMethod(stock, "POST", gson.toJson(item.copy(supply = supply.copy(unit = "ml"))), statusCode = 200)
        field(SUPPLY_COPY.refill_field).performTextReplacement("200")
        compose.onNodeWithText(SUPPLY_COPY.refill_button).performClick()
        compose.waitUntil(10_000) { changed == 1 }
        assertEquals(listOf("""{"kind":"refill","quantity":30.0,"expected_unit":"tablet"}""", """{"kind":"refill","quantity":200.0,"expected_unit":"ml"}"""),
            api.requestBodies.filter { it.first == "POST" && it.second == stock }.map { it.third })
        val keys = api.requestIdempotencyKeys.filter { it.first == stock }.map { it.second }
        assertEquals(keys[0], keys[1])
    }

    @Test fun offlineAStockWriteIsRefusedBeforeItIsSentAndNeverQueued() {
        render(editable = true)
        // Opened online, then the connection drops with the dialog open: the online-only refusal is
        // the backstop (offline, the actions themselves are not offered at all — next test).
        compose.onNodeWithText(SUPPLY_COPY.action_refill).performClick()
        compose.awaitText(SUPPLY_COPY.refill_button)
        compose.runOnIdle { OfflineState.markOffline(null) }
        compose.onNodeWithText(SUPPLY_COPY.refill_button).performClick()
        compose.awaitText(OFFLINE_WRITE_MESSAGE)
        assertTrue("nothing reached the server: ${api.requests}", api.requests.none { it.contains("/stock") && !it.startsWith("GET ") })
    }

    // Offline mobile states show the supply line with NO actions — no Refilled / Count…
    // and no ✕ — while the line and the history already read stay. Back online, the actions return.
    @Test fun offlineTheLineAndHistoryStayButTheActionsGo() {
        api.on(stock, gson.toJson(history))
        render(editable = true)
        compose.onNodeWithText(SUPPLY_COPY.action_history).performClick()
        val remove = removeStockEventLabel("refill", 30.0, "ml", fmtShortDay("2026-11-03T10:00:00Z"))
        compose.waitUntil(5_000) { compose.onAllNodes(hasContentDescription(remove)).fetchSemanticsNodes().isNotEmpty() }
        compose.runOnIdle { OfflineState.markOffline(null) }
        compose.awaitText("23 tablets left · enough until ${fmtShortDay("2026-11-26")}")
        compose.onNodeWithText(SUPPLY_COPY.action_refill).assertDoesNotExist()
        compose.onNodeWithText(SUPPLY_COPY.action_count).assertDoesNotExist()
        compose.onNodeWithContentDescription(remove).assertDoesNotExist()
        compose.onNodeWithText("Refilled +30 ml").assertExists()
        compose.runOnIdle { OfflineState.markOnline() }
        // (Exact text: awaitText matches substrings, and "Refilled +30 ml" is on screen throughout.)
        compose.onNodeWithText(SUPPLY_COPY.action_refill).assertExists()
        compose.onNodeWithText(SUPPLY_COPY.action_count).assertExists()
        compose.onNodeWithContentDescription(remove).assertExists()
        assertTrue("reading writes nothing: ${api.requests}", api.requests.none { !it.startsWith("GET ") })
        assertTrue(supplyWritesOffered(editable = true, offline = false))
        assertTrue(!supplyWritesOffered(editable = true, offline = true))
        assertTrue(!supplyWritesOffered(editable = false, offline = false))
    }

    private val history = listOf(
        // Recorded before a unit change: worded in its own unit, never the item's current one.
        StockEventOut(id = "e2", kind = "refill", quantity = 30.0, unit = "ml", recorded_at = "2026-11-03T10:00:00Z", removable = true),
        StockEventOut(id = "e1", kind = "count", quantity = 12.0, unit = "tablet", recorded_at = "2026-11-01T09:00:00Z", removable = false),
    )

    @Test fun historyRowsReadTheirOwnUnitAndOnlyRemovableRowsOfferRemove() {
        api.on(stock, gson.toJson(history))
        render(editable = true)
        compose.onNodeWithText(SUPPLY_COPY.action_history).performClick()
        compose.awaitText("Refilled +30 ml")
        compose.awaitText("Counted 12 tablets")
        compose.awaitText(SUPPLY_COPY.history_note)
        compose.onNodeWithContentDescription(removeStockEventLabel("refill", 30.0, "ml", fmtShortDay("2026-11-03T10:00:00Z"))).assertExists()
        compose.onNodeWithContentDescription(removeStockEventLabel("count", 12.0, "tablet", fmtShortDay("2026-11-01T09:00:00Z"))).assertDoesNotExist()
    }

    @Test fun aViewerReadsTheHistoryWithNoRemove() {
        api.on(stock, gson.toJson(history))
        render(editable = false)
        compose.onNodeWithText(SUPPLY_COPY.action_history).performClick()
        compose.awaitText("Refilled +30 ml")
        compose.onNode(hasContentDescription("Remove refill", substring = true)).assertDoesNotExist()
    }

    @Test fun anEmptyHistorySaysSo() {
        api.on(stock, "[]")
        render(editable = true)
        compose.onNodeWithText(SUPPLY_COPY.action_history).performClick()
        compose.awaitText(SUPPLY_COPY.history_empty)
    }

    @Test fun removingAnEntryAlreadyGoneIsDoneAndReadsAgain() {
        api.on(stock, gson.toJson(history))
            .onMethod("$stock/e2", "DELETE", """{"detail":"Not found"}""", statusCode = 404)
        render(editable = true)
        compose.onNodeWithText(SUPPLY_COPY.action_history).performClick()
        val label = removeStockEventLabel("refill", 30.0, "ml", fmtShortDay("2026-11-03T10:00:00Z"))
        compose.waitUntilShowing(20_000) { compose.onAllNodes(hasContentDescription(label)).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithContentDescription(label).performClick()
        compose.waitUntilShowing(20_000) { api.requests.count { it == "GET $stock" } >= 2 }
        compose.waitForIdle()
        compose.onNodeWithText("Could not update.").assertDoesNotExist()
        assertEquals(1, changed)
    }

    @Test fun runningLowRowsOpenTheirItemOutFirst() {
        val low = SupplementOut(id = "a", member_id = "mem-1", name = "Lisinopril",
            supply = supply.copy(status = "low", on_hand = 2.0, days_left = 2))
        val out = SupplementOut(id = "b", member_id = "mem-1", name = "Metformin",
            supply = supply.copy(status = "out", on_hand = 0.0, days_left = 0))
        val fine = SupplementOut(id = "c", member_id = "mem-1", name = "Vitamin D", supply = supply)
        val rows = runningLowRows(listOf(low, fine, out))
        assertEquals(listOf("Metformin · Out of supply · refill or update the count", "Lisinopril · Running low · about 2 days left"),
            rows.map { it.second })
        var opened: SupplementOut? = null
        compose.renderScreen { RunningLowList(rows) { opened = it } }
        compose.awaitText(SUPPLY_COPY.running_low_heading)
        compose.onNodeWithText("Lisinopril · Running low · about 2 days left").performClick()
        compose.runOnIdle { assertEquals("a", opened?.id) }
    }
}
