package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.SemanticsProperties
import com.dossiermd.data.MemberDto
import com.dossiermd.data.TokenPair
import com.dossiermd.data.UnitDto
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import com.google.gson.JsonObject
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Whole-family erasure dialog. Twin: iOS `AccountDialogsTests`.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DeleteFamilyDialogTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private var viewModel: MainViewModel? = null
    private val previewPath = "families/$FAMILY_ID/erase-preview"
    private val erasePath = "families/$FAMILY_ID/erase"
    private var dismissed = 0
    private var erased = 0

    @Before fun setup() { api = FakeApi() }
    @After fun teardown() {
        try {
            viewModel?.let {
                it.onAppBackgrounded()
                compose.clearSessionStore(it.repo.tokens)
            }
        } finally { api.stop() }
    }

    private fun preview(members: Int = 3, logins: Int = 1, records: Int = 20, documents: Int = 4, shares: Int = 2) {
        api.on(
            previewPath,
            """{"members":$members,"logins_affected":$logins,"records":$records,""" +
                """"documents":$documents,"shares_revoked":$shares}""",
        )
    }
    private fun twofa(enabled: Boolean) = api.on("auth/2fa/status", """{"enabled":$enabled}""")
    private fun eraseSuccess(newFamilyId: String?) =
        api.on(erasePath, """{"erased":true,"new_family_id":${newFamilyId?.let { "\"$it\"" } ?: "null"}}""")

    private fun render(repo: com.dossiermd.data.DossierMDRepository = api.repository()): MainViewModel {
        val vm = compose.loggedInTestViewModel(repo)
        viewModel = vm
        compose.renderScreen {
            DossierMDTheme(mode = ThemeMode.LIGHT) {
                DeleteFamilyDialog(vm, FAMILY_ID, onDismiss = { dismissed++ }, onErased = { erased++ })
            }
        }
        return vm
    }

    // The field is drawn once the erase preview has been read: wait for it before typing.
    private fun typeConfirm() {
        compose.waitUntilShowing(20_000) { compose.onAllNodesWithTag("confirm-type-to-confirm").fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithTag("confirm-type-to-confirm").performTextInput("DELETE")
    }
    private fun typePassword(text: String) = compose.onNodeWithText("Password").performTextInput(text)
    private fun tapConfirm() = compose.onNodeWithText("Delete everything", substring = false).performClick()

    @Test fun showsPreviewCountsAndGatesOnPasswordAndTypedWord() {
        preview(members = 3, logins = 1, records = 20, documents = 4, shares = 2)
        twofa(false)
        render()
        compose.awaitText("This removes 3 people, 20 records, 4 documents")
        compose.onNodeWithText("Delete everything", substring = false).assertIsNotEnabled()
        typeConfirm()
        compose.onNodeWithText("Delete everything", substring = false).assertIsNotEnabled()
        typePassword("hunter2")
        compose.onNodeWithText("Delete everything", substring = false).assertIsEnabled()
    }

    @Test fun mentionsOtherLoginsWhenMoreThanOne() {
        preview(logins = 3); twofa(false); render()
        compose.awaitText("2 other logins will lose access")
    }

    @Test fun totpFieldShownOnlyWhenTwoFactorIsOn() {
        preview(); twofa(true); render()
        compose.awaitNoLoader()
        compose.onNodeWithText("Authenticator code").assertExists()
    }

    @Test fun totpFieldHiddenWhenTwoFactorIsOff() {
        preview(); twofa(false); render()
        compose.awaitNoLoader()
        compose.onNodeWithText("Authenticator code").assertDoesNotExist()
    }

    @Test fun successPostsPasswordAndConfirmDeleteThenAdoptsTheNewFamily() {
        preview(); twofa(false); eraseSuccess(newFamilyId = "fam-2")
        // MainViewModel.adoptErasedFamilySession() re-reads the session; a fresh, empty
        // personal unit is what a solely-owned erase reprovisions the caller into.
        val newMe = testSession().me.copy(
            units = listOf(UnitDto("fam-2", "New household", is_personal = true, role = "owner")),
        )
        api.on("me", Gson().toJson(newMe))
        api.on("families/fam-2/usage", "{}")
        api.on("families/fam-2/members", Gson().toJson(listOf(MemberDto("mem-2", "Robert Ellison", is_self = true))))
        api.on("feature-flags", "{}")
        val vm = render()
        compose.runSessionIo { vm.repo.tokens.save(TokenPair("access", "refresh")) }
        typeConfirm()
        typePassword("hunter2")
        tapConfirm()
        compose.waitForSessionCondition(5000) { erased == 1 }
        Assert.assertEquals("fam-2", (vm.auth as AuthState.LoggedIn).session.activeFamilyId)
        val body = Gson().fromJson(
            api.requestBodies.first { it.first == "POST" && it.second == erasePath }.third,
            JsonObject::class.java,
        )
        Assert.assertEquals("hunter2", body["password"].asString)
        Assert.assertEquals("DELETE", body["confirm"].asString)
        Assert.assertEquals(0, dismissed) // onErased alone closes the flow; no separate dismiss.
    }

    @Test fun failedEraseKeepsDialogOpenWithInlineErrorAndDoesNotErase() {
        preview(); twofa(false)
        api.on(erasePath, """{"detail":"Incorrect password"}""", statusCode = 401)
        render()
        typeConfirm()
        typePassword("wrong")
        tapConfirm()
        compose.awaitText("Incorrect password")
        Assert.assertEquals(0, erased)
        compose.onNodeWithText("Cancel").assertIsEnabled()
    }

    private fun factorRefusalKeepsSession(detail: String, message: String) {
        preview(); twofa(false)
        api.on(erasePath, """{"detail":"$detail"}""", statusCode = 400)
        val repo = api.repository()
        val vm = render(repo)
        typeConfirm(); typePassword("hunter2"); tapConfirm()
        compose.awaitText(message)
        Assert.assertTrue(vm.auth is AuthState.LoggedIn)
        compose.runSessionIo { Assert.assertTrue(repo.tokens.hasSession()) }
        Assert.assertEquals(0, erased)
        Assert.assertEquals(0, dismissed)
        compose.onNodeWithText("Cancel").assertIsEnabled()
    }

    @Test fun missingFactor400KeepsSessionAndEraseDialog() =
        factorRefusalKeepsSession("two-factor code is required", "Enter the 6-digit code from your app or a recovery code.")

    @Test fun invalidFactor400KeepsSessionAndEraseDialog() =
        factorRefusalKeepsSession("invalid two-factor code", "Invalid code. Try again.")

    @Test fun acceptedErasureAdoptsTheNewFamilyAndShowsProgressUntilCompleted() {
        preview(); twofa(false)
        val requestPath = "erasure-requests/erase-1"
        api.on(erasePath, """{"erased":true,"new_family_id":"fam-2","request_id":"erase-1"}""", statusCode = 202)
        api.on(requestPath, """{"id":"erase-1","scope":"family","status":"accepted","accepted_at":"2026-10-04T00:00:00Z","completed_at":null}""")
        api.on("me", Gson().toJson(testSession().me.copy(
            units = listOf(UnitDto("fam-2", "New household", is_personal = true, role = "owner")),
        )))
        api.on("families/fam-2/usage", "{}")
        api.on("families/fam-2/members", Gson().toJson(listOf(MemberDto("mem-2", "Robert Ellison", is_self = true))))
        api.on("feature-flags", "{}")
        val vm = render()
        compose.runSessionIo { vm.repo.tokens.save(TokenPair("access", "refresh")) }
        typeConfirm(); typePassword("hunter2"); tapConfirm()
        compose.awaitText("Deleting…")
        compose.onNodeWithText("Deleting…").assert(
            SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion, LiveRegionMode.Polite),
        )
        compose.onNodeWithText("Copies you downloaded, and emails already sent, aren't affected.").assertExists()
        compose.waitUntil(5000) { api.requests.contains("GET $requestPath") }
        Assert.assertEquals("fam-2", (vm.auth as AuthState.LoggedIn).session.activeFamilyId)
        Assert.assertEquals(0, erased)
        api.on(requestPath, """{"id":"erase-1","scope":"family","status":"completed","accepted_at":"2026-10-04T00:00:00Z","completed_at":"2026-10-04T00:01:00Z"}""")
        compose.advanceVirtualTime(3000)
        compose.awaitText("Deleted")
        Assert.assertEquals(0, erased)
        compose.onNodeWithText("Done", substring = false).performClick()
        Assert.assertEquals(1, erased)
        Assert.assertEquals(0, dismissed)
    }

    @Test fun standaloneStatusWaitsForSessionAdoptionBeforePolling() {
        preview(); twofa(false)
        val requestPath = "erasure-requests/erase-1"
        api.on(erasePath, """{"erased":true,"new_family_id":"fam-2","request_id":"erase-1"}""", statusCode = 202)
        api.on(requestPath, """{"id":"erase-1","scope":"family","status":"accepted","accepted_at":"2026-10-04T00:00:00Z","completed_at":null}""")
        api.on("me", Gson().toJson(testSession().me.copy(
            units = listOf(UnitDto("fam-2", "New household", is_personal = true, role = "owner")),
        )))
        api.on("families/fam-2/usage", "{}")
        api.on("families/fam-2/members", Gson().toJson(listOf(MemberDto("mem-2", "Robert Ellison", is_self = true))))
        api.on("feature-flags", "{}")
        val repo = api.repository()
        val raw = repo.rawApi
        val adopting = kotlinx.coroutines.CompletableDeferred<Unit>()
        val release = kotlinx.coroutines.CompletableDeferred<Unit>()
        repo.rebindApi(object : com.dossiermd.data.ApiService by raw {
            override suspend fun me(): com.dossiermd.data.Me {
                val result = raw.me()
                if (api.requests.contains("POST $erasePath")) { adopting.complete(Unit); release.await() }
                return result
            }
        })
        val vm = render(repo)
        try {
            compose.runSessionIo { repo.tokens.save(TokenPair("access", "refresh")) }
            typeConfirm(); typePassword("hunter2"); tapConfirm()
            compose.waitUntil(5000) { adopting.isCompleted }
            compose.onNodeWithText("Deleting…").assertDoesNotExist()
            Assert.assertFalse(api.requests.contains("GET $requestPath"))
            Assert.assertEquals(FAMILY_ID, (vm.auth as AuthState.LoggedIn).session.activeFamilyId)
            release.complete(Unit)
            compose.awaitText("Deleting…")
            Assert.assertEquals("fam-2", (vm.auth as AuthState.LoggedIn).session.activeFamilyId)
        } finally { release.complete(Unit) }
    }

    @Test fun previewFailureShowsRetryCopyAndNoConfirmGate() {
        api.on(previewPath, "{}", statusCode = 503)
        render()
        compose.awaitText("Couldn't load what this would remove.")
        compose.onNodeWithText("Delete everything").assertDoesNotExist()
    }

    @Test fun dialogCapture() {
        preview(); twofa(true); render()
        compose.awaitNoLoader()
        compose.captureDialog("delete-family-dialog")
    }
}
