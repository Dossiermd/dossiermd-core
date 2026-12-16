package com.dossiermd.ui

import android.content.ClipDescription
import android.content.ClipboardManager
import android.content.Context
import androidx.compose.foundation.layout.Column
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import org.junit.After
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowToast

// Synthetic current policy; no deployed route or retention attestation is implied.
internal fun emailInFixture(
    enabled: Boolean = false, available: Boolean = true, stale: Boolean = false,
    address: String = "forward@example.test", id: String = "address-a", fingerprint: String = "a".repeat(64),
): String = com.google.gson.Gson().toJson(mapOf(
    "enabled" to enabled, "address" to if (enabled) address else null,
    "address_id" to if (enabled || stale) id else null,
    "setup_available" to available, "consent_current" to enabled, "consent_required" to !enabled,
    "processor_disclosure" to EMAIL_IN_TEST_DISCLOSURE, "attachments_scanned" to false,
    "processor_policy" to mapOf("version" to "2026-10-19-postmark-us-r7-v1", "fingerprint" to fingerprint,
        "processor" to "postmark", "processing_region" to "us", "retention_days" to 7,
        "disclosure" to EMAIL_IN_TEST_DISCLOSURE, "privacy_url" to "https://dossiermd.com/privacy#email-in-processor"),
))
internal const val EMAIL_IN_TEST_DISCLOSURE = "Email-in uses Postmark in the United States. Emails and attachments you forward are received and processed there before reaching your DossierMD region. Postmark retains a separate copy for 7 days. Turning Email-in off here does not remove that copy."

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class EmailInSettingsTest {
    @get:Rule val compose = createComposeRule()
    private val api = FakeApi().strict()
    private lateinit var repo: DossierMDRepository

    @After fun cleanup() {
        try { if (::repo.isInitialized) compose.clearSessionStore(repo.tokens) } finally { api.stop() }
    }

    // TWIN: web inbox.test.ts ↔ iOS EmailInConsentTests.swift.
    @Test fun processorConsentRequiresEveryInputAndFreezesThePair() {
        val fingerprint = "a".repeat(64)
        for (version in listOf(null, "", " ")) assertNull(processorConsentAction("enable", version, fingerprint, null, true, true, false))
        for (digest in listOf(null, "", "a".repeat(63), "A".repeat(64), "g".repeat(64))) assertFalse(canSubmitProcessorConsent("v1", digest, true, true, false))
        assertFalse(canSubmitProcessorConsent("v1", fingerprint, false, true, false))
        assertFalse(canSubmitProcessorConsent("v1", fingerprint, true, false, false))
        assertFalse(canSubmitProcessorConsent("v1", fingerprint, true, true, true))
        assertNull(processorConsentAction("rotate", "v1", fingerprint, null, true, true, false))
        val action = processorConsentAction("rotate", "v1", fingerprint, "old-id", true, true, false)!!
        assertEquals("old-id", action.previous_address_id)
        assertEquals("v1", action.processor_consent!!.version)
        assertEquals(fingerprint, action.processor_consent!!.fingerprint)
        assertTrue(action.processor_consent!!.accepted)
    }

    @Test fun copyAndSenderExplanationsMatchWebAndSwift() {
        assertEquals("I agree to this US processing of emails I choose to forward, including health information.", EMAIL_IN_CONSENT_LABEL)
        assertEquals("I agree to the email processing described above, including health information.", EMAIL_IN_SELF_HOSTED_CONSENT_LABEL)
        assertEquals("Agree and turn on Email-in", EMAIL_IN_ENABLE_LABEL)
        assertEquals("Not now", EMAIL_IN_NOT_NOW)
        assertEquals("Confirmed and accepted senders can be processed automatically when sender checks pass. Other emails wait for your approval.", EMAIL_IN_SENDERS_NOTE)
        assertEquals("Email-in is paused until you review the current email-processing policy. Your existing Inbox items are still available.", EMAIL_IN_PAUSED_NOTE)
        assertEquals("Email-in processing is paused. Your existing Inbox items are still available.", EMAIL_IN_PROCESSING_PAUSED_NOTE)
        assertEquals("Your forwarding address has changed. Update any forwarding rules to use your new address.", EMAIL_IN_FORWARDING_CHANGED_NOTE)
        assertEquals("Email-in receiving is unavailable on this deployment. Your existing Inbox items are still available.", EMAIL_IN_UNAVAILABLE_NOTE)
        assertEquals("Turn on Email-in to get your forwarding address, then add the address you will forward from.", EMAIL_IN_SETUP_OFF_NOTE)
        assertEquals("Check maya+lab@example.test for a confirmation email and open its link. Until confirmed, emails from this sender wait for your approval.", trustedSenderExplanation("own", false, "maya+lab@example.test"))
        assertEquals("Emails from this confirmed address can be processed automatically when sender checks pass.", trustedSenderExplanation("own", true, "unused"))
        for (confirmed in listOf(false, true)) assertEquals("You chose to accept this sender. Emails can be processed automatically when sender checks pass.", trustedSenderExplanation("accepted", confirmed, "unused"))
    }

    private fun renderConsent(fixture: String = emailInFixture(), receiving: Boolean = true, widthDp: Int = 412) {
        api.on("me/inbound-address", fixture).on("me/trusted-senders", "[]")
        repo = api.repository()
        compose.runSessionIo { repo.tokens.save(com.dossiermd.data.TokenPair("access", "refresh")) }
        compose.renderScreen(widthDp = widthDp) {
            ScreenColumn("Settings") {
                EmailInSettings(repo, testSession().copy(featureFlags = mapOf("email_in" to receiving)), {}, onOpenInbox = {})
            }
        }
        compose.awaitText(EMAIL_IN_TEST_DISCLOSURE)
    }

    @Test fun consentIsOneLabelledCheckboxWithAFullRowTouchTarget() {
        renderConsent(widthDp = 840)
        val consent = compose.onNodeWithText(EMAIL_IN_CONSENT_LABEL)
        consent.performScrollTo().assertIsOff().assertHasClickAction()
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Checkbox))
            .assertHeightIsAtLeast(48.dp)
        compose.onAllNodes(isToggleable(), useUnmergedTree = true).assertCountEquals(1)
        // Both edges of the row toggle the same control, including space outside the glyph.
        consent.performTouchInput { click(Offset(width - 1f, center.y)) }
        consent.assertIsOn()
        compose.onNodeWithText(EMAIL_IN_ENABLE_LABEL).assertIsEnabled()
        consent.performTouchInput { click(Offset(1f, center.y)) }
        consent.assertIsOff()
        compose.onNodeWithText(EMAIL_IN_ENABLE_LABEL).assertIsNotEnabled()
        assertFalse(api.requests.any { it.startsWith("POST ") })
        api.assertNoUnmatchedRequests()
    }

    @Test fun explicitConsentSendsTheDisplayedPairOnlyAfterChecking() {
        renderConsent()
        compose.onNodeWithText(EMAIL_IN_CONSENT_LABEL).assertIsOff()
        compose.onNodeWithText(EMAIL_IN_ENABLE_LABEL).assertIsNotEnabled()
        assertFalse(api.requests.any { it.startsWith("POST ") })
        api.onMethod("me/inbound-address", "POST", emailInFixture(enabled = true))
        compose.onNodeWithText(EMAIL_IN_CONSENT_LABEL).performScrollTo().performClick()
        compose.onNodeWithText(EMAIL_IN_ENABLE_LABEL).performScrollTo().performClick()
        compose.awaitText("forward@example.test")
        val body = com.google.gson.JsonParser.parseString(api.requestBodies.single { it.first == "POST" }.third).asJsonObject
        assertEquals("enable", body["action"].asString)
        val consent = body["processor_consent"].asJsonObject
        assertTrue(consent["accepted"].asBoolean)
        assertEquals("a".repeat(64), consent["fingerprint"].asString)
        assertEquals("2026-10-19-postmark-us-r7-v1", consent["version"].asString)
        api.assertNoUnmatchedRequests()
    }

    @Test fun missingFingerprintNeverExposesALegacyAddressOrActivation() {
        val json = com.google.gson.JsonParser.parseString(emailInFixture(enabled = true)).asJsonObject
        json["processor_policy"].asJsonObject.remove("fingerprint")
        renderConsent(json.toString())
        compose.onNodeWithText(EMAIL_IN_UNAVAILABLE_NOTE).assertExists()
        compose.onNodeWithText(EMAIL_IN_ENABLE_LABEL).assertDoesNotExist()
        compose.onNodeWithText("Get a new address").assertDoesNotExist()
        compose.onNodeWithText("forward@example.test").assertDoesNotExist()
        compose.onNodeWithContentDescription("Copy Your address").assertDoesNotExist()
        assertFalse(api.requests.any { it.startsWith("POST ") })
        api.assertNoUnmatchedRequests()
    }

    @Test fun notNowDoesNotSetUpOrSendMail() {
        renderConsent()
        compose.onNodeWithText(EMAIL_IN_NOT_NOW).performScrollTo().performClick()
        compose.onNodeWithText(EMAIL_IN_CONSENT_LABEL).assertDoesNotExist()
        assertFalse(api.requests.any { it.startsWith("POST ") })
        api.assertNoUnmatchedRequests()
    }

    @Test fun changedFingerprintClearsTheChoiceWithoutChangingVersion() {
        renderConsent()
        compose.onNodeWithText(EMAIL_IN_CONSENT_LABEL).performScrollTo().performClick().assertIsOn()
        val reads = api.requests.count { it == "GET me/inbound-address" }
        api.on("me/inbound-address", emailInFixture(fingerprint = "b".repeat(64)))
        compose.runOnIdle { OfflineState.markOffline(null); OfflineState.markOnline() }
        // A semantics read pumps Robolectric's main looper/recomposition; polling only the
        // HTTP log can leave the recovery LaunchedEffect undispatched.
        compose.waitUntil(5_000) {
            compose.onAllNodes(hasText(EMAIL_IN_CONSENT_LABEL) and isOff()).fetchSemanticsNodes().size == 1
        }
        assertTrue(api.requests.count { it == "GET me/inbound-address" } >= reads + 1)
        compose.onNodeWithText(EMAIL_IN_ENABLE_LABEL).assertIsNotEnabled()
        assertFalse(api.requests.any { it.startsWith("POST ") })
        api.assertNoUnmatchedRequests()
    }

    @Test fun conflictRetiresAddressAndRequiresFreshConsent() {
        renderConsent(emailInFixture(enabled = true))
        api.onMethod("me/inbound-address", "POST", """{"detail":"inbound_processor_consent_required"}""", statusCode = 409)
            .on("me/inbound-address", emailInFixture(stale = true, fingerprint = "b".repeat(64)))
        compose.onNodeWithText("Get a new address").performScrollTo().performClick()
        compose.onAllNodesWithText("Get a new address").onLast().performClick()
        compose.awaitText(EMAIL_IN_PAUSED_NOTE)
        compose.onNodeWithText("forward@example.test").assertDoesNotExist()
        compose.onNodeWithContentDescription("Copy Your address").assertDoesNotExist()
        compose.onNodeWithText(EMAIL_IN_CONSENT_LABEL).assertIsOff()
        compose.onNodeWithText(EMAIL_IN_ENABLE_LABEL).assertIsNotEnabled()
        assertEquals(1, api.requests.count { it == "POST me/inbound-address" })
        val body = com.google.gson.JsonParser.parseString(api.requestBodies.single { it.first == "POST" }.third).asJsonObject
        assertEquals("address-a", body["previous_address_id"].asString)
        assertEquals("a".repeat(64), body["processor_consent"].asJsonObject["fingerprint"].asString)
        assertEquals("2026-10-19-postmark-us-r7-v1", body["processor_consent"].asJsonObject["version"].asString)
        api.assertNoUnmatchedRequests()
    }

    @Test fun receivingOffRetainsHistoryAndSenderRevocation() {
        renderConsent(emailInFixture(enabled = true), receiving = false)
        api.on("me/trusted-senders", """[{"id":"s1","address":"maya+lab@example.test","origin":"own","confirmed":false},{"id":"s2","address":"confirmed@example.test","origin":"own","confirmed":true},{"id":"s3","address":"accepted@example.test","origin":"accepted","confirmed":false}]""")
        compose.runOnIdle { OfflineState.markOffline(null); OfflineState.markOnline() }
        compose.awaitText("maya+lab@example.test")
        compose.onNodeWithText(trustedSenderExplanation("own", false, "maya+lab@example.test")).assertExists()
        compose.onNodeWithText(trustedSenderExplanation("own", true, "confirmed@example.test")).assertExists()
        compose.onNodeWithText(trustedSenderExplanation("accepted", false, "accepted@example.test")).assertExists()
        compose.onNodeWithText("Open Inbox").assertExists()
        compose.onNodeWithText(EMAIL_IN_ENABLE_LABEL).assertDoesNotExist()
        compose.onNodeWithText("forward@example.test").assertDoesNotExist()
        api.onMethod("me/trusted-senders/s1", "DELETE", "", statusCode = 204)
        compose.onNodeWithContentDescription("Remove maya+lab@example.test").performScrollTo().performClick()
        compose.waitUntil(5_000) { api.requests.contains("DELETE me/trusted-senders/s1") }
        api.assertNoUnmatchedRequests()
    }

    @Test fun lateConsentResponseCannotRestoreAnAddressFromThePreviousPolicy() {
        renderConsent()
        val entered = kotlinx.coroutines.CompletableDeferred<Unit>()
        val answer = kotlinx.coroutines.CompletableDeferred<Unit>()
        val oldApi = repo.rawApi
        var submitted: com.dossiermd.data.InboundAddressAction? = null
        repo.rebindApi(object : com.dossiermd.data.ApiService by oldApi {
            override suspend fun updateInboundAddress(body: com.dossiermd.data.InboundAddressAction): com.dossiermd.data.InboundAddressOut {
                submitted = body
                entered.complete(Unit)
                kotlinx.coroutines.withContext(kotlinx.coroutines.NonCancellable) { answer.await() }
                return com.google.gson.Gson().fromJson(emailInFixture(enabled = true), com.dossiermd.data.InboundAddressOut::class.java)
            }
        })
        compose.onNodeWithText(EMAIL_IN_CONSENT_LABEL).performScrollTo().performClick().assertIsOn()
        compose.onNodeWithText(EMAIL_IN_ENABLE_LABEL).performScrollTo().performClick()
        compose.waitUntil(5_000) { entered.isCompleted }
        api.on("me/inbound-address", emailInFixture(fingerprint = "b".repeat(64)))
        compose.runOnIdle { OfflineState.markOffline(null); OfflineState.markOnline() }
        compose.waitUntil(5_000) {
            compose.onAllNodes(hasText(EMAIL_IN_CONSENT_LABEL) and isOff()).fetchSemanticsNodes().size == 1
        }
        val reads = api.requests.count { it == "GET me/inbound-address" }
        compose.runOnIdle { answer.complete(Unit) }
        compose.waitUntil(5_000) {
            // Rejecting the old receipt clears the form while a fresh GET is pending.
            // The HTTP log records dispatch, not delivery/recomposition. Keep asserting
            // no stale address during the wait so a transient restoration also fails.
            compose.waitForIdle()
            compose.onNodeWithText("forward@example.test").assertDoesNotExist()
            compose.onNodeWithContentDescription("Copy Your address").assertDoesNotExist()
            api.requests.count { it == "GET me/inbound-address" } >= reads + 1 &&
                compose.onAllNodes(hasText(EMAIL_IN_CONSENT_LABEL) and isOff() and isEnabled()).fetchSemanticsNodes().size == 1 &&
                compose.onAllNodes(hasText(EMAIL_IN_ENABLE_LABEL) and isNotEnabled()).fetchSemanticsNodes().size == 1
        }
        assertEquals("a".repeat(64), submitted!!.processor_consent!!.fingerprint)
        compose.onNodeWithText(EMAIL_IN_CONSENT_LABEL).assertIsOff().assertIsEnabled()
        compose.onNodeWithText("forward@example.test").assertDoesNotExist()
        compose.onNodeWithContentDescription("Copy Your address").assertDoesNotExist()
        compose.onNodeWithText(EMAIL_IN_ENABLE_LABEL).assertIsNotEnabled()
        api.assertNoUnmatchedRequests()
    }

    @Test fun accountChangeDropsCheckedStateAndALateConsentResponse() {
        api.on("me/inbound-address", emailInFixture()).on("me/trusted-senders", "[]")
        repo = api.repository()
        compose.runSessionIo { repo.tokens.save(com.dossiermd.data.TokenPair("access", "refresh")) }
        val current = androidx.compose.runtime.mutableStateOf(testSession().copy(featureFlags = mapOf("email_in" to true)))
        val entered = kotlinx.coroutines.CompletableDeferred<Unit>()
        val answer = kotlinx.coroutines.CompletableDeferred<Unit>()
        val oldApi = repo.rawApi
        repo.rebindApi(object : com.dossiermd.data.ApiService by oldApi {
            override suspend fun updateInboundAddress(body: com.dossiermd.data.InboundAddressAction): com.dossiermd.data.InboundAddressOut {
                assertEquals("a".repeat(64), body.processor_consent!!.fingerprint)
                entered.complete(Unit)
                kotlinx.coroutines.withContext(kotlinx.coroutines.NonCancellable) { answer.await() }
                return com.google.gson.Gson().fromJson(emailInFixture(enabled = true), com.dossiermd.data.InboundAddressOut::class.java)
            }
        })
        compose.renderScreen { ScreenColumn("Settings") { EmailInSettings(repo, current.value, {}) } }
        compose.awaitText(EMAIL_IN_ENABLE_LABEL)
        compose.onNodeWithText(EMAIL_IN_CONSENT_LABEL).performScrollTo().performClick()
        compose.onNodeWithText(EMAIL_IN_ENABLE_LABEL).performScrollTo().performClick()
        compose.waitUntil(5_000) { entered.isCompleted }
        compose.runSessionIo { repo.tokens.save(com.dossiermd.data.TokenPair("b-access", "b-refresh")) }
        compose.runOnIdle { current.value = current.value.copy(me = current.value.me.copy(id = "user-b")) }
        compose.awaitText(EMAIL_IN_ENABLE_LABEL)
        compose.runOnIdle { answer.complete(Unit) }
        compose.waitForIdle()
        compose.onNodeWithText(EMAIL_IN_CONSENT_LABEL).assertIsOff()
        compose.onNodeWithText("forward@example.test").assertDoesNotExist()
        compose.onNodeWithText(EMAIL_IN_ENABLE_LABEL).assertIsNotEnabled()
        api.assertNoUnmatchedRequests()
    }

    @Test fun addressCopyIsSensitiveAndConfirmsWithoutChangingTheAddress() {
        api.on("me/inbound-address", emailInFixture(enabled = true))
            .on("me/trusted-senders", "[]")
        repo = api.repository()
        kotlinx.coroutines.runBlocking { repo.tokens.save(com.dossiermd.data.TokenPair("access", "refresh")) }
        val session = testSession().copy(featureFlags = mapOf("email_in" to true))
        compose.renderScreen { Column { EmailInSettings(repo, session, onOpenHelp = {}) } }
        compose.awaitText("forward@example.test")
        compose.onNodeWithContentDescription("Copy Your address").performClick()
        val context = RuntimeEnvironment.getApplication()
        val clipboard = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        assertEquals("forward@example.test", clipboard.primaryClip!!.getItemAt(0).text.toString())
        assertTrue(clipboard.primaryClipDescription?.extras?.getBoolean(ClipDescription.EXTRA_IS_SENSITIVE) == true)
        assertEquals("Address copied", ShadowToast.getTextOfLatestToast())
        assertFalse(api.requests.any { it.startsWith("POST ") })
        api.assertNoUnmatchedRequests()
    }
}
