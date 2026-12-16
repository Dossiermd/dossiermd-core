package com.dossiermd.ui

import com.dossiermd.data.FamilyHistoryEntry
import com.dossiermd.data.HereditaryRiskItem
import com.dossiermd.data.HereditaryRiskOut
import com.dossiermd.data.RecordCreate
import com.dossiermd.data.RecordOut
import com.dossiermd.data.toUpdateBody
import com.google.gson.Gson
import com.google.gson.JsonNull
import com.google.gson.JsonParser
import okio.Buffer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Onset twins: same vectors as web `recordOnset.test.ts` and iOS `RecordOnsetTests.swift`. */
class RecordOnsetTest {
    @After fun resetFormat() { DateFormatPrefs.clear() }

    @Test fun `labels are honest about precision`() {
        assertEquals("Onset at age 42", onsetAgeLabel(42, "years"))
        assertEquals("Onset around age 42", onsetAgeLabel(42, "approximate"))
        assertEquals("Onset age unknown", onsetAgeLabel(null, "unknown"))
        assertEquals("Onset age unknown", onsetAgeLabel(null, null))
        assertEquals("Onset at age 0", onsetAgeLabel(0, "years"))
        assertEquals("Onset at age 130", onsetAgeLabel(130, "years"))
        // Malformed or out-of-range input never invents an age.
        assertEquals("Onset age unknown", onsetAgeLabel(131, "years"))
        assertEquals("Onset age unknown", onsetAgeLabel(-1, "approximate"))
        assertEquals("Onset age unknown", onsetAgeLabel(42, "unknown"))
        assertEquals("Onset age unknown", onsetAgeLabel(42, null))
        assertEquals("Onset age unknown", onsetAgeLabel(42, "decades"))
    }

    @Test fun `labels do not move with the account zone`() {
        for (zone in listOf("Europe/London", "Asia/Kathmandu", "Pacific/Auckland")) {
            DateFormatPrefs.timeZone = zone
            assertEquals(zone, "Onset around age 42", onsetAgeLabel(42, "approximate"))
        }
    }

    @Test fun `form copy is the frozen contract`() {
        assertEquals("Age at onset", OnsetCopy.FIELD)
        assertEquals(listOf("Exact age", "Approximate age", "I don't know"), ONSET_PRECISIONS.map { it.second })
        assertEquals(listOf("years", "approximate", "unknown"), ONSET_PRECISIONS.map { it.first })
        assertEquals("Relevant to blood relatives", OnsetCopy.HEREDITARY)
        assertEquals("This can help blood relatives understand their family history. Keep private still controls whether it can be shared.", OnsetCopy.HEREDITARY_EXPLANATION)
        assertEquals("Enter an age from 0 to 130, or choose unknown.", OnsetCopy.INVALID)
    }

    @Test fun `form state seeds from typed output and validates whole years`() {
        assertEquals(OnsetFormState(), onsetFormState(null))
        val gson = Gson()
        val legacy = gson.fromJson("""{"id":"r","member_id":"m","record_type":"condition","title":"T"}""", RecordOut::class.java)
        assertEquals(OnsetFormState(), onsetFormState(legacy))
        val typed = gson.fromJson("""{"id":"r","member_id":"m","record_type":"condition","title":"T","onset_age_years":42,"onset_age_precision":"approximate"}""", RecordOut::class.java)
        assertEquals(OnsetFormState("approximate", "42"), onsetFormState(typed))
        assertNull(onsetError(OnsetFormState("unknown", "")))
        assertNull(onsetError(OnsetFormState("unknown", "abc"))) // unknown ignores a stale typed age
        assertNull(onsetError(OnsetFormState("years", "0")))
        assertNull(onsetError(OnsetFormState("years", "130")))
        for (bad in listOf("", "131", "-1", "4.5", " 42", "+42", "٤٢")) {
            assertEquals(bad, OnsetCopy.INVALID, onsetError(OnsetFormState("years", bad)))
        }
        assertEquals(42 to "years", onsetFields(OnsetFormState("years", "42")))
        assertEquals(null to "unknown", onsetFields(OnsetFormState("unknown", "42")))
    }

    @Test fun `onset shows for conditions or a known onset and is sent only when known or changed`() {
        val gson = Gson()
        val known = gson.fromJson("""{"id":"r","member_id":"m","record_type":"note","title":"T","onset_age_years":4,"onset_age_precision":"years"}""", RecordOut::class.java)
        assertTrue(showsOnsetField("condition", null))
        assertTrue(showsOnsetField("family_history", null))
        assertFalse(showsOnsetField("medication", null))
        assertTrue(showsOnsetField("note", known))
        // create: only a known onset rides
        assertNull(onsetWirePair(OnsetFormState(), null, shown = true))
        assertEquals(42 to "approximate", onsetWirePair(OnsetFormState("approximate", "42"), null, shown = true))
        assertNull(onsetWirePair(OnsetFormState("approximate", "42"), null, shown = false))
        // edit: unchanged omits; a clear is null + unknown
        val initial = OnsetFormState("years", "4")
        assertNull(onsetWirePair(initial, initial, shown = true))
        assertEquals(null to "unknown", onsetWirePair(OnsetFormState(), initial, shown = true))
        assertEquals(5 to "years", onsetWirePair(OnsetFormState("years", "5"), initial, shown = true))
    }

    @Test fun `old payloads decode as unknown and new ones keep onset`() {
        val gson = Gson()
        val old = """{"title":"T","relative_id":"r"}"""
        val new = """{"title":"T","relative_id":"r","onset_age_years":42,"onset_age_precision":"approximate"}"""
        gson.fromJson(old, HereditaryRiskItem::class.java).let { assertEquals("Onset age unknown", onsetAgeLabel(it.onset_age_years, it.onset_age_precision)) }
        gson.fromJson(new, HereditaryRiskItem::class.java).let { assertEquals("Onset around age 42", onsetAgeLabel(it.onset_age_years, it.onset_age_precision)) }
        gson.fromJson(new, HereditaryRiskOut::class.java).let { assertEquals(42, it.onset_age_years); assertEquals("approximate", it.onset_age_precision) }
        gson.fromJson("""{"shared_id":"s","record_type":"condition","title":"T","onset_age_years":7,"onset_age_precision":"years"}""", FamilyHistoryEntry::class.java)
            .let { assertEquals("Onset at age 7", onsetAgeLabel(it.onset_age_years, it.onset_age_precision)) }
        gson.fromJson("""{"shared_id":"s","record_type":"condition","title":"T"}""", FamilyHistoryEntry::class.java)
            .let { assertNull(it.onset_age_years); assertEquals("Onset age unknown", onsetAgeLabel(it.onset_age_years, it.onset_age_precision)) }
    }

    private fun bodyJson(body: okhttp3.RequestBody) = JsonParser.parseString(Buffer().also { body.writeTo(it) }.readUtf8()).asJsonObject

    @Test fun `a deliberate clear sends both onset keys and an unrelated patch omits both`() {
        val base = RecordCreate(member_id = "m", record_type = "condition", title = "T")
        val cleared = bodyJson(base.copy(onset_age_years = null, onset_age_precision = "unknown").toUpdateBody())
        assertTrue(cleared.has("onset_age_years"))
        assertEquals(JsonNull.INSTANCE, cleared["onset_age_years"])
        assertEquals("unknown", cleared["onset_age_precision"].asString)
        val set = bodyJson(base.copy(onset_age_years = 42, onset_age_precision = "years").toUpdateBody())
        assertEquals(42, set["onset_age_years"].asInt)
        val sparse = bodyJson(base.toUpdateBody())
        assertFalse(sparse.has("onset_age_years"))
        assertFalse(sparse.has("onset_age_precision"))
    }

    @Test fun `reserved onset keys never ride in details`() {
        val details = mapOf("dose" to "5 mg", "onset_age_years" to "40", "onset_age_precision" to "years")
        val body = RecordCreate(member_id = "m", record_type = "condition", title = "T", details = details,
            onset_age_years = 42, onset_age_precision = "approximate")
        assertEquals(mapOf("dose" to "5 mg"), withoutOnsetKeys(details))
        assertNull(withoutOnsetKeys(mapOf("onset_age_years" to "40")))
        val update = bodyJson(body.toUpdateBody())
        assertEquals(setOf("dose"), update["details"].asJsonObject.keySet())
        assertEquals(42, update["onset_age_years"].asInt)
        // Details holding nothing but the reserved pair are sent as no details at all.
        val onlyReserved = bodyJson(body.copy(details = mapOf("onset_age_years" to "40")).toUpdateBody())
        assertFalse(onlyReserved.has("details"))
    }
}
