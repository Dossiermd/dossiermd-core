package com.dossiermd.ui

import com.dossiermd.data.BreakGlassGrantOut
import com.dossiermd.data.BreakGlassLiveReleaseOut
import com.google.gson.JsonElement
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** The grant dialog's "this ends the released link" rule and copy, read from the ONE
 *  fixture shared with web `breakGlass.test.ts`, iOS `BreakGlassLiveLinkTests.swift` and the
 *  server's `tests/test_break_glass_live_link_fixture.py`: tests/fixtures/break_glass_live_link_v1.json. */
class BreakGlassLiveLinkTest {
    private val fixture: JsonObject = JsonParser.parseString(
        requireNotNull(javaClass.classLoader?.getResource("break_glass_live_link_v1.json")) {
            "break_glass_live_link_v1.json is missing from the test resources"
        }.readText(),
    ).asJsonObject

    private fun JsonObject.str(key: String): String? = get(key)?.takeUnless(JsonElement::isJsonNull)?.asString
    private fun JsonObject.sections(): List<String> = getAsJsonArray("sections").map { it.asString }
    private fun JsonObject.terms() = BreakGlassTerms(sections(), get("include_private").asBoolean)

    @Test fun `fixture version and copy match`() {
        assertEquals(1, fixture["version"].asInt)
        val copy = fixture["copy"].asJsonObject
        assertEquals(copy.str("title"), BREAK_GLASS_END_LINK_TITLE)
        assertEquals(copy.str("confirm"), BREAK_GLASS_END_LINK_CONFIRM)
        assertEquals(copy.str("cancel"), BREAK_GLASS_END_LINK_CANCEL)
        copy.getAsJsonArray("body_examples").map { it.asJsonObject }.forEach { example ->
            assertEquals(example.str("expected"), breakGlassEndLinkBody(example.str("family")))
        }
    }

    @Test fun `every case decides as the server does`() {
        val cases = fixture.getAsJsonArray("cases").map { it.asJsonObject }
        assertTrue(cases.isNotEmpty())
        cases.forEach { case ->
            val live = case["live"].takeUnless(JsonElement::isJsonNull)?.asJsonObject?.let {
                BreakGlassLiveReleaseOut(it.sections(), it["include_private"].asBoolean)
            }
            assertEquals(
                case.str("name"),
                case["ends"].asBoolean,
                editEndsReleasedLink(live, case["current"].asJsonObject.terms(), case["next"].asJsonObject.terms()),
            )
        }
    }

    // Review finding: the dialog decides from a read taken when it opened, not the panel's list.
    private fun grant(connection: String, member: String, live: BreakGlassLiveReleaseOut?) = BreakGlassGrantOut(
        id = "g-$member", member_id = member, connection_id = connection, sections = emptyList(),
        delay_hours = 24, include_private = true, link_expires_days = 7, active = true, live_release = live,
    )

    @Test fun `the grant decision waits for the dialog's own read`() {
        val next = BreakGlassTerms(emptyList(), includePrivate = false)
        assertNull(grantEndsReleasedLink(null, "conn-1", "mem_self", next))
        assertEquals(false, grantEndsReleasedLink(emptyList(), "conn-1", "mem_self", next))
        // A link released since the panel loaded: only the fresh read knows it.
        val released = grant("conn-1", "mem_self", BreakGlassLiveReleaseOut(listOf("conditions"), true))
        assertEquals(true, grantEndsReleasedLink(listOf(released), "conn-1", "mem_self", next))
        // Another connection's or another person's grant is not this save's.
        assertEquals(false, grantEndsReleasedLink(listOf(released), "conn-2", "mem_self", next))
        assertEquals(false, grantEndsReleasedLink(listOf(released), "conn-1", "mem_other", next))
    }
}
