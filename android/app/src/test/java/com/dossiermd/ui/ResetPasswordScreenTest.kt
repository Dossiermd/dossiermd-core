package com.dossiermd.ui

import android.content.Intent
import android.net.Uri
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTextReplacement
import com.dossiermd.data.ApiEnv
import com.dossiermd.data.AppGson
import com.dossiermd.resetLinkFromIntent
import com.dossiermd.security.TnoCrypto
import com.google.gson.JsonParser
import java.io.File
import okhttp3.mockwebserver.MockResponse
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** An opened password-reset link, from the address to the finished reset.
 *  TWIN: web OpaqueAccountForms.test.tsx ↔ iOS ResetPasswordTests.swift. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ResetPasswordScreenTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi

    private val familyId = "5f1e2d3c-4b5a-4968-8776-a5b4c3d2e1f0"
    private val phrase = "abandon ability able about above absent absorb abstract absurd abuse access accident"
    private val bundle = ByteArray(128) { (it + 1).toByte() }

    @Before fun setup() { api = FakeApi(); PendingReset.close() }

    @After fun cleanup() { PendingReset.close(); resetOpaqueSignIn(); api.stop() }

    /** A server that starts a reset for one family this login alone can open. */
    private fun onReset(escrow: Boolean = false, escrowServer: Boolean = true) {
        api.onOpaqueSignIn("unused-password", "{}")
        api.on("auth/vault-epoch", AppGson.toJson(mapOf(
            "epoch" to fixtureGrantEpoch(), "recovery_escrow_enabled" to escrowServer, "tno_mode" to "enforce")))
        val account = FakeOpaqueAccount("maya@example.com", "unused-password")
        val pubVault = TnoCrypto.xwingKeygenDerand(bundle.copyOfRange(32, 64)).publicKey
        val wrapped = TnoCrypto.wrapRecoveryV4(phrase, familyId, bundle)
        // A real challenge is a ciphertext to the family's vault key.
        val challenge = TnoCrypto.xwingEncaps(pubVault).first
        api.onMethodResponse("auth/opaque/reset/start", "POST") { request ->
            val sent = JsonParser.parseString(request.body.readUtf8()).asJsonObject
            val (evaluated, serverPub) = account.evaluate(TnoCrypto.b64uDecode(sent.get("blinded_element").asString))
            json(200, mapOf(
                "ceremony_id" to "c1", "user_id" to "7a6b5c4d-3e2f-4a1b-9c8d-7e6f5a4b3c2d", "cred_version" to 1,
                "evaluated_element" to TnoCrypto.b64uEncode(evaluated),
                "server_public_key" to TnoCrypto.b64uEncode(serverPub),
                "families" to listOf(mapOf(
                    "family_id" to familyId, "key_epoch" to 1, "role" to "owner", "sole_key_holder" to true,
                    "pub_vault" to TnoCrypto.b64uEncode(pubVault), "possession_challenge" to TnoCrypto.b64uEncode(challenge),
                    "recovery_wrapped" to TnoCrypto.b64uEncode(wrapped), "recovery_escrow" to escrow,
                )),
            ))
        }
    }

    private fun json(code: Int, body: Any): MockResponse =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(AppGson.toJson(body))

    private fun open(token: String = "tok-1"): MainViewModel {
        val vm = testViewModel(api.repository())
        PendingReset.open(ResetLink(token, env = null))
        compose.renderScreen { AppRootContent(vm, foregroundServices = false) }
        compose.awaitText(RESET_TITLE)
        return vm
    }

    private fun startWithPassword() {
        compose.onNodeWithText("Email").performTextInput("maya@example.com")
        compose.onNodeWithText("New password").performTextInput("a brand new password")
        compose.onNodeWithText("Continue").performScrollTo().performClick()
        compose.awaitText(RESET_SOLE_HOLDER_NOTE)
    }

    private fun sentTo(path: String) = api.requestBodies.filter { it.first == "POST" && it.second == path }.map { it.third }

    @Test fun takesOnlyAnExactLinkToAnOfficialServer() {
        val file = sequenceOf(File("../tests/fixtures/reset_links_v1.json"), File("../../tests/fixtures/reset_links_v1.json")).first { it.exists() }
        val rows = JsonParser.parseString(file.readText()).asJsonObject.getAsJsonArray("links").map { it.asJsonObject }
        assertTrue(rows.size > 10)
        for (row in rows) {
            val url = row.get("url").asString
            val link = resetLinkFromUrl(url)
            assertEquals(url, row.get("region").takeUnless { it.isJsonNull }?.asString, link?.env?.id)
            assertEquals(url, row.get("token").takeUnless { it.isJsonNull }?.asString, link?.token)
        }
        assertFalse(resetLinkFromUrl("https://app.eu.dossiermd.com/reset#token=secret").toString().contains("secret"))
    }

    @Test fun aLinkReplayedFromRecentsIsNotTaken() {
        val intent = Intent(Intent.ACTION_VIEW, Uri.parse("https://app.us.dossiermd.com/reset#token=abc"))
        assertEquals(ApiEnv.PROD_US, resetLinkFromIntent(intent)?.env)
        assertNull(resetLinkFromIntent(Intent(intent).addFlags(Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY)))
        assertNull(resetLinkFromIntent(Intent(intent).setAction(Intent.ACTION_MAIN)))
    }

    @Test fun aStartedResetIsNotReplacedByAnotherLink() {
        val first = ResetLink("one", null)
        PendingReset.open(first)
        val second = ResetLink("two", null)
        PendingReset.open(second)
        assertEquals(second, PendingReset.link)
        second.busy = true
        PendingReset.open(first)
        assertEquals(second, PendingReset.link)
        // Finished, or turned into a 72-hour recovery: a newer link opens.
        second.busy = false
        second.recovering = true
        PendingReset.open(first)
        assertEquals(first, PendingReset.link)
    }

    @Test fun aLinkResetsThePasswordWithTheRecoveryPhrase() {
        onReset()
        api.onMethodResponse("auth/opaque/reset/finish", "POST") { json(200, mapOf("held" to true, "release_at" to "2026-11-09T10:00:00Z")) }
        open()
        startWithPassword()
        // This login alone can open the records: no phrase, no reset.
        compose.onNodeWithText("Reset my password").assertIsNotEnabled()
        compose.onNodeWithText("Recovery phrase").performTextInput("not the right words")
        compose.onNodeWithText("Reset my password").performScrollTo().performClick()
        compose.awaitText("That recovery phrase doesn't match this family.")
        assertTrue(sentTo("auth/opaque/reset/finish").isEmpty())

        compose.onNodeWithText("Recovery phrase").performScrollTo().performTextReplacement(phrase)
        compose.onNodeWithText("Reset my password").performScrollTo().assertIsEnabled().performClick()
        compose.awaitText(RESET_HELD_TITLE)
        compose.onNodeWithText("Your current password keeps working until then.", substring = true).assertExists()

        val start = JsonParser.parseString(sentTo("auth/opaque/reset/start").single()).asJsonObject
        assertEquals("tok-1", start.get("reset_token").asString)
        val finish = sentTo("auth/opaque/reset/finish").single()
        assertEquals("tok-1", JsonParser.parseString(finish).asJsonObject.get("reset_token").asString)
        assertEquals(1, JsonParser.parseString(finish).asJsonObject.getAsJsonArray("family_keys").size())
        // Neither secret is ever sent.
        for (body in api.requestBodies.map { it.third }) {
            assertFalse(body.contains("a brand new password"))
            assertFalse(body.contains("abandon"))
        }
        compose.onNodeWithText("Back to sign in").performScrollTo().performClick()
        compose.runOnIdle { assertNull(PendingReset.link) }
    }

    @Test fun aResetThatCanNoLongerFinishStartsAgainWithTheReason() {
        onReset()
        api.onMethodResponse("auth/opaque/reset/finish", "POST") {
            json(400, mapOf("detail" to mapOf("code" to "reset_unavailable", "message" to "This reset link has expired.")))
        }
        open()
        startWithPassword()
        compose.onNodeWithText("Recovery phrase").performTextInput(phrase)
        compose.onNodeWithText("Reset my password").performScrollTo().performClick()
        compose.awaitText("This reset link has expired.")
        compose.onNodeWithText("New password").assertExists()
        compose.onNodeWithText(RESET_NEW_LINK).assertExists()
    }

    @Test fun aPastedOfficialLinkKeepsItsRegion() {
        val pasted = pastedResetLink(" https://app.us.dossiermd.com/reset#token=abc ", ApiEnv.PROD_EU.baseUrl)
        assertEquals(ApiEnv.PROD_US, (pasted as PastedResetLink.Ready).link.env)
    }

    @Test fun aPastedLinkForAnotherPortIsAnotherServer() {
        val own = "https://nas.example.org:9443/api/"
        val refused = pastedResetLink("https://nas.example.org:8443/reset#token=abc", own) as PastedResetLink.Refused
        assertEquals(resetWrongServer("nas.example.org:8443"), refused.message)
        assertEquals("abc", (pastedResetLink("https://NAS.example.org:9443/reset#token=abc", own) as PastedResetLink.Ready).link.token)
    }

    @Test fun aLostAnswerNeverSaysToTryTheNewPassword() {
        onReset()
        api.onMethodResponse("auth/opaque/reset/finish", "POST") { json(502, "bad gateway") }
        open()
        startWithPassword()
        compose.onNodeWithText("Recovery phrase").performTextInput(phrase)
        compose.onNodeWithText("Reset my password").performScrollTo().performClick()
        compose.awaitText(RESET_OUTCOME_UNKNOWN)
    }

    @Test fun aCompatServersRefusalPointsToTheBrowser() {
        onReset()
        api.on("auth/vault-epoch", AppGson.toJson(mapOf(
            "epoch" to fixtureGrantEpoch(), "recovery_escrow_enabled" to false, "tno_mode" to "compat")))
        api.onMethodResponse("auth/opaque/reset/start", "POST") {
            json(400, mapOf("detail" to mapOf("code" to "reset_unavailable", "message" to "This reset link has expired.")))
        }
        open()
        compose.onNodeWithText("Email").performTextInput("maya@example.com")
        compose.onNodeWithText("New password").performTextInput("a brand new password")
        compose.onNodeWithText("Continue").performScrollTo().performClick()
        compose.awaitText(RESET_OPEN_IN_BROWSER)
    }

    @Test fun theSeventyTwoHourStartNeedsNoPastedLink() {
        onReset(escrow = true)
        open()
        startWithPassword()
        compose.onNodeWithText(RESET_NO_PHRASE_TITLE).performScrollTo().performClick()
        compose.onNodeWithTag("recovery.start").assertExists()
        // Nothing to paste: the link and the address are the ones already here.
        compose.onNodeWithText(RECOVERY_RESET_LINK_LABEL).assertDoesNotExist()
    }

    @Test fun theSeventyTwoHourStartIsNotOfferedWhenNoFamilyCanUseIt() {
        onReset(escrow = false)
        open()
        startWithPassword()
        compose.onNodeWithText(RESET_NO_PHRASE_TITLE).performScrollTo().performClick()
        compose.awaitText(RecoveryEscrowCopy.start_unavailable)
        compose.onNodeWithTag("recovery.start").assertDoesNotExist()
    }

    @Test fun aLinkForAnotherServerSendsNothingUntilThePersonMovesThere() {
        val vm = testViewModel(api.repository())
        PendingReset.open(ResetLink("tok-1", ApiEnv.PROD_US))
        compose.renderScreen { AppRootContent(vm, foregroundServices = false) }
        compose.awaitText(resetOtherServer(ApiEnv.PROD_US.label, signedIn = false))
        compose.onNodeWithText(resetUseRegion(ApiEnv.PROD_US.label)).assertExists()
        compose.onNodeWithText("Email").assertDoesNotExist()
        assertTrue(sentTo("auth/opaque/reset/start").isEmpty())
    }

    @Test fun thePastedLinkOnTheSignInScreenOpensTheSameScreen() {
        val vm = testViewModel(api.repository())
        compose.renderScreen { LoginScreen(vm) }
        compose.onNodeWithText("Forgot password?").performScrollTo().performClick()
        compose.onNodeWithText(PASTE_RESET_LINK).performScrollTo().performClick()
        compose.onNodeWithText(RECOVERY_RESET_LINK_LABEL).performScrollTo().performTextInput("two words")
        compose.onNodeWithText(RESET_USE_LINK).performScrollTo().performClick()
        compose.onNodeWithText(RECOVERY_RESET_LINK_INVALID).assertExists()
        // The token goes to the chosen server, so a link that names another one is refused.
        compose.onNodeWithText(RECOVERY_RESET_LINK_LABEL).performTextReplacement("https://health.example.org/reset#token=abc")
        compose.onNodeWithText(RESET_USE_LINK).performScrollTo().performClick()
        compose.onNodeWithText(resetWrongServer("health.example.org")).assertExists()
        val server = java.net.URI(vm.apiEnv.baseUrl).authority
        compose.onNodeWithText(RECOVERY_RESET_LINK_LABEL).performTextReplacement("https://$server/reset#token=abc")
        compose.onNodeWithText(RESET_USE_LINK).performScrollTo().performClick()
        compose.runOnIdle {
            assertNotNull(PendingReset.link)
            assertEquals("abc", PendingReset.link!!.token)
            assertNull(PendingReset.link!!.env)
        }
    }
}
