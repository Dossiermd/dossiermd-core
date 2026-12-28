package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertAll
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsFocused
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.isNotEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextInput
import com.dossiermd.data.BreakGlassRequestOut
import com.dossiermd.data.ConnectionOut
import com.dossiermd.data.EmergencyReleaseOut
import com.dossiermd.data.EmergencySnapshotLink
import java.io.IOException
import java.util.concurrent.ConcurrentLinkedQueue
import okhttp3.Headers
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.ResponseBody.Companion.toResponseBody
import okhttp3.mockwebserver.MockResponse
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
import retrofit2.HttpException
import retrofit2.Response

/** Replacing a lost emergency link. TWIN: iOS `BreakGlassNewLinkTests.swift`, web `BreakGlassPanel.test.tsx`. */
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class BreakGlassNewLinkTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi

    @Before fun setup() {
        SharingReceipts.clear()
        api = FakeApi().strict()
            .on("auth/2fa/status", """{"enabled":false}""")
            .on("families/$FAMILY_ID/break-glass-grants", "[]")
            .on(GRANTS, "[${grant("mem-9", "Maya Ellison")},${grant("mem-8", "Sam Ellison")}]")
            .onMethod("auth/step-up", "POST", """{"step_up_token":"receipt","expires_at":"2099-01-01T00:00:00Z"}""")
    }

    @After fun teardown() {
        SharingReceipts.clear()
        api.stop()
    }

    // --- What a row offers ------------------------------------------------------------------

    private fun req(status: String, url: String? = null, emergency: EmergencyReleaseOut? = null) = BreakGlassRequestOut(
        id = "r", grant_id = "g", member_id = "m", status = status, veto_deadline = "2026-12-06T00:00:00Z",
        created_at = "2026-12-05T00:00:00Z", url = url, emergency = emergency,
    )

    @Test fun aRowOffersOnlyWhatIsTrueOfItsRequest() {
        val before = java.time.Instant.parse("2026-12-05T23:59:59Z").toEpochMilli()
        val after = java.time.Instant.parse("2026-12-06T00:00:00Z").toEpochMilli()
        val link = EmergencySnapshotLink("t", "2026-12-05T00:00:00Z", "2026-12-12T00:00:00Z")
        val sealed = EmergencyReleaseOut("r", "fam", 2, "AA", "BB", link)
        fun row(r: BreakGlassRequestOut?, admin: Boolean, now: Long = before, known: Boolean = true) =
            breakGlassRow(r, known, admin, now)
        for (admin in listOf(true, false)) {
            assertEquals(BreakGlassRow.UNKNOWN, row(null, admin, known = false))
            assertEquals(BreakGlassRow.OPEN, row(req("released", url = "https://x.test/report#token=t"), admin))
            assertEquals(BreakGlassRow.OPEN, row(req("released", emergency = sealed), admin))
            assertEquals(BreakGlassRow.NO_COPY, row(req("released", emergency = sealed.copy(snapshot = null)), admin))
            assertEquals(BreakGlassRow.LINK_LOST, row(req("released"), admin))
            // A link that is not https is no link.
            assertEquals(BreakGlassRow.LINK_LOST, row(req("released", url = "http://x.test/report"), admin))
            assertEquals(BreakGlassRow.PENDING, row(req("pending"), admin))
        }
        assertEquals(BreakGlassRow.PENDING, row(req("pending"), admin = true, now = after))
        assertEquals(BreakGlassRow.READY_FOR_ADMIN, row(req("pending"), admin = false, now = after))
        assertEquals(BreakGlassRow.REQUEST, row(null, admin = true))
        assertEquals(BreakGlassRow.ASK_ADMIN, row(null, admin = false))
    }

    @Test fun aReplacedLinkIsNeverPutBackByTheListOnScreen() {
        val kept = mutableMapOf<String, BreakGlassRequestOut>()
        val list = listOf(req("released", url = OLD))
        assertEquals(OLD, keepReleases(kept, list).single().url)
        kept["r"] = req("released", url = FRESH)
        repeat(2) { assertEquals(FRESH, keepReleases(kept, list).single().url) }
        // The same for a sealed release, and a later read carries neither.
        fun sealed(token: String) = req("released", emergency = EmergencyReleaseOut("r", "fam", 2, "AA", "BB",
            EmergencySnapshotLink(token, "2026-12-05T00:00:00Z", "2026-12-12T00:00:00Z")))
        kept["r"] = sealed("fresh")
        assertEquals("fresh", keepReleases(kept, listOf(sealed("old"))).single().emergency?.snapshot?.token)
        assertEquals("fresh", keepReleases(kept, listOf(req("released"))).single().emergency?.snapshot?.token)
    }

    private fun http(code: Int, body: String, headers: Headers = Headers.headersOf()) = HttpException(
        Response.error<Any>(
            body.toResponseBody("application/json".toMediaType()),
            okhttp3.Response.Builder().code(code).message("x").protocol(Protocol.HTTP_1_1).headers(headers)
                .request(Request.Builder().url("https://x.test/").build()).build(),
        ),
    )

    @Test fun onlyALostAnswerIsUnconfirmed() {
        assertEquals(BREAK_GLASS_OFF_MESSAGE, breakGlassNewLinkFailure(http(404, """{"detail":"feature not available"}""")))
        assertEquals("This report is unavailable.", breakGlassNewLinkFailure(http(404, """{"detail":"This report is unavailable."}""")))
        val noAccess = http(404, """{"detail":"connection not found"}""")
        assertEquals(BREAK_GLASS_NO_ACCESS, breakGlassNewLinkFailure(noAccess))
        assertEquals(BREAK_GLASS_NO_ACCESS, breakGlassRequestFailure(noAccess))
        assertEquals("requires owner/admin role on your unit",
            breakGlassNewLinkFailure(http(403, """{"detail":"requires owner/admin role on your unit"}""")))
        assertEquals("Too many attempts. Try again in 2 minutes.",
            breakGlassNewLinkFailure(http(429, """{"detail":"rate limited"}""", Headers.headersOf("Retry-After", "120"))))
        assertEquals(RECENT_AUTH_SHARING_CANCELLED, breakGlassNewLinkFailure(LocalWriteRefusal(RECENT_AUTH_SHARING_CANCELLED)))
        assertEquals(BREAK_GLASS_NEW_LINK_FAILED, breakGlassNewLinkFailure(http(409, "{}")))
        assertEquals(BREAK_GLASS_NEW_LINK_UNCONFIRMED, breakGlassNewLinkFailure(IOException("closed")))
        assertEquals(BREAK_GLASS_NEW_LINK_UNCONFIRMED, breakGlassNewLinkFailure(http(500, "{}")))
        // A request the server refused says why; "try again" is only for one that may not have arrived.
        assertEquals("This report is unavailable.", breakGlassRequestFailure(http(404, """{"detail":"This report is unavailable."}""")))
        assertEquals(BREAK_GLASS_REQUEST_FAILED, breakGlassRequestFailure(IOException("closed")))
        assertEquals(BREAK_GLASS_REQUEST_FAILED, breakGlassRequestFailure(http(500, "{}")))
    }

    // --- The panel --------------------------------------------------------------------------

    private fun show(role: String = "owner") {
        val repo = api.repository()
        compose.renderScreen { Column { BreakGlassPanel(repo, testSession(role = role), CONNECTION) } }
    }

    @Test fun aLostLinkIsReplacedAfterAStepUpAndTheOtherPersonsLinkStays() {
        api.on(REQUESTS, "[${request("req-1", "mem-9", "Maya Ellison")},${request("req-2", "mem-8", "Sam Ellison", OLD)}]")
        val receipts = ConcurrentLinkedQueue<String>()
        api.onMethodResponse(NEW_LINK, "POST") { sent ->
            val receipt = sent.getHeader("X-Step-Up-Token")
            receipts += receipt.orEmpty()
            val answer = MockResponse().setHeader("Content-Type", "application/json")
            if (receipt == null) answer.setResponseCode(428).setBody("""{"detail":{"code":"recent_auth_required","purpose":"sharing"}}""")
            else answer.setBody(request("req-1", "mem-9", "Maya Ellison", FRESH))
        }
        show()
        compose.awaitText("the one-time link was already issued.")
        assertEquals("only Sam's link is held", 1, compose.countOf("Open report"))

        // The proof dialog focuses an animated text field; drive its frames explicitly.
        compose.mainClock.autoAdvance = false
        // Maya's row is first; Sam's held link offers its own replacement below it.
        compose.onAllNodesWithText(BREAK_GLASS_NEW_LINK)[0].performClick()
        compose.awaitUiWithFrames {
            runCatching { compose.onNodeWithContentDescription("Current password").assertIsEnabled().assertIsFocused() }.isSuccess
        }
        // One thing at a time: neither control sends while the first is being confirmed.
        compose.onAllNodesWithText(BREAK_GLASS_NEW_LINK).assertAll(isNotEnabled())
        compose.onNodeWithText(BREAK_GLASS_REQUEST_AGAIN).assertIsNotEnabled()
        compose.onNodeWithContentDescription("Current password").performTextInput("secret")
        compose.awaitUiWithFrames {
            runCatching { compose.onNodeWithContentDescription("Confirm").assertIsEnabled() }.isSuccess
        }
        compose.onNodeWithContentDescription("Confirm").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
        compose.awaitUiWithFrames { compose.countOf("Open report") == 2 }
        compose.mainClock.autoAdvance = true

        compose.waitUntil(10_000) { compose.countOf("Open report") == 2 }
        compose.onNodeWithText(BREAK_GLASS_REQUEST_AGAIN).assertDoesNotExist()
        assertEquals(listOf("", "receipt"), receipts.toList())
        assertEquals("a new link is not a new releasing read", 1, api.requests.count { it == "GET $REQUESTS" })
        val calls = api.requestUrls.filter { it.contains("connections/conn-1/") }
        assertTrue("every call names the open family: $calls", calls.isNotEmpty() && calls.all { it.endsWith("?family_id=$FAMILY_ID") })
    }

    @Test fun aRefusalIsSaidUnderTheRowAndBothWaysOnStay() {
        api.on(REQUESTS, "[${request("req-1", "mem-9", "Maya Ellison")}]")
        api.onMethod(NEW_LINK, "POST", """{"detail":"This report is unavailable."}""", statusCode = 404)
        show()
        compose.awaitText("the one-time link was already issued.")
        compose.onNodeWithText(BREAK_GLASS_NEW_LINK).performClick()
        compose.awaitText("This report is unavailable.")
        compose.onNodeWithText(BREAK_GLASS_NEW_LINK).assertIsEnabled()

        // The expired report would otherwise block this person for good: a new request is offered.
        api.onMethod(REQUESTS, "POST", request("req-3", "mem-9", "Maya Ellison", status = "pending"))
        compose.onNodeWithText(BREAK_GLASS_REQUEST_AGAIN).assertIsEnabled().performClick()
        compose.waitUntil(10_000) { api.requests.count { it == "GET $REQUESTS" } > 1 }
        compose.onNodeWithText("This report is unavailable.").assertDoesNotExist()
    }

    /** Opens the confirmation from the row and answers it with [answer]. */
    private fun replaceHeldLink(answer: String) {
        // Open report can show by name before the grants land; this button hangs off the grant's row.
        compose.awaitText(BREAK_GLASS_NEW_LINK)
        compose.onNodeWithText(BREAK_GLASS_NEW_LINK).assertIsEnabled().performClick()
        compose.awaitText(BREAK_GLASS_REPLACE_TITLE)
        compose.onNode(hasText(answer) and hasAnyAncestor(isDialog())).performClick()
        compose.waitUntil(10_000) { compose.countOf(BREAK_GLASS_REPLACE_TITLE) == 0 }
    }

    @Test fun aHeldLinkIsReplacedOnlyOnceConfirmed() {
        api.on(REQUESTS, "[${request("req-1", "mem-9", "Maya Ellison", OLD)}]")
        api.onMethod(NEW_LINK, "POST", request("req-1", "mem-9", "Maya Ellison", FRESH))
        show()
        compose.awaitText("Open report")
        // A new request starts a new veto window: not offered while a new link may be had.
        compose.onNodeWithText(BREAK_GLASS_REQUEST_AGAIN).assertDoesNotExist()
        replaceHeldLink(BREAK_GLASS_REPLACE_CANCEL)
        assertEquals(0, api.requests.count { it == "POST $NEW_LINK" })
        replaceHeldLink(BREAK_GLASS_NEW_LINK)
        compose.waitUntil(10_000) { api.requests.count { it == "POST $NEW_LINK" } == 1 }
        compose.onNodeWithText("Open report").assertIsEnabled()
        assertEquals("a new link is not a new releasing read", 1, api.requests.count { it == "GET $REQUESTS" })
    }

    @Test fun aHeldLinkStaysWhenANewOneIsRefusedAndANewRequestIsOffered() {
        api.on(REQUESTS, "[${request("req-1", "mem-9", "Maya Ellison", OLD)}]")
        api.onMethod(NEW_LINK, "POST", """{"detail":"This report is unavailable."}""", statusCode = 404)
        show()
        compose.awaitText("Open report")
        replaceHeldLink(BREAK_GLASS_NEW_LINK)
        compose.awaitText(BREAK_GLASS_NOT_REPLACED)
        compose.onNodeWithText("Open report").assertIsEnabled()
        api.onMethod(REQUESTS, "POST", request("req-3", "mem-9", "Maya Ellison", status = "pending"))
        compose.onNodeWithText(BREAK_GLASS_REQUEST_AGAIN).assertIsEnabled().performClick()
        compose.waitUntil(10_000) { api.requests.count { it == "POST $REQUESTS" } == 1 }
    }

    @Test fun aServerFailureIsNotARefusal() {
        api.on(REQUESTS, "[${request("req-1", "mem-9", "Maya Ellison", OLD)}]")
        api.onMethod(NEW_LINK, "POST", "{}", statusCode = 500)
        show()
        compose.awaitText("Open report")
        replaceHeldLink(BREAK_GLASS_NEW_LINK)
        compose.awaitText(BREAK_GLASS_NEW_LINK_UNCONFIRMED)
        compose.onNodeWithText("Open report").assertIsEnabled()
        compose.onNodeWithText(BREAK_GLASS_REQUEST_AGAIN).assertDoesNotExist()
    }

    @Test fun aLostRoleIsNotARefusalOfTheLink() {
        api.on(REQUESTS, "[${request("req-1", "mem-9", "Maya Ellison", OLD)}]")
        api.onMethod(NEW_LINK, "POST", """{"detail":"connection not found"}""", statusCode = 404)
        show()
        compose.awaitText("Open report")
        replaceHeldLink(BREAK_GLASS_NEW_LINK)
        compose.awaitText(BREAK_GLASS_NO_ACCESS)
        compose.onNodeWithText("Open report").assertIsEnabled()
        compose.onNodeWithText(BREAK_GLASS_REQUEST_AGAIN).assertDoesNotExist()
    }

    @Test fun aLostAnswerIsNotSaidUnderTheReportItReleased() {
        api.on(REQUESTS, "[]")
        api.onMethod(REQUESTS, "POST", "{}", statusCode = 500)
        show()
        compose.awaitText("24h delay")
        // The answer is lost but the request was made, and is released at once (no veto window).
        api.on(REQUESTS, "[${request("req-1", "mem-9", "Maya Ellison", FRESH)}]")
        compose.onAllNodesWithText("Request")[0].performClick()
        compose.awaitText("Open report")
        compose.onNodeWithText(BREAK_GLASS_REQUEST_FAILED).assertDoesNotExist()
    }

    @Test fun aNewerPendingRequestNeverHidesALinkStillHeld() {
        val waiting = request("req-3", "mem-9", "Maya Ellison", status = "pending")
        api.on(REQUESTS, "[$waiting,${request("req-1", "mem-9", "Maya Ellison", OLD)}]")
        show()
        compose.awaitText("Pending until")
        compose.awaitText("24h delay")
        compose.onNodeWithText("Open report").assertIsEnabled()
        compose.awaitText("Earlier link, released ")
        compose.onNodeWithText(BREAK_GLASS_NEW_LINK).assertDoesNotExist()
    }

    @Test fun aNewerReleaseWithNoLinkHereNeverHidesALinkStillHeld() {
        api.on(REQUESTS, "[${request("req-3", "mem-9", "Maya Ellison")},${request("req-1", "mem-9", "Maya Ellison", OLD)}]")
        show()
        compose.awaitText("the one-time link was already issued.")
        compose.onNodeWithText("Open report").assertIsEnabled()
        compose.onNodeWithText(BREAK_GLASS_NEW_LINK).assertIsEnabled()
    }

    @Test fun someoneWhoCannotManageIsNotOfferedAReplacement() {
        api.on(REQUESTS, "[${request("req-1", "mem-9", "Maya Ellison", OLD)}]")
        show(role = "viewer")
        compose.awaitText("24h delay")
        compose.awaitText("Open report")
        compose.onNodeWithText(BREAK_GLASS_NEW_LINK).assertDoesNotExist()
    }

    @Test fun someoneWhoCannotAskIsToldWhoCan() {
        api.on(REQUESTS, "[${request("req-1", "mem-9", "Maya Ellison")}]")
        show(role = "viewer")
        compose.awaitText("the one-time link was already issued.")
        compose.awaitText(BREAK_GLASS_ASK_ADMIN)
        for (label in listOf(BREAK_GLASS_NEW_LINK, BREAK_GLASS_REQUEST_AGAIN, "Request")) {
            compose.onNodeWithText(label).assertDoesNotExist()
        }
    }

    @Test fun aReleasedLinkShowsWhileTheGrantsCannotBeRead() {
        api.on(GRANTS, """{"detail":"down"}""", statusCode = 500)
        api.on(REQUESTS, "[${request("req-1", "mem-9", "Maya Ellison", FRESH)}]")
        show()
        compose.awaitText("Maya Ellison")
        compose.onNodeWithText("Open report").assertIsEnabled()
        // The two reads settle in either order.
        compose.awaitText("Couldn't check emergency access just now.")
    }

    /** One login can belong to both connected families, so the open family decides the side. */
    @Test fun anotherFamilyNeverShowsTheFirstFamilysLink() {
        api.on("families/fam-2/break-glass-grants", "[]")
        api.onQuery(REQUESTS, mapOf("family_id" to FAMILY_ID), "[${request("req-1", "mem-9", "Maya Ellison", FRESH)}]")
        api.onQuery(REQUESTS, mapOf("family_id" to "fam-2"), "[]")
        api.onMethod(REQUESTS, "POST", request("req-3", "mem-9", "Maya Ellison", status = "pending"))
        val repo = api.repository()
        var session by mutableStateOf(testSession())
        compose.renderScreen { Column { BreakGlassPanel(repo, session, CONNECTION) } }
        compose.awaitText("Open report")

        compose.runOnIdle { session = session.copy(activeFamilyId = "fam-2") }
        compose.waitUntil(10_000) { compose.countOf("Request") == 2 }
        compose.onNodeWithText("Open report").assertDoesNotExist()
        compose.onAllNodesWithText("Request")[0].performClick()
        compose.waitUntil(10_000) { api.requests.any { it == "POST $REQUESTS" } }
        assertTrue(api.requestUrls.last { it.contains("connections/conn-1/") }.endsWith("?family_id=fam-2"))
    }

    private companion object {
        const val GRANTS = "connections/conn-1/break-glass-grants"
        const val REQUESTS = "connections/conn-1/break-glass"
        const val NEW_LINK = "$REQUESTS/req-1/reissue"
        const val OLD = "https://example.test/report#token=old"
        const val FRESH = "https://example.test/report#token=fresh"
        val CONNECTION = ConnectionOut("conn-1", "accepted", "outgoing", other_family_id = "fam-2", other_family_name = "The Nolans")

        fun grant(member: String, name: String) = """{"id":"grant-$member","member_id":"$member","member_name":"$name",""" +
            """"connection_id":"conn-1","sections":[],"delay_hours":24,"include_private":false,"link_expires_days":7,"active":true}"""

        fun request(id: String, member: String, name: String, url: String? = null, status: String = "released") =
            """{"id":"$id","grant_id":"grant-$member","member_id":"$member","member_name":"$name","status":"$status",""" +
                """"veto_deadline":"2026-09-24T09:00:00Z","released_at":"2026-09-24T09:00:00Z","created_at":"2026-09-23T09:00:00Z"""" +
                (url?.let { ""","url":"$it"""" } ?: "") + "}"
    }
}
