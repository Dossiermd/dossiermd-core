package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import kotlin.coroutines.cancellation.CancellationException

// Explicit document preparation. A review preview reads STORED extraction only;
// a document without it answers 409 `extraction_not_ready`, and the user prepares it with ONE
// explicit action (`POST …/reparse`), which queues one durable server job.
// TWIN: web lib/documentPreparation.ts + components/PrepareDocument.tsx ↔
// iOS UI/DocumentPreparation.swift — copy byte-identical, exact status AND code match.

const val EXTRACTION_NOT_READY_CODE = "extraction_not_ready"
const val EXTRACTION_NOT_READY = "Text is not ready. Prepare this document to extract readings."
const val PREPARE_DOCUMENT = "Prepare this document"
const val DOCUMENT_PREPARING = "Preparing this document. You can come back when it is ready."
const val PREPARE_FAILED = "Could not prepare this document. Try again."

enum class PreparationState { IDLE, SUBMITTING, QUEUED, FAILED }

/** Exactly a 409 carrying `extraction_not_ready` — never a scan, private or other refusal. */
fun documentPreparationRequired(status: Int, code: String?): Boolean =
    status == 409 && code == EXTRACTION_NOT_READY_CODE

/** The same decision over a thrown request error (DossierMD's own JSON refusal only). */
fun isExtractionNotReady(error: Throwable): Boolean {
    val http = error as? retrofit2.HttpException ?: return false
    return documentPreparationRequired(http.code(), httpDetailCode(http))
}

fun preparationMessage(state: PreparationState, documentPending: Boolean): String = when {
    state == PreparationState.QUEUED || documentPending -> DOCUMENT_PREPARING
    state == PreparationState.FAILED -> PREPARE_FAILED
    else -> EXTRACTION_NOT_READY
}

/** The scope a preparation belongs to: session (local-PHI) generation + family + document. */
fun preparationKey(generation: Long, familyId: String, documentId: String): String =
    "$generation|$familyId|$documentId"

/**
 * The ONE preparation action owner, reused by the document row and the review screen. A direct
 * foreground call — never queued, captured or replayed after reconnect — with a synchronous
 * double-tap guard and a scope fence: a late answer for another session/family/document
 * publishes nothing.
 */
class DocumentPreparationAction {
    private var stateKey: String? = null
    private var inFlightKey: String? = null
    private var stateValue by mutableStateOf(PreparationState.IDLE)

    fun state(key: String): PreparationState = if (stateKey == key) stateValue else PreparationState.IDLE

    /** Returns QUEUED/FAILED for the still-current scope, or null when skipped or superseded. */
    suspend fun prepare(
        key: String,
        currentKey: () -> String,
        call: suspend () -> Unit,
    ): PreparationState? {
        if (inFlightKey == key) return null
        inFlightKey = key
        stateKey = key
        stateValue = PreparationState.SUBMITTING
        try {
            call()
            if (currentKey() != key) {
                if (stateKey == key) stateValue = PreparationState.IDLE
                return null
            }
            stateValue = PreparationState.QUEUED
            return PreparationState.QUEUED
        } catch (cancelled: CancellationException) {
            if (stateKey == key) stateValue = PreparationState.IDLE
            throw cancelled
        } catch (_: Exception) {
            if (currentKey() != key) return null
            stateValue = PreparationState.FAILED
            return PreparationState.FAILED
        } finally {
            if (inFlightKey == key) inFlightKey = null
        }
    }
}
