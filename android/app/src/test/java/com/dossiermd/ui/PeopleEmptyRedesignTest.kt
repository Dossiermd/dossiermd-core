package com.dossiermd.ui

import androidx.compose.runtime.*
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.padding
import androidx.compose.ui.Modifier
import androidx.compose.material3.Text
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.Session
import com.dossiermd.data.UsageOut
import com.dossiermd.ui.design.DossierShell
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PeopleEmptyRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private var added = 0
    private var tree = 0
    @Before fun setup() { api = FakeApi().on("$base/members", "[]").on("$base/notifications", "[]") }
    @After fun close() { api.stop() }
    private fun render(session: Session = testSession(), theme: ThemeMode = ThemeMode.LIGHT,
                       scale: Float = 1f, contrast: Boolean = false, width: Int = 412, height: Int = 900) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = theme, fontScale = scale, widthDp = width, heightDp = height) {
            DossierMDTheme(mode = theme, highContrast = contrast) {
                DossierShell(tabDestinations(), MORE_ROUTE, {}, {}) { padding ->
                    Box(Modifier.padding(padding)) {
                        PeopleScreen(vm, session, {}, { tree++ }, { Text("Detail $it") }, onAddPerson = { added++ })
                    }
                }
            }
        }
    }
    private fun ready() { compose.awaitText("Just you so far") }
    @Test fun successfulEmptyOffersOneActualAddAndNoFakeSoloLink() {
        render(); ready()
        compose.onNodeWithText("Use the app just for myself").assertDoesNotExist()
        Assert.assertEquals(1, compose.onAllNodesWithText("Add a person").fetchSemanticsNodes().size)
        compose.onNodeWithText("Add a person").performClick()
        Assert.assertEquals(1, added); Assert.assertEquals(0, tree)
        compose.capture("people-empty-light")
    }
    @Test fun darkEmpty() { render(theme = ThemeMode.DARK); ready(); compose.capture("people-empty-dark") }
    @Test fun enlargedHighContrastEmptyActionRemainsReachable() {
        render(scale = 2f, contrast = true); ready()
        compose.onNodeWithText("Add a person").performScrollTo().assertIsDisplayed()
        compose.capture("people-empty-large-high-contrast")
    }
    @Test fun emptyTabletHasNoSelectPersonDetail() {
        render(width = 1024, height = 768); ready()
        compose.onNodeWithText("Select a person").assertDoesNotExist()
        compose.onNodeWithText("Add a person").assertIsDisplayed()
        compose.capture("people-empty-tablet")
    }
    @Test fun loadingIsNotEmpty() {
        api.on("$base/members", "[]", bodyDelayMs = 1000)
        render()
        compose.onNodeWithText("Loading people…").assertExists()
        compose.onNodeWithText("Just you so far").assertDoesNotExist()
        compose.onNodeWithText("Add a person").assertDoesNotExist()
        ready()
    }
    @Test fun failedRosterRetriesWithoutOfferingFirstPersonEarly() {
        api.on("$base/members", "{}", statusCode = 503); render()
        compose.awaitText("Could not load people")
        compose.onNodeWithText("Just you so far").assertDoesNotExist()
        compose.onNodeWithText("Add a person").assertDoesNotExist()
        compose.capture("people-error")
        api.on("$base/members", "[]")
        compose.onNodeWithText("Try again").performClick(); ready()
    }
    @Test fun viewerCannotAddToEmptyFamily() {
        render(testSession(role = "viewer")); ready()
        compose.onNodeWithText("Add a person").assertDoesNotExist()
        compose.onNodeWithText("A family owner or editor", substring = true).assertExists()
    }
    @Test fun newAccountCannotRenderOldRosterDuringNewRequest() {
        api.on("$base/members", """[{"id":"old","display_name":"Previous account person"}]""")
        val vm = testViewModel(api.repository()); var session by mutableStateOf(testSession())
        compose.renderScreen { PeopleScreen(vm, session, {}, {}, { Text("Detail $it") }) }
        compose.awaitText("Previous account person")
        api.on("$base/members", "[]", bodyDelayMs = 1000)
        compose.runOnIdle { session = session.copy(me = session.me.copy(id = "next-account")) }
        compose.onNodeWithText("Previous account person").assertDoesNotExist()
        compose.onNodeWithText("Loading people…").assertExists()
        ready()
    }
    @Test fun newFamilyCannotRenderOldRosterDuringNewRequest() {
        api.on("$base/members", """[{"id":"old","display_name":"Previous family person"}]""")
        api.on("families/next-family/members", "[]", bodyDelayMs = 1000)
        val vm = testViewModel(api.repository()); var session by mutableStateOf(testSession())
        compose.renderScreen { PeopleScreen(vm, session, {}, {}, { Text("Detail $it") }) }
        compose.awaitText("Previous family person")
        compose.runOnIdle { session = session.copy(activeFamilyId = "next-family") }
        compose.onNodeWithText("Previous family person").assertDoesNotExist()
        ready()
    }
    @Test fun firstSeatIsAllowedWithoutChangingSoloEntitlements() {
        val session = testSession().copy(usage = UsageOut(members_used = 0, member_seats = 1))
        Assert.assertTrue(soloMembers(session.usage))
        Assert.assertTrue(canAddDirectoryPerson(session, empty = true))
        Assert.assertFalse(canAddDirectoryPerson(session.copy(usage = session.usage!!.copy(members_used = 1)), empty = true))
        Assert.assertTrue(canAddDirectoryPerson(session.copy(usage = null), empty = true))
        render(session); ready(); compose.onNodeWithText("Add a person").assertExists()
    }
}
