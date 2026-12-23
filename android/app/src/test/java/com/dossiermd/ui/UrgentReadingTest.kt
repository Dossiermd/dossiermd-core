package com.dossiermd.ui

import com.dossiermd.data.MeasurementUrgencyOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.SeriesSummaryOut
import com.dossiermd.ui.theme.Tone
import com.google.gson.JsonElement
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import java.time.Instant
import java.time.LocalDate
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Test

/** Twins: web urgentReading.test.ts ↔ iOS UrgentReadingTests.swift, the same fixture. */
class UrgentReadingTest {
    private val fixture: JsonObject by lazy {
        requireNotNull(javaClass.getResourceAsStream("/urgent_reading_v1.json"))
            .bufferedReader().use { JsonParser.parseReader(it).asJsonObject }
    }
    private fun rows(key: String, from: JsonObject = fixture) = from[key].asJsonArray.map { it.asJsonObject }
    private fun JsonElement.textOrNull() = if (isJsonNull) null else asString
    private fun ms(iso: String) = Instant.parse(iso).toEpochMilli()

    @Test fun theAgeLimitTheFailureLineAndEveryWording() {
        assertEquals(fixture["max_age_hours"].asInt, URGENT_MAX_AGE_HOURS)
        assertEquals(fixture["check_failed"].asString, URGENT_CHECK_FAILED)
        rows("copy").forEach {
            assertEquals(it["text"].textOrNull(), urgentReadingCopy(it["trigger"].asString, it["glucose_unit"].asString))
        }
    }

    @Test fun aReadingPromptsFor48Hours() = rows("fresh").forEach {
        assertEquals(it["id"].asString, it["fresh"].asBoolean, urgentReadingIsFresh(it["observed_at"].asString, ms(it["now"].asString)))
    }

    @Test fun theEvidenceNeverContradictsTheLimit() = rows("evidence").forEach {
        val urgency = MeasurementUrgencyOut(
            trigger = it["trigger"].asString,
            value = it["value"].asDouble,
            value2 = it["value2"].takeUnless(JsonElement::isJsonNull)?.asDouble,
        )
        assertEquals(it["id"].asString, it["text"].asString, urgentEvidence(urgency, it["glucose_unit"].asString, "WHEN"))
    }

    @Test fun onlyLivingPeoplesFreshCompleteKnownPromptsNewestFirst() {
        val prompts = fixture["prompts"].asJsonObject
        val summaries = rows("summaries", prompts).map {
            SeriesSummaryOut(
                member_id = it["member_id"].asString,
                complete = it["complete"].asBoolean,
                urgency = it["trigger"].textOrNull()?.let { trigger ->
                    MeasurementUrgencyOut(trigger = trigger, observed_at = it["observed_at"].asString, value = 2.5)
                },
            )
        }
        assertEquals(
            prompts["expected"].asJsonArray.map { it.asString },
            urgentPrompts(summaries, prompts["eligible"].asJsonArray.map { it.asString }.toSet(), ms(prompts["now"].asString)).map { it.id },
        )
    }

    @Test fun oneFailedMetricKeepsItsLastAnswerAndLetsTheOtherLand() = runBlocking {
        fun answer(id: String) = listOf(SeriesSummaryOut(member_id = id))
        val check = UrgentCheck()
        check.run { answer("$it 1") }
        assertEquals(false, check.failed)
        check.run { if (it == "blood_pressure") throw java.io.IOException("too large") else answer("$it 2") }
        assertEquals(true, check.failed)
        assertEquals(setOf("blood_pressure 1", "blood_glucose 2"), check.summaries.map { it.member_id }.toSet())
    }

    @Test fun theRailMarksAnUrgentReadingBeforeAnythingElse() {
        val prompt = UrgentPrompt("urgent:ana:glucose_very_low", "ana", MeasurementUrgencyOut(trigger = "glucose_very_low", value = 2.5))
        val members = listOf(MemberDto(id = "ana", display_name = "Ana"), MemberDto(id = "ben", display_name = "Ben"))
        val rail = railPeople(members, LocalDate.of(2026, 9, 7), urgent = listOf(prompt), glucoseUnit = "mg/dL")
        assertEquals(listOf(Tone.CLAY, null), rail.map { it.status })
        assertEquals(listOf("Very low reading (54 mg/dL or below). If you feel unwell, get medical help.", null), rail.map { it.statusLabel })
    }
}
