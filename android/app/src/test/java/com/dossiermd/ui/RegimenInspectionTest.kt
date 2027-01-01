package com.dossiermd.ui

import androidx.compose.runtime.*
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.cancel
import androidx.compose.ui.MotionDurationScale
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.Assert.assertTrue
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

/** Actual history entry point and canonical sheet. Goldens: exactly one capture per method. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class RegimenInspectionTest {
    @get:Rule val compose = createComposeRule(effectContext = object : MotionDurationScale { override val scaleFactor = 0f })
    private lateinit var api: FakeApi
    private var scopeRole by mutableStateOf("owner")
    private val format = AccountFormatPreferences(country = "GB", timezone = "Europe/London", date_style = "ymd", time_style = "h24")
    private var model: MainViewModel? = null
    private val base = "families/$FAMILY_ID"
    private val day = LocalDate.of(2026, 9, 7)
    private val history = """[{"id":"intake-0802","supplement_id":"regimen","member_id":"mem-1","taken_on":"2026-09-06","taken_at":"2026-09-06T07:02:00Z","dose":"2.5 mg","source":"manual"},{"id":"intake-date-only","supplement_id":"regimen","member_id":"mem-1","taken_on":"2026-09-06","taken_at":null,"source":"manual"}]"""
    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        scopeRole = "owner"
        DateFormatPrefs.apply(format)
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Sam Rivera","is_self":true}]""")
            .on("$base/supplements", """[{"id":"regimen","member_id":"mem-1","kind":"medication","active":true,"name":"Example medicine","frequency":"daily","target_per_day":1,"started_on":"2026-09-01"}]""")
            .on("$base/supplement-intakes", history)
            .onMethod("$base/supplement-intakes/intake-0802", "DELETE", "{}")
    }
    @After fun cleanup() {
        try {
            compose.runOnIdle { model?.viewModelScope?.cancel(); model?.repo?.tokens?.onSessionEnding = null }
            model?.let { compose.clearSessionStore(it.repo.tokens) }
        } finally {
            ActivePerson.memberId = null; DateFormatPrefs.clear(); api.stop()
        }
    }
    private fun open(large: Boolean = false, editable: Boolean = true) {
        scopeRole = if (editable) "owner" else "viewer"
        val vm = compose.loggedInTestViewModel(api.repository(), testSession(role = scopeRole, format = format)).also { model = it }
        compose.renderScreen(theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f, highContrast = large) {
            SupplementsScreen(vm, testSession(role = scopeRole, format = format), "medication", "mem-1", day)
        }
        compose.awaitText("All regimens"); compose.onNodeWithText("All regimens").performClick()
        compose.awaitText("Example medicine"); compose.onNodeWithText("Example medicine", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("History", substring = false).performScrollTo().performClick()
        compose.awaitText("Choose date")
        inspectDay("2026-09-06", taken = 2)
        compose.awaitText("Time not recorded")
    }
    private fun inspectDay(date: String, taken: Int = 1) {
        val cell = hasContentDescription("${fmtDate(date)} — $taken taken · 1 expected", substring = true)
        compose.waitUntil(5_000) { compose.onAllNodes(cell).fetchSemanticsNodes().isNotEmpty() }
        // performScrollTo only uses the nearest scroll parent. Expose the whole horizontal
        // row in the dialog's vertical body before scrolling sideways to the selected day.
        compose.onNode(SemanticsMatcher.keyIsDefined(androidx.compose.ui.semantics.SemanticsProperties.HorizontalScrollAxisRange)
            and hasAnyDescendant(cell)).performScrollTo()
        compose.onNode(cell).performScrollTo().assertIsDisplayed().performClick()
    }
    private fun noWrites() = assertTrue(api.requests.none { it.startsWith("POST ") || it.startsWith("PATCH ") || it.startsWith("DELETE ") })
    // TWIN: web SupplementsPage.test.tsx / iOS DateGridTests — neutral includes today in progress.
    @Test fun neutralTodayExplainsOneOfTwoScheduledDoses() {
        val supplement = com.dossiermd.data.SupplementOut(id = "regimen", member_id = "mem-1",
            name = "Example medicine", frequency = "twice_daily", target_per_day = 2, started_on = "2026-09-01")
        val intakes = listOf(com.dossiermd.data.SupplementIntakeOut(id = "partial-today",
            supplement_id = supplement.id, member_id = supplement.member_id, taken_on = day.toString()))
        Assert.assertEquals(0, intakeLevelOf(supplement, intakes, day.toString())(day.toString()))
        compose.renderScreen(fontScale = 2f, highContrast = true) {
            IntakeHeatmap(supplement, intakes, day.minusDays(6), day, onDayTap = {}, personName = "Pat")
        }
        compose.onNodeWithContentDescription("${fmtDate(day.toString())} — 1 taken · 2 expected · Pat · Example medicine", substring = true)
            .assertExists()
        compose.onNodeWithText("Full · Incomplete · Not yet complete today / not scheduled / earlier schedule / outside active period · Unknown")
            .assertIsDisplayed()
        noWrites()
    }
    @Test fun readOnlyHeatmapKeysAndFocusReturn() {
        val repo = api.repository()
        compose.renderScreen(theme = ThemeMode.DARK, fontScale = 2f, highContrast = true) {
            SupplementHistoryDialog(repo, FAMILY_ID, false,
                com.dossiermd.data.SupplementOut(id = "regimen", member_id = "mem-1",
                    name = "Example medicine", frequency = "daily", started_on = "2026-09-01"),
                "Sam Rivera", day, onAuthorizationError = { false }, onDismiss = {}, onChanged = {})
        }
        compose.waitUntil(5000) {
            compose.onAllNodesWithContentDescription("${fmtDate("2026-09-06")} — 2 taken · 1 expected", substring = true)
                .fetchSemanticsNodes().isNotEmpty()
        }
        // Scroll the history body before the nested horizontal grid; performScrollTo only
        // addresses the nearest scroll ancestor. The sheet's Go back is a pinned footer.
        compose.onNode(SemanticsMatcher.keyIsDefined(androidx.compose.ui.semantics.SemanticsProperties.CollectionInfo))
            .performScrollTo()
        compose.onNodeWithTag("date-2026-09-06").performScrollTo().assertIsDisplayed().performClick()
        compose.awaitText("Time not recorded")
        compose.onNodeWithText("Go back", substring = false).assertIsDisplayed().performClick()
        compose.onNodeWithTag("date-2026-09-06").assertIsFocused()
            .performKeyInput { pressKey(androidx.compose.ui.input.key.Key.DirectionUp) }
        compose.onNodeWithTag("date-2026-09-05").assertIsFocused()
            .performKeyInput { pressKey(androidx.compose.ui.input.key.Key.DirectionLeft) }
        compose.onNodeWithTag("date-2026-08-29").assertIsFocused()
            .performKeyInput { pressKey(androidx.compose.ui.input.key.Key.Enter) }
        compose.onNodeWithText("0 taken · outside active period").assertExists()
        compose.onAllNodesWithText("Remove this entry").assertCountEquals(0)
        noWrites()
    }
    @Test fun futureCustomRangeHasNoHistoryPickerDates() {
        val bounds = rangeBounds(TimeRangeSel("custom", start = "2026-12-01", end = "2026-12-31"), day)
        Assert.assertNull(regimenHistoryDates(requireNotNull(bounds.first).toString(), day.toString()))
    }
    @Test fun allForFutureStartHasNoHistoryPickerDates() {
        val bounds = rangeBounds(TimeRangeSel("all"), day)
        Assert.assertNull(regimenHistoryDates(bounds.first?.toString() ?: "2026-12-01", day.toString()))
    }
    @Test fun historyPickerIncludesTodayWithoutReversingBounds() {
        Assert.assertEquals("2026-09-07".."2026-09-07", regimenHistoryDates("2026-09-07", "2026-09-07"))
        Assert.assertEquals("2024-01-01".."2026-09-07", regimenHistoryDates("2024-01-01", "2026-09-07"))
    }
    @Test fun allForFutureStartShowsAnEmptyWindowInsteadOfAPicker() {
        val repo = api.repository()
        compose.renderScreen {
            SupplementHistoryDialog(repo, FAMILY_ID, true,
                com.dossiermd.data.SupplementOut(id = "regimen", member_id = "mem-1", name = "Future medicine", started_on = "2026-12-01"),
                "Sam Rivera", day, onAuthorizationError = { false }, onDismiss = {}, onChanged = {})
        }
        compose.onNodeWithText("All", substring = false).performScrollTo().performClick()
        compose.awaitText("No history dates in this range.")
        compose.onAllNodesWithContentDescription("Choose date picker").assertCountEquals(0)
        noWrites()
    }
    @Test fun allInspectsDosesOlderThan366DaysUsingExplicitBounds() {
        api.onQuery("$base/supplement-intakes", mapOf("start" to "2024-01-01", "end" to day.toString()),
            """[{"id":"old-dose","supplement_id":"regimen","member_id":"mem-1","taken_on":"2024-02-03","taken_at":null,"dose":"Historic amount","source":"manual"}]""")
        val repo = api.repository()
        compose.renderScreen {
            SupplementHistoryDialog(repo, FAMILY_ID, true,
                com.dossiermd.data.SupplementOut(id = "regimen", member_id = "mem-1", name = "Old medicine", started_on = "2024-01-01"),
                "Sam Rivera", day, onAuthorizationError = { false }, onDismiss = {}, onChanged = {})
        }
        compose.onNodeWithText("All", substring = false).performScrollTo().performClick()
        inspectDay("2024-02-03")
        compose.awaitText("Historic amount")
        compose.onNodeWithText("1 taken", substring = true).assertExists()
        noWrites()
    }
    @Test fun selectionAndDismissWriteNothing() {
        open(); compose.onNodeWithText("2.5 mg").assertExists(); noWrites()
        compose.onNodeWithText("Go back", substring = false).assertIsDisplayed().performClick(); noWrites()
    }
    @Test fun chooseDateAndDismissAreInspectionOnly() {
        open()
        compose.onNodeWithText("Go back", substring = false).assertIsDisplayed().performClick()
        compose.onNodeWithContentDescription("Choose date picker").performScrollTo().performClick()
        compose.onNodeWithText("OK", substring = false).performClick()
        compose.awaitText("Dose history")
        compose.onNodeWithText("Go back", substring = false).assertIsDisplayed().performClick(); noWrites()
    }
    @Test fun confirmedRemovalTargetsExactIdAndCancellationWritesNothing() {
        open()
        compose.onNodeWithContentDescription("Remove the 08:02 dose", substring = true).performScrollTo().performClick()
        compose.onNodeWithText("Remove this entry?", substring = false).assertExists()
        compose.onNode(hasText("Go back") and hasAnyAncestor(hasContentDescription("Remove this entry?.", substring = true))).performClick(); noWrites()
        compose.onNodeWithContentDescription("Remove the 08:02 dose", substring = true).performScrollTo().performClick()
        api.on("$base/supplement-intakes", """[{"id":"intake-date-only","supplement_id":"regimen","member_id":"mem-1","taken_on":"2026-09-06","taken_at":null}]""")
        compose.onNode(hasText("Remove this entry") and hasAnyAncestor(hasContentDescription("Remove this entry?.", substring = true))).performClick()
        compose.waitUntil(5000) { api.requests.count { it.startsWith("DELETE ") } == 1 }
        Assert.assertEquals(listOf("DELETE $base/supplement-intakes/intake-0802"), api.requests.filter { it.startsWith("DELETE ") })
        compose.awaitText("Time not recorded")
        assertTrue(api.requests.none { it.startsWith("POST ") || it.startsWith("PATCH ") })
    }
    @Test fun readOnlyStillInspects() { open(editable = false); compose.onAllNodesWithText("Remove this entry").assertCountEquals(0); noWrites() }
    // The "All regimens" row carries the item's supply line, as web's stack card does on every item:
    // the words say low/out (a tone glyph beside them); reading the list writes nothing.
    @Test fun theAllListRowCarriesTheSupplyLine() {
        api.on("$base/supplements", """[{"id":"regimen","member_id":"mem-1","kind":"medication","active":true,"name":"Example medicine","frequency":"daily","target_per_day":1,"started_on":"2026-09-01","supply":{"unit":"tablet","per_dose":1,"pack_size":30,"warn_days":7,"warn_left":5,"on_hand":2,"status":"low","as_needed":false,"days_left":2,"beyond_horizon":false,"as_of":"2026-09-07"}}]""")
        val vm = compose.loggedInTestViewModel(api.repository(), testSession(role = scopeRole, format = format)).also { model = it }
        compose.renderScreen { SupplementsScreen(vm, testSession(role = scopeRole, format = format), "medication", "mem-1", day) }
        compose.awaitText("All regimens"); compose.onNodeWithText("All regimens").performClick()
        val line = hasText("Running low · about 2 days left") and hasAnyAncestor(hasTestTag("regimen-item-regimen"))
        compose.waitUntil(5_000) { compose.onAllNodes(line, useUnmergedTree = true).fetchSemanticsNodes().isNotEmpty() }
        noWrites()
    }
    @Test fun failedReadHasRetryAndNoZeroTaken() {
        api.on("$base/supplement-intakes", "{}", 503)
        val vm = compose.loggedInTestViewModel(api.repository(), testSession(role = scopeRole, format = format)).also { model = it }
        compose.renderScreen { SupplementsScreen(vm, testSession(format = format), "medication", "mem-1", day) }
        compose.awaitText("All regimens"); compose.onNodeWithText("All regimens").performClick()
        compose.awaitText("Example medicine"); compose.onNodeWithText("Example medicine", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("History", substring = false).performScrollTo().performClick()
        compose.awaitText("Dose history is unavailable. Try again.")
        compose.onAllNodesWithText("0 taken", substring = true).assertCountEquals(0); noWrites()
        api.on("$base/supplement-intakes", history)
        compose.onNodeWithText("Try again", substring = false).performScrollTo().performClick()
        compose.waitUntil(5000) { compose.onAllNodesWithContentDescription("${fmtDate("2026-09-06")} — 2 taken · 1 expected", substring = true).fetchSemanticsNodes().isNotEmpty() }
        noWrites()
    }
    @Test fun lateRemovalCannotRestoreHistoryAfterRoleRetirement() {
        val entered = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        api.onMethodResponse("$base/supplement-intakes/intake-0802", "DELETE") {
            entered.countDown(); release.await(5, java.util.concurrent.TimeUnit.SECONDS)
            okhttp3.mockwebserver.MockResponse().setResponseCode(200).setBody("{}")
        }
        try {
            open()
            compose.onNodeWithContentDescription("Remove the 08:02 dose", substring = true).performScrollTo().performClick()
            compose.onNode(hasText("Remove this entry") and hasAnyAncestor(hasContentDescription("Remove this entry?.", substring = true))).performClick()
            assertTrue(entered.await(5, java.util.concurrent.TimeUnit.SECONDS))
            compose.runOnIdle { scopeRole = "viewer" }
            compose.onAllNodesWithTag("regimen-day-sheet").assertCountEquals(0)
            release.countDown(); compose.waitForIdle()
            compose.onAllNodesWithTag("regimen-day-sheet").assertCountEquals(0)
            Assert.assertEquals(1, api.requests.count { it == "DELETE $base/supplement-intakes/intake-0802" })
        } finally { release.countDown() }
    }
    @Test fun offlineVaultKeepsInspectionButOffersNoRemoval() {
        open()
        compose.runOnIdle { OfflineState.markOffline(null) }
        try {
            compose.onAllNodesWithText("Remove this entry").assertCountEquals(0)
            compose.onNodeWithText("Time not recorded").assertExists(); noWrites()
        } finally { compose.runOnIdle { OfflineState.markOnline() } }
    }
    @Test fun duplicateTimesIncludeAmountAndPositionInRemovalDescription() {
        Assert.assertEquals("Time not recorded", regimenInspectionTime(null))
        Assert.assertEquals("08:02", regimenInspectionTime("2026-09-06T07:02:00Z"))
        val description = regimenRemovalDescription("08:02", "Sam Rivera", "Example medicine", "2026-09-06", "2.5 mg", 1, 2, true)
        assertTrue(description.contains("2.5 mg · entry 1 of 2"))
        assertTrue(description.contains("Sam Rivera")); assertTrue(description.contains("Example medicine"))
    }
    // TWIN: iOS RegimenInspectionTests / web SupplementsPage.test.tsx "C dated inspection".
    @Test fun historyLinesKeepTheRecordedAmount() {
        fun dose(at: String?, amount: String?) = com.dossiermd.data.SupplementIntakeOut(id = "i", supplement_id = "regimen",
            member_id = "mem-1", taken_on = "2026-09-06", taken_at = at, dose = amount)
        val morning = dose("2026-09-06T07:02:00Z", "2.5 mg")
        val evening = dose("2026-09-06T19:00:00Z", null)
        Assert.assertEquals("08:02 · 2.5 mg, 20:00", intakeHistoryDetail(listOf(evening, morning)))
        Assert.assertEquals("time not recorded, 08:02 · 2.5 mg", intakeHistoryDetail(listOf(morning, dose(null, null))))
        Assert.assertEquals("time not recorded · 1000 IU (half dose)", intakeHistoryDetail(listOf(dose(null, "1000 IU (half dose)"))))
        Assert.assertEquals("2 doses", intakeHistoryDetail(listOf(dose(null, null), dose(null, " "))))
        Assert.assertEquals("1 dose", intakeHistoryDetail(listOf(dose(null, null))))
        Assert.assertEquals("Skipped · 20:00", intakeHistoryDetail(listOf(evening.copy(status = "skipped"))))
        Assert.assertEquals("1 taken · 1 skipped", takenLabel(listOf(morning, evening.copy(status = "skipped"))))
    }
    @Test fun historyDialogShowsTheRecordedAmountWithoutOpeningTheDay() {
        val repo = api.repository()
        compose.renderScreen {
            SupplementHistoryDialog(repo, FAMILY_ID, false,
                com.dossiermd.data.SupplementOut(id = "regimen", member_id = "mem-1",
                    name = "Example medicine", frequency = "daily", started_on = "2026-09-01"),
                "Sam Rivera", day, onAuthorizationError = { false }, onDismiss = {}, onChanged = {})
        }
        compose.awaitText("${fmtDate("2026-09-06")} · time not recorded, 08:02 · 2.5 mg")
        compose.onNodeWithContentDescription("Example medicine · 08:02 · 2.5 mg, time not recorded", substring = true).assertExists()
        noWrites()
    }
    @Test fun historySheetLight() { open(); compose.captureTagged("regimen-day-sheet", "regimen-history-inspection-light"); noWrites() }
    @Test fun historySheetDarkLarge() {
        open(large = true)
        compose.onNodeWithText("Time not recorded").performScrollTo().assertIsDisplayed()
        compose.captureTagged("regimen-day-sheet", "regimen-history-inspection-dark-large"); noWrites()
    }
}
