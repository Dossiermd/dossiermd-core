package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextInput
import com.dossiermd.data.FamilyKeyChange
import com.dossiermd.data.KeysReleasedOut
import com.dossiermd.data.LoginResult
import com.dossiermd.data.Me
import com.dossiermd.data.NotificationOut
import com.dossiermd.data.SecurityActivityOut
import com.dossiermd.data.StepUpPasskeys
import com.dossiermd.data.StepUpPasskeysUnavailable
import com.google.gson.Gson
import com.google.gson.JsonParser
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowLooper
import retrofit2.HttpException
import retrofit2.Response

/** Android half of the account-takeover client tests. TWIN: ios/DossierMDTests/AccountTakeoverClientTests.swift. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class AccountTakeoverClientTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private var signedInModel: MainViewModel? = null
    private val assertion = """{"id":"credential","type":"public-key"}"""

    @Before fun setup() {
        api = FakeApi()
            .on("me", Gson().toJson(testSession().me))
            .on("families/$FAMILY_ID/members", "[]")
            .on("feature-flags", "{}")
            .on("families/$FAMILY_ID/usage", Gson().toJson(com.dossiermd.data.UsageOut()))
            // The app signs in with OPAQUE and never posts to the legacy auth/login: the passkey
            // challenge is what the password step's second request answers.
            .onOpaqueSignIn("correct horse", """{"passkey_required":true,"challenge":"factor-challenge"}""")
            .on("auth/passkey-factor/begin", """{"handle":"handle-1","options":{"challenge":"c"}}""")
            .on("auth/passkey-factor/complete", """{"access_token":"factor-access","refresh_token":"factor-refresh"}""")
    }
    @After fun cleanup() {
        signedInModel?.let { it.onAppBackgrounded(); compose.clearSessionStore(it.repo.tokens) }
        resetOpaqueSignIn()
        api.stop()
    }

    private fun model(): MainViewModel {
        val repo = api.repository()
        compose.clearSessionStore(repo.tokens)
        val vm = testViewModel(repo)
        compose.waitForSessionCondition { vm.auth == AuthState.LoggedOut }
        signedInModel = vm
        return vm
    }

    /** A restored session that did not come from the OPAQUE sign-in: not password-never-sent. */
    private fun legacySession(): MainViewModel =
        compose.loggedInTestViewModel(api.repository()).also { signedInModel = it }

    private fun signIn(vm: MainViewModel, passkeys: StepUpPasskeys) {
        compose.renderScreen { LoginScreen(vm, passkeys = passkeys) }
        compose.onNodeWithText("Email", substring = false).performTextInput("person@example.test")
        compose.onNodeWithText("Password", substring = false).performTextInput("correct horse")
        compose.onNodeWithText("Sign in", substring = false).performClick()
    }

    private fun http(status: Int, body: String) =
        HttpException(Response.error<Any>(status, body.toResponseBody("application/json".toMediaType())))

    @Test fun theLoginUnionDecodesEachBranch() {
        val passkey = Gson().fromJson("""{"passkey_required":true,"challenge":"c"}""", LoginResult::class.java)
        assertTrue(passkey.passkey_required); assertEquals("c", passkey.challenge); assertFalse(passkey.totp_required)
        val totp = Gson().fromJson("""{"totp_required":true,"challenge":"c"}""", LoginResult::class.java)
        assertTrue(totp.totp_required); assertFalse(totp.passkey_required)
        val session = Gson().fromJson("""{"access_token":"a","refresh_token":"r"}""", LoginResult::class.java)
        assertFalse(session.passkey_required); assertNull(session.challenge)
    }

    @Test fun aCorrectPasswordOnAPasskeyAccountSignsInThroughTheFactor() {
        val vm = model()
        var options: String? = null
        signIn(vm, StepUpPasskeys { options = it; assertion })
        compose.waitForSessionCondition { vm.auth is AuthState.LoggedIn }
        assertTrue(api.requests.contains("POST auth/passkey-factor/begin"))
        val body = JsonParser.parseString(api.requestBodies.first { it.second == "auth/passkey-factor/complete" }.third).asJsonObject
        assertEquals("factor-challenge", body["challenge"].asString)
        assertEquals("handle-1", body["handle"].asString)
        assertEquals("credential", body["credential"].asJsonObject["id"].asString)
        assertEquals("c", JsonParser.parseString(options).asJsonObject["challenge"].asString)
        assertNull(vm.passkeyChallenge)
    }

    @Test fun aCancelledCeremonyStaysOnTheStepAndCanRetry() {
        val vm = model()
        var answer: String? = null
        signIn(vm, StepUpPasskeys { answer })
        compose.awaitText(PASSKEY_FACTOR_CANCELLED)
        assertEquals(LOGGED_OUT, vm.auth)
        assertTrue(api.requests.none { it == "POST auth/passkey-factor/complete" })
        answer = assertion
        compose.onNodeWithText("Use a passkey").performClick()
        compose.waitForSessionCondition { vm.auth is AuthState.LoggedIn }
    }

    @Test fun anAdapterThatRefusesShowsTheUnavailableCopyAndCreatesNoSession() {
        val vm = model()
        signIn(vm, StepUpPasskeys { throw StepUpPasskeysUnavailable() })
        compose.awaitText(PASSKEY_FACTOR_UNAVAILABLE)
        assertEquals(LOGGED_OUT, vm.auth)
        compose.onNodeWithContentDescription("Back").performClick()
        ShadowLooper.idleMainLooper()
        compose.onNodeWithText("Sign in", substring = false).assertIsDisplayed()
        assertNull(vm.passkeyChallenge)
    }

    @Test fun aPhoneWithoutPasskeysStartsNoCheckAtSignIn() {
        val vm = model()
        signIn(vm, StepUpPasskeys(supported = false) { assertion })
        compose.awaitText(PASSKEY_FACTOR_UNAVAILABLE)
        assertEquals(LOGGED_OUT, vm.auth)
        assertTrue(api.requests.none { it.contains("auth/passkey-factor") })
    }

    @Test fun anOwnerAttemptChallengeTakesTheSamePath() {
        val vm = model()
        api.on("auth/signin-link/exchange", """{"attempt_grant":"grant","expires_in":300}""")
        compose.renderScreen { LoginScreen(vm, passkeys = StepUpPasskeys { assertion }) }
        compose.onNodeWithText("Email", substring = false).performTextInput("person@example.test")
        compose.onNodeWithText("Password", substring = false).performTextInput("correct horse")
        compose.runOnIdle {
            vm.signinCode.bind("person@example.test", "primary")
            val ticket = requireNotNull(vm.signinCode.begin())
            vm.signinCode.accept(ticket, com.dossiermd.data.AttemptGrantOut("grant", 300))
            vm.login("person@example.test", "correct horse")
        }
        compose.waitForSessionCondition { vm.auth is AuthState.LoggedIn }
        // The sign-in is OPAQUE (never the legacy auth/login), and its start/finish bodies carry no
        // owner admission (the server's OpaqueLoginStartIn/FinishIn forbid extra fields): the
        // passkey step is the same one a sign-in without a code takes.
        assertTrue(api.requests.none { it == "POST auth/login" })
        assertEquals(1, api.requests.count { it == "POST auth/opaque/login/start" })
        assertEquals(1, api.requests.count { it == "POST auth/passkey-factor/complete" })
    }

    @Test fun aDeadChallengeRestartsAndOthersStayOnTheStep() {
        val restart = "This sign-in attempt is no longer valid. Sign in again."
        assertEquals(TwofaSignInFailure(restart, restart = true), passkeyFactorFailure(http(400, """{"detail":"challenge expired, sign in again"}""")))
        assertEquals(TwofaSignInFailure(restart, restart = true), passkeyFactorFailure(http(400, """{"detail":"invalid challenge"}""")))
        assertEquals(TwofaSignInFailure("Could not verify that passkey. Try again."), passkeyFactorFailure(http(400, """{"detail":"Could not verify that passkey. Try again."}""")))
        assertEquals(TwofaSignInFailure(PASSKEY_FACTOR_UNAVAILABLE), passkeyFactorFailure(StepUpPasskeysUnavailable()))
    }

    @Test fun activityLabelsMatchTheFixtureByteForByte() {
        val fixture = javaClass.getResourceAsStream("/security_activity_v1.json")!!.bufferedReader().use { JsonParser.parseReader(it).asJsonObject }
        assertEquals(fixture["fallback"].asString, SECURITY_ACTIVITY_FALLBACK)
        assertEquals(fixture["labels"].asJsonObject.entrySet().associate { it.key to it.value.asString }, SECURITY_ACTIVITY_LABELS)
        for ((action, label) in SECURITY_ACTIVITY_LABELS) assertEquals(label, securityActivityLabel(action))
        assertEquals(fixture["fallback"].asString, securityActivityLabel("something_new"))
    }

    @Test fun anActivityPageShorterThanTheLimitEndsTheHistory() {
        val row = { id: Int -> SecurityActivityOut(id.toString(), "2026-11-06T10:00:00Z", "login", "198.51.100.7", "Firefox on Linux") }
        assertEquals("49", securityActivityCursor(List(SECURITY_ACTIVITY_PAGE) { row(it) }))
        assertNull(securityActivityCursor(List(SECURITY_ACTIVITY_PAGE - 1) { row(it) }))
        assertNull(securityActivityCursor(emptyList()))
        val lines = securityActivityLines(row(1))
        assertEquals(3, lines.size)
        assertEquals("Firefox on Linux", lines[1])
        assertEquals("IP 198.51.100.7", lines[2])
        assertEquals(1, securityActivityLines(row(1).copy(ip = null, client = null)).size)
    }

    @Test fun cancelProvesItWithThePasswordThenRefreshesMe() {
        // The cancel carries the password; a body-less DELETE is refused.
        val bodies = java.util.concurrent.ConcurrentLinkedQueue<String>()
        api.onMethodResponse("auth/reset-hold", "DELETE") { request ->
            bodies += request.body.readUtf8()
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody("""{"keys_released":false}""")
        }
        // A legacy (pre-OPAQUE) session: only that one may send its password. Every in-app sign-in
        // is now OPAQUE, which marks the account password-never-sent and refuses this proof.
        val vm = legacySession()
        compose.renderScreen { if (vm.auth is AuthState.LoggedIn) ResetHoldBanner(vm, "2026-11-09T10:00:00Z") }
        val before = api.requests.count { it == "GET me" }
        compose.onNodeWithText("Cancel reset").performClick()
        compose.awaitText(RESET_HOLD_PROOF_REQUIRED)
        assertFalse("nothing is sent before the proof", api.requests.contains("DELETE auth/reset-hold"))
        compose.onNodeWithText("Current password").performTextInput("correct horse")
        compose.onNodeWithText("Confirm").performClick()
        compose.waitForSessionCondition { api.requests.contains("DELETE auth/reset-hold") && api.requests.count { it == "GET me" } > before }
        assertEquals(JsonParser.parseString("""{"current_password":"correct horse"}"""), JsonParser.parseString(bodies.single()))
    }

    @Test fun aCancelAfterTheReleaseKeepsTheNextStepOnTheSecurityScreen() {
        // The hold is gone from /me by then; the released keys are not.
        api.onMethodResponse("auth/reset-hold", "DELETE") {
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody("""{"keys_released":true}""")
        }
        val vm = legacySession()
        val session = (vm.auth as AuthState.LoggedIn).session
        var me by androidx.compose.runtime.mutableStateOf(session.me.copy(reset_hold_kind = "recovery_ready"))
        compose.renderScreen { SecurityScreen(vm, session.copy(me = me)) }
        compose.onNodeWithText("Cancel recovery").performClick()
        compose.awaitText(RESET_HOLD_PROOF_REQUIRED)
        compose.onNodeWithText("Current password").performTextInput("correct horse")
        compose.onNodeWithText("Confirm").performClick()
        compose.waitForSessionCondition { api.requests.contains("DELETE auth/reset-hold") }
        val releasedAt = "2026-11-09T10:00:00Z"
        compose.runOnIdle { me = session.me.copy(keys_released = listOf(KeysReleasedOut(session.activeFamilyId, releasedAt, can_change = true))) }
        compose.awaitText(keysReleasedNotice(fmtDate(releasedAt), session.me.units.first { it.id == session.activeFamilyId }.name, active = true, canChange = true, changeOff = !session.operatorFlag(FamilyKeyChange.FLAG)))
        compose.onNodeWithText("Cancel recovery").assertDoesNotExist()
    }

    @Test fun cancelCarriesTheOwnerAdmissionFromAnAcceptedSigninCode() {
        // The reset-hold cancel takes the same owner admission as every re-auth prompt.
        val bodies = java.util.concurrent.ConcurrentLinkedQueue<String>()
        api.onMethodResponse("auth/reset-hold", "DELETE") { request ->
            bodies += request.body.readUtf8()
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody("""{"keys_released":false}""")
        }
        api.on("auth/signin-link/exchange", """{"attempt_grant":"owner-grant","expires_in":300}""")
        // A legacy (pre-OPAQUE) session: only that one may send its password. Every in-app sign-in
        // is now OPAQUE, which marks the account password-never-sent and refuses this proof.
        val vm = legacySession()
        compose.renderScreen { if (vm.auth is AuthState.LoggedIn) ResetHoldBanner(vm, "2026-11-09T10:00:00Z") }
        compose.onNodeWithText("Cancel reset").performClick()
        compose.awaitText(RESET_HOLD_PROOF_REQUIRED)
        compose.onNodeWithText("Enter sign-in code").performScrollTo().performClick()
        compose.onNodeWithText("Sign-in code", substring = false).performTextInput("00000000000000000000000001")
        compose.onNodeWithText("Continue", substring = false).performScrollTo().performClick()
        compose.awaitText("Sign-in code accepted")
        compose.onNodeWithText("Current password").performTextInput("correct horse")
        compose.onNodeWithText("Confirm").performClick()
        compose.waitForSessionCondition { bodies.isNotEmpty() }
        val sent = JsonParser.parseString(bodies.single()).asJsonObject
        assertEquals("correct horse", sent["current_password"].asString)
        assertEquals("owner-grant", sent["attempt_grant"].asString)
        assertTrue("the ceremony nonce rides with the grant", sent["preauth_nonce"].asString.isNotBlank())
    }

    @Test fun cancelWithAnOlderPasskeySendsTheReauthCeremonyAndSaysWhenItIsTooNew() {
        val begins = java.util.concurrent.ConcurrentLinkedQueue<String>()
        val bodies = java.util.concurrent.ConcurrentLinkedQueue<String>()
        api.onMethodResponse("auth/step-up/passkey/begin", "POST") { request ->
            begins += request.body.readUtf8()
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json")
                .setBody("""{"handle":"reauth-handle","options":{"challenge":"c"}}""")
        }
        api.onMethodResponse("auth/reset-hold", "DELETE") { request ->
            bodies += request.body.readUtf8()
            okhttp3.mockwebserver.MockResponse().setResponseCode(400).setHeader("Content-Type", "application/json")
                .setBody("""{"detail":{"code":"passkey_too_new","message":"Server copy is not trusted"}}""")
        }
        api.onOpaqueSignIn("correct horse", """{"access_token":"a","refresh_token":"r"}""")
        val vm = model()
        val passkeys = StepUpPasskeys { assertion }
        compose.renderScreen { if (vm.auth is AuthState.LoggedIn) ResetHoldBanner(vm, "2026-11-09T10:00:00Z", passkeys) }
        compose.runOnIdle { vm.login("person@example.test", "correct horse") }
        compose.waitForSessionCondition { vm.auth is AuthState.LoggedIn }
        compose.onNodeWithText("Cancel reset").performClick()
        compose.awaitText(RESET_HOLD_PROOF_REQUIRED)
        compose.onNodeWithText("Use a passkey").performClick()
        compose.awaitText(RESET_HOLD_PASSKEY_TOO_NEW)
        assertEquals("reauth", JsonParser.parseString(begins.single()).asJsonObject["purpose"].asString)
        val sent = JsonParser.parseString(bodies.single()).asJsonObject
        assertEquals("reauth-handle", sent["passkey_handle"].asString)
        assertEquals(JsonParser.parseString(assertion), sent["passkey_assertion"])
        assertNull("never the password with a passkey", sent["current_password"])
    }

    @Test fun bellKindsRouteAndSpeakFixedCopy() {
        val share = NotificationOut("n", kind = "share_used", member_name = "Alex")
        assertEquals("sharing", notificationDestinationFor(share))
        assertEquals(SHARE_USED_TITLE to SHARE_USED_NOTICE, com.dossiermd.notify.notificationDeliveryText(share))
        // A widening of automatic family sharing opens the Sharing screen, fixed copy.
        val policy = NotificationOut("n", kind = "sharing_policy", member_name = "Alex")
        assertEquals("sharing", notificationDestinationFor(policy))
        assertEquals(SHARING_POLICY_TITLE to SHARING_POLICY_NOTICE, com.dossiermd.notify.notificationDeliveryText(policy))
        assertEquals("Automatic family sharing changed", SHARING_POLICY_TITLE)
        assertEquals("Someone in your family let automatic sharing reach further. Check it in Settings.", SHARING_POLICY_NOTICE)
        // A full export tells every owner. Fixed copy, never the member name,
        // kept as it is under an armed app lock.
        val export = NotificationOut("n", kind = "security_export", member_name = "Alex")
        assertEquals("security", notificationDestinationFor(export))
        assertEquals(EXPORT_ORDERED_TITLE to EXPORT_ORDERED_NOTICE, com.dossiermd.notify.notificationDeliveryText(export))
        assertEquals(EXPORT_ORDERED_TITLE, notificationTitle(export))
        assertEquals("Security", notificationTag("security_export").first)
        // The row hangs on a person only because it must; for a co-owner that can be someone else.
        assertFalse(notificationSubtitle(export).contains("Alex"))
        assertTrue(notificationSubtitle(export).startsWith(EXPORT_ORDERED_NOTICE))
        assertFalse(notificationSubtitle(policy).contains("Alex"))
        assertEquals(
            EXPORT_ORDERED_TITLE to EXPORT_ORDERED_NOTICE,
            com.dossiermd.notify.reminderDeliveryText(true, "security_export", EXPORT_ORDERED_TITLE, EXPORT_ORDERED_NOTICE),
        )
        assertEquals("A copy of your family's data was requested", EXPORT_ORDERED_TITLE)
        assertEquals("If you didn't expect this, change your password and review your devices in Settings → Security.", EXPORT_ORDERED_NOTICE)
        val hold = NotificationOut("n", kind = "security_reset_hold", member_name = "Alex")
        assertEquals("security", notificationDestinationFor(hold))
        assertEquals(RESET_HOLD_TITLE to RESET_HOLD_NOTICE, com.dossiermd.notify.notificationDeliveryText(hold))
        // The same row stands for a 72-hour recovery, and the system notification must say so.
        for (kind in listOf("recovery", "recovery_ready")) {
            assertEquals(
                "An account recovery is waiting" to RESET_HOLD_NOTICE,
                com.dossiermd.notify.notificationDeliveryText(hold.copy(reset_hold_kind = kind)),
            )
        }
        assertTrue(isAllowedPendingRoute("security"))
        // A kind this build has never heard of still renders, and keeps the existing reminder fallback.
        assertEquals("calendar", notificationDestinationFor(NotificationOut("n", kind = "from_the_future")))
        assertEquals("Reminder", com.dossiermd.notify.notificationDeliveryText(NotificationOut("n", kind = "from_the_future")).first)
    }

    @Test fun theMfaCardShowsHidesAndSkips() {
        val me = testSession().me
        assertFalse("an older server says nothing", showsMfaPrompt(me))
        assertTrue(showsMfaPrompt(me.copy(mfa_enrolled = false)))
        assertFalse(showsMfaPrompt(me.copy(mfa_enrolled = true)))
        assertFalse(showsMfaPrompt(me.copy(mfa_enrolled = false, is_demo = true)))
        assertFalse(showsMfaPrompt(me.copy(mfa_enrolled = false, onboarding = mapOf(MFA_PROMPT_ONBOARDING_KEY to "skipped"))))
        assertEquals("mfa_prompt", MFA_PROMPT_ONBOARDING_KEY)
    }

    @Test fun notNowHidesTheCardAndAsksToSkip() {
        var setUp = 0
        var skipped = 0
        val me: Me = testSession().me.copy(mfa_enrolled = false)
        compose.renderScreen { MfaPromptCard(me, onSetUp = { setUp++ }, onNotNow = { skipped++ }) }
        compose.onNodeWithText(MFA_PROMPT_TITLE).assertIsDisplayed()
        compose.onNodeWithText(MFA_PROMPT_BODY).assertIsDisplayed()
        compose.onNodeWithText("Set up").performClick()
        assertEquals(1, setUp)
        compose.onNodeWithText("Not now").performClick()
        ShadowLooper.idleMainLooper()
        assertEquals(1, skipped)
        compose.onNodeWithText(MFA_PROMPT_TITLE).assertDoesNotExist()
    }

    @Test fun aHeldKeyCreateStaysOnItsFormRatherThanTheRejectedScreen() {
        val hold = http(403, """{"detail":{"code":"security_hold","message":"For your safety, this change is available 7 minutes after signing in on a new device.","retry_after_seconds":420}}""")
        assertFalse(com.dossiermd.data.offline.OfflinePolicy.isSessionRejected(hold))
        assertEquals("For your safety, this change is available 7 minutes after signing in on a new device.", friendlyWriteError(hold, "fallback"))
        assertEquals("For your safety, this change is available 7 minutes after signing in on a new device.", twofaDisableError(hold))
        assertEquals("For your safety, this change is available 7 minutes after signing in on a new device.", reissueFailureMessage(hold))
    }

    private companion object { val LOGGED_OUT: AuthState = AuthState.LoggedOut }
}

