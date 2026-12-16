package com.dossiermd.ui

import com.dossiermd.data.QuickLogOutcome
import com.dossiermd.data.offline.OfflineQueue
import org.junit.Assert.*
import org.junit.Test

// TWIN: iOS PendingProjectionTests receipt-order tests.
class CaptureReceiptTest {
    private fun capture(key: String, id: String? = null, status: Int? = null) = OfflineQueue.PendingWrite(
        key, "dose", "family", "doses", "{}", 0, confirmedId = id, failureStatus = status)

    @Test fun anAcknowledgementBeforeTheCallbackCannotReinstallPendingCopy() {
        assertEquals("Saved", CaptureReceipt("new", QuickLogOutcome.CAPTURED).text(listOf(capture("new", "server"))))
    }
    @Test fun anOlderAcknowledgementCannotLabelANewerCaptureSaved() {
        assertEquals(CAPTURE_RECEIPT, CaptureReceipt("new", QuickLogOutcome.CAPTURED).text(listOf(capture("old", "server"), capture("new"))))
    }
    @Test fun refusalCannotKeepShowingSavedCopy() {
        assertNull(CaptureReceipt("new", QuickLogOutcome.CAPTURED).text(listOf(capture("new", status = 422))))
    }
    @Test fun discardingARefusedCaptureCannotRestorePendingCopy() {
        assertNull(CaptureReceipt("discarded", QuickLogOutcome.CAPTURED).text(emptyList()))
        assertNull(CaptureReceipt("discarded", QuickLogOutcome.SAVED_OFFLINE).text(emptyList()))
        assertEquals("Saved", CaptureReceipt("direct", QuickLogOutcome.SYNCED).text(emptyList()))
    }
}
