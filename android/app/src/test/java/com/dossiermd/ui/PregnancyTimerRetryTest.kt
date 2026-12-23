package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.JsonParser
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class PregnancyTimerRetryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private var clock = Instant.parse("2026-08-30T12:00:00Z").toEpochMilli()
    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
        api.on("$base/pregnancies", """[{"id":"preg-1","member_id":"mem-1","last_period_date":"2026-03-12","started_on":"2026-03-12","active":true}]""")
        api.on("$base/pregnancy-logs", "[]")
        api.onMethod("$base/pregnancy-logs", "POST", "{}", 503)
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null }

    @Test fun kickFailureKeepsCountAndStoppedIntervalForRetry() = exerciseTimer(true)
    @Test fun contractionFailureKeepsStoppedIntervalForRetry() = exerciseTimer(false)
    @Test fun aRefusedKickSessionIsSentAgainAsItWasStopped() = exerciseTimer(true, refused = true)
    @Test fun aRefusedContractionIsSentAgainAsItWasStopped() = exerciseTimer(false, refused = true)
    @Test fun aRefusedKickSessionCanBeDiscarded() {
        api.onMethod("$base/pregnancy-logs", "POST", """{"detail":"Check the fictional session"}""", 422)
        val repo=api.repository()
        compose.renderScreen(heightDp=900) { PregnancyScreen(repo,testSession(),currentDay="2026-08-30",nowMillis={clock}) }
        compose.awaitText("Start & count first kick")
        compose.onNodeWithText("Start & count first kick").performScrollTo().performClick()
        compose.onNodeWithText("Finish & save").performScrollTo().performClick()
        compose.awaitText("Check the fictional session")
        compose.onNodeWithText("Discard session").performScrollTo().performClick()
        compose.awaitText("Start & count first kick")
        compose.onNodeWithText("Retry",substring=false).assertDoesNotExist()
        compose.onNodeWithText("Check the fictional session").assertDoesNotExist()
    }
    private fun exerciseTimer(kick: Boolean, refused: Boolean = false) {
        if(refused) api.onMethod("$base/pregnancy-logs", "POST", """{"detail":"Check the fictional session"}""", 422)
        val repo=api.repository()
        compose.renderScreen(heightDp=900, theme=if(kick) ThemeMode.LIGHT else ThemeMode.DARK,
            fontScale=if(kick) 1f else 2f) {
            PregnancyScreen(repo,testSession(),currentDay="2026-08-30",nowMillis={clock})
        }
        val start=if(kick) "Start & count first kick" else "Start a contraction"
        compose.awaitText(start)
        compose.onNodeWithText(start,substring=false).performScrollTo().assertIsDisplayed().performClick()
        if(kick) compose.onNodeWithText("Record a kick",substring=false).performScrollTo().performClick()
        val finish = compose.onNodeWithText(if(kick) "Finish & save" else "Stop",substring=false)
        finish.performScrollTo().assertIsDisplayed().assertIsEnabled()
        if(!refused) compose.capture(if(kick) "pregnancy-kick-actions" else "pregnancy-contraction-actions-large")
        clock += 60_000
        finish.performClick()
        compose.awaitText(if(refused) "Check the fictional session" else KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Retry",substring=false).performScrollTo()
        compose.onNodeWithText(if(kick) "kicks · 1:00" else "1:00",substring=false).assertExists()
        if(kick) compose.onNodeWithText("Record a kick",substring=false).assertIsNotEnabled()
        if(!refused) compose.capture(if(kick) "pregnancy-kick-save-failed" else "pregnancy-contraction-save-failed-large")
        // Time advancing after Stop must never alter the pending clinical interval.
        clock += 600_000
        // A landed create answers with its receipt (an id), never an empty object.
        api.onMethod("$base/pregnancy-logs", "POST", """{"id":"log-1"}""", 200, 1200)
        compose.onNodeWithText("Retry",substring=false).performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…").assertIsNotEnabled()
        compose.awaitText(start)
        val bodies=api.requestBodies.filter { it.first=="POST" && it.second=="$base/pregnancy-logs" }.map { it.third }
        Assert.assertEquals(2,bodies.size)
        Assert.assertEquals(bodies[0],bodies[1])
        val body=JsonParser.parseString(bodies[1]).asJsonObject
        Assert.assertEquals("preg-1",body["pregnancy_id"].asString)
        Assert.assertEquals(if(kick) "kick_session" else "contraction",body["kind"].asString)
        Assert.assertEquals("2026-08-30T12:00:00Z",body["started_at"].asString)
        Assert.assertEquals("2026-08-30T12:01:00Z",body["ended_at"].asString)
        if(kick) Assert.assertEquals(2,body["count"].asInt)
    }
}
