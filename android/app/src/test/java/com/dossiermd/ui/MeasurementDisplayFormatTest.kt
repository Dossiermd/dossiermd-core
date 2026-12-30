package com.dossiermd.ui

import com.dossiermd.data.Me
import com.dossiermd.data.MeasurementOut
import com.dossiermd.widget.widgetApiVitals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.time.LocalDate

/** A converted reading prints as web `formatReading` does ("154.3 lb"), never
 *  at full Double precision ("154.3235835294143 lb"), on every surface that shows one. TWIN: web
 *  schedule.test.ts "prints the shared reading-format vectors" ↔ iOS MeasurementDisplayFormatTests. */
class MeasurementDisplayFormatTest {
    private fun reading(metric: String, value: Double, value2: Double? = null, unit: String? = metricDefinition(metric)?.canonical_unit, i: Int = 0) =
        MeasurementOut(id = "r$i", member_id = "p", metric_type = metric, unit = unit, measured_at = "2026-10-16T08:${15 + i}:00Z",
            value = value, value2 = value2, canonical_value = value, canonical_value2 = value2,
            canonical_unit = metricDefinition(metric)?.canonical_unit, canonical_status = "ready", canonical_version = 1)

    private fun repoRoot(): File {
        var dir: File? = File(".").absoluteFile
        repeat(8) {
            val found = dir
            if (found != null && File(found, "tests/fixtures/measurement_reading_format_v1.json").isFile) return found
            dir = dir?.parentFile
        }
        error("tests/fixtures/measurement_reading_format_v1.json not found above " + File(".").absolutePath)
    }

    @Test fun display_prints_the_shared_reading_format_vectors() {
        val vectors = com.google.gson.JsonParser.parseString(
            File(repoRoot(), "tests/fixtures/measurement_reading_format_v1.json").readText(),
        ).asJsonArray
        assertTrue(vectors.size() > 20)
        for (v in vectors.map { it.asJsonObject }) {
            fun num(k: String) = v[k]?.takeUnless { it.isJsonNull }?.asDouble
            val m = reading(v["metric_type"].asString, num("value")!!, num("value2"),
                v["unit"]?.takeUnless { it.isJsonNull }?.asString)
            assertEquals(v.toString(), v["text"].asString, m.display())
        }
    }

    @Test fun converted_values_round_on_stories_me_vitals_widget_and_chart() {
        val us = Me(id = "u", email = "a@example.com", display_name = "A", country = "US", unit_system = "imperial", units = emptyList())
        val weights = listOf(reading("weight", 70.0, i = 0), reading("weight", 72.0, i = 1))
        // The full-precision text once shown, and what web prints for it.
        assertEquals("154.3 lb", measurementForAccount(weights[0], us)!!.display())

        val glucose = listOf(reading("blood_glucose", 5.0, i = 0), reading("blood_glucose", 5.5, i = 1))
        assertEquals("99.1", personVitalStories(glucose, emptyList(), emptyList(), us).single().value)
        assertEquals("158.7", meVitals(weights, emptyList(), LocalDate.parse("2026-10-16"), us).first().value)

        val vital = widgetApiVitals(listOf(weights[1]), mapOf("weight" to weights), emptyMap(), us).single()
        assertEquals("158.7", vital.value); assertEquals("lb", vital.unit)

        assertEquals(
            "Measurement chart, 2 days — daily mean, shaded daily range, range 154.3–158.7",
            chartDescription(Grain.DAY, false, 2, null, false, 70.0 / 0.45359237, 72.0 / 0.45359237, null),
        )
    }

    @Test fun stored_values_and_edit_prefills_keep_full_precision() {
        val entered = reading("weight", 79.55, unit = "kg")
        assertEquals("79.5 kg", entered.display()) // the binary 79.55 is just below …55
        assertEquals("79.55 kg", entered.storedDisplay()) // the data table, like web's raw cell
        assertEquals("120.46/79.95 mmHg", reading("blood_pressure", 120.46, 79.95, "mmHg").storedDisplay())
        assertEquals("70", reading("other", 70.0, unit = "").storedDisplay())
        // An edit dialog prefills the stored original through formatDecimalInput, never display().
        assertEquals("154.3235835294143", formatDecimalInput(154.3235835294143))
        assertEquals(154.3235835294143, measurementForAccount(reading("weight", 70.0),
            Me(id = "u", email = "a@example.com", display_name = "A", unit_system = "imperial", units = emptyList()))!!.value, 1e-9)
    }

    // A reference band or target prints through the reading formatter, so a
    // converted US glucose band reads "70.3–140.5" and canonical bands read exactly as before.
    // TWIN: web schedule.test.ts "prints the shared band-format vectors" ↔ iOS MeasurementDisplayFormatTests.
    @Test fun band_text_prints_the_shared_band_format_vectors() {
        val vectors = com.google.gson.JsonParser.parseString(
            File(repoRoot(), "tests/fixtures/measurement_band_format_v1.json").readText(),
        ).asJsonArray
        assertTrue(vectors.size() > 10)
        for (v in vectors.map { it.asJsonObject }) {
            fun text(k: String) = v[k]?.takeUnless { it.isJsonNull }?.asString
            val override = v["override"]?.takeUnless { it.isJsonNull }
                ?.let { com.google.gson.Gson().fromJson(it, com.dossiermd.data.MetricRangeOut::class.java) }
            // The band as the server would deliver it (an override's own unit, missing
            // components from the general reference), then the client's display projection.
            val metric = v["metric_type"].asString
            val unit = override?.unit ?: text("unit")
            val general = metricNormalRange(metric, unit)
            val general2 = metricNormalRange2(metric, unit)
            val delivered = testDelivered(unit, override?.low ?: general?.first, override?.high ?: general?.second,
                override?.value2_low ?: general2?.first, override?.value2_high ?: general2?.second, override?.target)
            val eff = drawableBand(effectiveRange(delivered, metric, text("unit")))
            val lo = eff.low
            val hi = eff.high
            val band = if (lo != null && hi != null) fmtBand(lo, hi, eff.value2Low, eff.value2High) else null
            assertEquals(text("case"), text("band"), band)
            assertEquals(text("case"), text("target"), eff.target?.let { fmtReadingValue(it) })
        }
    }

    @Test fun converted_bands_round_on_the_tile_chart_and_analytics_captions() {
        val usGlucose = metricNormalRange("blood_glucose", "mg/dL")!!
        val generalGlucose = testDelivered("mmol/L", 3.9, 7.8)
        val g = reading("blood_glucose", 5.5)
        assertEquals("Within your range · 70.3–140.5" to "good",
            sparkStatus("blood_glucose", null, "mg/dL", 99.1, null, g, testPolicyFor(generalGlucose, g)))
        assertEquals(listOf("typical range 70.3–140.5 mg/dL"), bandCaptions("typical range", usGlucose, null, false, " mg/dL"))
        val bpOwn = testDelivered("mmHg", 90.25, 120.0, 60.0, 80.5, label = "Personal target")
        val bp = reading("blood_pressure", 118.0, 76.0)
        assertEquals("Within your range · 90.3–120/60–80.5" to "good",
            sparkStatus("blood_pressure", null, "mmHg", 118.0, 76.0, bp, testPolicyFor(bpOwn, bp)))
        assertEquals("Systolic 90.3–120 · diastolic 60–80.5 mmHg. A reading counts as above or below if either value is.",
            bpRangeCaption(90.25, 120.0, 60.0, 80.5, "mmHg"))
        // Canonical bands read exactly as before.
        assertEquals("Within your range · 90–120/60–80" to "good",
            sparkStatus("blood_pressure", null, "mmHg", 118.0, 76.0, bp, testPolicyFor(testDelivered("mmHg", 90.0, 120.0, 60.0, 80.0), bp)))
        assertEquals(listOf("typical range 3.9–7.8 mmol/L"),
            bandCaptions("typical range", metricNormalRange("blood_glucose", "mmol/L"), null, false, " mmol/L"))
        // Text only: the verdict still compares the full-precision band, so 70.29 is inside 70.27…
        // although the printed band starts at 70.3.
        assertTrue(usGlucose.first < 70.29)
        val edge = reading("blood_glucose", 70.29 / 18.0182)
        assertEquals("Within your range · 70.3–140.5" to "good",
            sparkStatus("blood_glucose", null, "mg/dL", 70.29, null, edge, testPolicyFor(generalGlucose, edge)))
    }

    // The People card's "latest reading" fact read
    // `measurementForComputation`, so a US account saw "70 kg" / "5.5 mmol/L" there.
    @Test fun people_card_latest_reading_shows_the_account_display_unit() {
        val us = Me(id = "u", email = "a@example.com", display_name = "A", country = "US", unit_system = "imperial", units = emptyList())
        assertEquals("154.3 lb", peoplePrimaryFact(reading("weight", 70.0), us).value)
        assertEquals("99.1 mg/dL", peoplePrimaryFact(reading("blood_glucose", 5.5), us).value)
        assertEquals(PeopleSummaryFact("BP", "120/80 mmHg"), peoplePrimaryFact(reading("blood_pressure", 120.0, 80.0), us))
        assertEquals("70 kg", peoplePrimaryFact(reading("weight", 70.0),
            Me(id = "u", email = "a@example.com", display_name = "A", country = "GB", unit_system = "metric", units = emptyList())).value)
        assertEquals("70 kg", peoplePrimaryFact(reading("weight", 70.0), null).value)
        assertEquals(PeopleSummaryFact("Last reading", "None yet"), peoplePrimaryFact(null, us))
    }

    @Test fun reading_value_matches_javascript_to_fixed_on_the_exact_binary_value() {
        assertEquals("8,123.4", fmtReadingValue(8123.45)) // String.format would say 8123.5
        assertEquals("1.3", fmtReadingValue(1.25)) // an exact tie rounds away from zero
        assertEquals("-2.3", fmtReadingValue(-2.25))
        assertEquals("100.0", fmtReadingValue(99.96))
        assertEquals("0", fmtReadingValue(-0.0))
        assertEquals("120,000", fmtReadingValue(120000.0))
    }
}
