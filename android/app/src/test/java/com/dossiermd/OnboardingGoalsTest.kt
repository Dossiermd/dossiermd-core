package com.dossiermd

import com.dossiermd.ui.GOAL_COPY
import com.dossiermd.ui.GOAL_FOLLOW_UPS
import com.dossiermd.ui.GOAL_IDS
import com.dossiermd.ui.GoalContext
import com.dossiermd.ui.availableGoals
import com.dossiermd.ui.followUpKeys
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

    private fun ctx(o: JsonObject) = GoalContext(
        canManage = o["canManage"].asBoolean,
        soloMembers = o["soloMembers"].asBoolean,
        soloUsers = o["soloUsers"].asBoolean,
        emailInEnabled = o["emailInEnabled"].asBoolean,
        medicationsEnabled = o["medicationsEnabled"].asBoolean,
        labsEnabled = o["labsEnabled"].asBoolean,
        documentsEnabled = o["documentsEnabled"].asBoolean,
    )

    private fun rows(key: String) = fixture[key].asJsonArray.map { it.asJsonObject }

    @Test fun idsCopyAndFollowUpTableMatchTheFixture() {
        assertEquals(strings(fixture["goal_ids"].asJsonArray), GOAL_IDS)
        val copy = fixture["copy"].asJsonObject
        assertEquals(copy.keySet(), GOAL_COPY.keys)
        for ((id, c) in GOAL_COPY) {
            assertEquals(id, copy[id].asJsonObject["title"].asString, c.title)
            assertEquals(id, copy[id].asJsonObject["blurb"].asString, c.blurb)
        }
        val table = fixture["follow_ups"].asJsonObject
        assertEquals(table.keySet(), GOAL_FOLLOW_UPS.keys)
        for ((id, keys) in GOAL_FOLLOW_UPS) assertEquals(id, strings(table[id].asJsonArray), keys)
    }

    @Test fun normalizeGoalsVectors() {
        for (row in rows("normalize")) {
            val input = Gson().fromJson(row["input"], Any::class.java)
            assertEquals(row["id"].asString, strings(row["expected"].asJsonArray), normalizeGoals(input))
        }
    }

    @Test fun availableGoalsVectors() {
        for (row in rows("available")) {
            assertEquals(row["id"].asString, strings(row["expected"].asJsonArray), availableGoals(ctx(row["ctx"].asJsonObject)))
        }
    }

    @Test fun followUpKeysVectors() {
        for (row in rows("follow_up_keys")) {
            assertEquals(
                row["id"].asString,
                strings(row["expected"].asJsonArray),
                followUpKeys(strings(row["goals"].asJsonArray), ctx(row["ctx"].asJsonObject)),
            )
        }
    }
}
