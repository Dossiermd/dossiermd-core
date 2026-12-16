package com.dossiermd.data

import com.dossiermd.ui.FAMILY_ID
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.intakeDetailLines
import com.dossiermd.runBlockingWithTimeout
import com.google.gson.Gson
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.mockwebserver.MockResponse
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * Intake read models over the real Retrofit + Gson transport: the metadata-only summary page
 * through the keyset `X-Next-Cursor` adapter, and the per-submission detail whose `answers` is the RAW
 * saved JSON — a legacy row can carry a number, an object or an unknown string as `code_system`,
 * and that must decode and render instead of failing the read. TWIN: iOS `IntakePageTests.swift`.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class IntakePageTest {
    private val list = "families/$FAMILY_ID/intake-submissions"

    private val legacyDetail = """{"id":"sub-1","member_id":"mem-1","status":"pending","source":"link",
        "created_at":"2026-10-16T12:00:00Z","applied_at":null,"summary":{"conditions":3,"allergies":1},
        "answers":{"conditions":[{"label":"Asthma","code_system":7,"code":"J45"},
                                 {"label":"Gout","code_system":{"legacy":true}},
                                 {"label":"Migraine","code_system":"old-system"}],
                   "allergies":[{"substance":"Penicillin","code_system":null}]}}"""

    @Test fun aLegacyDetailDecodesWithItsRawCodeSystemsIntact() {
        val out = Gson().fromJson(legacyDetail, IntakeSubmissionOut::class.java)
        @Suppress("UNCHECKED_CAST")
        val conditions = out.answers!!["conditions"] as List<Map<String, Any?>>
        assertEquals(7.0, conditions[0]["code_system"])
        assertEquals(mapOf("legacy" to true), conditions[1]["code_system"])
        assertEquals("old-system", conditions[2]["code_system"])
        assertEquals(mapOf("conditions" to 3, "allergies" to 1), out.summary)
        assertEquals(listOf("Conditions" to "Asthma, Gout, Migraine", "Allergies" to "Penicillin"), intakeDetailLines(out.answers))
    }

    @Test fun theDetailReadsThroughTheRealTransport() = runBlockingWithTimeout {
        val api = FakeApi().strict().on("$list/sub-1", legacyDetail)
        try {
            val out = api.repository().intakeSubmission(FAMILY_ID, "sub-1")
            assertEquals("sub-1", out.id)
            @Suppress("UNCHECKED_CAST")
            val conditions = out.answers!!["conditions"] as List<Map<String, Any?>>
            assertEquals(mapOf("legacy" to true), conditions[1]["code_system"])
            assertEquals(listOf("GET $list/sub-1"), api.requests.toList())
        } finally { api.stop() }
    }

    @Test fun theSummaryPageCarriesNoAnswersAndFollowsTheCursorWithTheSameFilters() = runBlockingWithTimeout {
        val api = FakeApi().strict()
        api.onMethodResponse(list, "GET") { request ->
            val cursor = request.requestUrl?.queryParameter("cursor")
            val body = if (cursor == null) {
                """[{"id":"sub-2","member_id":"mem-1","status":"pending","source":"link","created_at":"2026-10-16T12:00:00Z","applied_at":null}]"""
            } else {
                """[{"id":"sub-1","member_id":"mem-1","status":"pending","source":"invite","created_at":"2026-10-15T12:00:00Z"}]"""
            }
            MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody(body)
                .apply { if (cursor == null) setHeader(NEXT_CURSOR_HEADER, "older") }
        }
        try {
            val window = api.repository().intakeSubmissionHistory(FAMILY_ID, memberId = "mem-1", status = "pending")
            assertTrue(window.complete)
            assertNull(window.nextCursor)
            assertEquals(listOf("sub-2", "sub-1"), window.items.map { it.id })
            assertEquals("invite", window.items[1].source)
            val urls = api.requestUrls.map { it.toHttpUrl() }
            assertEquals(listOf(null, "older"), urls.map { it.queryParameter("cursor") })
            for (url in urls) {
                assertEquals("mem-1", url.queryParameter("member_id"))
                assertEquals("pending", url.queryParameter("status"))
                assertEquals("$HISTORY_PAGE_LIMIT", url.queryParameter("limit"))
            }
            // The summary row has no answers field to fill: the list never carries them.
            assertFalse(IntakeSubmissionSummaryOut::class.java.declaredFields.any { it.name == "answers" || it.name == "summary" })
        } finally { api.stop() }
    }

    @Test fun aRefusedFirstPageIsTheReadFailureAndALaterOneKeepsThePrefix() = runBlockingWithTimeout {
        val api = FakeApi().strict()
        api.onMethodResponse(list, "GET") { request ->
            if (request.requestUrl?.queryParameter("cursor") == null) {
                MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json")
                    .setHeader(NEXT_CURSOR_HEADER, "c1")
                    .setBody("""[{"id":"sub-1","member_id":"mem-1","status":"pending","source":"link","created_at":"2026-10-16T12:00:00Z"}]""")
            } else {
                MockResponse().setResponseCode(422).setHeader("Content-Type", "application/json")
                    .setBody("""{"detail":{"code":"invalid_history_cursor","message":"x"}}""")
            }
        }
        try {
            val window = api.repository().intakeSubmissionHistory(FAMILY_ID, memberId = "mem-1", status = "pending")
            assertFalse(window.complete)
            assertEquals("c1", window.nextCursor)
            assertEquals(listOf("sub-1"), window.items.map { it.id })
        } finally { api.stop() }
        val refused = FakeApi().strict().on(list, """{"detail":"feature not available"}""", 404)
        try {
            val error = runCatching { refused.repository().intakeSubmissionHistory(FAMILY_ID, memberId = "mem-1", status = "pending") }.exceptionOrNull()
            assertEquals(404, (error as retrofit2.HttpException).code())
        } finally { refused.stop() }
    }

    @Test fun theLinkModelsCarryTheUseLimit() {
        val out = Gson().fromJson(
            """{"id":"l","member_id":"mem-1","expires_at":"2026-10-30T12:00:00Z","created_at":"2026-01-16T12:00:00Z","use_count":150,"max_uses":150}""",
            IntakeLinkOut::class.java,
        )
        assertEquals(150, out.use_count)
        assertEquals(150, out.max_uses)
        assertEquals(10, Gson().toJsonTree(IntakeLinkCreate()).asJsonObject.get("max_uses").asInt)
    }
}
