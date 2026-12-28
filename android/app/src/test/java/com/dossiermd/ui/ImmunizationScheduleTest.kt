package com.dossiermd.ui

import com.dossiermd.data.ImmunizationOut
import com.google.gson.JsonElement
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.time.LocalDate

/**
 * The immunisation schedule stops inventing clinical claims:
 *   - "0 Recorded" sat above four recorded doses;
 *   - every infant vaccine read OVERDUE for an 8-year-old;
 *   - a 47-year-old was told he is overdue for rotavirus;
 *   - a 34-year-old with no date of birth saw the whole infant schedule stamped UPCOMING.
 *
 * TWIN: web `src/lib/immunizations.ts`, iOS `Screens/ImmunizationsScreen.swift`, and the offline
 * viewer via `viewer/src/sections/Immunizations.tsx`. Keep the rules identical; the shared
 * vectors are `tests/fixtures/immunization_schedule_v1.json`.
 *
 * These tests assert BEHAVIOUR, never the `maxMonths` numbers themselves: the ceilings are
 * clinical reference data pending clinical review and a clinical review must be able to move
 * any one of them without breaking this suite.
 */
class ImmunizationScheduleTest {

    private fun dose(code: String, n: Int?, on: String = "2026-01-01") =
        ImmunizationOut(
            id = "$code-$n-$on", member_id = "m1", vaccine_code = code,
            dose_number = n, given_on = on,
        )

    private fun yr(n: Int) = n * 12

    private val fixture: JsonObject by lazy {
        val file = sequenceOf(
            File("../tests/fixtures/immunization_schedule_v1.json"),
            File("../../tests/fixtures/immunization_schedule_v1.json"),
        ).first { it.exists() }
        JsonParser.parseString(file.readText()).asJsonObject
    }

    private fun JsonElement.stringOrNull() = if (isJsonNull) null else asString

    @Test
    fun `ages in months match the shared vectors`() {
        for (row in fixture.getAsJsonArray("ages").map { it.asJsonObject }) {
            assertEquals(
                row["name"].asString,
                if (row["months"].isJsonNull) null else row["months"].asInt,
                ageInMonths(row["birth_date"].stringOrNull(), LocalDate.parse(row["today"].asString)),
            )
        }
    }

    private fun records(row: JsonObject) = row.getAsJsonArray("records").mapIndexed { i, r ->
        val o = r.asJsonObject
        ImmunizationOut(
            id = "r$i", member_id = "m1", vaccine_code = o["code"].asString,
            dose_number = o["dose"].asInt, given_on = o["given_on"].stringOrNull(), brand = o["brand"]?.asString,
        )
    }

    private fun schedule(row: JsonObject) =
        scheduleStatus(records(row), row["birth_date"].stringOrNull(), LocalDate.parse(row["today"].asString))

    /** The schedule on 27 December 2026 for someone born that many months before. */
    private fun atAge(records: List<ImmunizationOut>, months: Int?): List<ScheduleDose> {
        val today = LocalDate.of(2026, 12, 27)
        return scheduleStatus(records, months?.let { today.minusMonths(it.toLong()).toString() }, today)
    }

    @Test
    fun `the waits after the dose before match the shared fixture`() {
        fun wait(o: JsonObject) = DoseWait(o["weeks"]?.asInt ?: 0, o["months"]?.asInt ?: 0, o["overdue_after"]?.asInt)
        assertEquals(
            fixture.getAsJsonArray("intervals").map { it.asJsonObject }.map { row ->
                listOf(row["code"].asString, row["dose"].asInt, wait(row),
                    row.getAsJsonObject("late")?.let {
                        LateWait(wait(it), it["from_months"]?.asInt, it["previous_from_months"]?.asInt, it["first_from_months"]?.asInt)
                    }, row["min_months"]?.asInt, row.getAsJsonObject("after_first")?.let(::wait))
            },
            VACCINES.flatMap { v -> v.doses.filter { it.after != null }.map { listOf(v.code, it.dose, it.after, it.late, it.minMonths, it.afterFirst) } },
        )
    }

    @Test
    fun `the last month of each usual age range matches the shared fixture`() {
        assertEquals(
            fixture.getAsJsonArray("through_months").map { it.asJsonObject }
                .map { Triple(it["code"].asString, it["dose"].asInt, it["months"].asInt) },
            VACCINES.flatMap { v -> v.doses.filter { it.throughMonths != null }.map { Triple(v.code, it.dose, it.throughMonths) } },
        )
    }

    @Test
    fun `the brands and the dose one of them makes unnecessary match the shared fixture`() {
        assertEquals(
            fixture.getAsJsonArray("brands").map { it.asJsonObject }.map { row ->
                val not = row.getAsJsonObject("not_after")
                listOf(row["code"].asString, row.getAsJsonArray("brands").map { it.asString }, not["dose"].asInt to not["brand"].asString)
            },
            VACCINES.filter { it.brands.isNotEmpty() }.map { v ->
                listOf(v.code, v.brands, v.doses.single { it.notAfterBrand != null }.let { it.dose to it.notAfterBrand })
            },
        )
        assertEquals(fixture["no_brand"].asString, NO_BRAND)
    }

    @Test
    fun `what finishes a series matches the shared fixture`() {
        assertEquals(
            fixture.getAsJsonArray("complete_when").map { it.asJsonObject }.map { row ->
                row["code"].asString to CompletingDose(
                    row["count"].asInt, DoseWait(row["gap_weeks"]?.asInt ?: 0, row["gap_months"]?.asInt ?: 0),
                    row["from_months"]?.asInt, row["first_from_months"]?.asInt, row["first_before_months"]?.asInt,
                )
            },
            VACCINES.flatMap { v -> v.completeWhen.map { v.code to it } },
        )
    }

    @Test
    fun `schedules match the shared vectors`() {
        for (row in fixture.getAsJsonArray("schedules").map { it.asJsonObject }) {
            val name = row["name"].asString
            val records = records(row)
            val schedule = schedule(row)
            val summary = row.getAsJsonObject("summary")
            assertEquals(
                name,
                ImmunizationSummary(
                    summary["recorded"].asInt, summary["given"].asInt, summary["due"].asInt, summary["overdue"].asInt,
                ),
                summarize(schedule, records),
            )
            for (want in row.getAsJsonArray("expect").map { it.asJsonObject }) {
                val s = schedule.first {
                    it.vaccine.code == want["code"].asString && it.dose.dose == want["dose"].asInt
                }
                assertEquals(
                    "$name: ${want["code"].asString} ${want["dose"].asInt}",
                    listOf(want["status"].asString, want["given_on"].stringOrNull(), want["label"].asString),
                    listOf(s.status.name.lowercase(), s.givenOn, doseStatusLabel(s)),
                )
            }
        }
    }

    @Test
    fun `due dates match the shared vectors`() {
        for (row in fixture.getAsJsonArray("due_dates").map { it.asJsonObject }) {
            val s = schedule(row).first { it.vaccine.code == row["code"].asString && it.dose.dose == row["dose"].asInt }
            assertEquals(
                row["name"].asString,
                row["status"].asString to row["due_on"].stringOrNull(),
                s.status.name.lowercase() to doseDueOn(s, row["birth_date"].stringOrNull()),
            )
        }
    }

    @Test
    fun `the next dose matches the shared vectors`() {
        for (row in fixture.getAsJsonArray("next_doses").map { it.asJsonObject }) {
            val want = row["next"].takeUnless { it.isJsonNull }?.asJsonObject
            assertEquals(
                row["name"].asString,
                want?.let { it["code"].asString to it["dose"].asInt },
                nextDose(schedule(row), row["birth_date"].stringOrNull())?.let { it.vaccine.code to it.dose.dose },
            )
        }
    }

    @Test
    fun `the due-date and dose detail copy matches the shared fixture`() {
        val copy = fixture.getAsJsonObject("next_line")
        val birthDate = copy["birth_date"].asString
        fun shown(key: JsonElement) = Regex("\\{(.+)\\}").replace(key.asString) { fmtDate(it.groupValues[1]) }
        for (want in listOf("series", "single", "undated").map { copy.getAsJsonObject(it) }) {
            val s = scheduleStatus(emptyList(), birthDate, LocalDate.parse(copy["today"].asString))
                .filter { it.vaccine.code == want["code"].asString && it.dose.dose == want["dose"].asInt }
            assertEquals(shown(want["timing"]), doseTiming(s.single(), birthDate))
            assertEquals(shown(want["line"]), nextDoseLine(s, birthDate))
        }
        assertEquals(null, nextDoseLine(emptyList(), birthDate))
        for (row in fixture.getAsJsonArray("dose_details").map { it.asJsonObject }) {
            assertEquals(
                row["text"].asString,
                doseDetails(dose("mmr", 1).copy(
                    brand = row["brand"]?.asString, provider = row["provider"].stringOrNull(), lot = row["lot"].stringOrNull(), site = row["site"].stringOrNull(),
                )),
            )
        }
    }

    @Test
    fun `the adult age and the copy match the shared fixture`() {
        assertEquals(fixture["adult_age_months"].asInt, ADULT_AGE_MONTHS)
        assertEquals(
            fixture.getAsJsonObject("labels").entrySet().associate { it.key to it.value.asString },
            STATUS_LABEL.mapKeys { it.key.name.lowercase() },
        )
        assertEquals(fixture["had_it_date_unknown"].asString, HAD_IT_DATE_UNKNOWN)
        val died = fixture.getAsJsonObject("has_died")
        assertEquals(died["line"].asString, hasDiedLine(died["name"].asString))
    }

    @Test
    fun `a 47-year-old is not overdue for rotavirus`() {
        val rv = atAge(emptyList(), yr(47)).filter { it.vaccine.code == "rv" }
        assertTrue("the catalog must still emit a row for every dose", rv.isNotEmpty())
        assertTrue(
            "an infant series must leave the schedule once its window has closed",
            rv.all { it.status == DoseStatus.NOT_APPLICABLE },
        )
    }

    @Test
    fun `an 8-year-old is not overdue for the infant series`() {
        val out = atAge(emptyList(), yr(8))
        assertTrue(
            out.filter { it.vaccine.code in listOf("rv", "hib", "pcv") }
                .none { it.status == DoseStatus.OVERDUE },
        )
        // The ceiling is a comparison, not a blanket mute. Two rows must still read OVERDUE at 8:
        // MMR dose 2 (recommended at 4 years, no upper bound at all) and Polio dose 4 (recommended
        // at 4 years, with a ceiling this child is nowhere near).
        assertTrue(out.any { it.vaccine.code == "mmr" && it.status == DoseStatus.OVERDUE })
        assertTrue(out.any { it.vaccine.code == "ipv" && it.status == DoseStatus.OVERDUE })
    }

    @Test
    fun `with no date of birth the schedule says so instead of guessing`() {
        val out = atAge(emptyList(), null)
        assertTrue(
            "'Upcoming' is a claim about the future we cannot make with no DOB",
            out.none { it.status == DoseStatus.UPCOMING },
        )
        assertTrue(out.all { it.status == DoseStatus.UNKNOWN })
    }

    @Test
    fun `a recorded dose is still given even with no date of birth`() {
        val out = atAge(listOf(dose("hepb", 1)), null)
        val hepb = out.filter { it.vaccine.code == "hepb" }
        assertEquals(DoseStatus.GIVEN, hepb[0].status)
        assertEquals(DoseStatus.UNKNOWN, hepb[1].status)
    }

    @Test
    fun `a recorded dose is credited to its own dose number`() {
        val hepb = atAge(listOf(dose("hepb", 3)), 24).filter { it.vaccine.code == "hepb" }
        assertEquals(DoseStatus.GIVEN, hepb[2].status)
        assertEquals("2026-01-01", hepb[2].givenOn)
        assertFalse(
            "dose 1 was never given and must not be credited",
            hepb[0].status == DoseStatus.GIVEN,
        )
    }

    @Test
    fun `a recorded dose with no dose number still falls back to order`() {
        val hepb = atAge(
            listOf(dose("hepb", null, "2026-01-01"), dose("hepb", null, "2026-02-01")), 24,
        ).filter { it.vaccine.code == "hepb" }
        assertEquals(DoseStatus.GIVEN, hepb[0].status)
        assertEquals("2026-01-01", hepb[0].givenOn)
        assertEquals(DoseStatus.GIVEN, hepb[1].status)
        assertEquals("2026-02-01", hepb[1].givenOn)
    }

    @Test
    fun `a numbered dose does not steal the slot an unnumbered one falls into`() {
        // One record says "dose 3"; one says nothing. The numbered one takes dose 3 and the
        // unnumbered one fills the first slot still free — never the slot already claimed.
        val hepb = atAge(
            listOf(dose("hepb", 3, "2026-01-01"), dose("hepb", null, "2026-02-01")), 24,
        ).filter { it.vaccine.code == "hepb" }
        assertEquals(DoseStatus.GIVEN, hepb[0].status)
        assertEquals("2026-02-01", hepb[0].givenOn)
        assertEquals(DoseStatus.GIVEN, hepb[2].status)
        assertEquals("2026-01-01", hepb[2].givenOn)
    }

    @Test
    fun `a dose that was actually given outranks a closed window`() {
        // A fact beats a catalog. A 47-year-old who HAS a rotavirus record still sees it as given.
        val rv = atAge(listOf(dose("rv", 1)), yr(47)).filter { it.vaccine.code == "rv" }
        assertEquals(DoseStatus.GIVEN, rv[0].status)
        assertEquals(DoseStatus.NOT_APPLICABLE, rv[1].status)
    }

    @Test
    fun `every recorded dose is counted, even one the catalog does not know`() {
        val records = listOf(dose("hepb", 1), dose("hepb", 2), dose("mmr", 1), dose("bcg", 1))
        val summary = summarize(atAge(records, 24), records)
        assertEquals("the Recorded tile counts RECORDS; four were recorded", 4, summary.recorded)
        assertEquals("only three of them matched a catalog dose", 3, summary.given)
    }

    @Test
    fun `every status has a label and none of them is blank`() {
        for (status in DoseStatus.entries) {
            val label = STATUS_LABEL[status]
            assertTrue("no label for $status", !label.isNullOrBlank())
        }
    }
}
