package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.AssistantStatus
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** The assistant status the strict assistant fixtures answer with: excerpt-only, so no disclosure. */
internal const val EXTRACTIVE_STATUS = """{"configured":true,"reachable":true,"chat_provider":"extractive"}"""

/**
 * A generative provider's answers carry one plain sentence saying they are machine-written
 * and can be wrong. TWIN: web `AssistantPage.test.tsx` "AI answer disclosure" (same sentence,
 * same rule) ↔ iOS `Screens/AssistantScreen.swift`.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class AssistantDisclosureTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi

    @Before fun setup() {
        api = FakeApi().strict()
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
        api.on("families/$FAMILY_ID/assistant/threads", "[]")
    }
    @After fun stop() = api.stop()

    @Test fun `the sentence is byte-identical to the web and iOS twins`() {
        assertEquals(
            "Answers are written by an AI model and can be wrong. Check anything important against your records or with a clinician.",
            AI_ANSWER_DISCLOSURE,
        )
    }

    @Test fun `only a reachable generative provider shows it`() {
        assertTrue(showsAiDisclosure(AssistantStatus(configured = true, reachable = true, chat_provider = "openai")))
        assertFalse(showsAiDisclosure(AssistantStatus(configured = true, reachable = true, chat_provider = "extractive")))
        assertFalse(showsAiDisclosure(AssistantStatus(configured = true, reachable = false, chat_provider = "openai")))
        assertFalse(showsAiDisclosure(AssistantStatus(configured = true, reachable = true, chat_provider = "")))
        assertFalse(showsAiDisclosure(null))
    }

    @Test fun `a shared conversation carries the sentence only when generative`() {
        val turns = listOf(ChatTurn("assistant", "Your ferritin was 30."))
        assertTrue(assistantShareText(turns, generative = true).endsWith("$ASSISTANT_DISCLAIMER\n$AI_ANSWER_DISCLOSURE"))
        assertFalse(assistantShareText(turns, generative = false).contains(AI_ANSWER_DISCLOSURE))
        assertFalse(assistantShareText(turns).contains(AI_ANSWER_DISCLOSURE))
    }

    @Test fun `the screen shows the sentence with a generative provider`() {
        api.on("families/$FAMILY_ID/assistant/status", """{"configured":true,"reachable":true,"chat_provider":"openai"}""")
        compose.renderScreen { AssistantScreen(api.repository(), testSession()) }
        compose.awaitText(AI_ANSWER_DISCLOSURE)
        compose.onNodeWithText(ASSISTANT_DISCLAIMER, substring = false).assertExists()
        api.assertNoUnmatchedRequests()
    }

    @Test fun `the screen leaves it out in extractive mode`() {
        api.on("families/$FAMILY_ID/assistant/status", EXTRACTIVE_STATUS)
        compose.renderScreen { AssistantScreen(api.repository(), testSession()) }
        compose.awaitText(ASSISTANT_DISCLAIMER)
        compose.waitUntil(5_000) { api.requests.any { it == "GET families/$FAMILY_ID/assistant/status" } }
        compose.waitForIdle()
        compose.onNodeWithText(AI_ANSWER_DISCLOSURE, substring = false).assertDoesNotExist()
        api.assertNoUnmatchedRequests()
    }
}
