package com.dossiermd.ui

import com.dossiermd.data.MemberDto
import com.dossiermd.data.TreatmentCycleOut
import org.junit.Assert.*
import org.junit.Test

class ClinicalDiaryPresentationTest {
    @Test fun sharedJournalGrantsReadOnlyToOtherAdult() {
        val m=MemberDto(id="person",display_name="Author",user_id="author",journal_visibility="family")
        assertTrue(canReadJournal(m,"caregiver",true))
        assertFalse(canSetJournalVisibility(m,"caregiver",true))
        assertTrue(canSetJournalVisibility(m,"author",true))
        assertFalse(canSetJournalVisibility(m,"author",false))
    }
    @Test fun privateJournalDoesNotGiveOwnersAnException() {
        val m=MemberDto(id="person",display_name="Author",user_id="author",journal_visibility="private")
        assertFalse(canReadJournal(m,"owner",true))
        assertFalse(canSetJournalVisibility(m,"owner",true))
        assertFalse(canReadJournal(null,"owner",true))
    }
    @Test fun unclaimedCaregiverMayWriteButViewerMayNotRead() {
        val m=MemberDto(id="person",display_name="Child")
        assertTrue(canReadJournal(m,"caregiver",true))
        assertTrue(canSetJournalVisibility(m,"caregiver",true))
        assertFalse(canReadJournal(m,"viewer",false))
    }
    @Test fun completionChangesOnlyStatusAndRetainsPrivacy() {
        val c=TreatmentCycleOut("id","person","2026-01-01",14,8,"active","Private regimen","Private note",true)
        val b=completedTreatmentBody(c)
        assertEquals("completed",b.status)
        assertEquals(c.member_id,b.member_id)
        assertEquals(c.regimen,b.regimen)
        assertEquals(c.notes,b.notes)
        assertEquals(c.started_on,b.started_on)
        assertEquals(c.cycles_planned,b.cycles_planned)
        assertEquals(c.cycle_length_days,b.cycle_length_days)
        assertTrue(b.exclude_from_processing == true)
    }
}
