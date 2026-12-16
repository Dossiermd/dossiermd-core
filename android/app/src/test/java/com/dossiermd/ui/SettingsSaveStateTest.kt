package com.dossiermd.ui

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.async
import kotlinx.coroutines.cancel
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.runCurrent
import org.junit.Assert.*
import org.junit.Test

// Twins: web settingsSave.test.ts ↔ iOS SettingsSaveStateTests.swift.
@OptIn(kotlinx.coroutines.ExperimentalCoroutinesApi::class)
class SettingsSaveStateTest {
    @Test fun obsoleteReceiptAndFailedRetry() {
        val state = SettingsSaveState("metric")
        val old = state.begin("imperial")
        val latest = state.begin("metric")
        state.succeed(old, "imperial")
        assertEquals(SavePhase.saving, state.phase)
        state.fail(latest)
        assertEquals("imperial", state.confirmed)
        assertEquals("metric", state.attempted)
        assertEquals(SavePhase.failed, state.phase)
        state.retire(); state.succeed(latest, "metric"); state.reconcile("metric")
        assertEquals(SavePhase.idle, state.phase)
        assertNull(state.attempted)
        assertEquals("imperial", state.confirmed)
    }
    @Test fun reverseOrderAndFailedFirstQueuedSecond() {
        val state = SettingsSaveState("auto")
        val first = state.begin("mdy"); val second = state.begin("ymd")
        state.fail(first)
        assertEquals(SavePhase.saving, state.phase)
        state.succeed(second, "ymd"); state.succeed(first, "mdy")
        assertEquals("ymd", state.confirmed)
        assertEquals(SavePhase.saved, state.phase)
        state.begin("long"); state.reconcile("dmy"); state.fail(state.revision)
        state.reconcile("auto")
        assertEquals("long", state.attempted)
        assertEquals(SavePhase.failed, state.phase)
    }
    @Test fun preservesUnknownKeysAndOrder() {
        val hidden = listOf("cycle", "future_key", "journal")
        assertEquals(listOf("future_key", "journal"), withFeatureVisibility(hidden, "cycle", true))
        assertEquals(hidden + "sleep", withFeatureVisibility(hidden, "sleep", false))
        assertEquals(hidden, withFeatureVisibility(hidden, "cycle", false))
    }
    @Test fun serializesThroughConfirmedLists() = runTest {
        var hidden = listOf("cycle", "journal", "future_key")
        val calls = mutableListOf<List<String>>()
        val gate = CompletableDeferred<Unit>()
        val queue = FeatureVisibilityQueue({ true }, { _, _ -> true }, { hidden }, { next ->
            calls.add(next)
            if (calls.size == 1) gate.await()
            hidden = next; hidden
        })
        val first = async { queue.set("cycle", true) }
        val second = async { queue.set("journal", true) }
        runCurrent()
        assertEquals(listOf(listOf("journal", "future_key")), calls)
        gate.complete(Unit)
        assertTrue(first.await()); assertTrue(second.await())
        assertEquals(listOf("future_key"), hidden)
    }
    @Test fun failedFreshReadAndRetirementNeverPatch() = runTest {
        var patches = 0
        var readable = false
        val queue = FeatureVisibilityQueue({ true }, { _, _ -> true }, {
            check(readable); listOf("cycle")
        }, { patches++; it })
        assertTrue(runCatching { queue.set("cycle", true) }.isFailure)
        readable = true
        queue.retire()
        assertTrue(runCatching { queue.set("cycle", true) }.isFailure)
        assertEquals(0, patches)
    }
    @Test fun controllerSerializesAndRollsBackToEarlierConfirmedReceipt() = runTest {
        val gate = CompletableDeferred<String>()
        var calls = 0
        val control = SettingsSaveControl("auto", this, { true }) { value ->
            calls++
            if (calls == 1) gate.await() else if (calls == 2) error("503") else value
        }
        control.select("mdy"); control.select("ymd"); runCurrent()
        assertEquals(1, calls)
        gate.complete("mdy"); runCurrent()
        assertEquals("mdy", control.value); assertEquals("ymd", control.attempted)
        assertEquals(SavePhase.failed, control.phase)
        control.retry(); runCurrent()
        assertEquals("ymd", control.value); assertEquals(SavePhase.saved, control.phase)
    }
    @Test fun retirementDropsQueuedControlWritesAndDeviceFailureNeverSaysSaved() = runTest {
        val gate = CompletableDeferred<String>()
        var calls = 0
        val control = SettingsSaveControl("auto", this, { true }) { calls++; gate.await() }
        control.select("mdy"); control.select("ymd"); runCurrent()
        control.retire(); gate.complete("mdy"); runCurrent()
        assertEquals(1, calls); assertEquals(SavePhase.idle, control.phase)
        val device = SettingsSaveControl("system", this, { true }) { _: String -> error("disk full") }
        device.select("dark"); runCurrent()
        assertEquals("system", device.value); assertEquals(SavePhase.failed, device.phase)
    }

    // Twins: web SettingsPage.test.tsx leaving Settings ↔ iOS SettingsNotificationsTests.
    @Test fun disposingTheMountedScopeCancelsAWriteInsideTheSharedFamilyQueue() = runTest {
        val family = kotlinx.coroutines.sync.Mutex(locked = true)
        val mounted = kotlinx.coroutines.CoroutineScope(coroutineContext + kotlinx.coroutines.Job())
        var entered = false
        var patches = 0
        val control = SettingsSaveControl(true, mounted, { true }) { value ->
            entered = true
            family.withLock { patches++; value }
        }
        try {
            control.select(false); runCurrent()
            assertTrue(entered)
            control.retire(); mounted.cancel() // DisposableEffect + rememberCoroutineScope.
            family.unlock(); runCurrent()
            assertEquals(0, patches)
            assertEquals(SavePhase.idle, control.phase)
        } finally { mounted.cancel() }
    }

}
