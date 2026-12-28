package com.dossiermd.ui

import com.dossiermd.data.AppGson
import com.dossiermd.data.ApiService
import com.dossiermd.data.SealedDocumentLinkPrepare
import com.dossiermd.data.Me
import com.dossiermd.data.Session
import com.dossiermd.data.offline.OfflineFallbackApi
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import java.util.concurrent.atomic.AtomicReference
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import retrofit2.HttpException
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/** Twins: iOS PrivateEgressTests ↔ web components/PrivateEgress.test.tsx.
 * HTTP refusals are not queued and do not end a session. */
class PrivateEgressTest {
    @get:Rule val tmp = TemporaryFolder()

    @Test fun only_private_codes_block_sharing_and_refusals_preserve_local_state() = runBlocking {
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        vault.setActiveScope("u1", "f1")
        vault.write("u1", "f1", "hubs", "retained layout")
        val queue = vault.queue("u1")
        val capture = OfflineQueue.PendingWrite("capture-key-aaaa", "measurement", "f1", "measurements", "{}", 1)
        queue.enqueue(capture)
        val session = Session(me = Me(id = "u1", email = "a@example.com", display_name = "A", units = emptyList()), activeFamilyId = "f1", selfMemberId = "m1")
        val credential = AtomicReference("existing-session")
        val scope = CoroutineScope(Dispatchers.Unconfined)
        val server = MockWebServer().apply { start() }
        val client = OkHttpClient.Builder().addInterceptor { chain ->
            chain.proceed(chain.request().newBuilder().header("Authorization", "Bearer ${credential.get()}").build())
        }.build()
        try {
            val raw = Retrofit.Builder().baseUrl(server.url("/")).client(client)
                .addConverterFactory(GsonConverterFactory.create(AppGson)).build().create(ApiService::class.java)
            val api = OfflineFallbackApi(raw, vault, scope)
            for ((status, code) in listOf(409 to "private_source", 422 to "private_source", 409 to "other_conflict", 404 to "unavailable", 422 to "invalid", 404 to "feature not available")) {
                server.enqueue(MockResponse().setResponseCode(status).setHeader("Content-Type", "application/json")
                    .setBody(if (code == "feature not available") """{"detail":"feature not available"}"""
                        else """{"detail":{"code":"$code","message":"Refused"}}"""))
                val result = runCatching { api.prepareDocumentLink("f1", "d1", SealedDocumentLinkPrepare(14, true), null) }
                val error = result.exceptionOrNull() as HttpException
                assertEquals(status, error.code())
                assertFalse(com.dossiermd.data.offline.OfflinePolicy.isSessionRejected(error))
                assertEquals(if (status == 409 && code == "private_source")
                    "This item contains private information and cannot be shared."
                    else if (code == "feature not available") "This action is no longer available for this family."
                    else "Refused",
                    friendlyWriteError(error, "Fallback"))
                assertEquals("retained layout", vault.read("u1", "f1", "hubs")?.first)
                assertEquals(listOf(capture), queue.snapshot())
                assertEquals("u1", session.me.id)
                assertEquals("existing-session", credential.get())
                assertEquals("/families/f1/documents/d1/share-links/prepare", server.takeRequest().path)
            }
            assertEquals(6, server.requestCount) // no refresh, teardown or queued share
        } finally {
            scope.cancel()
            client.dispatcher.executorService.shutdownNow()
            client.connectionPool.evictAll()
            server.shutdown()
        }
    }
}
