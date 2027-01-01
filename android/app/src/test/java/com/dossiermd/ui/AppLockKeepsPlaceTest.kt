package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.material3.TextField
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertIsOff
import androidx.compose.ui.test.assertIsOn
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isToggleable
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextReplacement
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.security.VaultCustody
import com.dossiermd.ui.design.AlertDialog
import com.dossiermd.ui.design.Dialog
import com.dossiermd.ui.design.DropdownMenu
import java.util.concurrent.CopyOnWriteArrayList
import javax.crypto.spec.SecretKeySpec
import okhttp3.mockwebserver.MockResponse
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowDialog
import org.robolectric.shadows.ShadowLooper
import org.robolectric.shadows.ShadowToast
import org.robolectric.util.ReflectionHelpers

/**
 * The app lock covers the screen the person was on instead of throwing it away: after the unlock the
 * same screen, back stack and typed text are there. While it is up nothing beneath can be seen, read
 * out, focused or reached, and a duress PIN or a sign-out removes it before anything else is shown.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class AppLockKeepsPlaceTest {
    @get:Rule(order = 0) val sessionCleanup = SessionHarnessCleanupRule()
    @get:Rule(order = 1) val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()

    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val typed = "Slept badly, headache since noon."
    private val field = hasContentDescription("How was your day?") and hasSetTextAction()
    /** Requests that reached the server with no session. */
    private val anonymous = CopyOnWriteArrayList<String>()

    @Before fun setup() {
        OfflineState.markOnline()
        VaultCustody.storeJournalKey("user-1", ByteArray(32) { 9 })
        PendingNav.route = null; PendingAdd.target = null; PendingOAuth.clear()
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1","journal_visibility":"family"}]""")
            .on("$base/usage", "{}")
            .on("feature-flags", com.google.gson.Gson().toJson(testSession().featureFlags))
            .on("$base/measurements/daily", """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[]}""")
            .on("me", """{"id":"user-1","email":"robert@example.com","display_name":"Robert Ellison","timezone":"UTC",
                "disclaimer_acknowledged_at":"2026-07-01T09:00:00Z","onboarding":{"welcome":"done"},
                "units":[{"id":"$FAMILY_ID","name":"Ellison household","is_personal":true,"role":"owner"}]}""")
            .onMethod("auth/refresh", "POST", """{"access_token":"new-access","refresh_token":"new-refresh","token_type":"bearer"}""")
        api.onMethodResponse("$base/notifications", "GET") { request ->
            if (request.getHeader("Authorization") == null) anonymous += request.path.orEmpty()
            MockResponse().setHeader("Content-Type", "application/json").setBody("[]")
        }
    }

    @After fun teardown() {
        api.stop()
        OfflineState.markOnline()
        PendingNav.route = null; PendingAdd.target = null; PendingOAuth.clear()
        VaultCustody.lockInMemory()
        ShadowToast.reset()
    }

    private fun repository(): DossierMDRepository =
        api.authenticatedRepository(OfflineVault(tmp.newFolder("vault")) { SecretKeySpec(ByteArray(32) { 7 }, "AES") })

    /** The real root over a signed-in session with the PIN lock on. */
    private fun signedIn(): MainViewModel {
        val vm = compose.loggedInTestViewModel(repository(), testSession().let {
            it.copy(me = it.me.copy(disclaimer_acknowledged_at = "2026-07-01T09:00:00Z"))
        })
        vm.enablePinLock(PIN, DURESS)
        compose.waitForSessionCondition(30_000) { vm.pinLockEnabled }
        compose.renderScreen {
            host = androidx.activity.compose.LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            AppRootContent(vm, foregroundServices = false)
        }
        compose.awaitText("Quick log")
        return vm
    }

    private fun openJournal() {
        compose.runOnIdle { PendingNav.route = "journal" }
        compose.awaitText("How was your day?")
        compose.onNode(field).performScrollTo().performTextReplacement(typed)
        compose.onNode(field and hasText(typed)).assertExists()
    }

    /** Away for an hour, past every timeout, and back. */
    private fun lock(vm: MainViewModel) {
        compose.runOnIdle {
            vm.onAppBackgrounded()
            ReflectionHelpers.setField(vm, "backgroundedAt",
                com.dossiermd.data.lockClock(vm.getApplication<android.app.Application>()).let {
                    it.copy(wallMs = it.wallMs - 60 * 60_000L, monotonicMs = it.monotonicMs - 60 * 60_000L)
                })
            vm.onAppForegrounded()
        }
        assertTrue(vm.locked)
        compose.awaitText("DossierMD is locked")
    }

    private fun enter(vm: MainViewModel, pin: String) {
        compose.onNode(hasText("PIN") and hasSetTextAction()).performTextReplacement(pin)
        compose.onNodeWithText("Unlock").performClick()
        compose.waitForSessionCondition(30_000) { !vm.locked && !vm.unlocking }
    }

    /** Accessibility services and autofill both walk the unmerged tree and pass over what is not placed. */
    private fun assertOnlyTheLockIsExposed() {
        compose.waitForIdle()
        val allowed = setOf("DossierMD is locked", "Enter your PIN to continue.", "PIN", "Unlock", "Use password instead", "")
        fun walk(node: androidx.compose.ui.semantics.SemanticsNode): List<String> = if (!node.layoutInfo.isPlaced) emptyList() else
            (node.config.getOrElseNullable(androidx.compose.ui.semantics.SemanticsProperties.Text) { null }.orEmpty().map { it.text } +
                listOfNotNull(node.config.getOrElseNullable(androidx.compose.ui.semantics.SemanticsProperties.EditableText) { null }?.text) +
                node.config.getOrElseNullable(androidx.compose.ui.semantics.SemanticsProperties.ContentDescription) { null }.orEmpty()) +
                node.children.flatMap(::walk)
        val exposed = compose.onAllNodes(androidx.compose.ui.test.isRoot(), useUnmergedTree = true)
            .fetchSemanticsNodes().flatMap(::walk)
        assertEquals("the lock left content readable", emptyList<String>(), exposed.filter { it !in allowed })
    }

    @Test fun typedTextAndTheScreenAreThereAfterTheUnlock() {
        val vm = signedIn()
        openJournal()

        lock(vm)
        assertOnlyTheLockIsExposed()

        enter(vm, PIN)
        compose.waitForIdle()
        compose.onNode(field and hasText(typed)).assertExists()
        // The back stack too: Back returns to the screen the journal was opened from.
        compose.runOnIdle { back().onBackPressed() }
        compose.awaitText("Quick log")
        assertEquals(0, compose.onAllNodesWithText("How was your day?").fetchSemanticsNodes().size)
    }

    @Test fun homeKeepsItsPlaceAndTheLoginItsEpoch() {
        val vm = compose.loggedInTestViewModel(repository())
        vm.enablePinLock(PIN, DURESS)
        compose.waitForSessionCondition(30_000) { vm.pinLockEnabled }
        val session = (vm.auth as AuthState.LoggedIn).session
        val places = mutableSetOf<Any>()
        compose.setContent {
            if (vm.locked) Text("DossierMD is locked")
            LockableShell(vm.locked) {
                // What Today and Me stand in: their scroll position and dialogs live inside it.
                RegimenDisplayOwner(vm.repo, session, !vm.locked) { places += remember { Any() } }
            }
        }
        val before = compose.runSessionIo { vm.repo.loadSession(refreshVault = false) }.sessionEpoch
        val sweep = OfflineState.recoveryVersion
        lock(vm)
        compose.runOnIdle { vm.unlockWithPin(PIN) }
        compose.waitForSessionCondition(30_000) { !vm.locked && !vm.unlocking }
        compose.waitForIdle()
        assertEquals("the page was built again", 1, places.size)
        assertEquals("the screens show what they read before the lock", sweep + 1, OfflineState.recoveryVersion)
        // Forms and feature reads are keyed on this: a reload after the unlock must not reset them.
        assertEquals(before, compose.runSessionIo { vm.repo.loadSession(refreshVault = false) }.sessionEpoch)
    }

    @Test fun hiddenScreensAskNothingUntilTheUnlock() {
        val vm = signedIn()
        compose.settleFakeApi()
        lock(vm)
        val before = api.requests.size
        // What a live event or a recovery sweep does to every mounted read.
        compose.runOnIdle { MembersRefresh.bump() }
        compose.mainClock.advanceTimeBy(30_000)
        compose.waitForIdle()
        assertEquals("a hidden screen read the server", emptyList<String>(), api.requests.drop(before))

        enter(vm, PIN)
        compose.waitUntil(10_000) { compose.waitForIdle(); api.requests.drop(before).any { it == "GET $base/members" } }
        assertEquals("a request went out with no session", emptyList<String>(), anonymous.toList())
        compose.awaitText("Quick log")
    }

    @Test fun aRequestBehindTheLockIsRefusedOnTheDevice() {
        val vm = signedIn()
        compose.settleFakeApi()
        lock(vm)
        val failure = compose.runSessionIo { runCatching { vm.repo.api.notifications(FAMILY_ID) }.exceptionOrNull() }
        assertTrue("$failure", failure is com.dossiermd.data.offline.AppLockedException)
        assertFalse("a lock is not an outage", OfflineState.offline)
        assertEquals(emptyList<String>(), anonymous.toList())
    }

    @Test fun backAndANotificationDoNotReachTheHiddenScreens() {
        val vm = signedIn()
        openJournal()
        lock(vm)
        compose.runOnIdle { back().onBackPressed() }
        enter(vm, PIN)
        compose.waitForIdle()
        compose.onNode(field and hasText(typed)).assertExists()

        lock(vm)
        compose.runOnIdle { PendingNav.route = "measurements" }
        compose.waitForIdle()
        assertEquals("held for the unlock", "measurements", PendingNav.route)
        assertOnlyTheLockIsExposed()
        enter(vm, PIN)
        compose.waitUntil(10_000) { compose.waitForIdle(); PendingNav.route == null }
        compose.waitUntil(10_000) { compose.onAllNodes(field).fetchSemanticsNodes().isEmpty() }
    }

    @Test fun aDuressPinRemovesTheHiddenScreensAndWhatWasPending() {
        val vm = signedIn()
        openJournal()
        lock(vm)
        compose.runOnIdle { PendingNav.route = "measurements"; PendingAdd.target = "event" }

        compose.onNode(hasText("PIN") and hasSetTextAction()).performTextReplacement(DURESS)
        compose.onNodeWithText("Unlock").performClick()
        compose.waitForSessionCondition(30_000) {
            vm.auth == AuthState.LoggedOut && !vm.locked
        }
        compose.awaitText("Sign in")
        assertEquals(0, compose.onAllNodesWithText(typed, substring = true, useUnmergedTree = true).fetchSemanticsNodes().size)
        assertFalse(HiddenShell.hidden)
        assertNull(PendingNav.route)
        assertNull(PendingAdd.target)
    }

    @Test fun usePasswordInsteadRemovesTheHiddenScreens() {
        val vm = signedIn()
        openJournal()
        lock(vm)
        compose.onNodeWithText("Use password instead").performScrollTo().performClick()
        // The lock's own dialog is not one of the hidden windows.
        compose.awaitText("Sign in with password?")
        assertEquals(android.view.View.VISIBLE, ShadowDialog.getLatestDialog().window!!.decorView.visibility)
        compose.onNodeWithText("Sign out").performClick()
        compose.runOnIdle { assertFalse(vm.keepsShellBehindLock) }
        compose.waitForSessionCondition(30_000) { vm.auth == AuthState.LoggedOut && !vm.locked }
        compose.awaitText("Sign in")
        assertEquals(0, compose.onAllNodesWithText(typed, substring = true, useUnmergedTree = true).fetchSemanticsNodes().size)
    }

    @Test fun aColdStartBehindTheLockKeepsNoShell() {
        val vm = compose.loggedInTestViewModel(repository())
        assertFalse(vm.keepsShellBehindLock)
    }

    // --- the shell wrapper and its windows -----------------------------------------------------

    private var hidden by mutableStateOf(false)

    @Test fun anOpenDialogIsHiddenWithItsTextAndComesBack() {
        lateinit var lifecycle: Lifecycle
        compose.setContent {
            LockableShell(hidden) {
                AlertDialog(onDismissRequest = {}, confirmButton = { Text("Save") }, text = {
                    lifecycle = LocalLifecycleOwner.current.lifecycle
                    var text by remember { mutableStateOf("") }
                    TextField(text, { text = it }, label = { Text("Note") })
                })
            }
        }
        compose.onNode(hasSetTextAction()).performTextReplacement(typed)
        val decor = ShadowDialog.getLatestDialog().window!!.decorView
        assertEquals(android.view.View.VISIBLE, decor.visibility)

        compose.runOnIdle { hidden = true }
        compose.waitForIdle()
        assertEquals("the dialog's window stayed over the lock", android.view.View.GONE, decor.visibility)
        assertEquals("a scanner in it kept the camera on", Lifecycle.State.CREATED, lifecycle.currentState)

        compose.runOnIdle { hidden = false }
        compose.waitForIdle()
        assertEquals(android.view.View.VISIBLE, decor.visibility)
        compose.onNode(hasSetTextAction() and hasText(typed)).assertExists()
    }

    @Test fun aTypedPasswordGoesAtTheLockAndAShownOnceResultWaits() {
        lateinit var answer: (String) -> Unit
        compose.setContent {
            LockableShell(hidden) {
                var password by rememberUntilLock { "" }
                var phrase by remember { mutableStateOf<String?>(null) }
                var note by remember { mutableStateOf("") }
                answer = { phrase = it }
                Column {
                    TextField(password, { password = it }, label = { Text("Password") })
                    TextField(note, { note = it }, label = { Text("Note") })
                    phrase?.let { Text(it) }
                }
            }
        }
        compose.onNode(hasText("Password") and hasSetTextAction()).performTextReplacement("correct horse")
        compose.onNode(hasText("Note") and hasSetTextAction()).performTextReplacement(typed)

        compose.runOnIdle { hidden = true }
        compose.waitForIdle()
        compose.runOnIdle { answer("arrived during the lock") }

        compose.runOnIdle { hidden = false }
        compose.onNodeWithText("arrived during the lock").assertExists()
        compose.onNode(hasText("Password") and hasSetTextAction()).assert(hasText("correct horse").not())
        compose.onNode(hasSetTextAction() and hasText(typed)).assertExists()
    }

    @Test fun anExportStartedBeforeTheLockIsAskedForAgain() {
        api.on("auth/2fa/status", """{"enabled":false}""")
        val vm = compose.loggedInTestViewModel(repository())
        compose.renderScreen { LockableShell(hidden) { DataExportScreen(vm, testSession()) } }
        compose.awaitText("Download my archive")
        compose.onNodeWithContentDescription("Protect with a passphrase").performScrollTo().performClick()
        compose.onNodeWithText("Archive passphrase").performScrollTo().performTextReplacement("archive-secret")
        compose.onNode(hasText("I'll keep the file and its passphrase safe.") and isToggleable()).performScrollTo().performClick().assertIsOn()
        compose.onNodeWithText("Download my archive").performScrollTo().performClick()
        compose.awaitText(RECENT_AUTH_TITLE)

        compose.runOnIdle { hidden = true }
        compose.waitForIdle()
        compose.runOnIdle { hidden = false }
        compose.waitForIdle()
        assertEquals("a prompt for the locked session came back", 0,
            compose.onAllNodesWithText(RECENT_AUTH_TITLE).fetchSemanticsNodes().size)
        // The passphrase went at the lock, so one tap must not download an unprotected archive.
        compose.onNode(hasText("This archive is not encrypted", substring = true) and isToggleable()).assertIsOff()
        compose.onNodeWithText("Download my archive").assertIsNotEnabled()
        assertFalse(api.requests.any { it == "GET $base/archive" })
    }

    @Test fun recordFormFieldsAreThereAfterTheUnlockAndGoWithTheLogin() {
        val vm = compose.loggedInTestViewModel(repository())
        vm.enablePinLock(PIN, DURESS)
        compose.waitForSessionCondition(30_000) { vm.pinLockEnabled }
        lateinit var kept: androidx.compose.runtime.MutableState<String>
        lateinit var own: androidx.compose.runtime.MutableState<String>
        compose.setContent {
            if (vm.locked) Text("DossierMD is locked")
            LockableShell(vm.locked) {
                kept = rememberField(rememberCreateFormMemory(vm.repo, FAMILY_ID, "mem-1"), "name") { "" }
                own = rememberField(null, "name") { "" }
            }
        }
        compose.runOnIdle { kept.value = typed; own.value = typed }
        lock(vm)
        compose.runOnIdle { vm.unlockWithPin(PIN) }
        compose.waitForSessionCondition(30_000) { !vm.locked && !vm.unlocking }
        compose.waitForIdle()
        assertEquals(listOf(typed, typed), listOf(kept.value, own.value))

        val old = kept
        compose.runSessionIo { vm.repo.tokens.clear() }
        compose.waitUntil(10_000) { compose.waitForIdle(); old.value.isEmpty() }
        assertEquals("the next login starts empty", "", kept.value)
    }

    @Test fun aTypedVoiceEntryIsThereAfterTheUnlock() {
        val vm = compose.loggedInTestViewModel(repository())
        vm.enablePinLock(PIN, DURESS)
        compose.waitForSessionCondition(30_000) { vm.pinLockEnabled }
        compose.renderScreen {
            if (vm.locked) Text("DossierMD is locked")
            LockableShell(vm.locked) { VoiceAssistant(vm.repo, testSession(), {}, initialMemberId = "mem-1") }
        }
        compose.awaitText("Type instead")
        compose.onNodeWithText("Type instead").performClick()
        compose.onNodeWithText("Type what to log").performScrollTo().performTextReplacement(typed)
        lock(vm)
        compose.runOnIdle { vm.unlockWithPin(PIN) }
        compose.waitForSessionCondition(30_000) { !vm.locked && !vm.unlocking }
        compose.onNode(hasSetTextAction() and hasText(typed)).assertExists()
    }

    @Test fun aPickedFileIsUsedAfterTheUnlock() {
        val used = mutableListOf<String>()
        lateinit var picked: (String) -> Unit
        compose.setContent { LockableShell(hidden) { picked = afterUnlock { used += it } } }
        compose.runOnIdle { picked("one") }
        assertEquals(listOf("one"), used)
        compose.runOnIdle { hidden = true }
        compose.runOnIdle { picked("two") }
        compose.waitForIdle()
        assertEquals("sent behind the lock", listOf("one"), used)
        compose.runOnIdle { hidden = false }
        compose.waitForIdle()
        assertEquals(listOf("one", "two"), used)
    }

    @Test fun aWindowAskedForBehindTheLockWaitsForTheUnlock() {
        var open by mutableStateOf(false)
        compose.setContent {
            LockableShell(hidden) {
                if (open) Dialog(onDismissRequest = {}) { Text("Result") }
                Column {
                    Text("Anchor")
                    DropdownMenu(expanded = true, onDismissRequest = {}) { Text("Menu row") }
                }
            }
        }
        compose.onNodeWithText("Menu row").assertExists()
        compose.runOnIdle { hidden = true; open = true }
        compose.waitForIdle()
        assertEquals(0, compose.onAllNodesWithText("Result").fetchSemanticsNodes().size)
        assertEquals("a menu stayed over the lock", 0, compose.onAllNodesWithText("Menu row").fetchSemanticsNodes().size)

        compose.runOnIdle { hidden = false }
        compose.onNodeWithText("Result").assertExists()
    }

    @Test fun hiddenContentIsStoppedAndCannotTakeFocus() {
        val requester = FocusRequester()
        var focused = false
        lateinit var lifecycle: Lifecycle
        compose.setContent {
            LockableShell(hidden) {
                lifecycle = LocalLifecycleOwner.current.lifecycle
                Column {
                    TextField("", {}, Modifier.focusRequester(requester).onFocusChanged { focused = it.isFocused })
                }
            }
        }
        compose.runOnIdle { requester.requestFocus() }
        compose.runOnIdle { assertTrue(focused); assertEquals(Lifecycle.State.RESUMED, lifecycle.currentState) }

        compose.runOnIdle { hidden = true }
        compose.runOnIdle { assertFalse("the keyboard still types below the lock", focused) }
        assertEquals(Lifecycle.State.CREATED, lifecycle.currentState)
        compose.runOnIdle { requester.requestFocus() }
        compose.runOnIdle { assertFalse("a hidden field took focus", focused) }
        assertEquals(0, compose.onAllNodes(hasSetTextAction(), useUnmergedTree = true)
            .fetchSemanticsNodes().count { it.layoutInfo.isPlaced })

        compose.runOnIdle { hidden = false }
        compose.runOnIdle { assertEquals(Lifecycle.State.RESUMED, lifecycle.currentState) }
    }

    @Test fun aToastOrAnotherAppDoesNotOpenOverTheLock() {
        val context = androidx.test.core.app.ApplicationProvider.getApplicationContext<android.content.Context>()
        val activity = org.robolectric.Robolectric.buildActivity(com.dossiermd.MainActivity::class.java).get()
        val intent = android.content.Intent(android.content.Intent.ACTION_VIEW, android.net.Uri.parse("https://example.test"))
        compose.setContent { LockableShell(hidden) { Text("Shell") } }

        compose.runOnIdle { hidden = true }
        compose.runOnIdle {
            android.widget.Toast.makeText(context, "Filed to Maya", android.widget.Toast.LENGTH_SHORT).showUnlessLocked()
            activity.startActivity(intent)
            // How the document scanner opens.
            activity.startIntentSenderForResult(android.app.PendingIntent.getActivity(context, 0, intent,
                android.app.PendingIntent.FLAG_IMMUTABLE).intentSender, 7, null, 0, 0, 0, null)
        }
        assertNull(ShadowToast.getTextOfLatestToast())
        assertNull(shadowOf(activity).nextStartedActivity)

        compose.runOnIdle { hidden = false }
        compose.runOnIdle {
            android.widget.Toast.makeText(context, "Filed to Maya", android.widget.Toast.LENGTH_SHORT).showUnlessLocked()
            activity.startActivity(intent)
        }
        ShadowLooper.idleMainLooper()
        assertEquals("Filed to Maya", ShadowToast.getTextOfLatestToast())
        assertEquals(intent.data, shadowOf(activity).nextStartedActivity?.data)
    }

    private lateinit var host: androidx.activity.OnBackPressedDispatcher
    private fun back(): androidx.activity.OnBackPressedDispatcher = host

    private companion object {
        const val PIN = "246813"
        const val DURESS = "975310"
    }
}
