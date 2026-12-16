package com.dossiermd.ui

import com.dossiermd.data.offline.OfflinePolicy
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

// TWIN vectors: web documentPreparation.test.ts ↔ iOS DocumentPreparationTests.swift.
@OptIn(ExperimentalCoroutinesApi::class)
class DocumentPreparationTest {
    private fun refusal(status: Int, body: String) = HttpException(
        Response.error<Any>(status, body.toResponseBody("application/json".toMediaType())),
    )

    @Test
    fun matches_the_exact_status_and_code_only() {
        assertTrue(documentPreparationRequired(409, "extraction_not_ready"))
        assertFalse(documentPreparationRequired(409, "file_scan_pending"))
        assertFalse(documentPreparationRequired(409, "private_source"))
        assertFalse(documentPreparationRequired(503, "extraction_not_ready"))
        assertFalse(documentPreparationRequired(409, null))
    }

    @Test
    fun pins_the_copy_byte_for_byte() {
        assertEquals("Text is not ready. Prepare this document to extract readings.", EXTRACTION_NOT_READY)
        assertEquals("Prepare this document", PREPARE_DOCUMENT)
        assertEquals("Preparing this document. You can come back when it is ready.", DOCUMENT_PREPARING)
        assertEquals("Could not prepare this document. Try again.", PREPARE_FAILED)
    }

    @Test
    fun reads_the_real_structured_refusal() {
        val notReady = refusal(409, """{"detail":{"code":"extraction_not_ready","message":"$EXTRACTION_NOT_READY"}}""")
        assertTrue(isExtractionNotReady(notReady))
        // The peek leaves the body for the next reader.
        assertTrue(isExtractionNotReady(notReady))
        assertFalse(isExtractionNotReady(refusal(409, """{"detail":{"code":"file_scan_pending"}}""")))
        assertFalse(isExtractionNotReady(refusal(409, """{"detail":"extraction_not_ready"}""")))
        assertFalse(isExtractionNotReady(java.io.IOException("down")))
    }

    @Test
    fun a_parser_503_stays_unreachable_and_never_offers_preparation() {
        val busy = refusal(503, """{"detail":{"code":"parser_busy","message":"Busy."}}""")
        assertFalse(isExtractionNotReady(busy))
        assertTrue(OfflinePolicy.isUnreachable(busy))
        assertFalse(OfflinePolicy.isApiRejection(busy))
    }

    @Test
    fun chooses_the_sentence_for_each_state() {
        assertEquals(EXTRACTION_NOT_READY, preparationMessage(PreparationState.IDLE, false))
        assertEquals(EXTRACTION_NOT_READY, preparationMessage(PreparationState.SUBMITTING, false))
        assertEquals(DOCUMENT_PREPARING, preparationMessage(PreparationState.QUEUED, false))
        assertEquals(DOCUMENT_PREPARING, preparationMessage(PreparationState.IDLE, true))
        assertEquals(PREPARE_FAILED, preparationMessage(PreparationState.FAILED, false))
    }

    @Test
    fun a_double_tap_makes_one_call_and_then_reads_queued() = runTest {
        val action = DocumentPreparationAction()
        val key = preparationKey(1, "family-1", "document-1")
        val gate = CompletableDeferred<Unit>()
        var calls = 0
        val results = mutableListOf<PreparationState?>()
        launch { results += action.prepare(key, { key }) { calls++; gate.await() } }
        runCurrent()
        launch { results += action.prepare(key, { key }) { calls++ } }
        runCurrent()
        assertEquals(1, calls)
        assertEquals(PreparationState.SUBMITTING, action.state(key))
        gate.complete(Unit)
        runCurrent()
        assertEquals(listOf(null, PreparationState.QUEUED), results)
        assertEquals(PreparationState.QUEUED, action.state(key))
    }

    @Test
    fun a_late_answer_for_another_scope_publishes_nothing() = runTest {
        val action = DocumentPreparationAction()
        val old = preparationKey(1, "family-1", "document-1")
        var current = old
        val gate = CompletableDeferred<Unit>()
        var result: PreparationState? = PreparationState.IDLE
        launch { result = action.prepare(old, { current }) { gate.await() } }
        runCurrent()
        current = preparationKey(2, "family-2", "document-1") // sign-out / family switch
        gate.complete(Unit)
        runCurrent()
        assertNull(result)
        assertEquals(PreparationState.IDLE, action.state(current))
        assertEquals(PreparationState.IDLE, action.state(old))
    }

    @Test
    fun a_failure_is_explicit_and_never_retried() = runTest {
        val action = DocumentPreparationAction()
        val key = preparationKey(1, "family-1", "document-1")
        var calls = 0
        val result = action.prepare(key, { key }) { calls++; throw refusal(503, """{"detail":{"code":"parser_busy"}}""") }
        assertEquals(PreparationState.FAILED, result)
        assertEquals(1, calls)
        assertEquals(PreparationState.FAILED, action.state(key))
    }
}
