package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.google.gson.Gson
import com.google.gson.JsonObject
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class ClaimGrantDialogTest {
    @get:Rule val compose = createComposeRule()
    @Test fun realPersonActionMintsForAnotherLoginAndCancelsAfterReopening() {
        val path = "families/$FAMILY_ID/members/target"
        val api = FakeApi().on(path, """{"id":"target","display_name":"Alex"}""")
            .on("families/$FAMILY_ID/members", "[]")
            .on("families/$FAMILY_ID/memberships", """[{"user_id":"other","email":"alex@example.test","display_name":"Alex login","role":"member","email_status":"verified"}]""")
            .on("auth/2fa/status", """{"enabled":true}""")
            .onMethod("$path/claim-grants", "POST", """{"id":"g1","token":"one-use-code","expires_at":"2026-10-19T00:00:00Z"}""", statusCode = 201)
            .onMethod("$path/claim-grants", "DELETE", "", statusCode = 204)
        try {
            val vm = testViewModel(api.repository())
            compose.renderScreen { PersonScreen(vm, testSession(), "target", {}, showHouseholdRail = false) }
            compose.awaitText("Manage")
            compose.onNodeWithText("Manage", substring = false).performClick()
            compose.onNodeWithText("Allow a login to claim this person").performClick()
            compose.awaitText("Alex login (alex@example.test)")
            compose.onNodeWithText("Alex login (alex@example.test)").performClick()
            compose.onNodeWithText("Your password").performTextInput("secret")
            compose.onNodeWithText("Create claim code").assertIsNotEnabled()
            compose.onNodeWithText("Authentication code").performTextInput("123456")
            compose.onNodeWithText("Create claim code").performClick()
            compose.awaitText("one-use-code")
            val body = Gson().fromJson(api.requestBodies.first { it.first == "POST" && it.second == "$path/claim-grants" }.third, JsonObject::class.java)
            Assert.assertEquals("other", body["claimant_user_id"].asString)
            Assert.assertEquals("secret", body["current_password"].asString)
            Assert.assertEquals("123456", body["totp_code"].asString)
            compose.onNodeWithText("Close", substring = false).performClick()
            compose.onNodeWithText("Manage", substring = false).performClick()
            compose.onNodeWithText("Allow a login to claim this person").performClick()
            compose.onNodeWithText("one-use-code").assertDoesNotExist()
            compose.onNodeWithText("Cancel claim permissions").performClick()
            compose.onNodeWithText("Cancel permissions", substring = false).performClick()
            compose.awaitText("Unused claim codes have been cancelled.")
        } finally { api.stop() }
    }
    /** With no sharing receipt the server asks for one before it looks at the password, so the code is
     *  spent on the send that counts. TWIN: web ClaimGrantDialog.code.test.tsx. */
    @Test fun aMailedCodeWaitsForTheSendAfterTheSharingPrompt() {
        val path = "families/$FAMILY_ID/members/target/claim-grants"
        val sent = java.util.concurrent.ConcurrentLinkedQueue<JsonObject>()
        val api = FakeApi()
            .on("families/$FAMILY_ID/memberships", """[{"user_id":"other","email":"alex@example.test","display_name":"Alex login","role":"member","email_status":"verified"}]""")
            .on("auth/2fa/status", """{"enabled":false}""")
            .on("auth/signin-link/exchange", """{"attempt_grant":"owner-grant","expires_in":300}""")
            .onMethod("auth/step-up", "POST", """{"step_up_token":"receipt","expires_at":"2099-01-01T00:00:00Z"}""")
        api.onMethodResponse(path, "POST") { request ->
            sent += Gson().fromJson(request.body.readUtf8(), JsonObject::class.java)
            val answer = okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json")
            if (request.getHeader("X-Step-Up-Token") == null) answer.setResponseCode(428).setBody("""{"detail":{"code":"recent_auth_required","purpose":"sharing"}}""")
            else answer.setResponseCode(201).setBody("""{"id":"g1","token":"one-use-code","expires_at":"2099-10-19T00:00:00Z"}""")
        }
        val repo = api.repository()
        try {
            compose.renderScreen { ClaimGrantDialog(repo, testSession(), FAMILY_ID, "target", {}) }
            compose.awaitText("Alex login (alex@example.test)")
            compose.onNodeWithText("Alex login (alex@example.test)").performClick()
            compose.onNodeWithText("Enter sign-in code").performScrollTo().performClick()
            compose.onNodeWithText("Sign-in code", substring = false).performScrollTo().performTextInput("00000-00000-00000-00000-000001")
            compose.onNodeWithText("Continue", substring = false).performScrollTo().performClick()
            compose.awaitText("Sign-in code accepted")
            compose.onNodeWithText("Your password").performScrollTo().performTextInput("secret")
            compose.waitUntil(10_000) { runCatching { compose.onNodeWithText("Create claim code").assertIsEnabled() }.isSuccess }
            // The proof dialog focuses an animated text field; drive its frames explicitly.
            compose.mainClock.autoAdvance = false
            compose.onNodeWithText("Create claim code").performScrollTo().performClick()
            compose.awaitUiWithFrames { runCatching { compose.onNodeWithContentDescription("Current password").assertIsEnabled().assertIsFocused() }.isSuccess }
            val asked = sent.single()
            Assert.assertEquals("", asked["current_password"].asString)
            Assert.assertFalse(asked.has("attempt_grant"))
            compose.onNodeWithContentDescription("Current password").performTextInput("secret")
            compose.awaitUiWithFrames { runCatching { compose.onNodeWithContentDescription("Confirm").assertIsEnabled() }.isSuccess }
            compose.onNodeWithContentDescription("Confirm").scrollIntoViewWithFrames(compose).performScrollTo().performClick()
            compose.awaitUiWithFrames { sent.size == 2 }
            compose.mainClock.autoAdvance = true
            Assert.assertEquals("secret", sent.last()["current_password"].asString)
            Assert.assertEquals("owner-grant", sent.last()["attempt_grant"].asString)
        } finally { api.stop() }
    }

    @Test fun failedRosterCannotAuthorizeAClaim() {
        val api = FakeApi().on("families/$FAMILY_ID/memberships", "{}", statusCode = 503)
            .on("auth/2fa/status", """{"enabled":false}""")
        val repo = api.repository()
        try {
            compose.renderScreen { ClaimGrantDialog(repo, testSession(), FAMILY_ID, "target", {}) }
            compose.awaitText("Couldn't load logins. Try again.")
            compose.onNodeWithText("Create claim code").assertIsNotEnabled()
            Assert.assertFalse(api.requests.any { it.startsWith("POST ") })
        } finally { api.stop() }
    }

    @Test fun failedFactorStatusCannotBeTreatedAsFactorOff() {
        val api = FakeApi().on("families/$FAMILY_ID/memberships", """[{"user_id":"other","email":"alex@example.test","display_name":"Alex login","role":"member","email_status":"verified"}]""")
            .on("auth/2fa/status", "{}", statusCode = 503)
        val repo = api.repository()
        try {
            compose.renderScreen { ClaimGrantDialog(repo, testSession(), FAMILY_ID, "target", {}) }
            compose.awaitText("Alex login (alex@example.test)")
            compose.onNodeWithText("Alex login (alex@example.test)").performClick()
            compose.onNodeWithText("Your password").performTextInput("secret")
            compose.awaitText("Couldn't check two-factor authentication. Try again.")
            compose.onNodeWithText("Create claim code").assertIsNotEnabled()
            Assert.assertFalse(api.requests.any { it.startsWith("POST ") })
        } finally { api.stop() }
    }

    private fun noPermissionActionFor(role: String) {
        val path = "families/$FAMILY_ID/members/target"
        val api = FakeApi().on(path, """{"id":"target","display_name":"Alex"}""")
            .on("families/$FAMILY_ID/members", "[]")
        try {
            val vm = testViewModel(api.repository())
            compose.renderScreen { PersonScreen(vm, testSession(role = role), "target", {}, showHouseholdRail = false) }
            compose.awaitText("Alex")
            if (role == "member") compose.onNodeWithText("Manage", substring = false).performClick()
            compose.onNodeWithText("Allow a login to claim this person").assertDoesNotExist()
            Assert.assertFalse(api.requests.any { it.contains("claim-grants") })
        } finally { api.stop() }
    }
    @Test fun aMemberHasNoMintAction() = noPermissionActionFor("member")
    @Test fun aViewerHasNoMintAction() = noPermissionActionFor("viewer")

    @Test fun eligibilityRequiresRealVerificationAndAnIndependentConfirmedWriter() {
        val base = com.dossiermd.data.MembershipOut("other", "a@example.test", "Alex", "member", email_status = "verified")
        Assert.assertTrue(claimGrantEligible(base, "issuer", "target"))
        Assert.assertFalse(claimGrantEligible(base, "other", "target"))
        Assert.assertFalse(claimGrantEligible(base.copy(email_status = "unchecked"), "issuer", "target"))
        Assert.assertFalse(claimGrantEligible(base.copy(role = "viewer"), "issuer", "target"))
        Assert.assertFalse(claimGrantEligible(base.copy(pending_role = "member"), "issuer", "target"))
    }
}
