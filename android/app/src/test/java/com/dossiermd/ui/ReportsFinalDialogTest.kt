package com.dossiermd.ui

import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.LocalRippleConfiguration
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.JsonParser
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

// A schedule's keys are sealed for its family and its own id, so both are real UUIDs here.
private const val SEALED_FAMILY = "3f0b7c1e-5a52-4c0e-9f43-0d6f6a1b2c10"
private const val S1 = "3f0b7c1e-5a52-4c0e-9f43-0d6f6a1b2c11"
private const val S2 = "3f0b7c1e-5a52-4c0e-9f43-0d6f6a1b2c12"

private fun sealedSession() = testSession().let { base ->
    base.copy(activeFamilyId = SEALED_FAMILY, me = base.me.copy(units = base.me.units.map { it.copy(id = SEALED_FAMILY) }))
}

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class ReportsFinalDialogTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()

    @Test fun retiredReplacementCannotDispatchAfterFamilyRoundtrip() {
        builder()
        val session = sealedSession()
        val old = vm.reportScheduleWrites(session)
        vm.reportScheduleWrites(session.copy(activeFamilyId = "other-family"))
        vm.reportScheduleWrites(session)
        val target = com.google.gson.Gson().fromJson(schedule(), com.dossiermd.data.ReportScheduleOut::class.java)
        compose.runOnIdle { old.replace(vm.repo, SEALED_FAMILY, target) }
        compose.waitUntil(10_000) { compose.waitForIdle(); !old.form.busy }
        assertTrue(keyUpdates().isEmpty())
    }

    @Test fun retiredCreateCannotDispatchAfterFamilyRoundtrip() {
        builder()
        val session = sealedSession()
        val old = vm.reportScheduleWrites(session)
        vm.reportScheduleWrites(session.copy(activeFamilyId = "other-family"))
        vm.reportScheduleWrites(session)
        compose.runOnIdle {
            old.open(com.dossiermd.data.ReportTemplateOut("t1", "mem-1", "Report", created_at = "2026-10-12"))
            old.email = "recipient@example.test"
            old.create(vm.repo, SEALED_FAMILY)
        }
        compose.waitUntil(10_000) { compose.waitForIdle(); !old.form.busy }
        assertTrue(posts("/report-schedules").isEmpty())
    }
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private lateinit var vm: MainViewModel
    private val session = sealedSession()
    private val showing = mutableStateOf(true)
    private val base = "families/$SEALED_FAMILY"
    private val app: android.app.Application get() = org.robolectric.RuntimeEnvironment.getApplication()
    @Before fun setup() {
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Robert"}]""")
            .on("$base/report-templates", """[{"id":"t1","member_id":"mem-1","name":"GP visit pack","sections":["profile"],"window_days":90,"created_at":"2026-08-24","selection_policy_version":"doctor-v1"}]""")
            .on("$base/report-schedules", "[]")
            .on("$base/members/mem-1/report", """{"member_name":"Robert","generated_at":"2026-08-24","expires_at":"2026-09-24","sections":["profile"]}""")
            .onMethod("$base/report-schedules/$S1", "PATCH", schedule())
    }
    @After fun stop() {
        com.dossiermd.security.VaultCustody.clearAll(app)
        com.dossiermd.security.VaultCustody.resetPinsForTest(app)
        if (::vm.isInitialized) vm.onAppBackgrounded(); ActivePerson.clear(); api.stop()
    }
    /** Sign in, with the family's keys unlocked after it: publishing a session clears earlier ones. */
    private fun signIn() {
        vm = compose.loggedInTestViewModel(api.repository(), session)
        storeTestFamilyKeys(app, SEALED_FAMILY)
    }
    @OptIn(ExperimentalMaterial3Api::class)
    private fun builder(darkLarge: Boolean = false) {
        signIn()
        compose.renderScreen(theme = if (darkLarge) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (darkLarge) 2f else 1f) {
            // Steady state for the goldens: the Weekly chip's click ripple is a platform animation the
            // test clock does not drive, so how much of it a capture shows depends on runner speed.
            CompositionLocalProvider(LocalRippleConfiguration provides null) {
                if (showing.value) ReportsScreen(vm, session)
            }
        }
        compose.awaitText("GP visit pack")
        compose.onNodeWithText("Custom report").performClick()
        compose.awaitText("Robert")
    }
    /** Requests that set S1's password: only its derived keys are sent, never the password. */
    private fun keyUpdates() = api.requestBodies.filter { it.first == "PATCH" && it.second == "$base/report-schedules/$S1" }
    /** The keys are derived off the main thread, so the request goes out only once the main looper runs again. */
    private fun awaitKeyUpdate() =
        compose.waitUntil(10_000) { org.robolectric.shadows.ShadowLooper.idleMainLooper(); keyUpdates().size == 1 }
    /** The password this device made, once its dialog shows it. */
    private fun awaitSchedulePassword(): String {
        compose.awaitText("Schedule password")
        val password = requireNotNull(vm.reportScheduleWrites(session).password).password
        compose.onNodeWithText(password).assertExists()
        return password
    }
    private fun posts(path: String) = api.requestBodies.filter { it.first == "POST" && it.second.endsWith(path) }

    @Test fun templateFailurePreservesCapturedDraftAndRetryWritesExactlyOnce() {
        builder()
        compose.onNodeWithText("Save as template").performScrollTo().performClick()
        compose.onNodeWithText("Template name").performTextInput("Cardiology visit")
        compose.onNode(hasText("Template name") and hasSetTextAction()).assertTextContains("Cardiology visit")
        compose.onNodeWithText("Save", substring = false).assertIsEnabled()
        compose.waitForIdle()
        compose.captureDialog("reports-template-final-light")
        api.onMethod("$base/report-templates", "POST", "{}", statusCode = 503, bodyDelayMs = 1500)
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Cancel", substring = false).assertIsNotEnabled().tapEvenIfDisabled()
        compose.onAllNodes(hasSetTextAction()).assertCountEquals(0)
        // A 503 may have stored the template — the canonical unknown outcome, the
        // name locked, and Retry of the same key and bytes.
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNode(hasText("Template name") and (hasSetTextAction() or isNotEnabled())).assertIsNotEnabled().assertTextContains("Cardiology visit")
        assertEquals(1, posts("/report-templates").size)
        val first = posts("/report-templates").single().third
        compose.captureDialog("reports-template-final-error-light")
        api.onMethod("$base/report-templates", "POST", """{"id":"new","member_id":"mem-1","name":"Cardiology visit","sections":[],"window_days":null,"created_at":"2026-08-24"}""", statusCode = 200, bodyDelayMs = 0)
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.waitUntil { compose.onAllNodesWithText("Save report template").fetchSemanticsNodes().isEmpty() }
        assertEquals(listOf(first, first), posts("/report-templates").map { it.third })
        assertEquals("mem-1", JsonParser.parseString(first).asJsonObject["member_id"].asString)
    }

    @Test fun scheduleDarkDoubleTextPreservesRecipientCadenceThroughFailure() {
        builder(darkLarge = true)
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Recipient email").performTextInput("robert@example.test")
        compose.onNodeWithText("Weekly", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Monthly", substring = false).assertIsDisplayed()
        compose.captureDialog("reports-schedule-final-dark-large")
        api.onMethod("$base/report-schedules", "POST", "{}", statusCode = 503, bodyDelayMs = 1500)
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText("Scheduling…")
        compose.onNodeWithText("Scheduling…").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Cancel", substring = false).assertIsNotEnabled()
        compose.onNodeWithText("Weekly", substring = false).assertIsNotEnabled()
        compose.onAllNodes(hasSetTextAction()).assertCountEquals(0)
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        val original = posts("/report-schedules").single().third
        val body = JsonParser.parseString(original).asJsonObject
        assertEquals("t1", body["template_id"].asString)
        assertEquals("robert@example.test", body["recipient_email"].asString)
        assertEquals("weekly", body["cadence"].asString)
        compose.captureDialog("reports-schedule-final-error-dark-large")
        api.onMethod("$base/report-schedules", "POST", """{"id":"$S1","template_id":"t1","member_id":"mem-1","template_name":"GP visit pack","recipient_email":"robert@example.test","cadence":"weekly","active":true,"password_set":true,"next_run_at":"2026-09-01T00:00:00Z","created_at":"2026-08-24"}""", statusCode = 200, bodyDelayMs = 0)
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.waitUntil { compose.onAllNodesWithText("Recipient email").fetchSemanticsNodes().isEmpty() }
        assertEquals(listOf(original, original), posts("/report-schedules").map { it.third })
        awaitSchedulePassword()
        compose.onNodeWithText("Schedule password", substring = false).assertIsDisplayed()
        assertEquals(2, api.requestIdempotencyKeys.size)
        assertEquals(1, api.requestIdempotencyKeys.map { it.second }.distinct().size)
    }

    @Test fun createShowsTheDeviceMadePasswordAndSendsOnlyItsKeys() {
        builder()
        api.onMethod("$base/report-schedules", "POST", """{"id":"$S1","template_id":"t1","member_id":"mem-1","template_name":"GP visit pack","recipient_email":"robert@example.test","cadence":"weekly","active":true,"password_set":true,"next_run_at":"2026-09-01T00:00:00Z","created_at":"2026-08-24"}""")
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Recipient email").performTextInput("robert@example.test")
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        val password = awaitSchedulePassword()
        compose.onNodeWithText("Links go to robert@example.test.").assertIsDisplayed()
        val body = JsonParser.parseString(posts("/report-schedules").single().third).asJsonObject
        assertEquals(setOf("template_id", "recipient_email", "cadence"), body.keySet())
        val keys = JsonParser.parseString(keyUpdates().single().third).asJsonObject["sealed_keys"].asJsonObject
        assertEquals(setOf("kdf_salt", "kdf_params", "auth_verifier", "wrapped_schedule_key"), keys.keySet())
        assertTrue(api.requestBodies.none { password in it.third })
        assertEquals(1, api.requestIdempotencyKeys.size)
        compose.onNodeWithText("Done", substring = false).performClick()
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        compose.onNode(hasText("Recipient email") and hasSetTextAction()).assert(
            SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.EditableText, androidx.compose.ui.text.AnnotatedString("")))
        compose.onNodeWithText("Monthly", substring = false).assertIsSelected()
    }

    private fun schedule(id: String = S1, status: String = "", passwordSet: Boolean = true) =
        """{"id":"$id","template_id":"t1","member_id":"mem-1","template_name":"GP visit pack","recipient_email":"robert@example.test","cadence":"weekly","active":true,"password_set":$passwordSet,"next_run_at":"2026-09-01T00:00:00Z","created_at":"2026-08-24","last_status":"$status"}"""

    @Test fun scheduleRowsUseExplicitPasswordMetadataAndVerbatimServerStatus() {
        val status = "Recipient changed. Set a new password to resume sending."
        val active = schedule("set").replace("robert@example.test", "set@example.test")
        val paused = schedule("cleared", status, passwordSet = false).replace("robert@example.test", "cleared@example.test")
        val legacy = schedule("legacy").replace("robert@example.test", "legacy@example.test").replace("\"password_set\":true,", "")
        api.on("$base/report-schedules", "[$active,$paused,$legacy]")
        builder()
        compose.awaitText(status)
        compose.onNodeWithText("set@example.test · weekly · next", substring = true).assertExists()
        compose.onNodeWithText("cleared@example.test · weekly · paused").assertExists()
        compose.onNodeWithText("cleared@example.test · weekly · next", substring = true).assertDoesNotExist()
        compose.onNodeWithText("legacy@example.test · weekly · next", substring = true).assertExists()
        compose.onNodeWithText("legacy@example.test · weekly · paused", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Set a password to resume sending this schedule.").assertDoesNotExist()
    }

    @Test fun unknownCreateLocksFieldsAndReplaysTheWholeFirstRequest() {
        builder()
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Recipient email").performTextInput("initial@example.test")
        compose.onNodeWithText("Weekly", substring = false).performClick()
        api.onMethod("$base/report-schedules", "POST", "{}", statusCode = 503)
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Recipient email").assertIsNotEnabled()
        compose.onNodeWithText("Weekly", substring = false).assertIsNotEnabled()
        compose.onAllNodes(hasSetTextAction()).assertCountEquals(0)
        val original = posts("/report-schedules").single().third
        // A caller changing public state cannot mutate the already dispatched request.
        compose.runOnIdle { vm.reportScheduleWrites(session).email = "changed@example.test"; vm.reportScheduleWrites(session).cadence = "fortnightly" }
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.waitUntil(10_000) { !vm.reportScheduleWrites(session).form.busy }
        compose.onNodeWithText("Cancel", substring = false).performClick()
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Recipient email").assertTextContains("initial@example.test")
        compose.onNodeWithText("Weekly", substring = false).assertIsSelected()
        api.onMethod("$base/report-schedules", "POST", schedule().replace("robert@example.test", "initial@example.test"), statusCode = 201)
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        awaitSchedulePassword()
        assertEquals(listOf(original, original, original), posts("/report-schedules").map { it.third })
        assertEquals(1, api.requestIdempotencyKeys.map { it.second }.distinct().size)
    }

    @Test fun unknownCreateUpdatesACompositionThatOnlyReadsTheUnknownFlag() {
        signIn()
        val writes = vm.reportScheduleWrites(session)
        writes.open(com.dossiermd.data.ReportTemplateOut("t1", "mem-1", "GP visit pack", created_at = "2026-08-24"))
        writes.email = "robert@example.test"
        compose.renderScreen { androidx.compose.material3.Text(if (writes.createUnknown) "Unknown outcome" else "No unknown outcome") }
        api.onMethod("$base/report-schedules", "POST", "{}", statusCode = 503)
        compose.runOnIdle { writes.create(vm.repo, SEALED_FAMILY) }
        compose.awaitText("Unknown outcome")
        compose.waitUntil(10_000) { !writes.form.busy }
        api.onMethod("$base/report-schedules", "POST", "{}", statusCode = 409)
        compose.runOnIdle { writes.create(vm.repo, SEALED_FAMILY) }
        compose.awaitText("No unknown outcome")
    }

    @Test fun correctedKnownRefusalBecomesTheFrozenRequestIfItsAnswerIsLost() {
        builder()
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Recipient email").performTextInput("first@example.test")
        api.onMethod("$base/report-schedules", "POST", "{}", statusCode = 422)
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText(SCHEDULE_CREATE_FAILED)
        compose.onNodeWithText("Recipient email").assertIsEnabled().performTextReplacement("corrected@example.test")
        compose.onNodeWithText("Weekly", substring = false).performClick()
        api.onMethod("$base/report-schedules", "POST", "{}", statusCode = 503)
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Recipient email").assertIsNotEnabled()
        api.onMethod("$base/report-schedules", "POST", schedule().replace("robert@example.test", "corrected@example.test"), statusCode = 201)
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        awaitSchedulePassword()
        val bodies = posts("/report-schedules").map { it.third }
        assertNotEquals(bodies[0], bodies[1])
        assertEquals(bodies[1], bodies[2])
        assertEquals("corrected@example.test", JsonParser.parseString(bodies[1]).asJsonObject["recipient_email"].asString)
        assertEquals("weekly", JsonParser.parseString(bodies[1]).asJsonObject["cadence"].asString)
        assertEquals(1, api.requestIdempotencyKeys.map { it.second }.distinct().size)
    }

    @Test fun replacementRequiresConfirmationBlocksOtherRowsAndSurvivesScreenDisposal() {
        api.on("$base/report-schedules", "[${schedule()},${schedule(S2)}]")
        api.onMethod("$base/report-schedules/$S1", "PATCH", schedule(), bodyDelayMs = 1500)
        builder()
        compose.onAllNodesWithText("New password")[0].performScrollTo().performClick()
        compose.awaitText("Replace the password?")
        assertTrue(keyUpdates().isEmpty())
        compose.onNodeWithText("Replace password", substring = false).performClick()
        compose.onAllNodesWithText("New password").fetchSemanticsNodes().forEachIndexed { i, _ ->
            compose.onAllNodesWithText("New password")[i].assertIsNotEnabled()
        }
        compose.runOnIdle { showing.value = false }
        awaitKeyUpdate()
        compose.waitUntil(10_000) { org.robolectric.shadows.ShadowLooper.idleMainLooper(); vm.reportScheduleWrites(session).password != null }
        compose.runOnIdle { showing.value = true }
        val replacement = awaitSchedulePassword()
        compose.onNodeWithText("Links go to robert@example.test.").assertIsDisplayed()
        compose.onNodeWithText("Done", substring = false).performClick()
        compose.onNodeWithText(replacement).assertDoesNotExist()
        assertEquals(1, keyUpdates().size)
    }

    @Test fun createWhoseKeysWereNotSavedRendersPausedStatusWithoutPasswordDialog() {
        val paused = schedule(status = "Set a password to resume sending this schedule.", passwordSet = false)
        api.onMethod("$base/report-schedules", "POST", paused)
        api.onMethod("$base/report-schedules/$S1", "PATCH", "{}", statusCode = 503)
        builder()
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Recipient email").performTextInput("robert@example.test")
        api.on("$base/report-schedules", "[$paused]")
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText("Set a password to resume sending this schedule.")
        compose.onNodeWithText("robert@example.test · weekly · paused").assertExists()
        compose.onNodeWithText("robert@example.test · weekly · paused · next", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Schedule password", substring = false).assertDoesNotExist()
        compose.onNodeWithText("New password").assertIsEnabled()
    }

    @Test fun scheduleReadFailureHasSectionRetryInsteadOfEmptyState() {
        api.on("$base/report-schedules", "{}", statusCode = 503)
        builder()
        compose.awaitText("We can't tell you about your email schedules yet — this didn't load. Nothing has been lost.")
        compose.onNodeWithText("No schedules — send yourself a report on a cadence.").assertDoesNotExist()
        api.on("$base/report-schedules", "[${schedule()}]")
        compose.onNodeWithText("Try again", substring = false).performScrollTo().performClick()
        compose.awaitText("New password")
    }

    @Test fun pendingCreateBlocksReplacementAndReturnsPasswordAfterDisposal() {
        api.on("$base/report-schedules", "[${schedule()}]")
        api.onMethod("$base/report-schedules", "POST", schedule(), bodyDelayMs = 1500)
        builder()
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Recipient email").performTextInput("robert@example.test")
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText("Scheduling…")
        compose.onNodeWithText("New password").assertIsNotEnabled()
        compose.runOnIdle { showing.value = false }
        compose.waitUntil(10_000) { org.robolectric.shadows.ShadowLooper.idleMainLooper(); vm.reportScheduleWrites(session).password != null }
        compose.runOnIdle { showing.value = true }
        val made = awaitSchedulePassword()
        compose.runOnIdle { showing.value = false }
        compose.runOnIdle { showing.value = true }
        assertEquals(made, awaitSchedulePassword())
        assertEquals(1, posts("/report-schedules").size)
    }

    @Test fun replacementLostResponseShowsUnconfirmedOutcome() {
        api.on("$base/report-schedules", "[${schedule()}]")
        api.onMethod("$base/report-schedules/$S1", "PATCH", "{}", statusCode = 503)
        builder()
        compose.onNodeWithText("New password").performScrollTo().performClick()
        compose.onNodeWithText("Replace password", substring = false).performClick()
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        compose.onNodeWithText(SCHEDULE_PASSWORD_REPLACE_FAILED).assertDoesNotExist()
        compose.onNodeWithText(SCHEDULE_PASSWORD_RETRY_NOTE).assertExists()
    }

    @Test fun recoveredRecipientNoteOnlyAppearsAfterUnknownOutcomeSameKeyRetry() {
        builder()
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Recipient email").performTextInput("different@example.test")
        api.onMethod("$base/report-schedules", "POST", "{}", statusCode = 503)
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        api.onMethod("$base/report-schedules", "POST", schedule(), statusCode = 201)
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        awaitSchedulePassword()
        compose.onNodeWithText(scheduleRecoveredRecipient("robert@example.test")).assertExists()
        compose.onNode(androidx.compose.ui.test.SemanticsMatcher.expectValue(
            androidx.compose.ui.semantics.SemanticsProperties.LiveRegion,
            androidx.compose.ui.semantics.LiveRegionMode.Polite) and hasText(scheduleRecoveredRecipient("robert@example.test"))).assertExists()
        assertEquals(1, api.requestIdempotencyKeys.map { it.second }.distinct().size)
    }


    @Test fun unknownCreateRetainsKeyAndDraftAcrossCloseAndReopenAndRefreshes() {
        builder()
        for (status in listOf(422, 400)) {
            val postStart = posts("/report-schedules").size
            val keyStart = api.requestIdempotencyKeys.size
            compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
            compose.onNodeWithText("Recipient email").performTextInput(" bad address@ ")
            compose.onNodeWithText("Weekly", substring = false).performClick()
            api.onMethod("$base/report-schedules", "POST", "{}", statusCode = 503)
            val reads = api.requests.count { it == "GET $base/report-schedules" }
            // A malformed body can only be frozen by an older build (no preflight then).
            val writes = vm.reportScheduleWrites(session)
            val preflight = writes.recipientPreflight
            writes.recipientPreflight = { null }
            compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
            compose.awaitText(KEYED_WRITE_UNKNOWN)
            writes.recipientPreflight = preflight
            compose.onNodeWithText(SCHEDULE_CREATE_RETRY_NOTE).assertExists()
            compose.waitUntil(10_000) { api.requests.count { it == "GET $base/report-schedules" } > reads }
            val beforeClose = api.requests.count { it == "GET $base/report-schedules" }
            compose.onNodeWithText("Cancel", substring = false).performClick()
            compose.waitUntil(10_000) { api.requests.count { it == "GET $base/report-schedules" } > beforeClose }
            compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
            compose.onNodeWithText("Recipient email").assertIsNotEnabled().assertTextContains("bad address@")
            compose.onNodeWithText(KEYED_WRITE_UNKNOWN).assertExists()
            compose.onNodeWithText(SCHEDULE_CREATE_RETRY_NOTE).assertExists()
            api.on("$base/report-schedules", "[]", contentType = "application/json")
            api.onMethod("$base/report-schedules", "POST", "{}", statusCode = status)
            compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
            compose.awaitText(SCHEDULE_CREATE_FAILED)
            compose.onNodeWithText("Recipient email").assertIsEnabled().assertTextContains("bad address@")
            compose.onNodeWithText("Weekly", substring = false).assertIsEnabled().assertIsSelected()
            compose.onNodeWithText(SCHEDULE_CREATE_RETRY_NOTE).assertDoesNotExist()
            compose.onNodeWithText("Cancel", substring = false).performClick()
            compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
            compose.onNodeWithText("Recipient email").assertIsEnabled().assertTextContains("bad address@")
            compose.onNodeWithText("Weekly", substring = false).assertIsSelected()
            compose.onNodeWithText("Recipient email").performTextReplacement("corrected@example.test")
            api.onMethod("$base/report-schedules", "POST", schedule().replace("robert@example.test", "corrected@example.test"), statusCode = 201)
            compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
            awaitSchedulePassword()
            val bodies = posts("/report-schedules").drop(postStart).map { it.third }
            assertEquals(3, bodies.size)
            assertEquals(bodies[0], bodies[1])
            assertEquals("corrected@example.test", JsonParser.parseString(bodies[2]).asJsonObject["recipient_email"].asString)
            assertEquals("weekly", JsonParser.parseString(bodies[2]).asJsonObject["cadence"].asString)
            val keys = api.requestIdempotencyKeys.drop(keyStart).map { it.second }
            assertEquals(3, keys.size)
            assertEquals(1, keys.distinct().size)
            compose.onNodeWithText("Done", substring = false).performClick()
        }
    }

    @Test fun nonJsonUnknownCreateReplayKeepsFieldsReadOnly() {
        builder()
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Recipient email").performTextInput("recipient@example.test")
        api.onMethod("$base/report-schedules", "POST", "{}", statusCode = 503)
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        api.on("$base/report-schedules", "[]", contentType = "text/html")
        api.onMethod("$base/report-schedules", "POST", "<html>Portal</html>", statusCode = 422)
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText(SCHEDULE_CREATE_FAILED)
        compose.onNodeWithText("Recipient email").assertIsNotEnabled().assertTextContains("recipient@example.test")
        compose.onNodeWithText("Monthly", substring = false).assertIsNotEnabled().assertIsSelected()
        compose.onNodeWithText(SCHEDULE_CREATE_RETRY_NOTE).assertExists()
        val bodies = posts("/report-schedules").map { it.third }
        assertEquals(2, bodies.size)
        assertEquals(bodies[0], bodies[1])
        assertEquals(2, api.requestIdempotencyKeys.size)
        assertEquals(1, api.requestIdempotencyKeys.map { it.second }.distinct().size)
    }

    @Test fun nonJsonNotFoundReplayKeepsFieldsAndKey() {
        builder()
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Recipient email").performTextInput("recipient@example.test")
        api.onMethod("$base/report-schedules", "POST", "{}", statusCode = 503)
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        api.on("$base/report-schedules", "[]", contentType = "text/html")
        api.onMethod("$base/report-schedules", "POST", "<html>Portal</html>", statusCode = 404)
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText(SCHEDULE_CREATE_FAILED)
        compose.onNodeWithText("Recipient email").assertIsNotEnabled().assertTextContains("recipient@example.test")
        compose.onNodeWithText("Monthly", substring = false).assertIsNotEnabled().assertIsSelected()
        compose.onNodeWithText(SCHEDULE_CREATE_RETRY_NOTE).assertExists()
        val bodies = posts("/report-schedules").map { it.third }
        assertEquals(2, bodies.size)
        assertEquals(bodies[0], bodies[1])
        assertEquals(2, api.requestIdempotencyKeys.size)
        assertEquals(1, api.requestIdempotencyKeys.map { it.second }.distinct().size)
    }

    @Test fun nonJsonConflictReplayKeepsFieldsAndKey() {
        builder()
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Recipient email").performTextInput("recipient@example.test")
        api.onMethod("$base/report-schedules", "POST", "{}", statusCode = 503)
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        api.on("$base/report-schedules", "[]", contentType = "text/html")
        api.onMethod("$base/report-schedules", "POST", "<html>Portal</html>", statusCode = 409)
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText(SCHEDULE_CREATE_FAILED)
        compose.onNodeWithText("Recipient email").assertIsNotEnabled().assertTextContains("recipient@example.test")
        compose.onNodeWithText("Monthly", substring = false).assertIsNotEnabled().assertIsSelected()
        compose.onNodeWithText(SCHEDULE_CREATE_RETRY_NOTE).assertExists()
        val bodies = posts("/report-schedules").map { it.third }
        assertEquals(2, bodies.size)
        assertEquals(bodies[0], bodies[1])
        assertEquals(2, api.requestIdempotencyKeys.size)
        assertEquals(1, api.requestIdempotencyKeys.map { it.second }.distinct().size)
    }

    @Test fun rateLimitedUnknownCreateReplayKeepsFieldsReadOnly() {
        builder()
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Recipient email").performTextInput("recipient@example.test")
        api.onMethod("$base/report-schedules", "POST", "{}", statusCode = 503)
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        api.onMethod("$base/report-schedules", "POST", "{}", statusCode = 429)
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText(SCHEDULE_CREATE_FAILED)
        compose.onNodeWithText("Recipient email").assertIsNotEnabled().assertTextContains("recipient@example.test")
        compose.onNodeWithText("Monthly", substring = false).assertIsNotEnabled().assertIsSelected()
        compose.onNodeWithText(SCHEDULE_CREATE_RETRY_NOTE).assertExists()
        val bodies = posts("/report-schedules").map { it.third }
        assertEquals(2, bodies.size)
        assertEquals(bodies[0], bodies[1])
        assertEquals(2, api.requestIdempotencyKeys.size)
        assertEquals(1, api.requestIdempotencyKeys.map { it.second }.distinct().size)
    }

    @Test fun droppedUnknownAttemptDoesNotRestoreItsFieldsAfterCloseAndReopen() {
        builder()
        for (status in listOf(404, 409)) {
            compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
            compose.onNodeWithText("Recipient email").performTextInput("discarded@example.test")
            compose.onNodeWithText("Weekly", substring = false).performClick()
            api.onMethod("$base/report-schedules", "POST", "{}", statusCode = 503)
            compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
            compose.awaitText(KEYED_WRITE_UNKNOWN)
            api.onMethod("$base/report-schedules", "POST", "{}", statusCode = status)
            compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
            compose.awaitText(SCHEDULE_CREATE_FAILED)
            compose.onNodeWithText("Recipient email").assertIsEnabled()
            compose.onNodeWithText(SCHEDULE_CREATE_RETRY_NOTE).assertDoesNotExist()
            compose.onNodeWithText("Cancel", substring = false).performClick()
            compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
            compose.onNode(hasText("Recipient email") and hasSetTextAction()).assert(
                SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.EditableText, androidx.compose.ui.text.AnnotatedString("")))
            compose.onNodeWithText("discarded@example.test").assertDoesNotExist()
            compose.onNodeWithText("Monthly", substring = false).assertIsSelected()
            compose.onNodeWithText("Cancel", substring = false).performClick()
        }
        val keys = api.requestIdempotencyKeys.map { it.second }
        assertEquals(keys[0], keys[1])
        assertEquals(keys[2], keys[3])
        assertNotEquals(keys[1], keys[2])
    }

    @Test fun heldSchedulePasswordIsDiscardedOnLogoutAndRelogin() {
        builder()
        api.onMethod("$base/report-schedules", "POST", schedule())
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Recipient email").performTextInput("robert@example.test")
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        val held = awaitSchedulePassword()
        compose.runOnIdle { vm.logout() }
        compose.waitUntil(10_000) { org.robolectric.shadows.ShadowLooper.idleMainLooper(); vm.auth == AuthState.LoggedOut }
        compose.publishTestSession(vm, session)
        compose.runOnIdle { showing.value = false }
        compose.runOnIdle { showing.value = true }
        compose.awaitText("Custom report")
        compose.onNodeWithText(held).assertDoesNotExist()
        assertNull(vm.reportScheduleWrites(session).password)
    }

    @Test fun lateReplacementIsDiscardedAfterLogoutAndRelogin() {
        api.on("$base/report-schedules", "[${schedule()}]")
        api.onMethod("$base/report-schedules/$S1", "PATCH", schedule(), bodyDelayMs = 1500)
        builder()
        val oldWrites = vm.reportScheduleWrites(session)
        compose.onNodeWithText("New password").performScrollTo().performClick()
        compose.onNodeWithText("Replace password", substring = false).performClick()
        awaitKeyUpdate()
        val oldForm = oldWrites.form
        compose.runOnIdle { vm.logout() }
        compose.waitUntil(10_000) { org.robolectric.shadows.ShadowLooper.idleMainLooper(); vm.auth == AuthState.LoggedOut }
        compose.publishTestSession(vm, session)
        compose.waitUntil(10_000) { org.robolectric.shadows.ShadowLooper.idleMainLooper(); !oldForm.busy }
        assertNull(oldWrites.password)
        assertNull(vm.reportScheduleWrites(session).password)
        compose.onNodeWithText("Schedule password", substring = false).assertDoesNotExist()
    }

    @Test fun firstCreateDoesNotWarnAboutReturnedRecipient() {
        builder()
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Recipient email").performTextInput("Dr Robert <Robert@EXAMPLE.test>")
        api.onMethod("$base/report-schedules", "POST", schedule(), statusCode = 201)
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        awaitSchedulePassword()
        compose.onNodeWithText(scheduleRecoveredRecipient("robert@example.test")).assertDoesNotExist()
    }

    @Test fun spentKeyStartsFreshAfterAnUnknownOutcome() {
        builder()
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Recipient email").performTextInput("different@example.test")
        for (status in listOf(503, 404, 503, 409)) {
            api.onMethod("$base/report-schedules", "POST", "{}", statusCode = status)
            compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
            compose.awaitText(if (status == 503) KEYED_WRITE_UNKNOWN else SCHEDULE_CREATE_FAILED)
        }
        api.onMethod("$base/report-schedules", "POST", schedule(), statusCode = 201)
        compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())).performClick()
        awaitSchedulePassword()
        compose.onNodeWithText(scheduleRecoveredRecipient("robert@example.test")).assertDoesNotExist()
        val keys = api.requestIdempotencyKeys.map { it.second }
        assertEquals(keys[0], keys[1])
        assertNotEquals(keys[1], keys[2])
        assertEquals(keys[2], keys[3])
        assertNotEquals(keys[3], keys[4])
    }

    @Test fun recipientChangedScheduleRemainsPausedAcrossAccountTimezoneChange() {
        val oldZone = DateFormatPrefs.timeZone
        val oldStyle = DateFormatPrefs.dateStyle
        try {
            api.on("$base/report-schedules", "[${schedule(status = "Recipient changed. Set a new password to resume sending.", passwordSet = false)}]")
            builder()
            compose.awaitText("Recipient changed. Set a new password to resume sending.")
            compose.runOnIdle { showing.value = false }
            compose.runOnIdle {
                DateFormatPrefs.timeZone = "Pacific/Honolulu"
                DateFormatPrefs.dateStyle = "ymd"
                showing.value = true
            }
            compose.awaitText("Custom report")
            compose.onNodeWithText("Custom report").performClick()
            compose.awaitText("Recipient changed. Set a new password to resume sending.")
            compose.onNodeWithText("robert@example.test · weekly · paused").assertExists()
            compose.onNodeWithText("robert@example.test · weekly · next", substring = true).assertDoesNotExist()
        } finally { DateFormatPrefs.timeZone = oldZone; DateFormatPrefs.dateStyle = oldStyle }
    }

    @Test fun passwordedScheduleNextRunUsesAccountTimezone() {
        val oldZone = DateFormatPrefs.timeZone
        val oldStyle = DateFormatPrefs.dateStyle
        try {
            api.on("$base/report-schedules", "[${schedule()}]")
            builder()
            compose.runOnIdle { showing.value = false }
            compose.runOnIdle {
                DateFormatPrefs.timeZone = "Pacific/Honolulu"
                DateFormatPrefs.dateStyle = "ymd"
                showing.value = true
            }
            compose.awaitText("Custom report")
            compose.onNodeWithText("Custom report").performClick()
            compose.awaitText("robert@example.test · weekly · next 2026-08-31")
        } finally { DateFormatPrefs.timeZone = oldZone; DateFormatPrefs.dateStyle = oldStyle }
    }

    @Test fun accountChangeInSameFamilyDiscardsOpenTemplateDraftWithoutWriting() {
        val session = mutableStateOf(sealedSession())
        val vm = compose.loggedInTestViewModel(api.repository(), session.value)
        compose.renderScreen { ReportsScreen(vm, session.value) }
        compose.awaitText("GP visit pack")
        compose.onNodeWithText("Custom report").performClick()
        compose.awaitText("Robert")
        compose.onNodeWithText("Save as template").performClick()
        compose.onNodeWithText("Template name").performTextInput("Private draft")
        compose.runOnIdle { session.value = session.value.copy(me = session.value.me.copy(id = "other-user")) }
        compose.awaitText("Custom report")
        compose.onNodeWithText("Private draft").assertDoesNotExist()
        compose.onNodeWithText("Save report template").assertDoesNotExist()
        assertTrue(posts("/report-templates").isEmpty())
    }

    // ── Inline recipient validation (TWIN: web ReportsPage.password.test.tsx ↔
    // iOS ReportScheduleValidationTests.swift). Vectors: tests/fixtures/report_recipients_v1.json.

    private val recipient422 = """{"detail":[{"loc":["body","recipient_email"],"msg":"RAW_SENTINEL","input":"SECRET_SENTINEL","type":"value_error"}]}"""
    private fun recipientField() = compose.onNode(hasText("Recipient email") and hasSetTextAction())
    private fun scheduleButton() = compose.onNode(hasText("Schedule", substring = false) and hasAnyAncestor(isDialog()))
    private fun created(email: String) = schedule().replace("robert@example.test", email)

    @Test fun invalidRecipientOnButtonAndKeyboardShowsFocusedInlineErrorWithoutAWrite() {
        builder(darkLarge = true)
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        recipientField().performTextInput("not-an-email")
        compose.onNodeWithText("Weekly", substring = false).performScrollTo().performClick()
        for (via in listOf("ime", "pointer")) {
            if (via == "ime") recipientField().performImeAction() else scheduleButton().performClick()
            compose.awaitText(REPORT_RECIPIENT_ERROR)
            recipientField().assertIsFocused().assertIsEnabled().assertTextContains("not-an-email")
                .assert(SemanticsMatcher.keyIsDefined(androidx.compose.ui.semantics.SemanticsProperties.Error))
            compose.onNodeWithText("Weekly", substring = false).assertIsSelected()
            compose.onNodeWithText(SCHEDULE_CREATE_FAILED).assertDoesNotExist()
            assertTrue(via, posts("/report-schedules").isEmpty())
            assertTrue(via, api.requestIdempotencyKeys.isEmpty())
        }
        compose.waitForIdle()
        compose.captureDialog("reports-schedule-invalid-email-dark-large")
        // Any edit clears the error; the corrected value submits once from the keyboard.
        api.onMethod("$base/report-schedules", "POST", created("recipient@example.com"), statusCode = 201)
        recipientField().performTextReplacement("recipient@example.com")
        compose.onNodeWithText(REPORT_RECIPIENT_ERROR).assertDoesNotExist()
        recipientField().performImeAction()
        awaitSchedulePassword()
        val body = JsonParser.parseString(posts("/report-schedules").single().third).asJsonObject
        assertEquals("recipient@example.com", body["recipient_email"].asString)
        assertEquals("weekly", body["cadence"].asString)
    }

    @Test fun directCreateRunsThePreflightBeforeAnyStateKeyOrRequest() {
        signIn()
        val writes = vm.reportScheduleWrites(session)
        compose.renderScreen { androidx.compose.material3.Text(writes.recipientError ?: "No recipient error") }
        val fixture = requireNotNull(javaClass.getResourceAsStream("/report_recipients_v1.json")).bufferedReader()
            .use { JsonParser.parseReader(it).asJsonObject }
        val required = fixture["local"].asJsonArray.map { it.asJsonObject }.filter { it["required"].asBoolean }
        for (v in required) {
            val value = v["value"].asString
            val expected = v["error"].takeUnless { it.isJsonNull }?.asString ?: continue
            compose.runOnIdle {
                writes.open(com.dossiermd.data.ReportTemplateOut("t1", "mem-1", "GP visit pack", created_at = "2026-08-24"))
                writes.email = value
                writes.cadence = "fortnightly"
                writes.create(vm.repo, SEALED_FAMILY)
                assertEquals(value, expected, writes.recipientError)
                assertFalse(writes.form.busy)
                assertFalse(writes.createUnknown)
                // The draft is kept exactly as typed.
                assertEquals(value, writes.email)
                assertEquals("fortnightly", writes.cadence)
                writes.dismissCreate()
            }
        }
        compose.waitForIdle()
        assertTrue(posts("/report-schedules").isEmpty())
        assertTrue(api.requestIdempotencyKeys.isEmpty())
        // A plausible value sends the fixture-trimmed text, never a rewritten one.
        api.onMethod("$base/report-schedules", "POST", created("doctor@example.test"), statusCode = 201)
        compose.runOnIdle {
            writes.open(com.dossiermd.data.ReportTemplateOut("t1", "mem-1", "GP visit pack", created_at = "2026-08-24"))
            writes.email = "\uFEFF Dr Example <Doctor@Example.test> "
            writes.create(vm.repo, SEALED_FAMILY)
            assertNull(writes.recipientError)
        }
        compose.waitUntil(10_000) { compose.waitForIdle(); writes.password != null }
        assertEquals("Dr Example <Doctor@Example.test>",
            JsonParser.parseString(posts("/report-schedules").single().third).asJsonObject["recipient_email"].asString)
    }

    @Test fun doubleSubmitAndKeyboardDuringAFlightSendOneRequest() {
        builder()
        api.onMethod("$base/report-schedules", "POST", created("robert@example.test"), statusCode = 201, bodyDelayMs = 1500)
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        recipientField().performTextInput("robert@example.test")
        val writes = vm.reportScheduleWrites(session)
        compose.runOnIdle { writes.create(vm.repo, SEALED_FAMILY); writes.create(vm.repo, SEALED_FAMILY) }
        compose.awaitText("Scheduling…")
        compose.onNodeWithText("Scheduling…").assertIsNotEnabled().tapEvenIfDisabled()
        val once = awaitSchedulePassword()
        assertEquals(1, posts("/report-schedules").size)
        // A held password blocks every other schedule write until the explicit Done.
        compose.runOnIdle { writes.create(vm.repo, SEALED_FAMILY) }
        assertEquals(1, posts("/report-schedules").size)
        compose.onNodeWithText("Done", substring = false).performClick()
        compose.onNodeWithText(once).assertDoesNotExist()
    }

    @Test fun serverRecipient422KeepsDraftAndFocus() {
        builder()
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        recipientField().performTextInput("doctor@example.test")
        compose.onNodeWithText("Weekly", substring = false).performClick()
        api.onMethod("$base/report-schedules", "POST", recipient422, statusCode = 422)
        scheduleButton().performClick()
        compose.awaitText(REPORT_RECIPIENT_ERROR)
        recipientField().assertIsEnabled().assertIsFocused().assertTextContains("doctor@example.test")
        compose.onNodeWithText("Weekly", substring = false).assertIsEnabled().assertIsSelected()
        compose.onNodeWithText(SCHEDULE_CREATE_FAILED).assertDoesNotExist()
        compose.onNodeWithText("RAW_SENTINEL", substring = true).assertDoesNotExist()
        compose.onNodeWithText("SECRET_SENTINEL", substring = true).assertDoesNotExist()
        api.onMethod("$base/report-schedules", "POST", created("gp@example.test"), statusCode = 201)
        recipientField().performTextReplacement("gp@example.test")
        scheduleButton().performClick()
        awaitSchedulePassword()
        val bodies = posts("/report-schedules").map { JsonParser.parseString(it.third).asJsonObject }
        assertEquals(listOf("doctor@example.test", "gp@example.test"), bodies.map { it["recipient_email"].asString })
        // The definite refusal kept the draft's key: the correction is the same attempt.
        assertEquals(1, api.requestIdempotencyKeys.map { it.second }.distinct().size)
    }

    @Test fun unrelated422RemainsFormError() {
        builder()
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        recipientField().performTextInput("doctor@example.test")
        api.onMethod("$base/report-schedules", "POST", """{"detail":[{"loc":["body","cadence"],"msg":"bad"},{"loc":["body","recipient_email","x"],"msg":"bad"}]}""", statusCode = 422)
        scheduleButton().performClick()
        compose.awaitText(SCHEDULE_CREATE_FAILED)
        compose.onNodeWithText(REPORT_RECIPIENT_ERROR).assertDoesNotExist()
        recipientField().assertIsEnabled().assertTextContains("doctor@example.test")
    }

    @Test fun unknownReplayBypassesNewPreflightAndUsesFrozenBody() {
        builder()
        val writes = vm.reportScheduleWrites(session)
        compose.onNodeWithText("Schedule", substring = false).performScrollTo().performClick()
        recipientField().performTextInput("not-an-email")
        compose.onNodeWithText("Weekly", substring = false).performClick()
        // The body an older build already sent (it had no preflight), whose answer was lost.
        val preflight = writes.recipientPreflight
        writes.recipientPreflight = { null }
        api.onMethod("$base/report-schedules", "POST", "{}", statusCode = 503)
        scheduleButton().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        writes.recipientPreflight = preflight
        compose.waitUntil(10_000) { !writes.form.busy }
        compose.onNodeWithText("Recipient email").assertIsNotEnabled().assertTextContains("not-an-email")
        compose.onNodeWithText("Weekly", substring = false).assertIsNotEnabled().assertIsSelected()
        compose.onNodeWithText(SCHEDULE_CREATE_RETRY_NOTE).assertExists()
        compose.waitForIdle()
        compose.captureDialog("reports-schedule-unknown-replay-light")
        val original = posts("/report-schedules").single().third
        // A proxy's HTML 422 is not DossierMD's answer: still locked, no inline error, same key.
        api.on("$base/report-schedules", "[]", contentType = "text/html")
        api.onMethod("$base/report-schedules", "POST", "<html>Portal</html>", statusCode = 422)
        scheduleButton().performClick()
        compose.awaitText(SCHEDULE_CREATE_FAILED)
        compose.onNodeWithText("Recipient email").assertIsNotEnabled()
        compose.onNodeWithText(REPORT_RECIPIENT_ERROR).assertDoesNotExist()
        // DossierMD's recipient 422 refuses the FROZEN replay: only that draft unlocks, focused.
        api.on("$base/report-schedules", "[]", contentType = "application/json")
        api.onMethod("$base/report-schedules", "POST", recipient422, statusCode = 422)
        scheduleButton().performClick()
        compose.awaitText(REPORT_RECIPIENT_ERROR)
        recipientField().assertIsEnabled().assertIsFocused().assertTextContains("not-an-email")
        compose.onNodeWithText("Weekly", substring = false).assertIsEnabled().assertIsSelected()
        compose.onNodeWithText(SCHEDULE_CREATE_RETRY_NOTE).assertDoesNotExist()
        assertEquals(listOf(original, original, original), posts("/report-schedules").map { it.third })
        // Now a NEW attempt: the preflight applies again, then the correction creates one schedule.
        scheduleButton().performClick()
        assertEquals(3, posts("/report-schedules").size)
        api.onMethod("$base/report-schedules", "POST", created("gp@example.test"), statusCode = 201)
        recipientField().performTextReplacement("gp@example.test")
        recipientField().performImeAction()
        awaitSchedulePassword()
        val bodies = posts("/report-schedules").map { it.third }
        assertEquals(4, bodies.size)
        assertEquals("gp@example.test", JsonParser.parseString(bodies[3]).asJsonObject["recipient_email"].asString)
        assertEquals("weekly", JsonParser.parseString(bodies[3]).asJsonObject["cadence"].asString)
        assertEquals(1, api.requestIdempotencyKeys.map { it.second }.distinct().size)
    }

    @Test fun staleOwnerRecipient422UpdatesNeitherErrorNorSecret() {
        builder()
        val old = vm.reportScheduleWrites(session)
        api.onMethod("$base/report-schedules", "POST", recipient422, statusCode = 422, bodyDelayMs = 1500)
        compose.runOnIdle {
            old.open(com.dossiermd.data.ReportTemplateOut("t1", "mem-1", "GP visit pack", created_at = "2026-08-24"))
            old.email = "doctor@example.test"
            old.create(vm.repo, SEALED_FAMILY)
        }
        compose.waitUntil(10_000) { posts("/report-schedules").size == 1 }
        compose.runOnIdle {
            vm.reportScheduleWrites(session.copy(activeFamilyId = "other-family"))
            vm.reportScheduleWrites(session)
        }
        compose.waitUntil(10_000) { compose.waitForIdle(); !old.form.busy }
        compose.waitForIdle()
        assertNull(old.recipientError)
        assertNull(old.password)
        assertNull(vm.reportScheduleWrites(session).recipientError)
        compose.onNodeWithText(REPORT_RECIPIENT_ERROR).assertDoesNotExist()
    }

    /** Fixed fixtures: London's DST edges, both repeated-hour instants and Kathmandu's +05:45,
     *  formatted in the ACCOUNT zone; the server's next_run_at is never rewritten (a pause PATCH
     *  carries only `active`). */
    @Test fun nextRunLabelsUseTheAccountZoneAcrossDstAndKathmandu() {
        val oldZone = DateFormatPrefs.timeZone
        val oldStyle = DateFormatPrefs.dateStyle
        val cases = listOf(
            Triple("Europe/London", "2026-03-29T00:30:00Z", "2026-03-29"),
            Triple("Europe/London", "2026-03-29T01:30:00Z", "2026-03-29"),
            Triple("Europe/London", "2026-10-25T00:30:00Z", "2026-10-25"),
            Triple("Europe/London", "2026-10-25T01:30:00Z", "2026-10-25"),
            Triple("Europe/London", "2026-10-24T23:30:00Z", "2026-10-25"),
            Triple("Asia/Kathmandu", "2026-03-29T00:30:00Z", "2026-03-29"),
            Triple("Asia/Kathmandu", "2026-10-20T18:30:00Z", "2026-10-21"),
        )
        try {
            builder()
            for (zone in listOf("Europe/London", "Asia/Kathmandu")) {
                val rows = cases.filter { it.first == zone }.mapIndexed { i, (_, at, _) ->
                    schedule("s$i").replace("robert@example.test", "r$i@example.test").replace("2026-09-01T00:00:00Z", at)
                }
                api.on("$base/report-schedules", rows.joinToString(",", "[", "]"))
                // The signed-in session installs the account context first; the account zone and
                // style then change while the screen is away (as passwordedScheduleNextRun… does).
                compose.runOnIdle { showing.value = false }
                compose.runOnIdle {
                    DateFormatPrefs.timeZone = zone
                    DateFormatPrefs.dateStyle = "ymd"
                    showing.value = true
                }
                compose.awaitText("Custom report")
                compose.onNodeWithText("Custom report").performClick()
                cases.filter { it.first == zone }.forEachIndexed { i, (_, _, label) ->
                    compose.awaitText("r$i@example.test · weekly · next $label")
                }
            }
            api.onMethod("$base/report-schedules/s0", "PATCH", schedule("s0").replace("\"active\":true", "\"active\":false"))
            compose.onAllNodesWithText("Pause", substring = false)[0].performScrollTo().performClick()
            compose.waitUntil(10_000) { api.requestBodies.any { it.first == "PATCH" } }
            val patch = JsonParser.parseString(api.requestBodies.first { it.first == "PATCH" }.third).asJsonObject
            assertEquals(setOf("active"), patch.keySet())
        } finally { DateFormatPrefs.timeZone = oldZone; DateFormatPrefs.dateStyle = oldStyle }
    }

    @Test fun reportsOffersTheOneDoctorEntryWithoutWriting() {
        signIn()
        compose.renderScreen { ReportsScreen(vm, session) }
        compose.awaitText("GP visit pack")
        compose.onNodeWithTag("doctor.entry").assertIsDisplayed().assertIsEnabled().assertTextEquals(DoctorSharingCopy.ENTRY)
        compose.onAllNodesWithTag("doctor.entry").assertCountEquals(1)
        compose.onNodeWithText(ACCESS_KINDS.first { it.key == "reports" }.copy).assertExists()
        compose.onNodeWithTag("doctor.entry").performClick()
        compose.waitForIdle()
        assertTrue(api.requestBodies.none { it.first == "POST" && listOf("/report-links", "/report-templates", "/report-schedules").any { p -> it.second.endsWith(p) } })
    }
}
