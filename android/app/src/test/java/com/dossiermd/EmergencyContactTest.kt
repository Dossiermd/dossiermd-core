package com.dossiermd

import com.dossiermd.data.CareProviderCreate
import com.dossiermd.data.CareProviderOut
import com.google.gson.Gson
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test

/** Twin: iOS EmergencyContactTests.swift. Missing roles and explicit empty have different meanings. */
class EmergencyContactTest {
    private val gson = Gson()
    private fun decode(extra: String = "") = gson.fromJson(
        """{"id":"contact","member_id":"person","name":"Alex"$extra}""",
        CareProviderOut::class.java,
    )

    @Test fun `old and null role lists use the legacy default but empty stays empty`() {
        assertEquals(listOf("care_provider"), decode().providerRoles)
        assertEquals(listOf("care_provider"), decode(",\"roles\":null").providerRoles)
        assertEquals(emptyList<String>(), decode(",\"roles\":[]").providerRoles)
    }

    @Test fun `both roles and relationship survive decoding and patch encoding`() {
        val contact = decode(",\"roles\":[\"care_provider\",\"emergency_contact\"],\"contact_relationship\":\"Sibling\"")
        assertEquals(listOf("care_provider", "emergency_contact"), contact.providerRoles)
        assertEquals("Sibling", contact.contact_relationship)
        val edit = CareProviderCreate(name = contact.name, roles = contact.providerRoles,
            contact_relationship = contact.contact_relationship)
        val body = JsonParser.parseString(gson.toJson(edit)).asJsonObject
        assertEquals(2, body["roles"].asJsonArray.size())
        assertEquals("Sibling", body["contact_relationship"].asString)
    }

    @Test fun `omitted patch fields preserve state and explicit empty clears`() {
        val omitted = JsonParser.parseString(gson.toJson(CareProviderCreate(name = "Alex"))).asJsonObject
        assertFalse(omitted.has("roles"))
        assertFalse(omitted.has("contact_relationship"))
        val cleared = JsonParser.parseString(gson.toJson(CareProviderCreate(
            name = "Alex", roles = emptyList(), contact_relationship = "",
        ))).asJsonObject
        assertEquals(0, cleared["roles"].asJsonArray.size())
        assertEquals("", cleared["contact_relationship"].asString)
    }
}
