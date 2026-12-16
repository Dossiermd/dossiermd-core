package com.dossiermd

import com.dossiermd.data.HubTile
import com.dossiermd.data.HubWindow
import com.dossiermd.data.ReportOut
import com.dossiermd.data.SeriesRef
import com.dossiermd.data.TileResult
import com.google.gson.Gson
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Test

class HubDtoTest {
    private val gson = Gson()

    @Test
    fun missing_ancestry_is_restricted_but_explicit_false_survives() {
        val old = """{"id":"h","member_id":"m","title":"Hub","default_window":{}}"""
        org.junit.Assert.assertTrue(gson.fromJson(old, com.dossiermd.data.HubOut::class.java).inherited_private)
        org.junit.Assert.assertTrue(gson.fromJson(old, com.dossiermd.data.HubSummaryOut::class.java).inherited_private)
        val known = old.replace("\"id\"", "\"inherited_private\":false,\"id\"")
        assertFalse(gson.fromJson(known, com.dossiermd.data.HubOut::class.java).inherited_private)
    }

    @Test
    fun a_stat_tile_serialises_without_foreign_kind_fields() {
        val tile = HubTile(
            id = "t1",
            kind = "stat",
            ref = SeriesRef(domain = "measurement", key = "weight", field = "value"),
            stat = "latest",
        )
        val json = gson.toJson(tile)
        // The server rejects fields from other kinds (extra="forbid"): nulls must be omitted.
        assertFalse(json.contains("\"x\""))
        assertFalse(json.contains("\"series\""))
        assertFalse(json.contains("\"refs\""))
        assertEquals("stat", gson.fromJson(json, HubTile::class.java).kind)
    }

    @Test
    fun a_window_is_an_object() {
        val json = gson.toJson(HubWindow(preset = "90d"))
        assertEquals("{\"preset\":\"90d\"}", json)
    }

    @Test
    fun a_client_rendered_tile_result_parses_with_no_data() {
        val json = """{"tile_id":"g","kind":"glucose","status":"client",
            "window":{"start":"2026-06-30T00:00:00Z","end":"2026-09-28T00:00:00Z","preset":"90d"}}"""
        val r = gson.fromJson(json, TileResult::class.java)
        assertEquals("client", r.status)
        assertNull(r.series)
        assertNull(r.measurement_summary)
        assertNull(r.glucose_summary)
    }

    // TWIN: iOS HubDtoTests.testReportAndHubDecodeCompleteSummaries.
    @Test
    fun report_and_hub_decode_complete_summaries() {
        val summary = """{"metric_type":"blood_glucose","n":5,"policy_version":1,
            "complete":true,"percentages":{"below":0,"within":100,"above":0,"denominator":5,"denominator_unit":"readings"}}"""
        val report = """{"member_name":"Test","generated_at":"2026-10-16T10:00:00Z",
            "expires_at":"2026-10-17T10:00:00Z"}"""
        assertEquals(emptyList<Any>(), gson.fromJson(report, ReportOut::class.java).measurement_summaries)
        val out = gson.fromJson(report.dropLast(1) + """, "measurement_summaries":[$summary]}""", ReportOut::class.java)
        val tile = gson.fromJson("""{"tile_id":"g","kind":"glucose","status":"ok",
            "window":{"start":"2026-10-02T00:00:00Z","end":"2026-10-16T10:00:00Z"},
            "measurement_summary":$summary,"glucose_summary":$summary}""", TileResult::class.java)
        for (decoded in listOf(out.measurement_summaries.single(), tile.measurement_summary!!, tile.glucose_summary!!)) {
            assertEquals(5, decoded.n)
            assertEquals(1, decoded.policy_version)
            assertEquals(true, decoded.complete)
            assertEquals(100.0, decoded.percentages!!.within, 0.0)
        }
        val unavailable = gson.fromJson("""{"tile_id":"bp","kind":"stat","status":"unavailable",
            "reason":"missing_pair","window":{"start":"2026-10-02T00:00:00Z","end":"2026-10-16T10:00:00Z"},
            "measurement_summary":null,"glucose_summary":null}""", TileResult::class.java)
        assertEquals("missing_pair", unavailable.reason)
        assertNull(unavailable.measurement_summary)
        assertNull(unavailable.glucose_summary)
    }
}
