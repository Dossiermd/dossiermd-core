package com.dossiermd.operator

import android.app.Application
import android.content.Context
import androidx.test.core.app.ApplicationProvider
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowLooper

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class)
class OperatorModelTest {
    private val console = FakeConsole()
    private val keys = FakeKeys()
    private val store = PairedConsoleStore(
        ApplicationProvider.getApplicationContext<Context>().getSharedPreferences("paired_console", Context.MODE_PRIVATE),
    )
    private var clock = 0L
    private val farewells = SupervisorJob()
    private val model by lazy { OperatorModel(store, keys, now = { clock }, farewell = CoroutineScope(farewells + Dispatchers.IO)) }
    private var prompts = 0
    private val finger = FingerprintPrompt { signature, _, _ -> signature.also { prompts++ } }

    @After fun finish() {
        // A sign-out may still be on its way.
        runBlocking { farewells.children.forEach { it.join() } }
        assertEquals(emptyList<String>(), console.broken.toList())
        console.close()
    }

    private fun await(what: String, holds: () -> Boolean) {
        val end = System.nanoTime() + 10_000_000_000
        while (!holds()) {
            if (System.nanoTime() > end) throw AssertionError("never $what: ${model.state} ${model.message} ${console.calls}")
            ShadowLooper.idleMainLooper()
            Thread.sleep(5)
        }
    }

    private fun settle() = await("settled") { !model.busy }

    private fun pair(password: String = FakeConsole.PASSWORD) {
        model.pair(Pairing(console.origin, "ops@example.com", FakeConsole.CODE), password, "Pixel", finger)
        settle()
    }

    private fun open() = model.state as OperatorState.Open

    @Test fun pairingRegistersAKeyAndUnlocksOnce() {
        pair()
        assertEquals("ops@example.com", open().account.email)
        assertEquals(1, prompts)
        assertEquals(1, keys.held.size)
        assertEquals(keys.held.keys.single(), store.read()!!.keyAlias)
    }

    @Test fun aRefusedPairingLeavesNoKeyBehind() {
        pair(password = "wrong")
        assertEquals(OperatorState.NotPaired, model.state)
        assertTrue(model.message!!.startsWith("The code, email or password"))
        assertTrue(keys.held.isEmpty())
        assertNull(store.read())
    }

    @Test fun aLostPairingAnswerSaysWhatToCheck() {
        console.loseNext = "admin/auth/phone/pair/complete"
        pair()
        assertEquals(OperatorState.NotPaired, model.state)
        assertTrue(model.message!!.contains("remove it there"))
        assertTrue(keys.held.isEmpty())
    }

    @Test fun lockingEndsTheSessionHereAndOnTheConsole() {
        pair()
        val before = console.count("admin/auth/logout")
        model.lock()
        assertTrue(model.state is OperatorState.Locked)
        await("signed out") { console.count("admin/auth/logout") > before }
    }

    @Test fun aCancelledFingerprintStaysLockedWithoutAnError() {
        pair()
        model.lock()
        val signins = console.count("admin/auth/factor/complete")
        model.unlock(null) { _, _, _ -> null }
        settle()
        assertTrue(model.state is OperatorState.Locked)
        assertNull(model.message)
        assertEquals(signins, console.count("admin/auth/factor/complete"))
    }

    @Test fun thePasswordIsAskedForBeforeTheFingerprint() {
        pair()
        model.lock()
        console.passwordRequired = true
        prompts = 0
        model.unlock(null, finger)
        settle()
        assertTrue((model.state as OperatorState.Locked).passwordNeeded)
        assertEquals(0, prompts)

        model.unlock("wrong", finger)
        settle()
        assertEquals("The password is not right.", model.message)
        assertTrue((model.state as OperatorState.Locked).passwordNeeded)

        model.unlock(FakeConsole.PASSWORD, finger)
        settle()
        assertNotNull(open())
    }

    @Test fun aRemovedPhoneIsToldSo() {
        pair()
        model.lock()
        console.phoneKnown = false
        model.unlock(null, finger)
        settle()
        assertTrue(model.message!!.startsWith("The console didn't accept this phone"))
        // It may be the console's mistake, so only the operator unpairs.
        assertNotNull(store.read())
    }

    @Test fun aNewFingerprintEndsThePairing() {
        pair()
        model.lock()
        keys.invalidated = true
        model.unlock(null, finger)
        settle()
        assertEquals(OperatorState.NotPaired, model.state)
        assertEquals(KEY_GONE, model.message)
        assertNull(store.read())
    }

    @Test fun aMinuteAwayLocksEvenWhenTheTimerSlept() {
        pair()
        model.left()
        clock += LOCK_AFTER_MS - 1
        model.returned()
        assertNotNull(open())
        model.left()
        clock += LOCK_AFTER_MS
        model.returned()
        assertTrue(model.state is OperatorState.Locked)
    }

    @Test fun aMinuteAwayLocksWhileStillAway() {
        pair()
        model.left()
        ShadowLooper.idleMainLooper(LOCK_AFTER_MS, java.util.concurrent.TimeUnit.MILLISECONDS)
        assertTrue(model.state is OperatorState.Locked)
    }

    @Test fun aLockDuringAnUnlockWins() {
        pair()
        model.lock()
        model.unlock(null) { signature, _, _ -> signature.also { model.lock() } }
        settle()
        repeat(20) { ShadowLooper.idleMainLooper(); Thread.sleep(5) }
        assertTrue(model.state is OperatorState.Locked)
    }

    @Test fun anExpiredAccessIsRenewedOnceForAllRequests() {
        pair()
        val api = open().console.api
        console.expireAccess()
        runBlocking {
            coroutineScope { repeat(4) { launch(Dispatchers.IO) { api.stats() } } }
        }
        assertEquals(1, console.count("admin/auth/refresh"))
        assertNotNull(open())
    }

    @Test fun aRefusedRenewalLocks() {
        pair()
        console.expireAccess()
        console.refreshStatus = 401
        assertTrue(runCatching { runBlocking { open().console.api.stats() } }.isFailure)
        await("locked") { model.state is OperatorState.Locked }
    }

    @Test fun anUnavailableConsoleDoesNotLock() {
        pair()
        console.expireAccess()
        console.refreshStatus = 503
        val failure = runCatching { runBlocking { open().console.api.stats() } }.exceptionOrNull()
        assertEquals("Can't reach the console. Check your connection and try again.", errorMessage(failure!!))
        ShadowLooper.idleMainLooper()
        assertNotNull(open())
    }

    @Test fun aRenewalAnsweredByAnotherPageIsAnError() {
        pair()
        console.expireAccess()
        console.refreshPage = true
        val failure = runCatching { runBlocking { open().console.api.stats() } }.exceptionOrNull()
        assertEquals("Can't reach the console. Check your connection and try again.", errorMessage(failure!!))
        assertNotNull(open())
    }

    @Test fun aSignOutWithALostConnectionIsSentAgain() {
        pair()
        val before = console.count("admin/auth/logout")
        console.loseNext = "admin/auth/logout"
        model.lock()
        await("signed out again") { console.count("admin/auth/logout") == before + 2 }
    }

    @Test fun unpairingDeletesTheKey() {
        pair()
        model.unpair()
        assertEquals(OperatorState.NotPaired, model.state)
        assertTrue(keys.held.isEmpty())
        assertNull(store.read())
    }
}
