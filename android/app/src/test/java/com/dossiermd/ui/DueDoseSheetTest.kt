package com.dossiermd.ui

import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.performTextReplacement
import com.dossiermd.data.NotificationOut
import com.dossiermd.data.SupplementIntakeCreate
import com.dossiermd.data.SupplementOut
import com.google.gson.Gson
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneOffset
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** The due-dose sheet through the real shell: from Today's "Due now" row and from a tapped reminder. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DueDoseSheetTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private val base = "families/$FAMILY_ID"
    private val api = FakeApi()
    private var previousZone: String? = null
    private lateinit var day: LocalDate

    private fun item(id: String, name: String, member: String = "mem-1") =
        """{"id":"$id","member_id":"$member","kind":"medication","active":true,"name":"$name","dose":10,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","timing":"morning"}"""
    private val members = """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},{"id":"mem-2","display_name":"Maya Ellison"}]"""
    private fun note(item: String, time: String, member: String = "mem-1") =
        """{"id":"note-$item","kind":"reminder","event_type":"supplement","title":"Take it","member_id":"$member","supplement_id":"$item","due_on":"$day","scheduled_time":"$time"}"""

    @Before fun setup() {
        previousZone = DateFormatPrefs.timeZone
        DateFormatPrefs.timeZone = "UTC"
        day = LocalDate.now(ZoneOffset.UTC)
        ActivePerson.memberId = "mem-1"
        PendingNav.route = null
        PendingDose.clear()
        OfflineState.markOnline()
        val context = androidx.test.core.app.ApplicationProvider.getApplicationContext<android.content.Context>()
        if (!androidx.work.WorkManager.isInitialized()) {
            androidx.work.WorkManager.initialize(context, androidx.work.Configuration.Builder().build())
        }
        api.on("$base/members", members)
            .on("$base/supplements", "[${item("lis", "Lisinopril")},${item("met", "Metformin")}]")
            .on("$base/supplement-intakes", "[]")
            .on("$base/notifications", "[${note("met", "09:00")},${note("lis", "08:00")}]")
            .on("$base/usage", "{}").on("$base/events", "[]")
            .onMethod("$base/notifications/note-lis/snooze", "POST", "", statusCode = 204)
        listOf("lis", "met").forEach {
            api.onMethod("$base/supplements/$it/log", "POST", """{"id":"srv-$it","supplement_id":"$it","member_id":"mem-1","taken_on":"$day"}""")
        }
    }

    @After fun teardown() {
        api.stop()
        ActivePerson.memberId = null
        ActivePerson.standInId = null
        PendingNav.route = null
        PendingDose.clear()
        DateFormatPrefs.timeZone = previousZone
    }

    /** A set day, so a picture doesn't change with the calendar. */
    private fun pictureDay() {
        day = LocalDate.of(2026, 10, 19)
        api.on("$base/notifications", "[${note("lis", "08:00")},${note("met", "09:00")}]")
    }

    /** Lisinopril twice a day, the first dose already taken. */
    private fun twiceADay() = taken(target = 2)

    private fun taken(target: Int) {
        api.on("$base/supplements", "[${item("lis", "Lisinopril").replace("\"target_per_day\":1", "\"target_per_day\":$target")}]")
            .on("$base/supplement-intakes", """[{"id":"taken-1","supplement_id":"lis","member_id":"mem-1","taken_on":"$day","taken_at":"${day}T00:01:00Z","status":"taken"}]""")
    }

    private fun render(role: String = "owner") {
        val session = testSession(role = role)
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        compose.renderScreen { MainShell(vm, AuthState.LoggedIn(session), foregroundServices = false, homeToday = { day }) }
        compose.waitForIdle()
    }

    private fun inSheet(text: String) = compose.onNode(hasText(text) and hasAnyAncestor(hasTestTag(DUE_DOSE_SHEET_TAG)))
    private fun sheets() = compose.onAllNodesWithTag(DUE_DOSE_SHEET_TAG).fetchSemanticsNodes().size
    private fun openRow(name: String, status: String = "") {
        compose.awaitText("Due now")
        val row = hasContentDescription("$name 10 mg", substring = true) and hasContentDescription(status, substring = true) and hasClickAction()
        compose.waitUntilShowing(5_000) { compose.onAllNodes(row).fetchSemanticsNodes().size == 1 }
        compose.onNode(row).performScrollTo().performClick()
        compose.waitUntilShowing(5_000) { sheets() == 1 }
    }
    private fun logged(item: String): List<SupplementIntakeCreate> =
        api.requestBodies.filter { it.first == "POST" && it.second == "$base/supplements/$item/log" }
            .map { Gson().fromJson(it.third, SupplementIntakeCreate::class.java) }

    @Test fun theRowOpensTheSheetAndOnlyTakenNowLogsTheDose() {
        render()
        openRow("Lisinopril")
        compose.awaitText("Due 8:00 AM")
        assertTrue("opening the sheet logged a dose", logged("lis").isEmpty())
        inSheet("Taken now").performClick()
        compose.waitUntilShowing(5_000) { sheets() == 0 && compose.countOf("Undo") == 1 }
        compose.waitUntilShowing(15_000) { logged("lis").isNotEmpty() }
        val sent = logged("lis").single()
        assertEquals("08:00" to day.toString(), sent.reminder_time to sent.reminder_on)
        assertNull("the item's own dose is implied", sent.dose)
    }

    /** A medicine taken twice a day has two rows once the first dose is logged: both are about the
     *  dose still due, so both open its sheet. */
    @Test fun aTakenRowOpensTheSheetWhileAnotherDoseIsDue() {
        twiceADay()
        render()
        openRow("Lisinopril", status = "Taken")
        inSheet("Taken now").assertIsEnabled()
        assertTrue(logged("lis").isEmpty())
    }

    @Test fun theDueRowBesideATakenOneOpensTheSheet() {
        twiceADay()
        render()
        openRow("Lisinopril", status = "1 of 2 doses due")
        inSheet("Taken now").assertIsEnabled()
    }

    @Test fun aRowTappedRightAfterItsCircleStaysOnToday() {
        render()
        compose.awaitText("Due now")
        compose.onNode(hasContentDescription("Log dose · Lisinopril")).performScrollTo().performClick()
        compose.awaitText("Undo")
        openRow("Lisinopril", status = "Pending")
        inSheet("Nothing left to log today.").assertExists()
        // Undone in the sheet, the dose is due again there.
        compose.onAllNodes(hasText("Undo") and hasAnyAncestor(hasTestTag(DUE_DOSE_SHEET_TAG))).onFirst().performClick()
        compose.awaitText("Taken now")
        inSheet("Taken now").assertIsEnabled()
        assertTrue(logged("lis").isEmpty())
    }

    @Test fun aRowWithNothingLeftSaysSoAndLeadsToItsItem() {
        pictureDay()
        taken(target = 1)
        render()
        openRow("Lisinopril", status = "Taken")
        inSheet("Nothing left to log today.").assertExists()
        compose.onAllNodes(hasText("Taken now")).assertCountEquals(0)
        compose.captureDialog("due-dose-sheet-nothing-left")
        inSheet("Open Lisinopril").performClick()
        compose.waitUntilShowing(5_000) { sheets() == 0 }
        compose.awaitText("5 weeks")
    }

    @Test fun anAsNeededItemCanBeLoggedAgainFromItsTakenRow() {
        taken(target = 1)
        api.on("$base/supplements", "[${item("lis", "Lisinopril").replace("\"frequency\":\"daily\",\"target_per_day\":1", "\"frequency\":\"as_needed\"")}]")
        render()
        openRow("Lisinopril", status = "Taken")
        inSheet("Taken now").assertIsEnabled()
    }

    @Test fun aFailedReadNeverOffersATakenDoseAgain() {
        taken(target = 1)
        render()
        openRow("Lisinopril", status = "Taken")
        inSheet("Nothing left to log today.").assertExists()
        api.on("$base/supplement-intakes", "{}", 503)
        val reads = api.requests.count { it == "GET $base/supplement-intakes" }
        SupplementsRefresh.bump()
        compose.waitUntilShowing(10_000) { api.requests.count { it == "GET $base/supplement-intakes" } > reads }
        compose.waitUntilShowing(10_000) { compose.onAllNodes(hasContentDescription("Might already be taken", substring = true)).fetchSemanticsNodes().isNotEmpty() }
        inSheet("Nothing left to log today.").assertExists()
        compose.onAllNodes(hasText("Taken now")).assertCountEquals(0)
    }

    /** The phone doesn't know yet which person this login is, and Today's own list of people is late
     *  or refused: a due row still opens its sheet, which logs nothing until the person is known. */
    private fun renderUnknownSelf(people: () -> Unit) {
        val session = testSession(role = "owner").copy(selfMemberId = null, selfUnknown = true)
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        ActivePerson.standInId = "mem-1"
        ActivePerson.memberId = "mem-1"
        people()
        compose.renderScreen { MainShell(vm, AuthState.LoggedIn(session), foregroundServices = false, homeToday = { day }) }
        compose.waitForIdle()
    }

    @Test fun aDueRowOpensTheSheetBeforeThePeopleAreRead() {
        renderUnknownSelf { api.on("$base/members", members, bodyDelayMs = 6_000) }
        openRow("Lisinopril", status = "Due")
        inSheet("Taken now").assertIsNotEnabled()
        inSheet("Checking whose dose this is…").assertExists()
        compose.waitUntilShowing(15_000) { compose.countOf("Checking whose dose this is…") == 0 }
        inSheet("Taken now").assertIsEnabled()
        assertTrue(logged("lis").isEmpty())
    }

    @Test fun aDueRowOpensTheSheetWhenThePeopleCannotBeRead() {
        pictureDay()
        renderUnknownSelf { api.on("$base/members", "{}", 503) }
        openRow("Lisinopril", status = "Due")
        inSheet("Taken now").assertIsNotEnabled()
        compose.captureDialog("due-dose-sheet-person-unread")
        api.on("$base/members", members)
        compose.onNode(hasText("Try again") and hasAnyAncestor(hasTestTag(DUE_DOSE_SHEET_TAG))).performClick()
        compose.waitUntilShowing(5_000) { compose.countOf("Couldn't check whose dose this is.") == 0 }
        inSheet("Taken now").assertIsEnabled()
        assertTrue(logged("lis").isEmpty())
    }

    @Test fun aFormBeingFilledInStaysOpenToLogWhenThePeopleAreReadAgainAndFail() {
        renderUnknownSelf { }
        compose.waitUntilShowing(10_000) { runCatching { compose.onNode(hasContentDescription("Log dose · Lisinopril")).assertIsEnabled() }.isSuccess }
        openRow("Lisinopril", status = "Due")
        inSheet("Taken earlier, or a different dose").performClick()
        compose.awaitText("Log dose")
        api.on("$base/members", "{}", 503)
        val reads = api.requests.count { it == "GET $base/members" }
        OfflineState.refreshAfterUnlock()
        compose.waitUntilShowing(10_000) { api.requests.count { it == "GET $base/members" } > reads }
        compose.settleFakeApi()
        inSheet("Log dose").assertIsEnabled()
    }

    /** A reminder tapped while the people are still being read waits for them; a row opened meanwhile
     *  is what the person is looking at, so the reminder must not change the medicine under it. */
    @Test fun aWaitingReminderDoesNotReplaceTheSheetOpenedFromARow() {
        api.on("$base/notifications", "[${note("met", "09:00")}]")
        renderUnknownSelf { api.on("$base/members", members, bodyDelayMs = 6_000) }
        PendingDose.open = "mem-1"
        openRow("Lisinopril", status = "Due")
        compose.waitUntilShowing(15_000) { compose.countOf("Checking whose dose this is…") == 0 }
        compose.waitForIdle()
        inSheet("Open Lisinopril").assertExists()
        inSheet("Taken now").assertIsEnabled()
    }

    /** Looked after in another family: the dose can't be logged here, so the row leads to the item. */
    @Test fun aDueRowOfAPersonFromAnotherFamilyOpensTheItem() {
        renderUnknownSelf { api.on("$base/members", members.replace("\"is_self\":true", "\"linked_unit_name\":\"Other family\""), bodyDelayMs = 6_000) }
        openRow("Lisinopril", status = "Due")
        compose.waitUntilShowing(15_000) { sheets() == 0 }
        compose.awaitText("No local profile is available for this regimen.")
    }

    @Test fun someoneWhoCannotLogOpensTheItemFromItsRow() {
        render(role = "viewer")
        compose.awaitText("Due now")
        compose.onNode(hasContentDescription("Lisinopril 10 mg", substring = true) and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("5 weeks")
        assertEquals(0, sheets())
    }

    @Test fun skippingTheDoseRecordsItAsSkipped() {
        render()
        openRow("Lisinopril")
        compose.awaitText("Due 8:00 AM")
        inSheet("Skip this dose").performScrollTo().performClick()
        compose.waitUntilShowing(5_000) { sheets() == 0 && compose.countOf("Lisinopril skipped") == 1 }
        compose.waitUntilShowing(15_000) { logged("lis").isNotEmpty() }
        val sent = logged("lis").single()
        assertEquals(listOf("skipped", "08:00", day.toString()), listOf(sent.status, sent.reminder_time, sent.reminder_on))
    }

    @Test fun aDoseSkippedFromTheListSaysSoThere() {
        render()
        PendingDose.tapped = "mem-1"
        compose.awaitText("2 doses due")
        inSheet("Lisinopril").performClick()
        inSheet("Skip this dose").performScrollTo().performClick()
        compose.awaitText("1 dose due")
        inSheet("Skipped").assertExists()
        compose.onNode(hasContentDescription("Taken · Metformin")).performClick()
        compose.awaitText("Nothing left to log")
    }

    @Test fun aDifferentDoseIsLoggedWithItsTime() {
        render()
        openRow("Lisinopril")
        compose.awaitText("Due 8:00 AM")
        inSheet("Taken earlier, or a different dose").performClick()
        inSheet("Dose taken").performTextReplacement("5 mg")
        inSheet("Log dose").performClick()
        compose.waitUntilShowing(15_000) { logged("lis").isNotEmpty() }
        assertEquals("5 mg", logged("lis").single().dose)
    }

    @Test fun remindMeInAnHourSnoozesTheReminderAndLogsNothing() {
        render()
        openRow("Lisinopril")
        compose.awaitText("Remind me in an hour")
        inSheet("Remind me in an hour").performClick()
        compose.waitUntilShowing(5_000) { sheets() == 0 }
        compose.awaitText("You'll be reminded about Lisinopril in an hour.")
        assertTrue(api.requestUrls.any { it.contains("note-lis/snooze?minutes=60") })
        assertTrue(logged("lis").isEmpty())
    }

    @Test fun aTappedReminderOpensItsOneDueDose() {
        pictureDay()
        api.on("$base/notifications", "[${note("lis", "08:00")}]")
        render()
        PendingDose.tapped = "mem-1"
        compose.awaitText("Due 8:00 AM")
        compose.captureDialog("due-dose-sheet")
        inSheet("Remind me in an hour").assertIsEnabled()
        assertTrue(logged("lis").isEmpty())
    }

    @Test fun aFailedReadSaysSoAndCanBeTriedAgain() {
        api.on("$base/supplements", "{}", 503)
        render()
        PendingDose.tapped = "mem-1"
        compose.awaitText("Couldn't check which doses are due.")
        api.on("$base/supplements", "[${item("lis", "Lisinopril")},${item("met", "Metformin")}]")
        compose.onNode(hasText("Try again") and hasAnyAncestor(hasTestTag(DUE_DOSE_SHEET_TAG))).performClick()
        compose.awaitText("2 doses due")
    }

    @Test fun aTappedReminderListsEveryDueDoseAndMarksThemTogether() {
        pictureDay()
        render()
        PendingDose.tapped = "mem-1"
        compose.awaitText("2 doses due")
        compose.captureDialog("due-dose-sheet-several")
        inSheet("Mark all 2 taken").performClick()
        compose.awaitText("All marked taken")
        compose.waitUntilShowing(15_000) { logged("lis").isNotEmpty() && logged("met").isNotEmpty() }
        assertEquals("08:00", logged("lis").single().reminder_time)
        assertEquals("09:00", logged("met").single().reminder_time)
    }

    @Test fun aDoseStillDueStaysListedWhenALaterReadFails() {
        render()
        PendingDose.tapped = "mem-1"
        compose.awaitText("2 doses due")
        api.on("$base/notifications", "{}", 503)
        compose.onNode(hasContentDescription("Taken · Lisinopril")).performClick()
        compose.waitUntilShowing(15_000) { logged("lis").isNotEmpty() }
        compose.awaitText("Couldn't check which doses are due.")
        compose.awaitText("1 dose due")
        compose.onNode(hasContentDescription("Taken · Metformin")).assertIsEnabled()
    }

    @Test fun anotherTappedReminderIsReadWhileTheSheetIsOpen() {
        api.on("$base/notifications", "[${note("lis", "08:00")}]")
        render()
        PendingDose.tapped = "mem-1"
        compose.awaitText("Taken now")
        api.on("$base/notifications", "[${note("lis", "08:00")},${note("met", "09:00")}]")
        PendingDose.tapped = "mem-1"
        compose.awaitText("2 doses due")
    }

    @Test fun undoMakesTheDoseDueAgain() {
        render()
        PendingDose.tapped = "mem-1"
        compose.awaitText("2 doses due")
        val taken = compose.onNode(hasContentDescription("Taken · Lisinopril"))
        taken.performClick()
        compose.awaitText("1 dose due")
        compose.onAllNodes(hasText("Undo") and hasAnyAncestor(hasTestTag(DUE_DOSE_SHEET_TAG))).onFirst().performClick()
        compose.awaitText("2 doses due")
        compose.onNode(hasContentDescription("Taken · Lisinopril")).assertIsEnabled()
        assertTrue(logged("lis").isEmpty())
    }

    @Test fun aTappedReminderShowsItsOwnPerson() {
        api.on("$base/notifications", "[${note("maya", "08:00", "mem-2")}]")
            .on("$base/supplements", "[${item("maya", "Amoxicillin", "mem-2")}]")
        render()
        PendingDose.tapped = "mem-2"
        compose.awaitText("For Maya")
        assertEquals("mem-2", ActivePerson.memberId)
        inSheet("Taken now").assertIsEnabled()
    }

    @Test fun someoneWhoCannotLogGetsThePersonInstead() {
        render(role = "viewer")
        PendingDose.tapped = "mem-1"
        compose.waitUntilShowing(5_000) { api.requests.any { it.startsWith("GET $base/members/mem-1") || it.contains("records") } }
        assertEquals(0, sheets())
        assertNull(PendingDose.open)
    }

    @Test fun aReminderAlreadyAnsweredSaysSo() {
        api.on("$base/notifications", "[]")
        render()
        PendingDose.tapped = "mem-1"
        compose.awaitText("Nothing left to log")
    }

    @Test fun reminderForTheRowIsTodaysEarliestOpenOne() {
        val item = Gson().fromJson(
            """{"id":"x","member_id":"m","name":"X","kind":"medication","schedule":{"v":1,"pattern":"daily","slots":[{"time":"08:00"},{"time":"20:00"}],"tz":"UTC"}}""",
            SupplementOut::class.java)
        val now = Instant.parse("2026-12-23T21:00:00Z")
        fun note(id: String, on: String, at: String) = NotificationOut(id = id, member_id = "m", event_type = "supplement",
            supplement_id = "x", due_on = on, scheduled_time = at)
        val doses = dueDoses("m", listOf(item), listOf(note("late", "2026-12-23", "20:00"), note("old", "2026-12-22", "20:00"),
            note("first", "2026-12-23", "08:00"), note("other", "2026-12-23", "07:00").copy(member_id = "n")))
        assertEquals(listOf("old", "first", "late"), doses.map { it.note?.id })
        assertEquals("first", openReminder(item, doses, now)?.id)
        // Yesterday's is filed on its own day, and its time isn't made up.
        val late = doses.first().intake(now)
        assertEquals(listOf("2026-12-22", null, "20:00", "2026-12-22"), listOf(late.taken_on, late.taken_at, late.reminder_time, late.reminder_on))
    }
}
