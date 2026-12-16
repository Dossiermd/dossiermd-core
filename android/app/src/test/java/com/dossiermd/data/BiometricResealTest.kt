package com.dossiermd.data

import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.util.ReflectionHelpers

/**
 * The biometric half of the reseal rule. The biometric Keystore key wants a fresh
 * BiometricPrompt for every use, so a refresh in lock mode rotated only the in-memory token: the
 * blob kept the arming day's token (30-day `exp`) and a password change revoked it outright, and
 * the next unlock signed out and wiped the offline vault and the unsent queue.
 *
 * The v2 envelope (see [AppLockEnvelopeTest]) lets the unlock hand the data key K over; TokenStore
 * holds it beside the live tokens, for that unlock's generation only, and every lock-mode publish
 * re-seals under it with no prompt. A plain AES-GCM cipher stands in for the Keystore's.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class BiometricResealTest {
    private val tokens = TokenStore(RuntimeEnvironment.getApplication())
    private val keystoreKey = SecretKeySpec(ByteArray(32) { 5 }, "AES")
    // TWIN: Swift TokenRefreshOwnershipTests biometric cases; opaque plaintext.
    private val dayOne = "sealed.day-one.refresh"
    private val rotated = "rotated.fresh.refresh"

    // The session store is one DataStore per process, so clearing through any instance wipes it.
    @After fun cleanup() { runBlocking { tokens.clear() } }

    private fun keystoreEncrypt(): Cipher =
        Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.ENCRYPT_MODE, keystoreKey) }

    private fun keystoreDecrypt(blob: String): Cipher =
        Cipher.getInstance("AES/GCM/NoPadding").apply {
            init(Cipher.DECRYPT_MODE, keystoreKey, GCMParameterSpec(128, AppLock.ivOf(blob)))
        }

    /** What the next biometric unlock would get out of the blob on disk. */
    private suspend fun sealedPlaintext(store: TokenStore = tokens): String? =
        store.sealedRefresh()?.let { CredentialRecord.decodeUnlocked(String(AppLock.openV2(keystoreDecrypt(it), it).refresh), ApiEnvironment.baseUrl).refresh_token }

    /** Arm the v2 lock the way MainViewModel.enableBiometric does. */
    private suspend fun armV2(store: TokenStore = tokens, refresh: String = dayOne) {
        store.setMemoryTokens("day-one-access", refresh)
        val initial = requireNotNull(store.credentialsToSeal(requireNotNull(store.refreshOwner())))
        val sealed = AppLock.sealV2(keystoreEncrypt(), initial.toByteArray())
        store.enableBiometric(sealed.blob, sealed.dataKey)
    }

    private suspend fun refreshSucceeds(store: TokenStore = tokens, fresh: String = rotated, access: String = "fresh-access") {
        val owner = requireNotNull(store.refreshOwner())
        assertTrue(store.saveRefreshed(owner, TokenPair(access, fresh)))
    }

    private fun heldKeyBytes(store: TokenStore = tokens): ByteArray? =
        ReflectionHelpers.getField<Any?>(store, "heldKey")?.let { ReflectionHelpers.getField<ByteArray>(it, "bytes") }

    @Test fun aRotationWhileUnlockedReSealsUnderTheHeldKey() = runBlocking {
        armV2()
        val wrapBefore = requireNotNull(tokens.sealedRefresh()).split(":").take(3)

        refreshSucceeds()

        assertEquals("the biometric blob still holds the arming day's token", rotated, sealedPlaintext())
        assertEquals("the Keystore wrap changed, which would need a prompt", wrapBefore, requireNotNull(tokens.sealedRefresh()).split(":").take(3))
        // And it is the unlock that re-arms the re-seal: lock, then open the blob as the prompt would.
        tokens.clearMemory()
        val blob = requireNotNull(tokens.sealedRefresh())
        val opened = AppLock.openV2(keystoreDecrypt(blob), blob)
        tokens.unlockCredentials(String(opened.refresh), tokens.beginUnlock(), biometricKey = opened.dataKey)
        refreshSucceeds(fresh = "rotated.again.refresh")
        assertEquals("rotated.again.refresh", sealedPlaintext())
    }

    @Test fun aLockDropsAndZeroesTheHeldKey() = runBlocking {
        armV2()
        val held = requireNotNull(heldKeyBytes()) { "arming the lock did not hold its data key" }

        tokens.clearMemory()

        assertNull("the data key outlived the lock", ReflectionHelpers.getField<Any?>(tokens, "heldKey"))
        assertTrue("the dropped data key was left in memory", held.all { it == 0.toByte() })
        // A new unlock with no key hands nothing over, so a rotation leaves the blob alone.
        tokens.setMemoryTokens(null, dayOne)
        unavailable { refreshSucceeds() }
        assertEquals(dayOne, sealedPlaintext())
    }

    /** A sign-out during off-lock sealing wins the CAS and removes the blob. */
    @Test fun aSignOutDuringAPublishWritesNoBlob() = runBlocking {
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        val store = TokenStore(
            RuntimeEnvironment.getApplication(),
            biometricResealer = { k, current, refresh ->
                entered.countDown()
                release.await(10, TimeUnit.SECONDS)
                AppLock.resealV2(k, current, refresh.toByteArray())
            },
        )
        armV2(store)
        val owner = requireNotNull(store.refreshOwner())

        val publish = async(Dispatchers.IO) { store.saveRefreshed(owner, TokenPair("fresh-access", rotated)) }
        assertTrue("a lock-mode publish never re-sealed", entered.await(10, TimeUnit.SECONDS))
        val signOut = async(Dispatchers.IO) { store.clear() }
        release.countDown()
        publish.await()
        signOut.await()

        assertNull("a sealed refresh token outlived the sign-out", store.sealedRefresh())
        assertFalse(store.biometricEnabled())
        assertNull(ReflectionHelpers.getField<Any?>(store, "heldKey"))
    }

    /** A v1 blob (armed before the envelope) migrates after its unlock's one extra prompt. The
     *  token may have rotated between the unlock and that prompt, so the CURRENT one is sealed. */
    @Test fun upgradeBiometricBlobReplacesV1AndHoldsTheKey() = runBlocking {
        val v1 = AppLock.seal(keystoreEncrypt(), dayOne.toByteArray())
        tokens.setMemoryTokens("day-one-access", dayOne)
        tokens.enableBiometric(v1)
        tokens.clearMemory()
        tokens.setMemoryTokens(null, dayOne) // the v1 unlock: no key to hold
        unavailable { refreshSucceeds() }
        assertFalse(tokens.rotationReady(requireNotNull(tokens.refreshOwner())))
        assertEquals("a v1 blob cannot be re-sealed without a prompt", v1, tokens.sealedRefresh())

        val sealed = AppLock.sealV2(keystoreEncrypt(), dayOne.toByteArray())
        assertTrue(tokens.upgradeBiometricBlob(v1, sealed.blob, sealed.dataKey))

        assertTrue(AppLock.isV2(requireNotNull(tokens.sealedRefresh())))
        assertEquals("the migration changed its predecessor", dayOne, sealedPlaintext())
        assertNotNull("the migration did not hold its data key", heldKeyBytes())
        refreshSucceeds(fresh = "rotated.again.refresh")
        assertEquals("rotated.again.refresh", sealedPlaintext())
    }

    /** A re-arm, a sign-out or another migration that changed the blob meanwhile wins. */
    @Test fun upgradeRefusesWhenTheBlobChanged() = runBlocking {
        val v1 = AppLock.seal(keystoreEncrypt(), dayOne.toByteArray())
        tokens.setMemoryTokens("day-one-access", dayOne)
        tokens.enableBiometric(v1)
        val sealed = AppLock.sealV2(keystoreEncrypt(), dayOne.toByteArray())

        assertFalse(tokens.upgradeBiometricBlob("c29tZQ==:b3RoZXI=", sealed.blob, sealed.dataKey))

        assertEquals(v1, tokens.sealedRefresh())
        assertNull(ReflectionHelpers.getField<Any?>(tokens, "heldKey"))
    }

    /** A password change revokes the sealed token. Its pair publishes through
     *  saveRefreshed like any rotation, so the blob follows it and the next unlock still works. */
    @Test fun aBiometricLockedPasswordChangeSurvivesLockAndUnlock() = runBlocking {
        armV2()

        refreshSucceeds(fresh = "post.change.refresh", access = "post.change.access")
        tokens.clearMemory()

        val blob = requireNotNull(tokens.sealedRefresh())
        val opened = AppLock.openV2(keystoreDecrypt(blob), blob)
        assertEquals("the next unlock would present a revoked token", "post.change.refresh", CredentialRecord.decode(String(opened.refresh), ApiEnvironment.baseUrl).refresh_token)
        tokens.unlockCredentials(String(opened.refresh), tokens.beginUnlock(), biometricKey = opened.dataKey)
        assertEquals("post.change.refresh", tokens.refreshToken())
    }
    @Test fun biometricSealFailurePreventsPublication() = runBlocking {
        val store = TokenStore(RuntimeEnvironment.getApplication(), biometricResealer = { _, _, _ -> null })
        armV2(store)
        val owner = requireNotNull(store.refreshOwner())
        val before = store.sealedRefresh()
        unavailable { store.saveRefreshed(owner, TokenPair("fresh-access", rotated)) }
        assertTrue(before == store.sealedRefresh())
        assertTrue(owner == store.refreshOwner())
    }

    private suspend fun unavailable(block: suspend () -> Unit) {
        try { block(); org.junit.Assert.fail("missing sealer published") } catch (_: java.io.IOException) {}
    }

}
