package com.dossiermd.data

import android.app.Application
import androidx.datastore.preferences.core.stringPreferencesKey
import java.io.IOException
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.async
import kotlinx.coroutines.flow.first
import org.junit.After
import org.junit.Before
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

// TWIN: ios/DossierMDTests/PendingRefreshTests.swift. Real DataStore, no network.
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = Application::class)
class PendingRefreshTest {
    private val context: Application = RuntimeEnvironment.getApplication()
    private var failWrite = false
    private var crash = false
    private val tokens = TokenStore(context, apiBase = { NativeRefreshFixtures.BASE },
        requestIdFactory = { NativeRefreshFixtures.RID },
        beforeCredentialWrite = { if (failWrite) throw IOException("fixture") },
        afterCredentialWrite = { if (crash) throw IOException("fixture") })
    private fun restarted() = TokenStore(context, apiBase = { NativeRefreshFixtures.BASE })
    @Before fun setup() = runBlocking { tokens.clear() }
    @After fun cleanup() = runBlocking { tokens.clear() }

    // TWIN: PendingRefreshTests.testDurableSuccessorHandsOffAccessOnce.
    @Test fun durableSuccessorHandsOffAccessOnce() = runBlocking {
        tokens.save(NativeRefreshFixtures.pair())
        val owner = requireNotNull(tokens.refreshOwner())
        tokens.prepareRefresh(owner)
        assertTrue(tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(generation = 8)))
        val successor = requireNotNull(tokens.refreshOwner())
        assertEquals(8L, successor.refreshGeneration)
        var refreshes = 0
        tokens.refreshOnce(successor, reusePublishedAccess = true) { refreshes++; TokenStore.RefreshResult.Unreachable }
        assertEquals(0, refreshes)
        tokens.refreshOnce(successor, reusePublishedAccess = true) { refreshes++; TokenStore.RefreshResult.Unreachable }
        assertEquals(1, refreshes)
        assertFalse(tokens.hasPendingRefresh())
    }

    // TWIN: PendingRefreshTests.testStagingDoesNotPublishAnAccessHandoff.
    @Test fun stagingDoesNotPublishAnAccessHandoff() = runBlocking {
        tokens.save(NativeRefreshFixtures.pair())
        val owner = requireNotNull(tokens.refreshOwner())
        tokens.prepareRefresh(owner)
        var refreshes = 0
        tokens.refreshOnce(owner, reusePublishedAccess = true) { refreshes++; TokenStore.RefreshResult.Unreachable }
        assertEquals(1, refreshes)
        assertEquals(NativeRefreshFixtures.RID, tokens.pendingRefreshRequestId())
        assertEquals(owner, tokens.refreshOwner())
    }

    // TWIN: PendingRefreshTests.testRefreshOnlyRecordSurvivesRestartAndCanStage.
    @Test fun refreshOnlyRecordSurvivesRestartAndCanStage() = runBlocking {
        NativeRefreshFixtures.saveRefreshOnly(tokens, NativeRefreshFixtures.pair())
        val reopened = restarted()
        val state = reopened.loadCredentials()
        assertTrue(state is CredentialLoadState.RefreshOnly)
        assertNull(reopened.accessToken())
        val owner = requireNotNull(reopened.refreshOwner())
        assertEquals(NativeRefreshFixtures.SID, owner.sessionId)
        assertEquals(7L, owner.refreshGeneration)
        assertTrue(reopened.rotationReady(owner))
        val pending = requireNotNull(reopened.prepareRefresh(owner))
        val again = restarted()
        assertTrue(again.loadCredentials() is CredentialLoadState.RefreshOnly)
        assertTrue(again.pendingRefreshRequestId() == pending.request.request_id)
        assertTrue(again.refreshToken() == NativeRefreshFixtures.R0)
    }

    // TWIN: PendingRefreshTests.testCheckedStateKeepsALiveUnlockAndReportsReadFailure.
    @Test fun checkedStateKeepsALiveUnlockAndReportsReadFailure() = runBlocking {
        assertTrue(tokens.credentialState() is CredentialLoadState.Absent)
        tokens.save(NativeRefreshFixtures.pair())
        val plaintext = requireNotNull(tokens.credentialsToSeal(requireNotNull(tokens.refreshOwner())))
        tokens.enablePinLock(PinLock.seal("246813", plaintext.toByteArray()), PinLock.sealFillerDuress(), "246813")
        tokens.clearMemory()
        val proof = tokens.beginUnlock()
        tokens.unlockCredentials(plaintext, proof, pin = "246813")
        val owner = requireNotNull(tokens.refreshOwner())
        val before = tokens.pinSealedRefresh()
        assertTrue(tokens.credentialState() is CredentialLoadState.RefreshOnly)
        assertTrue(tokens.refreshOwner() == owner)
        assertTrue(tokens.rotationReady(owner))
        tokens.beforeCredentialRead = { throw IOException("fixture") }
        assertTrue(tokens.credentialState() is CredentialLoadState.Unavailable)
        tokens.beforeCredentialRead = {}
        assertTrue(tokens.pinSealedRefresh() == before)
        assertTrue(tokens.credentialState() is CredentialLoadState.RefreshOnly)
        assertTrue(tokens.refreshOwner() == owner)
        assertTrue(tokens.rotationReady(owner))
        assertTrue(tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(generation = 8)))
        assertTrue(tokens.loadCredentials() is CredentialLoadState.Locked)
    }

    // TWIN: PendingRefreshTests.testRevalidationPreservesOwnerPendingOperationAndHeldSealer.
    @Test fun revalidationPreservesOwnerPendingOperationAndHeldSealer() = runBlocking {
        for (mode in listOf("none", "pin", "biometric")) {
            val live = TokenStore(context, apiBase = { NativeRefreshFixtures.BASE }, credentialKeyAvailable = { true })
            live.clear(); live.save(NativeRefreshFixtures.pair())
            val plaintext = requireNotNull(live.credentialsToSeal(requireNotNull(live.refreshOwner())))
            if (mode == "pin") live.enablePinLock(PinLock.seal("246813", plaintext.toByteArray()), PinLock.sealFillerDuress(), "246813")
            if (mode == "biometric") {
                val wrapping = javax.crypto.spec.SecretKeySpec(ByteArray(32) { 9 }, "AES")
                val cipher = javax.crypto.Cipher.getInstance("AES/GCM/NoPadding").apply { init(javax.crypto.Cipher.ENCRYPT_MODE, wrapping) }
                val sealed = AppLock.sealV2(cipher, plaintext.toByteArray())
                live.enableBiometric(sealed.blob, sealed.dataKey)
                sealed.dataKey.fill(0)
            }
            val owner = requireNotNull(live.refreshOwner())
            live.prepareRefresh(owner)
            val pending = live.pendingRefreshRequestId()
            live.beforeCredentialRead = { throw IOException("fixture") }
            assertTrue(live.credentialState() is CredentialLoadState.Unavailable)
            live.beforeCredentialRead = {}
            val recovered = live.credentialState()
            assertTrue(recovered is CredentialLoadState.Present)
            assertTrue(live.refreshOwner() == owner)
            assertTrue(live.pendingRefreshRequestId() == pending)
            assertTrue(live.rotationReady(owner))
            assertTrue(live.saveRefreshed(owner, NativeRefreshFixtures.pair(generation = 8)))
            assertEquals(8L, live.refreshOwner()?.refreshGeneration)
            if (mode != "none") {
                live.clearMemory()
                assertTrue(live.credentialState() is CredentialLoadState.Locked)
                assertNull(live.refreshOwner())
            }
        }
    }

    // TWIN: PendingRefreshTests.testRevalidationCannotAdoptAnotherOwnerOrUndoLock.
    @Test fun revalidationCannotAdoptAnotherOwnerOrUndoLock() = runBlocking {
        tokens.save(NativeRefreshFixtures.pair())
        val owner = requireNotNull(tokens.refreshOwner())
        tokens.beforeCredentialRead = { throw IOException("fixture") }
        assertTrue(tokens.credentialState() is CredentialLoadState.Unavailable)
        tokens.beforeCredentialRead = {}
        val other = restarted()
        other.save(NativeRefreshFixtures.pair(generation = 0, sid = NativeRefreshFixtures.OTHER_SID))
        assertTrue(tokens.credentialState() is CredentialLoadState.Unavailable)
        assertNull(tokens.refreshOwner())
        assertFalse(tokens.rotationReady(owner))
        assertEquals(NativeRefreshFixtures.OTHER_SID, other.refreshOwner()?.sessionId)

        tokens.clear(); tokens.save(NativeRefreshFixtures.pair())
        val plaintext = requireNotNull(tokens.credentialsToSeal(requireNotNull(tokens.refreshOwner())))
        tokens.enablePinLock(PinLock.seal("246813", plaintext.toByteArray()), PinLock.sealFillerDuress(), "246813")
        val unlocked = requireNotNull(tokens.refreshOwner())
        tokens.beforeCredentialRead = { throw IOException("fixture") }
        assertTrue(tokens.credentialState() is CredentialLoadState.Unavailable)
        tokens.clearMemory()
        tokens.beforeCredentialRead = {}
        assertTrue(tokens.credentialState() is CredentialLoadState.Locked)
        assertNull(tokens.refreshOwner())
        assertFalse(tokens.saveRefreshed(unlocked, NativeRefreshFixtures.pair(generation = 8)))
    }

    // TWIN: PendingRefreshTests.testUnlockProofCannotAdoptAReplacedContainer.
    @Test fun unlockProofCannotAdoptAReplacedContainer() = runBlocking {
        tokens.save(NativeRefreshFixtures.pair())
        val plaintext = requireNotNull(tokens.credentialsToSeal(requireNotNull(tokens.refreshOwner())))
        tokens.enablePinLock(PinLock.seal("246813", plaintext.toByteArray()), PinLock.sealFillerDuress(), "246813")
        tokens.clearMemory()
        val proof = tokens.beginUnlock()
        val replacement = restarted()
        replacement.save(NativeRefreshFixtures.pair(generation = 0, sid = NativeRefreshFixtures.OTHER_SID))
        val owner = replacement.refreshOwner()
        unavailable { tokens.unlockCredentials(plaintext, proof, pin = "246813") }
        assertTrue(replacement.refreshOwner() == owner)
    }

    // TWIN: PendingRefreshTests.testLockBeforeUnlockHandoverCannotAdoptTheNewGeneration.
    @Test fun lockBeforeUnlockHandoverCannotAdoptTheNewGeneration() = runBlocking {
        val wrapping = javax.crypto.spec.SecretKeySpec(ByteArray(32) { 9 }, "AES")
        for (biometric in listOf(false, true)) {
            tokens.clear()
            tokens.save(NativeRefreshFixtures.pair())
            val plaintext = requireNotNull(tokens.credentialsToSeal(requireNotNull(tokens.refreshOwner())))
            val key = ByteArray(32) { 5 }
            if (biometric) {
                val cipher = javax.crypto.Cipher.getInstance("AES/GCM/NoPadding").apply { init(javax.crypto.Cipher.ENCRYPT_MODE, wrapping) }
                val sealed = AppLock.sealV2(cipher, plaintext.toByteArray())
                tokens.enableBiometric(sealed.blob, sealed.dataKey)
                sealed.dataKey.copyInto(key); sealed.dataKey.fill(0)
            } else tokens.enablePinLock(PinLock.seal("246813", plaintext.toByteArray()), PinLock.sealFillerDuress(), "246813")
            tokens.clearMemory()
            val proof = tokens.beginUnlock()
            val before = if (biometric) tokens.sealedRefresh() else tokens.pinSealedRefresh()
            val entered = java.util.concurrent.CountDownLatch(1)
            val release = java.util.concurrent.CountDownLatch(1)
            val handover = async(kotlinx.coroutines.Dispatchers.IO) {
                entered.countDown()
                check(release.await(10, java.util.concurrent.TimeUnit.SECONDS))
                // No unlockCredentials snapshot has run when the new lock lands.
                runCatching { tokens.unlockCredentials(plaintext, proof, pin = if (biometric) null else "246813", biometricKey = if (biometric) key else null) }
            }
            try {
                assertTrue(entered.await(10, java.util.concurrent.TimeUnit.SECONDS))
                tokens.clearMemory()
            } finally { release.countDown() }
            assertTrue(handover.await().exceptionOrNull() is IOException)
            key.fill(0)
            assertNull(tokens.refreshOwner())
            assertTrue((if (biometric) tokens.sealedRefresh() else tokens.pinSealedRefresh()) == before)
            assertNull(org.robolectric.util.ReflectionHelpers.getField<Any?>(tokens, "heldPin"))
            assertNull(org.robolectric.util.ReflectionHelpers.getField<Any?>(tokens, "heldKey"))
        }
    }

    @Test fun pendingOperationSurvivesAProcessRestart() = runBlocking {
        tokens.save(NativeRefreshFixtures.pair())
        val pending = tokens.prepareRefresh(requireNotNull(tokens.refreshOwner()))
        val next = restarted()
        assertTrue(next.loadCredentials() is CredentialLoadState.Present)
        val resumed = next.prepareRefresh(requireNotNull(next.refreshOwner()))
        assertTrue(resumed?.request == pending?.request)
        assertTrue(next.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
        assertEquals(7L, next.refreshOwner()?.refreshGeneration)
    }

    @Test fun stageFailureDoesNotChangeOwner() = runBlocking {
        tokens.save(NativeRefreshFixtures.pair())
        val owner = requireNotNull(tokens.refreshOwner())
        failWrite = true
        unavailable { tokens.prepareRefresh(owner) }
        assertTrue(tokens.refreshOwner() == owner)
        assertNull(tokens.pendingRefreshRequestId())
    }

    @Test fun successorWriteFailureLeavesPredecessorAndId() = runBlocking {
        tokens.save(NativeRefreshFixtures.pair())
        val owner = requireNotNull(tokens.refreshOwner())
        tokens.prepareRefresh(owner)
        failWrite = true
        unavailable { tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(generation = 8)) }
        val next = restarted()
        next.loadCredentials()
        assertEquals(7L, next.refreshOwner()?.refreshGeneration)
        assertTrue(next.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
        assertTrue(tokens.refreshOwner() == owner)
    }

    @Test fun crashAfterDurableSuccessReadsSuccessor() = runBlocking {
        tokens.save(NativeRefreshFixtures.pair())
        val owner = requireNotNull(tokens.refreshOwner())
        tokens.prepareRefresh(owner)
        crash = true
        unavailable { tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(generation = 8)) }
        val next = restarted()
        next.loadCredentials()
        assertEquals(8L, next.refreshOwner()?.refreshGeneration)
        assertFalse(next.hasPendingRefresh())
        // Same-process retry rereads storage instead of sending the old predecessor.
        crash = false
        assertNull(tokens.prepareRefresh(owner))
        assertEquals(8L, tokens.refreshOwner()?.refreshGeneration)
    }

    @Test fun readFailureAndWrongRegionNeverBecomeAbsent() = runBlocking {
        tokens.save(NativeRefreshFixtures.pair())
        tokens.prepareRefresh(requireNotNull(tokens.refreshOwner()))
        val next = restarted()
        next.beforeCredentialRead = { throw IOException("fixture") }
        assertTrue(next.loadCredentials() is CredentialLoadState.Unavailable)
        assertNull(next.refreshOwner())
        next.beforeCredentialRead = {}
        assertTrue(next.loadCredentials() is CredentialLoadState.Present)
        assertTrue(next.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
        val other = TokenStore(context, apiBase = { "https://other.example.org/" })
        assertTrue(other.loadCredentials() is CredentialLoadState.Unavailable)
        assertEquals("Couldn't read your saved sign-in. Try again.", other.credentialFailureMessage())
        val broken = TokenStore(context, credentialPreferences = { throw IOException("fixture") })
        assertTrue(broken.loadCredentials() is CredentialLoadState.Unavailable)
        assertTrue(restarted().loadCredentials() is CredentialLoadState.Present)
    }

    @Test fun randomFailureDoesNotStageAnOperation() = runBlocking {
        tokens.save(NativeRefreshFixtures.pair())
        val next = TokenStore(context, apiBase = { NativeRefreshFixtures.BASE },
            requestIdFactory = { throw IOException("fixture") })
        next.loadCredentials()
        unavailable { next.prepareRefresh(requireNotNull(next.refreshOwner())) }
        assertFalse(next.hasPendingRefresh())
    }

    @Test fun pinUnlockStagesBeforeItsFirstPostAndSealsBeforeSuccess() = runBlocking {
        val pin = "246813"
        tokens.save(NativeRefreshFixtures.pair())
        val initial = requireNotNull(tokens.credentialsToSeal(requireNotNull(tokens.refreshOwner())))
        tokens.enablePinLock(PinLock.seal(pin, initial.toByteArray()), PinLock.sealFillerDuress(), pin)
        tokens.clearMemory()
        tokens.unlockCredentials(initial, tokens.beginUnlock(), pin = pin)
        val owner = requireNotNull(tokens.refreshOwner())
        tokens.prepareRefresh(owner)
        fun decoded() = CredentialRecord.decode(String(requireNotNull(PinLock.open(pin,
            runBlocking { requireNotNull(tokens.pinSealedRefresh()) }))), NativeRefreshFixtures.BASE)
        assertNotNull(decoded().pending_request_id)
        assertNull(decoded().access_token)
        assertTrue(tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(generation = 8)))
        assertEquals(8L, decoded().refresh_generation)
        assertNull(decoded().pending_request_id)
        tokens.prepareRefresh(requireNotNull(tokens.refreshOwner()))
        assertTrue(tokens.disablePinLock())
        val next = restarted()
        assertTrue(next.loadCredentials() is CredentialLoadState.Present)
        assertTrue(next.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
    }

    @Test fun lockedAmbiguousStageAndSuccessorSurviveDisarm() = runBlocking {
        for (successor in listOf(false, true)) {
            tokens.clear(); crash = false
            tokens.save(NativeRefreshFixtures.pair())
            val initial = requireNotNull(tokens.credentialsToSeal(requireNotNull(tokens.refreshOwner())))
            tokens.enablePinLock(PinLock.seal("246813", initial.toByteArray()), PinLock.sealFillerDuress(), "246813")
            val owner = requireNotNull(tokens.refreshOwner())
            if (successor) tokens.prepareRefresh(owner)
            crash = true
            unavailable {
                if (successor) tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(generation = 8))
                else tokens.prepareRefresh(owner)
            }
            crash = false
            assertTrue(tokens.disablePinLock())
            val next = restarted()
            val state = next.loadCredentials()
            if (successor) {
                assertTrue(state is CredentialLoadState.RefreshOnly)
                assertEquals(8L, next.refreshOwner()?.refreshGeneration)
                assertFalse(next.hasPendingRefresh())
            } else {
                assertEquals(7L, next.refreshOwner()?.refreshGeneration)
                assertTrue(next.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
            }
        }
    }

    @Test fun ambiguousInteractiveLoginRetiresAnOldCredentialFence() = runBlocking {
        tokens.save(NativeRefreshFixtures.pair())
        val owner = requireNotNull(tokens.refreshOwner())
        tokens.beginCredentialChange(owner)
        crash = true
        unavailable { tokens.save(NativeRefreshFixtures.pair(generation = 0, sid = NativeRefreshFixtures.OTHER_SID)) }
        crash = false
        assertTrue(tokens.loadCredentials() is CredentialLoadState.Present)
        assertTrue(tokens.refreshOwner()?.generation != owner.generation)
        assertFalse(tokens.publishCredentialPair(owner, NativeRefreshFixtures.pair(generation = 0, sid = NativeRefreshFixtures.SID)))
        assertEquals(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
    }

    // Reach the real singleton DataStore, including its edit transaction, without a second delegate.
    @Suppress("UNCHECKED_CAST")
    private fun prefsStore(): androidx.datastore.core.DataStore<androidx.datastore.preferences.core.Preferences> {
        val getter = Class.forName("com.dossiermd.data.TokenStoreKt")
            .getDeclaredMethod("getDataStore", android.content.Context::class.java)
        getter.isAccessible = true
        return getter.invoke(null, context) as androidx.datastore.core.DataStore<androidx.datastore.preferences.core.Preferences>
    }

    // TWIN: PendingRefreshTests.testEveryMixedLegacyLockStatePreservesAllSlots.
    @Test fun everyMixedLegacyLockStatePreservesAllSlots() = runBlocking {
        val store = prefsStore()
        val artifacts = listOf("enc_refresh_pin", "duress_seal", "enc_refresh")
        // 71 nonempty artifact/flag combinations, for access-only, refresh-only and both.
        for (plain in 1..3) for (mask in 0..7) for (pinFlag in listOf(null, "false", "true"))
            for (bioFlag in listOf(null, "false", "true")) {
                if (mask == 0 && pinFlag == null && bioFlag == null) continue
                tokens.editPrefs { prefs ->
                    prefs.clear()
                    if ((plain and 1) != 0) prefs[stringPreferencesKey("access")] = "fixture-access"
                    if ((plain and 2) != 0) prefs[stringPreferencesKey("refresh")] = "fixture-refresh"
                    artifacts.forEachIndexed { bit, name ->
                        if ((mask and (1 shl bit)) != 0) prefs[stringPreferencesKey(name)] = "fixture-sealed"
                    }
                    pinFlag?.let { prefs[stringPreferencesKey("pin_enabled")] = it }
                    bioFlag?.let { prefs[stringPreferencesKey("biometric_enabled")] = it }
                }
                val before = store.data.first().asMap()
                val headless = restarted()
                assertTrue(headless.pinLockArmed())
                assertTrue(headless.lockArmed())
                assertTrue(restarted().loadCredentials() is CredentialLoadState.Unavailable)
                assertTrue(store.data.first().asMap() == before)
                assertNull(store.data.first()[stringPreferencesKey("native_credentials_v1")])
            }
    }

    // TWIN: PendingRefreshTests.testUnavailableCopyDistinguishesOnlyDeviceLock.
    @Test fun unavailableCopyDistinguishesOnlyDeviceLock() = runBlocking {
        tokens.save(NativeRefreshFixtures.pair())
        val broken = restarted()
        broken.beforeCredentialRead = { throw IOException("fixture") }
        assertTrue(broken.loadCredentials() is CredentialLoadState.Unavailable)
        assertEquals("Couldn't read your saved sign-in. Try again.", broken.credentialFailureMessage())
        broken.beforeCredentialRead = { throw android.security.keystore.UserNotAuthenticatedException() }
        assertTrue(broken.loadCredentials() is CredentialLoadState.Unavailable)
        assertEquals("Unlock your device and try again.", broken.credentialFailureMessage())
        broken.beforeCredentialRead = { throw IOException("fixture", android.security.keystore.UserNotAuthenticatedException()) }
        assertTrue(broken.credentialState() is CredentialLoadState.Unavailable)
        assertEquals("Unlock your device and try again.", broken.credentialFailureMessage())
        broken.beforeCredentialRead = {}
        assertTrue(broken.loadCredentials() is CredentialLoadState.Present)
        for (raw in listOf("{", "{\"version\":99}", StoredCredentials("none", "{}").encode())) {
            tokens.editPrefs { it[stringPreferencesKey("native_credentials_v1")] = raw }
            assertTrue(broken.loadCredentials() is CredentialLoadState.Unavailable)
            assertEquals("Couldn't read your saved sign-in. Try again.", broken.credentialFailureMessage())
        }
    }

    @Test fun splitPairMigrationIsCheckedAndUnknownCanonicalNeverFallsBack() = runBlocking {
        val store = prefsStore()
        val a = stringPreferencesKey("access"); val r = stringPreferencesKey("refresh")
        val canonical = stringPreferencesKey("native_credentials_v1")
        tokens.editPrefs { it[a] = "fixture-access"; it[r] = "fixture-refresh" }
        failWrite = true
        assertTrue(tokens.loadCredentials() is CredentialLoadState.Unavailable)
        failWrite = false
        assertTrue(tokens.loadCredentials() is CredentialLoadState.Present)
        assertTrue(restarted().loadCredentials() is CredentialLoadState.Present)
        tokens.editPrefs { it[canonical] = "{\"version\":99}"; it[r] = "stale-fixture" }
        val next = restarted()
        assertTrue(next.loadCredentials() is CredentialLoadState.Unavailable)
        assertNull(next.refreshOwner())
        assertTrue(store.data.first()[r] == "stale-fixture")
    }

    @Test fun unavailableRequiredKeyNeverCreatesOrRemovesCredentials() = runBlocking {
        tokens.setMemoryTokens("fixture-access", "fixture-refresh")
        tokens.enableBiometric("fixture-sealed")
        val next = TokenStore(context, credentialKeyAvailable = { throw IOException("fixture") })
        assertTrue(next.loadCredentials() is CredentialLoadState.Unavailable)
        assertEquals("Couldn't read your saved sign-in. Try again.", next.credentialFailureMessage())
        assertNull(next.refreshOwner())
        assertTrue(tokens.sealedRefresh() == "fixture-sealed")
    }

    @Test fun lockOrCheckedReloadDuringSealWritesNothing() = runBlocking {
        for (action in listOf("lock", "reload", "unavailable")) {
            val entered = java.util.concurrent.CountDownLatch(1)
            val release = java.util.concurrent.CountDownLatch(1)
            val store = TokenStore(context, apiBase = { NativeRefreshFixtures.BASE }, pinResealer = { p, current, plaintext ->
                entered.countDown()
                check(release.await(10, java.util.concurrent.TimeUnit.SECONDS))
                if (PinLock.open(p, current) == null) null else PinLock.seal(p, plaintext.toByteArray())
            })
            store.clear()
            store.save(NativeRefreshFixtures.pair())
            val initial = requireNotNull(store.credentialsToSeal(requireNotNull(store.refreshOwner())))
            store.enablePinLock(PinLock.seal("246813", initial.toByteArray()), PinLock.sealFillerDuress(), "246813")
            val before = store.pinSealedRefresh()
            val owner = requireNotNull(store.refreshOwner())
            val publication = async(kotlinx.coroutines.Dispatchers.IO) { runCatching { store.saveRefreshed(owner, NativeRefreshFixtures.pair(generation = 8)) } }
            assertTrue(entered.await(10, java.util.concurrent.TimeUnit.SECONDS))
            when (action) {
                "reload" -> assertTrue(store.loadCredentials() is CredentialLoadState.Locked)
                "unavailable" -> {
                    store.beforeCredentialRead = { throw IOException("fixture") }
                    assertTrue(store.loadCredentials() is CredentialLoadState.Unavailable)
                    store.beforeCredentialRead = {}
                }
                else -> store.clearMemory()
            }
            release.countDown()
            val result = publication.await()
            if (action == "unavailable") assertTrue(result.exceptionOrNull() is IOException)
            else assertFalse(result.getOrThrow())
            assertNull(store.accessToken())
            assertTrue(store.pinSealedRefresh() == before)
            store.clear()
        }
    }

    @Test fun fencedReplacementSealsAndRetiresPendingInBothModes() = runBlocking {
        val wrappingKey = javax.crypto.spec.SecretKeySpec(ByteArray(32) { 5 }, "AES")
        for (biometric in listOf(false, true)) {
            tokens.clear()
            tokens.save(NativeRefreshFixtures.pair())
            val initial = requireNotNull(tokens.credentialsToSeal(requireNotNull(tokens.refreshOwner())))
            if (biometric) {
                val cipher = javax.crypto.Cipher.getInstance("AES/GCM/NoPadding").apply { init(javax.crypto.Cipher.ENCRYPT_MODE, wrappingKey) }
                val sealed = AppLock.sealV2(cipher, initial.toByteArray())
                tokens.enableBiometric(sealed.blob, sealed.dataKey)
                sealed.dataKey.fill(0)
            } else tokens.enablePinLock(PinLock.seal("246813", initial.toByteArray()), PinLock.sealFillerDuress(), "246813")
            val owner = requireNotNull(tokens.refreshOwner())
            tokens.prepareRefresh(owner)
            tokens.beginCredentialChange(owner)
            val replacement = NativeRefreshFixtures.pair(generation = 0, sid = NativeRefreshFixtures.OTHER_SID)
            failWrite = true
            unavailable { tokens.publishCredentialPair(owner, replacement) }
            assertTrue(tokens.refreshOwner() == owner)
            assertTrue(tokens.pendingRefreshRequestId() == NativeRefreshFixtures.RID)
            failWrite = false
            val published = tokens.publishCredentialPair(owner, replacement)
            tokens.endCredentialChange(owner, published)
            assertTrue(published)
            val bytes = if (biometric) {
                val blob = requireNotNull(tokens.sealedRefresh())
                val cipher = javax.crypto.Cipher.getInstance("AES/GCM/NoPadding").apply {
                    init(javax.crypto.Cipher.DECRYPT_MODE, wrappingKey, javax.crypto.spec.GCMParameterSpec(128, AppLock.ivOf(blob)))
                }
                AppLock.openV2(cipher, blob).refresh
            } else requireNotNull(PinLock.open("246813", requireNotNull(tokens.pinSealedRefresh())))
            val decoded = CredentialRecord.decode(String(bytes), NativeRefreshFixtures.BASE)
            assertEquals(NativeRefreshFixtures.OTHER_SID, decoded.session_id)
            assertEquals(0L, decoded.refresh_generation)
            assertNull(decoded.access_token)
            assertNull(decoded.pending_request_id)
            assertFalse(tokens.rejectRefresh(owner))
        }
    }

    @Test fun unavailableLockedStoreExposesNoBearer() = runBlocking {
        tokens.save(NativeRefreshFixtures.pair())
        val initial = requireNotNull(tokens.credentialsToSeal(requireNotNull(tokens.refreshOwner())))
        tokens.enablePinLock(PinLock.seal("246813", initial.toByteArray()), PinLock.sealFillerDuress(), "246813")
        val before = tokens.pinSealedRefresh()
        tokens.beforeCredentialRead = { throw IOException("fixture") }
        assertTrue(tokens.loadCredentials() is CredentialLoadState.Unavailable)
        assertNull(tokens.accessBlocking())
        assertNull(tokens.refreshBlocking())
        assertNull(tokens.refreshOwner())
        tokens.beforeCredentialRead = {}
        assertTrue(tokens.pinSealedRefresh() == before)
        assertTrue(tokens.loadCredentials() is CredentialLoadState.Locked)
    }

    @Test fun ambiguousFencedReplacementCannotApplyTheOldDeferredRefusal() = runBlocking {
        tokens.save(NativeRefreshFixtures.pair())
        val initial = requireNotNull(tokens.credentialsToSeal(requireNotNull(tokens.refreshOwner())))
        tokens.enablePinLock(PinLock.seal("246813", initial.toByteArray()), PinLock.sealFillerDuress(), "246813")
        val owner = requireNotNull(tokens.refreshOwner())
        tokens.beginCredentialChange(owner)
        assertFalse(tokens.rejectRefresh(owner, RefreshRefusal.REVOKED))
        crash = true
        unavailable { tokens.publishCredentialPair(owner, NativeRefreshFixtures.pair(generation = 0, sid = NativeRefreshFixtures.OTHER_SID)) }
        tokens.endCredentialChange(owner, false)
        crash = false
        assertTrue(tokens.pinLockEnabled())
        val plaintext = String(requireNotNull(PinLock.open("246813", requireNotNull(tokens.pinSealedRefresh()))))
        tokens.clearMemory()
        tokens.unlockCredentials(plaintext, tokens.beginUnlock(), pin = "246813")
        assertEquals(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
        assertEquals(0L, tokens.refreshOwner()?.refreshGeneration)
    }

    @Test fun replacementRereadsAnAmbiguousSealedSuccessWithoutSpinning() = runBlocking {
        for (alreadyReplaced in listOf(false, true)) {
            tokens.clear(); crash = false
            tokens.save(NativeRefreshFixtures.pair())
            val initial = requireNotNull(tokens.credentialsToSeal(requireNotNull(tokens.refreshOwner())))
            tokens.enablePinLock(PinLock.seal("246813", initial.toByteArray()), PinLock.sealFillerDuress(), "246813")
            val owner = requireNotNull(tokens.refreshOwner())
            val replacement = NativeRefreshFixtures.pair(generation = 0, sid = NativeRefreshFixtures.OTHER_SID)
            if (alreadyReplaced) tokens.beginCredentialChange(owner)
            crash = true
            unavailable {
                if (alreadyReplaced) tokens.publishCredentialPair(owner, replacement)
                else tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(generation = 8))
            }
            crash = false
            if (!alreadyReplaced) tokens.beginCredentialChange(owner)
            val published = kotlinx.coroutines.withTimeout(15_000) { tokens.publishCredentialPair(owner, replacement) }
            tokens.endCredentialChange(owner, published)
            assertTrue(published)
            assertEquals(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
            assertEquals(0L, tokens.refreshOwner()?.refreshGeneration)
        }
    }

    @Test fun identicalReplacementRetryCannotLowerAnAdvancedGeneration() = runBlocking {
        tokens.save(NativeRefreshFixtures.pair())
        val owner = requireNotNull(tokens.refreshOwner())
        tokens.beginCredentialChange(owner)
        val replacement = NativeRefreshFixtures.pair(generation = 0, sid = NativeRefreshFixtures.OTHER_SID)
        assertTrue(tokens.publishCredentialPair(owner, replacement))
        assertTrue(tokens.saveRefreshed(requireNotNull(tokens.refreshOwner()), replacement.copy(refresh_generation = 1)))
        unavailable { tokens.publishCredentialPair(owner, replacement) }
        assertEquals(1L, tokens.refreshOwner()?.refreshGeneration)
        tokens.endCredentialChange(owner, false)
    }

    private suspend fun unavailable(block: suspend () -> Any?) {
        try { block(); fail("expected unavailable") } catch (_: IOException) {}
    }
}
