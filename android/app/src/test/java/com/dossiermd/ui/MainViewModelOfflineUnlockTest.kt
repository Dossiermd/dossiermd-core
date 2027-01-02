package com.dossiermd.ui

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import androidx.lifecycle.viewModelScope
import androidx.test.core.app.ApplicationProvider
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performSemanticsAction
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.text.TextLayoutResult
import com.dossiermd.data.ApiService
import com.dossiermd.data.AppLock
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Me
import com.dossiermd.data.Network
import com.dossiermd.data.PinLock
import com.dossiermd.data.TokenPair
import com.dossiermd.data.UnitDto
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.notify.CHANNEL_REMINDERS
import com.google.gson.Gson
import com.google.gson.JsonParser
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec
import com.dossiermd.awaitRetiredWithTimeout
import com.dossiermd.awaitWithTimeout
import kotlinx.coroutines.async
import kotlinx.coroutines.cancel
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.annotation.Implementation
import org.robolectric.annotation.Implements
import org.robolectric.shadow.api.Shadow
import org.robolectric.shadows.ShadowLooper
import org.robolectric.shadows.ShadowNotificationManager
import org.robolectric.util.ReflectionHelpers
import retrofit2.HttpException
import retrofit2.Response
import com.dossiermd.ui.theme.ThemeMode

/**
 * The cold-start unlock, offline.
 *
 * Both unlock paths put ONLY the sealed refresh token in memory, so offline — where no access
 * token can be minted — `hasSession()` (an ACCESS-token test) is false by construction. The tail
 * both paths share branched on exactly that, so an unlock without a network ended in "Your
 * session expired", a wiped vault and a destroyed write queue: the one moment the snapshot and
 * the queued entries matter was the one moment the app deleted them. Only an explicit REJECTED
 * may sign anyone out.
 *
 * Also covers the three session-ending paths beside it: the PIN screen's "Use password instead",
 * a captive portal's 403, and the preference write whose successor silently
 * reverted it.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class,
    shadows = [MainViewModelOfflineUnlockTest.ShadeNotificationManager::class])
class MainViewModelOfflineUnlockTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()

    private lateinit var api: FakeApi
    private lateinit var repo: DossierMDRepository
    private lateinit var vault: OfflineVault
    private var vm: MainViewModel? = null
    private val session = testSession()

    /** Legacy prepare-server fixture; opaque credentials have no JWT-shape requirement. */
    private val sealedRefresh = "header.payload.signature"
    private val pin = "246813"

    @Implements(NotificationManager::class)
    class ShadeNotificationManager : ShadowNotificationManager() {
        var clearCalls = 0
            private set

        @Implementation
        public override fun cancelAll() {
            clearCalls++
            super.cancelAll()
        }
    }

    private fun seedShade(channelId: String = "shade-test"): Pair<NotificationManager, Int> {
        val context = ApplicationProvider.getApplicationContext<android.app.Application>()
        val manager = context.getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel(channelId, "Synthetic reminders", NotificationManager.IMPORTANCE_DEFAULT))
        manager.notify(42, Notification.Builder(context, channelId)
            .setSmallIcon(android.R.drawable.ic_dialog_info).setContentTitle("Synthetic reminder").build())
        assertEquals(1, manager.activeNotifications.size)
        return manager to Shadow.extract<ShadeNotificationManager>(manager).clearCalls
    }

    private fun seedReminderAndServiceShade(): NotificationManager {
        val manager = seedShade(CHANNEL_REMINDERS).first
        val context = ApplicationProvider.getApplicationContext<android.app.Application>()
        manager.createNotificationChannel(NotificationChannel("service-test", "Synthetic service", NotificationManager.IMPORTANCE_LOW))
        manager.notify(43, Notification.Builder(context, "service-test")
            .setSmallIcon(android.R.drawable.ic_dialog_info).setContentTitle("Synthetic sync service").build())
        assertEquals(2, manager.activeNotifications.size)
        return manager
    }

    // TWIN: iOS ReminderPrivacyTests' prior-process delivered/pending privacy regression.
    @Test fun pinArmingAfterProcessRestartRemovesOldRemindersWithoutTouchingServices() {
        compose.runSessionIo {
            repo.tokens.save(TokenPair("access", sealedRefresh))
            repo.tokens.reminderPublication.currentRetirement?.finish()
        }
        val manager = seedReminderAndServiceShade()
        val clearsBeforeRestart = Shadow.extract<ShadeNotificationManager>(manager).clearCalls
        // New store/view model, persisted login, retained OS shade; no save or clear on restart.
        repo = api.repository(vault)
        val model = testViewModel(repo)
        vm = model
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); model.auth is AuthState.LoggedIn }
        assertEquals("the unarmed restart must retain the seeded OS shade", 2, manager.activeNotifications.size)
        compose.runOnIdle { model.enablePinLock(pin, null) }
        compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); model.pinLockEnabled }
        assertEquals("arming retained the previous process's rich reminder", listOf(43), manager.activeNotifications.map { it.id })
        assertTrue(compose.runSessionIo { model.repo.hasSession() })
        assertEquals(clearsBeforeRestart, Shadow.extract<ShadeNotificationManager>(manager).clearCalls)
    }

    @Test fun anArmedColdRestartRemovesOldRemindersWithoutTouchingServices() {
        armPinLock()
        // Journal setup saves a login and retires its reminders before the simulated restart.
        compose.runSessionIo { repo.tokens.reminderPublication.currentRetirement?.finish() }
        val manager = seedReminderAndServiceShade()
        val clearsBeforeRestart = Shadow.extract<ShadeNotificationManager>(manager).clearCalls
        repo = api.repository(vault)
        val model = testViewModel(repo)
        vm = model
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); model.locked }
        assertEquals("an armed cold start retained a rich reminder", listOf(43), manager.activeNotifications.map { it.id })
        assertNotNull(compose.runSessionIo { model.repo.tokens.pinSealedRefresh() })
        assertEquals(0, Shadow.extract<ShadeNotificationManager>(manager).clearCalls - clearsBeforeRestart)
    }

    private fun assertShadeClearedOnce(shade: Pair<NotificationManager, Int>) {
        val (manager, before) = shade
        compose.waitUntil(10_000) {
            ShadowLooper.idleMainLooper()
            repo.tokens.reminderPublication.currentRetirement?.isFinished != false
        }
        assertEquals("teardown must have one shade-clear owner", 1,
            Shadow.extract<ShadeNotificationManager>(manager).clearCalls - before)
        assertEquals("teardown kept a real reminder in the shade", 0, manager.activeNotifications.size)
    }

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi()
            .on("families/$FAMILY_ID/usage", """{"members_used":1,"users_used":1}""")
            .on("me", Gson().toJson(session.me))
        vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }
        repo = api.repository(vault)
    }

    @After fun teardown() {
        // The session store is delegated per PROCESS (preferencesDataStore("mm_session")), so a
        // token or lock flag left behind here is visible to every class that runs after this one
        // in the same fork. Cleared with the main looper still turning (clearSessionStore): a
        // `runBlocking` clear here wedged the fork for 1132 s behind a preference write a test
        // had left queued on Main.
        try {
            vm?.let { disposeReminderModel(it) }
        } finally {
            try {
                sessionHarnessCleanup.close()
                compose.clearSessionStore(repo.tokens)
                compose.waitUntil(10_000) {
                    ShadowLooper.idleMainLooper()
                    repo.tokens.reminderPublication.currentRetirement?.isFinished != false
                }
            } finally {
                OfflineState.markOnline()
                ActivePerson.memberId = null
                resetOpaqueSignIn()
                api.stop()
            }
        }
    }

    // TWIN: UnlockTests aborted-refusal cleanup regressions.
    @Test fun abortedRefusalCleanupAllowsRestoreRetry() = abortedRefusalCleanup(false)
    @Test fun throwingRefusalCleanupAllowsRestoreRetry() = abortedRefusalCleanup(true)

    // TWIN: UnlockTests. Exercise the actual ending hook and a failed reserved vault cleanup.
    private fun abortedRefusalCleanup(throws: Boolean) {
        seedVault(); seedQueue(1)
        compose.runSessionIo { repo.tokens.save(TokenPair("fixture-access", "fixture-refresh")) }
        val model = testViewModel(repo).also { vm = it }
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.auth is AuthState.LoggedIn }
        val owner = requireNotNull(repo.tokens.refreshOwner())
        val factory = requireNotNull(repo.tokens.rejectionCleanupFactory)
        repo.tokens.rejectionCleanupFactory = { reservation, refusal ->
            val cleanup = factory(reservation, refusal)
            val action: () -> Boolean = {
                if (throws) throw java.io.IOException("fixture cleanup failure")
                vault.setActiveScope("user-1", "other-family")
                cleanup()
            }
            action
        }
        try {
            val result = compose.runSessionIo { runCatching { repo.tokens.rejectRefresh(owner) } }
            if (throws) assertTrue(result.isFailure) else assertEquals(false, result.getOrThrow())
            assertEquals(owner, repo.tokens.refreshOwner())
            assertFalse(repo.tokens.isCurrentRejection())
            assertTrue(model.auth is AuthState.Loading)
            assertNotNull(model.restoreError)
            vault.setActiveScope("user-1", FAMILY_ID)
            compose.runOnIdle { model.retryRestore() }
            compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.auth is AuthState.LoggedIn }
            assertVaultAndQueueSurvived(1)
        } finally { repo.tokens.rejectionCleanupFactory = factory }
    }

    // TWIN: UnlockTests.testLateRestoreCannotDismissSupersededRecovery.
    @Test fun lateRestoreCannotDismissSupersededRecovery() {
        seedVault(); seedQueue(1)
        compose.runSessionIo { repo.tokens.save(TokenPair("fixture-access", "fixture-refresh")) }
        val gate = ControlledResponse()
        api.onMethodResponse("families/$FAMILY_ID/usage", "GET") { gate.respond("{\"members_used\":1,\"users_used\":1}") }
        val model = testViewModel(repo).also { vm = it }
        try {
            compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); gate.isPending }
            compose.runSessionIo { assertTrue(repo.tokens.markRefreshSuperseded(requireNotNull(repo.tokens.refreshOwner()))) }
            compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); model.refreshSignInRequired }
            gate.release()
            val restore = ReflectionHelpers.getField<kotlinx.coroutines.Job>(model, "restoreJob")
            compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); restore.isCompleted }
            assertTrue(model.auth is AuthState.Loading)
            assertEquals(REFRESH_SUPERSEDED, model.restoreError)
            // A different late publisher must check the durable flag even after notification delivery.
            val adopted = compose.runSessionIo {
                kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.Main) { model.adoptReminderSession(session) }
            }
            assertFalse(adopted)
            assertTrue(model.refreshSignInRequired)
            assertVaultAndQueueSurvived(1)
            compose.runOnIdle { model.reauthenticate() }
            compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.auth is AuthState.LoggedOut }
            assertEquals("user-1", vault.heldUser())
        } finally { gate.release() }
    }

    /** The app builds the model on the main thread, where work started in `init` ran at once, before
     *  the properties below it existed, and the app crashed as it opened. */
    @Test fun aModelBuiltOnTheMainThreadStartsNothingBeforeItIsComplete() {
        compose.runSessionIo {
            repo.tokens.save(TokenPair("fixture-access", "fixture-refresh"))
            assertTrue(repo.tokens.markRefreshSuperseded(requireNotNull(repo.tokens.refreshOwner())))
        }
        val model = compose.runOnUiThread { MainViewModel(realApp(repo)) }.also { vm = it; SessionHarnessCleanupRule.own(it) }
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.refreshSignInRequired }
        assertEquals(REFRESH_SUPERSEDED, model.restoreError)
    }

    // TWIN: UnlockTests.testFailedReauthenticationKeepsRecoveryAndQueue.
    @Test fun failedReauthenticationKeepsRecoveryAndQueue() {
        seedVault(); seedQueue(1)
        compose.runSessionIo {
            repo.tokens.save(TokenPair("fixture-access", "fixture-refresh"))
            repo.tokens.markRefreshSuperseded(requireNotNull(repo.tokens.refreshOwner()))
        }
        val model = testViewModel(repo).also { vm = it }
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.refreshSignInRequired }
        assertFalse(model.auth is AuthState.LoggedOut)
        val ciphertext = java.io.File(tmp.root, "user-1/queue.bin").readBytes()
        vault.beforeRetentionMarkerWrite = { throw java.io.IOException("fixture marker failure") }
        model.reauthenticate()
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.restoreError == "Couldn't keep your saved entries. Try again." }
        assertFalse(model.auth is AuthState.LoggedOut)
        assertTrue(java.io.File(tmp.root, "user-1/queue.bin").readBytes().contentEquals(ciphertext))
        assertEquals(1, compose.runSessionIo { repo.offlineQueue()!!.size() })
        assertNotNull(compose.runSessionIo { repo.tokens.refreshToken() })
        vault.beforeRetentionMarkerWrite = {}
        model.reauthenticate()
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.auth is AuthState.LoggedOut }
        assertEquals("user-1", vault.heldUser())
    }


    /** A workout or route that cannot be kept is said first, and lost only when the person goes on.
     *  TWIN: UnlockTests.testSigningInAgainWarnsBeforeItLeavesAWorkoutBehind. */
    @Test fun signingInAgainWarnsBeforeItLeavesWorkBehind() {
        seedVault(); seedQueue(1)
        compose.runSessionIo {
            repo.tokens.save(TokenPair("fixture-access", "fixture-refresh"))
            repo.tokens.markRefreshSuperseded(requireNotNull(repo.tokens.refreshOwner()))
        }
        val model = testViewModel(repo).also { vm = it }
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.refreshSignInRequired }
        vault.unsentWork = { mapOf("pending_track" to Result.failure(java.io.IOException("fixture"))) }

        model.reauthenticate()
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.restoreError == UNSENT_WORK_NOT_KEPT }
        assertNotNull(compose.runSessionIo { repo.tokens.refreshToken() })

        model.reauthenticate()
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.auth is AuthState.LoggedOut }
        assertEquals("user-1", vault.heldUser())
    }

    /** "Can't connect" signs out like every other button: not before it says what that deletes. */
    @Test fun signingOutWhileUnreachableNamesTheEntriesFirst() {
        seedVault(); seedQueue(2)
        compose.runSessionIo {
            repo.tokens.save(TokenPair("fixture-access", "fixture-refresh"))
            repo.tokens.markRefreshSuperseded(requireNotNull(repo.tokens.refreshOwner()))
        }
        val model = testViewModel(repo).also { vm = it }
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.refreshSignInRequired }
        compose.renderScreen { AppRootContent(model, foregroundServices = false) }

        compose.onNodeWithText("Sign out").performScrollTo().performClick()
        compose.awaitText("2 entries saved on this device have not been sent yet. Signing out deletes them.")
        assertNotNull(compose.runSessionIo { repo.tokens.refreshToken() })
        assertVaultAndQueueSurvived(2)
    }

    @Test fun supersededRecoveryActionIsAccessibleAtLargeText() {
        var actions = 0
        var titleColor = Color.Unspecified
        compose.renderScreen(theme = ThemeMode.DARK, fontScale = 2f) {
            titleColor = MaterialTheme.colorScheme.onSurface
            UnreachableScreen("Sign in again to continue.", onRetry = { error("unexpected retry") },
                onSignOut = {}, onReauthenticate = { actions++ })
        }
        val titleLayouts = mutableListOf<TextLayoutResult>()
        compose.onNodeWithText("Can't connect").assertIsDisplayed()
            .performSemanticsAction(SemanticsActions.GetTextLayoutResult) { it(titleLayouts) }
        assertEquals(titleColor, titleLayouts.single().layoutInput.style.color)
        compose.onNodeWithText("Sign in again to continue.").assertIsDisplayed()
        compose.onNodeWithText("Sign in again").performScrollTo().assertIsDisplayed()
        compose.capture("auth-refresh-superseded-large-dark")
        compose.onNodeWithText("Sign in again").performClick()
        assertEquals(1, actions)
    }

    // TWIN: UnlockTests checked native restart cases. Main stays free to service loadSession.
    @Test fun refreshOnlyPendingRestartRecoversBeforeMe() = pendingRestart("none")
    @Test fun pinDisarmRestartKeepsPendingOperation() = pendingRestart("pin")
    @Test fun biometricDisarmRestartKeepsPendingOperation() = pendingRestart("biometric")
    @Test fun startupReadFailureWithQueueOffersRetry() = pendingRestart("none", readFault = true)
    @Test fun retryAfterDeviceUnlockRecoversSameOperation() = pendingRestart("pin", readFault = true)
    @Test fun unavailablePendingRestartOpensMatchingVault() = pendingRestart("none", offline = true)

    private fun pendingRestart(mode: String, readFault: Boolean = false, offline: Boolean = false) {
        seedVault(); seedQueue(1)
        val pending = compose.runSessionIo {
            val tokens = repo.tokens
            val pair = com.dossiermd.data.NativeRefreshFixtures.pair()
            if (mode == "none") com.dossiermd.data.NativeRefreshFixtures.saveRefreshOnly(tokens, pair)
            else {
                tokens.save(pair)
                val plaintext = requireNotNull(tokens.credentialsToSeal(requireNotNull(tokens.refreshOwner())))
                if (mode == "pin") {
                    tokens.enablePinLock(PinLock.seal(pin, plaintext.toByteArray()), PinLock.sealFillerDuress(), pin)
                    tokens.clearMemory()
                    tokens.unlockCredentials(plaintext, tokens.beginUnlock(), pin = pin)
                } else {
                    val wrapping = SecretKeySpec(ByteArray(32) { 5 }, "AES")
                    val cipher = Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.ENCRYPT_MODE, wrapping) }
                    val sealed = AppLock.sealV2(cipher, plaintext.toByteArray())
                    tokens.enableBiometric(sealed.blob, sealed.dataKey)
                    tokens.clearMemory()
                    tokens.unlockCredentials(plaintext, tokens.beginUnlock(), biometricKey = sealed.dataKey)
                    sealed.dataKey.fill(0)
                }
            }
            tokens.prepareRefresh(requireNotNull(tokens.refreshOwner()))
            if (mode == "pin") assertTrue(tokens.disablePinLock())
            if (mode == "biometric") assertTrue(tokens.disableBiometric())
            requireNotNull(tokens.pendingRefreshRequestId())
        }
        repo = api.repository(vault) // fresh store over the same canonical item and real vault files
        assertTrue(compose.runSessionIo { repo.credentialLoadState() } is com.dossiermd.data.CredentialLoadState.RefreshOnly)
        val queueBytes = java.io.File(tmp.root, "user-1/queue.bin").readBytes()
        val authBytes = compose.runSessionIo { com.dossiermd.data.NativeRefreshFixtures.credentialBytes(repo.tokens) }
        if (readFault) repo.tokens.beforeCredentialRead = { throw android.security.keystore.UserNotAuthenticatedException() }
        val gate = ControlledResponse()
        api.onMethodResponse("auth/refresh", "POST") { gate.respond(
            if (offline) "{}" else Gson().toJson(com.dossiermd.data.NativeRefreshFixtures.pair(generation = 8)), if (offline) 503 else 200) }
        val model = testViewModel(repo).also { vm = it }
        try {
            if (readFault) {
                compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.restoreError != null }
                assertEquals("Unlock your device and try again.", model.restoreError)
                assertFalse(model.auth is AuthState.LoggedOut)
                assertTrue(java.io.File(tmp.root, "user-1/queue.bin").readBytes().contentEquals(queueBytes))
                assertTrue(compose.runSessionIo { com.dossiermd.data.NativeRefreshFixtures.credentialBytes(repo.tokens) }.contentEquals(authBytes))
                assertFalse(api.requestUrls.any { it.endsWith("auth/refresh") })
                repo.tokens.beforeCredentialRead = {}
                model.retryRestore()
            }
            compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); gate.isPending }
            assertFalse(api.requestUrls.any { it.endsWith("/me") || it.endsWith("/measurements") })
            assertFalse(model.auth is AuthState.LoggedOut)
            assertTrue(repo.tokens.pendingRefreshRequestId() == pending)
            val sent = Gson().fromJson(api.requestBodies.single { it.second == "auth/refresh" }.third,
                com.dossiermd.data.NativeRefreshRequest::class.java)
            assertTrue(sent.request_id == pending)
            assertTrue(sent.refresh_token == com.dossiermd.data.NativeRefreshFixtures.R0)
            gate.release()
            compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.auth is AuthState.LoggedIn }
            assertFalse(model.auth is AuthState.LoggedOut)
            assertNotNull(vault.read("user-1", FAMILY_ID, VaultDatasets.ME))
            val rows = compose.runSessionIo { requireNotNull(repo.offlineQueue()).snapshot() }
            assertEquals(listOf("queued-key-0"), rows.map { it.idempotencyKey })
            if (offline) {
                assertTrue(repo.tokens.pendingRefreshRequestId() == pending)
                assertFalse(api.requestUrls.any { it.endsWith("/me") })
            } else {
                assertNull(repo.tokens.pendingRefreshRequestId())
                assertEquals(8L, repo.tokens.refreshOwner()?.refreshGeneration)
            }
        } finally { gate.release(); repo.tokens.beforeCredentialRead = {} }
    }

    private fun seedVault() {
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.ME, Gson().toJson(session.me))
        vault.write(
            "user-1",
            FAMILY_ID,
            VaultDatasets.MEMBERS,
            """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""",
        )
        vault.write("user-1", FAMILY_ID, VaultDatasets.FEATURE_FLAGS, "{}")
    }

    private fun seedQueue(count: Int) = compose.runSessionIo {
        val queue = repo.offlineQueue() ?: error("No offline queue: the vault scope is unset")
        repeat(count) { index ->
            queue.enqueue(
                OfflineQueue.PendingWrite(
                    idempotencyKey = "queued-key-$index",
                    kind = "measurement",
                    familyId = FAMILY_ID,
                    pathSuffix = "measurements",
                    bodyJson = """{"member_id":"mem-1","metric_type":"weight","value":${70 + index}}""",
                    capturedAtEpochMs = 1_788_851_100_000L + index,
                ),
            )
        }
    }

    /** The lock screen after a cold start: the VM restores, finds the lock armed, and stops. */
    private fun lockedViewModel(): MainViewModel {
        val model = testViewModel(repo)
        vm = model
        compose.waitUntil(5_000) {
            ShadowLooper.idleMainLooper()
            model.locked
        }
        return model
    }

    private fun armPinLock(pending: Boolean = false) = compose.runSessionIo {
        com.dossiermd.data.NativeRefreshFixtures.armPinSession(repo.tokens, TokenPair("fixture-access", sealedRefresh), pin)
        // A retry already has a durable pending id. Its sealed predecessor must remain byte-exact.
        if (pending) repo.tokens.prepareRefresh(requireNotNull(repo.tokens.refreshOwner()))
        repo.tokens.clearMemory()
    }

    // TWIN: UnlockTests warm-session Retry regressions. Use the authenticated transport.
    @Test fun warmSessionReadFailureRecoversOnRestoreRetry() = warmReadRetry(restoreRetry = true)
    @Test fun warmSessionReadFailureRecoversOnOfflineRetry() = warmReadRetry(restoreRetry = false)

    @Test fun warmSessionReadFailureRecoversOnNextRecoveryAttempt() = warmReadRetry(restoreRetry = null)

    private fun warmReadRetry(restoreRetry: Boolean?) {
        val tokens = repo.tokens
        repo = DossierMDRepository(api.service(api.refreshClients(tokens).api), tokens, repo.health, vault = vault)
        compose.runSessionIo { tokens.save(TokenPair("fixture-access", "fixture-refresh")) }
        seedVault()
        val model = testViewModel(repo)
        vm = model
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.auth is AuthState.LoggedIn }
        model.onAppForegrounded()
        seedQueue(1)
        val owner = requireNotNull(tokens.refreshOwner())
        tokens.beforeCredentialRead = { throw java.io.IOException("fixture") }
        assertTrue(runCatching { compose.runSessionIo { repo.rawApi.me() } }.exceptionOrNull() is java.io.IOException)
        compose.runOnIdle { OfflineState.markOffline(1_234L) }
        assertVaultAndQueueSurvived(1)
        tokens.beforeCredentialRead = {}
        api.on("me", Gson().toJson(session.me.copy(display_name = "Recovered account")))
            .onMethod("families/$FAMILY_ID/measurements", "POST", """{"id":"saved-entry"}""")
        compose.runOnIdle {
            when (restoreRetry) {
                true -> model.retryRestore()
                false -> { OfflineState.retry(); model.reloadSession() }
                null -> Unit // The recovery timer must revalidate without a tap.
            }
        }
        compose.waitUntil(10_000) {
            pumpMainClock()
            (model.auth as? AuthState.LoggedIn)?.session?.me?.display_name == "Recovered account" && !OfflineState.offline
        }
        assertTrue(tokens.refreshOwner() == owner)
        assertEquals("Recovered account", compose.runSessionIo { repo.rawApi.me() }.display_name)
        compose.runSessionIo { com.dossiermd.data.offline.drainOfflineQueue(repo) { error("saved entry refused") } }
        assertEquals(0, compose.runSessionIo { repo.offlineQueue()!!.size() })
        assertTrue(api.requestIdempotencyKeys.any { it.second == "queued-key-0" })
    }

    // TWIN: UnlockTests.testPinSetupDistinguishesUnreadableOwnerAndSealableRecordFromAbsence.
    @Test fun pinSetupDistinguishesUnreadableOwnerAndSealableRecordFromAbsence() {
        compose.runSessionIo { repo.tokens.save(TokenPair("fixture-access", "fixture-refresh")) }
        val model = testViewModel(repo)
        vm = model
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.auth is AuthState.LoggedIn }
        for (failAfter in listOf(0, 2)) {
            val reads = java.util.concurrent.atomic.AtomicInteger()
            repo.tokens.beforeCredentialRead = { if (reads.incrementAndGet() > failAfter) throw java.io.IOException("fixture") }
            compose.runOnIdle { model.enablePinLock(pin, null) }
            compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); model.pinError != null }
            assertEquals("Couldn't read your saved sign-in. Try again.", model.pinError)
            assertFalse(model.pinLockEnabled)
            repo.tokens.beforeCredentialRead = {}
            assertTrue(compose.runSessionIo { repo.tokens.credentialState() } is com.dossiermd.data.CredentialLoadState.Present)
        }
        compose.runSessionIo { repo.tokens.clear() }
        compose.runOnIdle { model.enablePinLock(pin, null) }
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); model.pinError != null }
        assertEquals("No active session to protect.", model.pinError)
    }

    // TWIN: UnlockTests.testStoreBecomingUnreadableAfterStartupReadKeepsRetryAndVault.
    @Test fun storeBecomingUnreadableAfterStartupReadKeepsRetryAndVault() {
        seedVault(); seedQueue(1)
        compose.runSessionIo { repo.tokens.save(TokenPair("fixture-access", "fixture-refresh")) }
        val before = tmp.root.walkTopDown().filter { it.isFile }.associate { it.relativeTo(tmp.root).path to it.readBytes() }
        val attempted = java.util.concurrent.atomic.AtomicBoolean(false)
        api.onMethodResponse("me", "GET") {
            attempted.set(true)
            repo.tokens.beforeCredentialRead = { throw java.io.IOException("fixture") }
            okhttp3.mockwebserver.MockResponse().setResponseCode(503).setHeader("Content-Type", "application/json").setBody("{}")
        }
        val model = testViewModel(repo)
        vm = model
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.restoreError != null }
        assertTrue(attempted.get())
        assertTrue(model.auth is AuthState.Loading)
        assertEquals("Couldn't read your saved sign-in. Try again.", model.restoreError)
        before.forEach { (path, bytes) -> assertTrue(java.io.File(tmp.root, path).readBytes().contentEquals(bytes)) }
        assertVaultAndQueueSurvived(1)
        repo.tokens.beforeCredentialRead = {}
        assertTrue(compose.runSessionIo { repo.tokens.loadCredentials() } is com.dossiermd.data.CredentialLoadState.Present)
        assertEquals("fixture-refresh", compose.runSessionIo { repo.tokens.refreshToken() })
        api.onMethodResponse("me", "GET") { okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(Gson().toJson(session.me)) }
        model.retryRestore()
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.auth is AuthState.LoggedIn }
    }

    // TWIN: UnlockTests final-adoption read failures. Arm the existing storage fault only
    // after successful session loading and the reminder fences, at the last credential guard.
    @Test fun finalAdoptionReadFailureKeepsRetryAndQueuedEntries() = finalAdoptionReadFailure(false)
    @Test fun finalAdoptionDeviceLockKeepsRetryAndQueuedEntries() = finalAdoptionReadFailure(true)

    private fun finalAdoptionReadFailure(deviceLocked: Boolean) {
        val tokens = repo.tokens
        api.on("families/$FAMILY_ID/members", "[]").on("feature-flags", "{}")
        compose.runSessionIo { tokens.save(TokenPair("fixture-access", "fixture-refresh")) }
        seedVault(); seedQueue(1)
        val owner = requireNotNull(tokens.refreshOwner())
        val queueFile = java.io.File(tmp.root, "user-1/queue.bin")
        val ciphertext = queueFile.readBytes()
        val attempted = java.util.concurrent.atomic.AtomicInteger()
        tokens.beforeSessionAdoptionRead = {
            attempted.incrementAndGet()
            tokens.beforeCredentialRead = {
                if (deviceLocked) throw android.security.keystore.UserNotAuthenticatedException()
                throw java.io.IOException("fixture")
            }
        }
        try {
            val model = testViewModel(repo).also { vm = it }
            compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.restoreError != null }
            assertEquals(1, attempted.get())
            assertFalse(OfflineState.offline)
            assertTrue(model.auth is AuthState.Loading)
            assertEquals(if (deviceLocked) "Unlock your device and try again." else "Couldn't read your saved sign-in. Try again.", model.restoreError)
            assertFalse(model.refreshSignInRequired)
            assertFalse(tokens.isCurrentRejection())
            assertTrue(queueFile.readBytes().contentEquals(ciphertext))
            assertVaultAndQueueSurvived(1)
            tokens.beforeSessionAdoptionRead = {}
            tokens.beforeCredentialRead = {}
            compose.runOnIdle { model.retryRestore() }
            compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.auth is AuthState.LoggedIn }
            assertNull(model.restoreError)
            assertTrue(tokens.refreshOwner() == owner)
            assertTrue(queueFile.readBytes().contentEquals(ciphertext))
            assertVaultAndQueueSurvived(1)
            assertFalse(api.requestUrls.any { it.contains("auth/refresh") })
        } finally {
            tokens.beforeSessionAdoptionRead = {}
            tokens.beforeCredentialRead = {}
        }
    }

    // TWIN: UnlockTests warm-unlock final-adoption failures. Start with an adopted session,
    // idle-lock it, then fail ONLY the last credential read after the PIN ceremony and mint.
    @Test fun warmUnlockFinalReadFailureKeepsLockRetryAndQueuedEntries() = warmUnlockFinalReadFailure(false)
    @Test fun warmUnlockFinalDeviceLockKeepsLockRetryAndQueuedEntries() = warmUnlockFinalReadFailure(true)

    private fun warmUnlockFinalReadFailure(deviceLocked: Boolean) {
        api.on("auth/refresh", Gson().toJson(TokenPair("fixture-access", "fixture-refresh")))
            .on("families/$FAMILY_ID/members", "[]").on("feature-flags", "{}")
        seedVault()
        armPinLock()
        val model = lockedViewModel()
        compose.runOnIdle { model.unlockWithPin(pin) }
        compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); !model.unlocking && !model.locked }
        assertTrue(model.auth is AuthState.LoggedIn)
        seedQueue(1)
        compose.runOnIdle {
            model.setLockTimeout(0)
            model.onAppBackgrounded()
            model.setLockTimeout(1)
            model.onAppForegrounded()
        }
        assertTrue(model.locked)
        assertTrue(model.auth is AuthState.LoggedIn)
        val meReads = api.requests.count { it == "GET me" }
        val queueFile = java.io.File(tmp.root, "user-1/queue.bin")
        val ciphertext = queueFile.readBytes()
        val tokens = repo.tokens
        val attempted = java.util.concurrent.atomic.AtomicInteger()
        val generation = java.util.concurrent.atomic.AtomicLong()
        tokens.beforeSessionAdoptionRead = {
            attempted.incrementAndGet()
            generation.set(tokens.sessionOwnerGeneration())
            tokens.beforeCredentialRead = {
                if (deviceLocked) throw android.security.keystore.UserNotAuthenticatedException()
                throw java.io.IOException("fixture")
            }
        }
        try {
            compose.renderScreen { PinLockScreen(model) }
            compose.onNode(hasSetTextAction()).performTextInput(pin)
            compose.onNodeWithText("Unlock").performClick()
            compose.waitUntil(20_000) {
                ShadowLooper.idleMainLooper()
                attempted.get() > 0 && (model.pinError != null || model.restoreError != null)
            }
            assertEquals(1, attempted.get())
            assertTrue("A failed final read must keep the lock screen", model.locked)
            assertFalse("The lock-screen retry must not stay busy", model.unlocking)
            assertTrue(model.auth is AuthState.LoggedIn)
            assertNull(model.restoreError)
            val message = if (deviceLocked) "Unlock your device and try again." else "Couldn't read your saved sign-in. Try again."
            assertEquals(message, model.pinError)
            compose.onNodeWithText(message).assertIsDisplayed()
            compose.onNode(hasSetTextAction()).performTextInput(pin)
            compose.onNodeWithText("Unlock").assertIsEnabled()
            assertEquals(generation.get(), tokens.sessionOwnerGeneration())
            assertFalse(model.refreshSignInRequired)
            assertFalse(tokens.isCurrentRejection())
            assertTrue(queueFile.readBytes().contentEquals(ciphertext))
            assertVaultAndQueueSurvived(1)
            assertEquals(0, vault.openedCount())
            tokens.beforeSessionAdoptionRead = {}
            tokens.beforeCredentialRead = {}
            compose.onNodeWithText("Unlock").performClick()
            compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); !model.unlocking && !model.locked }
            assertNull(model.pinError)
            assertNull(model.restoreError)
            val restored = (model.auth as AuthState.LoggedIn).session
            assertEquals(session.me.id, restored.me.id)
            assertEquals(FAMILY_ID, restored.activeFamilyId)
            assertEquals(meReads, api.requests.count { it == "GET me" })
            assertTrue(queueFile.readBytes().contentEquals(ciphertext))
            assertVaultAndQueueSurvived(1)
            assertSealedSessionKept()
        } finally {
            tokens.beforeSessionAdoptionRead = {}
            tokens.beforeCredentialRead = {}
        }
    }

    // TWIN: UnlockTests.testStaleAdoptionSkipsUnavailableCredentials.
    @Test fun staleAdoptionSkipsUnavailableCredentials() {
        compose.runSessionIo { repo.tokens.save(TokenPair("fixture-access", "fixture-refresh")) }
        val owner = requireNotNull(repo.tokens.refreshOwner())
        repo.tokens.beforeCredentialRead = { error("stale adoption read credentials") }
        try {
            assertFalse(repo.tokens.withSessionAdoption(owner.generation - 1) { error("stale session adopted") })
        } finally { repo.tokens.beforeCredentialRead = {} }
        assertTrue(repo.tokens.refreshOwner() == owner)
    }

    // TWIN: UnlockTests.testDeviceLockedStartupUsesDeviceUnlockCopy.
    @Test fun deviceLockedStartupUsesDeviceUnlockCopy() {
        seedVault(); seedQueue(1)
        compose.runSessionIo { repo.tokens.save(TokenPair("fixture-access", "fixture-refresh")) }
        repo.tokens.beforeCredentialRead = { throw android.security.keystore.UserNotAuthenticatedException() }
        val model = testViewModel(repo)
        vm = model
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); model.restoreError != null }
        assertEquals("Unlock your device and try again.", model.restoreError)
        assertTrue(model.auth is AuthState.Loading)
        assertVaultAndQueueSurvived(1)
        repo.tokens.beforeCredentialRead = {}
    }

    @Test fun unreadableCredentialsKeepTheQueuedVaultAndRetryTheSameOperation() {
        compose.runSessionIo {
            repo.tokens.save(TokenPair("fixture-access", "fixture-refresh"))
            repo.tokens.prepareRefresh(requireNotNull(repo.tokens.refreshOwner()))
        }
        val pending = repo.tokens.pendingRefreshRequestId()
        seedVault(); seedQueue(1)
        val requests = api.requestUrls.size
        repo.tokens.beforeCredentialRead = { throw java.io.IOException("fixture") }
        val model = testViewModel(repo)
        vm = model
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); model.restoreError != null }
        assertEquals("Couldn't read your saved sign-in. Try again.", model.restoreError)
        assertTrue(model.auth is AuthState.Loading)
        assertEquals(requests, api.requestUrls.size)
        assertVaultAndQueueSurvived(1)
        repo.tokens.beforeCredentialRead = {}
        assertTrue(compose.runSessionIo { repo.tokens.loadCredentials() } is com.dossiermd.data.CredentialLoadState.Present)
        assertTrue(repo.tokens.pendingRefreshRequestId() == pending)
        model.retryRestore()
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.auth is AuthState.LoggedIn }
    }

    @Test fun aColdLockScreenClearsTheSavedDoseTimes() {
        seedVault(); armPinLock()
        // The fixture's own teardown clears them too, so let it end first.
        compose.runSessionIo { repo.tokens.reminderPublication.currentRetirement?.finish() }
        compose.runSessionIo { repo.tokens.setDoseSlots("1,2026-10-19,UTC,1,0,sup-1") }
        lockedViewModel()
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); compose.runSessionIo { repo.tokens.doseSlots() } == null }
    }

    @Test fun aStorageFailureOnThePinScreenKeepsItsSessionAndQueuedEntries() {
        seedVault(); seedQueue(1); armPinLock()
        val before = sealedBlob()
        val model = lockedViewModel()
        val requests = api.requestUrls.size
        repo.tokens.beforeCredentialRead = { throw java.io.IOException("fixture") }
        model.unlockWithPin(pin)
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); !model.unlocking }
        assertTrue(model.locked)
        assertEquals("Couldn't read your saved sign-in. Try again.", model.pinError)
        assertEquals(requests, api.requestUrls.size)
        assertVaultAndQueueSurvived(1)
        repo.tokens.beforeCredentialRead = {}
        assertTrue(sealedBlob() == before)
        model.unlockWithPin(pin)
        compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); !model.unlocking && !model.locked }
    }

    // TWIN: UnlockTests.testStoreBecomingUnreadableAfterUnlockKeepsCiphertextKeyAndCredentials.
    @Test fun storeBecomingUnreadableAfterUnlockKeepsCiphertextKeyAndCredentials() {
        seedVault(); seedQueue(1); armPinLock(pending = true)
        val before = sealedBlob()
        val files = tmp.root.walkTopDown().filter { it.isFile }.associate { it.relativeTo(tmp.root).path to it.readBytes() }
        assertTrue(files.keys.any { it.endsWith("vault.key") })
        val model = lockedViewModel()
        val handedOver = java.util.concurrent.atomic.AtomicBoolean(false)
        api.onMethodResponse("auth/refresh", "POST") {
            // A request proves REAL unlock already installed the refresh and held PIN.
            handedOver.set(repo.tokens.refreshOwner() != null)
            repo.tokens.beforeCredentialRead = { throw java.io.IOException("fixture") }
            okhttp3.mockwebserver.MockResponse().setResponseCode(503).setHeader("Content-Type", "application/json").setBody("{}")
        }
        model.unlockWithPin(pin)
        compose.waitUntil(20_000) { pumpMainClock(); !model.unlocking }
        assertTrue(handedOver.get())
        assertTrue(model.locked)
        assertFalse(model.auth is AuthState.LoggedOut)
        assertEquals("Couldn't read your saved sign-in. Try again.", model.pinError)
        files.forEach { (path, bytes) -> assertTrue("vault file changed: $path", java.io.File(tmp.root, path).readBytes().contentEquals(bytes)) }
        assertVaultAndQueueSurvived(1)
        repo.tokens.beforeCredentialRead = {}
        assertTrue(sealedBlob() == before)
        assertTrue(compose.runSessionIo { repo.tokens.loadCredentials() } is com.dossiermd.data.CredentialLoadState.Locked)
    }

    // TWIN: UnlockTests.testRetiredUnlockTailCannotRefreshCurrentCredentials.
    @Test fun retiredUnlockTailCannotRefreshCurrentCredentials() {
        seedVault(); armPinLock()
        val model = lockedViewModel()
        compose.runSessionIo {
            val proof = repo.tokens.beginUnlock()
            repo.tokens.unlockCredentials(String(requireNotNull(PinLock.open(pin, proof.payload))), proof, pin = pin)
        }
        val owner = repo.tokens.refreshOwner()
        val before = api.requestUrls.size
        compose.runSessionIo { model.finishUnlock(Long.MIN_VALUE) { error("a retired attempt changed the error") } }
        assertEquals(before, api.requestUrls.size)
        assertTrue(repo.tokens.refreshOwner() == owner)
        assertTrue(model.locked)
    }

    private fun assertVaultAndQueueSurvived(queued: Int) {
        assertEquals("user-1" to FAMILY_ID, vault.activeScope())
        assertNotNull("The vault snapshot was wiped", vault.read("user-1", FAMILY_ID, VaultDatasets.ME))
        assertEquals(queued, compose.runSessionIo { repo.offlineQueue()?.snapshot()?.size ?: 0 })
    }

    /** After an unlock the refresh token is the live one, in memory. */
    private fun assertRefreshTokenKept() =
        assertNotNull("The session was cleared", compose.runSessionIo { repo.tokens.refreshToken() })

    /** While still locked it is the sealed blob on disk — memory holds nothing yet. */
    private fun assertSealedSessionKept() =
        assertNotNull("The sealed session was cleared", compose.runSessionIo { repo.tokens.pinSealedRefresh() })

    private fun sealedBlob(): String? = compose.runSessionIo { repo.tokens.pinSealedRefresh() }

    /** The refresh token the next PIN unlock would get back. */
    private fun sealedPlaintext(): String? = sealedBlob()?.let { PinLock.open(pin, it) }?.let {
        com.dossiermd.data.CredentialRecord.decodeUnlocked(String(it), api.baseUrl).refresh_token
    }

    private var lastClockTick = System.nanoTime()

    /** MockWebServer body delays run on the wall clock while Robolectric's main clock is paused:
     *  advance the main clock [scale] times faster than the wall, so a deadline scheduled on Main
     *  (the unlock's refresh) can fire. */
    private fun pumpMainClock(scale: Long = 1) {
        val now = System.nanoTime()
        val elapsed = (now - lastClockTick) / 1_000_000L
        lastClockTick = now
        ShadowLooper.idleMainLooper(elapsed * scale, java.util.concurrent.TimeUnit.MILLISECONDS)
    }

    // --- The unlock itself -------------------------------------------------------------

    @Test fun pinUnlockWithNoNetworkOpensFromTheVaultAndKeepsTheQueue() {
        seedVault()
        armPinLock()
        seedQueue(2)
        val model = lockedViewModel()
        // The network is gone, not merely slow: every call now fails at connect.
        api.stop()

        model.unlockWithPin(pin)

        compose.waitUntil(20_000) {
            ShadowLooper.idleMainLooper()
            !model.unlocking && model.auth is AuthState.LoggedIn
        }
        // The predicate the old code branched on. It is false here BY CONSTRUCTION — an unlock
        // holds only the refresh token — which is why this path signed every offline user out.
        assertFalse(
            "hasSession() is an access-token test and must never decide a sign-out",
            compose.runSessionIo { repo.hasSession() },
        )
        assertFalse(model.locked)
        assertTrue("Opened without the offline vault", OfflineState.offline)
        assertEquals("Robert Ellison", (model.auth as AuthState.LoggedIn).session.me.display_name)
        assertVaultAndQueueSurvived(queued = 2)
        assertRefreshTokenKept()
    }

    /** The sign-in form can be up while an unlock is still reading its session. A sign-in started
     *  there ends the unlock first: both used to decide what the phone holds at the same time.
     *  TWIN: iOS UnlockTests.testASignInEndsAnUnlockStillReadingItsSession. */
    @Test fun aSignInEndsAnUnlockStillReadingItsSession() {
        api.on("auth/refresh", Gson().toJson(TokenPair("fixture-access", "fixture-refresh")))
        val unlockRead = ControlledResponse()
        api.onMethodResponse("me", "GET") { unlockRead.respond(Gson().toJson(session.me)) }
        seedVault()
        armPinLock()
        val model = lockedViewModel()
        try {
            compose.runOnIdle { model.unlockWithPin(pin) }
            compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); unlockRead.isPending }
            val unlock = ReflectionHelpers.getField<kotlinx.coroutines.Job>(model, "unlockJob")
            assertFalse("precondition: the unlock must still be reading", unlock.isCompleted)
            compose.runOnIdle { model.signInWithPassword() }
            compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.auth == AuthState.LoggedOut }

            val asked = java.util.concurrent.CountDownLatch(1)
            val overlapped = java.util.concurrent.atomic.AtomicBoolean()
            api.onOpaqueSignIn("fixture-password") {
                overlapped.set(!unlock.isCompleted)
                asked.countDown()
                okhttp3.mockwebserver.MockResponse().setResponseCode(503)
            }
            compose.runOnIdle { model.login("robert@example.com", "fixture-password") }
            compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); asked.count == 0L }

            assertFalse("the sign-in ran beside the unlock", overlapped.get())
            assertTrue("the unlock ended by itself, so this proves nothing", unlock.isCancelled)
        } finally {
            unlockRead.release()
            resetOpaqueSignIn()
        }
    }

    @Test fun instantLocksOnBackgroundWithoutAForegroundEvent() {
        seedVault()
        armPinLock()
        val model = lockedViewModel()
        api.stop()
        model.unlockWithPin(pin)
        compose.waitUntil(20_000) {
            ShadowLooper.idleMainLooper()
            !model.unlocking && model.auth is AuthState.LoggedIn
        }
        assertFalse(model.locked)

        compose.runOnIdle {
            model.setLockTimeout(0)
            model.onAppBackgrounded()
        }

        assertTrue(model.locked)
        assertNull(compose.runSessionIo { repo.tokens.refreshToken() })
        compose.waitUntil(5_000) {
            ShadowLooper.idleMainLooper()
            compose.runSessionIo { repo.tokens.lockDueAtMs() } != null
        }
        assertTrue(compose.runSessionIo { repo.tokens.lockDueAtMs()!! <= System.currentTimeMillis() })
    }

    @Test fun anUnlockFinishingInBackgroundKeepsTheWidgetLockDeadline() {
        seedVault()
        armPinLock()
        val model = lockedViewModel()
        api.stop()
        compose.runOnIdle {
            model.setLockTimeout(0)
            model.onAppBackgrounded()
            model.unlockWithPin(pin)
        }
        compose.waitUntil(20_000) {
            ShadowLooper.idleMainLooper()
            !model.unlocking && model.auth is AuthState.LoggedIn
        }
        val publish = ReflectionHelpers.getField<kotlinx.coroutines.Job>(model, "widgetLockPolicyJob")
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); publish.isCompleted }

        val due = compose.runSessionIo { repo.tokens.lockDueAtMs() }
        assertNotNull("a late unlock must not remove the background deadline", due)
        assertTrue(due!! <= System.currentTimeMillis())
    }

    @Test fun biometricUnlockWithNoNetworkKeepsTheSessionToo() {
        // AppLock's own cipher comes from the hardware Keystore, which Robolectric has no
        // backing for. AppLock.seal/open take ANY authenticated cipher, so a plain AES-GCM key
        // stands in for the one BiometricPrompt would have handed back.
        val key = SecretKeySpec(ByteArray(32) { 9 }, "AES")
        val encrypt = Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.ENCRYPT_MODE, key) }
        val blob = AppLock.seal(encrypt, sealedRefresh.toByteArray())
        val decrypt = Cipher.getInstance("AES/GCM/NoPadding").apply {
            init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, AppLock.ivOf(blob)))
        }
        val model = testViewModel(repo)
        vm = model
        // A tokenless restore settles on logged out (and clears the vault on its way), so the
        // armed lock + snapshot are set up after it, exactly as a real re-arm would leave them.
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); model.auth == AuthState.LoggedOut }
        seedVault()
        seedQueue(1)
        compose.runSessionIo {
            repo.tokens.save(TokenPair("fixture-access", sealedRefresh))
            repo.tokens.enableBiometric(blob)
            repo.tokens.clearMemory()
        }
        api.stop()

        // The tail both unlock paths share, entered exactly as the biometric prompt enters it.
        val proof = compose.runSessionIo { repo.tokens.beginUnlock() }
        ReflectionHelpers.callInstanceMethod<Any>(
            model,
            "onUnlocked",
            ReflectionHelpers.ClassParameter.from(Cipher::class.java, decrypt),
            ReflectionHelpers.ClassParameter.from(String::class.java, blob),
            ReflectionHelpers.ClassParameter.from(Long::class.javaPrimitiveType!!,
                ReflectionHelpers.getField<com.dossiermd.widget.UnlockLifecycle>(model, "unlockLifecycle").epoch),
            ReflectionHelpers.ClassParameter.from(com.dossiermd.data.TokenStore.UnlockProof::class.java, proof),
        )

        compose.waitUntil(20_000) {
            ShadowLooper.idleMainLooper()
            !model.unlocking && model.auth is AuthState.LoggedIn
        }
        assertTrue(OfflineState.offline)
        assertFalse(model.locked)
        assertVaultAndQueueSurvived(queued = 1)
        assertRefreshTokenKept()
    }

    @Test fun passwordFallbackRetiresUnlockBeforeSuspendedCleanup() {
        val model = compose.loggedInTestViewModel(repo, session).also { vm = it }
        val lifecycle = ReflectionHelpers.getField<com.dossiermd.widget.UnlockLifecycle>(model, "unlockLifecycle")
        compose.runOnIdle {
            val attempt = lifecycle.epoch
            model.signInWithPassword()
            assertFalse("Use password must immediately retire a pending unlock", lifecycle.isCurrent(attempt))
        }
    }

    @Test fun tokenTeardownRetiresUnlockBeforeClearingData() {
        val model = compose.loggedInTestViewModel(repo, session).also { vm = it }
        val lifecycle = ReflectionHelpers.getField<com.dossiermd.widget.UnlockLifecycle>(model, "unlockLifecycle")
        compose.runOnIdle {
            val attempt = lifecycle.epoch
            requireNotNull(repo.tokens.onSessionEnding).invoke()
            assertFalse("Teardown must retire a pending unlock before any suspended cleanup", lifecycle.isCurrent(attempt))
        }
    }

    // TWIN: iOS UnlockTests shade lifecycle cases. Also the worker retirement fence.
    @Test fun ordinaryLockClearsRemindersExactlyOnce() {
        val model = compose.loggedInTestViewModel(repo, session).also { vm = it }
        armPinLock()
        repo.tokens.setMemoryTokens("access", sealedRefresh)
        adoptTestSession(model, session)
        val shade = seedShade()

        compose.runOnIdle { ReflectionHelpers.callInstanceMethod<Any>(model, "lockNow") }

        assertTrue(model.locked)
        assertShadeClearedOnce(shade)
    }

    private fun adoptTestSession(model: MainViewModel, next: com.dossiermd.data.Session) {
        val adoption = model.viewModelScope.async {
            model.adoptReminderSession(next)
        }
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); adoption.isCompleted }
        assertTrue(compose.runSessionIo { adoption.awaitWithTimeout() })
    }

    @Test fun familyRoundtripClearsRemindersOncePerChangedScope() {
        val model = compose.loggedInTestViewModel(repo, session).also { vm = it }
        compose.runSessionIo { repo.tokens.save(TokenPair("access", sealedRefresh)) }
        adoptTestSession(model, session)
        for (familyId in listOf("family-2", FAMILY_ID)) {
            val shade = seedShade()
            val next = session.copy(activeFamilyId = familyId)
            adoptTestSession(model, next)
            assertShadeClearedOnce(shade)

            adoptTestSession(model, next)
            assertShadeClearedOnce(shade)
        }
    }

    // TWIN: iOS PendingLeaveRecoveryTests leave-copy/lock/duress/logout/warm-unlock regressions.
    private fun acceptLeaveForLifecycle(): MainViewModel {
        val model = compose.loggedInTestViewModel(repo, session)
        vm = model
        seedVault()
        compose.runSessionIo {
            com.dossiermd.data.NativeRefreshFixtures.armPinSession(repo.tokens, TokenPair("old-access", sealedRefresh), pin,
                PinLock.sealDuress("135790"))
        }
        adoptTestSession(model, session)
        api.on("auth/close-account/preview", """{"erase":[],"shared":[{"family_id":"$FAMILY_ID","name":"Shared household","is_last_owner":false,"candidates":[]}]}""")
            .on("auth/2fa/status", """{"enabled":false}""")
            .onMethod("families/$FAMILY_ID/leave", "POST", """{"request_id":"leave-1","copy_family_id":"fam-2","recovery_code":"one two three four"}""", statusCode = 202)
            .on("erasure-requests/leave-1", """{"id":"leave-1","scope":"person","status":"accepted","accepted_at":"2026-10-04T00:00:00Z"}""")
            .on("me", "{}", statusCode = 503, bodyDelayMs = 2000)
        compose.renderScreen {
            var open by androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf(true) }
            if (open && !model.locked && model.auth is AuthState.LoggedIn)
                LeaveFamilyDialog(model, FAMILY_ID, "Shared household", onDismiss = { open = false })
            LeaveFamilyResultHost(model)
        }
        compose.awaitText("Your password")
        compose.onNodeWithText("Your password").performScrollTo().performTextInput("test-password")
        compose.onNodeWithContentDescription("Take a copy into a new personal family").performScrollTo().performClick()
        compose.onNodeWithText("Leave family", substring = false).performClick()
        compose.awaitText("Copy recovery phrase")
        compose.waitUntil(5000) { pumpMainClock(); api.requests.contains("GET me") }
        return model
    }

    private fun lockLeave(model: MainViewModel) {
        compose.runOnIdle { ReflectionHelpers.callInstanceMethod<Any>(model, "lockNow") }
        assertTrue(model.locked)
        // The next phase seeds a duress/unlock notice; it must not count the ordinary lock's
        // still-running clear as a second clear by that next lifecycle boundary.
        compose.waitUntil(10_000) {
            ShadowLooper.idleMainLooper()
            repo.tokens.reminderPublication.currentRetirement?.isFinished == true
        }
    }

    private fun assertLeaveStateCleared(model: MainViewModel) {
        assertNull(model.acceptedLeave)
        assertNull(ReflectionHelpers.getField<String?>(model, "leaveSessionFamilyId"))
        assertNull(ReflectionHelpers.getField<kotlinx.coroutines.Job?>(model, "leaveSessionJob"))
        assertFalse(model.leaveSessionRefreshing)
        assertFalse(model.leaveSessionRefreshFailed)
        compose.onNodeWithText("Copy recovery phrase").assertDoesNotExist()
        assertEquals(1, api.requests.count { it == "POST families/$FAMILY_ID/leave" })
    }

    @Test fun aLeaveCopyThenLockAndDuressClearsReceiptAndCannotPresentTheResult() {
        val model = acceptLeaveForLifecycle()
        lockLeave(model)
        val shade = seedShade()
        compose.runOnIdle { model.unlockWithPin("135790") }
        compose.waitUntil(20_000) { pumpMainClock(); !model.unlocking && model.auth is AuthState.LoggedOut }
        assertLeaveStateCleared(model)
        assertShadeClearedOnce(shade)
    }

    @Test fun logoutImmediatelyClearsTheLeaveReceiptAndCancelsAdoption() {
        val model = acceptLeaveForLifecycle()
        val shade = seedShade()
        compose.runOnIdle {
            model.logout()
            assertNull("logout kept the one-time recovery phrase during server cleanup", model.acceptedLeave)
        }
        compose.waitUntil(10_000) { pumpMainClock(); model.auth is AuthState.LoggedOut }
        assertLeaveStateCleared(model)
        assertShadeClearedOnce(shade)
    }

    @Test fun onlineWarmUnlockResumesAdoptionInterruptedByLockWithoutReposting() {
        val model = acceptLeaveForLifecycle()
        lockLeave(model)
        compose.waitUntil(5000) { pumpMainClock(); !model.leaveSessionRefreshing }
        api.onMethod("auth/refresh", "POST", rotatedPair)
            .on("me", Gson().toJson(session.me.copy(units = listOf(UnitDto("fam-2", "Remaining family", role = "viewer")))))
            .on("families/fam-2/members", "[]").on("families/fam-2/usage", "{}").on("feature-flags", "{}")
        compose.runOnIdle { OfflineState.markOnline(); model.unlockWithPin(pin) }
        compose.waitUntil(10_000) {
            pumpMainClock()
            !model.locked && !model.leaveSessionRefreshing &&
                (model.auth as? AuthState.LoggedIn)?.session?.activeFamilyId == "fam-2"
        }
        assertFalse(model.leaveSessionRefreshFailed)
        assertNotNull(model.acceptedLeave)
        compose.onNodeWithText("Copy recovery phrase").assertExists()
        assertEquals(1, api.requests.count { it == "POST families/$FAMILY_ID/leave" })
    }

    @Test fun anotherUsersReceiptCannotPresentOrStartAdoption() {
        val model = compose.loggedInTestViewModel(repo, session)
        vm = model
        val other = AcceptedLeave("other-user", FAMILY_ID, "Shared household", com.dossiermd.data.LeaveFamilyOut(recovery_code = "one two three four")) {}
        compose.runOnIdle { model.acceptedLeave = other }
        compose.renderScreen { LeaveFamilyResultHost(model) }
        assertFalse(model.canPresentAcceptedLeave)
        compose.onNodeWithText("Copy recovery phrase").assertDoesNotExist()
        compose.runOnIdle { model.refreshAfterLeave(); model.acceptLeave(other) }
        assertNull(model.acceptedLeave)
        assertFalse(model.leaveSessionRefreshing)
        assertFalse(api.requests.contains("GET me"))
    }

    @Test fun lateAcceptanceCannotRepopulateReceiptAfterLogoutStarts() {
        val model = acceptLeaveForLifecycle()
        val accepted = model.acceptedLeave!!
        compose.runOnIdle {
            model.logout()
            model.acceptLeave(accepted)
            assertNull(model.acceptedLeave)
            assertFalse(model.canPresentAcceptedLeave)
        }
        compose.waitUntil(10_000) { pumpMainClock(); model.auth is AuthState.LoggedOut }
        assertLeaveStateCleared(model)
    }

    @Test fun aPendingLeaveMintsAccessBeforeAdoptionAfterAnOfflinePinUnlock() {
        val model = compose.loggedInTestViewModel(repo, session)
        vm = model
        seedVault()
        armPinLock()
        repo.tokens.setMemoryTokens("old-access", sealedRefresh)
        // Observe real AuthInterceptor headers so a tokenless fake /me cannot hide a missing
        // mint. FakeApi.requests records both this API client and the dedicated refresh client;
        // this interceptor only sees the API calls.
        val wire = java.util.concurrent.ConcurrentLinkedQueue<Pair<String, String>>()
        val client = api.refreshClients(repo.tokens).api.newBuilder().addInterceptor { chain ->
            val request = chain.request()
            wire.add("${request.method} ${request.url.encodedPath.trimStart('/')}" to
                request.header("Authorization").orEmpty())
            chain.proceed(request)
        }.build()
        repo.rebindApi(api.service(client))
        val leave = "families/$FAMILY_ID/leave"
        api.on("auth/close-account/preview", """{"erase":[],"shared":[{"family_id":"$FAMILY_ID","name":"Shared household","is_last_owner":false,"candidates":[]}]}""")
            .on("auth/2fa/status", """{"enabled":false}""")
            // The dialog proves the password first, which needs the account's email.
            .on("me", Gson().toJson(session.me))
            .on("auth/vault-keys", """{"user_id":"u-1","has_secret_key":false,"vault_epoch":{}}""")
            .onPasswordProof(FakeOpaqueAccount(session.me.email, "test-password"))
            .onMethodResponse(leave, "POST") {
                api.on("me", "{}", statusCode = 503)
                okhttp3.mockwebserver.MockResponse().setResponseCode(202).setHeader("Content-Type", "application/json")
                    .setBody("""{"recovery_code":"one two three four"}""")
            }
        compose.renderScreen {
            var open by androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf(true) }
            if (open) LeaveFamilyDialog(model, FAMILY_ID, "Shared household", onDismiss = { open = false })
            LeaveFamilyResultHost(model)
        }
        compose.awaitText("Your password")
        compose.onNodeWithText("Your password").performScrollTo().performTextInput("test-password")
        compose.onNodeWithText("Leave family", substring = false).performClick()
        compose.awaitText("Copy recovery phrase")
        compose.waitUntil(10_000) {
            pumpMainClock(scale = 4)
            model.leaveSessionRefreshFailed && !model.leaveSessionRefreshing
        }
        compose.runOnIdle { ReflectionHelpers.callInstanceMethod<Any>(model, "lockNow") }
        assertTrue(model.locked)
        assertNull(compose.runSessionIo { repo.tokens.accessToken() })
        api.onMethod("auth/refresh", "POST", "{}", statusCode = 503)
        compose.runOnIdle { OfflineState.markOffline(1_234L); model.unlockWithPin(pin) }
        compose.waitUntil(20_000) { pumpMainClock(); !model.unlocking && !model.locked }
        assertTrue(model.auth is AuthState.LoggedIn)
        assertNull("An offline unlock holds only the refresh token", compose.runSessionIo { repo.tokens.accessToken() })
        assertRefreshTokenKept()
        assertNotNull("Lock/unlock must retain the accepted leave", model.acceptedLeave)
        compose.onNodeWithText("one", substring = false).assertIsDisplayed()

        api.onMethod("auth/refresh", "POST", rotatedPair, statusCode = 200)
            .on("me", Gson().toJson(session.me.copy(units = listOf(UnitDto("fam-2", "Remaining family", role = "viewer")))))
            .on("families/fam-2/members", """[{"id":"mem-2","display_name":"Robert Ellison","is_self":true}]""")
            .on("families/fam-2/usage", "{}")
            .on("feature-flags", "{}")
        wire.clear()
        api.requests.clear()
        compose.runOnIdle { OfflineState.retry(); model.onAppForegrounded(); model.reloadSession() }
        compose.waitUntil(10_000) {
            pumpMainClock()
            !model.leaveSessionRefreshing && (model.auth as? AuthState.LoggedIn)?.session?.activeFamilyId == "fam-2"
        }
        assertEquals("Recovery must mint before reading the changed session",
            listOf("POST auth/refresh", "GET me"), api.requests.take(2))
        assertEquals("Bearer new-access", wire.first { it.first == "GET me" }.second)
        assertEquals("new-access", compose.runSessionIo { repo.tokens.accessToken() })
        assertFalse(model.leaveSessionRefreshFailed)
        compose.onNodeWithText("one", substring = false).assertIsDisplayed()
        assertEquals("Recovery must never re-post the accepted leave", 1,
            api.requestBodies.count { it.first == "POST" && it.second == leave })
    }

    // --- The PIN screen's "Use password instead" ---------------------------------------

    @Test fun pinFallbackConfirmsAndNamesTheEntriesItWouldDelete() {
        seedVault()
        armPinLock()
        seedQueue(3)
        val model = lockedViewModel()
        compose.renderScreen { PinLockScreen(model) }

        compose.onNodeWithText("Use password instead").performClick()

        compose.awaitText("3 entries saved on this device have not been sent yet.")
        compose.onNodeWithText("Signing out deletes them.", substring = true).assertIsDisplayed()
        // Nothing was signed out: the button asks first now.
        assertTrue("The PIN screen signed out before the user confirmed", model.locked)
        assertVaultAndQueueSurvived(queued = 3)
        assertSealedSessionKept()

        compose.onNodeWithText("Cancel").performClick()
        compose.waitUntil(5_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        assertVaultAndQueueSurvived(queued = 3)
        assertSealedSessionKept()
    }

    @Test fun confirmingTheFallbackSignsOutAndClearsTheDevice() {
        seedVault()
        armPinLock()
        seedQueue(1)
        val model = lockedViewModel()
        compose.renderScreen { PinLockScreen(model) }
        compose.onNodeWithText("Use password instead").performClick()
        compose.awaitText("1 entry saved on this device has not been sent yet.")

        compose.onNodeWithText("Sign out").performClick()

        compose.waitUntil(10_000) {
            ShadowLooper.idleMainLooper()
            model.auth == AuthState.LoggedOut
        }
        assertNull("Signing out kept the offline vault", vault.activeScope())
    }

    @Test fun theUnlockButtonStillTakesATypedPin() {
        seedVault()
        armPinLock()
        val model = lockedViewModel()
        api.stop()
        compose.renderScreen { PinLockScreen(model) }

        compose.onNode(hasSetTextAction()).performTextInput(pin)
        compose.onNodeWithText("Unlock").performClick()

        compose.waitUntil(20_000) {
            ShadowLooper.idleMainLooper()
            !model.unlocking && !model.locked && model.auth is AuthState.LoggedIn
        }
        assertFalse(model.locked)
    }

    // --- The PIN lock carries the rotated refresh token to disk --------------------------
    //
    // The sealed refresh JWT carries its own 30-day `exp`. A blob sealed only when the lock was
    // armed failed every unlock 30 days later with DossierMD's JSON 401: REJECTED, and the
    // sign-out wiped the vault and the unsent queue. These drive the real unlock
    // (unlockWithPin → finishUnlock → TokenStore.resealPinRefresh), not the store alone.

    private val rotatedRefresh = "rotated.refresh.token"
    private val rotatedPair = """{"access_token":"new-access","refresh_token":"$rotatedRefresh","token_type":"bearer"}"""

    // TWIN: iOS UnlockTests.testAnsweredFlag404CannotUnlockWithSavedEnablement.
    @Test fun answeredFlag404CannotUnlockWithSavedEnablement() {
        seedVault(); seedQueue(1)
        vault.write("user-1", FAMILY_ID, VaultDatasets.FEATURE_FLAGS, "{\"genetics\":true}")
        api.onMethod("auth/refresh", "POST", rotatedPair)
            .on("families/$FAMILY_ID/members", "[]")
            .on("feature-flags", "{\"detail\":\"feature not available\"}", statusCode = 404)
        armPinLock()
        val model = lockedViewModel()
        val before = tmp.root.walkTopDown().filter { it.isFile }.associate {
            it.relativeTo(tmp.root).path to it.readBytes().toList()
        }
        compose.runOnIdle { model.unlockWithPin(pin) }
        compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); !model.unlocking && (model.pinError != null || !model.locked) }
        assertTrue(model.locked)
        assertTrue(model.auth is AuthState.Loading)
        assertEquals("Couldn't check which pages are available. Try again.", model.pinError)
        assertFalse(model.refreshSignInRequired)
        val after = tmp.root.walkTopDown().filter { it.isFile }.associate {
            it.relativeTo(tmp.root).path to it.readBytes().toList()
        }
        assertTrue("A policy refusal must preserve the vault and queue", before == after)
        assertSealedSessionKept()
        assertFalse(api.requests.any { it.contains("usage") || it.contains("measurements") })
    }

    @Test fun anOnlinePinUnlockReSealsTheRotatedRefreshToken() {
        seedVault()
        api.onMethod("auth/refresh", "POST", rotatedPair)
            .on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("feature-flags", "{}")
        armPinLock()
        val armed = sealedBlob()
        val model = lockedViewModel()

        model.unlockWithPin(pin)

        compose.waitUntil(20_000) {
            ShadowLooper.idleMainLooper()
            !model.unlocking && model.auth is AuthState.LoggedIn
        }
        // The re-seal runs after the unlock opens (two PBKDF2 derivations off Main), so wait for it.
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); sealedBlob() != armed }
        assertEquals(
            "The PIN lock still holds the token sealed the day it was armed, which expires 30 days later",
            rotatedRefresh,
            sealedPlaintext(),
        )
    }

    /** the unlock's PIN stays held for the session, so a LATER rotation (the
     *  authenticator's or the recovery loop's, both publishing through saveRefreshed) reaches the
     *  blob too. Held for the first re-seal only, it did not. */
    @Test fun aSecondRotationAfterAnOnlineUnlockIsSealedToo() {
        seedVault()
        api.onMethod("auth/refresh", "POST", rotatedPair)
            .on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("feature-flags", "{}")
        armPinLock()
        val model = lockedViewModel()
        model.unlockWithPin(pin)
        compose.waitUntil(20_000) {
            ShadowLooper.idleMainLooper()
            !model.unlocking && model.auth is AuthState.LoggedIn
        }
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); sealedPlaintext() == rotatedRefresh }

        val third = "third.refresh.token"
        api.onMethod("auth/refresh", "POST", """{"access_token":"third-access","refresh_token":"$third","token_type":"bearer"}""")
        // Off Main: consume the unlock's one publication handoff, then explicitly mint again.
        val postsBefore = api.requests.count { it == "POST auth/refresh" }
        val outcome = compose.runSessionIo(timeoutMs = 15_000) {
            repo.refreshAccess(deadlineMs = 5_000)
            repo.refreshAccess(deadlineMs = 5_000)
        }

        assertEquals(DossierMDRepository.RefreshOutcome.OK, outcome)
        assertEquals(postsBefore + 1, api.requests.count { it == "POST auth/refresh" })
        assertEquals("The rotation after the unlock's own was never sealed", third, sealedPlaintext())
    }

    @Test fun anOfflinePinUnlockLeavesTheSealedBlobAlone() {
        seedVault()
        armPinLock(pending = true)
        val armed = sealedBlob()
        val model = lockedViewModel()
        api.stop()

        model.unlockWithPin(pin)

        compose.waitUntil(20_000) {
            ShadowLooper.idleMainLooper()
            !model.unlocking && model.auth is AuthState.LoggedIn
        }
        // The pending id was sealed before restart. Neither retry nor offline hand-over may
        // alter that exact predecessor seal without a successful refresh response.
        val until = System.nanoTime() + 1_500_000_000L
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); System.nanoTime() >= until }
        assertEquals("An unlock retry that minted nothing re-sealed the pending lock", armed, sealedBlob())
        assertEquals(sealedRefresh, sealedPlaintext())
    }

    @Test fun aSlowPinUnlockReSealsAtTheRecoveryLoopsMint() {
        seedVault()
        // Past the unlock's SESSION_DEADLINE_MS (4 s), well inside the recovery loop's
        // RECOVERY_DEADLINE_MS (20 s): the app opens from the vault and recovery mints later.
        val refresh = ControlledResponse()
        api.onMethodResponse("auth/refresh", "POST") { refresh.respond(rotatedPair) }
            .on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("feature-flags", "{}")
        armPinLock(pending = true)
        val armed = sealedBlob()
        val model = lockedViewModel()
        compose.runOnIdle { model.onAppForegrounded() } // the recovery loop runs only in the foreground

        try {
            lastClockTick = System.nanoTime()
            model.unlockWithPin(pin)

            compose.waitUntil(15_000) {
                pumpMainClock(scale = 2)
                !model.unlocking && model.auth is AuthState.LoggedIn
            }
            assertTrue("The unlock waited out the slow refresh instead of opening from the vault", OfflineState.offline)
            assertEquals("The pending seal must not change before a refresh has answered", armed, sealedBlob())
            assertTrue(refresh.isPending)
            assertEquals(sealedRefresh, sealedPlaintext())
            refresh.release()
            compose.waitUntil(20_000) { pumpMainClock(scale = 2); sealedBlob() != armed }
            assertEquals(
                "The unlock's PIN was gone by the time the recovery loop minted the rotated token",
                rotatedRefresh,
                sealedPlaintext(),
            )
        } finally { refresh.release() }
    }

    // --- An expired refresh keeps the queue for the same user ----------------------------

    /** The sealed refresh token outlived its 30 days: DossierMD answers `refresh_expired`. The user
     *  signs in again, but what they logged on this device is kept for that sign-in. */
    @Test fun anExpiredRefreshAtUnlockKeepsTheQueue() {
        seedVault()
        armPinLock()
        seedQueue(1)
        api.onMethod(
            "auth/refresh",
            "POST",
            """{"detail":{"code":"refresh_expired","message":"Please sign in again."}}""",
            statusCode = 401,
        )
        val model = lockedViewModel()
        compose.runSessionIo { repo.tokens.addShownNotificationIds(listOf("expired-old")) }
        val shade = seedShade()

        model.unlockWithPin(pin)

        compose.waitUntil(20_000) {
            ShadowLooper.idleMainLooper()
            !model.unlocking && model.auth == AuthState.LoggedOut
        }
        assertShadeClearedOnce(shade)
        assertTrue(compose.runSessionIo { repo.tokens.shownNotificationIds().isEmpty() })
        assertEquals(SESSION_EXPIRED_KEEPS_ENTRIES, model.loginError)
        assertFalse(model.locked)
        assertNull("the expired session's tokens must go", compose.runSessionIo { repo.tokens.refreshToken() })
        assertEquals("user-1", vault.heldUser())
        assertNull("held data is not served until the same user signs in", vault.activeScope())
        assertEquals(1, compose.runSessionIo { OfflineQueue(tmp.root, vault.key, "user-1").snapshot().size })
    }

    /** The same refusal on a device whose hold could not record its marker (a full disk): the hold
     *  wiped instead (OfflineVault.hold), so the sign-in form must not say the entries are kept —
     *  the plain expiry copy (expireToLogin). TWIN: iOS App/MainViewModel.swift `expireToLogin`. */
    @Test fun anExpiredRefreshAtUnlockWhoseHoldWipedDoesNotSayTheQueueIsKept() {
        seedVault()
        armPinLock()
        seedQueue(1)
        java.io.File(java.io.File(tmp.root, "held.json"), "blocker").mkdirs()
        api.onMethod(
            "auth/refresh",
            "POST",
            """{"detail":{"code":"refresh_expired","message":"Please sign in again."}}""",
            statusCode = 401,
        )
        val model = lockedViewModel()

        model.unlockWithPin(pin)

        compose.waitUntil(20_000) {
            ShadowLooper.idleMainLooper()
            !model.unlocking && model.auth == AuthState.LoggedOut && model.loginError != null
        }
        assertEquals(SESSION_EXPIRED, model.loginError)
        assertNull("the expired session's tokens must go", compose.runSessionIo { repo.tokens.refreshToken() })
        assertNull(vault.heldUser())
        assertNull(vault.activeScope())
    }

    // --- A captive portal is not a rejection -------------------------------------------

    private fun failingSession(error: Throwable) = object : ApiService by repo.rawApi {
        override suspend fun me(): Me = throw error
    }

    private fun http403(body: String, contentType: String) =
        HttpException(Response.error<Any>(403, body.toResponseBody(contentType.toMediaType())))

    private fun signedInWith(error: Throwable): MainViewModel {
        val model = compose.loggedInTestViewModel(repo, session)
        vm = model
        // loggedInTestViewModel's tokenless restore clears private state on its way to logged
        // out, so the vault and queue are seeded after it (ScreenHarness note).
        seedVault()
        seedQueue(1)
        compose.runSessionIo { repo.tokens.save(TokenPair("access", "refresh")) }
        repo.rebindApi(failingSession(error))
        compose.runOnIdle { model.onAppForegrounded() }
        return model
    }

    @Test fun aCaptivePortalsHtml403KeepsRetryingInsteadOfWipingTheVault() {
        val model = signedInWith(http403("<html><body>Sign in to this network</body></html>", "text/html"))

        compose.runOnIdle { OfflineState.markOffline(1_788_851_100_000L); model.reloadSession() }

        // Long enough for recovery to have signed out if it were going to.
        val until = System.nanoTime() + 1_500_000_000L
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); System.nanoTime() >= until }
        assertTrue("A captive portal ended the session", model.auth is AuthState.LoggedIn)
        assertVaultAndQueueSurvived(queued = 1)
        assertRefreshTokenKept()
    }

    @Test fun theApisOwnJson403StillEndsTheSession() {
        val model = signedInWith(http403("""{"detail":"Not authenticated"}""", "application/json"))

        compose.runOnIdle { OfflineState.markOffline(1_788_851_100_000L); model.reloadSession() }

        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.auth == AuthState.LoggedOut }
        assertNull("A real rejection must still clear the device", vault.activeScope())
    }

    // --- A preference write its successor cannot revert --------------------------------

    @Test fun twoFeatureTogglesBothSurviveBecauseTheSessionTakesTheServersReceipt() {
        api.onQuery("feature-flags", mapOf("family_id" to FAMILY_ID), Gson().toJson(session.featureFlags))
        val model = compose.loggedInTestViewModel(repo, session)
        vm = model
        // The settings flow reads /me before each intent. GET and PATCH must share server state:
        // the old canned PATCH receipts left GET permanently returning the original empty list.
        val serverMe = java.util.concurrent.atomic.AtomicReference(session.me)
        api.onMethodResponse("me", "GET") {
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json")
                .setBody(Gson().toJson(serverMe.get()))
        }.onMethodResponse("me", "PATCH") { request ->
            val patch = Gson().fromJson(request.body.readUtf8(), com.dossiermd.data.ProfileUpdate::class.java)
            val confirmed = serverMe.updateAndGet { it.copy(hidden_features = checkNotNull(patch.hidden_features)) }
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json")
                .setBody(Gson().toJson(confirmed))
        }
        compose.renderScreen(heightDp = 1_600) {
            val state = model.auth as? AuthState.LoggedIn
            if (state != null) SettingsScreen(model, state.session)
        }
        compose.openSettingsSection("features")
        compose.awaitText("Menu features") // Natural-case semantics text (the uppercase-semantics fix in `SectionLabel`)

        compose.onNodeWithContentDescription("Sleep").performScrollTo().performClick()
        compose.waitUntil(10_000) {
            ShadowLooper.idleMainLooper()
            (model.auth as AuthState.LoggedIn).session.me.hidden_features == listOf("sleep")
        }
        compose.onNodeWithContentDescription("Journal").performScrollTo().performClick()
        compose.waitUntil(10_000) {
            ShadowLooper.idleMainLooper()
            api.requestBodies.count { it.first == "PATCH" && it.second == "me" } == 2 &&
                (model.auth as AuthState.LoggedIn).session.me.hidden_features == listOf("sleep", "journal")
        }

        val second = api.requestBodies.last { it.first == "PATCH" && it.second == "me" }.third
        val hidden = JsonParser.parseString(second).asJsonObject["hidden_features"].asJsonArray
            .map { it.asString }
        assertEquals(
            "The second toggle recomputed the whole list from a stale session and un-hid the first",
            listOf("sleep", "journal"),
            hidden,
        )
        assertEquals(listOf("sleep", "journal"), serverMe.get().hidden_features)
        assertEquals(listOf("GET me", "PATCH me", "GET me", "PATCH me"),
            api.requests.filter { it == "GET me" || it == "PATCH me" })
    }

    /**
     * The harness wedge the test above could hit, made deterministic. Its last wait can return in
     * the same looper turn that adopted the second receipt, and [MainViewModel.applyProfileUpdate]
     * launches the receipt's device-cache write on Main. DataStore runs an edit's transform in the
     * CALLER's context and runs one store's edits one at a time, so that write waits for the main
     * looper and every later edit of `mm_session` waits behind it, including the teardown's clear,
     * which holds the session monitor on an IO thread meanwhile. The old `runBlocking` clear then
     * blocked the looper that write needed: 1132 s, until the fork was killed.
     */
    @Test fun aClearQueuedBehindAPreferenceWriteOnMainStillFinishes() {
        val model = compose.loggedInTestViewModel(repo, session)
        vm = model
        compose.runSessionIo { repo.tokens.save(TokenPair("access", "refresh")) }
        // From the main thread, as a receipt lands: Main.immediate runs it inline up to the edit,
        // so the write is queued before this returns and its transform now needs the looper.
        model.applyProfileUpdate(session.me.copy(hidden_features = listOf("sleep")), repo.tokens.displayGeneration(), repo.tokens.currentFormatRevision())

        compose.clearSessionStore(repo.tokens)

        assertNull("The clear never ran", compose.runSessionIo { repo.tokens.refreshToken() })
    }
    @Test fun pinArmingThatFinishesAfterBackgroundMustLockWidgets() {
        val model = compose.loggedInTestViewModel(repo, session)
        vm = model
        compose.runSessionIo { repo.tokens.save(TokenPair("access", sealedRefresh)) }
        compose.runOnIdle {
            model.onAppForegrounded()
            model.setLockTimeout(0)
            model.enablePinLock(pin, null)
            model.onAppBackgrounded()
        }
        compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); model.pinLockEnabled }
        val deadline = compose.runSessionIo { repo.tokens.lockDueAtMs() }
        val sessionExists = compose.runSessionIo { repo.hasSession() }
        assertFalse(
            "A PIN armed after Instant background has liveSession=$sessionExists and deadline=$deadline; widget writes must be refused",
            com.dossiermd.widget.canWriteFromWidget(true, sessionExists, deadline),
        )
    }

    @Test fun anUnlockPredatingNewInstantBackgroundMustNotReopenOnReturn() {
        seedVault()
        armPinLock()
        val model = lockedViewModel()
        api.stop()
        model.unlockWithPin(pin)
        compose.waitUntil(20_000) {
            ShadowLooper.idleMainLooper()
            !model.unlocking && model.auth is AuthState.LoggedIn
        }
        compose.runOnIdle {
            model.onAppForegrounded()
            model.setLockTimeout(0)
            model.onAppBackgrounded()
            model.onAppForegrounded()
        }
        assertTrue(model.locked)
        compose.runOnIdle {
            model.unlockWithPin(pin)
            model.onAppBackgrounded()
            model.onAppForegrounded()
        }
        val until = System.nanoTime() + 2_000_000_000L
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); System.nanoTime() >= until }
        assertTrue("An unlock begun before the latest Instant lock reopened the app on return", model.locked)
    }

    @Test fun selectingInstantWhileBackgroundedReconcilesTheExistingMoment() {
        android.provider.Settings.Global.putInt(org.robolectric.RuntimeEnvironment.getApplication().contentResolver,
            android.provider.Settings.Global.BOOT_COUNT, 1)
        val model = compose.loggedInTestViewModel(repo, session)
        vm = model
        compose.runSessionIo { repo.tokens.save(TokenPair("access", sealedRefresh)) }
        compose.runOnIdle { model.setLockTimeout(5); model.enablePinLock(pin, null) }
        compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); model.pinLockEnabled }
        compose.runOnIdle { model.onAppForegrounded(); model.onAppBackgrounded() }
        assertFalse(model.locked)
        compose.runOnIdle { model.setLockTimeout(0) }
        assertTrue(model.locked)
        assertFalse(compose.runSessionIo { repo.hasSession() })
    }

    @Test fun disarmingWhileBackgroundedRemovesTheDeadline() {
        android.provider.Settings.Global.putInt(org.robolectric.RuntimeEnvironment.getApplication().contentResolver,
            android.provider.Settings.Global.BOOT_COUNT, 1)
        val model = compose.loggedInTestViewModel(repo, session)
        vm = model
        compose.runSessionIo { repo.tokens.save(TokenPair("access", sealedRefresh)) }
        compose.runOnIdle { model.setLockTimeout(5); model.enablePinLock(pin, null) }
        compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); model.pinLockEnabled }
        compose.runOnIdle { model.onAppForegrounded(); model.onAppBackgrounded(); model.disablePinLock() }
        compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); !model.pinLockEnabled &&
            compose.runSessionIo { repo.tokens.widgetLockDeadline() } == null }
        assertTrue(compose.runSessionIo { repo.hasSession() })
    }

    // TWIN: iOS ReminderPollTests' lifecycle/resume cases. The app and WM instance survive twice.
    @Test fun lockUnlockRestoresPeriodicPollingWithoutProcessRestart() = reminderPollingResumes(lock = true)
    @Test fun logoutLoginRestoresPeriodicPollingWithoutProcessRestart() = reminderPollingResumes(lock = false)

    private fun reminderPollingResumes(lock: Boolean) {
        com.dossiermd.notify.ReminderPollFixture().use { f ->
            repo = f.repo
            val model = testViewModel(repo).also { vm = it }
            try {
                compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.auth is AuthState.LoggedIn }
                // The app signs in with OPAQUE and never posts to the legacy auth/login.
                f.api.onMethod("auth/refresh", "POST", rotatedPair, statusCode = 200)
                    .onOpaqueSignIn("password", rotatedPair).onMethod("auth/logout", "POST", "{}")
                if (lock) {
                    compose.runOnIdle { model.enablePinLock(pin, null) }
                    compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); model.pinLockEnabled }
                }
                repeat(2) {
                    val old = f.start(com.dossiermd.notify.ParkPoint.FEED, ignoreCancellation = true)
                    compose.runSessionIo { kotlinx.coroutines.withTimeout(10_000) { f.entered.awaitWithTimeout() } }
                    // The old worker is parked before delivery; remove the previous cycle's live
                    // notice before seeding the exact-one shade fixture.
                    f.context.getSystemService(NotificationManager::class.java).cancelAll()
                    val shade = seedShade()
                    compose.runOnIdle {
                        if (lock) ReflectionHelpers.callInstanceMethod<Any>(model, "lockNow") else model.logout()
                    }
                    compose.waitUntil(10_000) {
                        ShadowLooper.idleMainLooper()
                        repo.tokens.reminderPublication.currentRetirement?.isFinished == true &&
                            (if (lock) model.locked else model.auth == AuthState.LoggedOut)
                    }
                    assertShadeClearedOnce(shade)
                    for (name in listOf("mm-reminders", "mm-reminders-now", "reminder-next-due")) assertTrue(f.active(name).isEmpty())
                    compose.runOnIdle { if (lock) model.unlockWithPin(pin) else model.login("fictional@example.com", "password") }
                    compose.waitUntil(20_000) {
                        ShadowLooper.idleMainLooper()
                        !model.locked && model.auth is AuthState.LoggedIn && repo.tokens.reminderPublication.capture() != null
                    }
                    val periodic = f.active("mm-reminders")
                    assertEquals(1, periodic.size)
                    assertEquals(androidx.work.WorkInfo.State.ENQUEUED, periodic.single().state)
                    // WorkInfo's public periodicity/constraints (WorkManager 2.9+), not the internal WorkDatabase.
                    val info = periodic.single()
                    assertEquals(10_800_000L, info.periodicityInfo?.repeatIntervalMillis)
                    assertEquals(androidx.work.NetworkType.CONNECTED, info.constraints.requiredNetworkType)
                    assertEquals(1, f.active("mm-reminders-now").size)
                    compose.runSessionIo { f.runLive() }
                    assertEquals(setOf("n-$FAMILY_ID"), compose.runSessionIo { f.tokens.shownNotificationIds() })
                    assertEquals(listOf(3_630_000L), f.armedWakeDelays())
                    val specs = listOf("mm-reminders", "mm-reminders-now", "reminder-next-due").map { name -> f.active(name).map { it.id } }
                    f.release.complete(Unit)
                    compose.runSessionIo { old.awaitRetiredWithTimeout() }
                    assertEquals(specs, listOf("mm-reminders", "mm-reminders-now", "reminder-next-due").map { name -> f.active(name).map { it.id } })
                }
            } finally { f.release.complete(Unit); disposeReminderModel(model) }
        }
    }

    @Test fun parkedFeedCannotSurviveRealDuressOrFamilyAdoption() {
        for (duress in listOf(false, true)) com.dossiermd.notify.ReminderPollFixture().use { f ->
            repo = f.repo
            val model = testViewModel(repo).also { vm = it }
            try {
                compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.auth is AuthState.LoggedIn }
                if (duress) {
                    compose.runOnIdle { model.enablePinLock(pin, "135790") }
                    compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); model.pinLockEnabled }
                }
                val old = f.start(com.dossiermd.notify.ParkPoint.FEED, ignoreCancellation = true)
                compose.runSessionIo { kotlinx.coroutines.withTimeout(10_000) { f.entered.awaitWithTimeout() } }
                if (duress) {
                    compose.runOnIdle { ReflectionHelpers.callInstanceMethod<Any>(model, "lockNow") }
                    compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); f.publication.currentRetirement?.isFinished == true }
                    compose.runOnIdle { model.unlockWithPin("135790") }
                    compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); !model.unlocking && model.auth == AuthState.LoggedOut }
                    assertNotNull(compose.runSessionIo { f.tokens.pinSealedRefresh() })
                    assertNull(f.repo.offlineScope())
                } else {
                    val adoption = model.viewModelScope.async {
                        model.adoptReminderSession(testSession().copy(activeFamilyId = "family-2"))
                    }
                    compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); adoption.isCompleted }
                    assertTrue(compose.runSessionIo { adoption.awaitWithTimeout() })
                }
                f.release.complete(Unit)
                compose.runSessionIo { old.awaitRetiredWithTimeout() }
                assertTrue(f.shadeIds().isEmpty())
                assertTrue(compose.runSessionIo { f.tokens.shownNotificationIds().isEmpty() })
                assertEquals(0, f.armedOldWakes())
            } finally { f.release.complete(Unit); disposeReminderModel(model) }
        }
    }

    @Test fun loggedOutCompletionCannotReplaceASavedLoginDuringItsParkedSessionRead() {
        com.dossiermd.notify.ReminderPollFixture().use { f ->
            repo = f.repo
            val model = testViewModel(repo).also { vm = it }
            compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.auth is AuthState.LoggedIn }
            val clearing = java.util.concurrent.CountDownLatch(1)
            val releaseClear = java.util.concurrent.CountDownLatch(1)
            f.publication.delivery.beforeClear = { clearing.countDown(); check(releaseClear.await(10, java.util.concurrent.TimeUnit.SECONDS)) }
            f.api.onMethod("auth/logout", "POST", "{}").onOpaqueSignIn("password", rotatedPair)
            val before = model.viewModelScope.coroutineContext[kotlinx.coroutines.Job]!!.children.toSet()
            compose.runOnIdle { model.logout() }
            val logoutJobs = model.viewModelScope.coroutineContext[kotlinx.coroutines.Job]!!.children.filter { it !in before }.toList()
            assertTrue(logoutJobs.isNotEmpty())
            try {
                assertTrue(clearing.await(10, java.util.concurrent.TimeUnit.SECONDS))
                // Let A's actual token clear finish; only its UI completion stays parked.
                compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); compose.runSessionIo { f.tokens.refreshToken() } == null }
                f.currentUserId = "user-2"
                f.park(com.dossiermd.notify.ParkPoint.SESSION)
                compose.runOnIdle { model.login("fictional@example.com", "password") }
                compose.runSessionIo { kotlinx.coroutines.withTimeout(10_000) { f.entered.awaitWithTimeout() } }
                releaseClear.countDown()
                compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); logoutJobs.all { it.isCompleted } }
                assertTrue(model.auth is AuthState.LoggedIn)
                assertEquals("new-access", compose.runSessionIo { f.tokens.accessToken() })
                assertNull(f.publication.capture())
                f.release.complete(Unit)
                compose.waitUntil(10_000) {
                    ShadowLooper.idleMainLooper()
                    (model.auth as? AuthState.LoggedIn)?.session?.me?.id == "user-2" && !model.loggingIn
                }
            } finally {
                releaseClear.countDown(); f.release.complete(Unit)
                f.publication.delivery.beforeClear = null
                disposeReminderModel(model)
            }
        }
    }

    @Test fun offlineUnlockThenLiveRecoveryRestoresPeriodicReminderPolling() {
        com.dossiermd.notify.ReminderPollFixture().use { f ->
            repo = f.repo
            val model = testViewModel(repo).also { vm = it }
            compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); model.auth is AuthState.LoggedIn }
            try {
                compose.runOnIdle { model.enablePinLock(pin, null) }
                compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); model.pinLockEnabled }
                f.api.onMethod("auth/refresh", "POST", "{}", statusCode = 503)
                compose.runOnIdle { ReflectionHelpers.callInstanceMethod<Any>(model, "lockNow") }
                compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); f.publication.currentRetirement?.isFinished == true }
                compose.runOnIdle { model.unlockWithPin(pin) }
                compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); !model.unlocking && !model.locked }
                assertNull(f.publication.capture())
                assertTrue(f.active("mm-reminders").isEmpty())
                f.api.onMethod("auth/refresh", "POST", rotatedPair, statusCode = 200)
                compose.runOnIdle { model.onAppForegrounded(); model.reloadSession() }
                compose.waitUntil(20_000) {
                    pumpMainClock()
                    f.publication.capture() != null && f.active("mm-reminders").size == 1 && !model.recovering
                }
                assertEquals(1, f.active("mm-reminders-now").size)
                compose.runSessionIo { f.runLive() }
                assertEquals(setOf("n-$FAMILY_ID"), compose.runSessionIo { f.tokens.shownNotificationIds() })
                assertEquals(listOf(3_630_000L), f.armedWakeDelays())
            } finally { disposeReminderModel(model) }
        }
    }

    private fun disposeReminderModel(model: MainViewModel) {
        val job = model.viewModelScope.coroutineContext[kotlinx.coroutines.Job]!!
        compose.runOnIdle {
            // Teardown owns the token clear next. Do not start another lock/drain on a model
            // whose unlock may still be between session adoption and dropping the lock screen.
            model.repo.tokens.onSessionEnding = null
            ReflectionHelpers.callInstanceMethod<Any>(model, "onCleared")
            model.viewModelScope.cancel()
        }
        compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); job.isCompleted }
        vm = null
    }

}
