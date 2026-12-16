package com.dossiermd.ui.onboarding

import com.dossiermd.data.NewMemberRelationship
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

// TWIN: web/src/components/onboarding/RelativesStep.test.tsx (the request body is the same).
class RelativesStepTest {
    private fun refused(status: Int, detail: String) = HttpException(
        Response.error<Any>(status, "{\"detail\":\"$detail\"}".toResponseBody("application/json".toMediaType())),
    )

    @Test fun theFourCommonChoicesComeFirstAndNoPartnerIsOffered() {
        assertEquals(listOf("Mother", "Father", "Sister", "Brother"), RELATIVE_CHOICES.take(4).map { it.label })
        // Nothing is preselected; "No relationship recorded" is a deliberate choice.
        assertEquals("", DEFAULT_RELATIVE)
        assertEquals(com.dossiermd.ui.NO_RELATIONSHIP, RELATIVE_NO_EDGE.first)
        assertEquals("No relationship recorded", RELATIVE_NO_EDGE.second)
        assertFalse(RELATIVE_CHOICES.any { it.type == "partner" })
        assertEquals(RELATIVE_CHOICES.size, RELATIVE_CHOICES.map { it.label }.toSet().size)
    }

    @Test fun saveNeedsANameAChoiceAndASaneBirthYear() {
        assertFalse(canSaveRelative("", "Mother", "", 2026))
        assertFalse(canSaveRelative("  ", "Mother", "", 2026))
        assertFalse(canSaveRelative("Ann", "", "", 2026))
        assertTrue(canSaveRelative("Ann", "Mother", "", 2026))
        assertTrue(canSaveRelative("Ann", "none", "", 2026))
        assertTrue(canSaveRelative("Ann", "Mother", "1985", 2026))
        assertFalse(canSaveRelative("Ann", "Mother", "1849", 2026))
        assertFalse(canSaveRelative("Ann", "Mother", "2027", 2026))
        assertTrue(canSaveRelative("Ann", "Mother", "2026", 2026))
    }

    @Test fun noRelationshipRecordedSendsNoEdge() {
        val body = relativeBody("self-1", "Ann", "none", "")
        assertNull(body.relationship)
        assertNull(body.sex)
    }

    @Test fun aSisterIsCreatedWithTheLinkInOneRequest() {
        val body = relativeBody("self-1", " Ann ", "Sister", "1985")
        assertEquals("Ann", body.display_name)
        assertEquals("female", body.sex)
        assertEquals(1985, body.birth_year)
        assertEquals(
            NewMemberRelationship("self-1", "sibling", new_is_parent = true, link_shared_parents = true,
                half = false, biological = true),
            body.relationship,
        )
    }

    @Test fun aMotherIsTheParentAndABlankYearIsOmitted() {
        val body = relativeBody("self-1", "Rose", "Mother", "")
        assertNull(body.birth_year)
        assertEquals("female", body.sex)
        assertEquals("parent", body.relationship!!.relation_type)
        assertTrue(body.relationship!!.new_is_parent)
    }

    @Test fun aSonIsTheChildNotTheParent() {
        val body = relativeBody("self-1", "Tom", "Son", "")
        assertEquals("male", body.sex)
        assertFalse(body.relationship!!.new_is_parent)
    }

    @Test fun anUnspecificTermLeavesSexOpen() {
        assertNull(relativeBody("s", "Pat", "Parent", "").sex)
    }

    private fun coded(status: Int, code: String) = HttpException(
        Response.error<Any>(status, "{\"detail\":{\"code\":\"$code\",\"message\":\"server copy\"}}"
            .toResponseBody("application/json".toMediaType())),
    )

    @Test fun thePersonLimitReadsAsOnePlainSentence() {
        val shown = relativesFailureMessage(coded(409, "member_limit_reached"), "fallback", billing = true)
        assertEquals("Your plan has reached its limit for people. You can remove someone or upgrade from Settings.", shown)
        assertFalse(Regex("409|member_limit_reached|operator").containsMatchIn(shown))
    }

    // No upgrade line on a server that sells no plans.
    @Test fun thePersonLimitNamesNoUpgradeWithoutBilling() {
        val shown = relativesFailureMessage(coded(409, "member_limit_reached"), "fallback", billing = false)
        assertEquals("This family has reached its limit for people. You can remove someone, or ask whoever runs this server to raise the limit.", shown)
        assertFalse(shown.contains("upgrade"))
    }

    @Test fun anotherRefusalKeepsItsOwnPlainMessage() {
        assertEquals("That person already exists.", relativesFailureMessage(refused(409, "That person already exists."), "fallback", billing = true))
    }

    // Only the exact 409 member_limit_reached is the limit (twin of web RelativesStep).
    @Test fun onlyTheExactMemberLimitConflictIsTheLimit() {
        assertTrue(isPeopleLimit(coded(409, "member_limit_reached")))
        assertFalse(isPeopleLimit(coded(403, "member_limit_reached")))
        assertFalse(isPeopleLimit(coded(409, "user_limit_reached")))
        assertFalse(isPeopleLimit(refused(403, "member limit reached (3 seats).")))
        assertFalse(isPeopleLimit(IllegalStateException("member limit reached")))
    }

    @Test fun theSavedLineCountsOnlyOnceThereIsMoreThanOne() {
        assertEquals("Added Rose.", relativeSavedLine(listOf("Rose")))
        assertEquals("Added Tom. 2 relatives so far.", relativeSavedLine(listOf("Rose", "Tom")))
    }

    @Test fun recapOpensTheNewPerson() {
        val item = relativeRecap("m-9", " Ann ")
        assertEquals(listOf("relative", "m-9", "Ann", "person/m-9"), listOf(item.kind, item.id, item.label, item.route))
    }

    @Test fun aChangedRelationshipAloneIsInput() {
        assertFalse(relativesDirty("", "", ""))
        assertTrue(relativesDirty("", "", "Sister"))
        assertTrue(relativesDirty("", "", "none"))
        assertTrue(relativesDirty("Ann", "", ""))
    }
}
