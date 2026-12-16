package com.dossiermd.ui

import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.dossiermd.data.BreakGlassRequestOut
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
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
import retrofit2.HttpException
import retrofit2.Response
import java.net.SocketTimeoutException

/**
 * What a Decline and a Grant leave behind — the Android half of iOS PollDecisionTests
 * `testADeclineIsReportedUnlessTheServerConfirmedIt` / `testADeclineThatCameTooLateKeepsItsRow` /
 * `testAGrantThatGotNoAnswerDoesNotSayItFailed`.
 *
 * The server's veto on a request that is no longer pending is a no-op that answers 200 with the
 * status it holds. So a 200 is not a decline: the card used to treat any answer as success, re-read
 * the list, and the released request vanished exactly as a declined one does — the owner believed
 * they had stopped a disclosure that had already happened.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class BreakGlassDeclineTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"

    private fun request(status: String, releasedAt: String? = null) =
        """{"id":"req-1","grant_id":"grant-1","member_id":"mem-1",""" +
            """"member_name":"Maya Ellison","requester_family_name":"The Nolans",""" +
            """"include_private":true,"status":"$status","veto_deadline":"2026-09-21T09:00:00Z",""" +
            (releasedAt?.let { """"released_at":"$it",""" } ?: "") +
            """"created_at":"2026-09-20T09:00:00Z"}"""

    @Before fun setup() {
        api = FakeApi().strict()
    }

    @After fun teardown() {
        api.stop()
    }

    @Test fun aDeclineIsReportedUnlessTheServerConfirmedIt() {
        assertNull(declineOutcome("vetoed"))
        // Its grant was withdrawn first: nothing will be released either.
        assertNull(declineOutcome("cancelled"))
        assertEquals(DECLINE_TOO_LATE_MESSAGE, declineOutcome("released"))
        assertEquals("Couldn't decline — the request is still pending.", declineOutcome("pending"))
    }

    @Test fun aReleasedRowIsKeptWhenADeclineOfItWasNotConfirmed() {
        fun row(id: String, status: String) = BreakGlassRequestOut(
            id = id,
            grant_id = "grant-1",
            member_id = "mem-1",
            status = status,
            veto_deadline = "2026-09-21T09:00:00Z",
            created_at = "2026-09-20T09:00:00Z",
        )
        val pending = row("req-1", "pending")
        val released = row("req-2", "released")
        val vetoed = row("req-3", "vetoed")
        val all = listOf(pending, released, vetoed)
        // Nobody tried to decline the released one: it is gone, as it is on iOS.
        assertEquals(listOf("req-1"), incomingBreakGlassRows(all, emptySet()).map { it.id })
        // A Decline of it was tried and never confirmed — too late, its deadline, the transport,
        // a 5xx: it stays, or the card empties exactly as it does after a Decline that worked.
        assertEquals(listOf("req-1", "req-2"), incomingBreakGlassRows(all, setOf("req-2")).map { it.id })
        // A declined request leaves the card whatever the set holds.
        assertEquals(listOf("req-1"), incomingBreakGlassRows(all, setOf("req-3")).map { it.id })
    }

    @Test fun aGrantThatGotNoAnswerDoesNotSayItFailed() {
        assertEquals(
            "We couldn't confirm whether access was granted. Close this and check the list before granting again.",
            grantFailureMessage(SocketTimeoutException()),
        )
        // DossierMD answered: its own reason, not the couldn't-confirm line.
        val rejected = HttpException(
            Response.error<Any>(
                422,
                """{"detail":"Pick someone to grant access to"}""".toResponseBody("application/json".toMediaType()),
            ),
        )
        assertEquals("Pick someone to grant access to", grantFailureMessage(rejected))
    }

    // Every role sees the list (as on web); only a writer gets Decline.
    @Test fun aViewerSeesTheRequestButNoDecline() {
        api.on("$base/break-glass-requests", "[${request("pending")}]")
        val repo = api.repository()
        compose.renderScreen { IncomingBreakGlassCard(repo, testSession(role = "viewer")) }
        compose.awaitText("The Nolans requested emergency access to Maya Ellison")
        assertTrue(compose.onAllNodes(hasText("Decline")).fetchSemanticsNodes().isEmpty())
    }

    @Test fun aDeclineThatCameTooLateKeepsItsRowWithTheMessageAndNoDecline() {
        api.on("$base/break-glass-requests", "[${request("pending")}]")
        api.onMethod(
            "$base/break-glass-requests/req-1/veto",
            "POST",
            request("released", releasedAt = "2026-09-21T09:00:00Z"),
        )
        val repo = api.repository()
        compose.renderScreen { IncomingBreakGlassCard(repo, testSession()) }

        compose.awaitText("The Nolans requested emergency access to Maya Ellison")
        // The re-read after the Decline says released — which the card used to filter out.
        api.on("$base/break-glass-requests", "[${request("released", releasedAt = "2026-09-21T09:00:00Z")}]")
        compose.onNodeWithText("Decline", substring = false).performClick()

        compose.waitUntil(20_000) {
            compose.onAllNodes(hasText(DECLINE_TOO_LATE_MESSAGE)).fetchSemanticsNodes().isNotEmpty()
        }
        compose.waitUntil(20_000) {
            compose.onAllNodes(hasText("Released", substring = true)).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("The Nolans requested emergency access to Maya Ellison").assertExists()
        // Nothing is left to decline, and nothing to retry.
        assertTrue(compose.onAllNodes(hasText("Decline")).fetchSemanticsNodes().isEmpty())
        assertTrue(compose.onAllNodes(hasText("Try again")).fetchSemanticsNodes().isEmpty())
        assertTrue(compose.onAllNodes(hasText("unless you decline", substring = true)).fetchSemanticsNodes().isEmpty())
    }

    @Test fun aFailedDeclineOvertakenByTheReleaseKeepsItsRowAsTooLate() {
        // The veto never landed (a 503 here; a timeout or a dropped link reads the same), and by the
        // re-read the grantee had retrieved the report. The row used to vanish with its error line,
        // exactly as it does after a Decline that worked, while the report had been released.
        api.on("$base/break-glass-requests", "[${request("pending")}]")
        api.onMethod("$base/break-glass-requests/req-1/veto", "POST", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { IncomingBreakGlassCard(repo, testSession()) }

        compose.awaitText("The Nolans requested emergency access to Maya Ellison")
        api.on("$base/break-glass-requests", "[${request("released", releasedAt = "2026-09-21T09:00:00Z")}]")
        compose.onNodeWithText("Decline", substring = false).performClick()

        compose.waitUntil(20_000) {
            compose.onAllNodes(hasText(DECLINE_TOO_LATE_MESSAGE)).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("The Nolans requested emergency access to Maya Ellison").assertExists()
        assertTrue(compose.onAllNodes(hasText("Decline")).fetchSemanticsNodes().isEmpty())
        assertTrue(compose.onAllNodes(hasText("unless you decline", substring = true)).fetchSemanticsNodes().isEmpty())
    }
}
