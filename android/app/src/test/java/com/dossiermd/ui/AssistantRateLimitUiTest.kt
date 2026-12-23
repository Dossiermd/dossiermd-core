package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The assistant's usage cap (429 from `ai_rate_limit`) gets its own honest copy and
 * withholds the Retry action — retrying immediately would just spend another attempt against the
 * same cooldown. Wires up `assistantFailureMessage`/`assistantIsRateLimited`
 * (`AssistantFailureCopyTest`) through the real screen and a real 429 response.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class AssistantRateLimitUiTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val streamPath = "families/$FAMILY_ID/assistant/chat/stream"

    @Before fun setup() {
        api = FakeApi()
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
        api.on("families/$FAMILY_ID/assistant/threads", "[]")
    }
    @After fun stop() = api.stop()

    @Test fun `a 429 stream response shows the usage-cap copy with no Retry button`() {
        api.on(streamPath, """{"detail":"Too many attempts. Please wait a moment and try again."}""", statusCode = 429)
        compose.renderScreen { AssistantScreen(api.repository(), testSession(), initialMemberId = "mem-1") }
        compose.awaitText("When was my last tetanus shot?")
        compose.onNodeWithText("When was my last tetanus shot?", substring = false).performClick()
        compose.awaitText(ASSISTANT_RATE_LIMIT_MESSAGE)
        compose.onNodeWithText(ASSISTANT_RATE_LIMIT_MESSAGE, substring = false).performScrollTo()
        compose.onNodeWithText("Retry", substring = false).assertDoesNotExist()
    }

    @Test fun `a real transport failure shows the offline copy, with Retry still offered`() {
        api.on(streamPath, "data: {\"type\":\"token\",\"text\":\"unused\"}\n\n")
        // Building the repository starts the fake (real, socket-based) MockWebServer; shutting it
        // down AFTER that (not in @After) turns the next request into a real ConnectException.
        // Shutting it down before ever starting it throws IllegalStateException("close() already
        // called") instead, from MockWebServer itself refusing to restart a closed server.
        val repo = api.repository()
        api.stop()
        compose.renderScreen { AssistantScreen(repo, testSession(), initialMemberId = "mem-1") }
        compose.awaitText("When was my last tetanus shot?")
        compose.onNodeWithText("When was my last tetanus shot?", substring = false).performClick()
        compose.awaitText("You're offline — your question is still here.")
        compose.onNodeWithText("Retry", substring = false).performScrollTo()
    }
}
