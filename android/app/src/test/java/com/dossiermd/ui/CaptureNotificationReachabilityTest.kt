package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MemberDto
import com.dossiermd.data.Session
import com.dossiermd.ui.theme.DossierMDTheme
import kotlinx.coroutines.CompletableDeferred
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
class CaptureNotificationReachabilityTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        api = FakeApi()
            .on(
                "$base/members",
                """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},{"id":"mem-2","display_name":"Maya Ellison"}]""",
            )
            .on("$base/members/mem-2", """{"id":"mem-2","display_name":"Maya Ellison","relationship_label":"Daughter"}""")
            .on("$base/notifications", "[]")
            .on("$base/usage", "{}")
    }

    @After fun close() {
        try {
            val criticalFallbacks = api.unmatchedRequests.filter { request ->
                val path = request.substringAfter(' ')
                request == "GET $base/members" ||
                    request == "GET $base/notifications" ||
                    path.startsWith("$base/notifications/") ||
                    path == "$base/voice-intent" ||
                    path == "$base/voice-intent/apply"
            }
            assertTrue("Critical HTTP fixtures used permissive fallbacks: $criticalFallbacks", criticalFallbacks.isEmpty())
        } finally {
            api.stop()
            ActivePerson.clear()
            PendingAdd.target = null
            PendingNav.route = null
        }
    }

    private fun render(
        session: Session = testSession(),
        fontScale: Float = 1f,
        repo: DossierMDRepository = api.repository(),
    ) {
        val vm = compose.loggedInTestViewModel(repo, session)
        compose.renderScreen(heightDp = 900, fontScale = fontScale) {
            DossierMDTheme {
                MainShell(
                    vm,
                    AuthState.LoggedIn(session),
                    foregroundServices = false,
                )
            }
        }
        compose.waitForIdle()
    }

    private fun tab(label: String) =
        compose.onNode((hasText(label) or hasContentDescription(label)) and isSelectable())

    private fun openNotificationsFromMore() {
        tab("More").performClick()
        compose.awaitText("SCHEDULE")
        compose.onNodeWithText("Notifications", substring = false).performScrollTo().performClick()
        compose.awaitText("Notification settings")
    }

    private fun openAdd() {
        compose.onNodeWithContentDescription("Add something").performClick()
        compose.awaitText("Add something")
    }

    private fun notificationStatus(text: String) =
        hasText(text, substring = false) and hasAnyAncestor(
            hasClickAction() and hasAnyDescendant(hasText("Notifications", substring = false)),
        )

    @Test fun notificationRowDoesNotInventZeroWhileInboxIsLoading() {
        val gate = CompletableDeferred<Unit>()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun notifications(familyId: String) =
                gate.await().let { raw.notifications(familyId) }
        })

        render(repo = repo)
        tab("More").performClick()
        compose.awaitText("SCHEDULE")
        compose.onNode(notificationStatus("Loading summary…"), useUnmergedTree = true).assertExists()
        compose.onNodeWithText("0 unread", substring = false).assertDoesNotExist()

        compose.runOnIdle { gate.complete(Unit) }
        compose.awaitText("0 unread")
        compose.onNode(notificationStatus("0 unread"), useUnmergedTree = true).assertExists()
    }

    @Test fun notificationRowDoesNotInventZeroWhenInboxIsUnavailable() {
        api.on("$base/notifications", "{}", statusCode = 503)

        render()
        tab("More").performClick()
        compose.awaitText("SCHEDULE")
        compose.waitUntil(5_000) {
            compose.onAllNodes(
                notificationStatus("Summary unavailable · open details"),
                useUnmergedTree = true,
            )
                .fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("0 unread", substring = false).assertDoesNotExist()
    }

    @Test fun moreOpensRealInboxAndSuccessfulMarkReadUpdatesUnreadCount() {
        val unread = """{"id":"n-unread","kind":"family_history","title":"Blood pressure follow-up","member_name":"Robert","read":false,"due_on":"2026-09-18"}"""
        val earlier = """{"id":"n-earlier","kind":"connection_accepted","title":"Maya accepted your link","member_name":"Maya","read":true,"due_on":"2026-09-17"}"""
        api.on("$base/notifications", "[$unread,$earlier]")
            .onMethod("$base/notifications/n-unread/read", "POST", "{}")

        render()
        tab("More").performClick()
        compose.awaitText("SCHEDULE")
        compose.awaitText("1 unread")
        compose.onNodeWithText("Notifications", substring = false).performScrollTo().performClick()
        compose.awaitText("Blood pressure follow-up")
        compose.onNodeWithText("Maya accepted your link").assertExists()
        compose.onNodeWithText("1 unread").assertExists()

        api.on("$base/notifications", "[${unread.replace("false", "true")},$earlier]")
        compose.onNodeWithText("Mark all read").performClick()
        compose.awaitText("0 unread")

        assertEquals(1, api.requests.count { it == "POST $base/notifications/n-unread/read" })
        tab("More").performClick()
        compose.awaitText("SCHEDULE")
        // The shell refreshes independently of the inbox read that already completed.
        compose.awaitText("0 unread")
        compose.onNode(notificationStatus("0 unread"), useUnmergedTree = true).assertExists()
    }

    @Test fun actionableNotificationNavigatesToItsRealPersonAndCompletesMarkRead() {
        val note = """{"id":"n-person","kind":"reminder","title":"Review Maya's record","member_id":"mem-2","member_name":"Maya Ellison","read":false,"due_on":"2026-09-18"}"""
        api.on("$base/notifications", "[$note]")
            .onMethod("$base/notifications/n-person/read", "POST", "{}", bodyDelayMs = 250)

        render()
        openNotificationsFromMore()
        compose.awaitText("Review Maya's record")
        val readsBeforeClick = api.requests.count { it == "GET $base/notifications" }
        compose.onNodeWithText("Review Maya's record").performClick()
        compose.awaitText("Daughter")
        assertEquals("mem-2", ActivePerson.memberId)
        compose.waitUntil(5_000) {
            api.requests.count { it == "POST $base/notifications/n-person/read" } == 1 &&
                api.requests.count { it == "GET $base/notifications" } > readsBeforeClick
        }
        assertEquals(1, api.requests.count { it == "POST $base/notifications/n-person/read" })
    }

    @Test fun failedActionableMarkReadStillNavigatesAndLeavesTheNotificationUnread() {
        // Tapping a notification navigates regardless of whether marking it read
        // succeeds — its target's data is often already cached, and gating the jump on a write
        // that fails offline/on a 5xx left the notification permanently un-openable while
        // offline. Nothing about that failure is silently lost, though: since the write never
        // landed, the notification is still unread the next time the inbox is opened.
        val note = """{"id":"n-failed","kind":"reminder","title":"Review Maya's record","member_id":"mem-2","member_name":"Maya Ellison","read":false,"due_on":"2026-09-18"}"""
        api.on("$base/notifications", "[$note]")
            .onMethod("$base/notifications/n-failed/read", "POST", "{}", statusCode = 503, bodyDelayMs = 250)

        render()
        openNotificationsFromMore()
        compose.awaitText("Review Maya's record")
        compose.onNodeWithText("Review Maya's record").performClick()
        compose.awaitText("Daughter")
        assertEquals("mem-2", ActivePerson.memberId)
        compose.waitUntil(5_000) {
            api.requests.count { it == "POST $base/notifications/n-failed/read" } == 1
        }
        // The person page is a standalone detail screen (no bottom bar of its own, per
        // `showShellNavigation`); go back to the inbox the way a user would, through its own
        // back affordance, rather than the tab bar.
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("Review Maya's record")
        // Reopening the inbox proves nothing was silently lost: still one unread, not marked
        // read behind the user's back.
        compose.onNodeWithText("1 unread").assertExists()
        compose.onNodeWithText("0 unread", substring = false).assertDoesNotExist()
        assertEquals(1, api.requests.count { it == "POST $base/notifications/n-failed/read" })
    }

    @Test fun enabledVoiceUsesSelectedSecondLocalPersonAndTypeFallbackNeverAppliesBeforeConfirm() {
        api.onMethod(
            "$base/voice-intent",
            "POST",
            """{"kind":"measurement","confidence":0.91,"transcript":"blood pressure 128 over 82","summary":"Blood pressure","candidates":[],"member_id":"mem-2","member_name":"Maya Ellison","metric_type":"blood_pressure","value":128.0,"value2":82.0,"unit":"mmHg"}""",
        )

        render(testSession().copy(featureFlags = mapOf("voice" to true)))
        // The shell starts on Today for everyone (it used to start on Me for a returning account).
        // Today's title names neither the household nor the signed-in person, so the roster landing
        // is proved by the household rail's own first name — the same wait
        // `ActualShellRedesignTest` and `SettingsSystemReachabilityTest` take.
        compose.awaitText("Robert")
        openAdd()
        compose.awaitText("For Robert Ellison · the form opens ready to fill")
        compose.runOnIdle { ActivePerson.memberId = "mem-2" }
        compose.awaitText("For Maya Ellison · the form opens ready to fill")
        compose.onNodeWithText("Just say it").performClick()
        compose.awaitText("Recording for Maya")
        assertEquals(0, api.requestBodies.count { it.first != "GET" })

        compose.onNodeWithText("Type instead").performClick()
        compose.onNodeWithText("Type what to log").performScrollTo()
            .performTextInput("blood pressure 128 over 82")
        compose.onNodeWithText("Parse").performClick()
        compose.awaitText("91% sure")
        val parse = api.requestBodies.single { it.first == "POST" && it.second == "$base/voice-intent" }
        org.junit.Assert.assertTrue(parse.third.contains("\"member_id\":\"mem-2\""))
        org.junit.Assert.assertFalse(api.requestBodies.any { it.second.endsWith("/apply") })
    }

    @Test fun resolvedVoiceFlagIsReachableForTheSelectedPerson() {
        render(testSession(featureFlags = mapOf("voice" to true)))
        openAdd()
        compose.awaitText("For Robert Ellison · the form opens ready to fill")
        compose.runOnIdle { ActivePerson.memberId = "mem-2" }
        compose.awaitText("For Maya Ellison · the form opens ready to fill")
        compose.onNodeWithText("Just say it").assertIsDisplayed().assertHasClickAction()
    }

    @Test fun absentVoiceFlagKeepsManualCaptureWithoutVoice() {
        render(testSession(featureFlags = emptyMap()))
        openAdd()
        compose.awaitText("For Robert Ellison · the form opens ready to fill")
        compose.onNodeWithText("Just say it").assertDoesNotExist()
        compose.onNodeWithText("Reading", substring = false).assertExists()
        compose.onNodeWithText("Event", substring = false).performScrollTo().assertExists()
    }

    @Test fun disabledVoiceLeavesManualReadingAndEventAvailable() {
        render(testSession().copy(featureFlags = mapOf("voice" to false)))
        openAdd()
        compose.awaitText("For Robert Ellison · the form opens ready to fill")
        compose.onNodeWithText("Just say it").assertDoesNotExist()
        compose.onNodeWithText("Reading", substring = false).assertExists()
        compose.onNodeWithText("Event", substring = false).performScrollTo().assertExists()
    }

    @Test fun demoKeepsManualActionsButDoesNotExposeVoice() {
        val demo = testSession().let {
            it.copy(me = it.me.copy(is_demo = true), featureFlags = mapOf("voice" to true))
        }
        render(demo)
        openAdd()
        compose.awaitText("For Robert Ellison · the form opens ready to fill")
        compose.onNodeWithText("Just say it").assertDoesNotExist()
        compose.onNodeWithText("Reading", substring = false).assertExists()
        compose.onNodeWithText("Event", substring = false).performScrollTo().assertExists()
    }

    @Test fun viewerCannotOpenAnyQuickAddAction() {
        render(testSession(role = "viewer").copy(featureFlags = mapOf("voice" to true)))
        compose.onNodeWithContentDescription("Add something").assertDoesNotExist()
        compose.onNodeWithText("Just say it").assertDoesNotExist()
    }

    @Test fun delayedRosterAddsVoiceOnlyAfterEligibleSelectedPersonArrives() {
        val gate = CompletableDeferred<Unit>()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun members(familyId: String): List<MemberDto> {
                gate.await()
                return raw.members(familyId)
            }
        })

        render(testSession().copy(featureFlags = mapOf("voice" to true)), repo = repo)
        openAdd()
        // Voice still waits for the roster, because dictation names the person it is recording
        // for and the sheet cannot yet say who that is.
        compose.onNodeWithText("Just say it").assertDoesNotExist()
        compose.onNodeWithText("The form opens ready to fill", substring = false).assertExists()
        // The manual targets no longer wait for it. `/me` has already told us the signed-in
        // user's own member id, so the sheet opens against that rather than showing a titled,
        // empty grid until the list lands.
        compose.onNodeWithText("Reading", substring = false).assertExists()
        compose.runOnIdle { gate.complete(Unit) }
        compose.awaitText("For Robert Ellison · the form opens ready to fill")
        compose.runOnIdle { ActivePerson.memberId = "mem-2" }
        compose.awaitText("For Maya Ellison · the form opens ready to fill")
        compose.onNodeWithText("Just say it").assertIsDisplayed().performClick()
        compose.awaitText("Recording for Maya")
    }

    @Test fun linkedOnlyRosterCannotBecomeAQuickAddOrVoiceTarget() {
        api.on(
            "$base/members",
            """[{"id":"foreign","display_name":"Linked Relative","linked_unit_name":"Another household"}]""",
        )
        ActivePerson.memberId = null
        val gate = CompletableDeferred<Unit>()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun members(familyId: String): List<MemberDto> {
                gate.await()
                return raw.members(familyId)
            }
        })

        render(testSession().copy(featureFlags = mapOf("voice" to true)), repo = repo)
        compose.runOnIdle { assertEquals("mem-1", ActivePerson.memberId) }
        compose.runOnIdle { gate.complete(Unit) }
        compose.waitUntil(5_000) { ActivePerson.memberId == "foreign" }
        openAdd()
        compose.awaitText("The form opens ready to fill")
        compose.onNodeWithText("Just say it").assertDoesNotExist()
        compose.onNodeWithText("Reading", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Event", substring = false).assertDoesNotExist()
    }

    @Test fun doubleTextKeepsVoiceAndNotificationsReachableThroughRealShell() {
        api.on(
            "$base/notifications",
            """[{"id":"n-large","kind":"family_history","title":"Large text alert","member_name":"Maya","read":false,"due_on":"2026-09-18"}]""",
        )

        render(testSession().copy(featureFlags = mapOf("voice" to true)), fontScale = 2f)
        openAdd()
        compose.awaitText("For Robert Ellison · the form opens ready to fill")
        compose.runOnIdle { ActivePerson.memberId = "mem-2" }
        compose.awaitText("For Maya Ellison · the form opens ready to fill")
        compose.onNodeWithText("Just say it").performScrollTo().assertIsDisplayed().performClick()
        compose.awaitText("Recording for Maya")
        compose.onNodeWithText("Cancel", substring = false).performClick()
        compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }

        tab("More").performClick()
        compose.awaitText("SCHEDULE")
        compose.onNodeWithText("Notifications", substring = false)
            .performScrollTo().assertIsDisplayed().performClick()
        compose.awaitText("Large text alert")
    }
}
