package com.dossiermd

import com.dossiermd.ui.ErasureCopy
import com.dossiermd.ui.erasureDone
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ErasureStatusTest {
    @Test fun copyMatchesTheWebTwin() {
        assertEquals("Deleting…", ErasureCopy.DELETING)
        assertEquals("Deleted", ErasureCopy.DELETED)
        assertEquals(
            "Your account is closed. Deletion finishes within minutes.",
            ErasureCopy.CLOSED,
        )
        assertEquals("Copies you downloaded, and emails already sent, aren't affected.", ErasureCopy.NOT_REACHED)
    }

    @Test fun onlyCompletedErasureIsDone() {
        assertTrue(erasureDone("completed"))
        assertFalse(erasureDone("accepted"))
        assertFalse(erasureDone("stuck"))
    }
}
