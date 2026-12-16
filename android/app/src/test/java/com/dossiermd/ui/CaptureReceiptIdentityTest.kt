package com.dossiermd.ui

import com.dossiermd.data.QuickLogOutcome
import com.dossiermd.data.offline.CaptureIdentity
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Test

/**
 * Inside the canonical keyed runner, `captureWithReceipt` must reuse the attempt's
 * own identity. It used to mint a fresh key inside the runner, so a Retry of a lost answer queued a
 * SECOND entry under a new key instead of replaying the first. TWIN: iOS UI/PendingCaptures.swift
 * captureWithReceipt (QuickLogCaptureTests.swift testCaptureWithReceiptReusesTheRunnersKey).
 */
class CaptureReceiptIdentityTest {
    private val frozen = CaptureIdentity("runner-key-0001", capturedAtEpochMs = 1_760_000_000_000L,
        ownerGeneration = 7L, frozenBodyJson = """{"notes":"café 🌱"}""", userId = "user-1",
        familyId = "fam-1", endpoint = "supplements/s/log")

    @Test fun insideTheRunnerTheReceiptAndTheWriteShareTheAttemptsIdentity() = runBlocking {
        var seen: CaptureIdentity? = null
        val receipt = withContext(frozen) {
            captureWithReceipt { seen = currentCoroutineContext()[CaptureIdentity]; QuickLogOutcome.CAPTURED }
        }
        assertEquals("runner-key-0001", receipt.key)
        assertEquals(QuickLogOutcome.CAPTURED, receipt.outcome)
        assertEquals("runner-key-0001", seen?.idempotencyKey)
        assertEquals(frozen.frozenBodyJson, seen?.frozenBodyJson)
    }

    @Test fun aReminderIdRidesTheSameAttemptWithoutRekeyingIt() = runBlocking {
        var seen: CaptureIdentity? = null
        val receipt = withContext(frozen) {
            captureWithReceipt("notification-1") { seen = currentCoroutineContext()[CaptureIdentity]; QuickLogOutcome.SYNCED }
        }
        assertEquals("runner-key-0001", receipt.key)
        assertEquals("runner-key-0001", seen?.idempotencyKey)
        assertEquals("notification-1", seen?.notificationId)
        assertEquals(frozen.capturedAtEpochMs, seen?.capturedAtEpochMs)
        assertEquals(frozen.ownerGeneration, seen?.ownerGeneration)
        assertEquals(frozen.frozenBodyJson, seen?.frozenBodyJson)
        assertEquals(frozen.endpoint, seen?.endpoint)
    }

    @Test fun outsideTheRunnerEachReceiptMintsItsOwnKey() = runBlocking {
        var seen: String? = null
        val first = captureWithReceipt { seen = currentCoroutineContext()[CaptureIdentity]?.idempotencyKey; QuickLogOutcome.CAPTURED }
        val second = captureWithReceipt { QuickLogOutcome.CAPTURED }
        assertEquals(first.key, seen)
        assertNotEquals(first.key, second.key)
    }
}
