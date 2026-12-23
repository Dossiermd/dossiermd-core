package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.UsageOut
import com.google.gson.JsonParser
import kotlinx.coroutines.CompletableDeferred
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class CyclePrivacyReadinessTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val release = CompletableDeferred<Unit>()
    private val base = "families/$FAMILY_ID"
    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
        api.on("$base/cycle-logs", "[]")
        api.on("$base/pregnancies", "[]")
        api.on("$base/cycle-preference", """{"member_id":"mem-1","expected_cycle_length":28,"expected_period_length":5}""")
        api.onMethod("$base/cycle-logs", "POST", """{"id":"new","member_id":"mem-1","logged_on":"2026-08-30","flow":"light","exclude_from_processing":true}""")
    }
    @After fun cleanup() { release.complete(Unit); api.stop(); ActivePerson.memberId = null }
    private fun open(defaultPrivate: Boolean = true) {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun usage(familyId: String): UsageOut {
                release.await()
                return UsageOut(default_private = defaultPrivate)
            }
        })
        val vm = testViewModel(repo)
        compose.renderScreen { CycleScreen(vm, testSession(), currentDay = "2026-08-30") }
        compose.awaitText("Cycle tools")
        // "Symptoms" preselects nothing, so the flow chosen below is the only flow in the body.
        compose.onNodeWithText("Symptoms", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Light", substring = false).performScrollTo().performClick()
    }
    @Test fun newDayCannotSaveBeforePrivateDefaultArrives() {
        open()
        compose.onNodeWithText("Save day").performScrollTo().assertIsNotEnabled().tapEvenIfDisabled()
        Assert.assertFalse(api.requests.any { it == "POST $base/cycle-logs" })
        release.complete(Unit)
        compose.waitUntil(5000) { compose.onAllNodes(hasText("Save day") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Save day").performScrollTo().performClick()
        compose.waitUntil(5000) { api.requestBodies.any { it.first == "POST" && it.second == "$base/cycle-logs" } }
        val body = JsonParser.parseString(api.requestBodies.last { it.first == "POST" }.third).asJsonObject
        Assert.assertTrue(body["exclude_from_processing"].asBoolean)
        Assert.assertEquals("light", body["flow"].asString)
    }
    /** An "off" nobody chose is left out, so the server applies the setting as it is at save time. */
    @Test fun anOffNobodyChoseIsLeftToTheServer() {
        release.complete(Unit)
        open(defaultPrivate = false)
        compose.waitUntil(5000) { compose.onAllNodes(hasText("Save day") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithContentDescription("Keep this day private").assertIsOff()
        compose.onNodeWithText("Save day").performScrollTo().performClick()
        compose.waitUntil(5000) { api.requestBodies.any { it.first == "POST" && it.second == "$base/cycle-logs" } }
        val body = JsonParser.parseString(api.requestBodies.last { it.first == "POST" }.third).asJsonObject
        Assert.assertFalse(body.has("exclude_from_processing"))
    }
}
