package com.dossiermd.ui

import com.dossiermd.data.CareProviderOut
import com.dossiermd.data.CollectedHistory
import com.dossiermd.data.MemberDto
import com.dossiermd.data.RecordOut
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.offline.ALL_RECORDS_PAGE
import com.dossiermd.ui.design.ReadFact
import com.google.gson.Gson
import com.google.gson.JsonElement
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import com.google.gson.reflect.TypeToken
import java.io.File
import java.io.IOException
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Test

/**
 * The emergency card is the one surface designed to be read by someone who cannot ask the patient.
 * The fixture is shared with web `emergencyCard.test.ts` and iOS `EmergencyCardVectorsTests.swift`.
 */
class EmergencyCardTest {
    private val vectors = JsonParser.parseString(
        generateSequence(File("").absoluteFile) { it.parentFile }
            .map { File(it, "tests/fixtures/emergency_card_vectors.json") }.first { it.exists() }.readText(),
    ).asJsonObject

    private inline fun <reified T> rows(key: String): List<T> =
        Gson().fromJson(vectors[key], TypeToken.getParameterized(List::class.java, T::class.java).type)
    private fun cases(key: String) = vectors.getAsJsonArray(key).map { it.asJsonObject }
    private fun JsonObject.text(key: String): String? = get(key)?.takeUnless(JsonElement::isJsonNull)?.asString
    private fun JsonObject.strings(key: String): List<String>? = getAsJsonArray(key)?.map { it.asString }

    private fun <T> fact(state: String?, value: T): ReadFact<T> = when (state) {
        "pending" -> ReadFact.Pending
        "unavailable", "incomplete" -> ReadFact.Unavailable(IOException("offline"))
        else -> ReadFact.Known(value)
    }

    @Test fun `every shared case reads the same on every client`() {
        for (case in cases("cases")) {
            val name = case.text("name")
            val card = buildEmergencyCard(
                person = rows<MemberDto>("members").first { it.id == case.text("member") },
                records = fact(case.text("records"), rows<RecordOut>("records")),
                medications = fact(case.text("medications"), rows<SupplementOut>("medications")),
                contacts = if (case.text("contacts") == "off") null else fact(
                    case.text("contacts"),
                    CollectedHistory(rows<CareProviderOut>("contacts"), case.text("contacts") != "partial", null),
                ),
                format = EmergencyFormat({ "[$it]" }, { "[$it]" }, vectors.text("today")!!),
                savedCopy = case["saved_copy"].takeUnless { it.isJsonNull }?.let { EmergencySavedCopy(it.asJsonObject.text("at")) },
                recordsIncomplete = case.text("records") == "incomplete",
                privateLeftOut = case["private_left_out"]?.asBoolean == true,
            )
            assertEquals(name, case.strings("text"), emergencyText(card).split("\n"))
            assertEquals(name, case["shareable"].asBoolean, card.shareable)
            assertEquals(name, case["includes_private"].asBoolean, card.includesPrivate)
            assertFalse(name, emergencyText(card).contains("ICE-EXTRA-SECRET"))
        }
    }

    @Test fun `free text stays on one line and only plain numbers are linked`() {
        for (case in cases("one_line")) assertEquals(case.text("out"), oneLine(case.text("in")))
        for (case in cases("dial_links")) assertEquals(case.text("in"), case.text("out"), dialLink(case.text("in")!!))
        for (case in cases("birth_lines")) {
            assertEquals(case.text("out"), birthIdentityLine(case.text("birth_date"), case.text("birth_year")?.toInt()) { "[$it]" })
        }
    }

    @Test fun `the dialog sends only what the emergency contact switch changed`() {
        for (case in cases("contact_changes")) {
            val roles = case["roles"].takeUnless { it.isJsonNull }?.asJsonArray?.map { it.asString }
            val out = case.getAsJsonObject("out")
            assertEquals(
                case.text("name"),
                EmergencyContactChange(out.strings("roles"), out.text("contact_relationship")),
                emergencyContactChange(roles, roles != null, case["marked"].asBoolean, case.text("relationship")!!),
            )
        }
    }

    @Test fun `a deletion while the pages are read starts the read again`() = runBlocking {
        val all = MutableList(5, ::record)
        val read = collectAllRecords(3) { limit, offset ->
            all.drop(offset).take(limit).also { if (offset == 0 && all.size == 5) all.removeAt(0) }
        }
        assertEquals(listOf("r1", "r2", "r3", "r4"), read.map { it.id })
        var next = 0
        assertThrows(RecordsChangedException::class.java) {
            runBlocking { collectAllRecords(3) { limit, _ -> List(limit) { record(next++) } } }
        }
        Unit
    }

    @Test fun `a page that left private entries out is not the last`() = runBlocking {
        // Every other row is private, the shared row of two pages included, and the last page is short.
        var all = List(8, ::record)
        var leftOut = 0
        fun page(limit: Int, offset: Int): List<RecordOut> {
            val (private, shown) = all.drop(offset).take(limit).partition { it.id.drop(1).toInt() % 2 == 0 }
            if (private.isNotEmpty()) leftOut++
            return shown
        }
        val read = collectAllRecords(3, leftOutAnswers = { leftOut }) { limit, offset -> page(limit, offset) }
        assertEquals(listOf("r1", "r3", "r5", "r7"), read.map { it.id })

        // Two rows are deleted before the second page: nothing between the pages is lost.
        var calls = 0
        val moved = collectAllRecords(3, leftOutAnswers = { leftOut }) { limit, offset ->
            if (calls++ == 1) all = all.drop(2)
            page(limit, offset)
        }
        assertEquals(listOf("r3", "r5", "r7"), moved.map { it.id })
    }

    private fun record(id: Int) = RecordOut(id = "r$id", member_id = "m1", record_type = "allergy", title = "Peanuts")

    @Test fun `every page of records is read, and a page that fails fails them all`() = runBlocking {
        for ((count, reads) in listOf(0 to 1, 5 to 1, ALL_RECORDS_PAGE to 2, ALL_RECORDS_PAGE + 1 to 2, 2 * ALL_RECORDS_PAGE to 3)) {
            val all = List(count, ::record)
            var calls = 0
            val read = collectAllRecords(ALL_RECORDS_PAGE) { limit, offset -> calls++; all.drop(offset).take(limit) }
            assertEquals(count, read.size)
            assertEquals(reads, calls)
        }
        assertThrows(IOException::class.java) {
            runBlocking {
                collectAllRecords(ALL_RECORDS_PAGE) { limit, offset ->
                    if (offset > 0) throw IOException("page 2")
                    List(limit, ::record)
                }
            }
        }
        Unit
    }
}
