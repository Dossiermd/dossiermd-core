package com.dossiermd.data

import com.dossiermd.ui.RecordCoding
import com.dossiermd.ui.RecordFormState
import com.dossiermd.ui.recordDates
import com.dossiermd.ui.recordFormState
import com.dossiermd.ui.withDates
import com.google.gson.Gson
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** The full record editor's PATCH names every date key and its coding decision
 *  explicitly; old payloads still decode. Twin: iOS RecordUpdateBodyTests.swift. */
class RecordUpdateBodyTest {
    private fun json(body: okhttp3.RequestBody): JsonObject {
        val buffer = okio.Buffer()
        body.writeTo(buffer)
        return JsonParser.parseString(buffer.readUtf8()).asJsonObject
    }
    private val base = RecordCreate(member_id = "member-1", record_type = "condition", title = "Synthetic")

    @Test fun yearUpdateExplicitlyClearsTheOldDay() {
        val value = RecordCreate(
            member_id = "member-1", record_type = "condition", title = "Synthetic",
            date_precision = "year", occurred_year = 2015,
        )
        val body = json(value.toUpdateBody())
        assertEquals("year", body["date_precision"].asString)
        assertEquals(2015, body["occurred_year"].asInt)
        assertTrue(body["occurred_on"].isJsonNull)
        assertTrue(body["ended_on"].isJsonNull)
    }

    @Test fun dayUpdateClearsTheYearAndUnknownClearsBoth() {
        val day = json(base.withDates(recordDates(RecordFormState("day", "2020-04-03", "2015", false, ""))).toUpdateBody())
        assertEquals("day", day["date_precision"].asString)
        assertEquals("2020-04-03", day["occurred_on"].asString)
        assertTrue(day["occurred_year"].isJsonNull)
        val unknown = json(base.withDates(recordDates(RecordFormState("unknown", "2020-04-03", "2015", true, ""))).toUpdateBody())
        assertEquals("unknown", unknown["date_precision"].asString)
        assertTrue(unknown["occurred_on"].isJsonNull)
        assertTrue(unknown["occurred_year"].isJsonNull)
        assertFalse(unknown["occurred_on_approximate"].asBoolean)
    }

    @Test fun everyRecordTypeSendsItsEndExplicitly() {
        for (type in listOf("condition", "medication", "allergy", "note")) {
            assertTrue(type, json(base.copy(record_type = type).toUpdateBody())["ended_on"].isJsonNull)
        }
    }

    @Test fun codingDecisionsEncodeIndependentlyOfSuggestions() {
        val coded = base.copy(code_system = "icd10", code = "E11", code_display = "Type 2 diabetes")
        val preserve = json(coded.copy(coding = RecordCoding.PRESERVE.wire).toUpdateBody())
        listOf("code_system", "code", "code_display").forEach { assertFalse("preserve omits $it", preserve.has(it)) }
        val clear = json(coded.copy(coding = RecordCoding.CLEAR.wire).toUpdateBody())
        listOf("code_system", "code", "code_display").forEach { assertTrue("clear nulls $it", clear[it].isJsonNull) }
        val replace = json(coded.copy(coding = RecordCoding.REPLACE.wire).toUpdateBody())
        assertEquals("icd10", replace["code_system"].asString)
        assertEquals("E11", replace["code"].asString)
        assertEquals("Type 2 diabetes", replace["code_display"].asString)
        // A replace whose concept has no code in this taxonomy is free text, never a partial triad.
        val uncodedReplace = json(base.copy(coding = RecordCoding.REPLACE.wire).toUpdateBody())
        listOf("code_system", "code", "code_display").forEach { assertTrue(uncodedReplace[it].isJsonNull) }
    }

    @Test fun choiceRequiredIsNotSubmittable() {
        val failure = runCatching { base.copy(coding = RecordCoding.CHOICE_REQUIRED.wire).toUpdateBody() }.exceptionOrNull()
        assertTrue(failure is IllegalArgumentException)
    }

    @Test fun theCodingDecisionNeverReachesTheWire() {
        val create = Gson().toJsonTree(base.copy(coding = RecordCoding.PRESERVE.wire)).asJsonObject
        assertFalse(create.has("coding"))
        assertFalse(json(base.copy(coding = RecordCoding.PRESERVE.wire).toUpdateBody()).has("coding"))
    }

    @Test fun oldAndNewRecordOutDecodeAndTheVaultKeepsTheYear() {
        val gson = Gson()
        val old = gson.fromJson("""{"id":"r","member_id":"m","record_type":"condition","title":"Asthma","occurred_on":"2015-01-01"}""", RecordOut::class.java)
        assertNull(old.date_precision)
        assertNull(old.occurred_year)
        assertEquals("day", recordFormState(old).precision)
        val year = gson.fromJson("""{"id":"r","member_id":"m","record_type":"condition","title":"Asthma","date_precision":"year","occurred_year":2015,"occurred_on":null,"occurred_on_approximate":true,"exclude_from_processing":false}""", RecordOut::class.java)
        val reread = gson.fromJson(gson.toJson(year), RecordOut::class.java)
        assertEquals("year", reread.date_precision)
        assertEquals(2015, reread.occurred_year)
        assertTrue(reread.occurred_on_approximate)
        val unknown = gson.fromJson("""{"id":"r","member_id":"m","record_type":"note","title":"x","date_precision":"unknown"}""", RecordOut::class.java)
        assertEquals(RecordFormState(), recordFormState(unknown))
    }

    @Test fun relatedPayloadsDecodeWithAndWithoutPrecision() {
        val gson = Gson()
        val risk = gson.fromJson("""{"title":"Asthma","relative_id":"x","date_precision":"year","occurred_year":1990}""", HereditaryRiskItem::class.java)
        assertEquals(1990, risk.occurred_year)
        assertNull(gson.fromJson("""{"title":"Asthma","relative_id":"x"}""", HereditaryRiskItem::class.java).date_precision)
        assertEquals("year", gson.fromJson("""{"record_type":"condition","title":"x","date_precision":"year","occurred_year":2001}""", ReportRecordItem::class.java).date_precision)
        assertEquals(2001, gson.fromJson("""{"shared_id":"s","record_type":"condition","title":"x","occurred_year":2001,"date_precision":"year"}""", FamilyHistoryEntry::class.java).occurred_year)
    }
}
