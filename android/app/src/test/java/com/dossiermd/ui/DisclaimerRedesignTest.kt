package com.dossiermd.ui

import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.MutableState
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.FamilyKeyChange
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.util.ReflectionHelpers

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DisclaimerRedesignTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var vm: MainViewModel
    private val original = testSession()
    private val receipt = "2026-09-08T12:34:56Z"
    private val button = "I understand — continue"
    @Before fun setup() {
        api = FakeApi()
        vm = testViewModel(api.repository())
        compose.waitUntil(5000) {
            org.robolectric.shadows.ShadowLooper.idleMainLooper()
            vm.auth == AuthState.LoggedOut
        }
        compose.runOnIdle { setAuth(AuthState.LoggedIn(original)) }
    }
    @After fun close() { api.stop() }
    private fun setAuth(state: AuthState) {
        ReflectionHelpers.getField<MutableState<AuthState>>(vm, "auth\$delegate").value = state
    }
    private fun render(theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f, width: Int = 412, height: Int = 900) {
        compose.renderScreen(theme = theme, fontScale = scale, widthDp = width, heightDp = height) { DisclaimerGate(vm) }
    }
    private fun agree() {
        compose.onNode(isToggleable()).performScrollTo().performClick()
        compose.onNode(isToggleable()).assertIsOn()
        compose.waitForIdle()
    }
    private fun successfulResponse(delay: Long = 0) {
        api.on("me", Gson().toJson(original.me.copy(disclaimer_acknowledged_at = receipt)), bodyDelayMs = delay)
    }
    private fun current() = (vm.auth as AuthState.LoggedIn).session

    @Test fun failedSaveRetainsAgreementAndRetriesActualWrite() {
        api.on("me", "{}", statusCode = 503)
        render()
        compose.onNodeWithText(button).assertIsNotEnabled()
        agree()
        compose.onNodeWithText(button).performClick()
        compose.waitUntil(5000) { api.requests.any { it == "PATCH me" } &&
            compose.onAllNodesWithText(button).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(button).assertIsEnabled()
        compose.onNode(isToggleable()).assertIsOn()
        Assert.assertNull(current().me.disclaimer_acknowledged_at)
        successfulResponse()
        compose.onNodeWithText(button).performClick()
        compose.waitUntil(5000) { current().me.disclaimer_acknowledged_at == receipt }
        compose.onNodeWithText("Before you start").assertDoesNotExist()
        val writes = api.requestBodies.filter { it.first == "PATCH" && it.second == "me" }
        Assert.assertEquals(2, writes.size)
        Assert.assertEquals(writes[0].third, writes[1].third)
        Assert.assertTrue(Gson().fromJson(writes[0].third, com.google.gson.JsonObject::class.java)["acknowledge_disclaimer"].asBoolean)
    }

    @Test fun missingReceiptDoesNotDismissAndCanRetry() {
        api.on("me", Gson().toJson(original.me))
        render(); agree(); compose.onNodeWithText(button).performClick()
        compose.awaitText("The server did not confirm your acknowledgement. Please try again.")
        compose.onNodeWithText(button).assertIsEnabled()
        Assert.assertNull(current().me.disclaimer_acknowledged_at)
        successfulResponse(); compose.onNodeWithText(button).performClick()
        compose.waitUntil(5000) { current().me.disclaimer_acknowledged_at == receipt }
    }

    @Test fun busyGuardAndReceiptPreserveCurrentFamilyAndPreferences() {
        successfulResponse(delay = 1000)
        render(); agree(); compose.onNodeWithText(button).performClick()
        compose.onNodeWithText("Saving…").assertIsNotEnabled().tapEvenIfDisabled()
        val newer = original.copy(activeFamilyId = "family-new", role = "viewer",
            featureFlags = mapOf("exercise" to false), me = original.me.copy(display_name = "Updated name"))
        compose.runOnIdle { setAuth(AuthState.LoggedIn(newer)) }
        compose.waitUntil(5000) { current().me.disclaimer_acknowledged_at == receipt }
        Assert.assertEquals(newer.copy(me = newer.me.copy(disclaimer_acknowledged_at = receipt)), current())
        Assert.assertEquals(1, api.requests.count { it == "PATCH me" })
        Assert.assertFalse(api.requests.any { it == "GET me" })
    }

    @Test fun lateReceiptCannotRestoreSignedOutAccount() {
        successfulResponse(delay = 600)
        render(); agree(); compose.onNodeWithText(button).performClick()
        compose.waitUntil(3000) { api.requests.contains("PATCH me") }
        compose.runOnIdle { setAuth(AuthState.LoggedOut) }
        // Gate removal cancels its owned request; there is no background reload to resurrect auth.
        compose.waitForIdle()
        Assert.assertEquals(AuthState.LoggedOut, vm.auth)
        compose.onNodeWithText("Before you start").assertDoesNotExist()
    }

    @Test fun lateReceiptCannotApplyToDifferentSignedInUser() {
        successfulResponse(delay = 600)
        var completed = false
        var failure: Throwable? = null
        lateinit var requestScope: CoroutineScope
        compose.renderScreen {
            requestScope = rememberCoroutineScope()
            DisclaimerGate(vm)
        }
        compose.runOnIdle {
            requestScope.launch {
                runCatching { vm.acknowledgeDisclaimer(original.me.id) }.onFailure { failure = it }
                completed = true
            }
        }
        compose.waitUntil(3000) { api.requests.contains("PATCH me") }
        val other = original.copy(me = original.me.copy(id = "different-account"))
        compose.runOnIdle { setAuth(AuthState.LoggedIn(other)) }
        compose.waitUntil(5000) { completed }
        Assert.assertNotNull(failure)
        Assert.assertEquals(other, current())
    }

    @Test fun malformedServerTimestampCannotAcknowledge() {
        api.on("me", Gson().toJson(original.me.copy(disclaimer_acknowledged_at = "not-a-date")))
        render(); agree(); compose.onNodeWithText(button).performClick()
        compose.awaitText("The server did not confirm your acknowledgement. Please try again.")
        Assert.assertNull(current().me.disclaimer_acknowledged_at)
        compose.onNodeWithText(button).assertIsEnabled()
    }

    /**
     * The gate's "Sign out" used to call `vm.logout()` straight from the button, skipping
     * the counted unsent-entries warning every other sign-out entry point shows first.
     */
    @Test fun signOutWithQueuedEntriesShowsTheCountedConfirmBeforeSigningOut() {
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        val repo = api.repository(vault)
        // `loggedInTestViewModel` first lets the real `MainViewModel.restore()` run (a fresh repo
        // has no session, so it wipes the vault via `fallbackToLogin`→`discardSessionData` — the
        // production-correct "nothing to hold" cleanup) BEFORE forcing `auth` to LoggedIn by
        // reflection. Queuing writes before that point loses them to the wipe; queue AFTER instead.
        val queuedVm = compose.loggedInTestViewModel(repo, original)
        vault.setActiveScope(original.me.id, original.activeFamilyId)
        runBlocking {
            val queue = requireNotNull(repo.offlineQueue())
            repeat(2) { i ->
                queue.enqueue(
                    OfflineQueue.PendingWrite(
                        idempotencyKey = "queued-key-$i",
                        kind = "measurement",
                        familyId = FAMILY_ID,
                        pathSuffix = "measurements",
                        bodyJson = """{"member_id":"mem-1","metric_type":"weight","value":70}""",
                        capturedAtEpochMs = 1_788_851_100_000L + i,
                    ),
                )
            }
        }
        compose.renderScreen { DisclaimerGate(queuedVm) }
        // rememberQueuedWriteCount loads off Dispatchers.IO; give it real wall-clock time to
        // settle before tapping "Sign out" — tapping on the stale initial zero takes the
        // empty-queue one-tap branch straight to vm.logout(), and once signed out there is no
        // recovering the dialog no matter how long awaitText below then waits.
        repeat(25) { compose.waitForIdle(); Thread.sleep(20) }
        compose.onNodeWithText("Sign out").performClick()
        compose.awaitText("2 entries saved on this device have not been sent yet. Signing out deletes them.")
        Assert.assertTrue("still signed in until the counted confirm is accepted", queuedVm.auth is AuthState.LoggedIn)
    }

    /** Nothing is queued, but the only copy of the family's new recovery phrase goes with the login. */
    @Test fun signOutWithAnUnsavedRecoveryPhraseAsksFirst() {
        publishUnsavedPhrase()
        try {
            render()
            compose.onNodeWithText("Sign out").performClick()
            compose.awaitText(KeyChangeCopy.SIGN_OUT)
            Assert.assertTrue(vm.auth is AuthState.LoggedIn)
            compose.onNodeWithText("Cancel").performClick()
            Assert.assertNotNull(FamilyKeyChange.pending)
        } finally {
            FamilyKeyChange.forget()
        }
    }

    /** With nothing queued, signing out from the gate stays the one tap it always was. */
    @Test fun signOutWithNoQueuedEntriesStaysOneTap() {
        render()
        compose.onNodeWithText("Sign out").performClick()
        compose.waitUntil(5000) {
            org.robolectric.shadows.ShadowLooper.idleMainLooper()
            vm.auth == AuthState.LoggedOut
        }
    }

    @Test fun lightGate() { render(); compose.captureDialog("disclaimer-light") }
    @Test fun darkGate() { render(ThemeMode.DARK); agree(); compose.captureDialog("disclaimer-dark") }
    @Test fun enlargedGateKeepsFullLegalCopyAndActionReachable() {
        render(ThemeMode.DARK, 2f)
        compose.captureDialog("disclaimer-large")
        agree()
        compose.onNodeWithText(button).assertIsDisplayed().assertIsEnabled()
        compose.captureDialog("disclaimer-large-agreed")
    }
    @Test fun landscapeGateKeepsAcknowledgementReachable() {
        render(scale = 2f, width = 900, height = 412)
        agree()
        compose.onNodeWithText(button).assertIsDisplayed().assertIsEnabled()
        compose.captureDialog("disclaimer-landscape-large")
    }
}
