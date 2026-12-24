package com.dossiermd.data.offline

import kotlin.coroutines.AbstractCoroutineContextElement
import kotlin.coroutines.CoroutineContext

/** An Undo completion and its eventual durable write share one key. TWIN: iOS CaptureIdentity.swift. */
class CaptureIdentity(val idempotencyKey: String, val notificationId: String? = null, val sourceDocumentId: String? = null, val capturedAtEpochMs: Long? = null, val ownerGeneration: Long? = null, val frozenBodyJson: String? = null, val userId: String? = null, val familyId: String? = null, val endpoint: String? = null) : AbstractCoroutineContextElement(Key) {
    companion object Key : CoroutineContext.Key<CaptureIdentity>
}

/** Enqueue failed before dispatch; a form may correct its retained draft. TWIN: Swift CaptureStorageError. */
class CaptureStorageException(message: String = "Could not save on this device. Your details are still here.") : Exception(message)

/** The unsent entry a new one was to replace is being sent, or has gone out. Nothing was stored.
 *  TWIN: iOS UnsentEntryGone. */
internal class UnsentEntryGone : java.io.IOException("The entry to replace is no longer waiting")

/** The enqueue failure a form shows: that and the queue's own line when it cannot be opened, what to do when
 *  nothing is waiting but the vault key is damaged for good, else the default. */
internal fun captureStorageFailure(cause: Throwable): CaptureStorageException {
    val chain = generateSequence(cause) { it.cause }.take(8).toList()
    return when {
        chain.any { it is QueueCannotOpenException } -> CaptureStorageException("${CaptureStorageException().message} $QUEUE_CANNOT_OPEN_MESSAGE")
        chain.any { it is VaultKeyDamagedException } -> CaptureStorageException(VAULT_KEY_DAMAGED_MESSAGE)
        else -> CaptureStorageException()
    }
}
