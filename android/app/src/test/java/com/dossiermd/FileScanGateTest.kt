package com.dossiermd

import com.dossiermd.data.DocumentOut
import com.dossiermd.data.NotificationOut
import com.dossiermd.data.PendingUploads
import com.dossiermd.notify.notificationDeliveryText
import com.dossiermd.ui.FILE_BLOCKED_NOTIFICATION
import com.dossiermd.ui.FILE_BLOCKED_TITLE
import com.dossiermd.ui.SCAN_BLOCKED_ERROR
import com.dossiermd.ui.SCAN_BLOCKED_HINT
import com.dossiermd.ui.SCAN_PENDING_ERROR
import com.dossiermd.ui.SCAN_PENDING_HINT
import com.dossiermd.ui.EXPLANATION_UNREACHABLE
import com.dossiermd.ui.ScanGate
import com.dossiermd.ui.readFailureMessage
import com.dossiermd.ui.bumpsPhotoVersion
import com.dossiermd.ui.collectionScanStatus
import com.dossiermd.ui.estimateErrorMessage
import com.dossiermd.ui.evictScanned
import com.dossiermd.ui.friendlyWriteError
import com.dossiermd.ui.keepsLocalCopy
import com.dossiermd.ui.notificationDestinationFor
import com.dossiermd.ui.scanFailureMessage
import com.dossiermd.ui.scanGate
import com.dossiermd.ui.scanGateFor
import com.dossiermd.ui.scanGateHint
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

/** Pure decisions behind the Android malware-scan UI. Mirrors the web behaviours. */
class FileScanGateTest {
    @Before @After fun clear() = PendingUploads.clear()

    private fun doc(id: String = "d1", name: String = "scan.pdf", status: String? = "pending") =
        DocumentOut(id, "m1", filename = name, content_type = "application/pdf", document_type = "letter", scan_status = status)

    private fun http(code: Int, detail: String) = HttpException(
        Response.error<Any>(code, """{"detail":"$detail"}""".toResponseBody("application/json".toMediaType())),
    )

    @Test fun gate_servable_pending_local_and_removed() {
        assertEquals(ScanGate.OPEN, scanGate("clean", false))
        assertEquals(ScanGate.OPEN, scanGate("not_scanned", false))
        assertEquals(ScanGate.REMOVED, scanGate(null, false)) // an older server serves everything
        assertEquals(ScanGate.CHECKING, scanGate("pending", false))
        assertEquals(ScanGate.LOCAL, scanGate("pending", true))
        assertEquals(ScanGate.REMOVED, scanGate("blocked", false))
        assertEquals(ScanGate.REMOVED, scanGate("blocked", true)) // a local copy never un-blocks
        assertEquals(ScanGate.REMOVED, scanGate("some_future_state", false))
    }

    @Test fun gate_hint_states_the_reason() {
        assertEquals(SCAN_PENDING_HINT, scanGateHint(ScanGate.CHECKING))
        assertEquals(SCAN_BLOCKED_HINT, scanGateHint(ScanGate.REMOVED))
        assertNull(scanGateHint(ScanGate.OPEN))
        assertNull(scanGateHint(ScanGate.LOCAL))
    }

    @Test fun gate_for_a_document_reads_the_local_cache_only_while_pending() {
        assertEquals(ScanGate.CHECKING, scanGateFor(doc()))
        PendingUploads.put("d1", byteArrayOf(1), "application/pdf")
        assertEquals(ScanGate.LOCAL, scanGateFor(doc()))
        // The same id once the server reports clean: servable, the cache is irrelevant.
        assertEquals(ScanGate.OPEN, scanGateFor(doc(status = "clean")))
        assertEquals(ScanGate.REMOVED, scanGateFor(doc(status = "blocked")))
    }

    @Test fun local_copy_only_for_a_single_unprotected_non_zip_with_the_same_name() {
        val one = listOf(doc(name = "scan.pdf"))
        assertTrue(keepsLocalCopy("scan.pdf", one, passwordSent = false))
        assertFalse("password: stored bytes are the decrypted ones", keepsLocalCopy("scan.pdf", one, passwordSent = true))
        assertFalse("zip expands to several files", keepsLocalCopy("bundle.zip", listOf(doc(name = "bundle.zip")), false))
        assertFalse("BUNDLE.ZIP", keepsLocalCopy("BUNDLE.ZIP", listOf(doc(name = "BUNDLE.ZIP")), false))
        assertFalse("server renamed it", keepsLocalCopy("IMG_1.jpg", one, false))
        assertFalse("two stored files", keepsLocalCopy("scan.pdf", one + doc("d2", "scan.pdf"), false))
        assertFalse("nothing stored", keepsLocalCopy("scan.pdf", emptyList(), false))
        assertFalse("already settled: nothing to bridge", keepsLocalCopy("scan.pdf", listOf(doc(status = "clean")), false))
        // A zip content type under another name: the same vector as web and iOS.
        assertFalse("zip type", keepsLocalCopy("bundle", listOf(doc(name = "bundle")), false, contentType = "application/zip"))
        assertTrue("pdf type", keepsLocalCopy("scan.pdf", one, false, contentType = "application/pdf"))
    }

    @Test fun replacing_a_photo_bumps_the_refetch_key_unless_the_answer_is_pending() {
        // Pending: a bump would re-compose on the OLD clean status, evict the local copy and 409 on /photo.
        assertFalse(bumpsPhotoVersion("pending"))
        assertTrue(bumpsPhotoVersion("clean"))
        assertTrue(bumpsPhotoVersion("not_scanned"))
        assertTrue(bumpsPhotoVersion(null)) // an older server sends none
        // A second replacement while the first is still pending: safe (and needed) to re-key.
        assertTrue(bumpsPhotoVersion("pending", "pending"))
        assertFalse(bumpsPhotoVersion("pending", "clean"))
    }

    @Test fun a_collection_is_checking_while_any_slice_is_pending() {
        assertEquals("pending", collectionScanStatus(listOf(doc("a", status = "clean"), doc("b", status = "pending"))))
        assertEquals("clean", collectionScanStatus(listOf(doc("a", status = "clean"), doc("b", status = null))))
        assertNull(collectionScanStatus(emptyList()))
        // Missing originals (same vectors as web fileScan.test.ts / iOS FileScanGateTests.swift).
        val missingClean = doc("m", status = "clean").copy(fileAvailableWire = false)
        val missingPending = doc("p", status = "pending").copy(fileAvailableWire = false)
        assertEquals("blocked", collectionScanStatus(listOf(missingClean)))
        assertEquals("blocked", collectionScanStatus(listOf(missingPending)))
        assertEquals("clean", collectionScanStatus(listOf(missingPending, doc("c", status = "clean"))))
        assertEquals("pending", collectionScanStatus(listOf(missingClean, doc("q", status = "pending"))))
    }

    // TWIN: iOS FileScanGateTests.testAMissingOriginalIsRemovedWithItsOwnHintAndNeutralTone.
    @Test fun a_missing_original_is_removed_with_its_own_hint_and_neutral_tone() {
        val missing = doc("m", status = "clean").copy(fileAvailableWire = false)
        assertEquals(ScanGate.REMOVED, scanGateFor(missing))
        assertEquals(ScanGate.REMOVED, scanGateFor(doc("p", status = "pending").copy(fileAvailableWire = false)))
        assertEquals(com.dossiermd.ui.FILE_UNAVAILABLE_ERROR, scanGateHint(ScanGate.REMOVED, fileAvailable = false))
        assertEquals(com.dossiermd.ui.SCAN_BLOCKED_HINT, scanGateHint(ScanGate.REMOVED))
        assertEquals(com.dossiermd.ui.theme.Tone.MUTED, com.dossiermd.ui.scanTagTone(com.dossiermd.ui.FILE_UNAVAILABLE_LABEL))
        assertEquals(com.dossiermd.ui.theme.Tone.CLAY, com.dossiermd.ui.scanTagTone(com.dossiermd.ui.SCAN_BLOCKED_LABEL))
        assertEquals(com.dossiermd.ui.theme.Tone.OCHRE, com.dossiermd.ui.scanTagTone(com.dossiermd.ui.SCAN_PENDING_LABEL))
    }

    @Test fun settled_rows_evict_their_local_copy_and_pending_rows_keep_it() {
        PendingUploads.put("a", byteArrayOf(1), "application/pdf")
        PendingUploads.put("b", byteArrayOf(2), "application/pdf")
        evictScanned(listOf(doc("a", status = "clean"), doc("b", status = "pending")))
        assertNull(PendingUploads.get("a"))
        assertNotNull(PendingUploads.get("b"))
        evictScanned(listOf(doc("b", status = "blocked")))
        assertNull(PendingUploads.get("b"))
    }

    @Test fun friendlyWriteError_maps_only_the_exact_scan_codes() {
        assertEquals(SCAN_PENDING_ERROR, friendlyWriteError(http(409, "file_scan_pending"), "x"))
        assertEquals(SCAN_BLOCKED_ERROR, friendlyWriteError(http(410, "file_blocked"), "x"))
        // Another 409 / 410 detail is not remapped, and the right code on the wrong status is not either.
        assertEquals("some other conflict", friendlyWriteError(http(409, "some other conflict"), "x"))
        assertEquals("file_scan_pending", friendlyWriteError(http(410, "file_scan_pending"), "x"))
        assertEquals("file_blocked", friendlyWriteError(http(409, "file_blocked"), "x"))
    }

    @Test fun scanFailureMessage_shows_mapped_copy_else_the_callers_fallback() {
        assertEquals(SCAN_PENDING_ERROR, scanFailureMessage(http(409, "file_scan_pending"), "Couldn't download"))
        assertEquals(SCAN_BLOCKED_ERROR, scanFailureMessage(http(410, "file_blocked"), "Couldn't download"))
        assertEquals("Couldn't download", scanFailureMessage(http(409, "other"), "Couldn't download"))
        assertEquals("Couldn't download", scanFailureMessage(http(500, "file_blocked"), "Couldn't download"))
        assertEquals("Couldn't download", scanFailureMessage(RuntimeException("boom"), "Couldn't download"))
    }

    @Test fun readFailureMessage_orders_offline_then_scan_then_fallback() {
        val fb = "Could not read this document."
        // Unreachable wins, even over a would-be scan code on a 5xx.
        assertEquals(EXPLANATION_UNREACHABLE, readFailureMessage(java.io.IOException("DossierMD is offline"), fb))
        assertEquals(EXPLANATION_UNREACHABLE, readFailureMessage(http(503, "file_blocked"), fb))
        assertEquals(SCAN_PENDING_ERROR, readFailureMessage(http(409, "file_scan_pending"), fb))
        assertEquals(SCAN_BLOCKED_ERROR, readFailureMessage(http(410, "file_blocked"), fb))
        assertEquals(fb, readFailureMessage(http(422, "bad"), fb))
        assertEquals(fb, readFailureMessage(RuntimeException("boom"), fb))
    }

    @Test fun meal_photo_estimate_keeps_malware_and_scan_copy() {
        assertEquals(SCAN_PENDING_ERROR, estimateErrorMessage(409, """{"detail":"file_scan_pending"}"""))
        assertEquals(SCAN_BLOCKED_ERROR, estimateErrorMessage(410, """{"detail":"file_blocked"}"""))
        // The scanner being down is a 503: it must not read as "photo estimation isn't available".
        assertEquals(
            "Couldn't scan the file for malware — please try again shortly.",
            estimateErrorMessage(503, """{"detail":"malware_scanner_unavailable"}"""),
        )
        assertEquals(
            "Photo estimation isn't available here. Describe your meal instead.",
            estimateErrorMessage(503, """{"detail":"unavailable"}"""),
        )
    }

    @Test fun a_blocked_notification_opens_its_document_and_a_photo_stays_on_the_list() {
        assertEquals(
            "document/doc-9",
            notificationDestinationFor(NotificationOut(id = "n", kind = "file_blocked", document_id = "doc-9")),
        )
        assertNull(notificationDestinationFor(NotificationOut(id = "n", kind = "file_blocked", document_id = null)))
        assertNull(notificationDestinationFor(NotificationOut(id = "n", kind = "file_blocked", document_id = " ")))
        assertEquals("A file didn't pass the security check and was removed. It was never shared.", FILE_BLOCKED_NOTIFICATION)
    }

    @Test fun a_blocked_notification_is_delivered_as_file_removed_never_as_a_reminder() {
        // The OS delivery copy (lock screen): it used to fall through to "Reminder" / "Alex · date".
        val delivered = notificationDeliveryText(
            NotificationOut(id = "n", kind = "file_blocked", member_name = "Alex", due_on = "2026-10-10"),
        )
        assertEquals(FILE_BLOCKED_TITLE to FILE_BLOCKED_NOTIFICATION, delivered)
    }
}
