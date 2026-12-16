package com.dossiermd.ui

import com.dossiermd.data.ConnectionCreate
import com.google.gson.JsonParser
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class ConnectionCodeTransportTest {
    @Test fun codeOnlyCrudAndNoDurableIssueResponse() = runBlocking {
        val path = "units/$FAMILY_ID/connection-code"
        val code = "DC1-0123-4567-89AB-CDEF-GHJK"
        val fake = FakeApi().strict()
            .onMethod(path, "GET", """{"exists":false,"expires_at":null,"revoked_at":null}""")
            .onMethod(path, "POST", """{"code":"$code","expires_at":"2099-11-17T12:00:00Z"}""", 201)
            .onMethod(path, "DELETE", "", 204)
            .onMethod("units/$FAMILY_ID/connections", "POST", """{"id":"c1","status":"pending","direction":"outgoing","other_family_id":"other","other_family_name":"Relative"}""", 201)
        try {
            val ctx = org.robolectric.RuntimeEnvironment.getApplication()
            val root = java.io.File(ctx.cacheDir, "p07-connection-vault").apply { deleteRecursively(); mkdirs() }
            val vault = com.dossiermd.data.offline.OfflineVault(root) { javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES") }
            vault.setActiveScope("user", FAMILY_ID)
            vault.write("user", FAMILY_ID, "members", "[]")
            fun snapshots() = root.walkTopDown().filter { it.isFile }.associate {
                it.relativeTo(root).path to java.util.Base64.getEncoder().encodeToString(it.readBytes())
            }
            val before = snapshots()
            val api = com.dossiermd.data.offline.OfflineFallbackApi(fake.service(), vault)
            assertFalse(api.connectionCodeStatus(FAMILY_ID).exists)
            val issued = api.createConnectionCode(FAMILY_ID)
            assertEquals(code, issued.code)
            val state = ConnectionCodeState()
            assertTrue(state.publish("owner", state.begin("owner"), issued))
            api.deleteConnectionCode(FAMILY_ID)
            state.clear()
            assertNull(state.issued)
            api.requestConnection(FAMILY_ID, ConnectionCreate(connection_code = code))
            val body = JsonParser.parseString(fake.requestBodies.last().third).asJsonObject
            assertEquals(code, body["connection_code"].asString)
            assertFalse(body.has("target_family_id"))
            assertEquals("[]", vault.read("user", FAMILY_ID, "members")?.first)
            assertEquals(before, snapshots())
            root.deleteRecursively()
            val disk = ctx.filesDir.walkTopDown().filter { it.isFile }.toList()
            assertTrue(disk.none { it.readBytes().toString(Charsets.ISO_8859_1).contains(code) })
            fake.assertNoUnmatchedRequests()
        } finally { fake.stop() }
    }
    @Test fun retryRefusalsKeepTheSession() = runBlocking {
        for (status in listOf(429, 503)) {
            val fake = FakeApi().on("units/$FAMILY_ID/connection-code", """{"detail":{"message":"Wait before trying again."}}""", status)
            try {
                val repo = fake.repository()
                repo.tokens.save(com.dossiermd.data.TokenPair("access", "refresh", "bearer"))
                val owner = repo.tokens.refreshOwner()
                try { repo.api.createConnectionCode(FAMILY_ID); fail("Expected refusal") }
                catch (e: retrofit2.HttpException) { assertEquals(status, e.code()); assertEquals("Wait before trying again.", friendlyWriteError(e, "fallback")) }
                assertEquals(owner, repo.tokens.refreshOwner())
            } finally { fake.stop() }
        }
    }
}
