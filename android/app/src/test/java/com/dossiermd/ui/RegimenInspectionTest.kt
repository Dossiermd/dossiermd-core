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
        compose.waitUntil(5_000) { compose.onAllNodesWithContentDescription("Time range", substring = true).fetchSemanticsNodes().isNotEmpty() }
        inspectDay("2026-09-06", taken = 2)
        compose.awaitText("Time not recorded")
    }
    private fun inspectDay(date: String, taken: Int = 1) {
        val cell = hasContentDescription("${fmtDate(date)} — $taken taken · 1 expected", substring = true)
        compose.waitUntil(5_000) { compose.onAllNodes(cell).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(cell).performScrollTo().performClick()
    }
    private fun chooseRange(name: String) {
        compose.onNodeWithContentDescription("Time range", substring = true).performScrollTo().performClick()
        compose.onNodeWithText(name, substring = false).performClick()
    }
    private fun sheet(name: String, started: String, frequency: String = "daily", editable: Boolean = true) {
        val repo = api.repository()
        compose.renderScreen {
            DoseHistorySheet(repo, FAMILY_ID, editable,
                com.dossiermd.data.SupplementOut(id = "regimen", member_id = "mem-1", name = name, frequency = frequency, started_on = started),
                "Sam Rivera", day, onAuthorizationError = { false }, onDismiss = {}, onChanged = {})
        }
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
            androidx.compose.foundation.layout.Column {
                IntakeHeatmap(supplement, intakes, day.minusDays(6), day, onDayTap = {}, personName = "Pat")
                DoseHistoryKey(asNeeded = false, off = true, unknown = false)
            }
        }
        compose.onNodeWithContentDescription("${fmtDate(day.toString())} — 1 taken · 2 expected · Pat · Example medicine", substring = true)
            .assertExists()
        for (word in listOf("All taken", "Some taken", "Missed", "Not counted")) compose.onNodeWithText(word).assertIsDisplayed()
        noWrites()
    }
    /** Opens on the five weeks that end today, with today's doses already below them. */
    @Test fun opensOnTheLastFiveWeeksWithTodaySelected() {
        sheet("Example medicine", "2026-09-01")
        compose.awaitText("1 of 6 days")
        compose.onNodeWithText("all doses taken, since Sep 1", substring = true).assertExists()
        compose.onNodeWithTag("date-2026-08-10").assertExists() // the Monday four weeks before this one
        compose.onNodeWithTag("date-2026-08-09").assertDoesNotExist()
        compose.onNodeWithTag("date-2026-09-07").assertIsSelected()
        compose.onNodeWithText("Today, Monday, September 7").assertExists()
        compose.onNodeWithText("0 of 1 dose taken").assertExists()
        noWrites()
    }
    @Test fun calendarKeysMoveByDayAndWeekAndSelectWithoutWriting() {
        sheet("Example medicine", "2026-09-01", editable = false)
        inspectDay("2026-09-06", taken = 2)
        compose.awaitText("Time not recorded")
        compose.onNodeWithTag("date-2026-09-06").performSemanticsAction(androidx.compose.ui.semantics.SemanticsActions.RequestFocus) { it() }
        compose.onNodeWithTag("date-2026-09-06").performKeyInput { pressKey(androidx.compose.ui.input.key.Key.DirectionUp) }
        compose.onNodeWithTag("date-2026-08-30").assertIsFocused()
            .performKeyInput { pressKey(androidx.compose.ui.input.key.Key.DirectionLeft) }
        compose.onNodeWithTag("date-2026-08-29").assertIsFocused()
            .performKeyInput { pressKey(androidx.compose.ui.input.key.Key.Enter) }
        compose.awaitText("0 taken · outside active period")
        compose.onAllNodesWithText("Remove").assertCountEquals(0)
        noWrites()
    }
    /** The long ranges open on the newest week and step day by day from the card. */
    @Test fun aLongRangeOpensOnTheNewestWeekAndStepsFromDayToDay() {
        sheet("Example medicine", "2025-09-01")
        compose.awaitText("Today, Monday, September 7"); chooseRange("1 year")
        compose.onNodeWithTag("date-2026-09-07").assertIsDisplayed()
        compose.onNodeWithContentDescription("Day after").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Day before").performScrollTo().performClick()
        compose.awaitText("Sunday, September 6")
        compose.onNodeWithTag("date-2026-09-06").assertIsSelected()
        compose.waitUntil(5_000) { compose.onAllNodesWithText("Earlier days", ignoreCase = true).fetchSemanticsNodes().isNotEmpty() }
        noWrites()
    }
    @Test fun anItemThatHasNotStartedShowsNoCountedDays() {
        api.on("$base/supplement-intakes", "[]")
        sheet("Future medicine", "2026-12-01")
        compose.awaitText("No days to count in this period")
        chooseRange("All time")
        compose.awaitText("No days to count in this period")
        noWrites()
    }
    @Test fun allInspectsDosesOlderThan366DaysUsingExplicitBounds() {
        api.onQuery("$base/supplement-intakes", mapOf("start" to "2024-01-01", "end" to day.toString()),
            """[{"id":"old-dose","supplement_id":"regimen","member_id":"mem-1","taken_on":"2024-02-03","taken_at":null,"dose":"Historic amount","source":"manual"}]""")
        sheet("Old medicine", "2024-01-01")
        compose.awaitText("Today, Monday, September 7"); chooseRange("All time")
        inspectDay("2024-02-03")
        compose.awaitText("Time not recorded · Historic amount")
        compose.onNodeWithText("1 of 1 dose taken").assertExists()
        noWrites()
    }
    @Test fun selectionWritesNothing() {
        open(); compose.onNodeWithText("08:02 · 2.5 mg").assertExists(); noWrites()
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
    @Test fun readOnlyStillInspects() { open(editable = false); compose.onAllNodesWithText("Remove").assertCountEquals(0); noWrites() }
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
            compose.onAllNodesWithTag("dose-day-card").assertCountEquals(0)
            release.countDown(); compose.waitForIdle()
            compose.onAllNodesWithTag("dose-day-card").assertCountEquals(0)
            Assert.assertEquals(1, api.requests.count { it == "DELETE $base/supplement-intakes/intake-0802" })
        } finally { release.countDown() }
    }
    @Test fun offlineVaultKeepsInspectionButOffersNoRemoval() {
        open()
        compose.runOnIdle { OfflineState.markOffline(null) }
        try {
            compose.onAllNodesWithText("Remove").assertCountEquals(0)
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
    @Test fun aDayNamesItsRecordedAmountsBeforeItIsOpened() {
        sheet("Example medicine", "2026-09-01", editable = false)
        val cell = hasContentDescription("Example medicine · 08:02 · 2.5 mg, time not recorded", substring = true)
        compose.waitUntil(5_000) { compose.onAllNodes(cell).fetchSemanticsNodes().isNotEmpty() }
        noWrites()
    }
    @Test fun historySheetLight() { open(); compose.captureTagged("regimen-history-regimen", "regimen-history-inspection-light"); noWrites() }
    @Test fun historySheetYear() { open(); chooseRange("1 year"); compose.captureTagged("regimen-history-regimen", "regimen-history-year"); noWrites() }
    @Test fun historySheetDarkLarge() {
        open(large = true)
        compose.onNodeWithText("Time not recorded").performScrollTo().assertIsDisplayed()
        compose.captureTagged("regimen-history-regimen", "regimen-history-inspection-dark-large"); noWrites()
    }
}
