package com.dossiermd.ui

import com.google.gson.JsonObject
import com.google.gson.JsonParser
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

// TWIN: shared vectors tests/fixtures/report_recipients_v1.json ↔ web lib/reportRecipients.test.ts
// ↔ iOS ReportScheduleValidationTests.swift. Every vector of the fixture runs here verbatim.
class ReportRecipientsTest {
    private val fixture: JsonObject by lazy {
        val stream = requireNotNull(javaClass.getResourceAsStream("/report_recipients_v1.json"))
        stream.bufferedReader().use { JsonParser.parseReader(it).asJsonObject }
    }

    @Test fun copyIsTheFixtureCopy() {
        assertEquals(fixture["error"].asString, REPORT_RECIPIENT_ERROR)
    }

    @Test fun everyLocalVectorMatches() {
        val vectors = fixture["local"].asJsonArray.map { it.asJsonObject }
        assert(vectors.size >= 30)
        for (v in vectors) {
            val value = v["value"].asString
            val required = v["required"].asBoolean
            val expected = v["error"].takeUnless { it.isJsonNull }?.asString
            assertEquals("value=${value.map { it.code }} required=$required", expected, reportRecipientError(value, required))
        }
    }

    @Test fun trimUsesOnlyTheFixtureWhitespaceSet() {
        for (cp in fixture["whitespace"].asJsonArray.map { it.asInt }) {
            val ws = cp.toChar().toString()
            assertEquals("U+%04X".format(cp), "a@b.c", trimRecipient(ws + "a@b.c" + ws))
            // Inside an address the same set is refused (controls refuse anyway).
            assertEquals("U+%04X".format(cp), REPORT_RECIPIENT_ERROR, reportRecipientError("a${ws}x@b.c", true))
        }
        // Not in the set: Kotlin's isWhitespace would trim U+001C..U+001F/U+0085; the twin must not.
        assertEquals("\u0085a@b.c", trimRecipient("\u0085a@b.c"))
        assertEquals("​a@b.c", trimRecipient("​a@b.c"))
    }

    /** The web helper's literal regexes, with JavaScript's \s spelled out from the fixture set, are
     *  the reference: a seeded fuzz over the edge alphabet must agree with the hand-written port. */
    @Test fun agreesWithTheWebRegexesOnFuzzedInput() {
        val ws = fixture["whitespace"].asJsonArray.joinToString("") { "\\u%04X".format(it.asInt) }
        val wrapper = Regex("^[^<>]*<([^<>]+)>$")
        val shape = Regex("^[^$ws@<>]+@[^$ws@<>]+\\.[^$ws@<>]+$")
        val wsChars = fixture["whitespace"].asJsonArray.map { it.asInt.toChar() }.toSet()
        fun reference(value: String, required: Boolean): String? {
            if (value.any { it.code <= 0x1F || it.code == 0x7F }) return REPORT_RECIPIENT_ERROR
            val trimmed = value.trim { it in wsChars }
            if (trimmed.isEmpty()) return if (required) REPORT_RECIPIENT_ERROR else null
            val address = wrapper.find(trimmed)?.groupValues?.get(1) ?: trimmed
            return if (shape.matches(address)) null else REPORT_RECIPIENT_ERROR
        }
        val alphabet = listOf("a", "b", "@", ".", "<", ">", " ", "　", "﻿", " ", "\t", "é", "長", "+", "\u0085")
        val random = java.util.Random(20261020)
        repeat(20_000) {
            val value = (0 until random.nextInt(9)).joinToString("") { alphabet[random.nextInt(alphabet.size)] }
            for (required in listOf(true, false)) {
                assertEquals("value=${value.map { it.code }}", reference(value, required), reportRecipientError(value, required))
            }
        }
    }

    private fun httpError(status: Int, json: Boolean, detail: com.google.gson.JsonElement?): retrofit2.HttpException {
        val body = if (json) JsonObject().apply { add("detail", detail) }.toString() else "<html>Portal</html>"
        val type = (if (json) "application/json" else "text/html").toMediaType()
        return retrofit2.HttpException(retrofit2.Response.error<Any>(status, body.toResponseBody(type)))
    }

    @Test fun everyServerVectorMatchesBothReaders() {
        for (v in fixture["server"].asJsonArray.map { it.asJsonObject }) {
            val name = v["name"].asString
            val status = v["status"].asInt
            val json = v["json"].asBoolean
            val detail = v["detail"].takeUnless { it.isJsonNull }
            val expected = v["error"].takeUnless { it.isJsonNull }?.asString
            assertEquals(name, expected, recipientValidationError(status, json, detail))
            assertEquals(name, expected, recipientValidationError(httpError(status, json, detail)))
        }
    }

    @Test fun nonHttpFailuresAndWrappedCausesAreRead() {
        assertNull(recipientValidationError(java.io.IOException("offline")))
        assertNull(recipientValidationError(kotlinx.coroutines.CancellationException("left")))
        val located = JsonParser.parseString("""[{"loc":["body","recipient_email"],"input":"SECRET_SENTINEL"}]""")
        assertEquals(REPORT_RECIPIENT_ERROR,
            recipientValidationError(IllegalStateException("wrapped", httpError(422, true, located))))
        // The returned copy never carries the server's input/msg.
        assertEquals(fixture["error"].asString, recipientValidationError(httpError(422, true, located)))
    }
}
