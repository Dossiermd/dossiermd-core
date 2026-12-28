package com.dossiermd.ui

import com.dossiermd.data.OpaquePasswordProofInterceptor
import com.dossiermd.security.OpaqueAccount
import com.dossiermd.security.TnoCrypto
import com.google.gson.Gson
import com.google.gson.JsonParser
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.mockwebserver.MockResponse
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * A login whose password is never sent can still use every password-confirmed form.
 * The body's password becomes the OPAQUE proof on the device, and the password never reaches the
 * server, whichever request carried it.
 * TWIN: iOS OpaqueAccountTests.swift.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class OpaquePasswordProofTest {
    private val email = "robert@example.test"
    private val password = "correct horse battery"
    private val account = FakeOpaqueAccount(email, password)
    private val gson = Gson()
    private lateinit var fake: FakeApi

    @After fun stop() = fake.stop()

    private fun server(secretKey: Boolean = false): FakeApi = FakeApi()
        .on("me", """{"id":"u-1","email":"Robert@Example.test","display_name":"Robert"}""")
        .on("auth/vault-keys", """{"user_id":"u-1","has_secret_key":$secretKey,"vault_epoch":{}}""")
        .onPasswordProof(account)
        .onMethod("families/fam-1/leave", "POST", "{}")
        .onMethod("auth/step-up", "POST", "{}")
        .also { fake = it }

    private fun client(): OkHttpClient {
        lateinit var client: OkHttpClient
        client = OkHttpClient.Builder()
            .addInterceptor(OpaquePasswordProofInterceptor(fake.baseUrl) { client.newCall(it).execute() })
            .build()
        return client
    }

    private fun post(client: OkHttpClient, path: String, body: String) = client.newCall(
        Request.Builder().url(fake.baseUrl + path).post(body.toRequestBody("application/json".toMediaType())).build(),
    ).execute().use { it.code to it.body!!.string() }

    private fun sent(path: String) = fake.requestBodies.filter { it.second == path }.map { JsonParser.parseString(it.third).asJsonObject }

    private fun neverOnTheWire(typed: String) =
        assertTrue("the password reached the server", fake.requestBodies.none { it.third.contains(typed) })

    @Test fun aPasswordConfirmedFormCarriesTheProofAndNeverThePassword() {
        server()
        val (code, _) = post(client(), "families/fam-1/leave", """{"password":"$password","retention":"keep"}""")
        assertEquals(200, code)
        val leave = sent("families/fam-1/leave").single()
        assertEquals("", leave.get("password").asString)
        assertEquals("keep", leave.get("retention").asString)
        assertEquals("reauth-1", leave.get("opaque_ceremony_id").asString)
        assertTrue(leave.get("opaque_ke3").asString.isNotEmpty())
        // The proof is bound to the stored address, whatever case /me shows it in.
        assertEquals(listOf("GET auth/vault-keys", "GET me", "POST auth/opaque/reauth/start", "POST families/fam-1/leave"), fake.requests.toList())
        neverOnTheWire(password)
    }

    @Test fun stepUpLeavesThePasswordFieldOut() {
        server()
        post(client(), "auth/step-up", """{"password":"$password"}""")
        val stepUp = sent("auth/step-up").single()
        assertFalse(stepUp.has("password"))
        assertEquals("reauth-1", stepUp.get("opaque_ceremony_id").asString)
        neverOnTheWire(password)
    }

    /** A mailed sign-in code lifts the account's wait, so its grant goes with the step that waits
     *  and never with the form. TWIN: iOS TnoCryptoTwinTests.testTheAccountPasswordIsNeverSent ↔ web
     *  lib/opaqueAccount.test.ts. */
    @Test fun aMailedCodesGrantGoesWithTheStartOfTheProof() {
        server()
        post(client(), "families/fam-1/leave", """{"password":"$password","preauth_nonce":"nonce-1","attempt_grant":"grant-1"}""")
        val start = sent("auth/opaque/reauth/start").single()
        assertEquals("nonce-1", start.get("preauth_nonce").asString)
        assertEquals("grant-1", start.get("attempt_grant").asString)
        val leave = sent("families/fam-1/leave").single()
        assertFalse(leave.has("preauth_nonce") || leave.has("attempt_grant"))
        // A passkey confirms without a proof, so its request still carries the grant itself.
        post(client(), "auth/step-up", """{"passkey_handle":"h","preauth_nonce":"nonce-2","attempt_grant":"grant-2"}""")
        assertEquals("grant-2", sent("auth/step-up").single().get("attempt_grant").asString)
    }

    @Test fun anEmailChangeSpendsTheGrantOnItsProof() {
        server()
        runCatching {
            kotlinx.coroutines.runBlocking {
                fake.repository().opaqueEmailChange(email, com.dossiermd.data.ChangeEmailRequest(
                    "next@example.test", "wrong horse", preauth_nonce = "nonce-1", attempt_grant = "grant-1"))
            }
        }
        assertEquals("grant-1", sent("auth/opaque/reauth/start").single().get("attempt_grant").asString)
    }

    @Test fun aWrongPasswordIsTheServersOwnRefusalAndSendsNothingProtected() {
        server()
        val (code, body) = post(client(), "families/fam-1/leave", """{"password":"wrong horse"}""")
        assertEquals(400, code)
        assertEquals(OpaqueAccount.WRONG_CURRENT_PASSWORD, JsonParser.parseString(body).asJsonObject.get("detail").asString)
        assertTrue(sent("families/fam-1/leave").isEmpty())
        neverOnTheWire("wrong horse")
    }

    @Test fun aSecretKeyAccountIsRefusedBeforeAnyExchange() {
        server(secretKey = true)
        val (code, body) = post(client(), "families/fam-1/leave", """{"password":"$password"}""")
        assertEquals(409, code)
        assertEquals(OpaqueAccount.SECRET_KEY_UNAVAILABLE, JsonParser.parseString(body).asJsonObject.get("detail").asString)
        assertEquals(listOf("GET auth/vault-keys"), fake.requests.toList())
    }

    /** An auth proxy's HTML page where the exchange's JSON should be is a failure to ask (an
     *  IOException the forms already handle), never an unchecked exception that OkHttp would
     *  rethrow on its own thread and crash the app with. */
    @Test fun aNonJsonExchangeAnswerIsATransportFailure() {
        server().onMethodResponse("auth/opaque/reauth/start", "POST") {
            MockResponse().setHeader("Content-Type", "text/html").setBody("<html>Sign in to the network</html>")
        }
        val thrown = runCatching { post(client(), "families/fam-1/leave", """{"password":"$password"}""") }.exceptionOrNull()
        assertTrue("expected an IOException, got $thrown", thrown is java.io.IOException)
        assertTrue(sent("families/fam-1/leave").isEmpty())
        neverOnTheWire(password)
    }

    /** A mistyped current password in Change password reads as the server's own 400 ("check
     *  your current one"), never as a change that may have happened; nothing is changed. */
    @Test fun aWrongCurrentPasswordInChangePasswordIsTheServersRefusal() {
        server().onMethodResponse("auth/opaque/change-password/start", "POST") { request ->
            val ke1 = JsonParser.parseString(request.body.readUtf8()).asJsonObject.get("ke1").asString
            MockResponse().setHeader("Content-Type", "application/json").setBody(gson.toJson(mapOf(
                "ceremony_id" to "change-1", "ke2" to TnoCrypto.b64uEncode(account.ke2(TnoCrypto.b64uDecode(ke1))),
                "cred_version" to 1, "evaluated_element" to "AA", "server_public_key" to "AA",
            )))
        }
        val repo = fake.repository()
        val thrown = runCatching {
            kotlinx.coroutines.runBlocking {
                repo.changeOpaquePassword(email, "wrong horse", "a brand new passphrase") { SecondFactor(null, null) }
            }
        }.exceptionOrNull()
        val http = thrown as? retrofit2.HttpException ?: throw AssertionError("expected the 400, got $thrown")
        assertEquals(400, http.code())
        assertFalse(outcomeUnknown(http))
        assertTrue(fake.requests.none { it.contains("change-password/finish") })
        neverOnTheWire("wrong horse")
    }
}
