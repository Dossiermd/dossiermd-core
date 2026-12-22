package com.dossiermd.ui

import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.LocalActivity
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.EventOut
import com.dossiermd.data.NotificationOut
import com.dossiermd.data.SupplementOut
import com.dossiermd.ui.theme.DossierMDTheme
import com.google.gson.JsonParser
import java.time.LocalDate
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import retrofit2.HttpException
import retrofit2.Response

/**
 * Calendar's supported adaptive contract. Existing redesign/recovery suites continue to own the
 * full compact presentation and retained retry behavior. This suite pins the real event body at
 * the 839/840 boundary, stable-id resolution, source-row navigation, calendar controls that
 * invalidate selection, complete privacy ownership, authorization hard cuts, and exact writes.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class CalendarAdaptiveTest {
    @get:Rule val compose = createComposeRule()

    private val apis = mutableListOf<FakeApi>()
    private val gates = mutableListOf<Gate>()
    private lateinit var previousDateStyle: String
    private lateinit var previousTimeStyle: String
    private var previousTimeZone: String? = null

    @Test fun contextualRoutesRetainTheSelectedPerson() {
        val api = installReminderSources(newApi())
        var calendarPerson: String? = null
        var medicationPerson: String? = null
        compose.renderScreen {
            RemindersScreen(api.repository(), testSession(), todayDate = TODAY,
                onOpenRegimen = { medicationPerson = it }, onOpenCalendar = { calendarPerson = it })
        }
        compose.awaitText("Go to calendar to add an event")
        awaitReminderReads(api)
        compose.onNodeWithText("Go to calendar to add an event").performClick()
        compose.onNodeWithText("Go to medications to add an item").performClick()
        assertEquals(MEMBER_A, calendarPerson)
        assertEquals(MEMBER_A, medicationPerson)
        assertTrue(api.requests.none { it.startsWith("POST ") || it.startsWith("PATCH ") || it.startsWith("DELETE ") })
    }

    @Test fun contextualRoutesRequireNavigationCallbacks() {
        val api = installReminderSources(newApi())
        compose.renderScreen { RemindersScreen(api.repository(), testSession(), todayDate = TODAY) }
        compose.awaitText("Reminders")
        awaitReminderReads(api)
        compose.onNodeWithText("Go to calendar to add an event").assertDoesNotExist()
        compose.onNodeWithText("Go to medications to add an item").assertDoesNotExist()
    }

    @Test fun selectedDayInspectionDarkLarge() {
        val api = installCalendar(newApi())
        compose.renderScreen(widthDp = 840, heightDp = 1100, theme = com.dossiermd.ui.theme.ThemeMode.DARK,
            fontScale = 2f, highContrast = true) {
            CalendarScreen(api.repository(), testSession(), {}, today = TODAY)
        }
        compose.awaitText(FOURTH_TITLE)
        compose.onNodeWithText("Month view").performClick()
        compose.awaitText("2026 September") // the grid also waits for the members
        assertCalendarTextFits(compose.onNodeWithText("2026 September", useUnmergedTree = true))
        for (day in listOf("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")) {
            assertEquals(1, assertCalendarTextFits(
                compose.onNodeWithContentDescription(day, useUnmergedTree = true),
            ).lineCount)
        }
        val overflow = assertCalendarTextFits(compose.onNodeWithContentDescription("+1 more", useUnmergedTree = true))
        assertEquals(1, overflow.lineCount)
        assertTrue(overflow.layoutInput.text.text in listOf("+1", "+1 more"))
        // A correct accessible date cannot excuse a clipped visible "12" reading as "1".
        repeat(42) { offset ->
            val date = LocalDate.parse("2026-08-31").plusDays(offset.toLong())
            val numeral = date.dayOfMonth.toString()
            val layout = assertCalendarTextFits(compose.onNode(
                hasText(numeral, substring = false) and hasAnyAncestor(hasTestTag("date-$date")),
                useUnmergedTree = true,
            ))
            assertEquals("$date must show its full day number", numeral, layout.layoutInput.text.text)
            assertEquals("$date must use one line", 1, layout.lineCount)
            assertTrue("$date numeral overflows", !layout.hasVisualOverflow)
        }
        compose.onNodeWithTag("date-2026-09-12").performScrollTo().performClick()
        assertCalendarTextFits(compose.onNodeWithText("Saturday, 2026 September 12", useUnmergedTree = true), scroll = false)
        compose.onNodeWithText("2026-09-12", substring = false).assertDoesNotExist()
        compose.onNodeWithText("4 events").assertExists()
        compose.captureDialog("calendar-day-inspection-dark-large")
        assertTrue(api.requests.none { it.startsWith("POST ") || it.startsWith("PATCH ") || it.startsWith("DELETE ") })
    }

    // As ImportPreviewScreenshotTest: inspect occupied lines, including their word boundaries.
    private fun assertCalendarTextFits(node: SemanticsNodeInteraction, scroll: Boolean = true): TextLayoutResult {
        if (scroll) node.performScrollTo()
        node.assertIsDisplayed()
        val semantics = node.fetchSemanticsNode()
        val layouts = mutableListOf<TextLayoutResult>()
        semantics.config[SemanticsActions.GetTextLayoutResult].action!!(layouts)
        val layout = layouts.single()
        val text = layout.layoutInput.text.text
        assertTrue("$text omits lines", !layout.multiParagraph.didExceedMaxLines)
        assertTrue("$text is clipped vertically", !layout.didOverflowHeight)
        assertEquals("$text omits characters", text.trimEnd().length,
            layout.getLineEnd(layout.lineCount - 1, visibleEnd = true))
        repeat(layout.lineCount) { line ->
            assertTrue("$text is ellipsized", !layout.isLineEllipsized(line))
            val left = layout.getLineLeft(line)
            val right = layout.getLineRight(line)
            assertTrue("$text is clipped horizontally", left >= -1f && right <= layout.size.width + 1f)
            assertTrue("$text exceeds its parent", semantics.positionInRoot.x + left >= semantics.boundsInRoot.left - 1f &&
                semantics.positionInRoot.x + right <= semantics.boundsInRoot.right + 1f)
            assertTrue("$text exceeds its parent vertically",
                semantics.positionInRoot.y + layout.getLineTop(line) >= semantics.boundsInRoot.top - 1f &&
                    semantics.positionInRoot.y + layout.getLineBottom(line) <= semantics.boundsInRoot.bottom + 1f)
            if (line < layout.lineCount - 1) {
                val end = layout.getLineEnd(line, visibleEnd = true)
                if (end > layout.getLineStart(line)) {
                    assertTrue("$text breaks inside a word on line $line",
                        end >= layout.getWordBoundary(end - 1).end)
                }
            }
        }
        return layout
    }

    @Before
    fun setup() {
        previousDateStyle = DateFormatPrefs.dateStyle
        previousTimeStyle = DateFormatPrefs.timeStyle
        previousTimeZone = DateFormatPrefs.timeZone
        DateFormatPrefs.dateStyle = "ymd"
        DateFormatPrefs.timeStyle = "h24"
        DateFormatPrefs.timeZone = "UTC"
        ActivePerson.memberId = MEMBER_A
    }

    @After
    fun teardown() {
        gates.forEach(Gate::open)
        ActivePerson.memberId = null
        DateFormatPrefs.dateStyle = previousDateStyle
        DateFormatPrefs.timeStyle = previousTimeStyle
        DateFormatPrefs.timeZone = previousTimeZone
        try {
            apis.forEach(FakeApi::assertNoUnmatchedRequests)
        } finally {
            apis.forEach(FakeApi::stop)
        }
    }

    @Test
    fun at839KeepsTheExistingEventDialogAndCloseReturnsToTheCalendar() {
        lateinit var activity: ComponentActivity
        var atCalendar by mutableStateOf(true)
        val api = installCalendar(newApi())
        val repo = api.repository()
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atCalendar) { atCalendar = false }
            if (atCalendar) {
                CalendarScreen(repo, testSession(), {}, today = TODAY)
            } else {
                androidx.compose.material3.Text(OUTSIDE)
            }
        }
        compose.awaitText(SECOND_TITLE)
        awaitCalendarReads(api)
        val readsBeforeSelection = api.requests.size

        compose.onNode(hasText(FIRST_TITLE, substring = false) and isSelectable())
            .assertDoesNotExist()
        compose.onNodeWithText(FIRST_TITLE, substring = false).performClick()

        compose.onAllNodes(isDialog()).assertCountEquals(1)
        assertFirstRealDetail()
        assertEquals("opening a loaded event must not read again", readsBeforeSelection, api.requests.size)
        compose.captureDialog("calendar-adaptive-839-event-dialog")

        // Calling the host dispatcher's onBackPressed() directly in Robolectric bypasses the
        // dialog window's platform Back handling and reaches the destination handler. Use the
        // existing canonical dismissal action here; wide-screen Back behavior is pinned below.
        compose.onNode(
            hasText("Close", substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText(FIRST_TITLE, substring = false).assertExists()
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(OUTSIDE, substring = false).assertDoesNotExist()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(OUTSIDE, substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at840RetainsTheAgendaReplacesTheSameRealDetailAndBackLeavesTheDestination() {
        lateinit var activity: ComponentActivity
        var atCalendar by mutableStateOf(true)
        val api = installCalendar(newApi())
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atCalendar) { atCalendar = false }
            if (atCalendar) {
                CalendarScreen(repo, testSession(), {}, today = TODAY)
            } else {
                androidx.compose.material3.Text(OUTSIDE)
            }
        }
        compose.awaitText(SECOND_TITLE)
        awaitCalendarReads(api)
        val readsBeforeSelection = api.requests.size

        eventRow(FIRST_TITLE).performScrollTo().performClick()

        compose.onAllNodes(isDialog()).assertCountEquals(0)
        eventRow(FIRST_TITLE).assertIsSelected()
        eventRow(SECOND_TITLE).assertIsNotSelected()
        assertFirstRealDetail()
        val listLeft = eventRow(SECOND_TITLE).fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText(FIRST_NOTE, substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("event detail must be right of the retained agenda", detailLeft > listLeft)
        compose.capture("calendar-adaptive-840-event-pane")

        compose.onNodeWithText("Cancel event", substring = false).performClick()
        compose.onNodeWithText("This occurrence", substring = false).assertExists()
        compose.onNodeWithText("Whole series", substring = false).assertExists()
        compose.onNodeWithText("Delete", substring = false).performClick()
        compose.onNodeWithText("Tap again to delete", substring = false).assertExists()
        eventRow(SECOND_TITLE).performClick()

        eventRow(FIRST_TITLE).assertIsNotSelected()
        eventRow(SECOND_TITLE).assertIsSelected()
        compose.onNodeWithText("This occurrence", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Whole series", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Tap again to delete", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Delete", substring = false).assertExists()
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertDoesNotExist()
        assertSecondRealDetail()
        assertEquals("selection and replacement must be GET-free", readsBeforeSelection, api.requests.size)

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(OUTSIDE, substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at1024CapturesTheSelectedEventPane() {
        val api = installCalendar(newApi())
        val repo = api.repository()
        compose.renderScreen(widthDp = 1024, heightDp = 768) {
            CalendarScreen(repo, testSession(), {}, today = TODAY)
        }
        compose.awaitText(SECOND_TITLE)
        awaitCalendarReads(api)
        val readsBeforeSelection = api.requests.size

        eventRow(FIRST_TITLE).performScrollTo().performClick()

        compose.onAllNodes(isDialog()).assertCountEquals(0)
        eventRow(FIRST_TITLE).assertIsSelected()
        eventRow(SECOND_TITLE).assertIsNotSelected()
        assertFirstRealDetail()
        val listLeft = eventRow(SECOND_TITLE).fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText(FIRST_NOTE, substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("event detail must remain right of the agenda at 1024dp", detailLeft > listLeft)
        assertEquals("selecting a loaded event must not read again", readsBeforeSelection, api.requests.size)
        compose.capture("calendar-adaptive-1024-event-pane")
        assertOnlyGets()
    }

    @Test
    fun at840RestoresOnlyTheStableEventIdAndResolvesTheReloadedBody() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val api = installCalendar(newApi())
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme {
                CalendarScreen(repo, testSession(), {}, today = TODAY)
            }
        }
        compose.awaitText(SECOND_TITLE)
        awaitCalendarReads(api)

        eventRow(SECOND_TITLE).performScrollTo().performClick()
        assertSecondRealDetail()
        api.on(eventsPath(), events(firstEvent(), restoredSecondEvent()))
        val readsBeforeRestore = eventReads(api)

        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            eventReads(api) > readsBeforeRestore && compose.countOf(RESTORED_NOTE) > 0
        }
        eventRow(RESTORED_TITLE).assertIsSelected()
        eventRow(FIRST_TITLE).assertIsNotSelected()
        compose.onNodeWithText(RESTORED_NOTE, substring = false).assertExists()
        compose.onNodeWithText(SECOND_NOTE, substring = false).assertDoesNotExist()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertOnlyGets()
    }

    @Test
    fun reminderSourcesStillNavigateWhileSupportedEventsUseTheWidePane() {
        var regimenMember: String? = null
        var treatmentMember: String? = null
        val api = installReminderSources(newApi())
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            RemindersScreen(
                repo,
                testSession(),
                onOpenRegimen = { regimenMember = it },
                onOpenTreatments = { treatmentMember = it },
                todayDate = TODAY,
            )
        }
        compose.awaitText(MEDICATION_SOURCE)
        compose.awaitText(TREATMENT_SOURCE)
        compose.awaitText(REMINDER_TITLE)
        awaitReminderReads(api)
        val readsBeforeActions = api.requests.size

        compose.onNode(hasText(MEDICATION_SOURCE, substring = false) and isSelectable())
            .assertDoesNotExist()
        compose.onNode(hasText(TREATMENT_SOURCE, substring = false) and isSelectable())
            .assertDoesNotExist()
        compose.onNodeWithText(MEDICATION_SOURCE, substring = false).performClick()
        compose.onNodeWithText(TREATMENT_SOURCE, substring = false).performScrollTo().performClick()

        assertEquals(MEMBER_B, regimenMember)
        assertEquals(MEMBER_C, treatmentMember)
        compose.onNodeWithText(SELECT_EVENT, substring = false).assertExists()
        compose.onAllNodes(isDialog()).assertCountEquals(0)

        eventRow(REMINDER_TITLE).performScrollTo().performClick()

        eventRow(REMINDER_TITLE).assertIsSelected()
        compose.onNodeWithText(REMINDER_NOTE, substring = false).assertExists()
        compose.onNodeWithText("When: 2026-09-12", substring = false).assertExists()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertEquals("source navigation and loaded selection must not refetch", readsBeforeActions, api.requests.size)
        assertOnlyGets()
    }

    @Test
    fun directSupplement401HardCutsTheWholeReminderSurfaceAndRetryIsUnselected() {
        val api = installReminderSources(newApi())
            .on(supplementsPath(), "{}", statusCode = 401)
        val gate = gate()
        val repo = repositoryDelayingSupplementFailure(api, gate)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            RemindersScreen(repo, testSession(), todayDate = TODAY)
        }
        await(gate)
        compose.awaitText(REMINDER_TITLE)
        compose.onNode(
            hasText(MEMBER_A_NAME, substring = true) and isSelectable(),
        ).assertExists()

        eventRow(REMINDER_TITLE).performScrollTo().performClick()
        compose.onNodeWithText(REMINDER_NOTE, substring = false).assertExists()
        api.on(supplementsPath(), SUPPLEMENTS)
        api.on(eventsPath(), events(authRetryReminderEvent()))
        gate.open()

        compose.awaitText(AUTH_ERROR_TITLE)
        assertGone(
            REMINDER_TITLE,
            REMINDER_NOTE,
            MEMBER_A_NAME,
            MEMBER_B_NAME,
            TREATMENT_SOURCE,
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        val eventReadsBeforeRetry = eventReads(api)
        val sourceReadsBeforeRetry = supplementReads(api)

        compose.onNodeWithText("Try again", substring = false).performClick()

        compose.waitUntil(20_000) {
            eventReads(api) > eventReadsBeforeRetry &&
                supplementReads(api) > sourceReadsBeforeRetry &&
                compose.countOf(AUTH_RETRY_TITLE) > 0
        }
        assertUnselectedWithoutDetail(AUTH_RETRY_TITLE, AUTH_RETRY_NOTE)
        assertOnlyGets()
    }

    @Test
    fun wrappedNotification403HardCutsTheWholeReminderSurfaceAndRetryIsUnselected() {
        val api = installReminderSources(newApi())
        val gate = gate()
        val notificationCalls = AtomicInteger()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun notifications(familyId: String): List<NotificationOut> {
                if (notificationCalls.incrementAndGet() == 1) {
                    gate.hold()
                    throw IllegalStateException(
                        "wrapped reminder-source rejection",
                        httpRejection(403),
                    )
                }
                return raw.notifications(familyId)
            }
        })
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            RemindersScreen(repo, testSession(), todayDate = TODAY)
        }
        await(gate)
        compose.awaitText(MEDICATION_SOURCE)
        compose.awaitText(TREATMENT_SOURCE)
        compose.awaitText(REMINDER_TITLE)

        eventRow(REMINDER_TITLE).performScrollTo().performClick()
        compose.onNodeWithText(REMINDER_NOTE, substring = false).assertExists()
        api.on(eventsPath(), events(authRetryReminderEvent()))
        gate.open()

        compose.awaitText(AUTH_ERROR_TITLE)
        assertGone(
            REMINDER_TITLE,
            REMINDER_NOTE,
            MEMBER_A_NAME,
            MEMBER_B_NAME,
            MEDICATION_SOURCE,
            TREATMENT_SOURCE,
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        val eventReadsBeforeRetry = eventReads(api)

        compose.onNodeWithText("Try again", substring = false).performClick()

        compose.waitUntil(20_000) {
            eventReads(api) > eventReadsBeforeRetry &&
                notificationCalls.get() >= 2 &&
                compose.countOf(AUTH_RETRY_TITLE) > 0
        }
        assertUnselectedWithoutDetail(AUTH_RETRY_TITLE, AUTH_RETRY_NOTE)
        assertOnlyGets()
    }

    @Test
    fun hidingOccurrenceOnlyRowsClearsTheirSelectionAndDetail() {
        val api = installReminderSources(newApi(), events(occurrenceOnlyEvent()))
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            RemindersScreen(repo, testSession(), todayDate = TODAY)
        }
        awaitReminderReads(api)
        compose.onNodeWithText(OCCURRENCE_ONLY_TITLE, substring = false).assertDoesNotExist()

        compose.onNodeWithText("View reminder occurrences", substring = false)
            .performScrollTo()
            .performClick()
        compose.awaitText(OCCURRENCE_ONLY_TITLE)
        eventRow(OCCURRENCE_ONLY_TITLE).performScrollTo().performClick()
        eventRow(OCCURRENCE_ONLY_TITLE).assertIsSelected()
        compose.onNodeWithText(OCCURRENCE_ONLY_NOTE, substring = false).assertExists()

        compose.onNodeWithText("Hide occurrences", substring = false)
            .performScrollTo()
            .performClick()

        compose.onNodeWithText(OCCURRENCE_ONLY_TITLE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(OCCURRENCE_ONLY_NOTE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SELECT_EVENT, substring = false).assertExists()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertOnlyGets()
    }

    @Test
    fun selectedDayMonthWindowAndMemberFilterClearEventSelectionAndPendingDayState() {
        val api = installCalendar(newApi())
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            CalendarScreen(repo, testSession(), {}, today = TODAY)
        }
        compose.awaitText(FOURTH_TITLE)

        compose.onNodeWithText("Month view", substring = false).performClick()
        compose.awaitText(fmtCalendarHeading("2026-09-01"))
        compose.onNodeWithTag("date-2026-09-12").performScrollTo().performClick()
        compose.onNode(hasText(FIRST_TITLE, substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertExists()
        compose.onNodeWithTag("date-2026-09-12").performScrollTo().performClick()
        compose.onNode(hasText(fmtDayHeading("2026-09-12", includeYear = true), substring = false) and hasAnyAncestor(isDialog()))
            .assertExists()
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertDoesNotExist()
        compose.onNode(
            hasText(FOURTH_TITLE, substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText(FOURTH_NOTE, substring = false).assertExists()

        compose.onNodeWithTag("date-2026-09-12").performScrollTo().performClick()
        compose.onNode(hasText(FIRST_TITLE, substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertExists()

        compose.onNodeWithContentDescription("Next month").performScrollTo().performClick()

        compose.awaitText(fmtCalendarHeading("2026-10-01"))
        compose.onNodeWithText(FIRST_TITLE, substring = false).assertExists()
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SELECT_EVENT, substring = false).assertExists()

        compose.onNodeWithText("Agenda view", substring = false).performClick()
        eventRow(FIRST_TITLE).performScrollTo().performClick()
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertExists()
        // The filter now rides the header's `below` slot, above the agenda — always
        // visible, never scrolled to.
        compose.onNodeWithText("Calendar options", substring = false).performClick()
        compose.onNode(hasText(MEMBER_B_NAME, substring = false) and isSelectable())
            .performClick()

        compose.waitUntil(5_000) { compose.countOf(FIRST_TITLE) == 0 }
        eventRow(SECOND_TITLE).assertIsNotSelected()
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SELECT_EVENT, substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun repositoryAccountAndFamilyChangesHardCutSelectionBeforeDelayedReplacement() {
        val originalApi = installCalendar(newApi())
        val replacementApi = installCalendar(
            newApi(),
            rows = events(boundaryEvent(REPOSITORY_ID, REPOSITORY_TITLE, REPOSITORY_NOTE)),
            delayMs = OWNER_DELAY_MS,
        )
        var repo by mutableStateOf(originalApi.repository())
        var session by mutableStateOf(testSession())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            CalendarScreen(repo, session, {}, today = TODAY)
        }
        compose.awaitText(SECOND_TITLE)
        eventRow(FIRST_TITLE).performClick()
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertExists()

        compose.runOnIdle { repo = replacementApi.repository() }

        assertGone(FIRST_TITLE, SECOND_TITLE, FIRST_NOTE, SECOND_NOTE)
        compose.awaitText(REPOSITORY_TITLE)
        assertUnselectedWithoutDetail(REPOSITORY_TITLE, REPOSITORY_NOTE)

        eventRow(REPOSITORY_TITLE).performClick()
        compose.onNodeWithText(REPOSITORY_NOTE, substring = false).assertExists()
        installCalendar(
            replacementApi,
            rows = events(boundaryEvent(ACCOUNT_ID, ACCOUNT_TITLE, ACCOUNT_NOTE)),
            delayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle {
            session = session.copy(me = session.me.copy(id = "calendar-account-2"))
        }

        assertGone(REPOSITORY_TITLE, REPOSITORY_NOTE)
        compose.awaitText(ACCOUNT_TITLE)
        assertUnselectedWithoutDetail(ACCOUNT_TITLE, ACCOUNT_NOTE)

        eventRow(ACCOUNT_TITLE).performClick()
        compose.onNodeWithText(ACCOUNT_NOTE, substring = false).assertExists()
        installCalendar(
            replacementApi,
            familyId = SECOND_FAMILY_ID,
            rows = events(boundaryEvent(FAMILY_EVENT_ID, FAMILY_TITLE, FAMILY_NOTE)),
            delayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle { session = session.copy(activeFamilyId = SECOND_FAMILY_ID) }

        assertGone(ACCOUNT_TITLE, ACCOUNT_NOTE)
        compose.awaitText(FAMILY_TITLE)
        assertUnselectedWithoutDetail(FAMILY_TITLE, FAMILY_NOTE)
        assertOnlyGets()
    }

    @Test
    fun activePersonMemberIdChangeHardCutsSelectionBeforeDelayedReplacement() {
        val api = installCalendar(newApi())
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            CalendarScreen(repo, testSession(), {}, today = TODAY)
        }
        compose.awaitText(SECOND_TITLE)
        eventRow(FIRST_TITLE).performClick()
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertExists()
        installCalendar(
            api,
            rows = events(
                boundaryEvent(
                    ACTIVE_PERSON_ID,
                    ACTIVE_PERSON_TITLE,
                    ACTIVE_PERSON_NOTE,
                    MEMBER_B,
                ),
            ),
            delayMs = OWNER_DELAY_MS,
        )

        compose.runOnIdle { ActivePerson.memberId = MEMBER_B }

        assertGone(FIRST_TITLE, SECOND_TITLE, FIRST_NOTE, SECOND_NOTE)
        compose.awaitText(ACTIVE_PERSON_TITLE)
        assertUnselectedWithoutDetail(ACTIVE_PERSON_TITLE, ACTIVE_PERSON_NOTE)
        assertTrue("active-person identity must start a fresh event read", eventReads(api) >= 2)
        assertOnlyGets()
    }

    @Test
    fun personRoleAndEffectiveEditChangesDisposeSelectionEditorDraftAndArmedDelete() {
        val api = installCalendar(newApi())
        val repo = api.repository()
        var session by mutableStateOf(testSession(role = "owner"))
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            CalendarScreen(repo, session, {}, today = TODAY)
        }
        compose.awaitText(SECOND_TITLE)

        eventRow(FIRST_TITLE).performClick()
        compose.onNodeWithText("Edit", substring = false).performClick()
        compose.onNodeWithText("Notes (optional)", substring = false)
            .performTextReplacement(PERSON_DRAFT)
        installCalendar(
            api,
            rows = events(boundaryEvent(PERSON_EVENT_ID, PERSON_TITLE, PERSON_NOTE, MEMBER_B)),
            delayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle { session = session.copy(selfMemberId = MEMBER_B) }

        assertGone(FIRST_TITLE, SECOND_TITLE, FIRST_NOTE, PERSON_DRAFT, "Edit event")
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.awaitText(PERSON_TITLE)
        assertUnselectedWithoutDetail(PERSON_TITLE, PERSON_NOTE)

        eventRow(PERSON_TITLE).performClick()
        compose.onNodeWithText("Edit", substring = false).performClick()
        compose.onNodeWithText("Notes (optional)", substring = false)
            .performTextReplacement(ROLE_DRAFT)
        installCalendar(
            api,
            rows = events(boundaryEvent(ROLE_EVENT_ID, ROLE_TITLE, ROLE_NOTE, MEMBER_B)),
            delayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle { session = session.copy(role = "admin") }

        assertGone(PERSON_TITLE, PERSON_NOTE, ROLE_DRAFT, "Edit event")
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.awaitText(ROLE_TITLE)
        assertUnselectedWithoutDetail(ROLE_TITLE, ROLE_NOTE)

        eventRow(ROLE_TITLE).performClick()
        compose.onNodeWithText("Delete", substring = false).performClick()
        compose.onNodeWithText("Tap again to delete", substring = false).assertExists()
        installCalendar(
            api,
            rows = events(boundaryEvent(VIEWER_EVENT_ID, VIEWER_TITLE, VIEWER_NOTE, MEMBER_B)),
            delayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle { session = session.copy(role = "viewer") }

        assertGone(ROLE_TITLE, ROLE_NOTE, "Tap again to delete")
        compose.awaitText(VIEWER_TITLE)
        assertUnselectedWithoutDetail(VIEWER_TITLE, VIEWER_NOTE)
        eventRow(VIEWER_TITLE).performClick()
        compose.onNodeWithText(VIEWER_NOTE, substring = false).assertExists()
        compose.onNodeWithText("Edit", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Delete", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Reschedule", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Cancel event", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Add an event", substring = false).assertDoesNotExist()
        assertOnlyGets()
    }

    @Test
    fun successfulEditTargetsTheSelectedEventAndClearsSelectionAfterReload() {
        val api = installCalendar(newApi())
        api.onMethod(eventPath(SECOND_ID), "PATCH", updatedSecondEvent())
        val repo = api.repository()
        var changed = 0
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            CalendarScreen(
                repo,
                testSession(),
                onOpenReminders = {},
                onChanged = { changed++ },
                today = TODAY,
            )
        }
        compose.awaitText(SECOND_TITLE)

        eventRow(SECOND_TITLE).performClick()
        compose.onNodeWithText("Edit", substring = false).performClick()

        eventRow(SECOND_TITLE).assertIsNotSelected()
        compose.onNodeWithText("Notes (optional)", substring = false)
            .performTextReplacement(UPDATED_NOTE)
        api.on(eventsPath(), events(firstEvent(), updatedSecondEvent()))
        compose.onNode(hasText("Save", substring = false) and hasAnyAncestor(isDialog()))
            .performClick()

        compose.waitUntil(20_000) {
            patchCount(api, SECOND_ID) == 1 && eventReads(api) >= 2 && changed == 1
        }
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        eventRow(SECOND_TITLE).assertIsNotSelected()
        compose.onNodeWithText(UPDATED_NOTE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SELECT_EVENT, substring = false).assertExists()
        val write = api.requestBodies.single { (method, path, _) ->
            method == "PATCH" && path == eventPath(SECOND_ID)
        }
        val body = JsonParser.parseString(write.third).asJsonObject
        assertEquals(SECOND_TITLE, body["title"].asString)
        assertEquals(MEMBER_B, body["member_id"].asString)
        assertEquals(UPDATED_NOTE, body["notes"].asString)
        assertEquals(0, patchCount(api, FIRST_ID))
        assertOnlyGetsExcept("PATCH", eventPath(SECOND_ID))
    }

    @Test
    fun delayedDeleteUsesTheSelectedIdAndCannotClearAReplacementSelection() {
        val api = installCalendar(newApi())
            .onMethod(
                eventPath(SECOND_ID),
                "DELETE",
                "",
                statusCode = 204,
                bodyDelayMs = PENDING_WRITE_DELAY_MS,
            )
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            CalendarScreen(repo, testSession(), {}, today = TODAY)
        }
        compose.awaitText(SECOND_TITLE)

        eventRow(SECOND_TITLE).performClick()
        compose.onNodeWithText("Delete", substring = false).performClick()
        compose.onNodeWithText("Tap again to delete", substring = false).assertExists()
        api.on(eventsPath(), events(firstEvent()))
        compose.onNodeWithText("Tap again to delete", substring = false).performClick()
        compose.waitUntil(5_000) { deleteCount(api, SECOND_ID) == 1 }

        eventRow(FIRST_TITLE).performClick()
        eventRow(FIRST_TITLE).assertIsSelected()
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertExists()

        compose.waitUntil(20_000) {
            deleteCount(api, SECOND_ID) == 1 && eventReads(api) >= 2 &&
                compose.countOf(SECOND_TITLE) == 0
        }
        eventRow(FIRST_TITLE).assertIsSelected()
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertExists()
        compose.onNodeWithText(SECOND_NOTE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SELECT_EVENT, substring = false).assertDoesNotExist()
        assertEquals(0, deleteCount(api, FIRST_ID))
        assertEquals(
            listOf(""),
            api.requestBodies.filter { (method, path, _) ->
                method == "DELETE" && path == eventPath(SECOND_ID)
            }.map { it.third },
        )
        assertOnlyGetsExcept("DELETE", eventPath(SECOND_ID))
    }

    @Test
    fun lateNonCancellableWriteSuccessCannotPublishAcrossAnAccountBoundary() {
        assertLateWriteCannotPublish(failure = null)
    }

    @Test
    fun lateNonCancellableWriteFailureCannotPublishAcrossAnAccountBoundary() {
        assertLateWriteCannotPublish(failure = IllegalStateException(LATE_WRITE_ERROR))
    }

    @Test
    fun directEvents401HardCutsBothPanesAndRetryRevalidatesUnselected() {
        val initialApi = installCalendar(newApi())
        val rejectedApi = newApi()
            .on(eventsPath(), "{}", statusCode = 401)
            .on(membersPath(), MEMBERS)
            .on(usagePath(), USAGE)
            // RegimenDisplayOwner reads the regimen for every calendar render, rejected or not.
            .on(supplementsPath(), "[]")
        var repo by mutableStateOf(initialApi.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            CalendarScreen(repo, testSession(), {}, today = TODAY)
        }
        compose.awaitText(SECOND_TITLE)
        eventRow(SECOND_TITLE).performClick()
        compose.onNodeWithText(SECOND_NOTE, substring = false).assertExists()

        compose.runOnIdle { repo = rejectedApi.repository() }

        assertGone(FIRST_TITLE, SECOND_TITLE, FIRST_NOTE, SECOND_NOTE)
        compose.awaitText(AUTH_ERROR_TITLE)
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        val readsBeforeRetry = eventReads(rejectedApi)
        rejectedApi.on(
            eventsPath(),
            events(boundaryEvent(AUTH_RETRY_ID, AUTH_RETRY_TITLE, AUTH_RETRY_NOTE)),
        )

        compose.onNodeWithText("Try again", substring = false).performClick()

        compose.waitUntil(20_000) {
            eventReads(rejectedApi) > readsBeforeRetry && compose.countOf(AUTH_RETRY_TITLE) > 0
        }
        assertUnselectedWithoutDetail(AUTH_RETRY_TITLE, AUTH_RETRY_NOTE)
        assertOnlyGets()
    }

    @Test
    fun wrappedDelete403HardCutsBothPanesAndRetryRevalidatesWithoutReplayingTheWrite() {
        val api = installCalendar(newApi())
        val repo = api.repository()
        val raw = repo.rawApi
        val deleteCalls = AtomicInteger()
        repo.rebindApi(object : ApiService by raw {
            override suspend fun deleteEvent(familyId: String, eventId: String) {
                deleteCalls.incrementAndGet()
                throw IllegalStateException("wrapped calendar rejection", httpRejection(403))
            }
        })
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            CalendarScreen(repo, testSession(), {}, today = TODAY)
        }
        compose.awaitText(SECOND_TITLE)

        eventRow(SECOND_TITLE).performClick()
        compose.onNodeWithText("Delete", substring = false).performClick()
        compose.onNodeWithText("Tap again to delete", substring = false).performClick()

        compose.waitUntil(5_000) {
            deleteCalls.get() == 1 && compose.countOf(AUTH_ERROR_TITLE) > 0
        }
        compose.onNodeWithText(AUTH_ERROR_TITLE, substring = false).assertExists()
        assertGone(FIRST_TITLE, SECOND_TITLE, FIRST_NOTE, SECOND_NOTE, "Tap again to delete")
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        val readsBeforeRetry = eventReads(api)
        api.on(eventsPath(), events(boundaryEvent(AUTH_RETRY_ID, AUTH_RETRY_TITLE, AUTH_RETRY_NOTE)))

        compose.onNodeWithText("Try again", substring = false).performClick()

        compose.waitUntil(20_000) {
            eventReads(api) > readsBeforeRetry && compose.countOf(AUTH_RETRY_TITLE) > 0
        }
        assertUnselectedWithoutDetail(AUTH_RETRY_TITLE, AUTH_RETRY_NOTE)
        assertEquals("screen retry must not replay the rejected delete", 1, deleteCalls.get())
        assertOnlyGets()
    }

    @Test
    fun lateNonCancellableOldAccountResponseCannotOverwriteOrReopenTheNewIncarnation() {
        val api = installCalendar(newApi(), rows = events(boundaryEvent(RETURNED_A_ID, RETURNED_A_TITLE, RETURNED_A_NOTE)))
        val gate = gate()
        val repo = repositoryHoldingFirstEventRead(api, gate)
        var session by mutableStateOf(testSession())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            CalendarScreen(repo, session, {}, today = TODAY)
        }
        await(gate)

        api.on(eventsPath(), events(boundaryEvent(LATE_B_ID, LATE_B_TITLE, LATE_B_NOTE)))
        compose.runOnIdle { session = session.copy(me = session.me.copy(id = "calendar-account-b")) }
        compose.awaitText(LATE_B_TITLE)
        assertUnselectedWithoutDetail(LATE_B_TITLE, LATE_B_NOTE)

        api.on(eventsPath(), events(boundaryEvent(RETURNED_A_ID, RETURNED_A_TITLE, RETURNED_A_NOTE)))
        compose.runOnIdle { session = session.copy(me = session.me.copy(id = "user-1")) }
        compose.awaitText(RETURNED_A_TITLE)
        eventRow(RETURNED_A_TITLE).performClick()
        compose.onNodeWithText(RETURNED_A_NOTE, substring = false).assertExists()

        gate.open()
        compose.waitUntil(5_000) { gate.exited.isCompleted }
        compose.waitForIdle()

        eventRow(RETURNED_A_TITLE).assertIsSelected()
        compose.onNodeWithText(RETURNED_A_NOTE, substring = false).assertExists()
        assertGone(OLD_A_TITLE, OLD_A_NOTE, LATE_B_TITLE, LATE_B_NOTE)
        assertTrue("A -> B -> A must create three event-read generations", gate.calls.get() >= 3)
        assertOnlyGets()
    }

    private fun assertFirstRealDetail() {
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertExists()
        compose.onNodeWithText("When: 2026-09-12 10:30", substring = false).assertExists()
        compose.onNodeWithText("Where: North clinic", substring = false).assertExists()
        compose.onNodeWithText("Repeats: every month, until 2026-12-31", substring = false)
            .assertExists()
        compose.onNodeWithText("Reminder: 2 day(s) before", substring = false).assertExists()
    }

    private fun assertSecondRealDetail() {
        compose.onNodeWithText(SECOND_NOTE, substring = false).assertExists()
        compose.onNodeWithText("When: 2026-09-12 14:15", substring = false).assertExists()
        compose.onNodeWithText("Where: West hospital", substring = false).assertExists()
        compose.onNodeWithText("Reminder: 1 day(s) before", substring = false).assertExists()
    }

    private fun assertLateWriteCannotPublish(failure: Throwable?) {
        val api = installCalendar(newApi())
        val gate = gate()
        val repo = api.repository()
        val raw = repo.rawApi
        val deleteCalls = AtomicInteger()
        val deleteTarget = AtomicReference<Pair<String, String>?>(null)
        repo.rebindApi(object : ApiService by raw {
            override suspend fun deleteEvent(familyId: String, eventId: String) {
                deleteTarget.set(familyId to eventId)
                deleteCalls.incrementAndGet()
                gate.hold()
                failure?.let { throw it }
            }
        })
        var session by mutableStateOf(testSession())
        var changed = 0
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            CalendarScreen(
                repo,
                session,
                onOpenReminders = {},
                onChanged = { changed++ },
                today = TODAY,
            )
        }
        compose.awaitText(SECOND_TITLE)

        eventRow(SECOND_TITLE).performClick()
        compose.onNodeWithText("Delete", substring = false).performClick()
        compose.onNodeWithText("Tap again to delete", substring = false).performClick()
        await(gate)
        installCalendar(
            api,
            rows = events(boundaryEvent(LATE_WRITE_ID, LATE_WRITE_TITLE, LATE_WRITE_NOTE)),
            delayMs = OWNER_DELAY_MS,
        )

        compose.runOnIdle {
            session = session.copy(me = session.me.copy(id = "calendar-write-account-2"))
        }

        assertGone(FIRST_TITLE, SECOND_TITLE, FIRST_NOTE, SECOND_NOTE, "Tap again to delete")
        compose.awaitText(LATE_WRITE_TITLE)
        eventRow(LATE_WRITE_TITLE).performClick()
        compose.onNodeWithText(LATE_WRITE_NOTE, substring = false).assertExists()
        val currentEventReads = eventReads(api)
        gate.open()
        compose.waitUntil(5_000) { gate.exited.isCompleted }
        compose.waitForIdle()

        eventRow(LATE_WRITE_TITLE).assertIsSelected()
        compose.onNodeWithText(LATE_WRITE_NOTE, substring = false).assertExists()
        compose.onNodeWithText(LATE_WRITE_ERROR, substring = true).assertDoesNotExist()
        compose.onNodeWithText("Could not save this event. Try again.", substring = false)
            .assertDoesNotExist()
        assertEquals("the disposed write must not notify app-global views", 0, changed)
        assertEquals(
            "the disposed write must not refresh the new account",
            currentEventReads,
            eventReads(api),
        )
        assertEquals(1, deleteCalls.get())
        assertEquals(FAMILY_ID to SECOND_ID, deleteTarget.get())
        assertOnlyGets()
    }

    private fun eventRow(title: String) = compose.onNode(
        hasText(title, substring = false) and isSelectable(),
    )

    private fun assertUnselectedWithoutDetail(title: String, note: String) {
        eventRow(title).assertIsNotSelected()
        compose.onNodeWithText(note, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SELECT_EVENT, substring = false).assertExists()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
    }

    private fun assertGone(vararg values: String) {
        values.forEach { value ->
            compose.onAllNodesWithText(value, substring = true, useUnmergedTree = true)
                .assertCountEquals(0)
        }
    }

    private fun newApi() = FakeApi().strict().also { apis += it }

    private fun installCalendar(
        api: FakeApi,
        familyId: String = FAMILY_ID,
        rows: String = baseEvents(),
        delayMs: Long = 0,
    ) = api
        .on(eventsPath(familyId), rows, bodyDelayMs = delayMs)
        .on(membersPath(familyId), MEMBERS, bodyDelayMs = delayMs)
        .on(usagePath(familyId), USAGE, bodyDelayMs = delayMs)
        // RegimenDisplayOwner reads the regimen for every calendar render; an empty list is the
        // neutral answer. installReminderSources overrides it with the reminder fixture.
        .on(supplementsPath(familyId), "[]")

    private fun installReminderSources(
        api: FakeApi,
        rows: String = events(reminderEvent()),
    ): FakeApi = installCalendar(
        api,
        rows = rows,
    )
        .on(supplementsPath(), SUPPLEMENTS)
        .on(treatmentsPath(), TREATMENTS)
        .on(notificationsPath(), NOTIFICATIONS)

    private fun awaitCalendarReads(api: FakeApi, familyId: String = FAMILY_ID) {
        compose.waitUntil(20_000) {
            eventReads(api, familyId) >= 1 &&
                api.requests.count { it == "GET ${membersPath(familyId)}" } >= 1 &&
                api.requests.count { it == "GET ${usagePath(familyId)}" } >= 1
        }
    }

    private fun awaitReminderReads(api: FakeApi) {
        awaitCalendarReads(api)
        compose.waitUntil(20_000) {
            api.requests.count { it == "GET ${supplementsPath()}" } >= 1 &&
                api.requests.count { it == "GET ${treatmentsPath()}" } >= 1 &&
                api.requests.count { it == "GET ${notificationsPath()}" } >= 1
        }
    }

    private fun assertOnlyGets() {
        val nonGets = apis.flatMap { api -> api.requests.filterNot { it.startsWith("GET ") } }
        assertTrue("expected GET-only interactions, found $nonGets", nonGets.isEmpty())
    }

    private fun assertOnlyGetsExcept(method: String, path: String) {
        val writes = apis.flatMap { api -> api.requests.filterNot { it.startsWith("GET ") } }
        assertEquals(listOf("$method $path"), writes)
    }

    private fun repositoryHoldingFirstEventRead(api: FakeApi, gate: Gate): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun events(
                familyId: String,
                memberId: String?,
                start: String?,
                end: String?,
                limit: Int?,
                viewerTz: String?,
            ): List<EventOut> {
                return if (gate.calls.incrementAndGet() == 1) {
                    gate.hold()
                    listOf(
                        EventOut(
                            id = RETURNED_A_ID,
                            member_id = MEMBER_A,
                            event_type = "appointment",
                            scheduled_for = "2026-09-12",
                            scheduled_time = "09:00",
                            status = "scheduled",
                            reminder_days_before = 2,
                            title = OLD_A_TITLE,
                            notes = OLD_A_NOTE,
                            location = "Old account clinic",
                        ),
                    )
                } else {
                    raw.events(familyId, memberId, start, end, limit, viewerTz)
                }
            }
        })
        return repo
    }

    private fun repositoryDelayingSupplementFailure(
        api: FakeApi,
        gate: Gate,
    ): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun supplements(
                familyId: String,
                memberId: String?,
                includeInactive: Boolean,
                kind: String?,
            ): List<SupplementOut> = try {
                raw.supplements(familyId, memberId, includeInactive, kind)
            } catch (error: Exception) {
                gate.hold()
                throw error
            }
        })
        return repo
    }

    private fun await(gate: Gate) {
        compose.waitUntil(5_000) { gate.entered.isCompleted }
    }

    private fun gate() = Gate().also { gates += it }

    private class Gate {
        val entered = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        val exited = CompletableDeferred<Unit>()
        val calls = AtomicInteger()

        suspend fun hold() = withContext(NonCancellable) {
            entered.complete(Unit)
            release.await()
            exited.complete(Unit)
        }

        fun open() {
            release.complete(Unit)
        }
    }

    private fun eventReads(api: FakeApi, familyId: String = FAMILY_ID) =
        api.requests.count { it == "GET ${eventsPath(familyId)}" }

    private fun patchCount(api: FakeApi, id: String) =
        api.requests.count { it == "PATCH ${eventPath(id)}" }

    private fun deleteCount(api: FakeApi, id: String) =
        api.requests.count { it == "DELETE ${eventPath(id)}" }

    private fun supplementReads(api: FakeApi, familyId: String = FAMILY_ID) =
        api.requests.count { it == "GET ${supplementsPath(familyId)}" }

    private fun eventsPath(familyId: String = FAMILY_ID) = "families/$familyId/events"
    private fun membersPath(familyId: String = FAMILY_ID) = "families/$familyId/members"
    private fun usagePath(familyId: String = FAMILY_ID) = "families/$familyId/usage"
    private fun supplementsPath(familyId: String = FAMILY_ID) = "families/$familyId/supplements"
    private fun treatmentsPath(familyId: String = FAMILY_ID) = "families/$familyId/treatment-cycles"
    private fun notificationsPath(familyId: String = FAMILY_ID) = "families/$familyId/notifications"
    private fun eventPath(id: String, familyId: String = FAMILY_ID) =
        "families/$familyId/events/$id"

    private fun baseEvents() = events(firstEvent(), secondEvent(), thirdEvent(), fourthEvent())

    private fun events(vararg rows: String) = rows.joinToString(",", "[", "]")

    private fun firstEvent() = eventJson(
        id = FIRST_ID,
        memberId = MEMBER_A,
        title = FIRST_TITLE,
        note = FIRST_NOTE,
        location = "North clinic",
        time = "10:30",
        reminderDays = 2,
        recurrenceInterval = 1,
        recurrenceUnit = "month",
        recurrenceUntil = "2026-12-31",
    )

    private fun secondEvent() = eventJson(
        id = SECOND_ID,
        memberId = MEMBER_B,
        title = SECOND_TITLE,
        note = SECOND_NOTE,
        location = "West hospital",
        time = "14:15",
        reminderDays = 1,
        eventType = "test",
    )

    private fun thirdEvent() = eventJson(
        id = THIRD_ID,
        memberId = MEMBER_A,
        title = THIRD_TITLE,
        note = "Third event note",
        location = "South clinic",
        time = "16:00",
    )

    private fun fourthEvent() = eventJson(
        id = FOURTH_ID,
        memberId = MEMBER_A,
        title = FOURTH_TITLE,
        note = FOURTH_NOTE,
        location = "East clinic",
        time = "17:00",
    )

    private fun restoredSecondEvent() = eventJson(
        id = SECOND_ID,
        memberId = MEMBER_B,
        title = RESTORED_TITLE,
        note = RESTORED_NOTE,
        location = "Restored hospital",
        time = "14:15",
        reminderDays = 1,
        eventType = "test",
    )

    private fun updatedSecondEvent() = eventJson(
        id = SECOND_ID,
        memberId = MEMBER_B,
        title = SECOND_TITLE,
        note = UPDATED_NOTE,
        location = "West hospital",
        time = "14:15",
        reminderDays = 1,
        eventType = "test",
    )

    private fun reminderEvent() = eventJson(
        id = REMINDER_ID,
        memberId = MEMBER_A,
        title = REMINDER_TITLE,
        note = REMINDER_NOTE,
        location = "Home cuff",
        time = null,
        reminderDays = 0,
        eventType = "measurement",
        recurrenceInterval = 1,
        recurrenceUnit = "day",
        metricType = "blood_pressure",
    )

    private fun authRetryReminderEvent() = eventJson(
        id = AUTH_RETRY_ID,
        memberId = MEMBER_A,
        title = AUTH_RETRY_TITLE,
        note = AUTH_RETRY_NOTE,
        location = "Revalidated home routine",
        time = null,
        reminderDays = 0,
        eventType = "measurement",
        recurrenceInterval = 1,
        recurrenceUnit = "day",
        metricType = "blood_pressure",
    )

    private fun occurrenceOnlyEvent() = eventJson(
        id = OCCURRENCE_ONLY_ID,
        memberId = MEMBER_A,
        title = OCCURRENCE_ONLY_TITLE,
        note = OCCURRENCE_ONLY_NOTE,
        location = "Private journal",
        time = "19:30",
        reminderDays = 0,
        eventType = "journal",
        recurrenceInterval = 1,
        recurrenceUnit = "day",
    )

    private fun boundaryEvent(
        id: String,
        title: String,
        note: String,
        memberId: String = MEMBER_A,
    ) = eventJson(
        id = id,
        memberId = memberId,
        title = title,
        note = note,
        location = "Boundary clinic",
        time = "11:00",
    )

    private fun eventJson(
        id: String,
        memberId: String,
        title: String,
        note: String,
        location: String,
        time: String?,
        reminderDays: Int = 7,
        eventType: String = "appointment",
        recurrenceInterval: Int? = null,
        recurrenceUnit: String? = null,
        recurrenceUntil: String? = null,
        metricType: String? = null,
    ): String = """{
        "id":"$id",
        "member_id":"$memberId",
        "record_id":null,
        "event_type":"$eventType",
        "scheduled_for":"2026-09-12",
        "scheduled_time":${time?.let { "\"$it\"" } ?: "null"},
        "status":"scheduled",
        "completed_on":null,
        "recurrence_interval":${recurrenceInterval ?: "null"},
        "recurrence_unit":${recurrenceUnit?.let { "\"$it\"" } ?: "null"},
        "recurrence_weekdays":null,
        "recurrence_until":${recurrenceUntil?.let { "\"$it\"" } ?: "null"},
        "recurrence_count":null,
        "reminder_days_before":$reminderDays,
        "title":"$title",
        "notes":"$note",
        "location":"$location",
        "metric_type":${metricType?.let { "\"$it\"" } ?: "null"},
        "custom_metric":null,
        "questionnaire_key":null,
        "created_at":"2026-09-01T10:00:00Z"
    }""".trimIndent()

    private fun httpRejection(code: Int) = HttpException(
        Response.error<Unit>(code, "{}".toResponseBody()),
    )

    private companion object {
        val TODAY: LocalDate = LocalDate.parse("2026-09-09")
        const val SECOND_FAMILY_ID = "fam-calendar-2"
        const val MEMBER_A = "mem-1"
        const val MEMBER_A_NAME = "Robert Example"
        const val MEMBER_B = "mem-2"
        const val MEMBER_B_NAME = "Maya Example"
        const val MEMBER_C = "mem-3"
        const val FIRST_ID = "event-alpha"
        const val SECOND_ID = "event-beta"
        const val THIRD_ID = "event-gamma"
        const val FOURTH_ID = "event-delta"
        const val FIRST_TITLE = "Cardiology review"
        const val SECOND_TITLE = "Renal blood panel"
        const val THIRD_TITLE = "Vaccination visit"
        const val FOURTH_TITLE = "Dental assessment"
        const val FIRST_NOTE = "Bring the home blood-pressure diary."
        const val SECOND_NOTE = "Fasting sample and medication review."
        const val FOURTH_NOTE = "Fourth event note"
        const val RESTORED_TITLE = "Restored renal blood panel"
        const val RESTORED_NOTE = "Restored body for the same stable event id."
        const val UPDATED_NOTE = "Updated note for the selected renal event."
        const val SELECT_EVENT = "Select an event"
        const val OUTSIDE = "Outside calendar"
        const val OWNER_DELAY_MS = 350L
        const val PENDING_WRITE_DELAY_MS = 1_500L
        const val PERSON_DRAFT = "Draft owned by the first self member"
        const val ROLE_DRAFT = "Draft owned by the owner role"
        const val REPOSITORY_ID = "event-repository"
        const val REPOSITORY_TITLE = "Repository calendar event"
        const val REPOSITORY_NOTE = "Repository-owned event detail"
        const val ACCOUNT_ID = "event-account"
        const val ACCOUNT_TITLE = "Account calendar event"
        const val ACCOUNT_NOTE = "Account-owned event detail"
        const val FAMILY_EVENT_ID = "event-family"
        const val FAMILY_TITLE = "Family calendar event"
        const val FAMILY_NOTE = "Family-owned event detail"
        const val PERSON_EVENT_ID = "event-person"
        const val PERSON_TITLE = "Person boundary event"
        const val PERSON_NOTE = "Person-owned event detail"
        const val ROLE_EVENT_ID = "event-role"
        const val ROLE_TITLE = "Role boundary event"
        const val ROLE_NOTE = "Role-owned event detail"
        const val VIEWER_EVENT_ID = "event-viewer"
        const val VIEWER_TITLE = "Viewer calendar event"
        const val VIEWER_NOTE = "Viewer-safe event detail"
        const val AUTH_ERROR_TITLE = "Could not load calendar"
        const val AUTH_RETRY_ID = "event-auth-retry"
        const val AUTH_RETRY_TITLE = "Revalidated calendar event"
        const val AUTH_RETRY_NOTE = "Detail available only after a fresh read"
        const val REMINDER_ID = "event-reminder"
        const val REMINDER_TITLE = "Blood pressure reminder"
        const val REMINDER_NOTE = "Use the seated home reading routine."
        const val OCCURRENCE_ONLY_ID = "event-journal-occurrence"
        const val OCCURRENCE_ONLY_TITLE = "Evening journal occurrence"
        const val OCCURRENCE_ONLY_NOTE = "This event exists only in the occurrence list."
        const val MEDICATION_SOURCE = "Metformin"
        const val TREATMENT_SOURCE = "Infusion course"
        const val OLD_A_TITLE = "Obsolete account response"
        const val OLD_A_NOTE = "This late body must never return"
        const val LATE_B_ID = "event-account-b"
        const val LATE_B_TITLE = "Replacement account event"
        const val LATE_B_NOTE = "Replacement account detail"
        const val RETURNED_A_ID = "event-returned-a"
        const val RETURNED_A_TITLE = "Current account event"
        const val RETURNED_A_NOTE = "Current account detail"
        const val ACTIVE_PERSON_ID = "event-active-person"
        const val ACTIVE_PERSON_TITLE = "Active person calendar event"
        const val ACTIVE_PERSON_NOTE = "Detail owned by the selected person"
        const val LATE_WRITE_ID = "event-write-replacement"
        const val LATE_WRITE_TITLE = "Current write-boundary event"
        const val LATE_WRITE_NOTE = "The disposed mutation cannot replace this detail"
        const val LATE_WRITE_ERROR = "late write failure from the disposed account"
        const val MEMBERS = """[
            {"id":"mem-1","display_name":"Robert Example","relationship_label":"Self","is_self":true,"user_id":"user-1","sex":"male","birth_year":1980},
            {"id":"mem-2","display_name":"Maya Example","relationship_label":"Partner","is_self":false,"user_id":"user-2","sex":"female","birth_year":1982},
            {"id":"mem-3","display_name":"Noah Example","relationship_label":"Child","is_self":false,"user_id":null,"sex":"male","birth_year":2010}
        ]"""
        const val USAGE = """{"hide_past_reminders":false}"""
        const val SUPPLEMENTS = """[
            {"id":"dose-1","member_id":"mem-2","kind":"medication","name":"Metformin","active":true,"course_complete":false,"frequency":"twice_daily","reminder_times":["08:00","20:00"],"reminder_event_id":"dose-event"}
        ]"""
        const val TREATMENTS = """[
            {"id":"treatment-1","member_id":"mem-3","regimen":"Infusion course","started_on":"2026-08-01","cycle_length_days":21,"status":"active","reminders_event_id":"treatment-event"}
        ]"""
        const val NOTIFICATIONS = """[
            {"id":"notice-1","kind":"reminder","member_id":"mem-1","member_name":"Robert Example","due_on":"2026-09-12","read":false,"event_id":"event-reminder","event_type":"measurement","metric_type":"blood_pressure"}
        ]"""
    }
}
