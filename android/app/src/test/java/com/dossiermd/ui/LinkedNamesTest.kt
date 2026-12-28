package com.dossiermd.ui

import com.dossiermd.data.MemberLinkOut
import org.junit.Assert.assertEquals
import org.junit.Test

/** Twin: web linkedNames.test.ts ↔ iOS LinkedNamesTests.swift. */
class LinkedNamesTest {
    @Test fun anotherFamilysPersonIsNeverBlank() {
        assertEquals("Rose Smith", relativeName("Rose Smith", "Smith family"))
        assertEquals("Relative from Smith family", relativeName(null, "Smith family"))
        assertEquals("Relative from Smith family", relativeName("", "Smith family"))
        assertEquals("Relative from another family", relativeName(null, null))
        assertEquals("Grandma", ownRelativeName("Grandma"))
        assertEquals("Your relative", ownRelativeName(null))
    }

    @Test fun theNotesSayWhatAnOfferShowsAndWhyOneCantBeConfirmed() {
        assertEquals(
            "Smith family will see this person's name and birth year, and choose who it is in their family.",
            offerNote("Smith family"),
        )
        assertEquals(
            "We can't show who this is, so you can't confirm it. Dismiss it and ask Smith family to send it again.",
            unreadableOfferNote("Smith family"),
        )
    }

    @Test fun eachFamilySeesItsOwnPersonFirst() {
        val link = MemberLinkOut(
            "l1", "c1", "confirmed", a_family_id = "f2", a_member_id = "x1", a_member_name = null,
            b_family_id = "f1", b_member_id = "m1", b_member_name = "Maya",
        )
        assertEquals("Maya" to "Relative from Smith family", link.names("f1", "Smith family"))
        assertEquals("Your relative" to "Maya", link.names("f2", "Jones family"))
        val offer = link.copy(a_member_name = "Sam", a_member_birth_year = 1980)
        assertEquals("Sam (born 1980)", offer.offeredPerson("Smith family"))
    }
}
