package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MemberDto
import com.google.gson.Gson
import org.junit.*
import org.junit.Assert.assertEquals
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class PersonErasureTest {
    @Test fun olderServerMemberDeletionWith204HasNoReceipt() = kotlinx.coroutines.runBlocking {
        val api = FakeApi()
        try {
            api.onMethod("families/$FAMILY_ID/members/mem-2", "DELETE", "", statusCode = 204)
            val response = api.service().deleteMember(FAMILY_ID, "mem-2", com.dossiermd.data.MemberDeleteRequest(password = "pw"))
            assertEquals(204, response.code())
            org.junit.Assert.assertTrue(response.isSuccessful)
            assertEquals(null, response.body())
        } finally { api.stop() }
    }
    @get:Rule val compose = createComposeRule()
    @Test fun anAdminCannotDeleteAnotherLoginsNonRootPerson() {
        val base = "families/$FAMILY_ID"
        val member = MemberDto("mem-2", "Maya", user_id = "other-login", is_self = false)
        val api = FakeApi().on("$base/members", Gson().toJson(listOf(member)))
            .on("$base/members/mem-2", Gson().toJson(member))
        try {
            val vm = testViewModel(api.repository())
            compose.renderScreen { PersonScreen(vm, testSession(role = "admin"), "mem-2", {}, showHouseholdRail = false) }
            compose.awaitText("Manage")
            compose.onNodeWithText("Manage", substring = false).performClick()
            compose.onNodeWithText("Remove person", substring = false).assertDoesNotExist()
            org.junit.Assert.assertFalse(api.requests.any { it.startsWith("DELETE ") })
        } finally { api.stop() }
    }

    @Test fun acceptedPersonDeletionShowsStatusUntilDismissedEvenAfterThePersonIsGone() {
        val api = FakeApi()
        try {
            val base = "families/$FAMILY_ID"
            val member = MemberDto("mem-2", "Maya")
            api.on("$base/members", Gson().toJson(listOf(member)))
            api.on("$base/members/mem-2", Gson().toJson(member))
            val bodies = java.util.concurrent.ConcurrentLinkedQueue<String>()
            api.onMethodResponse("$base/members/mem-2", "DELETE") { request ->
                bodies += request.body.readUtf8()
                okhttp3.mockwebserver.MockResponse().setResponseCode(202).setHeader("Content-Type", "application/json")
                    .setBody("""{"request_id":"person-1"}""")
            }
            api.on("erasure-requests/person-1", """{"id":"person-1","scope":"person","status":"accepted","accepted_at":"2026-10-04T00:00:00Z","completed_at":null}""")
            var back = 0
            val vm = testViewModel(api.repository())
            compose.renderScreen { PersonScreen(vm, testSession(), "mem-2", { back++ }, showHouseholdRail = false) }
            compose.awaitText("Manage")
            compose.onNodeWithText("Manage", substring = false).performClick()
            compose.onNodeWithText("Remove person", substring = false).performClick()
            compose.awaitText("Remove Maya?")
            api.on("$base/members/mem-2", "{}", statusCode = 404)
            api.on("$base/members", "[]")
            // The confirm needs the password, and sends it in the DELETE's body.
            compose.onNodeWithText(PERSON_DELETE_REAUTH).assertExists()
            compose.onNodeWithText("Your password").performTextInput("correct horse")
            compose.onNodeWithText("Remove person", substring = false).performClick()
            compose.awaitText("Deleting…")
            assertEquals("correct horse", com.google.gson.JsonParser.parseString(bodies.single()).asJsonObject["password"].asString)
            assertEquals(0, back)
            compose.onNodeWithText("Deleted", substring = false).assertDoesNotExist()
            compose.onNodeWithText("Close", substring = false).performClick()
            assertEquals(1, back)
        } finally { api.stop() }
    }
}
