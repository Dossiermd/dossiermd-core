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
class ClaimSelfDialogTest {
    @get:Rule val compose = createComposeRule()
    @Test fun aDirectClaimNeedsACodeAndSendsItInTheBody() {
        val path = "families/$FAMILY_ID/members/target"
        val api = FakeApi().on(path, """{"id":"target","display_name":"Alex"}""")
            .on("$path/claim-self", """{"id":"target","display_name":"Alex","user_id":"user"}""")
        try {
            compose.renderScreen { ClaimSelfDialog(api.repository(), FAMILY_ID, "target", {}, {}) }
            compose.awaitText("Claim code")
            compose.onNodeWithText("Link my login").assertIsNotEnabled()
            compose.onNodeWithText("Claim code").performTextInput("one-use-code")
            compose.onNodeWithText("Link my login").performClick()
            compose.waitUntil(5000) { api.requestBodies.any { it.second == "$path/claim-self" } }
            val body = Gson().fromJson(api.requestBodies.first { it.second == "$path/claim-self" }.third, JsonObject::class.java)
            Assert.assertEquals("one-use-code", body["grant_token"].asString)
        } finally { api.stop() }
    }
    @Test fun aFailedPersonReadCannotSubmit() {
        val api = FakeApi().on("families/$FAMILY_ID/members/target", "{}", statusCode = 503)
        try {
            compose.renderScreen { ClaimSelfDialog(api.repository(), FAMILY_ID, "target", {}, {}) }
            compose.awaitText("Couldn't check this person. Try again before linking your login.")
            compose.onNodeWithText("Link my login").assertIsNotEnabled()
            Assert.assertFalse(api.requests.any { it.contains("claim-self") })
        } finally { api.stop() }
    }
}
