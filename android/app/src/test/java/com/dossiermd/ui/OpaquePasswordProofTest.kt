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
 * Issue #46: a login whose password is never sent can still use every password-confirmed form.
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
        .onMethodResponse("auth/opaque/reauth/start", "POST") { request ->
            val ke1 = JsonParser.parseString(request.body.readUtf8()).asJsonObject.get("ke1").asString
            MockResponse().setHeader("Content-Type", "application/json").setBody(
                gson.toJson(mapOf("ceremony_id" to "reauth-1", "ke2" to TnoCrypto.b64uEncode(account.ke2(TnoCrypto.b64uDecode(ke1))))),
            )
        }
        .onMethod("families/fam-1/leave", "POST", "{}")
        .onMethod("auth/step-up", "POST", "{}")
        .onMethod("auth/change-password", "POST", "{}")
        .also { fake = it }

    private fun client(zeroKnowledge: Boolean): OkHttpClient {
        lateinit var client: OkHttpClient
        client = OkHttpClient.Builder()
            .addInterceptor(OpaquePasswordProofInterceptor({ zeroKnowledge }, fake.baseUrl) { client.newCall(it).execute() })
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
        val (code, _) = post(client(true), "families/fam-1/leave", """{"password":"$password","retention":"keep"}""")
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
        post(client(true), "auth/step-up", """{"password":"$password"}""")
        val stepUp = sent("auth/step-up").single()
        assertFalse(stepUp.has("password"))
        assertEquals("reauth-1", stepUp.get("opaque_ceremony_id").asString)
        neverOnTheWire(password)
    }

    @Test fun aWrongPasswordIsTheServersOwnRefusalAndSendsNothingProtected() {
        server()
        val (code, body) = post(client(true), "families/fam-1/leave", """{"password":"wrong horse"}""")
        assertEquals(400, code)
        assertEquals(OpaqueAccount.WRONG_CURRENT_PASSWORD, JsonParser.parseString(body).asJsonObject.get("detail").asString)
        assertTrue(sent("families/fam-1/leave").isEmpty())
        neverOnTheWire("wrong horse")
    }

    @Test fun aSecretKeyAccountIsRefusedBeforeAnyExchange() {
        server(secretKey = true)
        val (code, body) = post(client(true), "families/fam-1/leave", """{"password":"$password"}""")
        assertEquals(409, code)
        assertEquals(OpaqueAccount.SECRET_KEY_UNAVAILABLE, JsonParser.parseString(body).asJsonObject.get("detail").asString)
        assertEquals(listOf("GET auth/vault-keys"), fake.requests.toList())
    }

    @Test fun theLegacyPasswordChangeIsNeverSent() {
        server()
        val (code, body) = post(client(true), "auth/change-password", """{"current_password":"$password","new_password":"next one"}""")
        assertEquals(409, code)
        assertEquals(OpaqueAccount.PASSWORD_CHANGE_NOT_PREPARED, JsonParser.parseString(body).asJsonObject.get("detail").asString)
        assertTrue(fake.requests.isEmpty())
    }

    @Test fun aPasswordAccountsFormIsUntouched() {
        server()
        post(client(false), "families/fam-1/leave", """{"password":"$password"}""")
        assertEquals(listOf("POST families/fam-1/leave"), fake.requests.toList())
        assertEquals(password, sent("families/fam-1/leave").single().get("password").asString)
    }
}
