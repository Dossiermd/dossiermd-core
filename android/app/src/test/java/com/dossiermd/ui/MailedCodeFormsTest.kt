package com.dossiermd.ui

import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTextReplacement
import com.dossiermd.security.TnoCrypto
import com.google.gson.Gson
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.atomic.AtomicBoolean
import okhttp3.mockwebserver.MockResponse
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * Forms that run their own password exchange take a mailed sign-in code too: its grant goes with
 * the start of the exchange, once, and never with the change.
 * TWIN: web SecurityCards.test.tsx ↔ iOS OwnerAdmissionModelsTests.swift.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class MailedCodeFormsTest {
    @get:Rule val compose = createComposeRule()
    private val email = "robert@example.test"
    private val password = "correct horse battery"
    private val account = FakeOpaqueAccount(email, password)
    private val sent = ConcurrentLinkedQueue<JsonObject>()
    private val api = FakeApi()
        .on("me", Gson().toJson(testSession().me.copy(email = email)))
        .on("auth/2fa/status", """{"enabled":false}""")
        .on("auth/signin-link/exchange", """{"attempt_grant":"owner-grant","expires_in":300}""")

    @After fun stop() = api.stop()

    private fun ke2(body: JsonObject, field: String) =
        TnoCrypto.b64uEncode(account.ke2(TnoCrypto.b64uDecode(body.get(field).asString)))

    private fun answer(body: Map<String, Any?>) =
        MockResponse().setHeader("Content-Type", "application/json").setBody(Gson().toJson(body))

    /** The first attempt meets the account's wait; the ones after it get [then]. */
    private fun waitsFirst(path: String, then: (JsonObject) -> Map<String, Any?>) {
        val waited = AtomicBoolean()
        api.onMethodResponse(path, "POST") { request ->
            if (!waited.getAndSet(true)) return@onMethodResponse answer(emptyMap()).setResponseCode(429).setHeader("Retry-After", "120")
            answer(then(JsonParser.parseString(request.body.readUtf8()).asJsonObject.also(sent::add)))
        }
    }

    private fun type(label: String, value: String) =
        compose.onNode(hasText(label) and hasSetTextAction()).performScrollTo().performTextReplacement(value)

    /** The code is offered once there is a wait to lift. */
    private fun enterCode() {
        compose.awaitText("Enter sign-in code")
        compose.onNodeWithText("Enter sign-in code").performScrollTo().performClick()
        compose.onNodeWithText("Sign-in code", substring = false).performScrollTo().performTextInput("00000-00000-00000-00000-000001")
        compose.onNodeWithText("Continue", substring = false).performScrollTo().performClick()
        compose.awaitText("Sign-in code accepted")
    }

    @Test fun aPasswordChangeStartsWithTheCode() {
        api.on("auth/vault-keys", """{"user_id":"u-1","has_secret_key":false,"vault_epoch":{}}""")
        waitsFirst("auth/opaque/change-password/start") { body ->
            mapOf("ceremony_id" to "change-1", "ke2" to ke2(body, "ke1"), "cred_version" to 1,
                "evaluated_element" to "AA", "server_public_key" to "AA")
        }
        val repo = api.repository()
        val session = testSession()
        compose.renderScreen { ChangePasswordDialog(repo, me = session.me.copy(email = email)) {} }
        compose.onNodeWithText("Enter sign-in code").assertDoesNotExist()
        type("Current password", "wrong horse")
        type("New password", "a-new-password-123")
        compose.onNodeWithText("Save").performClick()
        enterCode()
        compose.onNodeWithText("Save").performClick()
        compose.waitUntil(20_000) { sent.isNotEmpty() }
        assertEquals("owner-grant", sent.single().get("attempt_grant").asString)
        // The code is spent, so the wait holds again.
        compose.awaitText("That password didn't match.")
        compose.onNodeWithText("Save").assertIsNotEnabled()
    }

    @Test fun turningRecoveryOffStartsWithTheCode() {
        api.on("auth/vault-keys", """{"user_id":"u-1","has_secret_key":false,"vault_epoch":{},"family_keys":[
            {"family_id":"$FAMILY_ID","key_epoch":1,"strict_tno":false,"recovery_escrow_active":true,"wrapped_vk":"AA","signature":"AA"}]}""")
        api.on("auth/vault-epoch", """{"epoch":null,"pub_recovery":"AA"}""")
        waitsFirst("auth/strict-tno") { body ->
            val out = mapOf("family_id" to FAMILY_ID, "strict_tno" to body.has("strict_tno"),
                "recovery_escrow_active" to false, "has_secret_key" to false)
            if (body.has("rebind_ke1")) out + mapOf("rebind_ceremony_id" to "ceremony-1", "rebind_ke2" to ke2(body, "rebind_ke1")) else out
        }
        val repo = api.repository()
        compose.renderScreen {
            androidx.compose.foundation.layout.Column {
                ZeroKnowledgeCustodyCard(repo, FAMILY_ID, email, canManage = true, offline = false)
            }
        }
        compose.awaitText(CUSTODY_TURN_OFF_RECOVERY)
        compose.onNodeWithText(CUSTODY_TURN_OFF_RECOVERY).performClick()
        val confirm = { compose.onAllNodes(hasText(CUSTODY_TURN_OFF_RECOVERY)).let { it[it.fetchSemanticsNodes().lastIndex] }.performClick() }
        type(STRICT_PROMPT_PASSWORD_LABEL, password)
        confirm()
        enterCode()
        type(STRICT_PROMPT_PASSWORD_LABEL, password)
        confirm()
        compose.waitUntil(20_000) { sent.size == 2 }
        assertEquals("owner-grant", sent.first().get("attempt_grant").asString)
        assertFalse(sent.last().has("attempt_grant"))
        // The change ended the wait, so the card asks for no other code.
        compose.waitUntil(20_000) { compose.onAllNodes(hasText(STRICT_PROMPT_PASSWORD_LABEL)).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText(CUSTODY_TURN_OFF_RECOVERY).performClick()
        type(STRICT_PROMPT_PASSWORD_LABEL, password)
        compose.onAllNodes(hasText(CUSTODY_TURN_OFF_RECOVERY)).let { it[it.fetchSemanticsNodes().lastIndex] }.assertIsEnabled()
    }
}
