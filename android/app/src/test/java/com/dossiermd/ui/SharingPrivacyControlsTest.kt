package com.dossiermd.ui

import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertIsOff
import androidx.compose.ui.test.assertIsOn
import androidx.compose.ui.test.assertIsSelected
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.dossiermd.data.UsageOut
import com.dossiermd.ui.design.sectionReadError
import com.google.gson.Gson
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** "Private by default" and "Share up to" on Sharing & access: what they show and exactly what they send. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class SharingPrivacyControlsTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val policyPath = "families/$FAMILY_ID/sharing-policy"
    private val unitPath = "units/$FAMILY_ID"
    private val usagePath = "families/$FAMILY_ID/usage"
    private val gson = Gson()

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().withFamilyAccess()
            .on("families/$FAMILY_ID/shares/overview", """{"active_count":0,"items":[]}""")
            .on(policyPath, policy(1))
            .on(usagePath, """{"default_private":false}""")
    }
    @After fun teardown() { api.stop(); OfflineState.markOnline() }

    private fun policy(degree: Int) =
        """{"id":"policy-1","family_id":"$FAMILY_ID","enabled":true,"max_degree":$degree,"only_hereditary":true,"receive_history_alerts":true}"""

    private fun open(role: String = "owner", usage: UsageOut? = null) {
        val session = testSession(role = role, usage = usage)
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        compose.renderScreen(heightDp = 2_400) {
            SharingScreen(vm.repo, (vm.auth as? AuthState.LoggedIn)?.session ?: session, vm = vm)
        }
        compose.awaitText("Automatic family sharing")
        compose.onNodeWithText("Automatic family sharing", substring = false).performScrollTo().performClick()
        compose.awaitText("Share up to")
    }

    private fun writes() = api.requestBodies.filter { it.first == "PUT" || it.first == "PATCH" }

    @Test fun privateByDefaultSavesOnlyItself() {
        api.onMethod(unitPath, "PATCH", gson.toJson(testSession().me.units.first()))
        open()
        compose.settleFakeApi()
        api.on(usagePath, """{"default_private":true}""")
        compose.onNodeWithContentDescription("Private by default").performScrollTo().assertIsOff().performClick()
        compose.waitUntil(20_000) { writes().isNotEmpty() }
        assertEquals(listOf(Triple("PATCH", unitPath, """{"default_private":true}""")), writes())
        compose.settleFakeApi()
        compose.onNodeWithContentDescription("Private by default").assertIsOn()
    }

    @Test fun aFailedPrivateByDefaultSaveKeepsTheSavedValue() {
        api.onMethod(unitPath, "PATCH", "{}", 503)
        open()
        compose.settleFakeApi()
        compose.onNodeWithContentDescription("Private by default").performScrollTo().performClick()
        compose.awaitText("Couldn't save")
        compose.onNodeWithContentDescription("Private by default").assertIsOff()
    }

    @Test fun privateByDefaultIsNeverShownAsOffWhileUnread() {
        api.on(usagePath, "{}", statusCode = 503)
        open(usage = gson.fromJson("""{"default_private":false}""", UsageOut::class.java))
        compose.awaitText(sectionReadError("“Private by default”"))
        compose.onNodeWithContentDescription("Private by default").assertDoesNotExist()
    }

    @Test fun aLaterFailedReadLocksPrivateByDefaultWithoutRemovingIt() {
        api.onMethod(policyPath, "PUT", policy(2))
        open()
        compose.settleFakeApi()
        api.on(usagePath, "{}", statusCode = 503)
        compose.onNodeWithText("Up to 2nd-degree").performScrollTo().performClick()
        compose.awaitText(sectionReadError("“Private by default”"))
        compose.onNodeWithContentDescription("Private by default").assertExists().assertIsNotEnabled()
    }

    @Test fun privateByDefaultShowsAnotherAdminsChange() {
        open(usage = gson.fromJson("""{"default_private":true}""", UsageOut::class.java))
        compose.settleFakeApi()
        compose.onNodeWithContentDescription("Private by default").assertIsOff()
    }

    @Test fun shareUpToShowsTheStoredDegreeAndSendsOnlyTheNewOne() {
        api.onMethod(policyPath, "PUT", policy(2))
        open()
        compose.onNodeWithText("1st-degree relatives").performScrollTo().assertIsSelected()
        compose.onNodeWithText("Up to 2nd-degree").performClick()
        compose.waitUntil(20_000) { writes().isNotEmpty() }
        assertEquals(listOf(Triple("PUT", policyPath, """{"max_degree":2}""")), writes())
    }

    @Test fun aFailedShareUpToSaveKeepsTheSavedDegree() {
        api.onMethod(policyPath, "PUT", "{}", 503)
        open()
        compose.onNodeWithText("Up to 3rd-degree").performScrollTo().performClick()
        compose.awaitText("Couldn't save sharing settings.")
        compose.onNodeWithText("1st-degree relatives").assertIsSelected()
    }

    @Test fun aViewerCannotChangeEither() = cannotChange("viewer")
    @Test fun aMemberCannotChangeEither() = cannotChange("member")

    private fun cannotChange(role: String) {
        open(role = role)
        compose.settleFakeApi()
        compose.onNodeWithContentDescription("Private by default").assertIsNotEnabled()
        compose.onNodeWithText("Up to 2nd-degree").assertIsNotEnabled()
        assertTrue(writes().isEmpty())
    }
}
