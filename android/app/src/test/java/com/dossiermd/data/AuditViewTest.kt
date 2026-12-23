package com.dossiermd.data

import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/** TWIN: web api.test.ts / iOS AuditViewTests. Activity and JSON export keep all rows. */
class AuditViewTest {
    private val server = MockWebServer()
    private fun api(): ApiService = Retrofit.Builder()
        .baseUrl(server.url("/"))
        .addConverterFactory(GsonConverterFactory.create(AppGson))
        .build()
        .create(ApiService::class.java)

    @After fun stop() = server.shutdown()

    @Test fun recentChangesCombinesTheExistingQueryFilters() = runBlocking {
        server.enqueue(MockResponse().setBody("[]"))
        assertEquals(emptyList<AuditEntryOut>(), api().auditLog(
            "f1", 6, "older", "record_create", "system", "Action recorded.",
            "2026-10-16T09:00:00Z", "2026-10-16T10:00:00Z", view = "recent_changes",
        ).historyPage().items)
        val sent = server.takeRequest()
        val url = requireNotNull(sent.requestUrl)
        assertEquals("GET", sent.method)
        assertEquals("/families/f1/audit", url.encodedPath)
        assertEquals("recent_changes", url.queryParameter("view"))
        assertEquals("6", url.queryParameter("limit"))
        assertEquals("older", url.queryParameter("cursor"))
        assertEquals("record_create", url.queryParameter("action"))
        assertEquals("system", url.queryParameter("actor"))
        assertEquals("Action recorded.", url.queryParameter("q"))
        assertEquals("2026-10-16T09:00:00Z", url.queryParameter("start"))
        assertEquals("2026-10-16T10:00:00Z", url.queryParameter("end"))
    }

    @Test fun oldPositionalLedgerAndExportCallsOmitViewAndExplicitAllIsSupported() = runBlocking {
        val api = api()
        repeat(3) { server.enqueue(MockResponse().setBody("[]")) }
        api.auditLog("f1", 100, null, null, "people", "record", null, null)
        assertNull(server.takeRequest().requestUrl?.queryParameter("view"))
        api.auditLog("f1", limit = 500, cursor = "older", actor = "system")
        val export = requireNotNull(server.takeRequest().requestUrl)
        assertEquals("500", export.queryParameter("limit"))
        assertEquals("older", export.queryParameter("cursor"))
        assertNull(export.queryParameter("view"))
        api.auditLog("f1", view = "all")
        assertEquals("all", server.takeRequest().requestUrl?.queryParameter("view"))
    }
}
