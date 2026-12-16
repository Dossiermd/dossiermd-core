package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.HubOut
import com.dossiermd.data.HubWindow
import okhttp3.mockwebserver.MockResponse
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

/**
 * A report refusal withdraws a shown link + password in BOTH native mint dialogs.
 * Twin vectors: web `src/lib/reportAvailability.test.ts` + `ReportShareDialog.test.tsx` ↔ iOS
 * `ReportAvailabilityTests.swift`. Real JSON HTTP failures through Retrofit, never helper-only.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ReportAvailabilityTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID/members/mem-1"

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi()
    }

    @After fun cleanup() {
        OfflineState.markOnline()
        api.stop()
    }

    // --- pure twins --------------------------------------------------------------------------

    @Test fun copyIsByteIdenticalToTheTwins() {
        assertEquals("This report is unavailable.", REPORT_UNAVAILABLE_MESSAGE)
        assertEquals("This link has expired or is unavailable.", LINK_UNAVAILABLE_MESSAGE)
        assertEquals("Your records are being restored. Please try again shortly.", RESTORE_REPLAY_MESSAGE)
        assertEquals("The service is busy. Please try again shortly.", RESTORE_GATE_BUSY_MESSAGE)
        assertEquals("Try again", REPORT_RETRY_LABEL)
    }

    @Test fun withdrawalAndRecoveryMessagesMatchExactCodesOnly() {
        for (status in listOf(404, 410)) {
            assertEquals(LINK_UNAVAILABLE_MESSAGE, reportAvailabilityMessage(status, null, true))
            assertEquals(REPORT_UNAVAILABLE_MESSAGE, reportAvailabilityMessage(status, null, false))
        }
        assertEquals(RESTORE_REPLAY_MESSAGE, reportAvailabilityMessage(503, "restore_replay_pending", false))
        assertEquals(RESTORE_GATE_BUSY_MESSAGE, reportAvailabilityMessage(503, "restore_gate_busy", true))
        assertNull(reportAvailabilityMessage(409, "hub_version_conflict", false))
        assertNull(reportAvailabilityMessage(409, "private_source", false))
        assertNull(reportAvailabilityMessage(410, "file_blocked", false))
        assertNull(reportAvailabilityMessage(503, null, false))
        assertNull(reportAvailabilityMessage(409, "restore_replay_pending", false))
        assertNull(reportAvailabilityMessage(401, null, true))
    }

    @Test fun retryDelayUsesAPositiveDeltaOrTheFallback() {
        assertEquals(7L, reportRetryDelaySeconds(503, "restore_replay_pending", 7L))
        for (bad in listOf(null, 0L, -3L)) {
            assertEquals(5L, reportRetryDelaySeconds(503, "restore_replay_pending", bad))
        }
        assertEquals(7L, reportRetryDelaySeconds(503, "restore_gate_busy", 7L))
        assertEquals(1L, reportRetryDelaySeconds(503, "restore_gate_busy", null))
        assertNull(reportRetryDelaySeconds(404, null, 7L))
        assertNull(reportRetryDelaySeconds(503, null, 7L))
        assertEquals(7L, retryAfterHeaderSeconds(" 7 "))
        for (bad in listOf(null, "", "-1", "1.5", "Wed, 21 Oct 2026 07:28:00 GMT", "7s", "٧")) {
            assertNull(bad, retryAfterHeaderSeconds(bad))
        }
    }

    // Stream recovery. Twin vectors: web reportAvailability.test.ts
    // "stream recovery floors" ↔ iOS testRecoveryFrameDelaySecondsVectors.
    @Test fun recoveryFrameDelaySecondsVectors() {
        assertEquals(5L, recoveryFrameDelaySeconds("""{"code":"restore_replay_pending","retry_after_seconds":5}"""))
        assertEquals(1L, recoveryFrameDelaySeconds("""{"code":"restore_gate_busy","retry_after_seconds":1}"""))
        assertEquals(8L, recoveryFrameDelaySeconds("""{"code":"restore_replay_pending","retry_after_seconds":7.2}"""))
        assertEquals(5L, recoveryFrameDelaySeconds("""{"code":"restore_replay_pending"}"""))
        assertEquals(1L, recoveryFrameDelaySeconds("""{"code":"restore_gate_busy","retry_after_seconds":0}"""))
        assertEquals(1L, recoveryFrameDelaySeconds("""{"code":"restore_gate_busy","retry_after_seconds":-3}"""))
        assertEquals(1L, recoveryFrameDelaySeconds("""{"code":"restore_gate_busy","retry_after_seconds":"9"}"""))
        assertNull(recoveryFrameDelaySeconds("""{"code":"private_source","retry_after_seconds":5}"""))
        assertNull(recoveryFrameDelaySeconds("not json"))
        assertNull(recoveryFrameDelaySeconds("null"))
    }

    @Test fun retryReadyOnlyEnablesAfterTheWaitAndNeverRetriesItself() {
        val refusal = ReportRefusal(RESTORE_GATE_BUSY_MESSAGE, 7)
        var retries = 0
        compose.mainClock.autoAdvance = false
        compose.setContent { ReportRefusalNotice(refusal, rememberRetryReady(refusal)) { retries++ } }
        compose.mainClock.advanceTimeByFrame()
        compose.onNodeWithText(RESTORE_GATE_BUSY_MESSAGE).assertExists()
        compose.onNodeWithText(REPORT_RETRY_LABEL).assertIsNotEnabled()
        compose.mainClock.advanceTimeBy(6_000)
        compose.onNodeWithText(REPORT_RETRY_LABEL).assertIsNotEnabled()
        compose.mainClock.advanceTimeBy(1_100)
        compose.onNodeWithText(REPORT_RETRY_LABEL).assertIsEnabled()
        assertEquals("the timer only enables the control", 0, retries)
        compose.onNodeWithText(REPORT_RETRY_LABEL).performClick()
        assertEquals(1, retries)
    }

    // --- PersonScreen → physician dialog ------------------------------------------------------
    // A native mint is held behind the review (row 3), so a refusal now reaches
    // these dialogs through their real reads; neither ever shows a credential or mints.

    @Test fun personReportRefusalIsShownAndNothingMinted404() = personRefusal(404, null)
    @Test fun personReportRefusalIsShownAndNothingMinted410() = personRefusal(410, null)
    @Test fun personReportRefusalIsShownAndNothingMintedReplay503() = personRefusal(503, "restore_replay_pending")
    @Test fun personReportRefusalIsShownAndNothingMintedBusy503() = personRefusal(503, "restore_gate_busy")

    private fun personRefusal(status: Int, code: String?) {
        api.on(base, """{"id":"mem-1","display_name":"Robert","is_self":true}""")
            .on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert","is_self":true}]""")
            .onMethodResponse("$base/report-links", "GET") { refusal(status, code) }
            .onMethod("$base/report-links", "POST", CREATED)
        val repo = api.repository()
        val session = testSession()
        val vm = compose.loggedInTestViewModel(repo, session)
        try {
            compose.renderScreen { PersonScreen(vm, session, "mem-1", {}) }
            compose.awaitText("Manage")
            compose.onNodeWithText("Manage", substring = false).performClick()
            compose.awaitText(DoctorSharingCopy.ENTRY)
            compose.onNodeWithText(DoctorSharingCopy.ENTRY).performClick()
            compose.onAllNodesWithTag("doctor.flow").assertCountEquals(1)
            compose.awaitText(reportAvailabilityMessage(status, code, false)!!)
            compose.onAllNodesWithText(DoctorSharingCopy.CREATE_LINK).assertCountEquals(0)
            assertCredentialsGone()
            assertEquals("no mint", 0, api.requests.count { it == "POST $base/report-links" })
            assertEquals("access", runSessionIo { repo.tokens.accessToken() })
            assertEquals("refresh", runSessionIo { repo.tokens.refreshToken() })
            assertTrue("session survives a report refusal", vm.auth is AuthState.LoggedIn)
        } finally {
            vm.onAppBackgrounded()
        }
    }

    // --- HubShareDialog ------------------------------------------------------------------------

    @Test fun hubShareRefusalIsShownAndNothingMinted404() = hubRefusal(404, null)
    @Test fun hubShareRefusalIsShownAndNothingMinted410() = hubRefusal(410, null)
    @Test fun hubShareRefusalIsShownAndNothingMintedReplay503() = hubRefusal(503, "restore_replay_pending")
    @Test fun hubShareRefusalIsShownAndNothingMintedBusy503() = hubRefusal(503, "restore_gate_busy")

    // HubShareDialog delegates to DoctorSharingFlow, which resolves the hub and reads its
    // share preview itself; a refused share-preview read shows the refusal and mints nothing.
    private fun hubRefusal(status: Int, code: String?) {
        val hub = HubOut(
            id = "hub-1", member_id = "mem-1", title = "Health", version = 1,
            default_window = HubWindow(preset = "90d"), inherited_private = false,
        )
        api.on("families/$FAMILY_ID/hubs/hub-1", com.google.gson.Gson().toJson(hub))
            .on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert","is_self":true}]""")
            .onMethodResponse("families/$FAMILY_ID/hubs/hub-1/share-preview", "GET") { refusal(status, code) }
            .onMethod("$base/report-links", "POST", CREATED)
        val repo = api.repository()
        compose.renderScreen { HubShareDialog(repo, testSession(), hub, TimeRangeSel(preset = "90d"), {}) }
        compose.awaitText(reportAvailabilityMessage(status, code, false)!!)
        assertCredentialsGone()
        compose.onAllNodes(hasText(ReportReviewCopy.REVIEW_ACTION) and isEnabled()).assertCountEquals(0)
        assertEquals("no mint", 0, api.requests.count { it == "POST $base/report-links" })
        assertEquals("no review", 0, api.requests.count { it == "POST $base/report-preview" })
    }

    private fun assertCredentialsGone() {
        compose.onAllNodesWithText(PASSWORD, substring = true).assertCountEquals(0)
        compose.onAllNodesWithText(URL, substring = true).assertCountEquals(0)
        compose.onAllNodesWithText("Tap to copy link").assertCountEquals(0)
        compose.onAllNodesWithText("Share", substring = false).assertCountEquals(0)
    }

    private fun refusal(status: Int, code: String?): MockResponse {
        val detail = if (code == null) "\"This report is unavailable.\"" else """{"code":"$code","message":"server copy"}"""
        return MockResponse().setResponseCode(status)
            .setHeader("Content-Type", "application/json")
            .setHeader("Retry-After", "7")
            .setBody("""{"detail":$detail}""")
    }

    private companion object {
        const val URL = "https://example.test/report/tok-secret"
        const val PASSWORD = "pw-secret-123"
        const val CREATED =
            """{"id":"link","url":"$URL","password":"$PASSWORD","password_protected":true,"expires_at":"2026-12-01","created_at":"2026-10-11"}"""
    }
}
