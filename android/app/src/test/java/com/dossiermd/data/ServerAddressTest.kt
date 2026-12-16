package com.dossiermd.data

import com.google.gson.JsonObject
import com.google.gson.JsonParser
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

// TWIN: shared vectors tests/fixtures/server_address_v1.json ↔ iOS ServerAddressTests.swift.
class ServerAddressTest {
    private val fixture: JsonObject by lazy {
        val stream = requireNotNull(javaClass.getResourceAsStream("/server_address_v1.json"))
        JsonParser.parseString(stream.bufferedReader().readText()).asJsonObject
    }

    @Test
    fun copyMatchesTheFixture() {
        val copy = fixture.getAsJsonObject("copy")
        val ours = mapOf(
            "own_server_label" to ServerAddressCopy.own_server_label,
            "dialog_title" to ServerAddressCopy.dialog_title,
            "dialog_body" to ServerAddressCopy.dialog_body,
            "address_label" to ServerAddressCopy.address_label,
            "address_placeholder" to ServerAddressCopy.address_placeholder,
            "trust_warning" to ServerAddressCopy.trust_warning,
            "connect" to ServerAddressCopy.connect,
            "checking" to ServerAddressCopy.checking,
            "cancel" to ServerAddressCopy.cancel,
            "error_empty" to ServerAddressCopy.error_empty,
            "error_https_required" to ServerAddressCopy.error_https_required,
            "error_invalid" to ServerAddressCopy.error_invalid,
            "error_unreachable" to ServerAddressCopy.errorUnreachable("{host}"),
            "signing_in_to" to ServerAddressCopy.signingInTo("{host}"),
        )
        assertEquals(copy.keySet(), ours.keys)
        for ((key, value) in ours) assertEquals(key, copy.get(key).asString, value)
        for (row in fixture.getAsJsonArray("templates").map { it.asJsonObject }) {
            val host = row.get("host").asString
            val text = when (row.get("key").asString) {
                "error_unreachable" -> ServerAddressCopy.errorUnreachable(host)
                else -> ServerAddressCopy.signingInTo(host)
            }
            assertEquals(row.get("text").asString, text)
        }
    }

    @Test
    fun normalisesEveryFixtureVector() {
        for (row in fixture.getAsJsonArray("normalize").map { it.asJsonObject }) {
            val input = row.get("input").asString
            val result = normalizeServerAddress(input)
            if (row.has("error")) {
                assertEquals(input, ServerAddress.Invalid(row.get("error").asString), result)
            } else {
                val ok = result as? ServerAddress.Ok ?: throw AssertionError("$input: $result")
                assertEquals(input, row.get("base_url").asString, ok.baseUrl)
                assertEquals(input, row.get("host").asString, ok.host)
                assertEquals(input, ok.host, serverHost(ok.baseUrl))
            }
        }
    }

    @Test
    fun aDossierMdServerAnswersTheProbe() {
        MockWebServer().use { server ->
            server.enqueue(MockResponse().setBody("""{"minimum_versions":{"android":null}}"""))
            assertTrue(probeServer(server.url("/api/").toString()))
            val request = server.takeRequest()
            assertEquals("/api/client-policy", request.path)
            assertNull("the probe never carries a credential", request.getHeader("Authorization"))
            assertEquals("android", request.getHeader("X-Client"))
        }
    }

    @Test
    fun aTypedHostsUpgradeAnswerNeverRaisesUpdateRequired() {
        ClientUpgradeState.clear()
        MockWebServer().use { server ->
            server.enqueue(
                MockResponse().setResponseCode(426).setHeader("Content-Type", "application/json")
                    .setBody("""{"detail":{"code":"client_upgrade_required"}}"""),
            )
            assertFalse(probeServer(server.url("/api/").toString()))
            assertEquals("android", server.takeRequest().getHeader("X-Client"))
        }
        assertFalse("a host the person only tried must not block the app", ClientUpgradeState.required)
    }

    @Test
    fun anythingElseFailsTheProbe() {
        for (response in listOf(
            MockResponse().setResponseCode(404),
            MockResponse().setBody("<html>a web page</html>"),
            MockResponse().setBody("""{"detail":"nope"}"""),
            // A redirect is never followed: the check must not land on a host nobody typed.
            MockResponse().setResponseCode(302).setHeader("Location", "https://elsewhere.example/api/client-policy"),
            // A valid policy padded past the read cap: the probe never holds more than 64 KB.
            MockResponse().setBody("""{"minimum_versions":{},"pad":"${"x".repeat(MAX_PROBE_BYTES)}"}"""),
        )) {
            MockWebServer().use { server ->
                server.enqueue(response)
                assertFalse(probeServer(server.url("/api/").toString()))
            }
        }
    }
}
