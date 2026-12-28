package com.dossiermd.data

import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.UnsentWorkNotKeptException
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.ui.AuthState
import com.dossiermd.ui.PendingTrackData
import com.dossiermd.ui.PendingTrackStore
import com.dossiermd.ui.WorkoutDraftData
import com.dossiermd.ui.WorkoutDraftStore
import com.dossiermd.ui.ControlledResponse
import com.dossiermd.ui.FAMILY_ID
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.onOpaqueSignIn
import com.dossiermd.ui.resetOpaqueSignIn
import com.dossiermd.ui.SESSION_EXPIRED
import com.dossiermd.ui.SESSION_EXPIRED_KEEPS_ENTRIES
import com.dossiermd.ui.runSessionIo
import com.dossiermd.ui.testSession
import com.dossiermd.ui.testViewModel
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.google.gson.Gson
import android.os.Looper
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import okhttp3.Authenticator
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.mockwebserver.MockResponse
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import kotlinx.coroutines.flow.first
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowLooper
import org.robolectric.util.ReflectionHelpers

/**
 * A session DossierMD refused as `refresh_expired` keeps the offline snapshot and
 * the unsent queue for the SAME user's next sign-in. Every other refusal still wipes, and a different
 * user signing in wipes the held data.
 *
 * The refusal comes through the real OkHttp authenticator (reached by reflection, as
 * TokenRefreshOwnershipTest does) with the repository's own rejection cleanup wired to it, so these
 * pin what the app does, not what the store alone does.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class HeldVaultTest {
    @get:Rule val sessionHarnessCleanup = com.dossiermd.ui.SessionHarnessCleanupRule()
    @get:Rule val tmp = TemporaryFolder()
    @get:Rule val compose = createComposeRule()

    private val key = SecretKeySpec(ByteArray(32) { (it * 3).toByte() }, "AES")
    private val me = testSession().me
    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    private lateinit var repo: DossierMDRepository
    private var replays = 0
    private val keyGate = KeyGate()

    private val entry = OfflineQueue.PendingWrite(
        idempotencyKey = "held-key-1",
        kind = "measurement",
        familyId = FAMILY_ID,
        pathSuffix = "measurements",
        bodyJson = """{"member_id":"mem-1","metric_type":"weight","value":71}""",
        capturedAtEpochMs = 1_788_851_100_000L,
    )

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi()
            .on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("feature-flags", "{}")
            .on("families/$FAMILY_ID/usage", """{"members_used":1,"users_used":1}""")
            // The app signs in with OPAQUE and never posts to the legacy auth/login.
            .onOpaqueSignIn("fixture-password", """{"access_token":"access-2","refresh_token":"refresh-2","token_type":"bearer"}""")
        // Gated at the blob's key fetch: the vault data key's since F1 (the Keystore-key provider
        // now runs once per unwrap, and the setup's write has already unwrapped it).
        vault = OfflineVault(tmp.root) { key }.also { it.dataKey.onUse = { keyGate.pass() } }
        repo = api.repository(vault)
        repo.scheduleSessionReplay = { replays++ }
        // Signed in as user-1, with a snapshot and one entry still waiting to be sent.
        runBlocking { repo.tokens.save(TokenPair("access-1", "refresh-1")) }
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.ME, Gson().toJson(me))
        runBlocking { vault.queue("user-1").enqueue(entry) }
    }

    @After fun teardown() {
        keyGate.open()
        try { sessionHarnessCleanup.close() } finally {
            OfflineState.markOnline()
            resetOpaqueSignIn()
            runBlocking { com.dossiermd.ui.LocalPhi.clearAll(app) }
            PendingTrackStore.key = TrackKey::get
            if (::api.isInitialized) api.stop()
        }
    }

    // --- refresh_expired keeps it -------------------------------------------------------------

    @Test fun anExpiredRefreshKeepsTheQueueForTheSameUser() {
        refreshRefusedAs("refresh_expired")

        assertNull("the refused session's tokens must go", runBlocking { repo.tokens.refreshToken() })
        assertEquals("user-1", vault.heldUser())
        assertTrue("the unsent queue was deleted", queueFile("user-1").exists())
        assertNull("held data must not be the active scope", vault.activeScope())

        api.on("me", Gson().toJson(me))
        runSessionIo { repo.login("robert@example.com", "fixture-password") }

        assertEquals(1, runBlocking { repo.offlineQueue()?.snapshot()?.size ?: 0 })
        assertEquals(entry, runBlocking { repo.offlineQueue()?.snapshot()?.single() })
        assertNull("the claimed hold is gone", vault.heldUser())
        assertEquals("user-1" to FAMILY_ID, vault.activeScope())
        assertEquals("the replay was not asked to send the held entry", 1, replays)
    }

    @Test fun aDifferentUserSigningInWipesTheHeldQueue() {
        refreshRefusedAs("refresh_expired")
        assertEquals("user-1", vault.heldUser())

        api.on("me", Gson().toJson(me.copy(id = "user-2", email = "maya@example.com")))
        runSessionIo { repo.login("maya@example.com", "fixture-password") }

        assertFalse("another account's snapshot survived a different sign-in", File(tmp.root, "user-1").exists())
        assertTrue(runBlocking { OfflineQueue(tmp.root, { key }, "user-1").snapshot() }.isEmpty())
        assertNull(vault.heldUser())
        assertEquals("nothing of user-1 is replayed for user-2", 0, replays)
    }

    private val draft = WorkoutDraftData(familyId = FAMILY_ID, memberId = "mem-1", day = "2026-12-20",
        title = "Leg day", ownerUserId = "user-1")
    private val route = PendingTrackData(points = listOf(RoutePoint(lat = 47.0, lng = 8.0), RoutePoint(lat = 47.1, lng = 8.1)),
        startMs = 1_788_851_100_000L, endedAt = "2026-09-08T09:00:00Z", memberId = "mem-1")
    private val app get() = org.robolectric.RuntimeEnvironment.getApplication()

    private fun leaveWorkUnsaved() = runBlocking {
        PendingTrackStore.key = { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        WorkoutDraftStore.save(app, WorkoutDraftStore.toJson(draft))
        PendingTrackStore.save(app, route)
    }

    /** A workout being typed in and a recorded route are entries the person has not sent either: the
     *  sign-in form says those are kept. TWIN: iOS testAnExpiredRefreshKeepsTheWorkoutDraftForTheSameUser. */
    @Test fun anExpiredRefreshKeepsTheWorkoutDraftAndTheRouteForTheSameUser() {
        leaveWorkUnsaved()
        refreshRefusedAs("refresh_expired")

        assertNull("the signed-out phone still held the draft", runBlocking { WorkoutDraftStore.load(app) })
        assertNull(runBlocking { PendingTrackStore.load(app) })

        api.on("me", Gson().toJson(me))
        runSessionIo { repo.login("robert@example.com", "fixture-password") }

        assertEquals(draft, runBlocking { WorkoutDraftStore.load(app) })
        assertEquals(route, runBlocking { PendingTrackStore.load(app) })
        assertFalse(vault.hasSnapshot("user-1", VaultDatasets.UNSENT_WORK, VaultDatasets.WORKOUT_DRAFT))
        assertFalse(vault.hasSnapshot("user-1", VaultDatasets.UNSENT_WORK, VaultDatasets.PENDING_TRACK))
    }

    /** The other way a session expires in the app, and a round given up after it took them back. */
    @Test fun anAbandonedSignInHoldsTheDraftAgain() {
        leaveWorkUnsaved()
        runBlocking { repo.endExpiredSession() }
        runBlocking { repo.tokens.save(TokenPair("access-2", "refresh-2")) }
        assertEquals(DossierMDRepository.HeldVault.RESUMED, runBlocking { repo.reconcileHeldVault("user-1") })
        runBlocking { repo.abandonSignIn() }
        assertNull(runBlocking { WorkoutDraftStore.load(app) })

        runBlocking { repo.tokens.save(TokenPair("access-3", "refresh-3")) }
        runBlocking { repo.reconcileHeldVault("user-1") }

        assertEquals(draft, runBlocking { WorkoutDraftStore.load(app) })
        assertEquals(route, runBlocking { PendingTrackStore.load(app) })
    }

    /** Giving the route back failed once: it is still there, and the next start of the app brings it back. */
    @Test fun aRouteThatCouldNotBeGivenBackIsTriedAgain() {
        leaveWorkUnsaved()
        runBlocking { repo.endExpiredSession() }
        runBlocking { repo.tokens.save(TokenPair("access-2", "refresh-2")) }
        PendingTrackStore.key = { throw java.io.IOException("fixture") }
        assertEquals(DossierMDRepository.HeldVault.RESUMED, runBlocking { repo.reconcileHeldVault("user-1") })
        assertNull(runBlocking { PendingTrackStore.load(app) })

        PendingTrackStore.key = { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        assertEquals(DossierMDRepository.HeldVault.NONE, runBlocking { repo.reconcileHeldVault("user-1") })
        assertNull("given back while a screen may hold work of its own", runBlocking { PendingTrackStore.load(app) })
        repo.unsentWorkReturnedTo = null // the app was started again
        assertEquals(DossierMDRepository.HeldVault.NONE, runBlocking { repo.reconcileHeldVault("user-1") })

        assertEquals(route, runBlocking { PendingTrackStore.load(app) })
        assertFalse(vault.hasSnapshot("user-1", VaultDatasets.UNSENT_WORK, VaultDatasets.PENDING_TRACK))
    }

    /** The route could not be opened to be kept: the sign-in form must not say it was. */
    @Test fun aRouteThatCouldNotBeKeptIsNotPromised() {
        leaveWorkUnsaved()
        PendingTrackStore.key = { throw java.io.IOException("fixture") }
        runBlocking { repo.endExpiredSession() }

        assertEquals("user-1", vault.heldUser())
        assertFalse(runBlocking { repo.holdsOfflineDataForSignIn() })
    }

    /** Holding failed and the session stays open: no copy is left to come back once the work is saved. */
    @Test fun aHoldThatFailsLeavesNoCopyBehind() {
        leaveWorkUnsaved()
        vault.beforeRetentionActiveRemoval = { throw java.io.IOException("fixture") }

        assertTrue(runCatching { vault.retainForReauthentication(vault.scopeStamp()) }.isFailure)

        assertFalse(vault.hasSnapshot("user-1", VaultDatasets.UNSENT_WORK, VaultDatasets.WORKOUT_DRAFT))
        assertEquals(draft, runBlocking { WorkoutDraftStore.load(app) })
    }

    /** "Sign in again" must not delete what it could not keep: the session stays, with the work. */
    @Test fun aRouteThatCannotBeKeptStopsSigningInAgain() {
        leaveWorkUnsaved()
        PendingTrackStore.key = { throw java.io.IOException("fixture") }

        assertTrue(runCatching { vault.retainForReauthentication(vault.scopeStamp()) }.isFailure)

        assertEquals("user-1" to FAMILY_ID, vault.activeScope())
        assertEquals(draft, runBlocking { WorkoutDraftStore.load(app) })
    }

    /** A route whose key is gone can never be opened: once the person was told, they go on without it. */
    @Test fun aRouteWhoseKeyIsGoneDoesNotStopSigningInAgain() {
        leaveWorkUnsaved()
        PendingTrackStore.key = { SecretKeySpec(ByteArray(32) { 9 }, "AES") }

        assertTrue(runCatching { vault.retainForReauthentication(vault.scopeStamp()) }.exceptionOrNull() is UnsentWorkNotKeptException)
        assertTrue(vault.retainForReauthentication(vault.scopeStamp(), leaveUnkept = true))

        assertEquals("user-1", vault.heldUser())
        assertTrue(vault.hasSnapshot("user-1", VaultDatasets.UNSENT_WORK, VaultDatasets.WORKOUT_DRAFT))
    }

    /** Signed in before anything was saved offline: nobody to keep the work for yet. */
    @Test fun workWithNoPersonToKeepItForStopsSigningInAgain() {
        leaveWorkUnsaved()
        vault.wipeAll()

        assertTrue(runCatching { vault.retainForReauthentication(vault.scopeStamp()) }.exceptionOrNull() is UnsentWorkNotKeptException)
        assertEquals(draft, runBlocking { WorkoutDraftStore.load(app) })

        assertTrue(vault.retainForReauthentication(vault.scopeStamp(), leaveUnkept = true))
    }

    /** The newest seconds could not be written: the checkpoint before them is kept, and not all is promised. */
    @Test fun aFailedLastCheckpointKeepsTheOneBeforeIt() {
        leaveWorkUnsaved()
        val good = PendingTrackStore.key
        var asked = 0
        PendingTrackStore.key = { if (asked++ == 0) throw java.io.IOException("fixture") else good() }
        com.dossiermd.notify.RouteRecorder.begin("mem-1")
        com.dossiermd.notify.RouteRecorder.points.addAll(route.points)
        try {
            vault.hold()
        } finally {
            com.dossiermd.notify.RouteRecorder.discard()
        }

        assertTrue(vault.unsentWorkLost)
        assertTrue(vault.hasSnapshot("user-1", VaultDatasets.UNSENT_WORK, VaultDatasets.PENDING_TRACK))
    }

    /** Still recording when the session expires: the points since the last checkpoint are kept too. */
    @Test fun aRouteStillBeingRecordedIsKeptUpToNow() {
        PendingTrackStore.key = { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        com.dossiermd.notify.RouteRecorder.begin("mem-1")
        com.dossiermd.notify.RouteRecorder.points.addAll(route.points)
        try {
            runBlocking { repo.endExpiredSession() }
        } finally {
            com.dossiermd.notify.RouteRecorder.discard()
        }

        val kept = vault.read("user-1", VaultDatasets.UNSENT_WORK, VaultDatasets.PENDING_TRACK)?.first
        assertEquals(route.points, kept?.let(PendingTrackStore::fromJson)?.points)
    }

    /** An older workout is still waiting to go back: the one typed since must not replace it. */
    @Test fun anotherWorkoutAlreadyKeptIsNotReplaced() {
        leaveWorkUnsaved()
        val older = WorkoutDraftStore.toJson(draft.copy(title = "Pull day"))
        vault.write("user-1", VaultDatasets.UNSENT_WORK, VaultDatasets.WORKOUT_DRAFT, older)

        runBlocking { repo.endExpiredSession() }

        assertEquals(older, vault.read("user-1", VaultDatasets.UNSENT_WORK, VaultDatasets.WORKOUT_DRAFT)?.first)
        assertFalse(runBlocking { repo.holdsOfflineDataForSignIn() })
    }

    /** The older workout does not open just now: that is not "nothing kept". */
    @Test fun aKeptWorkoutThatDoesNotOpenJustNowIsNotReplaced() {
        leaveWorkUnsaved()
        val older = WorkoutDraftStore.toJson(draft.copy(title = "Pull day"))
        vault.write("user-1", VaultDatasets.UNSENT_WORK, VaultDatasets.WORKOUT_DRAFT, older)
        var failures = 0
        vault.dataKey.onUse = { if (failures++ < 2) throw java.io.IOException("fixture") }

        runBlocking { repo.endExpiredSession() }

        assertTrue(failures > 0)
        assertEquals(older, vault.read("user-1", VaultDatasets.UNSENT_WORK, VaultDatasets.WORKOUT_DRAFT)?.first)
        assertFalse(runBlocking { repo.holdsOfflineDataForSignIn() })
    }

    /** One failed read is tried again: the newer version of the same workout is kept. */
    @Test fun aKeptWorkoutThatOpensAtTheSecondTryTakesTheNewerVersion() {
        leaveWorkUnsaved()
        val mine = draft.copy(submissionKey = "key-1")
        vault.write("user-1", VaultDatasets.UNSENT_WORK, VaultDatasets.WORKOUT_DRAFT, WorkoutDraftStore.toJson(mine))
        val continued = WorkoutDraftStore.toJson(mine.copy(title = "Pull day"))
        runBlocking { WorkoutDraftStore.save(app, continued) }
        var failures = 0
        vault.dataKey.onUse = { if (failures++ == 0) throw java.io.IOException("fixture") }

        vault.hold()

        assertFalse(vault.unsentWorkLost)
        assertEquals(continued, vault.read("user-1", VaultDatasets.UNSENT_WORK, VaultDatasets.WORKOUT_DRAFT)?.first)
    }

    /** A start cut short while the work goes back: it still goes back, since it is tried only once. */
    @Test fun aCancelledStartStillGivesTheWorkBack() {
        vault.write("user-1", VaultDatasets.UNSENT_WORK, VaultDatasets.WORKOUT_DRAFT, WorkoutDraftStore.toJson(draft))
        repo.unsentWorkReturnedTo = null
        runBlocking {
            lateinit var start: Job
            vault.dataKey.onUse = { if (repo.unsentWorkReturnedTo != null) start.cancel() }
            start = launch(kotlinx.coroutines.Dispatchers.IO, kotlinx.coroutines.CoroutineStart.LAZY) { repo.loadSessionOffline() }
            start.start(); start.join()
            assertTrue(start.isCancelled)
        }
        vault.dataKey.onUse = null

        assertEquals(draft, runBlocking { WorkoutDraftStore.load(app) })
    }

    /** The kept work is the person's: opening another family first does not hide it. */
    @Test fun keptWorkComesBackInAnotherFamily() {
        vault.write("user-1", VaultDatasets.UNSENT_WORK, VaultDatasets.WORKOUT_DRAFT, WorkoutDraftStore.toJson(draft))
        vault.setActiveScope("user-1", "another-family")

        runBlocking { repo.reconcileHeldVault("user-1") }

        assertEquals(draft, runBlocking { WorkoutDraftStore.load(app) })
    }

    /** The app stopped after the vault was held and before the sign-out: what was typed since is kept too. */
    @Test fun signingInAgainAfterAStopKeepsTheWork() {
        assertTrue(vault.retainForReauthentication(vault.scopeStamp()))
        leaveWorkUnsaved()

        assertTrue(vault.retainForReauthentication(vault.scopeStamp()))

        assertTrue(vault.hasSnapshot("user-1", VaultDatasets.UNSENT_WORK, VaultDatasets.WORKOUT_DRAFT))
        assertTrue(vault.hasSnapshot("user-1", VaultDatasets.UNSENT_WORK, VaultDatasets.PENDING_TRACK))
    }

    /** Given back, continued, and the kept copy still there: it goes, or it would return once this is saved. */
    @Test fun aKeptCopyOfTheSameWorkoutIsDropped() {
        leaveWorkUnsaved()
        val mine = draft.copy(submissionKey = "key-1")
        vault.write("user-1", VaultDatasets.UNSENT_WORK, VaultDatasets.WORKOUT_DRAFT, WorkoutDraftStore.toJson(mine))
        val continued = mine.copy(title = "Pull day")
        runBlocking { WorkoutDraftStore.save(app, WorkoutDraftStore.toJson(continued)) }

        runBlocking { repo.reconcileHeldVault("user-1") }

        assertEquals(continued, runBlocking { WorkoutDraftStore.load(app) })
        assertFalse(vault.hasSnapshot("user-1", VaultDatasets.UNSENT_WORK, VaultDatasets.WORKOUT_DRAFT))
    }

    /** A refused session whose credential cannot be removed has still ended, and says so. */
    @Test fun aRefusedSessionThatCannotBeRemovedStillReachesTheSignInForm() {
        repo.tokens.beforeCredentialRemoval = { throw java.io.IOException("fixture") }
        refreshRefusedAs("revoked")

        assertEquals(CredentialLoadState.Absent, runBlocking { repo.tokens.credentialState() })
        assertTrue(repo.tokens.isCurrentRejection())
        runBlocking { kotlinx.coroutines.withTimeout(5_000) { repo.tokens.sessionRejections.first() } }
        repo.tokens.beforeCredentialRemoval = {}
    }

    @Test fun aKeptDraftNeverReplacesANewerOne() {
        leaveWorkUnsaved()
        val newer = draft.copy(title = "Pull day")
        vault.write("user-1", VaultDatasets.UNSENT_WORK, VaultDatasets.WORKOUT_DRAFT, WorkoutDraftStore.toJson(draft))
        runBlocking { WorkoutDraftStore.save(app, WorkoutDraftStore.toJson(newer)) }

        runBlocking { repo.reconcileHeldVault("user-1") }

        assertEquals(newer, runBlocking { WorkoutDraftStore.load(app) })
    }

    /** Signing out while the stored session cannot be removed still deletes the offline copy. */
    @Test fun aSignOutThatCannotRemoveTheSessionStillWipesTheVault() {
        repo.tokens.beforeCredentialRemoval = { throw java.io.IOException("fixture") }

        assertTrue(runBlocking { runCatching { repo.clearLocalSession() } }.isFailure)

        assertFalse(File(tmp.root, "user-1").exists())
        repo.tokens.beforeCredentialRemoval = {}
    }

    @Test fun aDifferentUserSigningInNeverSeesTheDraft() {
        leaveWorkUnsaved()
        refreshRefusedAs("refresh_expired")

        api.on("me", Gson().toJson(me.copy(id = "user-2", email = "maya@example.com")))
        runSessionIo { repo.login("maya@example.com", "fixture-password") }

        assertNull(runBlocking { WorkoutDraftStore.load(app) })
        assertNull(runBlocking { PendingTrackStore.load(app) })
        assertFalse(File(tmp.root, "user-1").exists())
    }

    /** A login that ended while its /me was on the way takes nothing out of the vault. */
    @Test fun aLoginThatEndedDoesNotTakeTheDraftBack() {
        leaveWorkUnsaved()
        refreshRefusedAs("refresh_expired")
        val login = runBlocking { repo.tokens.save(TokenPair("access-2", "refresh-2")) }
        runBlocking { repo.tokens.clear() }

        assertTrue(runBlocking { runCatching { repo.reconcileHeldVault("user-1", login) } }.exceptionOrNull() is LoginEndedException)

        assertNull(runBlocking { WorkoutDraftStore.load(app) })
        assertEquals("user-1", vault.heldUser())
    }

    /** A /me answer lands inside the sign-out, after the vault was held and before the tokens go: it
     *  used to claim the hold, and the entries were then active on a signed-out phone.
     *  TWIN: iOS testAClaimDuringAnExpiredSignOutLeavesTheHoldAlone. */
    @Test fun aClaimDuringAnExpiredSignOutLeavesTheHoldAlone() {
        val login = repo.tokens.loginGeneration()
        var claim: Result<DossierMDRepository.HeldVault>? = null
        repo.tokens.onSessionEnding = {
            if (vault.heldUser() != null) claim = runCatching { runBlocking { repo.reconcileHeldVault("user-1", login) } }
        }

        runSessionIo { repo.endExpiredSession() }

        assertTrue("the answer never met the hold: $claim", claim?.exceptionOrNull() is LoginEndedException)
        assertStillHeld()
    }

    /** The same answer inside an abandoned sign-in, between its check and its clear: the entries it
     *  took back are held again, never deleted. TWIN: iOS testAClaimDuringAnAbandonedSignInIsHeldAgain. */
    @Test fun aClaimDuringAnAbandonedSignInIsHeldAgain() {
        refreshRefusedAs("refresh_expired")
        val login = runBlocking { repo.tokens.save(TokenPair("access-2", "refresh-2")) }
        var claimed = false
        repo.tokens.onSessionEnding = {
            if (!claimed) claimed = runBlocking { repo.reconcileHeldVault("user-1", login) } == DossierMDRepository.HeldVault.RESUMED
        }

        runSessionIo { repo.abandonSignIn(login) }

        assertTrue("the claim never landed inside the sign-out", claimed)
        assertNull(runBlocking { repo.tokens.refreshToken() })
        assertStillHeld()
    }

    /** A late /me of an ended login for another account says nothing about what is held now.
     *  TWIN: iOS testAnEndedLoginOfAnotherUserDoesNotWipeTheHold. */
    @Test fun anEndedLoginOfAnotherUserDoesNotWipeTheHold() {
        val login = repo.tokens.loginGeneration()
        runBlocking { repo.endExpiredSession() }

        assertTrue(runBlocking { runCatching { repo.reconcileHeldVault("user-2", login) } }.exceptionOrNull() is LoginEndedException)

        assertStillHeld()
    }

    /** "Sign out" on the screen for a server that can't be reached, after a sign-in took the held
     *  entries back but could not open: nobody saw them, so they wait for the next sign-in.
     *  TWIN: iOS testSigningOutOfAnUnreachableServerHoldsClaimedEntries. */
    @Test fun signingOutOfAnUnreachableServerHoldsClaimedEntries() {
        // The cold start is over before the refusal: a real sign-in waits for it, the save below does not.
        val model = signedOutModelHoldingASession()
        refreshRefusedAs("refresh_expired")
        waitFor(10_000) { model.loginError != null }
        runBlocking { repo.tokens.save(TokenPair("access-2", "refresh-2")) }
        assertEquals(DossierMDRepository.HeldVault.RESUMED, runBlocking { repo.reconcileHeldVault("user-1") })
        assertTrue(repo.keepsEntriesWhenAbandoned())

        model.signOutUnreachable()
        waitFor(10_000) { !runBlocking { repo.hasSession() } && vault.heldUser() != null }

        assertStillHeld()
    }

    /** With nothing taken back, that button deletes the offline copy like every sign-out. */
    @Test fun signingOutOfAnUnreachableServerDeletesTheRest() {
        val model = signedOutModelHoldingASession()
        assertFalse(repo.keepsEntriesWhenAbandoned())

        model.signOutUnreachable()
        waitFor(10_000) { !runBlocking { repo.hasSession() } && !queueFile("user-1").exists() }

        assertNull(vault.heldUser())
    }

    /** Once the app opened with the entries, a later sign-out from that screen deletes like any other:
     *  the person was using this account. TWIN: iOS testAnOpenedAccountIsDeletedByALaterSignOut. */
    @Test fun anOpenedAccountIsDeletedByALaterSignOut() {
        refreshRefusedAs("refresh_expired")
        val model = testViewModel(repo)
        waitFor(10_000) { model.auth == AuthState.LoggedOut }
        api.on("me", Gson().toJson(me))
        model.login("robert@example.com", "fixture-password")
        waitFor(10_000) { model.auth is AuthState.LoggedIn }
        assertFalse(repo.keepsEntriesWhenAbandoned())

        model.signOutUnreachable()
        waitFor(10_000) { model.auth == AuthState.LoggedOut && !queueFile("user-1").exists() }

        assertNull(vault.heldUser())
    }

    private fun assertStillHeld() {
        assertEquals("user-1", vault.heldUser())
        assertNull("held data must not be the active scope", vault.activeScope())
        assertEquals(listOf(entry), runBlocking { OfflineQueue(tmp.root, { key }, "user-1").snapshot() })
    }

    // --- every other refusal still wipes ------------------------------------------------------

    @Test fun aRevokedRefreshStillWipes() = assertRefusalWipes("revoked")

    @Test fun aDeviceRevokedRefreshStillWipes() = assertRefusalWipes("device_revoked")

    /** An older server's string detail carries no code: UNKNOWN, which wipes. */
    @Test fun anUnknownRefusalStillWipes() = assertRefusalWipes(null)

    // --- ending up signed out must not wipe it ------------------------------------------------

    /** The next cold start finds no session and goes to the sign-in form through
     *  `clearLocalSession`, which used to wipe unconditionally. */
    @Test fun aColdStartAfterExpiryKeepsTheHeldVault() {
        refreshRefusedAs("refresh_expired")

        val model = testViewModel(repo)
        waitFor(10_000) { model.auth == AuthState.LoggedOut }

        assertEquals("user-1", vault.heldUser())
        assertEquals(listOf(entry), runBlocking { OfflineQueue(tmp.root, { key }, "user-1").snapshot() })
    }

    /** A sign-in cancelled after its POST answered clears what it saved (SignInDeadlineTest) — the
     *  tokens, never the held data, which is not the abandoned round's. */
    @Test fun aCancelledSignInKeepsTheHeldVault() {
        refreshRefusedAs("refresh_expired")
        val model = testViewModel(repo)
        waitFor(10_000) { model.auth == AuthState.LoggedOut }
        api.on("me", Gson().toJson(me), bodyDelayMs = 9_000)

        model.login("robert@example.com", "fixture-password")
        waitFor(10_000) { api.requests.contains("GET me") }
        model.cancelSignIn()
        waitFor(10_000) { !runBlocking { repo.hasSession() } }

        assertEquals("user-1", vault.heldUser())
        assertEquals(listOf(entry), runBlocking { OfflineQueue(tmp.root, { key }, "user-1").snapshot() })
    }

    /** The same user signs back in on a slow link: /me answers (the hold is claimed), the members
     *  read behind it stalls, and they tap Cancel. The round opened no session, so the claimed data
     *  is held again for their next sign-in ([DossierMDRepository.abandonSignIn]) — never wiped with
     *  the round's tokens. TWIN: iOS HeldVaultTests.testACancelAfterMeKeepsTheHeldQueue. */
    @Test fun aCancelAfterMeKeepsTheHeldQueue() {
        refreshRefusedAs("refresh_expired")
        val model = testViewModel(repo)
        waitFor(10_000) { model.auth == AuthState.LoggedOut }
        api.on("me", Gson().toJson(me))
        api.on(
            "families/$FAMILY_ID/members",
            """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""",
            bodyDelayMs = 9_000,
        )

        model.login("robert@example.com", "fixture-password")
        // The claim has landed: the held data is the active scope again, and the round is still
        // waiting on the members read.
        waitFor(10_000) { vault.heldUser() == null && vault.activeScope() != null }
        waitFor(10_000) { api.requests.contains("GET families/$FAMILY_ID/members") }
        model.cancelSignIn()
        waitFor(10_000) { !runBlocking { repo.hasSession() } }
        waitFor(3_000) { vault.heldUser() != null }

        assertEquals("user-1", vault.heldUser())
        assertNull("held data must not be the active scope", vault.activeScope())
        assertEquals(listOf(entry), runBlocking { OfflineQueue(tmp.root, { key }, "user-1").snapshot() })
        assertEquals("an abandoned round must not replay", 0, replays)
    }

    /** A session read behind /me that FAILS (not cancelled) leaves the claim standing: this device
     *  still holds the round's tokens, so it opens from the claimed snapshot, as a cold start with
     *  those tokens would — never "can't reach" over the user's own data. Only an abandoned round
     *  gives the claim back. TWIN: iOS MainViewModel signInFailed → openWithoutLiveSession. */
    @Test fun aSignInThatFailsAfterMeOpensFromTheClaimedSnapshot() {
        refreshRefusedAs("refresh_expired")
        val model = testViewModel(repo)
        waitFor(10_000) { model.auth == AuthState.LoggedOut }
        api.on("me", Gson().toJson(me))
        api.on("families/$FAMILY_ID/members", """{"detail":"unavailable"}""", statusCode = 503)

        model.login("robert@example.com", "fixture-password")
        waitFor(10_000) { model.auth is AuthState.LoggedIn || model.restoreError != null }

        assertTrue("a failed session read hid the claimed snapshot: ${model.restoreError}", model.auth is AuthState.LoggedIn)
        assertNull(vault.heldUser())
        assertEquals("user-1" to FAMILY_ID, vault.activeScope())
        assertEquals(listOf(entry), runBlocking { repo.offlineQueue()?.snapshot() })
    }

    /** The repository half of the above: a failed read after /me does not re-hold, and the claim is
     *  recorded, so an abandoned round can still give it back. */
    @Test fun aSessionReadThatFailsAfterMeKeepsTheClaim() {
        refreshRefusedAs("refresh_expired")
        api.on("me", Gson().toJson(me))
        api.on("families/$FAMILY_ID/members", """{"detail":"unavailable"}""", statusCode = 503)
        runBlocking { repo.tokens.save(TokenPair("access-2", "refresh-2")) }

        assertTrue(runSessionIo { runCatching { repo.loadSession(refreshVault = false) }.isFailure })

        assertNull(vault.heldUser())
        assertEquals("user-1" to FAMILY_ID, vault.activeScope())
        assertEquals("precondition: the round's tokens are saved", "refresh-2", runBlocking { repo.tokens.refreshToken() })
        runBlocking { repo.abandonSignIn() }
        assertNull("the abandoned round's tokens must go", runBlocking { repo.tokens.refreshToken() })
        assertEquals("user-1", vault.heldUser())
        assertEquals(listOf(entry), runBlocking { OfflineQueue(tmp.root, { key }, "user-1").snapshot() })
    }

    /** A Cancel that lands while a failed-after-/me round is opening from the claimed snapshot (the
     *  offline read parked on disk) gives the sign-in form back, as any Cancel does — never "can't
     *  reach DossierMD" over a device the cleanup has just signed out. The round's cancellation used
     *  to be swallowed around that read (MainViewModel.openWithoutLiveSession).
     *  TWIN: iOS MainViewModel.openWithoutLiveSession's `guard !Task.isCancelled` after the read. */
    @Test fun aCancelWhileOpeningFromTheClaimedSnapshotGivesTheFormBack() {
        refreshRefusedAs("refresh_expired")
        val model = testViewModel(repo)
        waitFor(10_000) { model.auth == AuthState.LoggedOut }
        api.on("me", Gson().toJson(me))
        api.on("families/$FAMILY_ID/members", """{"detail":"unavailable"}""", statusCode = 503)
        keyGate.arm()

        model.login("robert@example.com", "fixture-password")
        waitFor(10_000) { keyGate.parked.count == 0L }
        model.cancelSignIn()
        keyGate.open()
        waitFor(10_000) { !runBlocking { repo.hasSession() } }
        waitFor(3_000) { vault.heldUser() != null }

        assertEquals(AuthState.LoggedOut, model.auth)
        assertNull("a cancelled round went on to \"can't reach\"", model.restoreError)
        assertEquals("user-1", vault.heldUser())
        assertEquals(listOf(entry), runBlocking { OfflineQueue(tmp.root, { key }, "user-1").snapshot() })
    }

    /** The sign-in form can be up while the cold start is still restoring: the rejection collector
     *  puts it up as soon as another request's refresh is refused (a refusal a background worker met
     *  before the app opened is already waiting when the view model starts), and restore() may still
     *  be on its session read. A sign-in started there waits for restore to settle. It used to run
     *  alongside it, and restore then acted on the ROUND's state: it adopted the round's fresh tokens
     *  and opened the claimed snapshot offline over the live session (even after a Cancel), or it
     *  cleared the round's tokens and, the claim having landed, wiped the held queue the round had
     *  just released. TWIN: iOS HeldVaultTests.testASignInStartedWhileTheColdStartIsRestoringWaitsForIt. */
    @Test fun aSignInStartedWhileTheColdStartIsRestoringWaitsForIt() {
        // Hold the actual cold-start response while Main remains free to start the sign-in.
        val restoreResponse = ControlledResponse()
        api.onMethodResponse("me", "GET") {
            restoreResponse.respond("""{"detail":"Not authenticated"}""", status = 401)
        }
        val model = testViewModel(repo)
        try {
            waitFor(10_000) { restoreResponse.isPending }
            val restoring = ReflectionHelpers.getField<Job>(model, "restoreJob")
            val loginStarted = CountDownLatch(1)
            val loginOverlappedRestore = AtomicBoolean(false)
            api.onOpaqueSignIn("fixture-password") {
                // Capture at request arrival, before a later test poll could hide an overlap.
                loginOverlappedRestore.set(!restoring.isCompleted)
                loginStarted.countDown()
                MockResponse().setHeader("Content-Type", "application/json").setBody(
                    """{"access_token":"access-2","refresh_token":"refresh-2","token_type":"bearer"}""",
                )
            }
            // Another request's refresh is refused meanwhile: the collector puts the form up.
            refreshRefusedAs("refresh_expired")
            waitFor(10_000) { model.auth == AuthState.LoggedOut }
            api.onMethodResponse("me", "GET") {
                MockResponse().setHeader("Content-Type", "application/json").setBody(Gson().toJson(me))
            }
            assertFalse("precondition: the cold-start restore must still be running", restoring.isCompleted)

            model.login("robert@example.com", "fixture-password")
            ShadowLooper.idleMainLooper()
            assertTrue(model.loggingIn)
            // Observe the negative request assertion with Main pumping, not a blocked test looper.
            assertFalse("sign-in must wait for the held restore response", runSessionIo {
                loginStarted.await(250, TimeUnit.MILLISECONDS)
            })
            assertFalse("the gated restore finished before the overlap check", restoring.isCompleted)
            restoreResponse.release()
            waitFor(10_000) { loginStarted.count == 0L }
            // A superseded restore returns at its lifecycle/identity fence without clearing again;
            // isCurrentRejection() can remain true AFTER completion and is not a restore barrier.
            assertFalse("the sign-in went out while the cold start was still restoring", loginOverlappedRestore.get())

            waitFor(10_000) { model.auth is AuthState.LoggedIn }
            assertTrue("the round's live session was not the one opened", (model.auth as AuthState.LoggedIn).session.usage != null)
            assertFalse("the claimed snapshot was opened offline over the live session", OfflineState.offline)
            assertTrue(runBlocking { repo.hasSession() })
            assertNull(vault.heldUser())
            assertEquals("user-1" to FAMILY_ID, vault.activeScope())
            assertEquals(listOf(entry), runBlocking { repo.offlineQueue()?.snapshot() })
            assertEquals("the claimed entry was not handed to the replay", 1, replays)
        } finally {
            restoreResponse.release()
        }
    }

    /** A claim lasts only until the vault next ends a session: after a sign-out wiped it, a later
     *  abandoned round (nothing claimed) clears as [DossierMDRepository.clearLocalSession] does. */
    @Test fun aClaimDoesNotOutliveTheSessionThatEnded() {
        refreshRefusedAs("refresh_expired")
        assertEquals(DossierMDRepository.HeldVault.RESUMED, runBlocking { repo.reconcileHeldVault("user-1") })
        runBlocking { repo.clearLocalSession() }
        assertFalse("a sign-out kept the claimed user's queue", queueFile("user-1").exists())

        // The same user signs in again and abandons the round with nothing held.
        vault.setActiveScope("user-1", FAMILY_ID)
        runBlocking { vault.queue("user-1").enqueue(entry) }
        runBlocking { repo.tokens.save(TokenPair("access-3", "refresh-3")) }
        runBlocking { repo.abandonSignIn() }

        assertNull(vault.heldUser())
        assertFalse("a stale claim held data the round never claimed", queueFile("user-1").exists())
    }

    /** release() re-points active.json and only then deletes held.json: a process that died between
     *  the two left both naming the signed-in user, and every later sign-out or revocation read that
     *  as data held for a signed-out user and skipped the wipe. */
    @Test fun aStaleHoldNamingTheSignedInUserDoesNotSurviveASignOut() {
        File(tmp.root, "held.json").writeText("""{"user":"user-1","family":"$FAMILY_ID"}""")
        assertEquals("user-1" to FAMILY_ID, vault.activeScope())

        runBlocking { repo.clearLocalSession() }

        assertNull(vault.heldUser())
        assertFalse("a sign-out kept the signed-in user's queue", queueFile("user-1").exists())
    }

    /** A hold that cannot record its marker (a full disk) must not leave the data active with the
     *  tokens about to go, where the next sign-in that opens offline would find the previous user's
     *  snapshot. It is wiped, as every refusal used to be.
     *  TWIN: iOS HeldVaultTests.testAHoldThatCannotRecordItsMarkerWipes. */
    @Test fun aHoldThatCannotRecordItsMarkerWipes() {
        // A non-empty directory where held.json goes: the atomic write's rename cannot land.
        File(File(tmp.root, "held.json"), "blocker").mkdirs()

        runBlocking { repo.retainOfflineVault() }

        assertNull(vault.activeScope())
        assertNull(vault.heldUser())
        assertFalse("an unrecorded hold left the queue on disk", queueFile("user-1").exists())
    }

    // --- what the sign-in form says (TokenStore.sessionRejections → MainViewModel) ------------

    /** A `refresh_expired` whose hold landed: the sign-in form says the entries are kept. */
    @Test fun anExpiredRefusalThatHeldSaysTheEntriesAreKept() {
        val model = signedOutModelHoldingASession()

        refreshRefusedAs("refresh_expired")
        waitFor(10_000) { model.loginError != null }

        assertEquals(SESSION_EXPIRED_KEEPS_ENTRIES, model.loginError)
        assertEquals("user-1", vault.heldUser())
    }

    /** A `refresh_expired` whose hold could not record its marker wiped instead
     *  ([aHoldThatCannotRecordItsMarkerWipes]): nothing is kept, so the form must not promise it is —
     *  the plain expiry copy. TWIN: iOS App/MainViewModel.swift, the `setSessionRejectionHandler` callback. */
    @Test fun anExpiredRefusalWhoseHoldWipedDoesNotSayTheEntriesAreKept() {
        val model = signedOutModelHoldingASession()
        File(File(tmp.root, "held.json"), "blocker").mkdirs()

        refreshRefusedAs("refresh_expired")
        waitFor(10_000) { model.loginError != null }

        assertEquals(SESSION_EXPIRED, model.loginError)
        assertNull(vault.heldUser())
        assertFalse("an unrecorded hold left the queue on disk", queueFile("user-1").exists())
    }

    /** Held data is for its owner's next sign-in only: no offline session, read or queue. */
    @Test fun aHeldVaultServesNoOfflineRead() {
        refreshRefusedAs("refresh_expired")

        assertNull(runSessionIo { repo.loadSessionOffline() })
        assertNull(runBlocking { repo.cachedMeasurements("user-1", FAMILY_ID, "m1") })
        assertNull(repo.offlineQueue())
        assertNull(repo.offlineScope())
    }

    // --- harness ------------------------------------------------------------------------------

    private fun assertRefusalWipes(code: String?) {
        refreshRefusedAs(code)

        assertNull(runBlocking { repo.tokens.refreshToken() })
        assertNull(vault.heldUser())
        assertNull(vault.activeScope())
        assertFalse("a $code refusal kept the queue", queueFile("user-1").exists())
    }

    /** A view model already on the sign-in form (its cold start found no tokens and cleared the
     *  device), then user-1's session, snapshot and unsent entry again — so the refusal that follows
     *  reaches the view model through its rejection collector, not through a cold start. */
    private fun signedOutModelHoldingASession(): com.dossiermd.ui.MainViewModel {
        runBlocking { repo.tokens.clear() }
        val model = testViewModel(repo)
        waitFor(10_000) { model.auth == AuthState.LoggedOut }
        assertNull(model.loginError)
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.ME, Gson().toJson(me))
        runBlocking { vault.queue("user-1").enqueue(entry) }
        runBlocking { repo.tokens.save(TokenPair("access-1", "refresh-1")) }
        return model
    }

    /** A request 401s on `access-1` and the refresh POST is refused with DossierMD's JSON 401. */
    private fun refreshRefusedAs(code: String?) {
        val detail = if (code == null) "\"Not authenticated\"" else """{"code":"$code","message":"Please sign in again."}"""
        api.onMethod("auth/refresh", "POST", """{"detail":$detail}""", statusCode = 401)
        val constructor = Class.forName("com.dossiermd.data.TokenAuthenticator").declaredConstructors.single()
        constructor.isAccessible = true
        // FakeApi.repository configures the same dedicated refresh transport as Network.build.
        val authenticator = constructor.newInstance(repo.tokens) as Authenticator
        compose.runSessionIo { authenticator.authenticate(null, unauthorized()) }
        assertTrue("precondition: the refusal ended the session", repo.tokens.isCurrentRejection())
    }

    private fun unauthorized(): Response = Response.Builder()
        .request(Request.Builder().url("https://example.test/me").header("Authorization", "Bearer access-1").build())
        .protocol(Protocol.HTTP_1_1).code(401).message("Unauthorized").build()

    private fun queueFile(userId: String) = File(File(tmp.root, userId), "queue.bin")

    private fun waitFor(timeoutMs: Long, condition: () -> Boolean) {
        val deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(timeoutMs)
        while (true) {
            ShadowLooper.idleMainLooper()
            if (condition()) return
            assertTrue("timed out after $timeoutMs ms", System.nanoTime() < deadline)
            Thread.sleep(10)
        }
    }
}

/** Parks the first off-Main vault decrypt after [arm] until [open], so a test can cancel a round
 *  while its offline read is on disk. Main is never parked: that would wedge the looper. */
private class KeyGate {
    private val armed = AtomicBoolean(false)
    val parked = CountDownLatch(1)
    private val opened = CountDownLatch(1)

    fun arm() = armed.set(true)

    fun open() = opened.countDown()

    fun pass() {
        if (Looper.myLooper() == Looper.getMainLooper() || !armed.compareAndSet(true, false)) return
        parked.countDown()
        opened.await(10, TimeUnit.SECONDS)
    }
}
