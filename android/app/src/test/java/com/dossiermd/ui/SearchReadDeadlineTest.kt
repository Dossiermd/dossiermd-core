package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextInput
import com.dossiermd.data.offline.OfflinePolicy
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

/**
 * Global search read `repo.api.search` inside a bare
 * `runCatching`, outside the screen loader and without its deadline.
 *
 * Its error state ("Search couldn't load" + Retry) was reachable only when OkHttp's own timers
 * fired — and on a link that is still trickling bytes they never do, so the palette spun for as long
 * as the trickle lasted. Search is a screen read like any other and gets the same cap.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class SearchReadDeadlineTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var server: TricklingServer
    private val searchPath = "families/$FAMILY_ID/search"

    @Before fun setup() { OfflineState.markOnline(); server = TricklingServer() }
    @After fun close() { OfflineState.markOnline(); server.stop() }

    @Test fun aStalledSearchFailsAtTheReadDeadlineKeepsTheQueryAndOffersRetry() {
        val repo = server.repository()
        compose.renderScreen { SearchScreen(repo, testSession(), null, emptyList(), {}, {}, {}, { _, _ -> }) }
        compose.onNodeWithText("Search or jump to…", substring = false).performTextInput("hba1c")
        compose.awaitRequest(server, searchPath)

        compose.advanceVirtualTime(OfflinePolicy.READ_DEADLINE_MS - 3_000)
        compose.waitForIdle()
        assertTrue("search must not give up before the read deadline", compose.countOf("Search couldn't load") == 0)

        compose.advanceVirtualTime(8_000)
        compose.waitUntil(10_000) { compose.countOf("Search couldn't load") > 0 }
        compose.onNodeWithText("No matches.", substring = false).assertDoesNotExist()
        compose.onNodeWithText("hba1c", substring = false).assertExists()

        server.answer(searchPath, """{"query":"hba1c","hits":[],"truncated":false}""".toByteArray())
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.waitUntil(10_000) { compose.countOf("No matches.") > 0 }
        assertEquals(2, server.requested(searchPath))

        compose.onNodeWithContentDescription("Clear search").performClick()
        compose.onNodeWithText("hba1c", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Search or jump to…", substring = false).assertExists()
        compose.onNodeWithContentDescription("Clear search").assertDoesNotExist()
    }
}
