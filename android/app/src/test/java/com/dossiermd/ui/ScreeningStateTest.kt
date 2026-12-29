package com.dossiermd.ui

import com.dossiermd.data.EventOut
import com.dossiermd.data.HereditaryRiskOut
import com.dossiermd.data.MemberDto
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * `else -> ScreeningState.DUE` manufactured a clinical recall from no evidence at all: a persona
 * was told a dental check-up and an eye test were DUE, for appointments she had never entered.
 * TWIN: web `src/lib/screening.ts`, iOS `UI/Screening.swift`, and the offline viewer
 * through `screeningPlan`.
 *
 * The distinction: OVERDUE and DUE are derived from a recorded date. With nothing completed and
 * nothing scheduled there is no date, so the honest answer is that we have nothing recorded --
 * and the "Schedule it" action stays available, because this removes a claim, not an affordance.
 */
class ScreeningStateTest {

    private val today = "2026-09-22"

    /** Forty: inside the dental and eye recall bands, outside every male-only programme. */
    private fun adult() = MemberDto(
        id = "m1", display_name = "Sam", sex = "female", birth_date = "1986-01-01",
    )

    /** Seventy: the one age band the one-off AAA scan applies to. */
    private fun man70() = MemberDto(
        id = "m2", display_name = "Ray", sex = "male", birth_date = "1956-01-01",
    )

    private fun statuses(member: MemberDto = adult()) =
        screeningPlan(member, events = emptyList(), hereditary = emptyList(), today = today)

    private fun state(key: String) = statuses().first { it.def.key == key }.state

    @Test fun `nothing completed and nothing booked is not a recall`() {
        assertEquals(ScreeningState.NO_RECORD, state("dental_check"))
        assertEquals(ScreeningState.NO_RECORD, state("eye_test"))
    }

    @Test fun `the one-off screenings do not manufacture one either`() {
        // intervalYears == 0 has its OWN `else -> DUE` at Screening.kt:178. Planned for a man of
        // 70 so the AAA scan is genuinely applicable -- for anyone else it is NOT_APPLICABLE and
        // the assertion would hold without that branch ever running.
        val plan = statuses(man70())
        assertEquals(ScreeningState.NO_RECORD, plan.first { it.def.key == "aaa_screen" }.state)
        assertTrue(plan.none { it.def.intervalYears == 0 && it.state == ScreeningState.DUE })
    }

    @Test fun `a screening that does not apply is still not applicable`() {
        // The sex/age gate is correct and is the precedent NO_RECORD copies. Do not regress it.
        assertEquals(ScreeningState.NOT_APPLICABLE, state("psa_discussion"))
    }

    @Test fun `someone who has died keeps past screenings and gets no plan`() {
        fun event(title: String, on: String, status: String) = EventOut(
            id = title + on, member_id = "m1", event_type = "screening", title = title,
            screening_key = SCREENINGS.first { it.label == title }.key,
            scheduled_for = on, status = status, completed_on = on.takeIf { status == "completed" },
        )
        val events = listOf(
            event("Dental check-up", "2019-05-01", "completed"),
            event("Dental check-up", "2027-01-01", "scheduled"),
            event("Eye test (sight check)", "2027-02-01", "scheduled"),
        )
        val risk = HereditaryRiskOut(title = "Breast cancer", degree = 1)
        val died = adult().copy(is_deceased = true, deceased_on = "2025-01-01")
        val plan = screeningPlan(died, events, listOf(risk), today)
        assertEquals(
            ScreeningStatus(SCREENINGS.first { it.key == "dental_check" }, ScreeningState.PAST, "2019-05-01", null, null, null),
            plan.first { it.def.key == "dental_check" },
        )
        for (p in plan.filter { it.def.key != "dental_check" }) {
            assertEquals(p.def.key, ScreeningStatus(p.def, ScreeningState.NOT_APPLICABLE, null, null, null, null), p)
        }
    }

    @Test fun `only the screening chosen on an event counts, never its title`() {
        // Same vectors as web screening.test.ts ↔ iOS ImmunizationScheduleTests ↔ tests/test_screening_key.py.
        val fixture = JsonParser.parseString(
            javaClass.getResource("/screening_events_v1.json")!!.readText(),
        ).asJsonObject
        val rows = fixture.getAsJsonArray("events").map { it.asJsonObject }
        assertTrue(rows.isNotEmpty())
        for (row in rows) {
            val title = row["title"].asString
            val event = EventOut(
                id = "e1", member_id = "m1", event_type = row["event_type"].asString, title = title,
                scheduled_for = "2026-01-05", completed_on = "2026-01-05", status = "completed",
                screening_key = row["screening_key"].takeUnless { it.isJsonNull }?.asString,
            )
            val counted = screeningPlan(adult(), listOf(event), emptyList(), today).filter { it.lastDone != null }
            assertEquals(title, row.getAsJsonArray("counts_for").map { it.asString }, counted.map { it.def.key })
        }
        for (row in fixture.getAsJsonArray("last_done").map { it.asJsonObject }) {
            val event = EventOut(
                id = "e1", member_id = "m1", event_type = "screening", title = "", screening_key = "eye_test",
                scheduled_for = row["scheduled_for"].asString, status = "completed",
                completed_on = row["completed_on"].takeUnless { it.isJsonNull }?.asString,
            )
            val done = screeningPlan(adult(), listOf(event), emptyList(), today).first { it.def.key == "eye_test" }.lastDone
            assertEquals(row["last_done"].asString, done)
        }
    }

    @Test fun `the IBD reviews are condition-only and match the web catalog`() {
        val ibd = SCREENINGS.filter { it.key in setOf("ibd_surveillance_colonoscopy", "bone_density_scan") }
        assertEquals(
            listOf(
                listOf("ibd_surveillance_colonoscopy", "IBD surveillance colonoscopy", 3),
                listOf("bone_density_scan", "Bone density scan (DEXA)", 0),
            ),
            ibd.map { listOf(it.key, it.label, it.intervalYears) },
        )
        assertTrue(ibd.all { it.conditionOnly })
        assertTrue(GENERAL_SCREENINGS.none { it.key == "bone_density_scan" })
    }
}
