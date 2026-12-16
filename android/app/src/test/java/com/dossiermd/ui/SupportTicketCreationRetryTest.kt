package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import com.google.gson.JsonParser
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** All submissions terminate in FakeApi; no operator receives these synthetic messages. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class SupportTicketCreationRetryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val opened = mutableListOf<String>()
    private val path = "support/tickets"
    private val subject = "Synthetic export question"
    private val body = "How can I export the synthetic test account?"
    private val receipt = Gson().toJson(SupportTicketOut("created-ticket", subject, "data", "open", "normal",
        "2026-09-01T10:00:00Z", "2026-09-01T10:00:00Z", message_count = 1))
    @Before fun setup() { api = FakeApi().on(path, "[]"); opened.clear() }
    @After fun teardown() { api.stop() }
    private fun render(largeDark: Boolean = false) {
        val repo = api.repository()
        compose.renderScreen(theme = if (largeDark) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (largeDark) 2f else 1f) {
            SupportScreen(repo, testSession(), onOpenTicket = { opened.add(it) })
        }
        compose.awaitText("New ticket")
        compose.onNodeWithText("New ticket", substring = false).performClick()
        compose.awaitText("New support ticket")
    }
    private fun field(label: String) = compose.onNode(hasText(label, substring = false) and hasSetTextAction())
    private fun fill() {
        field("Subject").performScrollTo().performTextInput(subject)
        compose.onNode(hasText("My data", substring = false) and hasClickAction()).performScrollTo().performClick()
        field("How can we help?").performScrollTo().performTextInput(body)
    }
    @Test fun failedCreateRetainsExactDraftAndRetryNavigatesOnlyAfterReceipt() {
        // Held briefly so the send is always seen in flight (fields disabled, focus released) before it
        // fails; an instant 503 could land before that frame on a fast run and not on a slow one.
        api.onMethod(path, "POST", "{}", 503, bodyDelayMs = 300)
        render(); fill()
        compose.captureDialog("support-new-ticket-light")
        compose.onNodeWithText("Send", substring = false).performClick()
        compose.awaitText("Sending…")
        compose.awaitText("Couldn't send — please try again.")
        Assert.assertTrue(opened.isEmpty())
        field("Subject").assertTextContains(subject)
        field("How can we help?").assertTextContains(body)
        compose.onNode(hasText("My data", substring = false) and hasClickAction()).assertIsSelected()
        compose.onNodeWithText("Couldn't send — please try again.", substring = true).performScrollTo()
        compose.settlePlatformRipples()
        compose.captureDialog("support-new-ticket-failure-light")
        api.onMethod(path, "POST", receipt, 200)
        compose.onNodeWithText("Send", substring = false).performClick()
        compose.waitUntil(20_000) { opened == listOf("created-ticket") }
        compose.onNodeWithText("New support ticket").assertDoesNotExist()
        val writes = api.requestBodies.filter { it.first == "POST" }
        Assert.assertEquals(2, writes.size)
        writes.forEach {
            Assert.assertEquals(path, it.second)
            val json = JsonParser.parseString(it.third).asJsonObject
            Assert.assertEquals(subject, json["subject"].asString)
            Assert.assertEquals("data", json["category"].asString)
            Assert.assertEquals(body, json["message"].asString)
        }
    }
    @Test fun pendingCreateBlocksDuplicateTapEditingAndCancelAtDoubleText() {
        api.onMethod(path, "POST", "{}", 503, bodyDelayMs = 2_500)
        render(largeDark = true); fill()
        compose.onNodeWithText("Category", substring = false).performScrollTo()
        compose.onNode(hasText("My data", substring = false) and hasClickAction())
            .assertIsSelected().assertIsDisplayed()
        val firstCategory = compose.onNode(hasText("Question", substring = false) and hasClickAction())
            .assertIsDisplayed().fetchSemanticsNode().boundsInRoot
        val lastCategory = compose.onNode(hasText("Other", substring = false) and hasClickAction())
            .assertIsDisplayed().fetchSemanticsNode().boundsInRoot
        Assert.assertTrue("Large text categories must wrap vertically", lastCategory.top > firstCategory.top)
        compose.captureDialog("support-new-ticket-categories-large-dark")
        val send = compose.onNodeWithText("Send", substring = false).fetchSemanticsNode().config[SemanticsActions.OnClick].action!!
        compose.runOnIdle { send(); send() }
        compose.awaitText("Sending…")
        compose.onNodeWithText("Cancel", substring = false).assertIsNotEnabled()
        // Disabled text fields deliberately remove SetText; match the merged label/value
        // instead of requiring the editing action that this assertion forbids.
        compose.onNode(hasText("Subject", substring = false) and hasText(subject, substring = false))
            .assertIsNotEnabled().assert(hasSetTextAction().not())
        compose.onNode(hasText("How can we help?", substring = false) and hasText(body, substring = false))
            .assertIsNotEnabled().assert(hasSetTextAction().not())
        compose.onNode(hasText("My data", substring = false) and hasClickAction()).assertIsNotEnabled()
        compose.awaitText("Couldn't send — please try again.")
        compose.onNodeWithText("Couldn't send — please try again.", substring = true).performScrollTo()
        compose.captureDialog("support-new-ticket-failure-large-dark")
        Assert.assertEquals(1, api.requests.count { it == "POST $path" })
        Assert.assertTrue(opened.isEmpty())
        field("Subject").assertTextContains(subject)
        field("How can we help?").assertTextContains(body)
        compose.onNodeWithText("Cancel", substring = false).performClick()
        compose.onNodeWithText("New support ticket").assertDoesNotExist()
    }
}
