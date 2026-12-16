package com.dossiermd.ui

import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import com.dossiermd.data.offline.OfflinePolicy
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

/**
 * Closing an account is bounded by [FormWriteState]'s own form deadline and nothing else.
 *
 * `close()` used to wrap the POST in a second `withTimeoutOrNull(OfflinePolicy.READ_DEADLINE_MS)`.
 * Both bounds are 20 s and the form's is installed first, so at the tie the form's always fired
 * and the inner one was dead code. It is gone. What must hold is the part the user sees: however
 * the write ends without a confirmed closure — a timeout included, where the server may still have
 * closed the account — the dialog says so in its OWN words, keeps the choice, and offers the same
 * choice again. The 503 and `closed:false` endings are pinned in [CloseAccountRedesignTest].
 *
 * The close POST trickles ([TricklingServer]) and the form deadline runs on the composition's
 * virtual clock ([advanceVirtualTime]).
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class CloseAccountDeadlineTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var server: TricklingServer
    private val path = "auth/close-account"
    private val unconfirmed = "We couldn't confirm whether your account closed."

    @Before fun setup() { OfflineState.markOnline(); server = TricklingServer() }
    @After fun close() { OfflineState.markOnline(); server.stop() }

    private fun present(text: String) = compose.countOf(text) > 0

    @Test fun aCloseThatNeverAnswersSaysItCouldNotConfirmTheClosure() {
        server.answer("auth/close-account/preview", """{"erase":[],"shared":[]}""".toByteArray())
        server.answer("auth/2fa/status", """{"enabled":false}""".toByteArray())
        val repo = server.repository()
        var closed = 0
        var dismissed = 0
        compose.renderScreen { CloseAccountDialog(repo, { dismissed++ }, { closed++ }) }
        compose.awaitText("Leave shared copies in place")
        compose.onNodeWithText("Leave shared copies in place").performScrollTo().performClick()
        // The final step is the shared ConfirmDialog's type-to-confirm gate.
        compose.onNodeWithText("Your password").performTextInput("test-password")
        compose.onNodeWithTag("confirm-type-to-confirm").performTextInput("CLOSE")
        compose.onNodeWithText("Close account", substring = false).performClick()
        compose.awaitRequest(server, path)

        // Short of the form deadline the write is still in flight: nothing has given up on it.
        compose.advanceVirtualTime(OfflinePolicy.FORM_WRITE_DEADLINE_MS - 2_000)
        assertTrue("the close is still in flight", present("Close account…"))
        assertFalse("nothing gave up before the form deadline", present(unconfirmed))

        compose.advanceVirtualTime(4_000)
        compose.waitUntil(10_000) { present(unconfirmed) }
        assertTrue("the choice is kept", present("Your choice was: leave shared copies in place."))
        assertFalse("the form's generic copy is not what this dialog says", present(UNCONFIRMED_WRITE_MESSAGE))
        assertFalse("a timeout is not reported as being offline", present(OFFLINE_WRITE_MESSAGE))
        compose.onNodeWithText("Close account", substring = false).assertIsEnabled()
        compose.onNodeWithText("Cancel").assertIsEnabled()
        assertEquals("an unconfirmed closure never signs out", 0, closed)
        assertEquals(0, dismissed)
    }
}
