package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.EventCreate
import com.dossiermd.data.EventOut
import com.dossiermd.data.MemberDto
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class, qualifiers = "en-rUS")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class EventSleepPageTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val captureDate = "2026-09-18"
    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
            .on("$base/sleep-entries", "[]").on("$base/events", "[]")
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null }

    @Test fun eventUsesReadingPageFraming() = event(1f)
    @Test fun eventLargeTextKeepsSaveVisibleWhileFormScrolls() = event(2f)
    @Test fun eventTabletUsesTheWholeEditorPage() = event(1f, 840)
    @Test fun classBookingHeaderTracksTheSelectedPeople() {
        compose.renderScreen {
            AddEventDialog(
                listOf(MemberDto("mem-1", "Maya Ellison"), MemberDto("mem-2", "Robert Ellison")),
                "mem-1", {}, {}, allowMultipleMembers = true,
            )
        }
        compose.onNodeWithText("Maya", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Robert Ellison", substring = false).performClick()
        compose.onNodeWithText("2 people", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Maya Ellison", substring = false).performClick()
        compose.onNodeWithText("Robert", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Robert Ellison", substring = false).performClick()
        compose.onNodeWithText("0 people", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Save", substring = false).assertIsNotEnabled()
    }
    @Test fun aScreeningEventAsksWhichOneAndSendsTheChoice() {
        val sent = mutableListOf<EventCreate>()
        compose.renderScreen {
            AddEventDialog(
                listOf(MemberDto("mem-1", "Maya Ellison")), "mem-1", {}, { sent += it },
                existing = EventOut("e1", "mem-1", event_type = "screening", scheduled_for = captureDate, status = "scheduled", title = "See Dr Patel"),
                offerScreenings = true,
            )
        }
        compose.onNodeWithText("Choose one to count this on the Screening page.").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Not in this list").assertExists()
        compose.onNodeWithContentDescription("Which screening? picker").performTouchInput { click() }
        compose.onNodeWithText("Bowel cancer screening").performScrollTo().performClick()
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.onNodeWithText("Appointment", substring = false).performScrollTo().performClick()
        compose.onNodeWithContentDescription("Which screening? picker").assertDoesNotExist()
        compose.onNodeWithText("Save", substring = false).performClick()
        assertEquals(listOf("bowel_screening", null), sent.map { it.screening_key })
    }
    @Test fun editingASleepReminderKeepsItWithoutATime() {
        val sent = mutableListOf<EventCreate>()
        compose.renderScreen {
            AddEventDialog(listOf(MemberDto("mem-1", "Maya Ellison")), "mem-1", {}, { sent += it },
                existing = EventOut("e1", "mem-1", event_type = "sleep", scheduled_for = captureDate, status = "scheduled", title = "Write down the night"))
        }
        compose.onNodeWithText("Save", substring = false).performClick()
        assertEquals(listOf(null to "Write down the night"), sent.map { it.scheduled_time to it.title })
    }
    private fun event(scale: Float, width: Int = 412) {
        var closed = false
        compose.renderScreen(widthDp = width, fontScale = scale, theme = if (scale > 1f) ThemeMode.DARK else ThemeMode.LIGHT) {
            AddEventDialog(listOf(MemberDto("mem-1", "Maya Ellison")), "mem-1", { closed = true }, {}, defaultDate = captureDate)
        }
        assertPage()
        compose.onNodeWithText("Maya", substring = false).assertIsDisplayed()
        val before = compose.onNodeWithText("Save", substring = false).getUnclippedBoundsInRoot()
        compose.onNodeWithText("Every N (blank = no repeat)").performScrollTo()
        assertEquals(before, compose.onNodeWithText("Save", substring = false).getUnclippedBoundsInRoot())
        compose.captureDialog("event-page-${if (width >= 840) "tablet" else if (scale > 1f) "dark-large" else "light"}")
        compose.onNodeWithContentDescription("Close").performClick()
        assertTrue(closed)
    }

    @Test fun sleepSaveCannotRepeatOrDismissDuringRequestAndFailureRetainsDraft() {
        api.onMethod("$base/sleep-entries", "POST", "{}", 503, 1500)
        val repo = api.repository()
        compose.renderScreen(fontScale = 2f, theme = ThemeMode.DARK) {
            SleepScreen(repo, testSession(), preselectMemberId = "mem-1", openLogger = true)
        }
        compose.awaitText("Night of (morning you woke)")
        awaitSleepPerson()
        selectCaptureDate()
        assertPage()
        compose.onNodeWithText("Journal", substring = false).performScrollTo().performTextInput("Restless night")
        compose.onNodeWithText("Save", substring = false).assertIsDisplayed().performClick()
        compose.onNodeWithContentDescription("Close").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Saving…", substring = false).assertIsNotEnabled().tapEvenIfDisabled()
        // A 5xx may hide a committed night, so the keyed create says it couldn't
        // confirm (UNKNOWN) and offers Retry of the same frozen night, never a definite failure.
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Journal", substring = false).performScrollTo()
        compose.onNodeWithText("Restless night", substring = false).assertExists()
        assertEquals(1, api.requests.count { it == "POST $base/sleep-entries" })
        compose.captureDialog("sleep-page-failed-dark-large")
        // An unresolved night asks before leaving; leaving keeps nothing on screen.
        compose.onNodeWithContentDescription("Close").performClick()
        compose.onNodeWithText("Keep editing").performClick()
        api.onMethod("$base/sleep-entries", "POST", """{"id":"night-1","member_id":"mem-1","night_of":"$captureDate"}""", 201)
        compose.onNodeWithText("Retry").performScrollTo().performClick()
        compose.waitUntil(10_000) { api.requests.count { it == "POST $base/sleep-entries" } == 2 }
        // Retry resends the same night under the same key (two keyed sends, one key).
        api.assertOneCreateKey("$base/sleep-entries", 2)
        compose.waitUntil(10_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
    }

    @Test fun duplicateNightOpensTheCanonicalEditorAndDurationEditClearsClockTimes() {
        val night = captureDate
        val entry = """{"id":"night-1","member_id":"mem-1","night_of":"$night","sleep_start":"${night}T00:00:00Z","sleep_end":"${night}T07:00:00Z","duration_min":420,"source":"manual","journal":"Remember this night"}"""
        api.on("$base/sleep-entries", "[$entry]")
            .onMethod("$base/sleep-entries", "POST", """{"detail":{"entry_id":"night-1"}}""", 409)
            .onMethod("$base/sleep-entries/night-1", "PATCH", entry, 200, 1500)
        val repo = api.repository()
        compose.renderScreen {
            SleepScreen(repo, testSession(), preselectMemberId = "mem-1", openLogger = true)
        }
        compose.awaitText("Night of (morning you woke)")
        awaitSleepPerson()
        selectCaptureDate()
        assertPage()
        compose.captureDialog("sleep-page-light")
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText("Edit that night")
        compose.onNodeWithText("Edit that night").performClick()
        compose.awaitText("Edit night")
        compose.onNodeWithText("Remember this night", substring = false).assertExists()
        compose.onNodeWithText("Just how long").performClick()
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.onNodeWithContentDescription("Close").assertIsNotEnabled()
        compose.onNodeWithText("Saving…", substring = false).assertIsNotEnabled().tapEvenIfDisabled()
        compose.waitUntil(5_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        val bodies = api.requestBodies.filter { it.first == "PATCH" && it.second == "$base/sleep-entries/night-1" }
        assertEquals(1, bodies.size)
        val body = com.google.gson.JsonParser.parseString(bodies.single().third).asJsonObject
        assertTrue(body["sleep_start"].isJsonNull)
        assertTrue(body["sleep_end"].isJsonNull)
        assertEquals(420.0, body["duration_min"].asDouble, 0.0)
        assertEquals("reported", body["duration_basis"].asString)
        // Untouched observations stay on the stored row; PATCH omits them.
        assertFalse(body.has("journal"))
    }

    private fun assertPage() {
        val root = compose.onNode(isDialog()).getUnclippedBoundsInRoot()
        val page = compose.onNodeWithTag("entry-page").getUnclippedBoundsInRoot()
        assertEquals(root.left, page.left)
        assertEquals(root.right, page.right)
        assertEquals(root.top, page.top)
        assertEquals(root.bottom, page.bottom)
        compose.onNodeWithContentDescription("Close").assertIsDisplayed()
        val save = compose.onNodeWithText("Save", substring = false).getUnclippedBoundsInRoot()
        assertTrue("Save fills the page footer", (save.right - save.left).value > (page.right - page.left).value * .85f)
    }

    private fun awaitSleepPerson() {
        compose.waitUntil(5_000) {
            compose.onAllNodes(hasText("Maya", substring = false) and hasAnyAncestor(isDialog())).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNode(hasText("Maya", substring = false) and hasAnyAncestor(isDialog())).assertIsDisplayed()
    }

    /** Exercise the real picker so only the fixture date, not the wall clock, reaches the golden. */
    private fun selectCaptureDate() {
        compose.onNodeWithContentDescription("Night of (morning you woke) picker").performClick()
        compose.onNodeWithContentDescription("Switch to text input mode").performClick()
        compose.onNode(hasSetTextAction() and hasText("Date", substring = false)).performTextReplacement("09182026")
        compose.onNodeWithText("OK", substring = false).performClick()
        compose.onNode(hasText(fmtDate(captureDate), substring = false) and hasAnyAncestor(isDialog())).assertExists()
    }
}
