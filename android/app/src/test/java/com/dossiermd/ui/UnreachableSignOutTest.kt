package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.TokenPair
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import javax.crypto.spec.SecretKeySpec
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** "Sign out" on the screen for a server that can't be reached
 *  (entries it would delete: MainViewModelOfflineUnlockTest.signingOutWhileUnreachableNamesTheEntriesFirst).
 *  TWIN: iOS SignOutCopyTests. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class UnreachableSignOutTest {
    @get:Rule(order = 0) val sessionCleanup = SessionHarnessCleanupRule()
    @get:Rule(order = 1) val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()

    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    private lateinit var repo: DossierMDRepository

    /** A signed-in phone with no offline copy to open, and a server that answers nothing useful. */
    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().on("me", """{"detail":"unavailable"}""", statusCode = 503)
        vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        repo = api.repository(vault)
        compose.runSessionIo { repo.tokens.save(TokenPair("access-1", "refresh-1")) }
        vault.setActiveScope("user-1", FAMILY_ID)
    }

    @After fun teardown() {
        api.stop()
        OfflineState.markOnline()
    }

    private fun queueOne() = compose.runSessionIo {
        vault.queue("user-1").enqueue(OfflineQueue.PendingWrite(idempotencyKey = "unsent", kind = "measurement",
            familyId = FAMILY_ID, pathSuffix = "measurements", bodyJson = "{}", capturedAtEpochMs = 1_788_851_100_000L))
    }

    private fun open(): MainViewModel {
        val vm = testViewModel(repo)
        compose.renderScreen { AppRootContent(vm, foregroundServices = false) }
        compose.awaitText("Can't connect")
        return vm
    }

    /** A sign-in took the held entries back but could not open: the button says they stay, and they do. */
    @Test fun claimedEntriesAreSaidToStayAndDo() {
        queueOne()
        compose.runSessionIo {
            repo.endExpiredSession()
            repo.tokens.save(TokenPair("access-2", "refresh-2"))
            assertEquals(DossierMDRepository.HeldVault.RESUMED, repo.reconcileHeldVault("user-1"))
        }
        val vm = open()

        compose.onNodeWithText("Sign out").performScrollTo().performClick()
        compose.awaitText(unsentEntriesKept(1)!!)
        compose.onNodeWithText("Signing out deletes", substring = true).assertDoesNotExist()
        compose.onAllNodesWithText("Sign out").onLast().performClick()

        compose.waitForSessionCondition(10_000) { vm.auth == AuthState.LoggedOut }
        assertEquals("user-1", vault.heldUser())
        assertNull(vault.activeScope())
        assertEquals(1, compose.runSessionIo { vault.queue("user-1").size() })
    }

    @Test fun anEmptyQueueStaysOneTap() {
        val vm = open()

        compose.onNodeWithText("Sign out").performScrollTo().performClick()

        compose.waitForSessionCondition(10_000) { vm.auth == AuthState.LoggedOut }
        assertNull(compose.runSessionIo { repo.tokens.refreshToken() })
    }

    /** TWIN: iOS SignOutCopyTests.testTheKeptCopyMatchesAndroid. */
    @Test fun theKeptCopy() {
        assertNull(unsentEntriesKept(0))
        assertEquals("1 entry saved on this device has not been sent yet. It stays here, encrypted, and is sent when you sign in again.", unsentEntriesKept(1))
        assertEquals("37 entries saved on this device have not been sent yet. They stay here, encrypted, and are sent when you sign in again.", unsentEntriesKept(37))
        assertEquals("Some entries saved on this device may not have been sent yet. They stay here, encrypted, for when you sign in again.", unsentEntriesKept(null))
    }
}
