package com.dossiermd.ui

import org.junit.Assert.*
import org.junit.Test

class CycleNetworkGateTest {
    @Test fun newDaysCanQueueButExistingDayEditsRequireAConnection() {
        assertTrue(cycleDaySubmitAllowed(existing = false, offline = true))
        assertTrue(cycleDaySubmitAllowed(existing = false, offline = false))
        assertTrue(cycleDaySubmitAllowed(existing = true, offline = false))
        assertFalse(cycleDaySubmitAllowed(existing = true, offline = true))
    }
}
