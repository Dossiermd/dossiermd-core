package com.dossiermd

import com.dossiermd.data.GlucoseReading
import com.dossiermd.data.LibreLinkUpException
import com.dossiermd.data.buildGlucoseDrafts
import com.dossiermd.data.hostForRegion
import com.dossiermd.data.parseLibreTs
import com.dossiermd.data.readingTs
import java.time.Instant
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

/**
 * Pure-logic tests for the on-device CGM helpers — the twin of the backend
 * `app/services/libreview.py` (region guard, timestamp rules, original mg/dL, minute-dedup) and
 * of its tests (tests/test_libreview.py, tests/test_integrations_libreview.py). Keep in lockstep.
 */
class CgmMappingTest {

    // --- Region host guard (SSRF defence) — twin of _host_for_region -----------------------

    @Test
    fun hostForRegion_happy_path() {
        assertEquals("api.libreview.io", hostForRegion(null))
        assertEquals("api.libreview.io", hostForRegion(""))
        assertEquals("api-eu.libreview.io", hostForRegion("eu"))
        assertEquals("api-us.libreview.io", hostForRegion("us"))
    }

    @Test
    fun hostForRegion_rejects_injection() {
        // Same 7 negatives as the Python test — authority/path separators, odd case/length.
        for (bad in listOf("eu/evil", "eu.attacker.com", "EU", "a", "toolongregionx", "eu:443", "../eu")) {
            try {
                hostForRegion(bad)
                fail("expected LibreLinkUpException for region '$bad'")
            } catch (_: LibreLinkUpException) {
                // expected
            }
        }
    }

    // --- Timestamp parsing (FactoryTimestamp is UTC and preferred) --------------------------

    @Test
    fun readingTs_prefers_factory_timestamp_utc() {
        // Timestamp is device-local (BST 10:46), FactoryTimestamp is the true UTC (9:46).
        val item = JSONObject()
            .put("Timestamp", "5/27/2025 10:46:00 AM")
            .put("FactoryTimestamp", "5/27/2025 9:46:00 AM")
        assertEquals(Instant.parse("2025-05-27T09:46:00Z"), readingTs(item))
    }

    @Test
    fun readingTs_falls_back_to_timestamp_when_no_factory() {
        val item = JSONObject().put("Timestamp", "5/27/2025 9:46:00 AM")
        assertEquals(Instant.parse("2025-05-27T09:46:00Z"), readingTs(item))
    }

    @Test
    fun parseTs_handles_both_formats_and_rejects_garbage() {
        assertEquals(Instant.parse("2025-05-27T09:46:00Z"), parseLibreTs("5/27/2025 9:46 AM"))
        assertEquals(Instant.parse("2025-05-27T09:46:05Z"), parseLibreTs("5/27/2025 9:46:05 AM"))
        assertNull(parseLibreTs(null))
        assertNull(parseLibreTs(""))
        assertNull(parseLibreTs("garbage"))
    }

    // --- buildGlucoseDrafts: originals + minute-dedup + watermark + overwrite ------------------

    private fun rd(iso: String, mgdl: Double) = GlucoseReading(Instant.parse(iso), mgdl)

    @Test
    fun preserves_mgdl_and_stamps_device_glucose() {
        val drafts = buildGlucoseDrafts(
            listOf(
                rd("2024-03-01T09:00:00Z", 90.0),
                rd("2024-03-01T09:15:00Z", 95.0),
                rd("2024-03-01T09:30:00Z", 100.0),
            ),
            "m1",
            watermark = null,
        )
        assertEquals(3, drafts.size)
        // Original provider numbers reach the server without conversion.
        assertEquals(90.0, drafts[0].value, 0.0)
        assertEquals(95.0, drafts[1].value, 0.0)
        assertEquals(100.0, drafts[2].value, 0.0)
        assertTrue(
            drafts.all {
                it.member_id == "m1" &&
                    it.metric_type == "blood_glucose" &&
                    it.unit == "mg/dL" &&
                    it.source == "device" &&
                    it.overwrite
            },
        )
    }

    @Test fun drafts_preserve_mgdl_without_rounding() {
        val drafts = buildGlucoseDrafts(
            listOf(rd("2026-10-03T09:00:01Z", 90.091)), "p", null,
            nowMillis = Instant.parse("2026-10-03T10:00:00Z").toEpochMilli(),
        )
        assertEquals(90.091, drafts.single().value, 0.0)
        assertEquals("mg/dL", drafts.single().unit)
        assertEquals("2026-10-03T09:00:00Z", drafts.single().measured_at)
        assertTrue(drafts.single().overwrite)
    }

    @Test
    fun minute_dedup_collapses_the_current_repeat() {
        // LibreLinkUp appends the "current" reading in addition to graphData, usually repeating
        // the last graph point at the same minute — dedup at minute precision collapses it,
        // keeping the FIRST occurrence (mirrors the backend's reading_count==1 behaviour).
        val drafts = buildGlucoseDrafts(
            listOf(rd("2024-03-01T09:00:00Z", 90.0), rd("2024-03-01T09:00:30Z", 95.0)),
            "m1",
            watermark = null,
        )
        assertEquals(1, drafts.size)
        assertEquals(90.0, drafts[0].value, 0.0)
    }

    @Test
    fun watermark_keeps_only_newer_readings() {
        val watermark = Instant.parse("2024-03-01T09:00:00Z").toEpochMilli()
        val drafts = buildGlucoseDrafts(
            listOf(rd("2024-03-01T09:00:00Z", 90.0), rd("2024-03-01T09:15:00Z", 100.0)),
            "m1",
            watermark,
        )
        assertEquals(1, drafts.size)
        assertEquals("2024-03-01T09:15:00Z", drafts[0].measured_at)
    }

    @Test
    fun drafts_sorted_ascending_by_time() {
        val drafts = buildGlucoseDrafts(
            listOf(rd("2024-03-01T09:30:00Z", 100.0), rd("2024-03-01T09:00:00Z", 90.0)),
            "m1",
            watermark = null,
        )
        assertEquals(
            listOf("2024-03-01T09:00:00Z", "2024-03-01T09:30:00Z"),
            drafts.map { it.measured_at },
        )
    }

    @Test
    fun future_readings_are_excluded() {
        // A reading ahead of "now" (clock skew, or a blank FactoryTimestamp that fell back to a
        // device-local Timestamp stamped UTC in a +offset zone) is dropped, so the server never
        // rejects it and it can't poison the watermark and hide every later reading.
        val now = Instant.parse("2024-03-01T09:05:00Z").toEpochMilli()
        val drafts = buildGlucoseDrafts(
            listOf(rd("2024-03-01T09:00:00Z", 90.0), rd("2024-03-01T09:15:00Z", 100.0)),
            "m1",
            watermark = null,
            nowMillis = now,
        )
        assertEquals(1, drafts.size)
        assertEquals("2024-03-01T09:00:00Z", drafts[0].measured_at)
    }

    @Test
    fun sub_minute_timestamp_is_truncated_to_the_minute() {
        // Truncation makes the batch endpoint's exact-timestamp overwrite match across re-posts
        // even if the minute's representative shifts seconds between polls (idempotent re-sync).
        val drafts = buildGlucoseDrafts(listOf(rd("2024-03-01T09:00:37Z", 90.0)), "m1", watermark = null)
        assertEquals(1, drafts.size)
        assertEquals("2024-03-01T09:00:00Z", drafts[0].measured_at)
    }

    @Test
    fun empty_readings_yield_no_drafts() {
        assertEquals(0, buildGlucoseDrafts(emptyList(), "m1", null).size)
    }
}
