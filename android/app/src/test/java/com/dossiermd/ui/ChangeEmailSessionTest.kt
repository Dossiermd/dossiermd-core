package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextInput
import com.dossiermd.data.AppGson
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.prepareChanges
import com.dossiermd.data.TokenStore
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultCodec
import com.dossiermd.health.HealthConnectManager
import com.google.gson.Gson
import java.io.File
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.SocketPolicy
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * Changing the sign-in email ends the session.
 *
 * The server bumps `token_version`, so the caller signs out, and signing out deletes the offline
 * vault AND the entries queued on this device — so the dialog has to say what it would delete, in
 * the sign-out confirm's words. And the change commits BEFORE it answers: a lost answer may have
 * changed the address, so only DossierMD's own refusal may blame the password.
 *
 * Twin of iOS `AccountDialogs.swift` `ChangeEmailDialog` / `changeEmailFailureMessage` (same strings).
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ChangeEmailSessionTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()
    private val server = MockWebServer()
    private val ctx get() = RuntimeEnvironment.getApplication()

    private val PASSWORD_COPY = "Couldn't change email — check your password, or it may be in use."

    @After fun teardown() {
        OfflineState.markOnline()
        server.shutdown()
    }

    private fun json(code: Int, body: String) =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

    /** A real repository over [server], answered by [answer]; FakeApi cannot drop a socket. */
    // The dialog reads the 2FA status for the passkey re-auth rule; that read is not an account action.
    private fun nextAction(timeoutMs: Long = 2_000): RecordedRequest? =
        generateSequence { server.takeRequest(timeoutMs, TimeUnit.MILLISECONDS) }.firstOrNull { it.path != "/auth/2fa/status" }

    private fun repoOver(vault: OfflineVault? = null, answer: (RecordedRequest) -> MockResponse): DossierMDRepository {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse = answer(request)
        }
        val service = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .addConverterFactory(GsonConverterFactory.create(AppGson))
            .build()
            .create(ApiService::class.java)
        return DossierMDRepository(service, TokenStore(ctx), HealthConnectManager(ctx), vault = vault).prepareChanges()
    }

    private fun typeAndSave() {
        compose.onNodeWithText("New email address").performTextInput("robert.new@example.com")
        // The Security page behind the dialog can show its own "Current password" (two-factor setup),
        // so the dialog's field is the one asked for.
        compose.onNode(
            androidx.compose.ui.test.hasText("Current password") and
                androidx.compose.ui.test.hasSetTextAction() and
                androidx.compose.ui.test.hasAnyAncestor(androidx.compose.ui.test.isDialog()),
        ).performTextInput("the-current-one")
        compose.onNodeWithText("Save").performClick()
    }

    @Test fun theUnsentEntriesWarningIsTheSignOutConfirmsWords() {
        assertNull(unsentEntriesWarning(0))
        assertEquals("1 entry saved on this device has not been sent yet. Signing out deletes it.", unsentEntriesWarning(1))
        assertEquals(
            "2 entries saved on this device have not been sent yet. Signing out deletes them.",
            unsentEntriesWarning(2),
        )
    }

    /** Offline cold-start hardening: a null count (the queue's load could not be read — see
     *  [rememberQueuedWriteCount]) must warn, not read as "nothing queued". */
    @Test fun theUnsentEntriesWarningIsCautiousWhenTheCountIsUnknown() {
        assertEquals(
            "Some entries saved on this device may not have been sent yet. Signing out could delete them.",
            unsentEntriesWarning(null),
        )
    }

    /**
     * `OfflineQueue.ensureLoaded` deliberately THROWS on a non-auth cipher error (a transient
     * StrongBox failure over an unsent v1 queue) instead of reading the queue as empty, so unsent
     * entries are never sealed over. [rememberQueuedWriteCount] must survive that throw — the
     * dialog has to show the CAUTIOUS copy, never nothing (which would say a sign-out is free when
     * it might not be) and never crash the composition.
     */
    @Test fun aQueueLoadThatThrowsShowsTheCautiousWarningInstead() {
        val realKey = SecretKeySpec(ByteArray(32) { 7 }, "AES")
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(7), "AES") } // always a bad key
        vault.setActiveScope("user-1", FAMILY_ID)
        // A pre-F1 v1 queue.bin, sealed directly (OfflineQueue only ever writes v2): the NEXT load
        // has something to fail on — an absent file never throws.
        File(File(tmp.root, "user-1"), "queue.bin").apply {
            parentFile!!.mkdirs()
            writeBytes(
                VaultCodec.sealWith(
                    VaultCodec.KEYSTORE_VERSION,
                    realKey,
                    Gson().toJson(
                        listOf(
                            OfflineQueue.PendingWrite(
                                idempotencyKey = "queued-key-0",
                                kind = "measurement",
                                familyId = FAMILY_ID,
                                pathSuffix = "measurements",
                                bodyJson = """{"member_id":"mem-1","metric_type":"weight","value":70}""",
                                capturedAtEpochMs = 1_788_851_100_000L,
                            ),
                        ),
                    ).toByteArray(),
                    VaultCodec.aad("user-1", "", "queue"),
                ),
            )
        }
        val repo = repoOver(vault) { json(404, """{"detail":"Not Found"}""") }
        compose.renderScreen { ChangeEmailDialog(repo, onChanged = {}, onDismiss = {}, me = testSession().me) }

        // A queue that cannot be opened is its own answer since the queue learned to tell
        // "cannot open" from "empty": the dialog names it instead of the can't-tell copy.
        compose.awaitText(com.dossiermd.data.offline.QUEUE_CANNOT_OPEN_SIGN_OUT)
        assertEquals(0, compose.countOf("2 entries saved on this device"))
    }

    /** The change signs out, which deletes the queue: with two unsent entries, it says so first. */
    @Test fun twoQueuedEntriesAreNamedBeforeTheChange() {
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        val repo = repoOver(vault) { json(404, """{"detail":"Not Found"}""") }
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
        compose.renderScreen { ChangeEmailDialog(repo, onChanged = {}, onDismiss = {}, me = testSession().me) }

        compose.awaitText("2 entries saved on this device have not been sent yet. Signing out deletes them.")
    }

    /** No queue, no warning: the ordinary change stays unencumbered. */
    @Test fun anEmptyQueueSaysNothingAboutUnsentEntries() {
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        val repo = repoOver(vault) { json(404, """{"detail":"Not Found"}""") }
        compose.renderScreen { ChangeEmailDialog(repo, onChanged = {}, onDismiss = {}, me = testSession().me) }

        compose.awaitText("New email address")
        compose.waitForIdle()
        assertEquals(0, compose.countOf("saved on this device has not been sent"))
        assertEquals(0, compose.countOf("saved on this device have not been sent"))
    }

    /** A connection lost after the request was sent: the address may have changed. */
    @Test fun aLostAnswerIsNotBlamedOnThePassword() {
        val repo = repoOver { MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST) }
        var changed = 0
        compose.renderScreen { ChangeEmailDialog(repo, onChanged = { changed++ }, onDismiss = {}, me = testSession().me) }

        typeAndSave()

        compose.awaitText(CHANGE_EMAIL_UNCONFIRMED)
        assertEquals(0, compose.countOf(PASSWORD_COPY))
        assertEquals("an unconfirmed change must not sign out on its own", 0, changed)
    }

    /** DossierMD's own JSON refusal is the one failure that may blame the password. */
    @Test fun aJson400SaysCheckYourPassword() {
        val repo = repoOver { json(400, """{"detail":"email already in use"}""") }
        compose.renderScreen { ChangeEmailDialog(repo, onChanged = {}, onDismiss = {}, me = testSession().me) }

        typeAndSave()

        compose.awaitText(PASSWORD_COPY)
        assertEquals(0, compose.countOf(CHANGE_EMAIL_UNCONFIRMED))
    }

    @Test fun anOffSwitch204KeepsTheExistingSignOutFlow() {
        val repo = repoOver { MockResponse().setResponseCode(204) }
        var changed = 0
        compose.renderScreen { ChangeEmailDialog(repo, onChanged = { changed++ }, onDismiss = {}, me = testSession().me) }

        typeAndSave()

        compose.waitUntil(5_000) { changed == 1 }
        assertEquals(0, compose.countOf("6-digit code"))
    }

    @Test fun anAcceptedChangeSignsOutOnlyAfterTheNormalizedCodeIsConfirmed() {
        val repo = repoOver { request ->
            when (request.path) {
                "/auth/change-email" -> json(202, """{"status":"verification_sent","pending_email":"robert.new@example.com"}""")
                "/auth/email/confirm" -> MockResponse().setResponseCode(204)
                else -> json(404, """{"detail":"Not Found"}""")
            }
        }
        var changed = 0
        compose.renderScreen { ChangeEmailDialog(repo, onChanged = { changed++ }, onDismiss = {}, me = testSession().me) }

        typeAndSave()

        compose.awaitText("If this address can be used, we sent a 6-digit code to robert.new@example.com.")
        assertEquals("202 must keep the session", 0, changed)
        compose.onNodeWithText("Confirm").assertIsNotEnabled()
        compose.onNodeWithContentDescription("6-digit code").performTextInput(" 012-345 ")
        compose.onNodeWithText("Confirm").performClick()
        compose.waitUntil(5_000) { changed == 1 }
        assertEquals("/auth/change-email", nextAction()?.path)
        val confirm = requireNotNull(nextAction())
        assertEquals("/auth/email/confirm", confirm.path)
        assertEquals("012345", Gson().fromJson(confirm.body.readUtf8(), com.dossiermd.data.ConfirmEmailRequest::class.java).code)
    }

    @Test fun aWrongCodeStaysInTheDialogWithoutEndingTheSessionOrDeletingQueuedEntries() {
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        val repo = repoOver(vault) {
            json(400, """{"detail":{"code":"code_invalid","message":"server detail"}}""")
        }
        val queue = requireNotNull(repo.offlineQueue())
        runBlocking {
            queue.enqueue(
                OfflineQueue.PendingWrite(
                    idempotencyKey = "email-code-queued-entry",
                    kind = "measurement",
                    familyId = FAMILY_ID,
                    pathSuffix = "measurements",
                    bodyJson = """{"member_id":"mem-1","metric_type":"weight","value":70}""",
                    capturedAtEpochMs = 1_788_851_100_000L,
                ),
            )
        }
        var changed = 0
        compose.renderScreen {
            ChangeEmailDialog(repo, onChanged = { changed++ }, onDismiss = {}, pendingEmail = "new@example.com")
        }

        compose.awaitText("If this address can be used, we sent a 6-digit code to new@example.com.")
        compose.onNodeWithContentDescription("6-digit code").performTextInput("012345")
        compose.onNodeWithText("Confirm").performClick()

        compose.awaitText("That code is wrong or has expired.")
        assertEquals(0, changed)
        assertEquals(0, compose.countOf(CHANGE_EMAIL_UNCONFIRMED))
        assertEquals(1, runBlocking { queue.size() })
        compose.onNodeWithContentDescription("6-digit code").assertExists()
    }

    @Test fun aTerminal400ShowsTheServersMessageInsteadOfBlamingTheCode() {
        val repo = repoOver {
            json(400, """{"detail":{"code":"email_unavailable","message":"That address can no longer be used. Try a different one."}}""")
        }
        var changed = 0
        compose.renderScreen {
            ChangeEmailDialog(repo, onChanged = { changed++ }, onDismiss = {}, pendingEmail = "new@example.com")
        }

        compose.onNodeWithContentDescription("6-digit code").performTextInput("012345")
        compose.onNodeWithText("Confirm").performClick()

        compose.awaitText("That address can no longer be used. Try a different one.")
        assertEquals(0, compose.countOf(CODE_INVALID_COPY))
        assertEquals(0, changed)
    }

    @Test fun aLostCodeConfirmationKeepsTheExistingUnconfirmedChangeCopy() {
        val repo = repoOver { MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST) }
        var changed = 0
        compose.renderScreen {
            ChangeEmailDialog(repo, onChanged = { changed++ }, onDismiss = {}, pendingEmail = "new@example.com")
        }

        compose.onNodeWithContentDescription("6-digit code").performTextInput("012345")
        compose.onNodeWithText("Confirm").performClick()

        compose.awaitText(CHANGE_EMAIL_UNCONFIRMED)
        assertEquals(0, changed)
        assertEquals(0, compose.countOf(CODE_INVALID_COPY))
    }

    @Test fun theSharedVerifyCodeFieldAcknowledgesSuccessAndCoolsDownResend() {
        val repo = repoOver { request ->
            if (request.path == "/auth/email/resend") json(200, """{"status":"verification_sent"}""")
            else MockResponse().setResponseCode(204)
        }
        var verified = 0
        compose.renderScreen {
            EmailCodeField(repo, "current@example.com", enabled = true, changingEmail = false, onConfirmed = { verified++ })
        }

        compose.onNodeWithText(RESEND_COPY).performClick()
        compose.awaitText("Sent.")
        compose.onNodeWithText(RESEND_COPY).assertIsNotEnabled()
        compose.onNodeWithContentDescription("6-digit code").performTextInput("012345")
        compose.onNodeWithText("Confirm").performClick()
        compose.waitUntil(5_000) { verified == 1 }
    }

    @Test fun codeConfirmationAndResendAreDisabledWhenAccountActionsAreUnavailable() {
        val repo = repoOver { MockResponse().setResponseCode(204) }
        compose.renderScreen {
            ChangeEmailDialog(repo, onChanged = {}, onDismiss = {}, pendingEmail = "new@example.com", enabled = false)
        }

        compose.onNodeWithText("Confirm").assertIsNotEnabled()
        compose.onNodeWithText(RESEND_COPY).assertIsNotEnabled()
        compose.onNodeWithContentDescription("6-digit code").assertIsNotEnabled()
        assertNull(nextAction(timeoutMs = 200))
    }

    @Test fun codeConfirmationAndResendAreDisabledOffline() {
        val repo = repoOver { MockResponse().setResponseCode(204) }
        OfflineState.markOffline(null)
        compose.renderScreen {
            ChangeEmailDialog(repo, onChanged = {}, onDismiss = {}, pendingEmail = "new@example.com")
        }

        compose.onNodeWithText("Confirm").assertIsNotEnabled()
        compose.onNodeWithText(RESEND_COPY).assertIsNotEnabled()
        compose.onNodeWithContentDescription("6-digit code").assertIsNotEnabled()
        assertNull(nextAction(timeoutMs = 200))
    }

    @Test fun verifyingTheCurrentAddressRefetchesMeAndKeepsTheSession() {
        val meReads = AtomicInteger()
        val initial = testSession().let { it.copy(me = it.me.copy(email_status = "unverified")) }
        val repo = repoOver { request ->
            when (request.path) {
                "/auth/2fa/status" -> json(200, """{"enabled":false}""")
                "/auth/email/verify" -> json(200, """{"status":"verification_sent"}""")
                "/auth/email/confirm" -> MockResponse().setResponseCode(204)
                "/me" -> {
                    meReads.incrementAndGet()
                    json(200, Gson().toJson(initial.me.copy(email_status = "verified")))
                }
                else -> json(404, """{"detail":"Not Found"}""")
            }
        }
        val vm = compose.loggedInTestViewModel(repo, initial)
        compose.renderScreen {
            SecurityScreen(vm, (vm.auth as? AuthState.LoggedIn)?.session ?: initial)
        }

        compose.onNodeWithText("Verify").performClick()
        compose.awaitText("We sent a 6-digit code to robert@example.com.")
        compose.onNodeWithContentDescription("6-digit code").performTextInput("012345")
        compose.onNodeWithText("Confirm").performClick()

        compose.awaitText("Verified")
        assertEquals(2, meReads.get())
        assertEquals("verified", (vm.auth as AuthState.LoggedIn).session.me.email_status)
        assertEquals("owner", (vm.auth as AuthState.LoggedIn).session.role)
        compose.onNodeWithText("Verify").assertDoesNotExist()
    }

    @Test fun cancellingAPendingChangeRefetchesMeAndKeepsTheSession() {
        val cancels = AtomicInteger()
        val initial = testSession().let { it.copy(me = it.me.copy(pending_email = "new@example.com")) }
        val repo = repoOver { request ->
            when {
                request.path == "/auth/2fa/status" -> json(200, """{"enabled":false}""")
                request.path == "/auth/email/resend" -> json(429, "{}").setHeader("Retry-After", "120")
                request.path == "/auth/change-email" && request.method == "DELETE" ->
                    if (cancels.incrementAndGet() == 1) json(500, "{}") else MockResponse().setResponseCode(204)
                request.path == "/me" ->
                    json(200, Gson().toJson(initial.me.copy(pending_email = if (cancels.get() > 1) null else "new@example.com")))
                else -> json(404, """{"detail":"Not Found"}""")
            }
        }
        val vm = compose.loggedInTestViewModel(repo, initial)
        compose.renderScreen { SecurityScreen(vm, (vm.auth as? AuthState.LoggedIn)?.session ?: initial) }

        // A wait of the resend says nothing about the cancel: its own failure is shown.
        compose.onNodeWithText(RESEND_COPY).performClick()
        compose.waitUntil(5_000) {
            compose.onAllNodesWithText("Try again in", substring = true).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText(CANCEL_CHANGE_COPY).performClick()
        compose.awaitText(CANCEL_CHANGE_FAILED_COPY)
        compose.onNodeWithText("$PENDING_COPY: new@example.com").assertExists()
        compose.waitForIdle()
        compose.onNodeWithText(CANCEL_CHANGE_COPY).performClick()

        compose.awaitText(CHANGE_CANCELLED_COPY)
        compose.waitUntil(5_000) { compose.countOf("$PENDING_COPY: new@example.com") == 0 }
        assertNull((vm.auth as AuthState.LoggedIn).session.me.pending_email)

        // The next change must not look cancelled too.
        compose.onNodeWithText("Change email").performClick()
        compose.waitUntil(5_000) { compose.countOf(CHANGE_CANCELLED_COPY) == 0 }
    }

    @Test fun viewersCanVerifyAndChangeTheirOwnEmail() {
        val writes = AtomicInteger()
        val repo = repoOver { request ->
            if (request.method == "POST") writes.incrementAndGet()
            when (request.path) {
                "/auth/2fa/status" -> json(200, """{"enabled":false}""")
                "/auth/email/verify" -> json(202, """{"status":"verification_sent"}""")
                "/auth/change-email" -> json(202, """{"status":"verification_sent","pending_email":"robert.new@example.com"}""")
                "/me" -> json(200, Gson().toJson(testSession(role = "viewer").me.copy(email_status = "unverified")))
                "/feature-flags" -> json(200, "{}")
                "/families/$FAMILY_ID/members" -> json(200, "[]")
                "/families/$FAMILY_ID/usage" -> json(200, "{}")
                else -> json(404, """{"detail":"Not Found"}""")
            }
        }
        val session = testSession(role = "viewer").let {
            it.copy(me = it.me.copy(email_status = "unverified", pending_email = "new@example.com"))
        }
        val vm = compose.loggedInTestViewModel(repo, session)
        compose.renderScreen { SecurityScreen(vm, (vm.auth as? AuthState.LoggedIn)?.session ?: session) }

        compose.awaitText("Waiting for confirmation: new@example.com")
        compose.onNodeWithText("Verify").assertIsEnabled()
        compose.onNodeWithText("Enter code").assertIsEnabled()
        compose.onNodeWithText(RESEND_COPY).assertIsEnabled()
        compose.onNodeWithText("Change email").assertIsEnabled()
        assertEquals(0, writes.get())
        compose.onNodeWithText("Verify").performClick()
        compose.awaitText("We sent a 6-digit code to robert@example.com.")
        assertEquals(1, writes.get())
        compose.onNodeWithText("Cancel").performClick()
        compose.onNodeWithText("Change email").performClick()
        typeAndSave()
        compose.awaitText("If this address can be used, we sent a 6-digit code to robert.new@example.com.")
        assertEquals(2, writes.get())
    }

    /** Another device replaced the change while this dialog was open: Resend shows the new address. */
    @Test fun anOpenCodeDialogFollowsAChangeFromAnotherDevice() {
        val waiting = java.util.concurrent.atomic.AtomicReference<String?>("b@example.com")
        val base = testSession()
        val initial = base.copy(me = base.me.copy(pending_email = "b@example.com"))
        val repo = repoOver { request ->
            when (request.path) {
                "/auth/2fa/status" -> json(200, """{"enabled":false}""")
                "/auth/email/resend" -> json(200, """{"status":"verification_sent"}""")
                "/me" -> json(200, Gson().toJson(base.me.copy(pending_email = waiting.get())))
                "/feature-flags" -> json(200, "{}")
                "/families/$FAMILY_ID/members" -> json(200, "[]")
                "/families/$FAMILY_ID/usage" -> json(200, "{}")
                else -> json(404, """{"detail":"Not Found"}""")
            }
        }
        val vm = compose.loggedInTestViewModel(repo, initial)
        compose.renderScreen { SecurityScreen(vm, (vm.auth as? AuthState.LoggedIn)?.session ?: initial) }
        val inDialog = androidx.compose.ui.test.hasAnyAncestor(androidx.compose.ui.test.isDialog())
        compose.awaitText("Waiting for confirmation: b@example.com")
        compose.onNodeWithText("Enter code").performClick()
        compose.awaitText("If this address can be used, we sent a 6-digit code to b@example.com.")
        compose.onNodeWithContentDescription("6-digit code").performTextInput("012345")
        compose.onNodeWithText("Confirm").assertIsEnabled()

        waiting.set("c@example.com")
        compose.onNode(androidx.compose.ui.test.hasText(RESEND_COPY) and inDialog).performClick()

        compose.awaitText("If this address can be used, we sent a 6-digit code to c@example.com.")
        assertEquals(0, compose.countOf("6-digit code to b@example.com"))
        compose.onNodeWithText("Confirm").assertIsNotEnabled()
        compose.awaitText("Sent.")
    }

    /** The verify code became the code of a change: the dialog asks for that one instead. */
    @Test fun anOpenVerifyDialogTurnsIntoTheChangeFromAnotherDevice() {
        val waiting = java.util.concurrent.atomic.AtomicReference<String?>(null)
        val base = testSession()
        val initial = base.copy(me = base.me.copy(email_status = "unverified"))
        val repo = repoOver { request ->
            when (request.path) {
                "/auth/2fa/status" -> json(200, """{"enabled":false}""")
                "/auth/email/verify", "/auth/email/resend" -> json(202, """{"status":"verification_sent"}""")
                "/me" -> json(200, Gson().toJson(initial.me.copy(pending_email = waiting.get())))
                "/feature-flags" -> json(200, "{}")
                "/families/$FAMILY_ID/members" -> json(200, "[]")
                "/families/$FAMILY_ID/usage" -> json(200, "{}")
                else -> json(404, """{"detail":"Not Found"}""")
            }
        }
        val vm = compose.loggedInTestViewModel(repo, initial)
        compose.renderScreen { SecurityScreen(vm, (vm.auth as? AuthState.LoggedIn)?.session ?: initial) }
        compose.onNodeWithText("Verify").performClick()
        compose.awaitText("We sent a 6-digit code to robert@example.com.")
        compose.onNodeWithContentDescription("6-digit code").performTextInput("012345")

        waiting.set("c@example.com")
        compose.onNodeWithText(RESEND_COPY).performClick()

        compose.awaitText("If this address can be used, we sent a 6-digit code to c@example.com.")
        assertEquals(0, compose.countOf("6-digit code to robert@example.com"))
        compose.onNodeWithText("Confirm").assertIsNotEnabled()

        // That change ended: the dialog asks for the verify code again.
        waiting.set(null)
        compose.onNode(androidx.compose.ui.test.hasText(RESEND_COPY) and
            androidx.compose.ui.test.hasAnyAncestor(androidx.compose.ui.test.isDialog())).performClick()
        compose.awaitText("We sent a 6-digit code to robert@example.com.")
    }

    @Test fun startingVerificationThenCancellingClearsTheSupersededPendingChange() {
        val initial = testSession().let {
            it.copy(me = it.me.copy(email_status = "unverified", pending_email = "old-pending@example.com"))
        }
        val verifying = AtomicBoolean()
        val meReads = AtomicInteger()
        val repo = repoOver { request ->
            when (request.path) {
                "/auth/2fa/status" -> json(200, """{"enabled":false}""")
                "/auth/email/verify" -> {
                    verifying.set(true)
                    json(202, """{"status":"verification_sent"}""")
                }
                "/me" -> {
                    meReads.incrementAndGet()
                    json(200, Gson().toJson(if (verifying.get()) initial.me.copy(pending_email = null) else initial.me))
                }
                "/feature-flags" -> json(200, "{}")
                "/families/$FAMILY_ID/members" -> json(200, "[]")
                "/families/$FAMILY_ID/usage" -> json(200, "{}")
                else -> json(404, """{"detail":"Not Found"}""")
            }
        }
        val vm = compose.loggedInTestViewModel(repo, initial)
        compose.renderScreen { SecurityScreen(vm, (vm.auth as? AuthState.LoggedIn)?.session ?: initial) }
        compose.awaitText("Waiting for confirmation: old-pending@example.com")
        compose.onNodeWithText("Verify").performClick()
        compose.awaitText("We sent a 6-digit code to robert@example.com.")
        compose.onNodeWithText("Cancel").performClick()

        compose.waitUntil(5_000) {
            (vm.auth as? AuthState.LoggedIn)?.session?.me?.pending_email == null && meReads.get() >= 2
        }
        compose.onNodeWithText("Waiting for confirmation: old-pending@example.com").assertDoesNotExist()
        compose.onNodeWithText("Enter code").assertDoesNotExist()
        compose.onNodeWithText("Verify").assertIsEnabled()
    }

    /** The copy is iOS `changeEmailFailureMessage`'s, verbatim. */
    @Test fun theUnconfirmedCopyIsTheIosText() {
        assertEquals(
            "We couldn't confirm the change. If you get signed out, sign in with your new email; otherwise try again.",
            CHANGE_EMAIL_UNCONFIRMED,
        )
    }
}
