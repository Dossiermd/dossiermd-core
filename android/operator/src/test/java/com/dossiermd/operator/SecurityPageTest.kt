package com.dossiermd.operator

import android.app.Application
import android.content.Context
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onLast
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTextReplacement
import androidx.test.espresso.Espresso
import androidx.test.core.app.ApplicationProvider
import com.dossiermd.ui.performClick
import com.dossiermd.ui.performScrollTo
import com.dossiermd.ui.theme.DossierMDTheme
import kotlinx.coroutines.CompletableDeferred
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowLooper

private const val AT = "2026-12-23T10:00:00Z"
private const val USER = "11111111-1111-4111-8111-111111111111"
private const val BLOCKS = """{"items":[{"id":"b","level":"network","label":"net-12","enforced":true,"created_at":"$AT",
    "expires_at":"$AT"}],"history":[]}"""

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class, qualifiers = "w411dp-h891dp")
class SecurityPageTest {
    @get:Rule val compose = createComposeRule()
    private val context = ApplicationProvider.getApplicationContext<Context>()
    private val console = FakeConsole()
    private val keys = FakeKeys()
    private val store = PairedConsoleStore(context.getSharedPreferences("paired_console", Context.MODE_PRIVATE))
    private var finger = FingerprintPrompt { signature, _, _ -> signature }

    @After fun close() {
        console.close()
        assertEquals(emptyList<String>(), console.broken.toList())
    }

    private val summary = """"id":"a","rule_id":"r","title":"Many failed sign-ins","severity":"critical","category":"ato",
        "state":"open","mode":"live","entity_type":"account","entity_key":"$USER","entity_label":"account 11111111",
        "occurrences":3,"attack_id":"T1110","first_seen_at":"$AT","last_seen_at":"$AT","notify_state":"sent""""
    private val detail = """{$summary,"description":"Too many failures.","runbook":"Check the account.",
        "attack_url":"https://attack.mitre.org/","evidence":{"observed":12,"threshold":10,"window_seconds":600}}"""

    private fun openConsole(vararg answers: Pair<String, String>) {
        console.answers += mapOf(
            "GET admin/secops/health" to health(critical = 1),
            "GET admin/secops/alerts" to """{"items":[{$summary}]}""",
            "GET admin/secops/alerts/a" to detail,
            "GET admin/secops/assignees" to """[{"id":"1","display_name":"Ops"}]""",
            "GET admin/secops/entities/account/$USER" to """{"entity_type":"account","entity_key":"$USER",
                "label":"account 11111111","account":{"user_id":"$USER","is_active":true,"totp_enabled":false}}""",
            *answers,
        )
        val paired = PairedConsole(console.origin, "ops@example.com", "id")
        store.write(paired)
        keys.create(paired.keyAlias)
        val model = OperatorModel(store, keys)
        compose.setContent { DossierMDTheme { OperatorApp(model) { signature, title, subtitle -> finger.release(signature, title, subtitle) } } }
        compose.onNodeWithText("Unlock with fingerprint").performClick()
        awaitText("7 / 9")
    }

    private fun health(critical: Int) = """{"enabled":true,"generated_at":"$AT","tick_at":"$AT","tick_stale":false,
        "open_critical":$critical,"open_high":0}"""

    private fun awaitText(text: String) = compose.waitUntil(10_000) {
        ShadowLooper.idleMainLooper()
        compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()
    }

    private fun await(condition: () -> Boolean) = compose.waitUntil(10_000) {
        ShadowLooper.idleMainLooper()
        condition()
    }

    private fun goTo(page: String) {
        compose.onNodeWithContentDescription("Menu").performClick()
        compose.onAllNodesWithText(page).onLast().performClick()
    }

    private fun openAlert() {
        goTo("Security")
        // The open and the acknowledged list ask the same fake, so the alert shows twice.
        awaitText("Many failed sign-ins")
        compose.onAllNodesWithText("Many failed sign-ins").onLast().performScrollTo().performClick()
        awaitText("Check the account.")
    }

    private fun tap(text: String) = compose.onNodeWithText(text).performScrollTo().performClick()

    @Test fun anOpenCriticalAlertIsSaidOnEveryPage() {
        openConsole()
        awaitText("1 critical alert open.")
        console.answers["GET admin/secops/health"] = health(critical = 0)
        goTo("Audit log")
        await { compose.onAllNodesWithText("1 critical alert open.").fetchSemanticsNodes().isEmpty() }
    }

    @Test fun aSupportOperatorHasNoSecurityPage() {
        console.role = "support"
        openConsole()
        compose.onNodeWithContentDescription("Menu").performClick()
        compose.onNodeWithText("Audit log").assertIsDisplayed()
        compose.onNodeWithText("Security").assertDoesNotExist()
    }

    @Test fun closingACriticalAlertNeedsADispositionAndTheFingerprint() {
        openConsole("POST admin/secops/alerts/a/transition" to detail.replace("\"open\"", "\"resolved\""))
        openAlert()
        tap("Close alert")
        compose.onAllNodesWithText("Close alert").onLast().assertIsNotEnabled()
        tap("Disposition: Choose a disposition")
        compose.onNodeWithText("False positive").performClick()
        tap("Reviewed sign-ins")
        compose.onAllNodesWithText("Close alert").onLast().performClick()
        await { console.sent.containsKey("admin/secops/alerts/a/transition") }
        assertEquals("""{"purpose":"security_response","target":"a"}""", console.confirmed.toString())
        assertEquals(
            """{"action":"resolve","disposition":"false_positive","checks_performed":["reviewed_signins"],"actions_taken":[]}""",
            console.sent["admin/secops/alerts/a/transition"].toString(),
        )
    }

    @Test fun securingAnAccountSaysWhatItDid() {
        openConsole(
            "POST admin/secops/respond/secure-account" to """{"user_id":"$USER","sessions_revoked":true,"tokens_revoked":2,
                "passkeys_removed":1,"password_invalidated":true,"notice":"sent","planted":{"document_links":1,"report_links":0,
                "intake_links":0,"connection_codes":0,"claim_grants":0,"emergency_grants":0,"invitations":0,
                "schedules_paused":0,"failed":true}}""",
        )
        openAlert()
        awaitText("Secure this account")
        tap("Secure this account")
        compose.onNodeWithText("Secure account").performClick()
        awaitText("Account secured")
        compose.onNodeWithText("2 API tokens revoked.").assertIsDisplayed()
        compose.onNodeWithText("1 document share link ended.").assertIsDisplayed()
        compose.onNodeWithText(PLANTED_FAILED).performScrollTo().assertIsDisplayed()
        assertEquals(
            """{"target":"$USER","alert_id":"a","user_id":"$USER"}""",
            console.sent["admin/secops/respond/secure-account"].toString(),
        )
    }

    @Test fun refreshReadsAnAlertAgainButNotTheRecordedAccountView() {
        openConsole()
        openAlert()
        awaitText("Secure this account")
        compose.onNodeWithContentDescription("Refresh").performClick()
        await { console.count("admin/secops/alerts/a") == 2 }
        compose.waitForIdle()
        assertEquals(1, console.count("admin/secops/entities/account/$USER"))
        goTo("Security")
        awaitText("Look up account or network")
        assertEquals(1, console.count("admin/secops/entities/account/$USER"))
    }

    @Test fun backClosesTheMenuBeforeTheAlertBehindIt() {
        openConsole()
        openAlert()
        compose.onNodeWithContentDescription("Menu").performClick()
        compose.waitForIdle()
        Espresso.pressBack()
        compose.waitForIdle()
        compose.onNodeWithText("Check the account.").assertExists()
        Espresso.pressBack()
        awaitText("Look up account or network")
    }

    @Test fun aRefusedChangeShowsTheAlertAsItIsNow() {
        openConsole()
        openAlert()
        tap("Close alert")
        tap("Disposition: Choose a disposition")
        compose.onNodeWithText("False positive").performClick()
        // Another operator records a ticket while this form is open.
        console.answers["GET admin/secops/alerts/a"] = detail.replace("\"state\"", "\"external_ref\":\"SEC-12\",\"state\"")
        compose.onAllNodesWithText("Close alert").onLast().performClick()
        awaitText("Couldn't change the alert. (404)")
        await { compose.onAllNodes(hasText("SEC-12") and hasSetTextAction()).fetchSemanticsNodes().size == 1 }
        compose.onAllNodesWithText("Close alert").onLast().assertIsEnabled()
    }

    @Test fun aFailureIsSaidAfterTheOperatorMovesOn() {
        openConsole("GET admin/audit" to "[]", "GET admin/secops/blocks" to BLOCKS)
        goTo("Security")
        awaitText("Response")
        compose.onNodeWithText("Response").performScrollTo().performClick()
        awaitText("Lift")
        finger = FingerprintPrompt { signature, _, _ -> gate.await(); signature }
        tap("Lift")
        goTo("Audit log")
        gate.complete(Unit)
        awaitText("Couldn't lift the block. (404)")
    }

    private val gate = CompletableDeferred<Unit>()

    @Test fun aCancelledFingerprintSendsNothing() {
        openConsole()
        openAlert()
        awaitText("Secure this account")
        finger = FingerprintPrompt { _, _, _ -> null }
        tap("Secure this account")
        compose.onNodeWithText("Secure account").performClick()
        await { console.sent.containsKey("admin/auth/step-up/options") }
        await { runCatching { compose.onNodeWithText("Secure account").assertIsEnabled() }.isSuccess }
        assertNull(console.sent["admin/secops/respond/secure-account"])
    }

    @Test fun pruningTheAuditLogAsksForThePasswordUntilItIsRight() {
        console.stepUpPassword = true
        openConsole(
            "GET admin/audit" to "[]",
            "GET admin/audit-retention" to """{"routine_days":90,"days":365,"security_days":730,"exempt_security":true}""",
            "POST admin/audit-retention/prune" to """{"deleted":4}""",
        )
        goTo("Audit log")
        awaitText("Prune now")
        tap("Prune now")
        compose.onAllNodesWithText("Prune now").onLast().performClick()
        awaitText("Confirm it's you")
        compose.onNode(hasText("Password") and hasSetTextAction()).performTextInput("wrong")
        compose.onNodeWithText("Continue").performClick()
        awaitText("The password is not right.")
        compose.onNode(hasText("Password") and hasSetTextAction()).performTextInput(FakeConsole.PASSWORD)
        compose.onNodeWithText("Continue").performClick()
        awaitText("Pruned 4 audit rows")
        assertEquals(1, console.count("admin/audit-retention/prune"))
    }

    @Test fun aNewPasswordLocksTheAppAndSaysWhy() {
        openConsole("GET admin/auth/passkeys" to "[]", "POST admin/auth/password" to "")
        goTo("Your account")
        awaitText("Change password")
        compose.onNodeWithText("Current password").performTextInput(FakeConsole.PASSWORD)
        compose.onNodeWithText("New password").performTextInput("a much longer one")
        compose.onNodeWithText("New password again").performTextInput("a different one")
        tap("Change password")
        awaitText("The new passwords don't match.")
        assertNull(console.confirmed)
        compose.onNodeWithText("New password again").performTextReplacement("a much longer one")
        tap("Change password")
        awaitText("Unlock with fingerprint")
        compose.onNodeWithText(PASSWORD_CHANGED).assertIsDisplayed()
        assertEquals("own_password", console.confirmed!!["purpose"].asString)
    }
}
