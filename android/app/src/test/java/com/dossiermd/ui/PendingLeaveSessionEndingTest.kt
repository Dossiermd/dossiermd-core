package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.LeaveFamilyOut
import com.dossiermd.data.RefreshRefusal
import com.dossiermd.data.TokenPair
import java.util.concurrent.CompletableFuture
import kotlinx.coroutines.Job
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowLooper
import org.robolectric.util.ReflectionHelpers

// TWIN: iOS PendingLeaveRecoveryTests automatic revocation/refusal ordering.
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class PendingLeaveSessionEndingTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private lateinit var vm: MainViewModel

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().on("me", "{}", statusCode = 503, bodyDelayMs = 2000)
        val repo = api.repository()
        vm = compose.loggedInTestViewModel(repo)
        compose.runSessionIo { repo.tokens.save(TokenPair("access", "refresh")) }
        compose.runOnIdle {
            vm.acceptLeave(AcceptedLeave("user-1", FAMILY_ID, "Shared household",
                LeaveFamilyOut(request_id = "request-1", recovery_code = "synthetic test phrase")) {})
        }
        assertTrue(vm.canPresentAcceptedLeave)
        assertTrue(vm.leaveSessionRefreshing)
    }

    @After fun teardown() {
        try { sessionHarnessCleanup.close() } finally {
            OfflineState.markOnline()
            if (::api.isInitialized) api.stop()
        }
    }

    private fun assertLeaveCleared() {
        assertNull("repository cleanup began with the phrase still present", vm.acceptedLeave)
        assertNull(ReflectionHelpers.getField<String?>(vm, "leaveSessionFamilyId"))
        assertNull(ReflectionHelpers.getField<Job?>(vm, "leaveSessionJob"))
        assertFalse(vm.canPresentAcceptedLeave)
        assertFalse(vm.leaveSessionRefreshing)
    }

    private fun endSession(refusal: RefreshRefusal?) {
        val tokens = vm.repo.tokens
        val owner = requireNotNull(tokens.refreshOwner())
        val adoption = ReflectionHelpers.getField<Job>(vm, "leaveSessionJob")
        val hook = requireNotNull(tokens.onSessionEnding)
        val events = mutableListOf<String>()
        tokens.onSessionEnding = {
            assertSame(android.os.Looper.getMainLooper(), android.os.Looper.myLooper())
            assertNull(tokens.accessBlocking())
            assertNull(tokens.refreshBlocking())
            hook()
            assertLeaveCleared()
            assertTrue(adoption.isCancelled)
            assertNull(tokens.accessBlocking())
            assertNull(tokens.refreshBlocking())
            events += "ending"
        }
        val factory = requireNotNull(tokens.rejectionCleanupFactory)
        var cleaned = false
        tokens.rejectionCleanupFactory = { reservation, reason ->
            val cleanup = factory(reservation, reason)
            val action: () -> Boolean = {
                assertLeaveCleared()
                assertEquals(listOf("ending"), events)
                assertNull(tokens.accessBlocking())
                assertNull(tokens.refreshBlocking())
                // Reservation blocks readers, but durable auth stays until cleanup completes.
                val canonical = kotlinx.coroutines.runBlocking {
                    tokens.editPrefs {}[androidx.datastore.preferences.core.stringPreferencesKey("native_credentials_v1")]
                }
                assertNotNull(canonical)
                val applied = cleanup()
                events += "cleanup"
                cleaned = true
                applied
            }
            action
        }
        val ended = CompletableFuture<Boolean>()
        Thread {
            try {
                if (refusal == null) { tokens.clearBlocking(); ended.complete(tokens.isCurrentRejection()) }
                else ended.complete(tokens.rejectRefresh(owner, refusal))
            } catch (error: Throwable) { ended.completeExceptionally(error) }
        }.apply { isDaemon = true; start() }
        compose.waitUntil(5000) { ShadowLooper.idleMainLooper(); ended.isDone }
        assertTrue(ended.get())
        assertTrue(cleaned)
        assertEquals(listOf("ending", "cleanup"), events)
        tokens.onSessionEnding = hook
        assertLeaveCleared()
    }

    @Test fun automaticRevocationClearsTheReceiptBeforeRepositoryCleanup() = endSession(null)
    @Test fun refreshRefusalClearsTheReceiptBeforeRepositoryCleanup() = endSession(RefreshRefusal.DEVICE_REVOKED)
}
