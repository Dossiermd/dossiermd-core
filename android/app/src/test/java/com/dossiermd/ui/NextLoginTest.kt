package com.dossiermd.ui

import com.dossiermd.data.ApiService
import com.dossiermd.data.CredentialLoadState
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.LoginEndedException
import com.dossiermd.data.OpaqueRegisterFinishIn
import com.dossiermd.data.PasskeyFactorCompleteRequest
import com.dossiermd.data.PendingSignup
import com.dossiermd.data.TokenPair
import com.dossiermd.data.TokenStore
import com.dossiermd.data.VaultKeysOut
import com.dossiermd.security.TnoCrypto
import com.dossiermd.security.VaultCustody
import java.io.IOException
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * Nothing of one login reaches the next one on the same phone: not what a duress unlock leaves
 * stored, and not a sign-in or sign-up answer that lands after another login began.
 * TWIN: iOS NextLoginTests.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class NextLoginTest {
    private lateinit var api: FakeApi
    private lateinit var repo: DossierMDRepository
    private val tokens get() = repo.tokens

    @Before fun setup() {
        api = FakeApi()
        repo = api.repository()
    }

    @After fun stop() {
        runBlocking { tokens.clear() }
        VaultCustody.clearAll()
        api.stop()
    }

    private suspend fun connectEverything(member: String) {
        tokens.saveCgmConnection("sealed-$member", "eu", member, "patient-$member")
        tokens.setCgmSourceId("cgm-source-$member")
        tokens.setCgmBroadcastTarget("family-$member", member)
        tokens.setCgmBroadcastEnabled(true)
        tokens.setCgmLiveEnabled(true)
        tokens.setHealthSourceId("health-source-$member")
        tokens.setLastSync("2026-01-01T00:00:00Z")
        tokens.setHealthFirstSyncStarted(true)
        tokens.setHealthGranted(true)
        tokens.setScreenTimeEnabled(true)
        tokens.setScreenTimeMemberId(member)
        tokens.setWidgetSnapshot("""{"memberId":"$member"}""")
    }

    /** Someone else signs in on this phone, from their own coroutine as the sign-in screen's is. */
    private fun anotherLoginBegins() = runBlocking {
        tokens.save(TokenPair("next-access", "next-refresh"))
        connectEverything("next")
    }

    private suspend fun assertTheNextLoginIsUntouched() {
        assertEquals("next-access", tokens.accessToken())
        assertEquals("next-refresh", tokens.refreshToken())
        assertEquals("sealed-next", tokens.cgmSealedCreds())
        assertEquals("health-source-next", tokens.healthSourceId())
    }

    @Test fun aSignInAfterADuressUnlockInheritsNothing() = runBlocking {
        tokens.save(TokenPair("first-access", "first-refresh"))
        connectEverything("first")
        tokens.setBgWifiOnly(true)
        val device = tokens.deviceIdBlocking()
        tokens.enablePinLock("sealed", "duress")
        tokens.clearMemory(sessionEnding = true)
        // The real PIN must still find the account until someone signs in.
        assertEquals("sealed", tokens.pinSealedRefresh())
        assertTrue(tokens.cgmConnected())

        tokens.save(TokenPair("next-access", "next-refresh"))

        assertEquals("next-access", tokens.accessToken())
        assertFalse(tokens.cgmConnected())
        assertNull(tokens.cgmSealedCreds())
        assertNull(tokens.cgmMemberId())
        assertNull(tokens.cgmPatientId())
        assertNull(tokens.cgmSourceId())
        assertFalse(tokens.cgmLiveEnabled())
        assertFalse(tokens.cgmBroadcastEnabled())
        assertEquals(null to null, tokens.cgmBroadcastTarget())
        assertNull(tokens.healthSourceId())
        assertNull(tokens.lastSync())
        assertFalse(tokens.healthFirstSyncStarted())
        assertFalse(tokens.healthGranted())
        assertFalse(tokens.screenTimeEnabled())
        assertNull(tokens.screenTimeMemberId())
        assertNull(tokens.widgetSnapshot())
        // What describes the phone, not the person, stays.
        assertTrue(tokens.bgWifiOnly())
        assertEquals(device, tokens.deviceIdBlocking())
    }

    @Test fun aSignInAnswerForAnEarlierLoginIsRefused() = runBlocking {
        val login = tokens.loginGeneration()
        anotherLoginBegins()

        val refused = runCatching { tokens.save(TokenPair("late-access", "late-refresh"), login) }

        assertTrue(refused.exceptionOrNull() is LoginEndedException)
        assertTheNextLoginIsUntouched()
    }

    @Test fun aLateSignUpKeepsItsPhraseAndLeavesTheNextLoginAlone() = runBlocking {
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun opaqueRegisterFinish(body: OpaqueRegisterFinishIn): TokenPair {
                anotherLoginBegins()
                return TokenPair("late-access", "late-refresh")
            }
        })
        val step = PendingSignup(
            email = "new@example.test",
            needsCode = false,
            finishIn = OpaqueRegisterFinishIn(
                ceremony_id = "c-1", opaque_record = "r", pub_user_kem = "k", pub_user_sign = "s",
                wrapped_user_keys = "w", pub_vault = "v", pub_vault_private = "vp", wrapped_vk = "wv",
                recovery_wrapped = "rw", kc_std = "a", kc_priv = "b",
            ),
            bundle = TnoCrypto.VaultKeyBundle(familyId = "fam-late", keyEpoch = 1, dkStandard = ByteArray(32) { 7 }),
            recoveryPhrase = "the one-time phrase",
            epoch = null,
        )

        val outcome = repo.finishSignup(step, emailCode = null)

        assertEquals("the one-time phrase", outcome.recoveryPhrase)
        assertTrue(outcome.signInRequired)
        assertNull(outcome.session)
        assertNull(outcome.keyProblem)
        assertFalse(VaultCustody.hasBundle("fam-late"))
        assertTheNextLoginIsUntouched()
    }

    @Test fun aLateSecondStepIsRefused() = runBlocking {
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun passkeyFactorComplete(body: PasskeyFactorCompleteRequest): TokenPair {
                anotherLoginBegins()
                VaultCustody.stashPendingTwofaMuk(ByteArray(32) { 1 }, "challenge")
                return TokenPair("late-access", "late-refresh")
            }
        })
        VaultCustody.stashPendingTwofaMuk(ByteArray(32) { 1 }, "challenge")

        val refused = runCatching { repo.passkeyFactorComplete("challenge", "handle", "{}") }

        assertTrue(refused.exceptionOrNull() is LoginEndedException)
        assertTheNextLoginIsUntouched()
    }

    @Test fun aFailedUnlockGivesUpOnlyItsOwnLogin() = runBlocking {
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun passkeyFactorComplete(body: PasskeyFactorCompleteRequest) =
                TokenPair("late-access", "late-refresh")

            override suspend fun vaultKeys(): VaultKeysOut {
                assertEquals("late-access", tokens.accessToken())
                anotherLoginBegins()
                throw IOException("cut off")
            }
        })
        VaultCustody.stashPendingTwofaMuk(ByteArray(32) { 1 }, "challenge")

        assertTrue(runCatching { repo.passkeyFactorComplete("challenge", "handle", "{}") }.isFailure)

        assertTheNextLoginIsUntouched()
    }

    @Test fun aSecondStepStillReachesTheUnlockAfterItsSaveClearedTheKeys() = runBlocking {
        var asked = false
        var marked = false
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun passkeyFactorComplete(body: PasskeyFactorCompleteRequest) = TokenPair("access", "refresh")

            override suspend fun vaultKeys(): VaultKeysOut {
                asked = true
                marked = repo.zeroKnowledgeAccount()
                throw java.net.ConnectException("cut off")
            }
        })
        VaultCustody.stashPendingTwofaMuk(ByteArray(32) { 1 }, "challenge")

        val failure = runCatching { repo.passkeyFactorComplete("challenge", "handle", "{}") }.exceptionOrNull()

        assertTrue("$failure", asked)
        assertTrue("a session was saved before its password was marked never to be sent", marked)
        assertTrue("$failure", com.dossiermd.data.offline.OfflinePolicy.isUnreachable(failure!!))
        assertFalse(tokens.hasSession())
    }

    @Test fun aSignInCutOffWhileItIsSavedLeavesNoSession() = runBlocking {
        val app = org.robolectric.RuntimeEnvironment.getApplication()
        var round: kotlinx.coroutines.Job? = null
        var cutOff = false
        val store = TokenStore(app, beforeCredentialWrite = { round?.cancel(); cutOff = true })
        val raw = repo.rawApi
        val late = DossierMDRepository(object : ApiService by raw {
            override suspend fun passkeyFactorComplete(body: PasskeyFactorCompleteRequest) = TokenPair("access", "refresh")
        }, store, com.dossiermd.health.HealthConnectManager(app))
        VaultCustody.stashPendingTwofaMuk(ByteArray(32) { 1 }, "challenge")

        round = launch(start = kotlinx.coroutines.CoroutineStart.LAZY) { late.passkeyFactorComplete("challenge", "handle", "{}") }
        round.join()

        assertTrue("the round never reached its save", cutOff)
        assertTrue(round.isCancelled)
        assertFalse(store.hasSession())
    }

    @Test fun aSaveThatFailsAfterItsWriteLeavesNoSession() = runBlocking {
        val app = org.robolectric.RuntimeEnvironment.getApplication()
        val failing = TokenStore(app, afterCredentialWrite = { throw java.io.IOException("fixture") })

        assertTrue(runCatching { failing.save(TokenPair("next-access", "next-refresh")) }.isFailure)

        assertFalse(failing.hasSession())
        assertFalse(TokenStore(app).hasSession())
    }

    /** The stored credential of a sign-in that was given up could not be removed: the session stays
     *  closed, and the next read of the store finishes the removal instead of opening it.
     *  TWIN: iOS testAGivenUpSignInThatCannotBeRemovedNeverOpens. */
    @Test fun aGivenUpSignInThatCannotBeRemovedNeverOpens() = runBlocking {
        val app = org.robolectric.RuntimeEnvironment.getApplication()
        for (failedSave in listOf(false, true)) {
            val store = TokenStore(app, afterCredentialWrite = { if (failedSave) throw IOException("fixture") })
            store.beforeCredentialRemoval = { throw IOException("fixture") }

            if (failedSave) assertTrue(runCatching { store.save(TokenPair("next-access", "next-refresh")) }.isFailure)
            else assertTrue(runCatching { store.clearLogin(store.save(TokenPair("next-access", "next-refresh"))) }.isFailure)
            assertTrue(store.credentialState() is CredentialLoadState.Absent)
            assertTrue(store.loadCredentials() is CredentialLoadState.Absent)
            assertFalse(store.hasSession())
            val restarted = TokenStore(app).also { it.beforeCredentialRemoval = { throw IOException("fixture") } }
            assertTrue("a restart opened it", restarted.loadCredentials() is CredentialLoadState.Absent)

            store.beforeCredentialRemoval = {}
            assertTrue(store.credentialState() is CredentialLoadState.Absent)
            assertTrue(TokenStore(app).loadCredentials() is CredentialLoadState.Absent)
        }
    }

    @Test fun aNewSignInReplacesOneThatCouldNotBeRemoved() = runBlocking {
        tokens.save(TokenPair("first-access", "first-refresh"))
        tokens.beforeCredentialRemoval = { throw IOException("fixture") }
        assertTrue(runCatching { tokens.clear() }.isFailure)

        tokens.save(TokenPair("next-access", "next-refresh"))
        tokens.beforeCredentialRemoval = {}

        assertTrue(tokens.credentialState() is CredentialLoadState.Present)
        assertEquals("next-access", tokens.accessToken())
    }

    /** The app stopped after the new session was stored and before the note about the old one went. */
    /** The ended session could not even be read, so the note names no session: storing the next one renames it. */
    @Test fun aNoteThatNamesNoSessionNeverRemovesTheNextOne() = runBlocking {
        val app = org.robolectric.RuntimeEnvironment.getApplication()
        val note = java.io.File(app.noBackupFilesDir, "session_removal_pending")
        var duringWrite: String? = null
        val store = TokenStore(app, beforeCredentialWrite = { duringWrite = note.takeIf { it.exists() }?.readText() })
        store.save(TokenPair("first-access", "first-refresh"))
        note.writeText("any")

        store.save(TokenPair("next-access", "next-refresh"))

        assertTrue(duringWrite.orEmpty().length > 3)
        assertFalse(note.exists())
    }

    @Test fun aNoteAboutAnEarlierSessionNeverRemovesTheNextOne() = runBlocking {
        val app = org.robolectric.RuntimeEnvironment.getApplication()
        val note = java.io.File(app.noBackupFilesDir, "session_removal_pending")
        val store = TokenStore(app)
        store.save(TokenPair("first-access", "first-refresh"))
        store.beforeCredentialRemoval = { throw IOException("fixture") }
        assertTrue(runCatching { store.clear() }.isFailure)
        val left = note.readText()
        store.save(TokenPair("next-access", "next-refresh"))
        note.writeText(left)

        assertTrue("the load at start failed", TokenStore(app).hasSession())
        note.writeText(left)
        assertTrue(TokenStore(app).loadCredentials() is CredentialLoadState.Present)
        assertFalse(note.exists())
    }

    /** A phone whose clock is wrong learns the server's time in the check before a sign-in; the save
     *  between that and storing the keys must not forget it. */
    @Test fun aNewSignInKeepsWhatTheServerCheckLearnt() = runBlocking {
        val seed = ByteArray(32) { 31 }
        val issuer = TnoCrypto.ed25519PublicKeyFromSeed(seed)
        val epochKey = TnoCrypto.xwingKeygenDerand(seed).publicKey
        val now = System.currentTimeMillis() / 1000
        val window = java.nio.ByteBuffer.allocate(16).putLong(now - 1000).putLong(now + 2600).array()
        val signed = TnoCrypto.concat("dm-grant-epoch-v1|next0001".toByteArray(), window, epochKey)
        val epoch = TnoCrypto.SignedGrantEpochWire(
            kid = "next0001",
            issuedAt = now - 1000,
            expiresAt = now + 2600,
            publicKeyB64u = TnoCrypto.b64uEncode(epochKey),
            issuerPublicKeyB64u = TnoCrypto.b64uEncode(issuer),
            signatureB64u = TnoCrypto.b64uEncode(TnoCrypto.ed25519Sign(seed, signed)),
        )
        try {
            VaultCustody.confirmServerKeyPin("https://next-login.example.test", TnoCrypto.b64uEncode(issuer), null)
            VaultCustody.cacheEpoch(epoch, dateHeader = "Sun, 06 Nov 1994 08:49:37 GMT")
            assertEquals(-900L, VaultCustody.currentClockSkewSecForTest())

            VaultCustody.markZeroKnowledgeAccount(tokens.appContext)

            tokens.save(TokenPair("next-access", "next-refresh"))

            assertTrue(VaultCustody.isZeroKnowledgeAccount(tokens.appContext))
            assertEquals(epoch, VaultCustody.currentEpochForTest())
            assertEquals(-900L, VaultCustody.currentClockSkewSecForTest())
            tokens.clear()
            assertEquals(0L, VaultCustody.currentClockSkewSecForTest())
            assertFalse(VaultCustody.isZeroKnowledgeAccount(tokens.appContext))
        } finally {
            VaultCustody.resetPinsForTest()
        }
    }

    @Test fun keysAreStoredOnlyWhileTheirLoginLasts() = runBlocking {
        val login = tokens.save(TokenPair("first-access", "first-refresh"))
        assertEquals(1, tokens.whileLogin(login) { 1 })
        tokens.clear()

        val refused = runCatching { tokens.whileLogin(login) { throw AssertionError("stored") } }

        assertTrue(refused.exceptionOrNull() is LoginEndedException)
    }
}
