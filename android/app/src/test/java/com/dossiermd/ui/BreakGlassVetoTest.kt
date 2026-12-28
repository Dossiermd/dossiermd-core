package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.After
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The emergency-access veto card — `BreakGlassPanel.kt` had no test of any kind.
 *
 * What makes this card different from every other list in the app: **doing nothing releases.**
 * The row says "Releases &lt;deadline&gt; unless you decline", so silence is not a neutral state —
 * a read that failed with no card, or a Decline that failed with no error, both end with a
 * medical report (optionally including Tier-2 private items) leaving the account at the deadline
 * while the owner believes they acted.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class BreakGlassVetoTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val pending = """[{"id":"req-1","grant_id":"grant-1","member_id":"mem-1",""" +
        """"member_name":"Maya Ellison","requester_family_name":"The Nolans",""" +
        """"include_private":true,"status":"pending","veto_deadline":"2026-09-21T09:00:00Z",""" +
        """"created_at":"2026-09-20T09:00:00Z"}]"""

    @Before fun setup() {
        api = FakeApi().strict()
    }

    @After fun teardown() {
        api.stop()
    }

    @Test fun aFailedRequestReadSaysSoInsteadOfRenderingNoCard() {
        // The old code flattened the failure with `getOrNull().orEmpty()` and returned on an
        // empty list, so a 5xx or a 20 s timeout rendered the ordinary connections list with no
        // card, no error and no hint a check was attempted — and the card is the only Decline
        // control in the app. Not "records are silently released" (the notification and the
        // persistent Emergency-access row are real independent signals) but a dead end on a
        // privacy control, which is bad enough.
        api.on("$base/break-glass-requests", """{"detail":"boom"}""", 503)
        val repo = api.repository()
        compose.renderScreen { IncomingBreakGlassCard(repo, testSession()) }

        compose.awaitText("Couldn't check for emergency-access requests. If one is open, its veto window is still running.")
        compose.onNodeWithText("Try again", substring = false).assertIsDisplayed()
    }

    @Test fun aFailedDeclineKeepsAPersistentErrorAndARetry() {
        api.on("$base/break-glass-requests", pending)
        api.onMethod("$base/break-glass-requests/req-1/veto", "POST", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { IncomingBreakGlassCard(repo, testSession()) }

        compose.awaitText("The Nolans requested emergency access to Maya Ellison")
        compose.onNodeWithText("Decline", substring = false).performClick()

        // PERSISTENT, in the row. The old code was `runCatching { … }; refresh++`, so the 30 s
        // poll repainted the row looking exactly as it had before the tap.
        // Whatever the failure — an answer, a deadline, no network — the row says the one thing
        // that is true of a veto that did not land (iOS `DECLINE_FAILED_MESSAGE`). Not the generic
        // "…your details are still here", which means nothing on a Decline.
        compose.waitUntil(20_000) {
            compose.onAllNodes(hasText("Couldn't decline — the request is still pending."))
                .fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Try again", substring = false).assertIsDisplayed()
        // …and the request is still on screen, because it has NOT been declined.
        compose.onNodeWithText("The Nolans requested emergency access to Maya Ellison").assertIsDisplayed()
        // The warning that makes silence unsafe is the one the user must still be able to read.
        compose.onNodeWithText("Releases", substring = true).assertExists()
    }

    @Test fun aSuccessfulDeclinePostsTheVetoAndClearsTheCard() {
        api.on("$base/break-glass-requests", pending)
        // What the server answers: the request, with the status it now holds. A 200 alone is not
        // a decline (BreakGlassDeclineTest) — `released` would mean it came too late.
        api.onMethod(
            "$base/break-glass-requests/req-1/veto",
            "POST",
            pending.removePrefix("[").removeSuffix("]").replace(""""status":"pending"""", """"status":"vetoed""""),
        )
        val repo = api.repository()
        compose.renderScreen { IncomingBreakGlassCard(repo, testSession()) }

        compose.awaitText("The Nolans requested emergency access to Maya Ellison")
        // The list is re-read after a successful veto, so answer the refresh with an empty one.
        api.on("$base/break-glass-requests", "[]")
        compose.onNodeWithText("Decline", substring = false).performClick()

        compose.waitUntil(20_000) {
            api.requests.any { it == "POST $base/break-glass-requests/req-1/veto" }
        }
        compose.waitUntil(20_000) {
            compose.onAllNodes(hasText("The Nolans", substring = true)).fetchSemanticsNodes().isEmpty()
        }
        assertTrue(
            "a successful decline must not leave an error behind: ${api.requests}",
            compose.onAllNodes(hasText("Couldn't decline", substring = true)).fetchSemanticsNodes().isEmpty(),
        )
    }

    // --- Owner side: the grants this family has given ----------------

    private val grants = "$base/break-glass-grants"
    private val available = "connections/conn-1/break-glass-grants"
    private val outgoing = "connections/conn-1/break-glass"
    private val connection = com.dossiermd.data.ConnectionOut(
        id = "conn-1",
        status = "accepted",
        direction = "outgoing",
        other_family_id = "fam-2",
        other_family_name = "The Nolans",
    )
    private val mayaGrant = """{"id":"grant-1","member_id":"mem-9","member_name":"Maya Ellison",""" +
        """"connection_id":"conn-1","sections":[],"delay_hours":24,"include_private":false,""" +
        """"link_expires_days":7,"active":true}"""

    private fun renderPanel() {
        val repo = api.repository()
        compose.renderScreen {
            androidx.compose.foundation.layout.Column { BreakGlassPanel(repo, testSession(), connection) }
        }
    }

    private fun reads(path: String) = api.requests.count { it == "GET $path" }

    @Test fun ownerGrantsAFailedReadIsNotNoGrants() {
        // `getOrNull().orEmpty()` rendered a failed read as "nothing granted" under a live Grant
        // button: offline, the owner who had just removed a grant saw an empty list and believed
        // it gone — and over a list nobody has seen, Grant invites a second grant.
        api.on(grants, """{"detail":"boom"}""", 503)
            .on(available, "[]")
            .on(outgoing, "[]")
        renderPanel()

        compose.awaitText("Couldn't check the emergency access you've granted.")
        compose.onNodeWithText("Anything already granted still stands", substring = true).assertExists()
        compose.onNodeWithText("Try again", substring = false).assertIsDisplayed()
        assertTrue(
            "no Grant over a list that was never read",
            compose.onAllNodes(hasText("Grant", substring = false)).fetchSemanticsNodes().isEmpty(),
        )
    }

    @Test fun aFailedRemoveSaysTheGrantStillStands() {
        api.on(grants, "[$mayaGrant]")
            .on(available, "[]")
            .on(outgoing, "[]")
            // No usable detail, so the caller's own sentence is what shows.
            .onMethod("$grants/grant-1", "DELETE", "{}", 503)
        renderPanel()

        compose.awaitText("Maya Ellison")
        compose.onNodeWithContentDescription("Remove emergency grant for Maya Ellison").performClick()
        compose.onNodeWithText("Remove", substring = false).performClick()

        // `runCatching { … }; refresh++` said nothing: the row repainted as before and a failed
        // re-read on the same dead link emptied the list — "revoked", as far as the owner could tell.
        compose.awaitText("Couldn't remove this grant — it still stands.")
        compose.onNodeWithText("Maya Ellison").assertExists()
        compose.waitUntil(20_000) { reads(grants) >= 2 }
    }

    @Test fun aRetriedRemoveDropsTheLastFailureWhileItIsInFlight() {
        api.on(grants, "[$mayaGrant]")
            .on(available, "[]")
            .on(outgoing, "[]")
            .onMethod("$grants/grant-1", "DELETE", "{}", 503)
        // The first Remove is answered with the 503; the retry never is (a stalled link).
        val repo = api.repository()
        val raw = repo.rawApi
        val deletes = java.util.concurrent.atomic.AtomicInteger()
        repo.rebindApi(object : com.dossiermd.data.ApiService by raw {
            override suspend fun deleteBreakGlassGrant(familyId: String, grantId: String) {
                if (deletes.incrementAndGet() == 1) raw.deleteBreakGlassGrant(familyId, grantId)
                else kotlinx.coroutines.awaitCancellation()
            }
        })
        compose.renderScreen {
            androidx.compose.foundation.layout.Column { BreakGlassPanel(repo, testSession(), connection) }
        }

        compose.awaitText("Maya Ellison")
        compose.onNodeWithContentDescription("Remove emergency grant for Maya Ellison").performClick()
        compose.onNodeWithText("Remove", substring = false).performClick()
        compose.awaitText("Couldn't remove this grant — it still stands.")

        // The first attempt's failure must not sit under the row as if the retry, still in flight,
        // had already failed too (iOS `remove()` clears it on the tap).
        compose.onNodeWithContentDescription("Remove emergency grant for Maya Ellison").performClick()
        compose.onNodeWithText("Remove", substring = false).performClick()
        compose.waitUntil(10_000) { deletes.get() >= 2 }
        compose.waitUntil(5_000) {
            compose.onAllNodes(hasText("Couldn't remove this grant", substring = true)).fetchSemanticsNodes().isEmpty()
        }
    }

    @Test fun aFailedRequestSaysSoUnderTheRow() {
        api.on(grants, "[]")
            .on(available, "[$mayaGrant]")
            .on(outgoing, "[]")
            .onMethod(outgoing, "POST", "{}", 503)
        renderPanel()

        compose.awaitText("Maya Ellison")
        compose.waitUntil(20_000) {
            compose.onAllNodes(hasText("Request", substring = false)).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Request", substring = false).performClick()

        compose.awaitText("Couldn't send the request — try again.")
        // Still offered: nothing was requested.
        compose.waitUntil(20_000) {
            compose.onAllNodes(hasText("Request", substring = false)).fetchSemanticsNodes().isNotEmpty()
        }
    }

    @Test fun aClosedGrantDialogReReadsTheList() {
        // A Grant that got no answer may have committed (the server's create is an upsert), and
        // this list is not polled: closing the dialog must re-read it, or the owner grants twice.
        api.on(grants, "[]")
            .on(available, "[]")
            .on(outgoing, "[]")
            .on("$base/members", """[{"id":"mem-9","display_name":"Maya Ellison","is_self":true}]""")
        renderPanel()

        compose.waitUntil(20_000) {
            compose.onAllNodes(hasText("Grant", substring = false)).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Grant", substring = false).performClick()
        compose.awaitText("Grant emergency access")
        val before = reads(grants)
        compose.onNodeWithText("Cancel", substring = false).performClick()

        compose.waitUntil(20_000) { reads(grants) > before }
    }

    @Test fun aFailedMembersReadInTheGrantDialogSaysSoWithARetry() {
        val contactKey = com.dossiermd.security.TnoCrypto.b64uEncode(ByteArray(com.dossiermd.security.TnoCrypto.XWING_PK_LEN) { 1 })
        api.on(grants, "[]")
            .on(available, "[]")
            .on(outgoing, "[]")
            .on("$base/members", """{"detail":"boom"}""", 503)
            // The contact family's key loads, so the only "Try again" is the people list's.
            .on("$base/break-glass-contacts/${connection.id}/key", """{"family_id":"fam-2","key_epoch":1,"pub_vault":"$contactKey"}""")
        renderPanel()

        compose.waitUntil(20_000) {
            compose.onAllNodes(hasText("Grant", substring = false)).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Grant", substring = false).performClick()

        // Not "nobody to grant access to": a picker with no chips and a disabled Grant access.
        compose.awaitText("Couldn't load who you can grant access to.")
        val before = reads("$base/members")
        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.waitUntil(20_000) { reads("$base/members") > before }
    }
}
