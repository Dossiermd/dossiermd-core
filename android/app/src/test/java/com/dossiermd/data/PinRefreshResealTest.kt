package com.dossiermd.data

import com.dossiermd.health.HealthConnectManager
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.util.ReflectionHelpers
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * Android half of the PIN reseal twin. The refresh token an app lock seals is not a permanent credential:
 * the server never retires an old refresh JWT, but each one carries its own `exp`
 * (`refresh_token_ttl_seconds`, 30 days — app/config.py, app/security/tokens.py). A refresh in lock
 * mode rotated only the in-memory copy, so the blob kept the token from the day the lock was
 * armed, and 30 days later every unlock got DossierMD's JSON 401 — REJECTED — and the sign-out
 * wiped the offline vault and the unsent queue, online or not.
 *
 * The PIN lock can re-seal without asking for anything: the PIN just typed IS the key. The PIN is
 * held for the whole unlocked session and every refresh that publishes re-seals,
 * whichever path that is: the unlock's own, the recovery loop's when the unlock's refresh missed
 * its deadline and the app opened from the vault, or any later one. The biometric lock re-seals
 * too, but through its own held data key (the v2 envelope, [AppLock.resealV2], pinned by
 * BiometricResealTest), never through this PIN path; the last test pins that, and that a v1 blob
 * (no data key) is never re-sealed here.
 *
 * Robolectric only because [TokenStore] takes a Context.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class PinRefreshResealTest {
    private var credentialBase = ApiEnvironment.baseUrl
    private val tokens = TokenStore(RuntimeEnvironment.getApplication(), apiBase = { credentialBase })
    private val pin = "246813"
    private val duressPin = "135792"
    // Opaque legacy values; no JWT parsing. TWIN: iOS PinRefreshResealTests.swift.
    private val sealedDayOne = "sealed.day-one.refresh"
    private val rotated = "rotated.fresh.refresh"

    // The session store is one DataStore per process, so clearing through any instance wipes it.
    @After fun cleanup() { runBlocking { tokens.clear() } }

    /** Arm the PIN lock, then lock and unlock: the real PIN opened the blob, so memory holds the
     *  sealed refresh token and no access token, exactly as `unlockWithPin` leaves it. */
    private suspend fun armThenUnlock(store: TokenStore = tokens) {
        store.setMemoryTokens("day-one-access", sealedDayOne)
        val initial = requireNotNull(store.credentialsToSeal(requireNotNull(store.refreshOwner())))
        store.enablePinLock(PinLock.seal(pin, initial.toByteArray()), PinLock.sealDuress(duressPin))
        store.clearMemory()
        store.unlockCredentials(initial, store.beginUnlock(), pin = pin)
    }

    /** A refresh answered: DossierMD rotated the refresh token. */
    private suspend fun refreshSucceeds(store: TokenStore = tokens, fresh: String = rotated) {
        val owner = requireNotNull(store.refreshOwner())
        assertTrue(store.saveRefreshed(owner, TokenPair("fresh-access", fresh)))
    }

    private suspend fun sealedPlaintext(withPin: String = pin): String? =
        tokens.pinSealedRefresh()?.let { PinLock.open(withPin, it) }?.let {
            CredentialRecord.decodeUnlocked(String(it), credentialBase).refresh_token
        }

    // TWIN: PinRefreshResealTests.testRetryOfPendingRefreshKeepsTheCanonicalSeal.
    @Test fun retryOfPendingRefreshKeepsTheCanonicalSeal() = runBlocking {
        armThenUnlock()
        val owner = requireNotNull(tokens.refreshOwner())
        fun decoded() = CredentialRecord.decodeUnlocked(String(requireNotNull(PinLock.open(pin,
            runBlocking { requireNotNull(tokens.pinSealedRefresh()) }))), credentialBase)
        val predecessor = decoded()
        val first = requireNotNull(tokens.prepareRefresh(owner))
        assertEquals(predecessor.copy(pending_request_id = first.request.request_id), decoded())
        val sealed = tokens.pinSealedRefresh()
        val bytes = NativeRefreshFixtures.credentialBytes(tokens)
        assertEquals(sealedDayOne, sealedPlaintext())
        assertNull(tokens.accessToken())
        val retry = requireNotNull(tokens.prepareRefresh(owner))
        assertEquals(first.request, retry.request)
        assertEquals("An unchanged pending operation must not re-seal", sealed, tokens.pinSealedRefresh())
        assertTrue(NativeRefreshFixtures.credentialBytes(tokens).contentEquals(bytes))
        assertEquals(sealedDayOne, sealedPlaintext())
        assertNull(tokens.accessToken())
    }

    @Test fun anOnlinePinUnlockReSealsTheRotatedRefreshToken() = runBlocking {
        armThenUnlock()
        refreshSucceeds()

        val resealed = tokens.resealPinRefresh(pin)

        assertEquals(
            "the PIN lock still holds the token sealed the day it was armed, which expires 30 days later",
            rotated,
            sealedPlaintext(),
        )
        assertTrue(resealed)
        // Duress is untouched: the duress PIN still opens the decoy, the real PIN the real session.
        val duress = requireNotNull(tokens.pinDuressBlob())
        assertEquals(PinLock.Result.DURESS, PinLock.classify(duressPin, requireNotNull(tokens.pinSealedRefresh()), duress).first)
        assertEquals(PinLock.Result.REAL, PinLock.classify(pin, requireNotNull(tokens.pinSealedRefresh()), duress).first)
        // Nothing about the live session moved.
        assertEquals("fresh-access", tokens.accessToken())
        assertEquals(rotated, tokens.refreshToken())
    }

    /** An unlock that opened offline minted nothing, so there is nothing newer to seal yet. */
    @Test fun anUnlockWhoseRefreshDidNotAnswerLeavesTheSealedTokenAlone() = runBlocking {
        armThenUnlock()

        assertFalse(tokens.resealPinRefresh(pin))
        assertEquals(sealedDayOne, sealedPlaintext())
    }

    /**
     * The slow unlock. The unlock's refresh missed its 4 s deadline, so the
     * app opened from the vault and the access token came later, from the recovery loop, by which
     * time the unlock had nothing left to re-seal with. A user whose server always answers
     * /auth/refresh in more than 4 s never re-sealed at all. The PIN the unlock hands over is now
     * held until that later mint, and re-seals there.
     */
    @Test fun aPinHandedOverBeforeTheMintReSealsWhenTheMintLands() = runBlocking {
        armThenUnlock()
        assertFalse(tokens.resealPinRefresh(pin))
        assertEquals(sealedDayOne, sealedPlaintext())

        refreshSucceeds()

        assertEquals("the recovery's mint did not re-seal the PIN lock", rotated, sealedPlaintext())
    }

    /** The same, end to end through the repository's own refreshAccess: the unlock's refresh answers
     *  only after the unlock stopped waiting, and the recovery loop's answers in time. */
    @Test fun aSlowUnlockRefreshReSealsAtTheRecoveryLoopsRefresh() {
        val server = MockWebServer()
        credentialBase = server.url("/").toString()
        try {
            val service = Retrofit.Builder()
                .baseUrl(server.url("/"))
                .addConverterFactory(GsonConverterFactory.create(AppGson))
                .build()
                .create(ApiService::class.java)
            val repo = DossierMDRepository(service, tokens, HealthConnectManager(RuntimeEnvironment.getApplication()),
                refreshClients = Network.build(tokens, server.url("/").toString()))
            val answer = """{"access_token":"fresh-access","refresh_token":"$rotated","token_type":"bearer"}"""
            runBlocking { armThenUnlock() }

            // The unlock's refresh: DossierMD answers, but only after the unlock gave up on it.
            server.enqueue(
                MockResponse().setHeadersDelay(2, TimeUnit.SECONDS)
                    .setHeader("Content-Type", "application/json").setBody(answer),
            )
            assertEquals(DossierMDRepository.RefreshOutcome.OFFLINE, runBlocking { repo.refreshAccess(deadlineMs = 300) })
            // The unlock opened from the vault and hands its PIN over.
            assertFalse(runBlocking { tokens.resealPinRefresh(pin) })

            // The recovery loop's refresh answers in time.
            server.enqueue(MockResponse().setHeader("Content-Type", "application/json").setBody(answer))
            assertEquals(DossierMDRepository.RefreshOutcome.OK, runBlocking { repo.refreshAccess(deadlineMs = 5_000) })

            assertEquals("the recovery's refresh did not re-seal the PIN lock", rotated, runBlocking { sealedPlaintext() })
        } finally {
            server.shutdown()
        }
    }

    /** the PIN is held for the whole unlocked session, so every rotation reaches the
     *  blob, including a password change's. Held for one re-seal only, a session that stayed
     *  unlocked past the first token's 30 days still failed its next unlock. The lock drops it. */
    @Test fun theHeldPinOutlivesItsFirstReSealUntilTheLock() = runBlocking {
        armThenUnlock()
        tokens.resealPinRefresh(pin)
        refreshSucceeds()

        refreshSucceeds(fresh = "rotated.again.refresh")

        assertEquals("the second rotation was never sealed", "rotated.again.refresh", sealedPlaintext())
        tokens.clearMemory()
        tokens.setMemoryTokens(null, "rotated.again.refresh")
        unavailable { refreshSucceeds(fresh = "rotated.third.refresh") }
        assertEquals("a PIN outlived the lock", "rotated.again.refresh", sealedPlaintext())
    }

    /** Arming the lock hands the PIN just chosen over, so a session that is never locked still
     *  seals its rotations: otherwise the blob kept the arming day's token until the first unlock. */
    @Test fun enablingThePinLockHoldsThePinForTheSession() = runBlocking {
        tokens.setMemoryTokens("day-one-access", sealedDayOne)
        tokens.enablePinLock(PinLock.seal(pin, sealedDayOne.toByteArray()), PinLock.sealDuress(duressPin), pin)

        refreshSucceeds()

        assertEquals("arming the lock did not hold its PIN", rotated, sealedPlaintext())
    }

    /** A held PIN that no longer opens the real blob can never re-seal, so it is not kept around. */
    @Test fun aWrongHeldPinIsDropped() = runBlocking {
        armThenUnlock()
        assertFalse(tokens.resealPinRefresh("000000"))

        unavailable { refreshSucceeds() }

        assertNull("a PIN that cannot open the blob stayed held", ReflectionHelpers.getField<Any?>(tokens, "heldPin"))
        assertEquals(sealedDayOne, sealedPlaintext())
    }

    /** With the PIN held all session, the unlock's re-seal and the next rotation's can overlap. The
     *  older one writing last put the older token back, sealed until the next refresh. */
    @Test fun aStaleReSealNeverOverwritesTheNewerRotation() = runBlocking {
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        val store = TokenStore(RuntimeEnvironment.getApplication()) { p, current, plaintext ->
            if (CredentialRecord.decode(plaintext, ApiEnvironment.baseUrl).refresh_token == rotated) {
                entered.countDown(); release.await(10, TimeUnit.SECONDS)
            }
            if (PinLock.open(p, current) == null) null else PinLock.seal(p, plaintext.toByteArray())
        }
        armThenUnlock(store)
        val owner = requireNotNull(store.refreshOwner())
        val older = async(Dispatchers.IO) { store.saveRefreshed(owner, TokenPair("older-access", rotated)) }
        assertTrue(entered.await(10, TimeUnit.SECONDS))
        assertTrue(store.saveRefreshed(owner, TokenPair("newer-access", "rotated.again.refresh")))
        release.countDown()
        assertFalse(older.await())
        assertEquals("rotated.again.refresh", sealedPlaintext())
    }

    /** A PIN held by one unlock never reaches the next one: a lock, a sign-out or a new unlock drops it. */
    @Test fun aHeldPinDiesWithTheUnlockThatHandedItOver() = runBlocking {
        armThenUnlock()
        tokens.resealPinRefresh(pin)
        tokens.clearMemory()
        tokens.setMemoryTokens(null, sealedDayOne)

        unavailable { refreshSucceeds() }

        assertEquals(sealedDayOne, sealedPlaintext())
    }

    /** Turning the PIN lock off ends every re-seal it could have made, so the PIN goes with it
     *  rather than staying reachable in the singleton until the process dies. */
    @Test fun turningThePinLockOffDropsAHeldPin() = runBlocking {
        armThenUnlock()
        assertFalse(tokens.resealPinRefresh(pin))

        assertTrue(tokens.disablePinLock())

        assertNull("the PIN outlived the lock it was held for", ReflectionHelpers.getField<Any?>(tokens, "heldPin"))
    }

    /** Cancellation before durable publication preserves the staged predecessor operation. */
    @Test fun aCancelledPublicationKeepsThePendingPredecessor() = runBlocking {
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        val sealed = CountDownLatch(1)
        val store = TokenStore(RuntimeEnvironment.getApplication()) { p, _, refresh ->
            if (CredentialRecord.decode(refresh, ApiEnvironment.baseUrl).refresh_token == rotated) {
                entered.countDown()
                release.await(10, TimeUnit.SECONDS)
            }
            PinLock.seal(p, refresh.toByteArray()).also {
                if (CredentialRecord.decode(refresh, ApiEnvironment.baseUrl).refresh_token == rotated) sealed.countDown()
            }
        }
        armThenUnlock(store)
        assertFalse(store.resealPinRefresh(pin))
        val owner = requireNotNull(store.refreshOwner())
        store.prepareRefresh(owner)
        val pending = store.pendingRefreshRequestId()

        val recovery = launch(Dispatchers.IO) { store.saveRefreshed(owner, TokenPair("fresh-access", rotated)) }
        assertTrue("the re-seal never reached its PBKDF2", entered.await(10, TimeUnit.SECONDS))
        recovery.cancel()
        release.countDown()
        withTimeout(10_000) { recovery.join() }
        assertTrue("the already-started seal did not finish", sealed.await(10, TimeUnit.SECONDS))

        assertEquals("a cancelled publication changed the predecessor", sealedDayOne, sealedPlaintext())
        assertEquals(sealedDayOne, store.refreshToken())
        assertTrue(store.pendingRefreshRequestId() == pending)
        val restarted = TokenStore(RuntimeEnvironment.getApplication())
        restarted.loadFlags()
        val plaintext = String(requireNotNull(PinLock.open(pin, requireNotNull(restarted.pinSealedRefresh()))))
        restarted.unlockCredentials(plaintext, restarted.beginUnlock(), pin = pin)
        assertTrue(restarted.pendingRefreshRequestId() == pending)
        assertEquals(sealedDayOne, restarted.refreshToken())
    }

    /** Sealing the real session under the duress PIN would break the decoy, and under a wrong PIN
     *  would lock the user out of their own account. Only the PIN that opens the real blob may,
     *  whether it is handed over before the mint or after it. */
    @Test fun aDuressOrWrongPinCanNeverReKeyTheRealSession() = runBlocking {
        armThenUnlock()
        assertFalse(tokens.resealPinRefresh(duressPin))
        unavailable { refreshSucceeds() }

        assertFalse(tokens.resealPinRefresh(duressPin))
        assertFalse(tokens.resealPinRefresh("000000"))
        assertEquals(sealedDayOne, sealedPlaintext())
        assertNull(sealedPlaintext(withPin = duressPin))
    }

    /** A sign-out that lands first must not be undone by a late re-seal writing the blob back. */
    @Test fun aReSealAfterSignOutWritesNothing() = runBlocking {
        armThenUnlock()
        refreshSucceeds()
        tokens.clear()

        assertFalse(tokens.resealPinRefresh(pin))
        assertNull(tokens.pinSealedRefresh())
        assertFalse(tokens.pinLockEnabled())
    }

    private suspend fun unavailable(block: suspend () -> Unit) {
        try { block(); org.junit.Assert.fail("missing sealer published") } catch (_: java.io.IOException) {}
    }

    @Test fun pinSealFailurePreventsPublication() = runBlocking {
        val store = TokenStore(RuntimeEnvironment.getApplication(), pinResealer = { _, _, _ -> null })
        armThenUnlock(store)
        val owner = requireNotNull(store.refreshOwner())
        val before = store.pinSealedRefresh()
        unavailable { store.saveRefreshed(owner, TokenPair("fresh-access", rotated)) }
        assertTrue(before == store.pinSealedRefresh())
        assertTrue(owner == store.refreshOwner())
    }

    // --- The compare-and-swap. A sign-out, a lock or turning the lock off can
    // land while the re-seal's two PBKDF2 derivations run, outside the session lock. Each of these
    // parks the re-seal inside that window, lands one of them, then lets the re-seal finish.

    /** Runs [interfere] while a re-seal is parked between its snapshot and its write, and returns
     *  what the re-seal reported. */
    private suspend fun reSealRacing(interfere: suspend (TokenStore) -> Unit): Boolean = coroutineScope {
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        val store = TokenStore(RuntimeEnvironment.getApplication()) { p, _, refresh ->
            entered.countDown()
            release.await(10, TimeUnit.SECONDS)
            PinLock.seal(p, refresh.toByteArray())
        }
        armThenUnlock(store)
        val owner = requireNotNull(store.refreshOwner())
        val reseal = async(Dispatchers.IO) { store.saveRefreshed(owner, TokenPair("fresh-access", rotated)) }
        assertTrue("the re-seal never reached its PBKDF2", entered.await(10, TimeUnit.SECONDS))
        interfere(store)
        release.countDown()
        reseal.await()
    }

    /** Without it, the late write re-created `enc_refresh_pin` after sign-out: a refresh token
     *  sealed under a 4–6 digit PIN, left on disk for an offline brute force. */
    @Test fun aSignOutDuringTheReSealLeavesNoSealedTokenBehind() = runBlocking {
        assertFalse("the re-seal wrote after the sign-out", reSealRacing { it.clear() })
        assertNull(tokens.pinSealedRefresh())
        assertFalse(tokens.pinLockEnabled())
    }

    @Test fun turningThePinLockOffDuringTheReSealLeavesNoSealedTokenBehind() = runBlocking {
        assertFalse("the re-seal wrote after the lock was turned off", reSealRacing { assertTrue(it.disablePinLock()) })
        assertNull(tokens.pinSealedRefresh())
        assertFalse(tokens.pinLockEnabled())
    }

    @Test fun aLockDuringTheReSealWins() = runBlocking {
        assertFalse("the re-seal wrote after the lock engaged", reSealRacing { it.clearMemory() })
        assertEquals(sealedDayOne, sealedPlaintext())
    }

    /** The biometric lock re-seals through its own held data key (v2 envelope, BiometricResealTest),
     *  never through the PIN path: a PIN re-seal must leave the biometric blob alone. The blob here
     *  is a v1 `iv:ct`, which has no data key, so nothing re-seals it until its one-time migration
     *  prompt. */
    @Test fun theBiometricLockIsNeverReSealedThroughThePinPath() = runBlocking {
        tokens.setMemoryTokens("day-one-access", sealedDayOne)
        tokens.enableBiometric("aXY=:Y3Q=")
        tokens.clearMemory()
        tokens.setMemoryTokens(null, sealedDayOne)
        assertFalse(tokens.resealPinRefresh(pin))
        unavailable { refreshSucceeds() }

        assertFalse(tokens.resealPinRefresh(pin))
        assertEquals("aXY=:Y3Q=", tokens.sealedRefresh())
        assertNull(tokens.pinSealedRefresh())
    }
}
