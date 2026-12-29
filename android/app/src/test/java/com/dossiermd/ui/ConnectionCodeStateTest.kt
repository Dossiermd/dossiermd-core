package com.dossiermd.ui

import com.dossiermd.data.ConnectionCodeIssued
import org.junit.Assert.*
import org.junit.Test

// TWIN: iOS DossierMDTests/ConnectionCodeTests.swift; web ConnectionsPage.test.tsx.
class ConnectionCodeStateTest {
    private val issued = ConnectionCodeIssued("DC1-0123-4567-89AB-CDEF-GHJK", "2099-11-17T12:00:00Z")

    @Test fun aLateMintCannotPublishAfterOwnerChange() {
        for (boundary in listOf("family", "account", "role", "lock", "dismiss")) {
            val state = ConnectionCodeState()
            val generation = state.begin("1|login-a|family-a|owner")
            state.clear()
            state.begin("2|login-b|family-b|$boundary")
            assertFalse(boundary, state.publish("1|login-a|family-a|owner", generation, issued))
            assertNull(state.issued)
        }
    }
    @Test fun onlyTheLatestOperationCanPublish() {
        val state = ConnectionCodeState()
        val old = state.begin("owner")
        val next = state.begin("owner")
        assertFalse(state.publish("owner", old, issued))
        assertTrue(state.publish("owner", next, issued))
        assertEquals(issued, state.issued)
        state.clear()
        assertNull(state.issued)
    }
    @Test fun anAlreadyExpiredResponseCannotPublish() {
        val state = ConnectionCodeState()
        assertFalse(state.publish("owner", state.begin("owner"), issued.copy(expires_at = "2000-01-01T00:00:00Z")))
    }
    @Test fun displayExpiryDoesNotRetireThePendingReplacement() {
        val state = ConnectionCodeState()
        val first = state.begin("owner")
        assertTrue(state.publish("owner", first, issued))
        val replacement = state.begin("owner")
        state.expire()
        assertNull(state.issued)
        assertTrue(state.isCurrent("owner", replacement))
        assertTrue(state.publish("owner", replacement, issued))
        state.clear()
        assertFalse(state.isCurrent("owner", replacement))
    }
    @Test fun theTimerOfAReplacedCodeLeavesTheNewCode() {
        val state = ConnectionCodeState()
        assertTrue(state.publish("owner", state.begin("owner"), issued))
        val next = issued.copy(code = "DC1-1111-2222-3333-4444-5555")
        assertTrue(state.publish("owner", state.begin("owner"), next))
        state.expire(issued)
        assertEquals(next, state.issued)
        state.expire(next)
        assertNull(state.issued)
    }
    @Test fun expiryAndAccountDatePreferences() {
        val previousZone = DateFormatPrefs.timeZone
        val previousDateStyle = DateFormatPrefs.dateStyle
        val previousTimeStyle = DateFormatPrefs.timeStyle
        try {
            DateFormatPrefs.dateStyle = "dmy"; DateFormatPrefs.timeStyle = "h24"
            DateFormatPrefs.timeZone = "Europe/London"
            assertEquals("25/10/2026 01:30", fmtDateTime("2026-10-25T01:30:00Z"))
            DateFormatPrefs.timeZone = "Asia/Kathmandu"
            assertEquals("25/10/2026 07:15", fmtDateTime("2026-10-25T01:30:00Z"))
        } finally {
            DateFormatPrefs.timeZone = previousZone
            DateFormatPrefs.dateStyle = previousDateStyle
            DateFormatPrefs.timeStyle = previousTimeStyle
        }
    }

    @Test fun aScanRetiredAtDismissalCannotDeliverALateDetection() {
        val scan = ScanGeneration()
        val generation = scan.begin()
        scan.clear()
        assertFalse(scan.isCurrent(generation))
        val next = scan.begin()
        assertFalse(scan.isCurrent(generation))
        assertTrue(scan.isCurrent(next))
    }
}
