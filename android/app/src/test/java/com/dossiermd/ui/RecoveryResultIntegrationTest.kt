package com.dossiermd.ui

import androidx.compose.runtime.*
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Only public test words; these fixtures contain no live recovery or account secrets. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk=[36], application=android.app.Application::class)
class RecoveryResultIntegrationTest {
    @get:Rule val compose=createComposeRule()
    private lateinit var api: FakeApi
    private val gson=Gson()
    private val path="units/$FAMILY_ID/recovery-phrase"
    private val words="harbour lantern gravel mellow cinder poplar tandem orchid kestrel vellum sorrel quartz apple bronze copper delta ember forest garden hazel island juniper kettle zebra"
    @Before fun setup() { api=FakeApi() }
    @After fun close() { api.stop() }
    private fun reissue(theme: ThemeMode, large: Boolean, capture: String) {
        api.on(path,gson.toJson(RecoveryReissueOut(words)),bodyDelayMs=1000)
        val repo=api.repository()
        var open by mutableStateOf(true)
        var dismissed=0
        compose.renderScreen(theme=theme,fontScale=if(large) 2f else 1f) {
            if(open) ReissueRecoveryDialog(repo,FAMILY_ID) { dismissed++; open=false }
        }
        compose.onNodeWithText("Current password").performTextInput("fixture-password")
        compose.onNodeWithText("Reissue",substring=false).performClick()
        compose.onNodeWithText("Working…").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Cancel").assertIsNotEnabled().tapEvenIfDisabled()
        Assert.assertEquals(0,dismissed)
        compose.awaitText("Save your recovery phrase")
        compose.onNodeWithText("Current password").assertDoesNotExist()
        compose.onNodeWithText("Cancel").assertDoesNotExist()
        compose.onNodeWithText("Show me later").assertDoesNotExist()
        compose.onNodeWithText("harbour").assertExists()
        compose.captureDialog(capture)
        compose.onNodeWithText("zebra").performScrollTo().assertIsDisplayed()
        compose.captureDialog("$capture-last-words")
        Assert.assertEquals(1,api.requests.count { it=="POST $path" })
        val body=api.requestBodies.single { it.first=="POST" && it.second==path }.third
        Assert.assertEquals("fixture-password",gson.fromJson(body,RecoveryReissueRequest::class.java).password)
        compose.onNodeWithText("I've written it down").performClick()
        compose.waitUntil(3000) { dismissed==1 }
        compose.onNodeWithText("zebra").assertDoesNotExist()
    }
    @Test fun reissuedPhraseUsesTheStandaloneV3RecoveryHierarchy() {
        api.on(path, gson.toJson(RecoveryReissueOut(words)))
        val repo = api.repository()
        compose.renderScreen { ReissueRecoveryDialog(repo, FAMILY_ID) {} }

        compose.onNodeWithText("Current password").performTextInput("fixture-password")
        compose.onNodeWithText("Reissue", substring = false).performClick()
        compose.awaitText("Save your recovery phrase")

        compose.onNodeWithText("Your new recovery phrase").assertDoesNotExist()
        compose.onNodeWithText("If you forget your password and have no other signed-in device, you need this phrase to reset it", substring = true).assertExists()
        compose.onNodeWithText("email you a reset", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Write it on paper and keep it somewhere safe.", substring = true).assertExists()
        compose.onNodeWithText("What is this, technically?", substring = true).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("I've written it down", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Show me later").assertDoesNotExist()
    }

    @Test fun onlySomeoneWithTheirOwnServerReadsAboutBackupsAndNewServers() {
        val before = ApiEnvironment.current
        try {
            for ((env, shown) in listOf(ApiEnv.PROD_EU to false, ApiEnv.CUSTOM to true)) {
                if (env == ApiEnv.CUSTOM) ApiEnvironment.setCustom("https://health.example.org/api/") else ApiEnvironment.set(env)
                Assert.assertEquals(shown, recoveryPhraseIntro(24).contains("from a backup or onto a new server"))
                Assert.assertTrue(recoveryPhraseIntro(24).contains("you need this phrase to reset it and keep your records."))
            }
        } finally {
            ApiEnvironment.set(before)
        }
    }

    @Test fun reissueLightWaitsForResultThenAcknowledgesOnce() = reissue(ThemeMode.LIGHT,false,"recovery-result-light")
    @Test fun reissueDarkWaitsForResultThenAcknowledgesOnce() = reissue(ThemeMode.DARK,false,"recovery-result-dark")
    @Test fun reissueEnlargedKeepsEveryWordAndFooterReachable() = reissue(ThemeMode.DARK,true,"recovery-result-large")
    @Test fun failedReissueRetainsPasswordAndRetriesWithoutDismissal() {
        api.on(path,"{}",statusCode=400)
        val repo=api.repository(); var dismissed=0
        compose.renderScreen { ReissueRecoveryDialog(repo,FAMILY_ID) { dismissed++ } }
        compose.onNodeWithText("Current password").performTextInput("fixture-password")
        compose.onNodeWithText("Reissue",substring=false).performClick()
        compose.awaitText("Couldn't reissue")
        compose.onNodeWithText("Reissue",substring=false).assertIsEnabled()
        Assert.assertEquals(0,dismissed)
        api.on(path,gson.toJson(RecoveryReissueOut(words)))
        compose.onNodeWithText("Reissue",substring=false).performClick()
        compose.awaitText("Save your recovery phrase")
        val requests=api.requestBodies.filter { it.first=="POST" && it.second==path }
        Assert.assertEquals(2,requests.size); Assert.assertEquals(requests[0].third,requests[1].third)
    }
    private val movePath="families/$FAMILY_ID/members/mem-1/move-out"
    private fun renderMoveOut(shown: () -> Boolean = { true }, onDismiss: () -> Unit = {}, onMovedOut: () -> Unit = {}): MainViewModel {
        api.on("me", "{}", statusCode = 503)
        val vm=compose.loggedInTestViewModel(api.repository())
        compose.renderScreen {
            if(shown()) MoveOutDialog(vm,FAMILY_ID,"mem-1","Robert Ellison",onDismiss,onMovedOut)
            LeaveFamilyResultHost(vm)
        }
        compose.onNodeWithText("Your password").performTextInput("correct horse") // the re-auth password
        return vm
    }
    @Test fun moveOutReusesActualRecoveryResultAndAcknowledgesAfterSaving() {
        api.on(movePath,gson.toJson(MoveOutResult("new-family",words,connection_id="c1")),bodyDelayMs=1000)
        var open by mutableStateOf(true); var moved=0
        val vm=renderMoveOut({ open },{ open=false },{ moved++ })
        compose.onNodeWithText("Move out",substring=false).performClick()
        compose.onNodeWithText("Cancel").assertIsNotEnabled().tapEvenIfDisabled()
        compose.awaitText(MOVED_OUT_TITLE)
        Assert.assertFalse(open); Assert.assertEquals(0,moved)
        compose.onNodeWithText(MOVED_OUT_BODY).assertExists()
        compose.onNodeWithText(BRIDGE_REQUEST_SENT).assertExists()
        compose.waitUntil(20_000) { // The retries wait on the paused Main clock.
            org.robolectric.shadows.ShadowLooper.idleMainLooper(50, java.util.concurrent.TimeUnit.MILLISECONDS)
            vm.leaveSessionRefreshFailed
        }
        compose.captureDialog("move-out-recovery-result")
        compose.onNodeWithText("zebra").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("I've written it down").performClick()
        Assert.assertEquals(1,moved); Assert.assertNull(vm.acceptedLeave)
        Assert.assertEquals(1,api.requests.count { it=="POST $movePath" })
    }
    // The person screen drops the form as soon as the moved person is read again.
    @Test fun aMoveOutPhraseIsShownEvenWhenItsFormIsAlreadyGone() {
        api.on(movePath,gson.toJson(MoveOutResult("new-family",words)),bodyDelayMs=1000)
        var open by mutableStateOf(true)
        renderMoveOut({ open })
        compose.onNodeWithText("Move out",substring=false).performClick()
        compose.waitForSessionCondition { api.requests.any { it=="POST $movePath" } }
        compose.runOnIdle { open=false }
        compose.onNodeWithText("Your password").assertDoesNotExist()
        compose.waitForSessionCondition(10_000) { compose.onAllNodesWithText("zebra").fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(BRIDGE_REQUEST_SENT).assertDoesNotExist()
    }
    @Test fun aLostMoveOutAnswerIsSaidEvenWhenItsFormIsAlreadyGone() {
        api.on(movePath,"{}",statusCode=503,bodyDelayMs=1000)
        var open by mutableStateOf(true)
        val vm=renderMoveOut({ open })
        compose.onNodeWithText("Move out",substring=false).performClick()
        compose.waitForSessionCondition { api.requests.any { it=="POST $movePath" } }
        compose.runOnIdle { open=false }
        compose.waitForSessionCondition(10_000) { compose.onAllNodesWithText(MOVE_OUT_UNCONFIRMED).fetchSemanticsNodes().isNotEmpty() }
        Assert.assertEquals("the account is read when the notice is dismissed",0,api.requests.count { it=="GET me" })
        compose.onNodeWithText("Done").performClick()
        Assert.assertNull(vm.acceptedLeave)
        compose.waitForSessionCondition { api.requests.any { it=="GET me" } }
    }
}
