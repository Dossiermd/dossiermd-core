package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.*
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.ui.theme.DossierMDTheme
import java.time.Instant
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The skipped-row banner through the real `MainShell`, not a copy of its wiring.
 *
 * `OfflineBannerTest` pins what the banner says for a given split. This pins that the shell hands it
 * that split: a merge that put `rememberQueuedWriteCount` (every row) back into the shell would
 * tell the user a server-refused entry is "waiting to sync" and "will send itself", and nothing
 * below the shell would notice.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ShellOfflineBannerTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()

    private lateinit var api: FakeApi
    private val key = SecretKeySpec(ByteArray(32) { 7 }, "AES")
    private val savedAt = Instant.parse("2026-09-07T09:41:00Z").toEpochMilli()

    private fun entry(n: Int) = OfflineQueue.PendingWrite(
        idempotencyKey = "key-$n-bbbbbbbb",
        kind = "measurement",
        familyId = FAMILY_ID,
        pathSuffix = "measurements",
        bodyJson = """{"member_id":"mem-1","metric_type":"weight","value":$n}""",
        capturedAtEpochMs = 1_000L + n,
    )

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        OfflineState.markOnline()
        api = FakeApi()
    }

    @After fun teardown() {
        api.stop()
        ActivePerson.memberId = null
        OfflineState.markOnline()
        PendingNav.route = null
    }

    @Test fun measurementReceiptSurvivesTheActualEditorRouteClosing() {
        val session = testSession(onboarding = mapOf("measurements" to "done"))
        // The form opens at the real time, which must not be ahead of the clock it is checked against.
        val clock = com.dossiermd.MutableRetryClock(wall = System.currentTimeMillis())
        val vault = OfflineVault(tmp.root, { key }, retryClock = clock)
        val repo = api.repository(vault)
        val members = """[{"id":"mem-1","display_name":"Alex","is_self":true,"user_id":"user-1"}]"""
        api.on("families/$FAMILY_ID/members", members)
            .on("families/$FAMILY_ID/measurements", "[]").on("families/$FAMILY_ID/metric-ranges", "[]")
        val vm = compose.loggedInTestViewModel(repo, session)
        // Seed after the token-less ViewModel restore, which wipes the orphaned vault.
        vault.setActiveScope(session.me.id, FAMILY_ID)
        vault.write(session.me.id, FAMILY_ID, VaultDatasets.MEMBERS, members)
        OfflineState.markOffline(savedAt)
        compose.renderScreen { MainShell(vm, AuthState.LoggedIn(session), foregroundServices = false) }
        // Open through the shell: PendingNav accepts external notification/widget routes,
        // not this internal editor route, and would discard it before the form opens.
        compose.onNodeWithContentDescription("Add something").performClick()
        compose.awaitText("For Alex · the form opens ready to fill")
        compose.onNode(hasText("Reading", substring = false) and hasClickAction() and hasAnyAncestor(isDialog()))
            .performScrollTo().performClick()
        compose.awaitText("Save reading")
        org.junit.Assert.assertTrue(OfflineState.offline)
        org.junit.Assert.assertFalse(api.requests.contains("GET families/$FAMILY_ID/members"))
        compose.onNode(hasText("Weight", substring = false) and hasAnyAncestor(hasTestTag("entry-page"))).performClick()
        compose.onNodeWithContentDescription("Weight value").performTextReplacement("72.5")
        compose.onNodeWithText("Save reading").performClick()
        compose.waitUntil(5_000) { compose.onAllNodesWithTag("entry-page").fetchSemanticsNodes().isEmpty() }
        compose.awaitText(MEASUREMENT_CAPTURE_RECEIPT)
        compose.onNodeWithText("Save reading").assertDoesNotExist()
        compose.onNodeWithText("Retry sync", substring = false).assertIsEnabled()
        org.junit.Assert.assertEquals(1, runBlocking { repo.offlineQueue()!!.snapshot().size })
        org.junit.Assert.assertTrue(OfflineState.offline)
        org.junit.Assert.assertTrue(api.requestBodies.none { it.first == "POST" && it.second.endsWith("/measurements") })
    }

    @Test fun theShellShowsLocalParkingWithoutCallingItAServerRefusal() {
        val session = testSession()
        val clock = com.dossiermd.MutableRetryClock()
        val vault = OfflineVault(tmp.root, { key }, retryClock = clock)
        val vm = compose.loggedInTestViewModel(api.repository(vault), session)
        vault.setActiveScope(session.me.id, FAMILY_ID)
        runBlocking {
            val queue = vault.queue(session.me.id)
            queue.enqueue(entry(1).copy(capturedAtEpochMs = clock.wall - 358L * 86_400_000))
            queue.prepareForSend(entry(1).idempotencyKey, clock.wall)
        }
        OfflineState.markOffline(savedAt)
        compose.renderScreen { DossierMDTheme { MainShell(vm, AuthState.LoggedIn(session), foregroundServices = false) } }
        compose.awaitText("This attempt is too old to retry safely. Check your saved history before starting a new entry.")
        compose.onNodeWithText("1 saved entry needs history review").assertExists()
        compose.onNodeWithText(refusedBannerLine(1)).assertDoesNotExist()
        compose.onNodeWithText("Retry sync").assertDoesNotExist()
        compose.onNodeWithText("I've checked saved history").performClick()
        compose.awaitText("Starting a new entry could create a duplicate if the earlier save completed.")
        runBlocking {
            val parked = vault.queue(session.me.id).snapshot().single()
            org.junit.Assert.assertEquals("expired", parked.retryBlockedReason)
            org.junit.Assert.assertEquals(entry(1).bodyJson, parked.bodyJson)
        }
    }

    @Test fun theShellBannerCountsARefusedEntryApartFromTheOnesWaitingToSync() {
        val session = testSession()
        val vault = OfflineVault(tmp.root) { key }
        // After the view model: its cold start finds no tokens and wipes an orphaned vault.
        val vm = compose.loggedInTestViewModel(api.repository(vault), session)
        vault.setActiveScope(session.me.id, FAMILY_ID)
        runBlocking {
            val queue = vault.queue(session.me.id)
            queue.enqueue(entry(1))
            queue.enqueue(entry(2))
            queue.setFailure(entry(2).idempotencyKey, 422)
        }
        OfflineState.markOffline(savedAt)

        compose.renderScreen {
            DossierMDTheme { MainShell(vm, AuthState.LoggedIn(session), foregroundServices = false) }
        }

        compose.awaitText("Offline · 1 entry waiting to sync · 1 needs review")
        compose.onNodeWithText(refusedBannerLine(1)).assertExists()
        compose.onNodeWithText("2 entries waiting to sync", substring = true).assertDoesNotExist()
    }
}
