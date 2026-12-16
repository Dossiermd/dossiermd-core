package com.dossiermd.ui

import android.net.Uri
import androidx.activity.compose.LocalActivityResultRegistryOwner
import androidx.activity.result.ActivityResultRegistry
import androidx.activity.result.ActivityResultRegistryOwner
import androidx.activity.result.contract.ActivityResultContract
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.core.app.ActivityOptionsCompat
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.offline.OfflinePolicy
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withTimeoutOrNull
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The document viewers read a document's bytes OUTSIDE the
 * screen loader, and nothing bounded them.
 *
 * `documentContent` is a streamed body, and each viewer read it with
 * `withContext(Dispatchers.IO) { ... .use { it.bytes() } }`. On a link that is still delivering —
 * a few bytes at a time — OkHttp's per-read timer never fires, so the DICOM viewers, the CDA
 * viewer and the PDF preview sat on a spinner for as long as the trickle lasted, and the "Couldn't
 * load" + Retry each of them already draws was unreachable.
 *
 * Every one of these reads is a byte transfer bounded only by the upload cap — a series slice
 * included, since a CR/DX slice is one whole radiograph — so each gets the long-request cap, the
 * budget web's `downloadDocument` has had all along. The screen-read cap would turn "slow" into
 * "never": a transfer that needs longer than it at the link's real speed restarts from zero on
 * every Retry and fails again the same way.
 *
 * The "not yet" checks wait in REAL time and watch the server ([assertStillReading]): a deadline
 * fires on the virtual clock, but the failure only reaches the screen after the IO thread lets go
 * at its next real chunk, so a check made at once passed even with the deadline cut to 20 s.
 */
/** Real time for a read that gave up to let go of its body and reach the screen: a chunk every
 *  100 ms, OkHttp's 100 ms discard on close, then the dispatch back to the composition. */
private const val SETTLE_MS = 1_500L

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DocumentSliceDeadlineTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var server: TricklingServer
    private val base = "families/$FAMILY_ID/documents"

    @Before fun setup() { OfflineState.markOnline(); server = TricklingServer() }
    @After fun close() { OfflineState.markOnline(); server.stop() }

    private fun dicomDoc(id: String) = DocumentOut(
        id, "mem-1", filename = "$id.dcm", content_type = "application/dicom", document_type = "imaging", scan_status = "clean",
    )

    private fun present(text: String) = compose.countOf(text) > 0

    /** Wait REAL time for [text]: the trickle stops on an IO thread, not on the virtual clock. */
    private fun awaitShown(text: String) = compose.waitUntil(10_000) { present(text) }

    /**
     * [path]'s read is still in flight — the client has ended no more of its calls than
     * [endedBefore] — and [notShown] has not appeared, over [SETTLE_MS] of REAL time. A read that
     * gave up shows on one side first — its call ending, or its failure reaching the screen — and
     * which one leads depends on where the read was when it was cancelled (a slice cut to the
     * screen-read cap reached the screen with its call not yet reported). Either fails the check.
     */
    private fun assertStillReading(path: String, notShown: String, why: String, endedBefore: Int = 0) {
        val settled = runCatching {
            compose.waitUntil(SETTLE_MS) { present(notShown) || server.finished(path) > endedBefore }
        }.isSuccess
        assertFalse(
            "$why (shown: ${present(notShown)}, calls ended: ${server.finished(path) - endedBefore})",
            settled,
        )
    }

    private fun advancePastTheLongDeadlineFrom(elapsedMs: Long) =
        compose.advanceVirtualTime(OfflinePolicy.LONG_REQUEST_DEADLINE_MS - elapsedMs + 10_000)

    @Test fun aTricklingSliceFailsAtTheLongDeadlineAndOffersRetry() {
        val repo = server.repository()
        compose.renderScreen {
            DicomSeriesViewer(repo, FAMILY_ID, "Chest series", listOf(dicomDoc("slice-1")), {}, {})
        }
        compose.awaitRequest(server, "$base/slice-1/content")

        // A slice can be a whole radiograph; one bar must be allowed to finish it.
        compose.advanceVirtualTime(OfflinePolicy.READ_DEADLINE_MS * 3)
        assertStillReading(
            "$base/slice-1/content", "Couldn't load this slice.",
            "a slice still arriving must outlast the screen-read cap",
        )

        advancePastTheLongDeadlineFrom(OfflinePolicy.READ_DEADLINE_MS * 3)
        awaitShown("Couldn't load this slice.")

        // The Retry it offers is real: once the network answers, the same slice decodes.
        server.answer("$base/slice-1/content", dicom())
        compose.onNodeWithText("Retry").performClick()
        compose.waitUntil(10_000) {
            compose.onAllNodesWithContentDescription("slice-1.dcm").fetchSemanticsNodes().isNotEmpty()
        }
        assertEquals(2, server.requested("$base/slice-1/content"))
    }

    @Test fun aTricklingSingleDicomFailsAtTheLongDeadlineNotTheReadDeadline() {
        val repo = server.repository()
        compose.renderScreen { DicomViewer(repo, FAMILY_ID, dicomDoc("study"), {}, {}) }
        compose.awaitRequest(server, "$base/study/content")

        // A whole DICOM file can be tens of megabytes; one bar must still be allowed to finish it.
        compose.advanceVirtualTime(OfflinePolicy.READ_DEADLINE_MS * 3)
        assertStillReading(
            "$base/study/content", "Couldn't load this slice.",
            "a whole document must outlast the screen-read cap",
        )

        advancePastTheLongDeadlineFrom(OfflinePolicy.READ_DEADLINE_MS * 3)
        awaitShown("Couldn't load this slice.")
        compose.onNodeWithText("Retry").assertExists()
    }

    @Test fun aTricklingCdaFailsAtTheLongDeadlineAndOffersRetry() {
        val repo = server.repository()
        val doc = DocumentOut("cda-1", "mem-1", filename = "summary.cdax", content_type = "application/x-cdax", document_type = "other", scan_status = "clean")
        var unsupported = 0
        compose.renderScreen { CdaViewer(repo, FAMILY_ID, doc, {}, { unsupported++ }) }
        compose.awaitRequest(server, "$base/cda-1/content")

        compose.advanceVirtualTime(OfflinePolicy.READ_DEADLINE_MS * 3)
        assertStillReading(
            "$base/cda-1/content", "Couldn't load this document.",
            "a whole document must outlast the screen-read cap",
        )

        advancePastTheLongDeadlineFrom(OfflinePolicy.READ_DEADLINE_MS * 3)
        awaitShown("Couldn't load this document.")
        compose.onNodeWithText("Retry").assertExists()
        assertEquals("a network failure is not an unsupported file", 0, unsupported)
    }

    @Test fun aTricklingPdfPreviewFailsAtTheLongDeadlineAndOffersRetry() {
        val repo = server.repository()
        val doc = DocumentOut(
            "pdf-1", "mem-1", filename = "Discharge summary.pdf",
            content_type = "application/pdf", document_type = "discharge_summary", scan_status = "clean",
        )
        compose.renderScreen { ScreenColumn(doc.filename) { DocumentPreview(repo, "account-1", FAMILY_ID, doc) } }
        compose.onNodeWithText("Load PDF preview").performScrollTo().performClick()
        compose.awaitRequest(server, "$base/pdf-1/content")

        compose.advanceVirtualTime(OfflinePolicy.READ_DEADLINE_MS * 3)
        assertStillReading(
            "$base/pdf-1/content", "Preview unavailable",
            "a whole document must outlast the screen-read cap",
        )

        advancePastTheLongDeadlineFrom(OfflinePolicy.READ_DEADLINE_MS * 3)
        awaitShown("Preview unavailable")
        compose.onNodeWithText("Retry preview").assertExists()
    }

    // --- the two helpers the viewers now share ----------------------------------------------

    @Test fun aWholeDocumentReadSettlesAsATransportFailureAtTheLongDeadline() = runTest {
        val settled = boundedDocumentRead { awaitCancellation() }
        val error = settled.exceptionOrNull()
        assertTrue("got $settled", error is java.io.InterruptedIOException)
        assertTrue("the deadline must read as could-not-reach downstream", OfflinePolicy.isTransportFailure(error))
        assertEquals(OfflinePolicy.LONG_REQUEST_DEADLINE_MS, currentTime)
    }

    @Test fun leavingTheScreenCancelsAWholeDocumentReadInsteadOfReportingIt() = runTest {
        var settled: Result<Unit>? = null
        val reader = launch { settled = boundedDocumentRead { awaitCancellation() } }
        advanceTimeBy(1_000)
        reader.cancel()
        reader.join()
        assertTrue(reader.isCancelled)
        assertEquals("a closed viewer is not a failed read", null, settled)
    }

    @Test fun aCancelledReadStopsATricklingBodyAtTheNextChunk() = runBlocking {
        // Real time: the trickle is real bytes on a real socket. `.use { it.bytes() }` could not
        // be stopped here at all — the blocking read never looks at its coroutine. Finite (~25 s)
        // for the same reason as the Open tests: on that code the default 1 MiB body would hold
        // this test, with no watchdog, for almost two hours instead of failing it.
        val finite = TricklingServer(bodyBytes = 4_096)
        try {
            val started = System.nanoTime()
            val bytes = withTimeoutOrNull(500) { documentBytes(finite.repository(), FAMILY_ID, com.dossiermd.data.DocumentOut(id = "big", member_id = "mem-1", filename = "big.pdf", content_type = "application/pdf", document_type = "other", scan_status = "clean")) }
            val elapsedMs = (System.nanoTime() - started) / 1_000_000
            assertEquals(null, bytes)
            assertTrue("the read must stop within a chunk of the deadline, took $elapsedMs ms", elapsedMs < 5_000)
        } finally { finite.stop() }
    }

    // --- Open (the system viewer) streams the same bytes to a file -------------------------

    private val pdf = DocumentOut(
        "open-1", "mem-1", filename = "letter.pdf", content_type = "application/pdf", document_type = "letter", scan_status = "clean",
    )

    @Test fun anOpenThatIsLeftStopsCopyingATricklingDocument() = runBlocking {
        // Finite (~25 s) so unfixed code ends instead of hanging the JVM: `input.copyTo` blocks
        // until the last byte and never looks at its coroutine, so "Opening…" outlived the screen.
        val finite = TricklingServer(bodyBytes = 4_096)
        try {
            val started = System.nanoTime()
            val opened = withTimeoutOrNull(500) {
                openDocument(org.robolectric.RuntimeEnvironment.getApplication(), finite.repository(), FAMILY_ID, pdf)
            }
            val elapsedMs = (System.nanoTime() - started) / 1_000_000
            assertEquals(null, opened)
            assertTrue("the copy must stop within a chunk of cancellation, took $elapsedMs ms", elapsedMs < 5_000)
        } finally { finite.stop() }
    }

    /** Pins the BUDGET only: `runTest` jumps its virtual clock to the deadline as soon as the
     *  coroutine suspends on the real IO, so this never watches a trickle. Stopping a trickling
     *  copy is [anOpenThatIsLeftStopsCopyingATricklingDocument]'s job. */
    @Test fun anOpenIsBoundedByTheLongDeadline() = runTest {
        val finite = TricklingServer(bodyBytes = 4_096)
        try {
            val error = runCatching {
                openDocument(org.robolectric.RuntimeEnvironment.getApplication(), finite.repository(), FAMILY_ID, pdf)
            }.exceptionOrNull()
            assertTrue("got $error", error is java.io.InterruptedIOException)
            assertEquals(OfflinePolicy.LONG_REQUEST_DEADLINE_MS, currentTime)
        } finally { finite.stop() }
    }

    // --- Download (save to a file the user picked) --------------------------------------

    /** Hands every picker launch the one destination a user would have chosen. */
    private fun pickerReturning(destination: Uri) = object : ActivityResultRegistryOwner {
        override val activityResultRegistry = object : ActivityResultRegistry() {
            override fun <I, O> onLaunch(
                requestCode: Int,
                contract: ActivityResultContract<I, O>,
                input: I,
                options: ActivityOptionsCompat?,
            ) {
                dispatchResult(requestCode, destination)
            }
        }
    }

    /** "Download" streams the same whole document into the picked file, and held "Downloading…"
     *  — and the button — for as long as a trickle lasted: every other whole-document read had the
     *  long-request cap, this one had none. */
    @Test fun aTricklingDownloadFailsAtTheLongDeadline() {
        val content = "$base/pdf-1/content"
        val json = """{"id":"pdf-1","member_id":"mem-1","filename":"Discharge summary.pdf","content_type":"application/pdf","scan_status":"clean",""" +
            """"document_type":"discharge_summary","size_bytes":4096,"linked_record_ids":[],"tags":[],"exclude_from_processing":false}"""
        server.answer("$base/pdf-1", json.toByteArray())
        server.answer("families/$FAMILY_ID/records", "[]".toByteArray())
        server.answer("families/$FAMILY_ID/members", "[]".toByteArray())
        val output = java.io.File.createTempFile("document-download-trickle-", ".pdf")
        try {
            val picker = pickerReturning(Uri.fromFile(output))
            val repo = server.repository()
            compose.renderScreen {
                CompositionLocalProvider(LocalActivityResultRegistryOwner provides picker) {
                    DocumentDetailScreen(repo, testSession(), "pdf-1", onBack = null)
                }
            }
            awaitShown("Download")
            compose.onNodeWithText("Download", substring = false).performClick()
            compose.awaitRequest(server, content)

            compose.advanceVirtualTime(OfflinePolicy.READ_DEADLINE_MS * 3)
            assertStillReading(
                content, EXPLANATION_UNREACHABLE,
                "a whole document must outlast the screen-read cap",
            )
            compose.onNodeWithText("Downloading…").assertExists()

            advancePastTheLongDeadlineFrom(OfflinePolicy.READ_DEADLINE_MS * 3)
            // A deadline is unreachable (OfflinePolicy), so it reads as the offline sentence.
            awaitShown(EXPLANATION_UNREACHABLE)
            compose.onNodeWithText("Download", substring = false).assertIsEnabled()
            assertFalse("a download that never finished is not a success", present("Downloaded Discharge summary.pdf"))
        } finally { output.delete() }
    }

    // --- Opens that run through a FormWriteState -----------------------------------------
    //
    // Two Documents sites hand an Open to a FormWriteState: "Download slice" on a series slice the
    // viewer can't decode, and the fallback when a single DICOM or a CDA can't be shown in-app.
    // A form state caps its work at the FORM deadline (20 s) and, when that expires, says "we
    // can't tell whether this went through" — about a read. And a file big enough to need the
    // fallback could never open on a slow link, however often the user retried.

    /** Bytes the DICOM decoder cannot rasterise — what a compressed transfer syntax looks like to it. */
    // A Part 10 file (preamble + DICM, so the file-safety classifier lets the viewer read it) whose
    // data set holds no raster the decoder can draw.
    private val undecodable = ByteArray(128) + "DICMnot a raster DICOM".toByteArray()

    @Test fun aSeriesSliceDownloadIsATransferNotAFormWrite() {
        val slice = "$base/slice-1/content"
        server.answer("families/$FAMILY_ID/members", "[]".toByteArray())
        server.answer(
            "families/$FAMILY_ID/collections/col-1",
            """{"id":"col-1","member_id":"mem-1","name":"Chest CT","document_type":"imaging","documents":[${
                listOf("slice-1", "slice-2").joinToString(",") { id ->
                    """{"id":"$id","member_id":"mem-1","filename":"$id.dcm","content_type":"application/dicom",""" +
                        """"document_type":"imaging","scan_status":"clean","linked_record_ids":[],"tags":[]}"""
                }
            }]}""".toByteArray(),
        )
        // The viewer's own read gets an undecodable slice; the download after it trickles.
        server.answer(slice, undecodable, times = 1)
        val repo = server.repository()
        compose.renderScreen { CollectionDetailScreen(repo, testSession(), "col-1", {}) }
        compose.waitUntil(10_000) { present("View image series (2 slices)") }
        compose.onNodeWithText("View image series (2 slices)").performClick()
        awaitShown("Download slice")
        compose.onNodeWithText("Download slice", substring = true).performClick()
        compose.waitUntil(10_000) { server.requested(slice) >= 2 }
        val endedBefore = server.finished(slice)

        compose.advanceVirtualTime(OfflinePolicy.FORM_WRITE_DEADLINE_MS + 10_000)
        assertStillReading(slice, UNCONFIRMED_WRITE_MESSAGE, "a download still arriving must outlast the form deadline", endedBefore)

        advancePastTheLongDeadlineFrom(OfflinePolicy.FORM_WRITE_DEADLINE_MS + 10_000)
        awaitShown(TRANSFER_TIMEOUT_MESSAGE)
        assertFalse("nothing was written, so there is nothing to check", present(UNCONFIRMED_WRITE_MESSAGE))
    }

    @Test fun anUnsupportedDicomFallbackOpenIsATransferNotAFormWrite() {
        val study = "$base/study/content"
        server.answer(study, undecodable, times = 1)
        val repo = server.repository()
        compose.renderScreen { DocumentRow(repo, FAMILY_ID, dicomDoc("study")) }
        compose.onNodeWithText("study.dcm").performClick()
        // The viewer's read finds nothing it can draw and offers the file as a download; that
        // explicit Download is the second read of the same file (it no longer opens by itself).
        awaitShown("Download slice")
        compose.onNodeWithText("Download slice", substring = true).performClick()
        compose.waitUntil(10_000) { server.requested(study) >= 2 }
        val endedBefore = server.finished(study)

        compose.advanceVirtualTime(OfflinePolicy.FORM_WRITE_DEADLINE_MS + 10_000)
        assertStillReading(study, UNCONFIRMED_WRITE_MESSAGE, "an Open still arriving must outlast the form deadline", endedBefore)

        advancePastTheLongDeadlineFrom(OfflinePolicy.FORM_WRITE_DEADLINE_MS + 10_000)
        awaitShown(TRANSFER_TIMEOUT_MESSAGE)
        assertFalse("nothing was written, so there is nothing to check", present(UNCONFIRMED_WRITE_MESSAGE))
    }

    /** The third FormWriteState Open: "View original document" on the extraction review
     *  (`ParseDocumentScreen`), which runs the same whole-document [openDocument]. */
    @Test fun aViewOriginalFromTheExtractionReviewIsATransferNotAFormWrite() {
        val document = "families/$FAMILY_ID/documents/orig-1"
        val original = "$document/content"
        val json = """{"id":"orig-1","member_id":"mem-1","filename":"Clinic letter.pdf","content_type":"application/pdf","scan_status":"clean",""" +
            """"document_type":"letter","size_bytes":4096,"linked_record_ids":[],"tags":[],"exclude_from_processing":false}"""
        server.answer("families/$FAMILY_ID/documents", "[$json]".toByteArray())
        server.answer(document, json.toByteArray())
        server.answer("$document/extract", """{"member_id":"mem-1","text_preview":"","candidates":[]}""".toByteArray())
        server.answer("families/$FAMILY_ID/lab-catalog", """{"analytes":[],"panels":[]}""".toByteArray())
        // The extraction review also reads the person's saved panels; unanswered, that read trickles.
        server.answer("families/$FAMILY_ID/lab-panels", "[]".toByteArray())
        val repo = server.repository()
        compose.renderScreen { ParseDocumentScreen(repo, testSession(), initialDocumentId = "orig-1") }
        // "View original document" now lives in the header's overflow menu.
        compose.waitUntil(10_000) {
            compose.onAllNodesWithContentDescription("Document actions").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithContentDescription("Document actions").performClick()
        compose.onNodeWithText("View original document").performClick()
        // The Open starts once the review's own reads have settled on the main looper, which a bare
        // poll of the server does not pump: idle the composition between looks.
        compose.waitUntil(10_000) { compose.waitForIdle(); server.requested(original) >= 1 }

        compose.advanceVirtualTime(OfflinePolicy.FORM_WRITE_DEADLINE_MS + 10_000)
        assertStillReading(original, UNCONFIRMED_WRITE_MESSAGE, "an Open still arriving must outlast the form deadline")

        advancePastTheLongDeadlineFrom(OfflinePolicy.FORM_WRITE_DEADLINE_MS + 10_000)
        awaitShown("Preview unavailable. Try again, or try opening the original document below.")
        assertFalse("nothing was written, so there is nothing to check", present(UNCONFIRMED_WRITE_MESSAGE))
    }

    /** The smallest decodable DICOM (2x2, 8-bit), as `ImagingRedesignTest` builds it. */
    private fun dicom(rows: Int = 2, columns: Int = 2): ByteArray {
        val pixelCount = rows * columns
        return testDicomPart10(rows, columns, ByteArray(pixelCount) { (it * 255 / (pixelCount - 1).coerceAtLeast(1)).toByte() })
    }
}
