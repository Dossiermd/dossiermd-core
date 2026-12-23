package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.FamilyMemberCreate
import com.dossiermd.data.MemberDto
import com.dossiermd.ui.theme.DossierMDTheme
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RuntimeEnvironment
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class PeopleOfflineActionGateTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private val person = MemberDto("robert", "Robert Ellison", sex = "male", birth_year = 1958)

    @Before fun setup() {
        OfflineState.markOnline()
        RuntimeEnvironment.getApplication().getSharedPreferences("dossiermd_ui", 0)
            .edit().putBoolean("managed_person_ack", true).commit()
    }
    @After fun cleanup() { OfflineState.markOnline() }

    @Test fun addPersonReasonAndButtonDoNotOverlap() {
        compose.renderScreen { AddMemberDialog(listOf(person), person.id, {}, { _ -> }) }
        compose.onNodeWithText("Full name").performTextReplacement("Arthur Ellison")
        compose.runOnIdle { OfflineState.markOffline(null) }
        val reason = compose.onNodeWithText("Saving needs a connection. Your draft stays here.")
        val action = compose.onNodeWithText("Add Arthur")
        reason.assertIsDisplayed()
        action.assertIsNotEnabled()
        Assert.assertTrue("The connection reason must be above the action, without overlap",
            reason.fetchSemanticsNode().boundsInRoot.bottom <= action.fetchSemanticsNode().boundsInRoot.top)
    }

    @Test fun editPersonKeepsTheDraftButOnlySavesAfterReconnecting() {
        var saved: FamilyMemberCreate? = null
        val restoration = StateRestorationTester(compose)
        restoration.setContent { DossierMDTheme { EditMemberDialog(person, {}, { saved = it }) } }
        compose.onNodeWithText("Name", substring = false).performTextReplacement("Robert draft")
        compose.runOnIdle { OfflineState.markOffline(null) }
        compose.onNodeWithText("Save", substring = false).assertIsNotEnabled()
        compose.onNodeWithText("Connect to update this person. Your draft is kept.").assertIsDisplayed()
        restoration.emulateSavedInstanceStateRestore()
        compose.onNodeWithText("Name", substring = false).assertTextContains("Robert draft")
        Assert.assertNull(saved)
        compose.runOnIdle { OfflineState.markOnline() }
        compose.onNodeWithText("Save", substring = false).assertIsEnabled().performClick()
        Assert.assertEquals("Robert draft", saved?.display_name)
    }

    @Test fun relationshipChoiceRestoresWhileSubmitNeedsConnection() {
        val restoration = StateRestorationTester(compose)
        restoration.setContent { DossierMDTheme {
            AddRelationshipDialog(person.id, listOf(person, MemberDto("iris", "Iris")), {}, {})
        } }
        compose.onNodeWithText("Partner", substring = false).performClick()
        compose.runOnIdle { OfflineState.markOffline(null) }
        compose.onNodeWithText("Save", substring = false).assertIsNotEnabled()
        compose.onNodeWithText("Saving needs a connection. Your draft stays here.").assertIsDisplayed()
        restoration.emulateSavedInstanceStateRestore()
        compose.onNodeWithText("Partner", substring = false).assertIsSelected()
    }

    // The person and their relationship are one POST /members, so the unconfirmed write is that one.
    @Test fun pendingTreePersonRemainsVisibleButRetryRequiresConnection() {
        val base = "families/$FAMILY_ID"
        val api = FakeApi().on("$base/members", """[{"id":"robert","display_name":"Robert Ellison","is_self":true}]""")
            .on("$base/tree", """{"root_member_id":"mem-1","nodes":[],"edges":[]}""")
            .on("$base/tree/connected", """{"units":[],"nodes":[],"edges":[]}""")
            .onMethod("$base/members", "POST", "{}", statusCode = 503)
        try {
            val session = testSession(onboarding = mapOf("people" to "done"))
                .copy(featureFlags = mapOf("family_history" to false))
            val vm = compose.loggedInTestViewModel(api.repository(), session)
            compose.renderScreen { TreeScreen(vm, session, {}) }
            compose.onNodeWithText("Add a person").performClick()
            compose.awaitText("Full name")
            compose.onNodeWithContentDescription("Relation picker").performTouchInput { click() }
            compose.onNodeWithText("Father").performClick()
            // The session's self id is not in this roster, so the anchor is chosen, never guessed.
            compose.onNodeWithContentDescription("Of picker").performTouchInput { click() }
            compose.onAllNodesWithText("Robert Ellison").onLast().performClick()
            compose.onNodeWithText("Full name").performTextReplacement("Arthur Ellison")
            compose.onAllNodesWithText("Date of birth").onLast().performScrollTo()
            compose.onNodeWithText("Year only").performScrollTo().performClick()
            compose.onNodeWithText("Year of birth").performScrollTo().performTouchInput { click() }
            compose.onNode(hasScrollToIndexAction()).performScrollToIndex(LocalDate.now().year - 1930)
            compose.onNodeWithText("1930").performClick()
            compose.onNodeWithText("Add Arthur").assertIsEnabled().performClick()
            compose.awaitText(KEYED_WRITE_UNKNOWN)
            val writes = api.requestBodies.count { it.first != "GET" }
            compose.runOnIdle { OfflineState.markOffline(null) }
            // Retry sends, so offline it waits for the connection (iOS DialogSheet gates it the same way);
            // the unresolved error stays on screen, nothing is written again, and the connection re-enables it.
            compose.onNodeWithText(KEYED_WRITE_UNKNOWN).assertExists()
            compose.onNodeWithText("Retry").assertIsNotEnabled()
            Assert.assertEquals(writes, api.requestBodies.count { it.first != "GET" })
            compose.runOnIdle { OfflineState.markOnline() }
            compose.onNodeWithText("Retry").assertIsEnabled()
        } finally { api.stop() }
    }
}
