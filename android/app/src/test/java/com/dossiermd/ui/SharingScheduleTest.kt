package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
// Twins: iOS SharingScheduleTests / StarterNavigationTests;
// web SharingAccessCard.test.tsx / DisconnectDialog.test.tsx.
class SharingScheduleTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private lateinit var connectionSession: androidx.compose.runtime.MutableState<com.dossiermd.data.Session>
    private val path = "families/$FAMILY_ID/report-schedules/schedule"
    private val overview = """{"items":[],"report_schedules":[{"id":"schedule","title":"Alex","created_by_name":"Jamie","member_id":"person","cadence":"weekly","recipient_email":"gp@example.com","password_protected":true,"created_at":"2026-09-01"}]}"""

    @Before fun setup() {
        api = FakeApi().on("families/$FAMILY_ID/shares/overview", overview)
    }
    @After fun cleanup() { api.stop(); OfflineState.markOnline() }

    @Test fun memberCanFindAndPauseScheduledReports() {
        api.onMethod(path, "PATCH", """{"id":"schedule","template_id":"template","member_id":"person","template_name":"Summary","recipient_email":"gp@example.com","cadence":"weekly","active":false,"next_run_at":"2026-10-01","created_at":"2026-09-01"}""")
        compose.renderScreen { SharingScreen(api.repository(), testSession(role = "member")) }
        compose.awaitText("Alex")
        // The fixture is an older server's row (no `active`): it says so, never "active".
        compose.onNodeWithText("Scheduled report · Weekly · To gp@example.com · Set up by Jamie · Status unknown").assertExists()
        compose.onNodeWithContentDescription("Pause Alex").performScrollTo().performClick()
        compose.awaitText("Pause scheduled reports?")
        compose.onNodeWithText("Future report emails will stop. Previously sent links remain active until they expire or are revoked.").assertExists()
        api.on("families/$FAMILY_ID/shares/overview", """{"items":[],"report_schedules":[]}""")
        compose.onNode(hasText("Pause") and hasAnyAncestor(isDialog())).performClick()
        compose.waitUntil { api.requests.contains("PATCH $path") }
        compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        val body = api.requestBodies.single { it.first == "PATCH" && it.second == path }.third
        assertFalse(org.json.JSONObject(body).getBoolean("active"))
        assertTrue(api.requests.none { it.startsWith("DELETE ") })
        compose.waitUntil { compose.onAllNodesWithText("Alex").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Alex").assertDoesNotExist()
    }

    @Test fun pausedScheduleSaysPausedAndOffersNoPause() {
        // Parity with web SharingAccessCard: a paused schedule has nothing left to pause.
        api.on("families/$FAMILY_ID/shares/overview", overview.replace("\"created_at\":\"2026-09-01\"}]", "\"created_at\":\"2026-09-01\",\"active\":false,\"last_status\":\"policy_denied\"}]"))
        compose.renderScreen { SharingScreen(api.repository(), testSession(role = "owner")) }
        compose.awaitText("Alex")
        compose.onNodeWithText("Scheduled report · Weekly · To gp@example.com · Set up by Jamie · Paused · This action is no longer available for this family.").assertExists()
        compose.onNodeWithContentDescription("Pause Alex").assertDoesNotExist()
        assertTrue(api.requests.none { it.startsWith("PATCH ") })
    }

    // The Revoke gate is the server's per-caller `can_revoke` for links, never the role
    // alone. Twin: iOS SharingScheduleTests.testRevokeFollowsTheLinksCanRevoke; web
    // SharingAccessCard.test.tsx.
    @Test fun revokeFollowsTheLinksCanRevoke() {
        fun item(kind: String, canRevoke: Boolean? = null, state: String? = null) = com.dossiermd.data.ShareOverviewItem(
            kind = kind, id = kind, title = kind, created_at = "2026-09-01", can_revoke = canRevoke, schedule_state = state,
        )
        // A member: their own link yes, another's no, an older server's (null) yes.
        assertTrue(canRevokeAccess(item("document_link", true), canEdit = true, canManage = false))
        assertTrue(canRevokeAccess(item("report_link", true), canEdit = true, canManage = false))
        assertFalse(canRevokeAccess(item("document_link", false), canEdit = true, canManage = false))
        assertFalse(canRevokeAccess(item("report_link", false), canEdit = true, canManage = false))
        assertTrue(canRevokeAccess(item("report_link"), canEdit = true, canManage = false))
        // The server's answer binds an owner too, and a viewer never revokes.
        assertFalse(canRevokeAccess(item("document_link", false), canEdit = true, canManage = true))
        assertFalse(canRevokeAccess(item("document_link", true), canEdit = false, canManage = false))
        // Connections and record shares stay owner/admin; schedules any editor, unless paused.
        assertFalse(canRevokeAccess(item("connection", true), canEdit = true, canManage = false))
        assertTrue(canRevokeAccess(item("connection"), canEdit = true, canManage = true))
        assertFalse(canRevokeAccess(item("record_share"), canEdit = true, canManage = false))
        assertTrue(canRevokeAccess(item("report_schedule", state = "active"), canEdit = true, canManage = false))
        assertFalse(canRevokeAccess(item("report_schedule", state = "paused"), canEdit = true, canManage = true))
    }

    @Test fun aRefusedRevokeSaysTheServersSentenceAndIsNotRetried() {
        assertNull(revokeFailureMessage(0, null))
        assertEquals("Not yours.", revokeFailureMessage(0, "Not yours."))
        assertEquals("1 revocation failed. Retry only these remaining items.", revokeFailureMessage(1, null))
        assertEquals("Not yours. 2 revocations failed. Retry only these remaining items.", revokeFailureMessage(2, "Not yours."))
    }

    @Test fun scheduleStateNeverInventsAnActiveRow() {
        assertEquals("active", scheduleStateOf(true))
        assertEquals("paused", scheduleStateOf(false))
        assertEquals("unknown", scheduleStateOf(null))
    }

    @Test fun viewerCanReadScheduleButCannotPauseIt() {
        compose.renderScreen { SharingScreen(api.repository(), testSession(role = "viewer")) }
        compose.awaitText("Alex")
        compose.onNodeWithContentDescription("Pause Alex").assertDoesNotExist()
        compose.onAllNodesWithText("Pause").assertCountEquals(0)
        assertTrue(api.requests.none { it.startsWith("PATCH ") })
    }

    @Test fun legacyOverviewWithoutSchedulesStillShowsPublicLinks() {
        api.on("families/$FAMILY_ID/shares/overview", """{"items":[{"kind":"document_link","id":"link","title":"Scan","subtitle":"Public document link","status":"active","created_at":"2026-09-01"}]}""")
        compose.renderScreen { SharingScreen(api.repository(), testSession(role = "owner")) }
        compose.awaitText("Scan")
        compose.onNodeWithContentDescription("Revoke Scan").assertExists()
        compose.onAllNodesWithText("Pause").assertCountEquals(0)
    }
    private fun openConnection(status: String = "accepted", lookupStatus: Int = 200, missing: Boolean = false, direction: String = "outgoing") {
        api.on("families/$FAMILY_ID/shares/overview", """{"items":[{"kind":"connection","id":"con-1","title":"Other family","status":"active","created_at":"2026-10-19T12:00:00Z"}]}""")
            .on("units/$FAMILY_ID/connections", if (missing) "[]" else """[{"id":"con-1","status":"$status","direction":"$direction","other_family_id":"other-1","other_family_name":"Other family"}]""", lookupStatus)
        val repo = api.repository()
        connectionSession = androidx.compose.runtime.mutableStateOf(testSession())
        compose.renderScreen { SharingScreen(repo, connectionSession.value) }
        compose.awaitText("Connected families and record shares")
        compose.onNodeWithText("Connected families and record shares").performScrollTo().performClick()
        compose.onNode(hasText("Other family") and hasClickAction()).performScrollTo().performClick()
        compose.onNodeWithText("Revoke", substring = false).performClick()
    }

    @Test fun connectionPreserveUsesTheCanonicalChoice() {
        openConnection()
        compose.awaitText("Disconnect from Other family?")
        api.onMethod("connections/con-1/revoke", "POST", "{}")
        compose.onNodeWithText("Keep & disconnect").performClick()
        compose.waitUntil { api.requests.contains("POST connections/con-1/revoke") }
        assertTrue(api.requestUrls.any { it.contains("/connections/con-1/revoke?family_id=$FAMILY_ID&expected_status=accepted&mode=preserve&revoke_shares=false") })
    }

    @Test fun keepingPeopleSaysWhichFamilyLinksWereLost() {
        openConnection()
        compose.awaitText("Disconnect from Other family?")
        api.onMethod("connections/con-1/revoke", "POST", """{"id":"con-1","status":"revoked","relationships_not_kept":2}""")
        compose.onNodeWithText("Keep & disconnect").performClick()
        compose.awaitText(linksNotKeptMessage(2)!!)
    }

    @Test fun connectionRemoveForwardsTheSeparateRevokeChoice() {
        openConnection()
        compose.awaitText("Disconnect from Other family?")
        compose.onNodeWithText("Remove from my tree").performClick()
        val revokeShares = compose.onNodeWithContentDescription("Also revoke records you shared with Other family")
        revokeShares.performScrollTo().assertIsOff()
        revokeShares.performClick()
        revokeShares.assertIsOn()
        api.onMethod("connections/con-1/revoke", "POST", "{}")
        compose.onNodeWithText("Disconnect", substring = false).performClick()
        compose.waitUntil { api.requests.contains("POST connections/con-1/revoke") }
        assertTrue(api.requestUrls.any { it.contains("/connections/con-1/revoke?family_id=$FAMILY_ID&expected_status=accepted&mode=remove&revoke_shares=true") })
    }

    // Accepted between the question and the confirm: the server refuses, and nothing is sent again.
    @Test fun acceptanceDuringPendingCancellationIsReadAgainAndEndsNothing() {
        openConnection("pending")
        compose.awaitText("Cancel this connection request?")
        api.onMethod("connections/con-1/revoke", "POST", """{"detail":{"code":"connection_changed","message":"This connection changed. Review it again."}}""", 409)
        val reads = api.requests.count { it == "GET families/$FAMILY_ID/shares/overview" }
        compose.onNodeWithText("Cancel request").performClick()
        compose.awaitText("This connection changed. Review it again.")
        compose.onNodeWithText("Cancel this connection request?").assertDoesNotExist()
        compose.waitUntil { api.requests.count { it == "GET families/$FAMILY_ID/shares/overview" } > reads }
        assertEquals(1, api.requests.count { it == "POST connections/con-1/revoke" })
    }

    @Test fun anIncomingRequestIsDeclinedNotRevoked() {
        openConnection("pending", direction = "incoming")
        compose.awaitText("Decline this connection request?")
        api.onMethod("connections/con-1/reject", "POST", "{}")
        compose.onNodeWithText("Decline").performClick()
        compose.waitUntil { api.requests.contains("POST connections/con-1/reject") }
        assertTrue(api.requests.none { it.endsWith("/revoke") })
    }

    @Test fun pendingCancellationUsesExistingDefaults() {
        openConnection("pending")
        compose.awaitText("Cancel this connection request?")
        api.onMethod("connections/con-1/revoke", "POST", "{}")
        compose.onNodeWithText("Cancel request").performClick()
        compose.waitUntil { api.requests.contains("POST connections/con-1/revoke") }
        assertTrue(api.requestUrls.any { it.contains("/connections/con-1/revoke?family_id=$FAMILY_ID&expected_status=pending&mode=remove&revoke_shares=false") })
        assertEquals(1, api.requests.count { it == "GET units/$FAMILY_ID/connections" })
    }

    @Test fun missingConnectionRefreshesWithoutWriting() {
        openConnection(missing = true)
        compose.awaitText("This connection is no longer active.")
        compose.onNodeWithText("Keep & disconnect").assertDoesNotExist()
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun refusedConnectionLookupRetiresProtectedContent() {
        openConnection(lookupStatus = 403)
        compose.awaitText("Shared access could not be loaded")
        compose.onNodeWithText("Other family").assertDoesNotExist()
        compose.onNodeWithText("Keep & disconnect").assertDoesNotExist()
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun rejectedConnectionIsNotGenericRemove() {
        openConnection("rejected")
        compose.awaitText("This connection is no longer active.")
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun losingNetworkKeepsCancelAvailableAndDoesNotRevoke() {
        openConnection()
        compose.awaitText("Disconnect from Other family?")
        compose.runOnIdle { OfflineState.markOffline(null) }
        compose.onNodeWithText("Keep & disconnect").performClick()
        compose.onNodeWithText("Cancel", substring = false).performClick()
        compose.onNodeWithText("Disconnect from Other family?").assertDoesNotExist()
        assertTrue(api.requests.all { it.startsWith("GET ") })
        OfflineState.markOnline()
    }

    @Test fun roleLossDisposesTheDisconnectChoicesWithoutWriting() {
        openConnection()
        compose.awaitText("Disconnect from Other family?")
        compose.runOnIdle { connectionSession.value = testSession(role = "viewer") }
        compose.waitForIdle()
        compose.onNodeWithText("Keep & disconnect").assertDoesNotExist()
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }
    @Test fun disconnectTimeoutIsUnconfirmedAndRefreshesAccess() {
        openConnection()
        compose.awaitText("Disconnect from Other family?")
        api.onMethod("connections/con-1/revoke", "POST", "{}", bodyDelayMs = 60_000)
        val reads = api.requests.count { it == "GET families/$FAMILY_ID/shares/overview" }
        compose.onNodeWithText("Keep & disconnect").performClick()
        compose.waitUntil { api.requests.contains("POST connections/con-1/revoke") }
        api.on("families/$FAMILY_ID/shares/overview", """{"items":[],"report_schedules":[]}""")
        compose.advanceVirtualTime(com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS + 1_000)
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        compose.waitUntil { api.requests.count { it == "GET families/$FAMILY_ID/shares/overview" } > reads }
        compose.onNodeWithText("Disconnect from Other family?").assertDoesNotExist()
        compose.waitUntil { compose.onAllNodesWithText("Other family").fetchSemanticsNodes().isEmpty() }
        assertEquals(1, api.requests.count { it == "POST connections/con-1/revoke" })
    }
    @Test fun pendingCancellationTimeoutIsAlsoAnUnconfirmedWrite() {
        openConnection("pending")
        compose.awaitText("Cancel this connection request?")
        api.onMethod("connections/con-1/revoke", "POST", "{}", bodyDelayMs = 60_000)
        val reads = api.requests.count { it == "GET families/$FAMILY_ID/shares/overview" }
        compose.onNodeWithText("Cancel request").performClick()
        compose.waitUntil { api.requests.contains("POST connections/con-1/revoke") }
        api.on("families/$FAMILY_ID/shares/overview", """{"items":[],"report_schedules":[]}""")
        compose.advanceVirtualTime(com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS + 1_000)
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        compose.waitUntil { api.requests.count { it == "GET families/$FAMILY_ID/shares/overview" } > reads }
        compose.onNodeWithText("Cancel this connection request?").assertDoesNotExist()
        compose.waitUntil { compose.onAllNodesWithText("Other family").fetchSemanticsNodes().isEmpty() }
        assertEquals(1, api.requests.count { it == "POST connections/con-1/revoke" })
    }

    @Test fun lostDisconnectResponseRefreshesTheCommittedAccessChange() {
        assertLostConnectionResponse("accepted")
    }

    @Test fun lostPendingCancellationResponseRefreshesTheCommittedAccessChange() {
        assertLostConnectionResponse("pending")
    }

    @Test fun offlineAfterDisconnectDispatchRetiresConfirmationAndReconcilesOnRecovery() {
        assertOfflineConnectionResponse("accepted")
    }

    @Test fun offlineAfterPendingCancellationDispatchRetiresConfirmationAndReconcilesOnRecovery() {
        assertOfflineConnectionResponse("pending")
    }

    @Test fun offlineDisconnectTimeoutRetiresConfirmationAndReconcilesOnRecovery() {
        assertOfflineConnectionResponse("accepted", timeout = true)
    }

    @Test fun offlinePendingCancellationTimeoutRetiresConfirmationAndReconcilesOnRecovery() {
        assertOfflineConnectionResponse("pending", timeout = true)
    }

    // Twins: iOS StarterNavigationTests ↔ web DisconnectDialog.test.tsx.
    // Ownership survives going offline after dispatch; only reads resume on recovery.
    private fun assertOfflineConnectionResponse(status: String, timeout: Boolean = false) {
        openConnection(status)
        val title = if (status == "pending") "Cancel this connection request?" else "Disconnect from Other family?"
        compose.awaitText(title)
        val gate = ControlledResponse()
        api.onMethodResponse("connections/con-1/revoke", "POST") {
            gate.respond("""{"id":"con-1","status":"revoked"}""")
                .setSocketPolicy(if (timeout) okhttp3.mockwebserver.SocketPolicy.NO_RESPONSE
                    else okhttp3.mockwebserver.SocketPolicy.DISCONNECT_DURING_RESPONSE_BODY)
        }
        try {
            compose.onNodeWithText(if (status == "pending") "Cancel request" else "Keep & disconnect").performClick()
            compose.waitUntil { gate.isPending }
            compose.runOnIdle { OfflineState.markOffline(null) }
            // The server committed, but no read can reconcile until connectivity returns.
            api.onMethodResponse("families/$FAMILY_ID/shares/overview", "GET") {
                if (OfflineState.offline) okhttp3.mockwebserver.MockResponse().setResponseCode(503)
                    .setBody("""{"detail":"Unavailable"}""")
                else okhttp3.mockwebserver.MockResponse().setBody("""{"items":[],"report_schedules":[]}""")
            }
            gate.release()
            if (timeout) compose.advanceVirtualTime(com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS + 1_000)
            compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
            compose.onNodeWithText(title).assertDoesNotExist()
            assertTrue(OfflineState.offline)
            assertEquals(1, api.requests.count { it == "POST connections/con-1/revoke" })
            val reads = api.requests.count { it == "GET families/$FAMILY_ID/shares/overview" }
            compose.runOnIdle { OfflineState.markOnline() }
            // Recovery schedules a new Compose read and resumes Retrofit on the paused Main
            // looper. Pump both, as the timeout branch already does; an HTTP-only poll cannot.
            compose.awaitUiWithFrames {
                val removed = compose.onAllNodesWithText("Other family").fetchSemanticsNodes().isEmpty()
                removed && api.requests.count { it == "GET families/$FAMILY_ID/shares/overview" } > reads
            }
            compose.onNodeWithText(title).assertDoesNotExist()
            compose.onNodeWithText(UNCONFIRMED_WRITE_MESSAGE).assertExists()
            assertEquals(1, api.requests.count { it == "POST connections/con-1/revoke" })
        } finally { gate.release() }
    }

    private fun assertLostConnectionResponse(status: String) {
        openConnection(status)
        val title = if (status == "pending") "Cancel this connection request?" else "Disconnect from Other family?"
        compose.awaitText(title)
        val reads = api.requests.count { it == "GET families/$FAMILY_ID/shares/overview" }
        api.onMethodResponse("connections/con-1/revoke", "POST") {
            // A gateway loses the response after commit; the overview reflects the write.
            api.on("families/$FAMILY_ID/shares/overview", """{"items":[],"report_schedules":[]}""")
            okhttp3.mockwebserver.MockResponse().setResponseCode(503)
                .setHeader("Content-Type", "application/json").setBody("""{"detail":"Unavailable"}""")
        }
        compose.onNodeWithText(if (status == "pending") "Cancel request" else "Keep & disconnect").performClick()
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        compose.waitUntil { api.requests.count { it == "GET families/$FAMILY_ID/shares/overview" } > reads }
        compose.onNodeWithText(title).assertDoesNotExist()
        compose.waitUntil { compose.onAllNodesWithText("Other family").fetchSemanticsNodes().isEmpty() }
        assertEquals(1, api.requests.count { it == "POST connections/con-1/revoke" })
    }

}
