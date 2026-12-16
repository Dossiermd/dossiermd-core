package com.dossiermd.ui

import com.dossiermd.data.RecordCreate
import com.dossiermd.data.RecordOut
import com.google.gson.JsonElement
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Twin vectors, read from the ONE fixture shared with web `records.test.ts` and iOS
 *  `RecordDatePrecisionTests.swift`: tests/fixtures/record_dates_v1.json. */
class RecordDatePrecisionTest {
    private val fixture: JsonObject = JsonParser.parseString(
        requireNotNull(javaClass.classLoader?.getResource("record_dates_v1.json")).readText(),
    ).asJsonObject
    private val copy = fixture["copy"].asJsonObject

    @After fun resetFormat() { DateFormatPrefs.clear() }

    private fun JsonObject.str(key: String): String? = get(key)?.takeUnless(JsonElement::isJsonNull)?.asString
    private fun JsonObject.int(key: String): Int? = get(key)?.takeUnless(JsonElement::isJsonNull)?.asInt
    private fun JsonObject.bool(key: String): Boolean = get(key)?.takeUnless(JsonElement::isJsonNull)?.asBoolean ?: false
    private fun label(r: JsonObject) = recordDateLabel(r.str("date_precision"), r.int("occurred_year"), r.str("occurred_on"), r.bool("occurred_on_approximate"))
    private fun form(f: JsonObject) = RecordFormState(f.str("precision")!!, f.str("occurred_on")!!, f.str("occurred_year")!!, f.bool("approximate"), f.str("ended_on")!!)

    @Test fun `year and unknown labels match the fixture`() {
        for (case in fixture["labels"].asJsonArray.map { it.asJsonObject }) {
            assertEquals(case.toString(), case.str("label"), label(case["record"].asJsonObject))
        }
    }

    @Test fun `day labels use the account date format and keep the tilde`() {
        for (style in listOf("dmy", "mdy", "ymd")) {
            DateFormatPrefs.dateStyle = style
            for (case in fixture["day_labels"].asJsonArray.map { it.asJsonObject }) {
                val expected = (if (case.bool("approximate")) "~" else "") + fmtDate(case.str("day"))
                assertEquals(case.toString(), expected, label(case["record"].asJsonObject))
            }
        }
        // A January legacy day is a day, never re-read as a year.
        assertEquals(fmtDate("2015-01-01"), recordDateLabel(null, null, "2015-01-01"))
    }

    @Test fun `civil days do not move with the account zone`() {
        DateFormatPrefs.dateStyle = "dmy"
        DateFormatPrefs.timeZone = "UTC"
        val expected = recordDateLabel("day", null, "2020-03-29") // London's DST start day
        for (zone in listOf("Europe/London", "Asia/Kathmandu", "Pacific/Auckland")) {
            DateFormatPrefs.timeZone = zone
            assertEquals(zone, expected, recordDateLabel("day", null, "2020-03-29"))
            assertEquals(zone, "2015", recordDateLabel("year", 2015, null))
        }
    }

    @Test fun `ranges add the formatted end`() {
        for (case in fixture["ranges"].asJsonArray.map { it.asJsonObject }) {
            val r = case["record"].asJsonObject
            val end = case.str("end")
            val expected = case.str("start") + (end?.let { " – " + fmtDate(it) } ?: "")
            assertEquals(expected, recordDateRangeLabel(r.str("date_precision"), r.int("occurred_year"), r.str("occurred_on"), r.bool("occurred_on_approximate"), r.str("ended_on")))
        }
    }

    @Test fun `groups match the fixture`() {
        for (case in fixture["groups"].asJsonArray.map { it.asJsonObject }) {
            val r = case["record"].asJsonObject
            val g = case["group"].asJsonObject
            val expected = when (g.str("kind")) {
                "day" -> RecordDateGroup.Day(g.str("date")!!)
                "year" -> RecordDateGroup.Year(g.int("year")!!)
                else -> RecordDateGroup.Unknown
            }
            assertEquals(case.toString(), expected, recordDateGroup(r.str("date_precision"), r.int("occurred_year"), r.str("occurred_on")))
        }
    }

    @Test fun `vocabulary and statuses match the fixture`() {
        for ((type, v) in fixture["vocabulary"].asJsonObject.entrySet()) {
            val o = v.asJsonObject
            assertEquals(RecordVocabulary(o.str("titleExample")!!, o.str("dateLabel")!!, o.str("statusFallback")!!), recordVocabulary(type))
        }
        val statuses = fixture["statuses"].asJsonObject
        val today = statuses.str("today")!!
        for (case in statuses["cases"].asJsonArray.map { it.asJsonObject }) {
            val r = case["record"].asJsonObject
            val details = r["details"]?.asJsonObject?.entrySet()?.associate { it.key to it.value.asString }
            assertEquals(case.toString(), case.str("status"), recordStatus(r.str("record_type")!!, r.str("ended_on"), details, today))
        }
    }

    @Test fun `coding after a title edit matches the fixture`() {
        for (case in fixture["coding_after_title_edit"].asJsonArray.map { it.asJsonObject }) {
            val next = codingAfterTitleEdit(RecordCoding.of(case.str("state")!!), case.bool("has_code"), case.str("original")!!, case.str("edited")!!)
            assertEquals(case.toString(), case.str("next"), next.wire)
        }
    }

    @Test fun `update bodies send exactly the selected precision's fields`() {
        val base = RecordCreate(member_id = "member-1", record_type = "condition", title = "Synthetic", code_system = "icd10", code = "E11", code_display = "Type 2 diabetes")
        for (case in fixture["update_bodies"].asJsonArray.map { it.asJsonObject }) {
            val f = case["form"].asJsonObject
            val state = form(f)
            assertNull(case.toString(), recordDateError(state))
            val body = encode(base.withDates(recordDates(state)), RecordCoding.of(f.str("coding")!!))
            for ((key, value) in case["dates"].asJsonObject.entrySet()) {
                assertTrue("${case.str("name")} $key present", body.has(key))
                assertEquals("${case.str("name")} $key", value, body[key])
            }
            val coding = case["coding"]
            if (coding.isJsonNull) listOf("code_system", "code", "code_display").forEach { assertTrue("${case.str("name")} omits $it", !body.has(it)) }
            else for ((key, value) in coding.asJsonObject.entrySet()) assertEquals(value, body[key])
        }
    }

    @Test fun `switching precision keeps typed values but sends only the selected mode`() {
        val typed = RecordFormState("day", "2020-04-03", "2015", true, "")
        val asYear = typed.copy(precision = "year")
        assertEquals(RecordDates("year", null, 2015, true, null), recordDates(asYear))
        assertEquals(typed, asYear.copy(precision = "day"))
        assertEquals(RecordDates("unknown", null, null, false, null), recordDates(typed.copy(precision = "unknown")))
    }

    @Test fun `typed years parse strictly per the fixture`() {
        for (case in fixture["years"].asJsonArray.map { it.asJsonObject }) {
            assertEquals(case.toString(), case.int("year"), parseRecordYear(case.str("text")!!))
        }
    }

    @Test fun `only catalogue-backed types are codeable`() {
        assertEquals(listOf("condition", "allergy", "intolerance"),
            fixture["vocabulary"].asJsonObject.keySet().filter(::isCodeableRecordType))
    }

    @Test fun `a dropped concept re-decides from the saved name and nothing else changes the decision`() {
        assertEquals(RecordCoding.PRESERVE, effectiveRecordCoding(RecordCoding.REPLACE, false, true, "Asthma", "asthma"))
        assertEquals(RecordCoding.CHOICE_REQUIRED, effectiveRecordCoding(RecordCoding.REPLACE, false, true, "Asthma", "Wheeze"))
        assertEquals(RecordCoding.REPLACE, effectiveRecordCoding(RecordCoding.REPLACE, true, true, "Asthma", "Wheeze"))
        for (state in listOf(RecordCoding.PRESERVE, RecordCoding.CLEAR, RecordCoding.CHOICE_REQUIRED)) {
            assertEquals(state, effectiveRecordCoding(state, false, true, "Asthma", "Asthma"))
        }
    }

    @Test fun `year 1 and 9999 are valid and stay years`() {
        for (year in listOf("1", "0001", "9999")) {
            val state = RecordFormState("year", "", year, false, "")
            assertNull(recordDateError(state))
            assertEquals(year.toInt(), recordDates(state).occurred_year)
            assertNull(recordDates(state).occurred_on)
        }
    }

    @Test fun `invalid forms are refused with the fixture copy`() {
        for (case in fixture["invalid_forms"].asJsonArray.map { it.asJsonObject }) {
            assertEquals(case.toString(), copy.str("invalid_date"), recordDateError(form(case)))
        }
        assertEquals(copy.str("invalid_date"), RecordCopy.INVALID_DATE)
    }

    @Test fun `copy is verbatim`() {
        val actual = mapOf(
            "precision_day" to RecordCopy.PRECISION_DAY, "precision_year" to RecordCopy.PRECISION_YEAR,
            "precision_unknown" to RecordCopy.PRECISION_UNKNOWN, "approximate" to RecordCopy.APPROXIMATE,
            "year_field" to RecordCopy.YEAR_FIELD, "date_unknown" to RecordCopy.DATE_UNKNOWN, "around" to RecordCopy.AROUND,
            "choose_code" to RecordCopy.CHOOSE_CODE, "save_free_text" to RecordCopy.SAVE_FREE_TEXT,
            "coding_error" to RecordCopy.CODING_ERROR, "coding_choice_required" to RecordCopy.CODING_CHOICE_REQUIRED,
            "invalid_date" to RecordCopy.INVALID_DATE, "year_group_unknown" to RecordCopy.YEAR_GROUP_UNKNOWN,
        )
        assertEquals(copy.entrySet().associate { it.key to it.value.asString }, actual)
    }

    @Test fun `new records default to unknown and edits load the resolved fields`() {
        assertEquals(RecordFormState(), recordFormState(null))
        assertEquals("unknown", recordFormState(null).precision)
        val year = RecordOut(id = "r", member_id = "m", record_type = "condition", title = "Asthma", date_precision = "year", occurred_year = 2015, occurred_on_approximate = true)
        assertEquals(RecordFormState("year", "", "2015", true, ""), recordFormState(year))
        val legacy = RecordOut(id = "r", member_id = "m", record_type = "condition", title = "Asthma", occurred_on = "2015-01-01")
        assertEquals("day", recordFormState(legacy).precision)
    }

    @Test fun `RecordOut overloads delegate to the raw helpers`() {
        val year = RecordOut(id = "r", member_id = "m", record_type = "note", title = "x", date_precision = "year", occurred_year = 2015, ended_on = "2021-05-06")
        assertEquals("2015 – " + fmtDate("2021-05-06"), recordDateRangeLabel(year))
        assertEquals(RecordDateGroup.Year(2015), recordDateGroup(year))
        assertNotNull(recordStatus(year, "2026-10-25"))
        assertEquals("Note", recordStatus(year, "2026-10-25"))
    }

    private fun encode(record: RecordCreate, coding: RecordCoding): JsonObject {
        val buffer = okio.Buffer()
        recordUpdateBody(record, coding).writeTo(buffer)
        return JsonParser.parseString(buffer.readUtf8()).asJsonObject
    }
}
