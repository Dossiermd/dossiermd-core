package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MemberDto
import com.dossiermd.data.TokenPair
import com.dossiermd.data.UnitDto
import com.google.gson.Gson
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowToast

/** Erasure status must survive session adoption in the real Your data host and shell. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DeleteFamilyHostTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private var viewModel: MainViewModel? = null
    private val requestPath = "erasure-requests/erase-1"

    @Before fun setup() {
        OfflineState.markOnline()
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        PendingNav.route = null
        WelcomeWizard.forceOpen = false
        ShadowToast.reset()
        api = FakeApi()
    }

    @After fun teardown() {
        try {
            viewModel?.let {
                it.onAppBackgrounded()
                compose.clearSessionStore(it.repo.tokens)
            }
        } finally {
            api.stop()
            ActivePerson.memberId = null
            PendingAdd.target = null
            PendingNav.route = null
            WelcomeWizard.forceOpen = false
            OfflineState.markOnline()
            ShadowToast.reset()
        }
    }

    private fun status(value: String) {
        api.on(requestPath, """{"id":"erase-1","scope":"family","status":"$value","accepted_at":"2026-10-04T00:00:00Z","completed_at":null}""")
    }

    private fun renderAndErase(roleAfter: String, status: String = "accepted"): MainViewModel {
        val members = Gson().toJson(listOf(MemberDto("mem-2", "Robert Ellison", is_self = true)))
        api.on("families/$FAMILY_ID/members", Gson().toJson(listOf(MemberDto("mem-1", "Robert Ellison", is_self = true))))
        api.on("families/$FAMILY_ID/erase-preview", """{"members":1,"logins_affected":1,"records":20,"documents":4,"shares_revoked":0}""")
        api.on("auth/2fa/status", """{"enabled":false}""")
        api.on("families/$FAMILY_ID/erase", """{"erased":true,"new_family_id":null,"request_id":"erase-1"}""", statusCode = 202)
        api.on("me", Gson().toJson(testSession().me.copy(
            units = listOf(UnitDto("fam-2", "Remaining household", is_personal = false, role = roleAfter)),
        )))
        api.on("families/fam-2/members", members)
        api.on("families/fam-2/usage", "{}")
        api.on("feature-flags", "{}")
        this.status(status)
        val vm = compose.loggedInTestViewModel(api.repository())
        viewModel = vm
        // The real family transition requires the login identity, beyond the UI fixture.
        compose.runSessionIo { vm.repo.tokens.save(TokenPair("access", "refresh")) }
        compose.renderScreen {
            MainShell(
                vm,
                vm.auth as AuthState.LoggedIn,
                foregroundServices = false,
                initialDestination = Dest.DataExport.route,
            )
        }
        compose.awaitText("Your data")
        compose.onNode(hasText("Delete this family") and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("This removes 1 person")
        compose.onNodeWithTag("confirm-type-to-confirm").performTextInput("DELETE")
        compose.onNodeWithText("Password").performTextInput("hunter2")
        compose.onNodeWithText("Delete everything", substring = false).performClick()
        compose.waitForSessionCondition(10_000) { (vm.auth as? AuthState.LoggedIn)?.session?.activeFamilyId == "fam-2" }
        return vm
    }

    @Test fun statusSurvivesAdoptingAFamilyWhereTheRequesterIsAViewer() {
        val vm = renderAndErase("viewer")
        compose.awaitText("Deleting…")
        compose.onNodeWithText("Deleting…").assertIsDisplayed()
        assertEquals("viewer", (vm.auth as AuthState.LoggedIn).session.role)
        compose.onNode(hasText("Delete this family") and hasClickAction()).assertDoesNotExist()
        compose.waitUntil(5000) { api.requests.contains("GET $requestPath") }
        assertNull(ShadowToast.getTextOfLatestToast())
        status("completed")
        compose.advanceVirtualTime(3000)
        compose.awaitText("Deleted")
        compose.onNodeWithText("Done", substring = false).performClick()
        compose.waitUntil(5000) { ShadowToast.getTextOfLatestToast() != null }
        assertEquals("Family deleted.", ShadowToast.getTextOfLatestToast())
    }

    private fun dismissPending(status: String) {
        renderAndErase("owner", status)
        compose.awaitText("Deleting…")
        compose.waitUntil(5000) { api.requests.contains("GET $requestPath") }
        // Exercise the rendered status-dismiss control, regardless of its old/new label.
        compose.onNode(hasClickAction() and (hasText("Close", substring = false) or hasText("Done", substring = false))).performClick()
        compose.onNode(isDialog()).assertDoesNotExist()
        assertNull("Dismissing pending erasure must not announce completion", ShadowToast.getTextOfLatestToast())
        compose.onNodeWithText("Your data", substring = false).assertExists()
    }

    @Test fun dismissingAcceptedStatusDoesNotAnnounceDeletion() = dismissPending("accepted")
    @Test fun dismissingStuckStatusDoesNotAnnounceDeletion() = dismissPending("stuck")
}
