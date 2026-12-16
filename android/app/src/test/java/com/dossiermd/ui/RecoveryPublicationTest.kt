package com.dossiermd.ui

import com.dossiermd.data.UsageOut
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.data.offline.VaultRefreshGuard
import com.google.gson.Gson
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class RecoveryPublicationTest {
    @get:org.junit.Rule val timeout = org.junit.rules.Timeout.seconds(60)
    private fun <T> boundedIo(block: suspend CoroutineScope.() -> T): T =
        runBlocking(kotlinx.coroutines.Dispatchers.IO) { kotlinx.coroutines.withTimeout(30_000, block) }

    @get:Rule val tmp = TemporaryFolder()
    private fun vault() = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32), "AES") }

    @Test fun preparingARecoveryDoesNotPublishPreferencesOrSelectItsVaultScope() = boundedIo {
        val store = vault().also { it.setActiveScope("new-account", "new-family") }
        val me = testSession().me.copy(timezone = "Pacific/Auckland")
        val api = FakeApi().strict().on("me", Gson().toJson(me))
            .on("families/$FAMILY_ID/members", "[]").on("feature-flags", "{}")
            .on("families/$FAMILY_ID/usage", Gson().toJson(UsageOut()))
        val before = DateFormatPrefs.timeZone
        try {
            val result = api.repository(store).loadSession(refreshVault = false, applyPreferences = false)
            assertEquals(me.id, result.me.id)
            assertEquals(before, DateFormatPrefs.timeZone)
            assertEquals("new-account" to "new-family", store.activeScope())
            assertNull(store.read(me.id, FAMILY_ID, VaultDatasets.ME))
            api.assertNoUnmatchedRequests()
        } finally { api.stop() }
    }

    @Test fun cancelledPublicationCannotSelectOldScopeOrStartAnotherRequest() = boundedIo {
        val store = vault()
        val guard = VaultRefreshGuard().also { it.cancel() }
        val api = FakeApi().strict()
        try {
            api.repository(store).refreshVaultNow(testSession(), guard)
            assertNull(store.activeScope())
            assertTrue(api.requests.isEmpty())
        } finally { api.stop() }
    }

    @Test fun delayedSnapshotResponseCannotRecreateVaultAfterOwnerIsInvalidatedAndWiped() = boundedIo {
        val store = vault()
        val guard = VaultRefreshGuard()
        val api = FakeApi().strict().on("me", Gson().toJson(testSession().me), bodyDelayMs = 500)
        try {
            val work = launch { api.repository(store).refreshVaultNow(testSession(), guard) }
            withTimeout(5_000) { while (api.requests.isEmpty()) delay(10) }
            guard.cancel()
            store.wipeAll()
            work.join()
            assertNull(store.activeScope())
            assertNull(store.read("user-1", FAMILY_ID, VaultDatasets.ME))
            assertEquals(listOf("GET me"), api.requests.toList())
            api.assertNoUnmatchedRequests()
        } finally { api.stop() }
    }

    // --- The default (throttled) sweep's lifecycle ---------------------------------------------
    // These run in REAL time (runBlocking): the sweep runs on the repository's own Dispatchers.IO
    // scope, which virtual time cannot drive.

    private fun count(api: FakeApi, request: String) = api.requests.count { it == request }

    @Test fun aDelayedDefaultSweepResponseCannotRecreateAWipedVault() = boundedIo {
        // Every Keystore key the vault asks for, so a write after the wipe is visible even if its
        // file were somehow deleted again: sealing one would have minted a fresh key.
        val keys = AtomicInteger()
        val store = OfflineVault(tmp.root) { keys.incrementAndGet(); SecretKeySpec(ByteArray(32), "AES") }
        val api = FakeApi().strict().on("me", Gson().toJson(testSession().me), bodyDelayMs = 500)
        try {
            val repo = api.repository(store)
            repo.refreshVaultSoon(testSession())
            withTimeout(5_000) { while (api.requests.isEmpty()) delay(10) }
            // Sign-out (or the duress decoy) while `GET me` is still on the wire.
            repo.wipeOfflineVault()
            val keysAtWipe = keys.get()
            // Give the delayed answer every chance to land and be written.
            withTimeoutOrNull(3_000) {
                while (store.read("user-1", FAMILY_ID, VaultDatasets.ME) == null) delay(25)
            }
            assertNull("a signed-out vault was re-created", store.read("user-1", FAMILY_ID, VaultDatasets.ME))
            assertEquals("a key was minted to seal a dataset after the wipe", keysAtWipe, keys.get())
            assertNull(store.activeScope())
            assertNull(repo.offlineQueue())
            // Nor does it go on to fetch the rest of the vault for an account that has left.
            assertEquals(listOf("GET me"), api.requests.toList())
        } finally { api.stop() }
    }

    @Test fun aRejectionWipeMidRecoverySweepCannotRecreateTheVault() = boundedIo {
        // The authenticator's rejection cleanup wipes the vault from inside the failing call, before
        // the view model has run stopRecovery — so the recovery sweep's own guard is still active.
        val store = vault()
        val api = FakeApi().strict().on("me", Gson().toJson(testSession().me), bodyDelayMs = 500)
        try {
            val repo = api.repository(store)
            val work = launch(Dispatchers.IO) { repo.refreshVaultNow(testSession(), VaultRefreshGuard()) }
            withTimeout(5_000) { while (api.requests.isEmpty()) delay(10) }
            repo.wipeOfflineVault()
            work.join()
            assertNull(store.read("user-1", FAMILY_ID, VaultDatasets.ME))
            assertNull(store.activeScope())
        } finally { api.stop() }
    }

    @Test fun signingBackInWithinTheThrottleStillArmsTheOfflineQueue() = boundedIo {
        val store = vault()
        val api = FakeApi().on("me", Gson().toJson(testSession().me))
        try {
            val repo = api.repository(store)
            // Sign in: a full sweep runs and completes (its last dataset is written).
            repo.refreshVaultSoon(testSession())
            withTimeout(10_000) {
                while (store.read("user-1", FAMILY_ID, VaultDatasets.STAND_TESTS) == null) delay(25)
            }
            delay(300) // let the completed sweep stamp the throttle
            // Sign out, and straight back in — well inside the five-minute throttle.
            repo.wipeOfflineVault()
            assertNull(repo.offlineQueue())
            repo.refreshVaultSoon(testSession())
            withTimeoutOrNull(3_000) { while (repo.offlineQueue() == null) delay(10) }
            // No queue means quickLog's capture has nowhere to go: an offline save is refused, and
            // a cancelled one is dropped without a word.
            assertNotNull("the offline queue was never re-armed", repo.offlineQueue())
            assertEquals("user-1" to FAMILY_ID, store.activeScope())
            // The wipe also reset the throttle. The scope arm above is not behind it, so the queue
            // alone cannot show that: without the reset the new sign-in's vault stays EMPTY for up to
            // five minutes, and an offline read in that window finds no snapshot at all.
            withTimeoutOrNull(10_000) {
                while (store.read("user-1", FAMILY_ID, VaultDatasets.STAND_TESTS) == null) delay(25)
            }
            assertEquals("the throttle outlived the vault it throttled", 2, count(api, "GET me"))
            assertNotNull("the new sign-in got no snapshot", store.read("user-1", FAMILY_ID, VaultDatasets.STAND_TESTS))
        } finally { api.stop() }
    }

    @Test fun aSweepThatOutlivesAWipeDoesNotThrottleTheNextSignIn() = boundedIo {
        val store = vault()
        val api = FakeApi().on("me", Gson().toJson(testSession().me)).on("feature-flags", "{}", bodyDelayMs = 1_000)
        try {
            val repo = api.repository(store)
            // The recovery loop's sweep, under its own guard — which a rejection wipe does not retire.
            val recovery = launch(Dispatchers.IO) { repo.refreshVaultNow(testSession(), VaultRefreshGuard()) }
            // It has already refreshed something, and is waiting on the next dataset when the wipe lands.
            withTimeout(5_000) {
                while (store.read("user-1", FAMILY_ID, VaultDatasets.ME) == null || count(api, "GET feature-flags") < 1) delay(10)
            }
            repo.wipeOfflineVault()
            recovery.join()
            // Stamped, that sweep would throttle the NEXT account's first snapshot for five minutes.
            repo.refreshVaultSoon(testSession())
            withTimeoutOrNull(5_000) { while (count(api, "GET me") < 2) delay(10) }
            assertEquals("a sweep outlived by a wipe throttled the next sign-in", 2, count(api, "GET me"))
        } finally { api.stop() }
    }

    @Test fun aWipeLandingMidSealWaitsForTheWriteInsteadOfBeingUndoneByIt() = boundedIo {
        // `OfflineVault.write` seals (Keystore GCM — seconds for a large blob on StrongBox) BEFORE it
        // creates the file, so a scope check made before the seal cannot see a wipe that lands during
        // it: the file, and the directories above it, came back for an account that had signed out.
        val sealing = CountDownLatch(1)
        val release = CountDownLatch(1)
        val armed = AtomicBoolean(false)
        val store = OfflineVault(tmp.root) {
            if (armed.get() && sealing.count > 0) { sealing.countDown(); release.await(10, TimeUnit.SECONDS) }
            SecretKeySpec(ByteArray(32), "AES")
        }
        val api = FakeApi().on("me", Gson().toJson(testSession().me))
        try {
            val repo = api.repository(store)
            armed.set(true)
            // The recovery loop's sweep: its guard is still active when the authenticator's rejection
            // cleanup wipes the vault, so only the repository's own epoch can hold the wipe back.
            val recovery = launch(Dispatchers.IO) { repo.refreshVaultNow(testSession(), VaultRefreshGuard()) }
            assertTrue("the sweep never reached its first seal", withContext(Dispatchers.IO) { sealing.await(5, TimeUnit.SECONDS) })
            val wipe = launch(Dispatchers.IO) { repo.wipeOfflineVault() }
            delay(300)
            release.countDown()
            withTimeout(10_000) { wipe.join(); recovery.join() }
            armed.set(false)
            assertNull("a wipe that landed mid-seal was undone", store.read("user-1", FAMILY_ID, VaultDatasets.ME))
            assertFalse("the signed-out account's directory came back", File(tmp.root, "user-1").exists())
            assertNull(store.activeScope())
        } finally { release.countDown(); api.stop() }
    }

    @Test fun aSweepThatRefreshedNothingDoesNotThrottleTheNextOne() = boundedIo {
        val store = vault()
        // Every request fails (FakeApi's strict 501), so the sweep runs to its end and writes nothing.
        val api = FakeApi().strict()
        try {
            val repo = api.repository(store)
            repo.refreshVaultSoon(testSession())
            // Its last request: the rest need a roster or a pregnancy list it never got.
            withTimeout(5_000) { while (count(api, "GET families/$FAMILY_ID/pregnancies") < 1) delay(10) }
            delay(300)
            assertNull(store.read("user-1", FAMILY_ID, VaultDatasets.ME))
            repo.refreshVaultSoon(testSession())
            withTimeoutOrNull(3_000) { while (count(api, "GET me") < 2) delay(10) }
            assertEquals("a sweep that refreshed nothing still counted as refreshed", 2, count(api, "GET me"))
        } finally { api.stop() }
    }

    @Test fun aThrottledRefreshStillArmsTheScopeWithoutAnotherSweep() = boundedIo {
        val store = vault()
        val api = FakeApi().on("me", Gson().toJson(testSession().me))
        try {
            val repo = api.repository(store)
            repo.refreshVaultSoon(testSession())
            withTimeout(10_000) {
                while (store.read("user-1", FAMILY_ID, VaultDatasets.STAND_TESTS) == null) delay(25)
            }
            delay(200) // let the completed sweep stamp the throttle
            val sent = api.requests.size
            // The scope pointer is gone but the throttle still holds.
            store.wipeAll()
            repo.refreshVaultSoon(testSession())
            withTimeoutOrNull(3_000) { while (store.activeScope() == null) delay(10) }
            // The local arm is not behind the throttle ...
            assertEquals("user-1" to FAMILY_ID, store.activeScope())
            assertNotNull(repo.offlineQueue())
            // ... but the network sweep still is.
            delay(300)
            assertEquals(sent, api.requests.size)
        } finally { api.stop() }
    }

    @Test fun aCancelledSweepDoesNotThrottleTheNextOne() = boundedIo {
        val store = vault()
        val api = FakeApi().on("me", Gson().toJson(testSession().me), bodyDelayMs = 2_000)
        try {
            val repo = api.repository(store)
            // The recovery loop's sweep, cancelled two datasets in by stopRecovery (background,
            // lock, a flip back offline) — it refreshed nothing.
            val recovery = launch(Dispatchers.IO) { repo.refreshVaultNow(testSession(), VaultRefreshGuard()) }
            withTimeout(5_000) { while (count(api, "GET me") < 1) delay(10) }
            recovery.cancelAndJoin()
            // So the next foreground's throttled sweep must not be suppressed by it.
            repo.refreshVaultSoon(testSession())
            withTimeoutOrNull(3_000) { while (count(api, "GET me") < 2) delay(10) }
            assertEquals("the aborted sweep still counted as refreshed", 2, count(api, "GET me"))
        } finally { api.stop() }
    }

    @Test fun refreshesDuringOneSweepStartNoSecondSweep() = boundedIo {
        // loadSession on sign-in and the ON_START hook both ask within the same second. Stamping on
        // COMPLETION must not turn that into two whole-vault sweeps.
        val store = vault()
        val api = FakeApi().on("me", Gson().toJson(testSession().me), bodyDelayMs = 500)
        try {
            val repo = api.repository(store)
            repo.refreshVaultSoon(testSession())
            withTimeout(5_000) { while (count(api, "GET me") < 1) delay(10) }
            repo.refreshVaultSoon(testSession())
            repo.refreshVaultSoon(testSession())
            withTimeout(10_000) {
                while (store.read("user-1", FAMILY_ID, VaultDatasets.STAND_TESTS) == null) delay(25)
            }
            delay(200)
            // ... and once it has completed, the throttle holds.
            repo.refreshVaultSoon(testSession())
            delay(500)
            assertEquals(1, count(api, "GET me"))
        } finally { api.stop() }
    }
    // TWIN: iOS VaultSweepLifecycleTests.testStyleSavePreservesInFlightDatasetAndSweep.
    @Test fun styleSavePreservesInFlightDatasetAndSweep() = boundedIo {
        for (delayed in listOf("me", "families/$FAMILY_ID/measurements")) {
            val store = vault()
            val session = testSession()
            store.setActiveScope(session.me.id, FAMILY_ID)
            val api = FakeApi().on("me", Gson().toJson(session.me))
                .on("families/$FAMILY_ID/measurements", "[]")
                .on("feature-flags", "{}")
            val gate = ControlledResponse()
            api.onMethodResponse(delayed, "GET") { gate.respond(if (delayed == "me") Gson().toJson(session.me) else "[]") }
            val repo = api.repository(store)
            try {
                repo.refreshVaultSoon(session)
                withTimeout(5_000) { while (!gate.isPending) delay(10) }
                assertTrue(gate.isPending)
                assertNull(store.read(session.me.id, FAMILY_ID, VaultDatasets.MEASUREMENTS))
                repo.persistDisplayPrefs(session.me.copy(date_style = "mdy"))
                assertTrue(gate.isPending)
                assertNull(store.read(session.me.id, FAMILY_ID, VaultDatasets.MEASUREMENTS))
                gate.release()
                withTimeout(5_000) { while (store.read(session.me.id, FAMILY_ID, VaultDatasets.MEASUREMENTS) == null) delay(10) }
                assertEquals("[]", store.read(session.me.id, FAMILY_ID, VaultDatasets.MEASUREMENTS)?.first)
                assertEquals("mdy", Gson().fromJson(store.read(session.me.id, FAMILY_ID, VaultDatasets.ME)!!.first, com.dossiermd.data.Me::class.java).date_style)
            } finally { gate.release(); repo.wipeOfflineVault(); api.stop() }
        }
    }

}
