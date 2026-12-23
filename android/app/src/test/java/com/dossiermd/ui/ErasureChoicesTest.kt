package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.google.gson.Gson
import com.google.gson.JsonObject
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class ErasureChoicesTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val previewPath = "auth/close-account/preview"
    private val closePath = "auth/close-account"
    private val shared = """{"erase":[],"shared":[{"family_id":"fam-1","name":"Shared household","is_last_owner":true,"candidates":[{"user_id":"next-owner","display_name":"Next owner"}]}]}"""
    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().on(previewPath, shared).on("auth/2fa/status", """{"enabled":false}""")
    }
    @After fun teardown() { api.stop(); OfflineState.markOnline() }
    private fun renderClose() {
        val repo = api.repository()
        compose.renderScreen { CloseAccountDialog(repo, {}, {}) }
        compose.awaitText("Shared household")
    }
    private fun select(label: String) = compose.onAllNodesWithContentDescription(label).onFirst().performScrollTo().performClick()
    private fun confirm() {
        compose.onNodeWithText("Leave shared copies in place").performScrollTo().performClick()
        compose.onNodeWithTag("confirm-type-to-confirm").performTextInput("CLOSE")
        compose.onNodeWithText("Your password").performTextInput("test-password")
        compose.onNodeWithText("Close account", substring = false).performClick()
    }
    private fun posts() = api.requestBodies.filter { it.first == "POST" && it.second == closePath }

    @Test fun removingSharedDataSendsTheChoiceOwnerAndCredentials() {
        api.on(closePath, """{"closed":true,"request_id":"close-1"}""", statusCode = 202)
        renderClose()
        select("Only my name stays")
        select("Next owner")
        compose.onNodeWithContentDescription("Everything stays with the family").performScrollTo()
        compose.captureDialog("close-account-family-choices")
        confirm()
        compose.waitUntil(5000) { posts().size == 1 }
        val body = Gson().fromJson(posts().single().third, JsonObject::class.java)
        val choice = body["shared_families"].asJsonArray.single().asJsonObject
        assertEquals("fam-1", choice["family_id"].asString)
        assertEquals("placeholder", choice["stays"].asString)
        assertEquals("next-owner", choice["new_owner_user_id"].asString)
        assertEquals("test-password", body["password"].asString)
    }

    @Test fun closingWarnsAndAcceptsThatAFamilyIsLeftWithNoOwner() {
        api.on(previewPath, """{"erase":[],"shared":[{"family_id":"fam-1","name":"Shared household","is_last_owner":false,"left_without_owner":true,"candidates":[]}]}""")
            .on(closePath, """{"closed":true,"request_id":"close-1"}""", statusCode = 202)
        renderClose()
        compose.onNodeWithText(noOwnerWarning("Shared household")).assertExists()
        confirm()
        compose.waitUntil(5000) { posts().size == 1 }
        val choice = Gson().fromJson(posts().single().third, JsonObject::class.java)["shared_families"].asJsonArray.single().asJsonObject
        assertTrue(choice["accept_no_owner"].asBoolean)
    }

    @Test fun membershipChangedReturnsToUpdatedEditableChoices() {
        api.on(closePath, """{"detail":"membership_changed"}""", statusCode = 409)
        renderClose(); select("Only my name stays"); select("Next owner")
        api.on(previewPath, """{"erase":[],"shared":[{"family_id":"fam-1","name":"Updated household","is_last_owner":false,"candidates":[]}]}""")
        confirm()
        compose.awaitText("Review the updated choices")
        compose.awaitText("Updated household")
        select("Nothing stays — remove me completely")
        api.on(closePath, """{"closed":true,"request_id":"close-2"}""", statusCode = 202)
        compose.onNodeWithText("Leave shared copies in place").performScrollTo().performClick()
        compose.onNodeWithTag("confirm-type-to-confirm").performTextInput("CLOSE")
        compose.onNodeWithText("Close account", substring = false).performClick()
        compose.waitUntil(5000) { posts().size == 2 }
        val choice = Gson().fromJson(posts().last().third, JsonObject::class.java)["shared_families"].asJsonArray.single().asJsonObject
        assertEquals("nothing", choice["stays"].asString)
        assertFalse(choice.has("new_owner_user_id"))
    }

    @Test fun ownerRequiredRefusalReturnsToEditableSuccessorChoices() {
        api.on(closePath, """{"detail":"new_owner_required"}""", statusCode = 422)
        renderClose(); select("Only my name stays"); select("Next owner"); confirm()
        compose.awaitText("Choose a new owner for each family")
        select("My name and hereditary conditions stay")
        select("Next owner")
        assertEquals(1, posts().size)
    }

    @Test fun unknownOutcomeRetriesTheExactPayloadAndLocksCredentials() {
        val initial = """{"erase":[],"shared":[{"family_id":"fam-1","name":"Shared household","is_last_owner":true,"candidates":[{"user_id":"next-owner","display_name":"Next owner"}]},{"family_id":"fam-2","name":"Second household","is_last_owner":false,"candidates":[]}]}"""
        api.on(previewPath, initial)
        api.on(closePath, "{}", statusCode = 503)
        renderClose(); select("Only my name stays"); select("Next owner"); confirm()
        compose.awaitText("We couldn't confirm whether your account closed.")
        compose.onNodeWithText("Your password").assertIsNotEnabled()
        // A real background refresh reorders the same memberships; rebuilding from it changes
        // the submitted array order. The retry must re-send the entire original payload exactly.
        api.on(previewPath, """{"erase":[],"shared":[{"family_id":"fam-2","name":"Renamed second household","is_last_owner":false,"candidates":[]},{"family_id":"fam-1","name":"Shared household","is_last_owner":true,"candidates":[{"user_id":"next-owner","display_name":"Next owner"}]}]}""")
        val previousReads = api.requests.count { it == "GET $previewPath" }
        compose.runOnIdle { OfflineState.markOffline(null); OfflineState.markOnline() }
        compose.waitForIdle()
        compose.waitUntil(5000) { api.requests.count { it == "GET $previewPath" } > previousReads }
        compose.waitForIdle()
        api.on(closePath, """{"closed":true,"request_id":"close-1"}""", statusCode = 202)
        compose.onNodeWithText("Close account", substring = false).performClick()
        compose.waitUntil(5000) { posts().size == 2 }
        assertEquals(posts()[0].third, posts()[1].third)
    }

    @Test fun backgroundMembershipChangeAfterUnknownOutcomeRequiresEditableConfirmation() {
        api.on(closePath, "{}", statusCode = 503)
        renderClose(); select("Only my name stays"); select("Next owner"); confirm()
        compose.awaitText("We couldn't confirm whether your account closed.")
        api.on(previewPath, """{"erase":[],"shared":[{"family_id":"fam-1","name":"Updated household","is_last_owner":false,"candidates":[]}]}""")
        compose.runOnIdle { OfflineState.markOffline(null); OfflineState.markOnline() }
        compose.awaitText("Review the updated choices")
        compose.awaitText("Updated household")
        select("Nothing stays — remove me completely")
        assertEquals(1, posts().size)
    }

    @Test fun previewShowsFlatCountsAndFailureCannotSubmit() {
        api.on(previewPath, """{"erase":[{"family_id":"solo","name":"Personal household","members":2,"records":7,"documents":3}],"shared":[]}""")
        val repo = api.repository()
        compose.renderScreen { CloseAccountDialog(repo, {}, {}) }
        compose.awaitText("2 people · 7 records · 3 documents")
        compose.onNodeWithText("Leave shared copies in place").performScrollTo().performClick()
        compose.onNodeWithTag("confirm-type-to-confirm").performTextInput("CLOSE")
        compose.onNodeWithText("Close account", substring = false).assertIsNotEnabled()
    }

    @Test fun failedPreviewCanBeRetriedWithoutPostingClosure() {
        api.on(previewPath, "{}", statusCode = 503)
        val repo = api.repository()
        compose.renderScreen { CloseAccountDialog(repo, {}, {}) }
        compose.awaitText("Couldn't preview account closure.")
        assertTrue(posts().isEmpty())
        api.on(previewPath, shared)
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.awaitText("Shared household")
    }

    @Test fun moveOutSendsHereditaryRetentionUsingOnlyTheFirstThreeChoices() {
        val path = "families/$FAMILY_ID/members/mem-2/move-out"
        api.on(path, """{"new_family_id":"new-family","recovery_phrase":"one two three"}""")
        val vm = compose.loggedInTestViewModel(api.repository())
        compose.renderScreen { MoveOutDialog(vm, FAMILY_ID, "mem-2", "Maya", {}) }
        compose.onNodeWithText("Your password").performTextInput("correct horse") // the re-auth password
        select("Basic profile + hereditary conditions")
        compose.onNodeWithText("Nothing stays — remove me completely").assertDoesNotExist()
        compose.captureDialog("move-out-retention")
        compose.onNodeWithText("Move out", substring = false).performClick()
        compose.waitUntil(5000) { api.requests.contains("POST $path") }
        val body = Gson().fromJson(api.requestBodies.first { it.first == "POST" && it.second == path }.third, JsonObject::class.java)
        assertEquals("placeholder_hereditary", body["retention"].asString)
        assertTrue(body["create_connection"].asBoolean)
        assertEquals("correct horse", body["password"].asString)
        assertFalse("no passkey unless the server asks", body.has("passkey_handle"))
    }

    @Test fun moveOutShowsStructuredDepartureMessage() {
        val path = "families/$FAMILY_ID/members/mem-2/move-out"
        val message = "This person has their own login. They can leave this family from Settings → Families and choose what stays."
        api.on(path, """{"detail":{"code":"person_has_login","message":"$message"}}""", statusCode = 409)
        val vm = compose.loggedInTestViewModel(api.repository())
        compose.renderScreen { MoveOutDialog(vm, FAMILY_ID, "mem-2", "Maya", {}) }
        compose.onNodeWithText("Your password").performTextInput("correct horse") // the re-auth password
        compose.onNodeWithText("Move out", substring = false).performClick()
        compose.awaitText(message)
        compose.onNodeWithText("person_has_login", substring = true).assertDoesNotExist()
    }

    private fun moveOutRetention(label: String?): String {
        val path = "families/$FAMILY_ID/members/mem-2/move-out"
        api.on(path, """{"new_family_id":"new-family","recovery_phrase":"one two three"}""")
        val vm = compose.loggedInTestViewModel(api.repository())
        compose.renderScreen { MoveOutDialog(vm, FAMILY_ID, "mem-2", "Maya", {}) }
        compose.onNodeWithText("Your password").performTextInput("correct horse") // the re-auth password
        if (label != null) select(label)
        compose.onNodeWithText("Move out", substring = false).performClick()
        compose.waitUntil(5000) { api.requests.contains("POST $path") }
        val body = Gson().fromJson(api.requestBodies.first { it.first == "POST" && it.second == path }.third, JsonObject::class.java)
        return body["retention"].asString
    }

    @Test fun defaultMoveOutExplicitlyKeepsTheFullCopy() {
        assertEquals("full_copy", moveOutRetention(null))
    }

    @Test fun nameOnlyMoveOutSendsPlaceholderRetention() {
        assertEquals("placeholder", moveOutRetention("Basic profile only"))
    }
    @Test fun pendingSuccessorIsDisclosedBeforeAccountClosure() {
        api.on(previewPath, shared.replace("\"display_name\":\"Next owner\"", "\"display_name\":\"Next owner\",\"pending_role\":\"admin\""))
        renderClose()
        select("Next owner (invited as Admin, not confirmed yet)")
        compose.onNodeWithText("Choose someone to own the family after you leave.").assertExists()
        compose.onNodeWithText("Choosing someone whose role is still waiting makes them an owner.").assertExists()
    }

    @Test fun pendingSuccessorLabelsAndOlderResponses() {
        for ((role, label) in listOf("owner" to "Owner", "admin" to "Admin")) {
            assertEquals("Successor (invited as $label, not confirmed yet)", newOwnerLabel("Successor", role))
        }
        for (role in listOf(null, "member", "viewer")) assertEquals("Successor", newOwnerLabel("Successor", role))
        val gson = Gson()
        assertNull(gson.fromJson("""{"user_id":"user","display_name":"Successor"}""", com.dossiermd.data.OwnerCandidate::class.java).pending_role)
        assertEquals("owner", gson.fromJson("""{"user_id":"user","display_name":"Successor","pending_role":"owner"}""", com.dossiermd.data.OwnerCandidate::class.java).pending_role)
    }

    @Test fun unverifiedSuccessorRefusalShowsTheServerDetail() {
        api.on(closePath, """{"detail":"That person needs to verify their email address before they can become an owner."}""", statusCode = 422)
        renderClose(); select("Only my name stays"); select("Next owner"); confirm()
        compose.awaitText("That person needs to verify their email address before they can become an owner.")
        compose.onNodeWithText("That password didn't match.").assertDoesNotExist()
        assertEquals(1, posts().size)
    }

}
