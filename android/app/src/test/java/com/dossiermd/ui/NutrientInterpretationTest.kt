package com.dossiermd.ui

import com.dossiermd.data.NutritionGoalOut
import com.dossiermd.data.SupplementOut
import com.google.gson.GsonBuilder
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Test

/** Nutrient interpretation literal conformance; twins: Python test_nutrient_interpretation and Swift suite. */
class NutrientInterpretationTest {
    private val gson = GsonBuilder().serializeNulls().create()
    private val vectors = javaClass.classLoader!!.getResourceAsStream("nutrient_interpretation.json")
        .let { requireNotNull(it) { "Missing shared nutrient fixture" } }
        .bufferedReader().use { JsonParser.parseReader(it).asJsonObject }

    private data class Expected(
        val status: String,
        val amount: Double?,
        val reason: String,
        val reference_amount: Double?,
        val reference_scope: String?,
    )
    private data class Case(
        val id: String,
        val key: String,
        val context: ReferenceContext,
        val evidence: IntakeEvidence,
        val basis: String,
        val age_band: String?,
        val expected: Expected,
    )

    @Test
    fun reference_descriptor_matches_reviewable_literals() {
        assertEquals(vectors["version"].asString, UPPER_LIMIT_VERSION)
        assertEquals(vectors["references"], gson.toJsonTree(NUTRIENT_UPPER_LIMITS))
    }

    @Test
    fun upper_limit_literal_vectors() {
        for (element in vectors["upper_cases"].asJsonArray) {
            val c = gson.fromJson(element, Case::class.java)
            assertEquals(c.id, c.age_band, ageBand(c.context))
            val result = nutrientUpperLimit(c.key, c.context, c.evidence, c.basis)
            assertEquals(c.id, c.basis, result.basis)
            assertEquals(c.id, c.expected.status, result.status)
            assertEquals(c.id, c.expected.amount, result.amount)
            assertEquals(c.id, c.expected.reason, result.reason)
            assertEquals(c.id, c.expected.reference_amount, result.reference?.amount)
            assertEquals(c.id, c.expected.reference_scope, result.reference?.scope)
        }
    }

    @Test
    fun explicit_frozen_references_do_not_select_bundled_rows() {
        val c = gson.fromJson(vectors["upper_cases"].asJsonArray[0], Case::class.java)
        val result = nutrientUpperLimit(c.key, c.context, c.evidence, c.basis, emptyList())
        assertEquals("not_established", result.status)
        assertEquals("no_reference", result.reason)
        assertEquals(null, result.reference)
        assertEquals(800.0, effectiveTargets(null, "US")["vitamin_d_iu"]!!, 0.0)
        assertEquals(200.0, effectiveTargets(null, "GB")["vitamin_d_iu"]!!, 0.0)
        assertEquals(600.0, effectiveTargets(null, "NP")["vitamin_d_iu"]!!, 0.0)
        val goal = NutritionGoalOut(member_id = "m", nutrient_targets = mapOf("vitamin_d_iu" to 10000.0))
        assertEquals(10000.0, effectiveTargets(goal, "US")["vitamin_d_iu"]!!, 0.0)
        assertEquals(4000.0, nutrientUpperLimit(c.key, c.context, c.evidence, c.basis).reference?.amount!!, 0.0)
        assertEquals("unknown", ReferenceContext(as_of = "2026-10-16").population)
    }

    private data class DoseCase(
        val id: String, val override: String?, val dose: Double?, val dose_unit: String?, val expected: Double?,
    )
    private data class DayCase(
        val id: String,
        val day: String,
        val zone: String,
        val foods: List<FoodEvidence>,
        val supplements: List<SupplementOut>,
        val intakes: List<IntakeEvidenceRow>,
        val complete: Boolean,
        val expected: IntakeEvidence,
    )
    private data class PlannedCase(
        val id: String, val row: SupplementOut, val day: String, val zone: String, val expected: Int?,
    )

    // The same dose_cases / day_cases / planned_cases as web and Swift.
    @Test
    fun dose_ratio_literal_vectors() {
        for (element in vectors["dose_cases"].asJsonArray) {
            val c = gson.fromJson(element, DoseCase::class.java)
            assertEquals(c.id, c.expected, nutrientDoseRatio(c.override, c.dose, c.dose_unit))
        }
    }

    @Test
    fun dated_evidence_literal_vectors() {
        for (element in vectors["day_cases"].asJsonArray) {
            val c = gson.fromJson(element, DayCase::class.java)
            assertEquals(c.id, c.expected, nutrientIntake(c.day, c.zone, c.foods, c.supplements, c.intakes, c.complete))
        }
    }

    // Merge rule (twins: web ReportView `reportFoodInterpretation`, iOS): complete only when EVERY
    // report day carries metadata and every one is complete.
    @Test
    fun report_food_interpretation_merge_rule() {
        fun day(d: String, complete: Boolean?) = com.dossiermd.data.ReportNutritionDay(
            day = d,
            nutrient_interpretation = complete?.let {
                com.dossiermd.data.FoodNutrientInterpretationOut(
                    reference_version = UPPER_LIMIT_VERSION, complete = it,
                    days = listOf(com.dossiermd.data.FoodNutrientDayOut(d, mapOf("iron_mg" to 1.0))),
                )
            },
        )
        assertEquals(true, reportFoodInterpretation(listOf(day("2026-10-15", true), day("2026-10-16", true)))!!.complete)
        val withOld = reportFoodInterpretation(listOf(day("2026-10-15", true), day("2026-10-16", null)))!!
        assertEquals(false, withOld.complete)
        assertEquals(listOf("2026-10-15"), withOld.days.map { it.day })
        assertEquals(false, reportFoodInterpretation(listOf(day("2026-10-15", true), day("2026-10-16", false)))!!.complete)
        assertEquals(null, reportFoodInterpretation(listOf(day("2026-10-16", null))))
        assertEquals(listOf("2026-10-15", "2026-10-16"),
            reportFoodInterpretation(listOf(day("2026-10-16", true), day("2026-10-15", true)))!!.days.map { it.day })
    }

    @Test
    fun planned_dose_literal_vectors() {
        for (element in vectors["planned_cases"].asJsonArray) {
            val c = gson.fromJson(element, PlannedCase::class.java)
            assertEquals(c.id, c.expected, plannedDoses(c.row, c.day, c.zone))
        }
    }
}
