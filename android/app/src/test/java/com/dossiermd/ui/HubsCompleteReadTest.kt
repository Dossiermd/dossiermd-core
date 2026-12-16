package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.HubSummaryOut
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk=[36], application=android.app.Application::class)
class HubsCompleteReadTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    private val asthma = HubSummaryOut("asthma-hub", "mem-1", record_id="asthma-record", title="Persistent asthma", tile_count=3, inherited_private = false)
    private val hubsPath = "$base/members/mem-1/hubs"
    private val emptyMessage = "No hubs for Maya Ellison yet. Add a supported ongoing condition to see its dashboard."
    private val errorMessage = "Couldn't load this list"
    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        OfflineState.markOnline()
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison"}]""")
            .on("$base/usage", "{}")
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null; OfflineState.markOnline() }
    @Test fun failedHubListNeverClaimsEmptyAndRetryShowsServerHub() {
        api.on(hubsPath, "{}", 503)
        val opened = mutableListOf<String>()
        val repo = api.repository()
        compose.renderScreen(theme=ThemeMode.DARK, fontScale=2f) {
            HubsScreen(repo, testSession(), onOpenHub = { opened.add(it) })
        }
        compose.awaitText(errorMessage)
        compose.onNodeWithText(emptyMessage, substring=true).assertDoesNotExist()
        compose.capture("condition-hubs-incomplete-read-large-dark")
        api.on(hubsPath, gson.toJson(listOf(asthma)))
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.awaitText("Persistent asthma")
        compose.capture("condition-hubs-complete-late-record-large-dark")
        compose.onNodeWithText("Persistent asthma").performScrollTo().performClick()
        Assert.assertEquals(listOf("asthma-hub"), opened)
        Assert.assertEquals(2, api.requests.count { it == "GET $hubsPath" })
        Assert.assertTrue(api.requests.none { it.contains("/records") })
        Assert.assertTrue(api.requests.all { it.startsWith("GET ") })
    }
    @Test fun accountChangeClearsPriorActiveHubBeforeRejectedReadAndCanRetryEmpty() {
        api.on(hubsPath, gson.toJson(listOf(asthma)))
        val account = mutableStateOf(testSession())
        val repo = api.repository()
        compose.renderScreen { HubsScreen(repo, account.value, onOpenHub = {}) }
        compose.awaitText("Persistent asthma")
        api.on(hubsPath, "{}", 403, bodyDelayMs=600)
        compose.runOnIdle { account.value = account.value.copy(me=account.value.me.copy(id="other-synthetic-account")) }
        compose.onNodeWithText("Persistent asthma").assertDoesNotExist()
        compose.awaitText(errorMessage)
        compose.onNodeWithText(emptyMessage, substring=true).assertDoesNotExist()
        api.on(hubsPath, "[]")
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText(emptyMessage)
        Assert.assertTrue(api.requests.all { it.startsWith("GET ") })
    }
    @Test fun retryImmediatelyShowsLoadingAndRepeatedCallbackDoesNotRestartRead() {
        api.on(hubsPath, "{}", 503)
        val repo = api.repository()
        compose.renderScreen { HubsScreen(repo, testSession(), onOpenHub = {}) }
        compose.awaitText(errorMessage)
        val retry = compose.onNodeWithText("Try again")
        val click = retry.fetchSemanticsNode().config[androidx.compose.ui.semantics.SemanticsActions.OnClick].action!!
        api.on(hubsPath, "[]", bodyDelayMs=1_200)
        compose.runOnIdle { click(); click() }
        compose.onNodeWithText(errorMessage).assertDoesNotExist()
        compose.onNodeWithText("Try again").assertDoesNotExist()
        compose.onNodeWithContentDescription("Loading").assertExists()
        compose.onNodeWithText(emptyMessage, substring=true).assertDoesNotExist()
        compose.awaitText(emptyMessage)
        Assert.assertEquals(2, api.requests.count { it == "GET $hubsPath" })
        Assert.assertTrue(api.requests.all { it.startsWith("GET ") })
    }

}
