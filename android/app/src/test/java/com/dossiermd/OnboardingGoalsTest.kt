package com.dossiermd

import com.dossiermd.ui.FIRST_STEP_COPY
import com.dossiermd.ui.GOAL_COPY
import com.dossiermd.ui.GOAL_IDS
import com.dossiermd.ui.GOAL_STEPS
import com.dossiermd.ui.StepContext
import com.dossiermd.ui.availableGoals
import com.dossiermd.ui.birthYearOk
import com.dossiermd.ui.firstStepKeys
import com.dossiermd.ui.normalizeGoals
import com.google.gson.Gson
import com.google.gson.JsonArray
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Test

// TWIN: shared vectors tests/fixtures/onboarding_goals_v1.json ↔ web onboardingGoals.test.ts
// ↔ iOS OnboardingGoalsTests.swift.
class OnboardingGoalsTest {
    @Test fun aMeWithoutGoalsFromAnOlderServerOrVaultDecodesAndCopies() {
        // Gson skips Kotlin defaults: a /me (or offline-vault copy) written before `goals` existed
        // must not leave a null behind a non-null type, which crashed Me.copy.
        val me = Gson().fromJson(
            """{"id":"u1","email":"a@b.c","email_status":"unchecked","pending_email":null,"display_name":"A",
            "is_superuser":false,"is_demo":false,"country":"GB","timezone":null,"temperature_unit":null,
            "unit_system":null,"location_cell":null,"hidden_features":[],"favorite_hubs":[],
            "onboarding":{"welcome":"done"},"disclaimer_acknowledged_at":null,"units":[]}""",
            com.dossiermd.data.Me::class.java,
        )
        assertEquals(emptyList<String>(), me.copy(display_name = "B").goals.orEmpty())
    }

    private val fixture: JsonObject by lazy {
        val stream = requireNotNull(javaClass.getResourceAsStream("/onboarding_goals_v1.json"))
        stream.bufferedReader().use { JsonParser.parseReader(it).asJsonObject }
    }

    private fun strings(a: JsonArray): List<String> = a.map { it.asString }

    private fun ctx(o: JsonObject) = StepContext(
        canManage = o["canManage"].asBoolean,
        soloMembers = o["soloMembers"].asBoolean,
        medicationsEnabled = o["medicationsEnabled"].asBoolean,
        labsEnabled = o["labsEnabled"].asBoolean,
        documentsEnabled = o["documentsEnabled"].asBoolean,
    )

    private fun rows(key: String) = fixture[key].asJsonArray.map { it.asJsonObject }

    @Test fun idsCopyAndStepTableMatchTheFixture() {
        assertEquals(strings(fixture["goal_ids"].asJsonArray), GOAL_IDS)
        for ((key, table) in listOf("copy" to GOAL_COPY, "step_copy" to FIRST_STEP_COPY)) {
            val copy = fixture[key].asJsonObject
            assertEquals(copy.keySet(), table.keys)
            for ((id, c) in table) {
                assertEquals(id, copy[id].asJsonObject["title"].asString, c.title)
                assertEquals(id, copy[id].asJsonObject["blurb"].asString, c.blurb)
            }
        }
        val steps = fixture["goal_steps"].asJsonObject
        assertEquals(steps.keySet(), GOAL_STEPS.keys)
        for ((id, keys) in GOAL_STEPS) assertEquals(id, strings(steps[id].asJsonArray), keys)
    }

    @Test fun normalizeGoalsVectors() {
        for (row in rows("normalize")) {
            val input = Gson().fromJson(row["input"], Any::class.java)
            assertEquals(row["id"].asString, strings(row["expected"].asJsonArray), normalizeGoals(input))
        }
    }

    @Test fun availableGoalsVectors() {
        for (row in rows("available")) {
            assertEquals(row["id"].asString, strings(row["expected"].asJsonArray), availableGoals(row["soloMembers"].asBoolean))
        }
    }

    @Test fun firstStepsVectors() {
        for (row in rows("first_steps")) {
            assertEquals(
                row["id"].asString,
                strings(row["expected"].asJsonArray),
                firstStepKeys(strings(row["goals"].asJsonArray), ctx(row["ctx"].asJsonObject)),
            )
        }
    }

    // Twin of web lifeDates.test.ts `birthYearProblem` and iOS WelcomeSetupTests.swift.
    @Test fun birthYearIsBlankOrWithinALivingPersonsAge() {
        for (year in listOf("", "1906", "1990", "2026")) assertEquals(year, true, birthYearOk(year, 2026))
        for (year in listOf("199", "1905", "2027")) assertEquals(year, false, birthYearOk(year, 2026))
    }
}
