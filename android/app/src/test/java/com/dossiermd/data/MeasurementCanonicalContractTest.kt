package com.dossiermd.data

import com.google.gson.JsonObject
import java.io.File
import org.junit.Assert.assertTrue
import com.google.gson.Gson
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Test

/** TWIN: iOS MeasurementCanonicalContractTests.swift and web measurementCanonicalContract.test.ts. */
class MeasurementCanonicalContractTest {
    private val gson = Gson()
    private val old = """{"id":"m","member_id":"p","metric_type":"blood_glucose","value":90.091,"unit":"mg/dL","measured_at":"2026-10-16T08:15:00Z","source":"device"}"""

    @Test fun oldVaultResponseHasNullCanonicalFields() {
        val out = gson.fromJson(old, MeasurementOut::class.java)
        assertNull(out.canonical_value)
        assertNull(out.canonical_value2)
        assertNull(out.canonical_unit)
        assertNull(out.canonical_status)
        assertNull(out.canonical_version)
        assertEquals(90.091, out.value, 0.0)
        assertEquals("mg/dL", out.unit)
    }

    @Test fun newResponsePreservesBothRepresentationsAndUnknownStatus() {
        for (status in listOf("ready", "future_status")) {
            val json = old.dropLast(1) + """, "canonical_value":5.0,"canonical_value2":null,"canonical_unit":"mmol/L","canonical_status":"$status","canonical_version":1}"""
            val out = gson.fromJson(json, MeasurementOut::class.java)
            assertEquals(90.091, out.value, 0.0)
            assertEquals("mg/dL", out.unit)
            assertEquals(5.0, out.canonical_value!!, 0.0)
            assertNull(out.canonical_value2)
            assertEquals("mmol/L", out.canonical_unit)
            assertEquals(status, out.canonical_status)
            assertEquals(1, out.canonical_version)
        }
    }

    @Test fun createAndUpdateEncodingNeverCopiesCanonicalOutput() {
        // Decoding cached JSON into a request discards output-only fields too.
        val cached = old.dropLast(1) + """, "canonical_value":999,"canonical_status":"ready"}"""
        val create = gson.fromJson(cached, MeasurementCreate::class.java)
        val update = gson.fromJson(cached, MeasurementUpdate::class.java)
        assertEquals(90.091, create.value, 0.0)
        assertEquals("mg/dL", create.unit)
        assertEquals(90.091, update.value!!, 0.0)
        assertEquals("mg/dL", update.unit)
        for (request in listOf(create, update)) {
            val keys = gson.toJsonTree(request).asJsonObject.keySet()
            assertFalse(keys.any { it.startsWith("canonical_") })
        }
    }

    @Test fun legacy_summary_subset_and_nullable_full_summary_decode() {
        val old = gson.fromJson("""{"metric_type":"blood_glucose","n":5}""", SeriesSummaryOut::class.java)
        assertEquals(5, old.n)
        assertEquals(emptyList<BandStat>(), old.bands)
        assertEquals(emptyList<AgpSlot>(), old.profile)
        val excluded = gson.fromJson("""{"metric_type":"blood_glucose","n":0,"n_total":1,"excluded_unconvertible":1,"mean":null,"min":null,"max":null,"unavailable_reason":"no_convertible_values"}""", SeriesSummaryOut::class.java)
        assertNull(excluded.mean)
        assertEquals(1, excluded.excluded_unconvertible)
        assertEquals("no_convertible_values", excluded.unavailable_reason)
    }

    @Test fun summary_request_serializes_bands_and_declared_unit() {
        val method = ApiService::class.java.methods.single { it.name == "measurementsSummary" }
        val keys = method.parameterAnnotations.flatMap { annotations ->
            annotations.filterIsInstance<retrofit2.http.Query>().map { it.value }
        }
        assertEquals(listOf("member_id", "metric_type", "custom_metric", "start", "end", "bands", "threshold_unit", "tz", "hist_bins", "agp_slots"), keys)
    }

    private fun summaryCases(): JsonObject {
        val root = generateSequence(File(".").absoluteFile) { it.parentFile }
            .first { File(it, "tests/fixtures/measurement_summary_contract_v1.json").isFile }
        return gson.fromJson(File(root, "tests/fixtures/measurement_summary_contract_v1.json").readText(), JsonObject::class.java)
            .getAsJsonObject("cases")
    }

    @Test fun policy_summary_decodes_shared_contract_without_losing_nested_fields() {
        val cases = summaryCases()
        for ((_, json) in cases.entrySet()) {
            val out = gson.fromJson(json, SeriesSummaryOut::class.java)
            // Every supplied wire field survives decoding/encoding, including nested additions.
            fun assertFields(expected: com.google.gson.JsonElement, actual: com.google.gson.JsonElement?) {
                if (expected.isJsonNull) {
                    assertTrue(actual == null || actual.isJsonNull)
                } else if (expected.isJsonObject) {
                    assertTrue(actual?.isJsonObject == true)
                    expected.asJsonObject.entrySet().forEach { (key, value) ->
                        assertFields(value, actual!!.asJsonObject.get(key))
                    }
                } else if (expected.isJsonArray) {
                    assertTrue(actual?.isJsonArray == true)
                    assertEquals(expected.asJsonArray.size(), actual!!.asJsonArray.size())
                    expected.asJsonArray.forEachIndexed { i, value -> assertFields(value, actual.asJsonArray[i]) }
                } else {
                    assertEquals(expected, actual)
                }
            }
            assertFields(json, gson.toJsonTree(out))
        }
        val out = gson.fromJson(cases["complete"], SeriesSummaryOut::class.java)
        assertTrue(out.complete)
        assertEquals(1, out.policy_version)
        assertEquals("Europe/London", out.tz)
        assertEquals(75.0, out.percentages!!.within, 0.0)
        assertTrue(out.resolved_range!!.hi_inclusive)
        assertTrue(out.consensus_distributions.getValue("mmol/L").bands[2].hi_inclusive)
        val future = cases.getAsJsonObject("complete").deepCopy().apply {
            addProperty("policy_version", 99)
            addProperty("range_method", "future_method")
        }
        val newer = gson.fromJson(future, SeriesSummaryOut::class.java)
        assertEquals(99, newer.policy_version)
        assertEquals("future_method", newer.range_method)
    }

    @Test fun older_summary_and_band_payloads_use_server_defaults() {
        val old = gson.fromJson("""{"metric_type":"blood_glucose","n":5}""", SeriesSummaryOut::class.java)
        assertFalse(old.complete)
        assertNull(old.policy_version)
        assertEquals("UTC", old.tz)
        assertEquals("hidden", old.analytics_tier)
        assertEquals("unavailable", old.range_method)
        assertTrue(old.consensus_distributions.isEmpty())
        assertTrue(old.prompts.isEmpty())
        val band = gson.fromJson("""{"count":1,"seconds":900,"lo":3.9,"hi":10}""", BandStat::class.java)
        assertFalse(band.lo_inclusive)
        assertFalse(band.hi_inclusive)
        val range = gson.fromJson("""{"unit":"mmol/L","sources":{},"states":{},"label":"General reference"}""", ResolvedRangeOut::class.java)
        assertFalse(range.lo_inclusive)
        assertFalse(range.hi_inclusive)
        assertFalse(range.lo2_inclusive)
        assertFalse(range.hi2_inclusive)
        assertEquals("none", range.sources.low)
        assertEquals("unavailable", range.states.low)
        val missing = gson.fromJson("""{"unit":"mmol/L","sources":{},"label":"General reference"}""", ResolvedRangeOut::class.java)
        assertEquals(RangeStatesOut(), missing.states)
        assertEquals("unavailable", missing.states.value2_high)
        val shared = gson.fromJson("""{"unit":"mmol/L","sources":{"high":"shared"},"states":{"high":"available"},"label":"Shared target"}""", ResolvedRangeOut::class.java)
        assertEquals("shared", shared.sources.high)
        assertEquals("Shared target", shared.label)
        assertEquals("available", shared.states.high)
        val paired = gson.fromJson("""{"n":1,"first":80,"last":80,"min":80,"max":80,"mean":80}""", PairedSummary::class.java)
        assertEquals("unavailable", paired.range_method)
        assertTrue(paired.histogram.isEmpty())
    }

    @Test fun all_condition_context_vectors_decode_resolved_server_outputs() {
        val root = generateSequence(File(".").absoluteFile) { it.parentFile }
            .first { File(it, "tests/fixtures/measurement_summary_policy_v1.json").isFile }
        val vectors = gson.fromJson(File(root, "tests/fixtures/measurement_summary_policy_v1.json").readText(), JsonObject::class.java)
            .getAsJsonObject("condition_context").getAsJsonArray("cases")
        val wire = gson.fromJson(File(root, "tests/fixtures/measurement_summary_contract_v1.json").readText(), JsonObject::class.java)
        // `condition_summaries`: nothing accepted - the vector's band is only a SUGGESTION and judges
        // nothing. `accepted_condition_summaries`: the person stored exactly that band as their own.
        val suggestedOnly = wire.getAsJsonObject("condition_summaries")
        val accepted = wire.getAsJsonObject("accepted_condition_summaries")
        // No client condition matcher: Python proves these outputs for all structured/title facts.
        assertEquals(88, vectors.size())
        for (entry in vectors) {
            val v = entry.asJsonObject
            val source = v["range_source"].asString
            val unaccepted = gson.fromJson(suggestedOnly[source], SeriesSummaryOut::class.java)
            assertEquals("No reference", unaccepted.resolved_range!!.label)
            assertNull(unaccepted.resolved_range.low)
            assertNull(unaccepted.resolved_range.high)
            assertEquals(v["glucose_range"].asJsonArray[0].asDouble, unaccepted.suggested_range!!.low!!, 1e-8)
            assertEquals(v["glucose_range"].asJsonArray[1].asDouble, unaccepted.suggested_range.high!!, 1e-8)
            assertEquals(source, unaccepted.suggested_range.sources.high)
            assertNull(unaccepted.counts)
            assertNull(unaccepted.percentages)
            assertTrue(unaccepted.verdicts.none { it.basis == "latest_reading" || it.basis == "window_mean" })

            val out = gson.fromJson(accepted[source], SeriesSummaryOut::class.java)
            assertEquals(v["glucose_range"].asJsonArray[0].asDouble, out.resolved_range!!.low!!, 1e-8)
            assertEquals(v["glucose_range"].asJsonArray[1].asDouble, out.resolved_range.high!!, 1e-8)
            assertEquals("personal", out.resolved_range.sources.high)
            assertEquals(v["within_count"].asInt, out.counts!!.within)
            assertEquals(5, out.counts.denominator)
            assertEquals(v["within_percent"].asDouble, out.percentages!!.within, 1e-8)
            assertEquals(3600.0, out.percentages.denominator, 0.0)
            assertEquals("seconds", out.percentages.denominator_unit)
            for (basis in listOf("latest_reading", "window_mean")) {
                assertEquals(listOf(v["range_verdict"].asString), out.verdicts.filter { it.basis == basis }.map { it.code })
            }
            assertTrue(out.complete)
            assertEquals(1, out.policy_version)
        }
    }

    // User-owned ranges: a suggestion judges nothing; a one-sided personal band never says "within".
    @Test fun suggestion_and_one_sided_cases_never_judge() {
        val cases = summaryCases()
        fun out(name: String) = gson.fromJson(cases[name], SeriesSummaryOut::class.java)
        for (name in listOf("glucose_suggested_only", "glucose_condition_suggested_only", "bp_suggested_only")) {
            val s = out(name)
            assertEquals("No reference", s.resolved_range!!.label)
            assertNull(s.resolved_range.low)
            assertNull(s.resolved_range.high)
            assertTrue(s.resolved_range.sources.run { listOf(low, high, target, value2_low, value2_high) }.all { it == "none" })
            assertTrue(s.suggested_range != null)
            assertNull(s.counts)
            assertNull(s.percentages)
            assertTrue(s.bands.isEmpty())
            // Blood-pressure staging is the recorded fixed-limit exemption.
            if (name != "bp_suggested_only") assertTrue(s.verdicts.none { it.basis == "latest_reading" || it.basis == "window_mean" })
        }
        assertEquals("General reference", out("glucose_suggested_only").suggested_range!!.label)
        val condition = out("glucose_condition_suggested_only").suggested_range!!
        assertEquals("Condition-based target", condition.label)
        assertEquals(3.9, condition.low!!, 0.0)
        assertEquals(10.0, condition.high!!, 0.0)
        val bp = out("bp_suggested_only").suggested_range!!
        assertEquals(listOf(90.0, 120.0, 60.0, 80.0), listOf(bp.low, bp.high, bp.value2_low, bp.value2_high))
        val oneSided = out("glucose_high_only")
        assertNull(oneSided.resolved_range!!.low)
        assertEquals(10.0, oneSided.resolved_range.high!!, 0.0)
        assertEquals("Personal target", oneSided.resolved_range.label)
        assertNull(oneSided.counts)
        assertNull(oneSided.percentages)
        assertTrue(oneSided.bands.isEmpty())
        assertTrue(oneSided.verdicts.none { it.code == "normal_range" })
        // The suggestion fills only what the person has not set (the low edge).
        assertEquals(3.9, oneSided.suggested_range!!.low!!, 0.0)
        assertNull(oneSided.suggested_range.high)
    }

    @Test fun paired_daily_and_unavailable_summary_literals_survive_decoding() {
        val cases = summaryCases()
        fun out(name: String) = gson.fromJson(cases[name], SeriesSummaryOut::class.java)
        assertEquals(14, cases.size()) // +3 label/cumulative cases, +4 user-owned ranges (suggested-only x3, one-sided)
        val bp = out("bp_components")
        assertEquals(40.0, bp.percentages!!.within, 0.0)
        assertEquals(60.0, bp.value2!!.percentages!!.within, 0.0)
        assertEquals(5.0, bp.value2.trend!!.delta, 0.0)
        assertEquals(5, bp.counts!!.denominator)
        assertEquals("paired_reading", bp.counts.basis)
        assertNull(out("bp_missing_pair").latest!!.value2)
        assertNull(out("bp_missing_pair").percentages)
        // ↔ web measurementSummaryContract / Python reducer / Swift contract suite.
        assertEquals(listOf("latest_reading"), out("bp_missing_pair").verdicts.map { it.basis })
        val daily = out("cumulative_uneven")
        assertEquals(8.0, daily.mean!!, 0.0)
        assertEquals(16.0, daily.daily_totals!!.mean, 0.0)
        assertEquals(10.0, daily.daily_totals.by_weekday.first { it.weekday == 0 }.mean, 0.0)
        assertEquals("daily_total", daily.daily_totals.basis)
        assertEquals("account_days", daily.percentages!!.denominator_unit)
        assertEquals("glucose_very_low", out("sparse_urgent").urgency!!.trigger)
        assertNull(out("sparse_urgent").percentages)
        assertNull(out("excluded_only").latest)
        val unavailable = out("unavailable_personal_edge")
        assertNull(unavailable.resolved_range!!.low)
        assertEquals("unavailable", unavailable.resolved_range.states.low)
        assertEquals("personal", unavailable.resolved_range.sources.low)
        // The general 7.8 edge is no longer the person's: it rides in the suggestion, not the range.
        assertNull(unavailable.resolved_range.high)
        assertEquals("absent", unavailable.resolved_range.states.high)
        assertEquals("none", unavailable.resolved_range.sources.high)
        assertEquals(7.8, unavailable.suggested_range!!.high!!, 0.0)
        assertEquals("general", unavailable.suggested_range.sources.high)
        assertNull(unavailable.counts)
        assertTrue(unavailable.verdicts.isEmpty())
    }

    @Test fun future_policy_strings_decode_without_becoming_version_one() {
        val raw = summaryCases().getAsJsonObject("sparse_urgent").deepCopy().apply {
            addProperty("policy_version", 99)
            getAsJsonObject("resolved_range").getAsJsonObject("states").addProperty("low", "future_state")
            getAsJsonArray("verdicts")[0].asJsonObject.addProperty("code", "future_verdict")
            getAsJsonArray("suppressed")[0].asJsonObject.addProperty("reason", "future_reason")
            getAsJsonObject("urgency").addProperty("guidance_key", "future_guidance")
        }
        val out = gson.fromJson(raw, SeriesSummaryOut::class.java)
        assertEquals(99, out.policy_version)
        assertFalse(out.policy_version == 1)
        assertEquals("future_state", out.resolved_range!!.states.low)
        assertEquals("future_verdict", out.verdicts[0].code)
        assertEquals("future_reason", out.suppressed[0].reason)
        assertEquals("future_guidance", out.urgency!!.guidance_key)
        val old = gson.fromJson("""{"metric_type":"blood_glucose","n":5}""", SeriesSummaryOut::class.java)
        assertFalse(old.complete)
        assertNull(old.policy_version)
        assertNull(old.canonical_version)
    }
}
