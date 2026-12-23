package com.dossiermd.ui.screens

import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.activity.compose.LocalActivity
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.dossiermd.ui.*
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PeopleScreenTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() {
        api = FakeApi().on("families/$FAMILY_ID/members", """[{"id":"m1","display_name":"Ada Example","relationship_label":"Daughter"}]""")
    }
    @After fun teardown() { api.stop() }
    @Test fun phonePushesPerson() {
        var target: String? = null
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            PeopleScreen(vm, testSession(), { target = it }, {}, { Text("Detail $it") })
        }
        compose.awaitText("Ada Example")
        compose.awaitText("None yet")
        compose.waitUntil(timeoutMillis = 20_000) { compose.onAllNodesWithText("0", useUnmergedTree = true).fetchSemanticsNodes().size >= 2 }
        compose.onNodeWithText("Ada Example").performClick()
        Assert.assertEquals("m1", target)
        compose.onNodeWithText("Detail m1").assertDoesNotExist()
        compose.capture("people-directory")
    }
    @Test fun tabletSelectionDoesNotPushAndBackLeavesDestination() {
        val vm = testViewModel(api.repository())
        var pushed = false
        lateinit var activity: ComponentActivity
        compose.renderScreen(widthDp = 1024, heightDp = 768) {
            activity = LocalActivity.current as ComponentActivity
            var atPeople by remember { mutableStateOf(true) }
            BackHandler(atPeople) { atPeople = false }
            if (atPeople) PeopleScreen(vm, testSession(), { pushed = true }, {}, { Text("Detail $it") })
            else Text("Home destination")
        }
        compose.awaitText("Ada Example")
        compose.awaitText("None yet")
        compose.waitUntil(timeoutMillis = 20_000) { compose.onAllNodesWithText("0", useUnmergedTree = true).fetchSemanticsNodes().size >= 2 }
        compose.onNodeWithText("Ada Example").performClick()
        compose.shows("Detail m1")
        Assert.assertFalse(pushed)
        compose.capture("people-two-pane")
        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.shows("Home destination")
    }
}
