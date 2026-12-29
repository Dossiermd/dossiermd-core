package com.dossiermd.ui

import android.content.Context
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.lifecycle.ViewModelStore
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.LeaveFamilyOut
import com.dossiermd.data.TokenPair
import com.dossiermd.data.NativeRefreshFixtures
import com.dossiermd.data.UnitDto
import com.dossiermd.data.offline.OfflineVault
import com.google.gson.Gson
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowLooper
import org.robolectric.util.ReflectionHelpers

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class PendingLeaveCancellationTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()
    private val viewModels = ViewModelStore()
    private val keys = AtomicInteger()
    private val original = testSession().let { it.copy(me = it.me.copy(timezone = "Europe/London")) }
    private val fresh = original.me.copy(
        timezone = "Pacific/Auckland",
        units = listOf(UnitDto("fam-2", "Remaining family", is_personal = true)),
    )
    private lateinit var api: FakeApi
    private lateinit var repo: DossierMDRepository
    private lateinit var vault: OfflineVault
    private lateinit var vm: MainViewModel
    private var recoveryVersion = 0L
    private var previousTimeZone: String? = null

    @Before fun setup() {
        previousTimeZone = DateFormatPrefs.timeZone
        OfflineState.markOnline()
        var now = 1_000_000L
        OfflineState.nowMs = { now }
        api = FakeApi().strict()
            .on("me", Gson().toJson(fresh))
            .on("families/fam-2/members", "[]")
            .on("feature-flags", "{}")
            .on("families/fam-2/usage", "{}")
        vault = OfflineVault(tmp.root) { keys.incrementAndGet(); SecretKeySpec(ByteArray(32), "AES") }
        repo = api.repository(vault)
        vm = compose.loggedInTestViewModel(repo, original)
        viewModels.put("leave", vm)
        compose.runSessionIo {
            repo.tokens.save(TokenPair("access", "refresh"))
            repo.persistDisplayPrefs(original.me)
        }
        assertEquals("Europe/London", DateFormatPrefs.timeZone)
        assertEquals("Europe/London", displayZone().id)
        compose.runOnIdle {
            OfflineState.markOffline(1_234L)
            now += 60_000L // An abandoned markReachable would end the episode immediately.
            vm.acceptedLeave = AcceptedLeave(original.me.id, FAMILY_ID, "Shared household", LeaveFamilyOut()) {}
        }
        recoveryVersion = OfflineState.recoveryVersion
    }

    @After fun teardown() {
        compose.runOnIdle { viewModels.clear() }
        compose.clearSessionStore(repo.tokens)
        DateFormatPrefs.timeZone = previousTimeZone
        OfflineState.markOnline()
        OfflineState.nowMs = System::currentTimeMillis
        api.stop()
    }

    private fun await(condition: () -> Boolean) = compose.waitUntil(5_000) {
        ShadowLooper.idleMainLooper()
        condition()
    }

    private fun clearDuringRecovery() {
        val recovery = ReflectionHelpers.getField<Job>(vm, "leaveSessionJob")
        assertTrue("the recovery must still be in flight", recovery.isActive)
        compose.runOnIdle { viewModels.clear() }
        await { recovery.isCompleted }
        assertTrue(recovery.isCancelled)
        // Repository-owned work can outlive the view model. Drain it before checking effects.
        val vaultWork = ReflectionHelpers.getField<CoroutineScope>(repo, "vaultScope").coroutineContext[Job]!!
        await { vaultWork.children.none() }
    }

    private fun assertNoPublication(expectedRequests: List<String>) {
        assertSame("the cancelled recovery published its session", original, (vm.auth as AuthState.LoggedIn).session)
        assertNull("the cancelled recovery selected a vault scope", vault.activeScope())
        assertEquals("the cancelled recovery sealed a vault dataset", 0, keys.get())
        assertEquals("the cancelled recovery started more network work", expectedRequests, api.requests.toList())
        assertTrue("the cancelled recovery changed reachability", OfflineState.offline)
        assertEquals(recoveryVersion, OfflineState.recoveryVersion)
        assertEquals(1_234L, OfflineState.snapshotAt)
        assertFalse(vm.leaveSessionRefreshFailed)
    }

    private fun withHeldResponse(path: String, verify: () -> Unit) {
        val server = ReflectionHelpers.getField<MockWebServer>(api, "server")
        val delegate = server.dispatcher
        val release = CountDownLatch(1)
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val response = delegate.dispatch(request)
                if (request.path == "/$path") {
                    check(release.await(30, TimeUnit.SECONDS)) { "The test did not release the response" }
                }
                return response
            }
        }
        try { verify() } finally { release.countDown(); server.dispatcher = delegate }
    }

    @Test fun clearingDuringPreferencePersistenceCannotPublishOrRefreshTheVaultOrMarkReachable() {
        // Hold the real store's edit queue; reads and the session request remain usable.
        val entered = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        @Suppress("UNCHECKED_CAST")
        val preferences = Class.forName("com.dossiermd.data.TokenStoreKt")
            .getDeclaredMethod("getDataStore", Context::class.java).apply { isAccessible = true }
            .invoke(null, RuntimeEnvironment.getApplication()) as DataStore<Preferences>
        val blocker = CoroutineScope(Dispatchers.IO).launch {
            preferences.updateData { entered.complete(Unit); release.await(); it }
        }
        try {
            await { entered.isCompleted }
            compose.runOnIdle { vm.refreshAfterLeave() }
            // applySessionPrefs immediately precedes persistDisplayPrefs in the same Main turn.
            // When that turn returns here, persistence is suspended behind the held edit.
            await { DateFormatPrefs.timeZone == fresh.timezone }
            assertEquals("Europe/London", compose.runSessionIo { repo.tokens.accountDisplaySnapshot(testSession().me.id)?.timezone })
            clearDuringRecovery()
            // Cancellation must release the session monitor before the held edit is released.
            // Reading its generation on Main would hang if the cache's runBlocking outlived us.
            compose.runOnIdle { repo.tokens.displayGeneration() }
            assertEquals("Europe/London", compose.runSessionIo { repo.tokens.accountDisplaySnapshot(original.me.id)?.timezone })
            assertNoPublication(listOf("GET me", "GET families/fam-2/members", "GET feature-flags", "GET families/fam-2/usage"))
        } finally {
            release.complete(Unit)
            await { blocker.isCompleted }
        }
        compose.runSessionIo {
            preferences.updateData { it } // Drain the queue before checking for a late cache write.
            assertEquals("Europe/London", repo.tokens.accountDisplaySnapshot(original.me.id)?.timezone)
        }
    }

    @Test fun clearingDuringTheSessionReadCannotContinuePendingLeaveRecovery() {
        withHeldResponse("me") {
            compose.runOnIdle { vm.refreshAfterLeave() }
            await { api.requests.contains("GET me") }
            clearDuringRecovery()
            assertNoPublication(listOf("GET me"))
            assertEquals("Europe/London", DateFormatPrefs.timeZone)
        }
    }

    // TWIN: iOS PendingLeaveRecoveryTests.testAnotherSessionReadCannotEndTheRefresh.
    @Test fun anotherSessionReadCannotEndThePendingLeaveRefresh() {
        withHeldResponse("me") {
            compose.runOnIdle { vm.refreshAfterLeave() }
            await { api.requests.contains("GET me") }
            compose.runOnIdle { repo.invalidateFeatureFlags() } // what a newer session read does first
        }
        compose.waitUntil(10_000) {
            ShadowLooper.idleMainLooper(100, TimeUnit.MILLISECONDS)
            !vm.leaveSessionRefreshing
        }
        assertFalse(vm.leaveSessionRefreshFailed)
        assertEquals("fam-2", (vm.auth as AuthState.LoggedIn).session.activeFamilyId)
        assertEquals(2, api.requests.count { it == "GET me" })
    }

    // TWIN: iOS PendingLeaveRecoveryTests.testTheRefreshCannotEndTheReadAfterAFamilyIsDeleted.
    @Test fun thePendingLeaveRefreshCannotEndTheReadAfterAFamilyIsDeleted() {
        val server = ReflectionHelpers.getField<MockWebServer>(api, "server")
        val delegate = server.dispatcher
        val answers = List(2) { CountDownLatch(1) } // the first refresh's /me, then the one after the erase
        val asked = AtomicInteger()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val response = delegate.dispatch(request)
                if (request.path == "/me") answers.getOrNull(asked.getAndIncrement())?.await(30, TimeUnit.SECONDS)
                return response
            }
        }
        try {
            compose.runOnIdle { vm.refreshAfterLeave() }
            await { asked.get() == 1 }
            val refresh = ReflectionHelpers.getField<Job>(vm, "leaveSessionJob")
            val erased = compose.runOnIdle { CoroutineScope(Dispatchers.Main).launch { vm.adoptErasedFamilySession() } }
            await { asked.get() == 2 }
            answers[0].countDown()
            // Well past the refresh's 2 s retry delay, with the newer read still waiting.
            val until = System.nanoTime() + TimeUnit.SECONDS.toNanos(2)
            await { System.nanoTime() > until }
            assertEquals("another read started over the newer one", 2, asked.get())
            assertTrue(refresh.isCompleted)
            assertFalse("the dialog waits for the new account", erased.isCompleted)
            answers[1].countDown()
            await { erased.isCompleted }
            assertFalse("the newer read was ended", erased.isCancelled)
        } finally {
            answers.forEach { it.countDown() }
            server.dispatcher = delegate
        }
        assertEquals("fam-2", (vm.auth as AuthState.LoggedIn).session.activeFamilyId)
        assertFalse(vm.leaveSessionRefreshing)
        assertFalse(vm.leaveSessionRefreshFailed)
    }

    // TWIN: iOS PendingLeaveRecoveryTests.testAnotherSessionReadCannotEndTheReadAfterAFamilyIsDeleted.
    @Test fun anotherSessionReadCannotEndTheReadAfterAFamilyIsDeleted() {
        compose.runOnIdle { vm.acceptedLeave = null }
        lateinit var erased: Job
        withHeldResponse("me") {
            erased = compose.runOnIdle { CoroutineScope(Dispatchers.Main).launch { vm.adoptErasedFamilySession() } }
            await { api.requests.contains("GET me") }
            compose.runOnIdle { repo.invalidateFeatureFlags() } // what a newer session read does first
        }
        await { erased.isCompleted }
        assertFalse("the read was ended", erased.isCancelled)
        assertEquals("fam-2", (vm.auth as AuthState.LoggedIn).session.activeFamilyId)
    }

    // TWIN: iOS PendingLeaveRecoveryTests.testALeaveThatStartsDuringTheReadAfterAFamilyIsDeletedTakesOver.
    @Test fun aLeaveThatStartsDuringTheReadAfterAFamilyIsDeletedTakesOver() {
        lateinit var erased: Job
        withHeldResponse("me") {
            erased = compose.runOnIdle { CoroutineScope(Dispatchers.Main).launch { vm.adoptErasedFamilySession() } }
            await { api.requests.contains("GET me") }
            compose.runOnIdle { vm.refreshAfterLeave() }
            await { api.requests.count { it == "GET me" } == 2 }
        }
        compose.waitUntil(10_000) {
            ShadowLooper.idleMainLooper(100, TimeUnit.MILLISECONDS)
            erased.isCompleted && !vm.leaveSessionRefreshing
        }
        assertFalse("the read was ended", erased.isCancelled)
        assertFalse(vm.leaveSessionRefreshFailed)
        assertEquals("fam-2", (vm.auth as AuthState.LoggedIn).session.activeFamilyId)
    }

    @Test fun clearingDuringAccessMintCannotContinuePendingLeaveRecovery() {
        compose.runSessionIo {
            NativeRefreshFixtures.armPinSession(repo.tokens, TokenPair("access", "refresh"))
            NativeRefreshFixtures.unlockPinSession(repo.tokens)
        }
        api.onMethod("auth/refresh", "POST", Gson().toJson(TokenPair("new-access", "new-refresh")))
        withHeldResponse("auth/refresh") {
            compose.runOnIdle { vm.refreshAfterLeave() }
            await { api.requests.contains("POST auth/refresh") }
            clearDuringRecovery()
            assertNoPublication(listOf("POST auth/refresh"))
            assertNull(compose.runSessionIo { repo.tokens.accessToken() })
            assertEquals("Europe/London", DateFormatPrefs.timeZone)
        }
    }
}
