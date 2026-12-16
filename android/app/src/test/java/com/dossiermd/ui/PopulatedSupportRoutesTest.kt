package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.text.TextLayoutResult
import com.dossiermd.data.*
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** All requests terminate in FakeApi; no account or operator receives these synthetic messages. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PopulatedSupportRoutesTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val session = androidx.compose.runtime.mutableStateOf(testSession())
    private val gson = Gson()
    private val path = "support/tickets/ticket-fixture"
    private val time = "2026-09-01T10:00:00Z"
    private val ticket = SupportTicketOut("ticket-fixture", "<strong>Export question</strong>", "data", "pending", "normal", time, time, message_count = 2)
    private val messages = listOf(
        SupportMessageOut("user-message", "user", "Robert", "Where can I export my records?", created_at = time),
        SupportMessageOut("operator-message", "admin", "Support", "<p>Open <strong>Your data</strong> from Settings.</p>", created_at = "2026-09-01T10:05:00Z"),
        SupportMessageOut("internal-message", "admin", "Support", "Private operator routing note", internal = true, created_at = time))
    private fun detail(status: String = "pending") = gson.toJson(SupportTicketDetailOut(ticket.id, ticket.subject, ticket.category, status, ticket.priority, time, time, message_count = 2, messages = messages))
    @Before fun setup() {
        session.value = testSession(); ActivePerson.memberId = "mem-1"; PendingNav.route = null; PendingAdd.target = null
        api = FakeApi().on("support/tickets", gson.toJson(listOf(ticket))).on(path, detail())
            .on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("families/$FAMILY_ID/notifications", "[]").on("families/$FAMILY_ID/usage", "{}")
    }
    @After fun teardown() { api.stop(); ActivePerson.memberId = null; PendingNav.route = null; PendingAdd.target = null }
    private fun render(large: Boolean = false, dark: Boolean = false) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = if (dark) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            MainShell(vm, AuthState.LoggedIn(session.value), foregroundServices = false, initialDestination = "support")
        }
        compose.awaitText("Export question")
        compose.onNodeWithText("Export question").performClick()
    }
    private fun ready() {
        compose.awaitText("Open Your data from Settings.")
        compose.onNodeWithText("Private operator routing note").assertDoesNotExist()
        compose.onNodeWithContentDescription("Back").assertIsDisplayed()
        compose.onNode((hasText("More") or hasContentDescription("More")) and isSelectable()).assertIsSelected()
    }
    private fun openClose() {
        compose.onNodeWithText("Close ticket", substring = false).performScrollTo().performClick()
        compose.awaitText("Close this ticket?")
    }
    private fun confirmClose() = compose.onNode(hasText("Close ticket", substring = false) and hasAnyAncestor(isDialog()))
    @Test fun lightConversationShowsPlainPublicMessagesAndCloseCancelReturnsToList() {
        render(); ready()
        compose.capture("actual-shell-support-conversation")
        compose.onNodeWithText("Your reply").performScrollTo().performTextInput("Synthetic unsent draft")
        openClose(); compose.captureDialog("actual-shell-support-close-confirmation")
        compose.onNodeWithText("Cancel", substring = false).performClick()
        compose.onNodeWithText("Synthetic unsent draft").assertExists()
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("New ticket")
        Assert.assertTrue(api.requests.all { it.startsWith("GET ") })
    }
    @Test fun darkLargeFailedReplyKeepsExactDraftAndRetrySendsOnlyThatBody() {
        render(large = true, dark = true); ready()
        // A status pill must not squeeze the numeric opened date into a split year.
        val openedDate = fmtDate(time)
        val openedText = "My data · Opened $openedDate"
        val layouts = mutableListOf<TextLayoutResult>()
        compose.onNodeWithText(openedText, useUnmergedTree = true).assertIsDisplayed()
            .performSemanticsAction(SemanticsActions.GetTextLayoutResult) { it(layouts) }
        val openedLayout = layouts.single()
        val dateStart = openedText.indexOf(openedDate)
        Assert.assertEquals("The complete opened date must fit on one line at 2× text",
            openedLayout.getLineForOffset(dateStart), openedLayout.getLineForOffset(openedText.lastIndex))
        // hasVisualOverflow is not usable here: a wrapping Text lays its paragraph out at the full
        // constraint width (376 px) while the node measures its content (345 px), which reads as a
        // width overflow on a line that fits. Check the real clipping conditions instead.
        val lastLine = openedLayout.getLineForOffset(openedText.lastIndex)
        Assert.assertFalse("The opened date must not be ellipsized", openedLayout.isLineEllipsized(lastLine))
        Assert.assertFalse("The opened date must not be cut off vertically", openedLayout.didOverflowHeight)
        Assert.assertTrue("The opened date must end inside the text's own width",
            openedLayout.getBoundingBox(openedText.lastIndex).right <= openedLayout.size.width.toFloat())
        compose.capture("actual-shell-support-conversation-large-dark")
        val body = "Synthetic export question, without medical details."
        compose.onNodeWithText("Your reply").performScrollTo().performTextInput(body)
        api.onMethod("$path/messages", "POST", "{}", 503)
        compose.onNodeWithText("Send", substring = false).performScrollTo().performClick()
        compose.awaitText("Couldn't send — please try again.")
        compose.onNodeWithText(body).assertExists()
        compose.onNodeWithText("Couldn't send — please try again.", substring = true).performScrollTo()
        compose.capture("actual-shell-support-reply-failure-large-dark")
        api.onMethod("$path/messages", "POST", gson.toJson(SupportMessageOut("new", "user", body = body, created_at = time)), 200)
        compose.onNodeWithText("Send", substring = false).performScrollTo().performClick()
        compose.waitUntil(20_000) { api.requests.count { it == "POST $path/messages" } == 2 && compose.onAllNodesWithText(body).fetchSemanticsNodes().isEmpty() }
        val writes = api.requestBodies.filter { it.first == "POST" && it.second == "$path/messages" }
        Assert.assertEquals(2, writes.size)
        Assert.assertTrue(writes.all { com.google.gson.JsonParser.parseString(it.third).asJsonObject["body"].asString == body })
    }
    /** The ticket offers no way out while a reply is in flight — not its own Back, and not the shell's
     *  either, which a screen's null onBack would otherwise fall back to. */
    @Test fun noBackWhileAReplyIsSending() {
        render(); ready()
        val body = "Synthetic slow reply"
        compose.onNodeWithText("Your reply").performScrollTo().performTextInput(body)
        api.onMethod("$path/messages", "POST", gson.toJson(SupportMessageOut("new", "user", body = body, created_at = time)), 200, bodyDelayMs = 4_000)
        compose.onNodeWithText("Send", substring = false).performScrollTo().performClick()
        compose.waitUntil(10_000) { api.requests.any { it == "POST $path/messages" } }
        compose.onAllNodesWithContentDescription("Back").assertCountEquals(0)
        compose.waitUntil(20_000) { compose.onAllNodesWithContentDescription("Back").fetchSemanticsNodes().isNotEmpty() }
    }
    @Test fun failedCloseKeepsConfirmationUntilSuccessfulRetry() {
        render(dark = true); ready(); openClose()
        api.onMethod("$path/close", "POST", "{}", 503)
        confirmClose().performClick(); compose.awaitText("Couldn't close — please try again.")
        compose.onNodeWithText("Close this ticket?").assertIsDisplayed()
        compose.captureDialog("actual-shell-support-close-failure-dark")
        api.onMethod("$path/close", "POST", gson.toJson(ticket.copy(status = "closed")), 200).on(path, detail("closed"))
        confirmClose().performClick()
        compose.awaitText("This ticket is closed")
        compose.onNodeWithText("Your reply").assertDoesNotExist()
        Assert.assertEquals(2, api.requests.count { it == "POST $path/close" })
    }
    @Test fun conversationReadFailureHasRealRetry() {
        api.on(path, "{}", 503)
        render(); compose.awaitText("Could not load this conversation. Try again.")
        compose.capture("actual-shell-support-read-failure")
        api.on(path, detail())
        compose.onNodeWithText("Try again").performClick(); ready()
    }
    @Test fun accountSwitchRemovesDraftAndConfirmationBeforeNewAccountRead() {
        render(); ready()
        compose.onNodeWithText("Your reply").performScrollTo().performTextInput("Account-local draft")
        openClose()
        api.on(path, "{}", 404)
        compose.runOnIdle { session.value = session.value.copy(me = session.value.me.copy(id = "other-synthetic-account")) }
        compose.onNodeWithText("Account-local draft").assertDoesNotExist()
        compose.onNodeWithText("Close this ticket?").assertDoesNotExist()
        compose.awaitText("This support ticket could not be found.")
        compose.onNodeWithText("Open Your data from Settings.").assertDoesNotExist()
        Assert.assertTrue(api.requests.all { it.startsWith("GET ") })
    }
    @Test fun familyViewerMayReplyButDemoAccountCannot() {
        session.value = testSession(role = "viewer")
        render(); ready()
        compose.onNodeWithText("Your reply").performScrollTo().performTextInput("Viewer account question")
        compose.onNodeWithText("Send", substring = false).performScrollTo().assertIsEnabled()
        compose.runOnIdle { session.value = session.value.copy(me = session.value.me.copy(id = "demo-synthetic-account", is_demo = true)) }
        compose.awaitText("Open Your data from Settings.")
        compose.onNodeWithText("Your reply").assertDoesNotExist()
        compose.onNodeWithText("Close ticket", substring = false).assertDoesNotExist()
        Assert.assertTrue(api.requests.all { it.startsWith("GET ") })
    }
}
