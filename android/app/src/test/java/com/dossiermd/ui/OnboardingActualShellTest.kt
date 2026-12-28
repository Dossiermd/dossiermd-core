package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.AppGson
import com.dossiermd.data.Me
import com.dossiermd.data.offline.VaultDatasets
import okhttp3.mockwebserver.MockResponse
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** The first-run setup in the real shell, over a server that remembers what setup saved. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class OnboardingActualShellTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = org.junit.rules.TemporaryFolder()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    @Volatile private var me: Me = testSession(onboarding = emptyMap()).me.copy(disclaimer_acknowledged_at = "2026-09-08T08:00:00Z", unit_system = null)
    private fun json(body: String, code: Int = 200) = MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

    @Before fun setup() {
        WelcomeWizard.close(); ActivePerson.memberId = null; PendingAdd.target = null; PendingNav.route = null
        OfflineState.markOnline()
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Robert","is_self":true}]""")
            .on("$base/notifications", "[]").on("$base/usage", "{}")
            .on("$base/sleep-entries", "[]").on("$base/nutrition-goal", """{"member_id":"mem-1"}""").on("$base/cycle-preference", """{"member_id":"mem-1"}""")
            .on("$base/supplement-catalog", "[]").on("$base/lab-catalog", """{"analytes":[]}""")
            .onMethodResponse("me", "GET") { json(AppGson.toJson(me)) }
            .onMethodResponse("me", "PATCH") { request ->
                val patch = com.google.gson.JsonParser.parseString(request.body.clone().readUtf8()).asJsonObject
                patch["unit_system"]?.let { me = me.copy(unit_system = it.asString) }
                patch["goals"]?.let { g -> me = me.copy(goals = g.asJsonArray.map { it.asString }) }
                patch["onboarding"]?.let { o -> me = me.copy(onboarding = me.onboarding + o.asJsonObject.entrySet().associate { it.key to it.value.asString }) }
                json(AppGson.toJson(me))
            }
            .onMethodResponse("$base/members/mem-1", "PATCH") {
                val saved = """{"id":"mem-1","display_name":"Robert","is_self":true,"birth_year":1990,"sex":"male"}"""
                api.on("$base/members", "[$saved]"); json(saved)
            }
    }
    @After fun teardown() { api.stop(); WelcomeWizard.close(); ActivePerson.memberId = null; OfflineState.markOnline() }

    private fun show(featureFlags: Map<String, Boolean> = TEST_FEATURE_FLAGS): MainViewModel {
        val vm = compose.loggedInTestViewModel(api.repository(), testSession(onboarding = emptyMap(), featureFlags = featureFlags).copy(me = me))
        compose.renderScreen { AppRootContent(vm, foregroundServices = false) }
        return vm
    }
    private fun tap(text: String) = compose.onNode(hasText(text) and hasClickAction()).performClick()
    private fun row(text: String) = compose.onNode(hasText(text) and hasClickAction()).performScrollTo()
    private fun patches(path: String) = api.requestBodies.filter { it.first == "PATCH" && it.second == path }.map { it.third }
    private fun neverAsked() = repeat(20) {
        compose.waitForIdle()
        compose.onNodeWithText(UNITS_QUESTION).assertDoesNotExist()
        Thread.sleep(50)
    }

    @Test fun threeQuestionsThenTodayWithTheStepsThatFit() {
        show()
        compose.awaitText(UNITS_QUESTION)
        compose.onNodeWithText("Continue").assertIsNotEnabled()
        tap("Metric"); compose.capture("setup-1-units"); tap("Continue")
        compose.awaitText("About you")
        compose.onNodeWithText("Birth year").performTextInput("1990")
        tap("Male"); compose.capture("setup-2-about-you"); tap("Continue")
        compose.awaitText("What brings you here?")
        tap("Manage a condition"); tap("Store documents"); compose.capture("setup-3-goals"); tap("Open DossierMD")
        compose.awaitText("Good first steps")
        compose.onNodeWithText("0 of 4 done").assertExists()
        for (step in listOf("Add a medicine", "Add a lab result", "Upload a document", "Log a reading")) row(step).assertExists()
        // The card alone: the page around it shows today's date.
        compose.captureTagged("first-steps", "setup-4-first-steps")
        Assert.assertEquals(listOf("condition", "documents"), me.goals)
        Assert.assertEquals(mapOf(FIRST_STEPS_KEY to "done", "welcome" to "done"), me.onboarding)
        val profile = patches("$base/members/mem-1").single()
        Assert.assertTrue(profile, profile.contains("\"birth_year\":1990") && profile.contains("\"sex\":\"male\""))
    }

    @Test fun onlyTheUnitsAreRequired() {
        show()
        compose.awaitText(UNITS_QUESTION)
        compose.onNodeWithContentDescription("Back").assertDoesNotExist()
        compose.onNodeWithText("Sign out").assertExists()
        tap("Imperial"); tap("Continue")
        compose.awaitText("About you"); tap("Skip")
        compose.awaitText("What brings you here?"); tap("Open DossierMD")
        compose.awaitText("Good first steps")
        Assert.assertEquals("imperial", me.unit_system)
        Assert.assertTrue(patches("$base/members/mem-1").isEmpty())
    }

    @Test fun aFailedSaveStaysOnItsPageAndKeepsTheAnswers() {
        show()
        compose.awaitText(UNITS_QUESTION); tap("Metric"); tap("Continue")
        compose.awaitText("About you")
        api.onMethodResponse("$base/members/mem-1", "PATCH") { json("{}", 503) }
        compose.onNodeWithText("Birth year").performTextInput("1985"); tap("Continue")
        compose.awaitText("Couldn't save. Try again, or skip this for now.")
        compose.onNodeWithText("1985").assertExists()
        tap("Skip"); compose.awaitText("What brings you here?")
        api.onMethodResponse("me", "PATCH") { json("{}", 503) }; tap("Store documents"); tap("Open DossierMD")
        compose.awaitText("Couldn't save your choices.")
        compose.onNodeWithText("Store documents").assertIsOn()
        tap("Open without saving")
        compose.awaitText("Good first steps")
    }

    @Test fun aFirstStepOpensTheAppsOwnForm() {
        me = me.copy(unit_system = "metric", goals = listOf("condition"), onboarding = mapOf("welcome" to "done", FIRST_STEPS_KEY to "done"))
        show()
        compose.awaitText("Good first steps"); row("Add a lab result").performClick()
        compose.awaitText("Add lab panel"); compose.settleFakeApi()
        compose.waitUntilShowing(10_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isNotEmpty() }
    }

    @Test fun whatTheAccountHoldsLeavesTheListAndHidingItLasts() {
        me = me.copy(unit_system = "metric", goals = listOf("condition"), onboarding = mapOf("welcome" to "done", FIRST_STEPS_KEY to "done"))
        api.on("$base/documents", """[{"id":"d1","member_id":"mem-1","filename":"letter.pdf","content_type":"application/pdf","document_type":"other","size_bytes":15,"linked_record_ids":[],"tags":[]}]""")
        show()
        compose.awaitText("1 of 4 done")
        compose.onNodeWithText("Upload a document").assertDoesNotExist()
        row("Hide this list").performClick()
        compose.waitUntilShowing(10_000) { me.onboarding[FIRST_STEPS_KEY] == "skipped" }
        compose.waitUntilShowing(10_000) { compose.onAllNodesWithText("Good first steps").fetchSemanticsNodes().isEmpty() }
    }

    @Test fun anAccountThatHasItsUnitsIsNeverSetUpAgain() {
        me = me.copy(unit_system = "metric")
        show(); compose.settleFakeApi(); neverAsked()
        compose.onNodeWithText("Good first steps").assertDoesNotExist()
    }

    @Test fun setupOpenedAgainShowsWhatIsStoredAndBackLeavesIt() {
        me = me.copy(unit_system = "imperial", goals = listOf("documents"), onboarding = mapOf("welcome" to "done"))
        show(); compose.settleFakeApi()
        compose.runOnIdle { WelcomeWizard.open(me) }
        compose.awaitText(UNITS_QUESTION)
        compose.onNodeWithText("Imperial").assertIsSelected()
        compose.onNodeWithText("Sign out").assertDoesNotExist()
        tap("Continue"); compose.awaitText("About you")
        // The same units again leave a temperature unit chosen in Settings alone.
        Assert.assertFalse(patches("me").single(), patches("me").single().contains("temperature_unit"))
        tap("Skip")
        compose.awaitText("What brings you here?")
        compose.onNodeWithText("Store documents").assertIsOn()
        repeat(3) { compose.onNodeWithContentDescription("Back").performClick(); compose.waitForIdle() }
        compose.onNodeWithText(UNITS_QUESTION).assertDoesNotExist()
        Assert.assertEquals("done", me.onboarding["welcome"])
    }

    @Test fun goingBackShowsTheSavedYearAndAClearedOneIsSentAsNull() {
        me = me.copy(unit_system = "metric")
        show(); compose.settleFakeApi()
        compose.runOnIdle { WelcomeWizard.open(me) }
        compose.awaitText(UNITS_QUESTION); tap("Continue"); compose.awaitText("About you")
        compose.onNodeWithText("Birth year").performTextInput("1990"); tap("Continue")
        compose.awaitText("What brings you here?"); compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("1990")
        compose.onNodeWithText("1990").performTextClearance(); tap("Continue")
        compose.awaitText("What brings you here?")
        val sent = patches("$base/members/mem-1").last()
        Assert.assertTrue(sent, sent.contains("\"birth_year\":null"))
    }

    @Test fun aFullDateOfBirthIsNotAskedForAgain() {
        me = me.copy(unit_system = "metric")
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert","is_self":true,"birth_date":"1980-05-01","birth_year":1980}]""")
        show(); compose.settleFakeApi()
        compose.runOnIdle { WelcomeWizard.open(me) }
        compose.awaitText(UNITS_QUESTION); tap("Continue"); compose.awaitText("About you"); compose.settleFakeApi()
        compose.onNodeWithText("Birth year").assertDoesNotExist()
    }

    @Test fun setupIsNeverDueForSomeoneWhoCanOnlyView() {
        Assert.assertTrue(WelcomeWizard.mayBeDue(testSession(onboarding = emptyMap()).copy(me = me)))
        Assert.assertFalse(WelcomeWizard.mayBeDue(testSession(role = "viewer", onboarding = emptyMap()).copy(me = me)))
    }

    @Test fun aStepOpensItsPageForALoginWithoutItsOwnPerson() {
        val session = testSession(selfMemberId = null)
        for (step in FIRST_STEP_COPY.keys - "device") Assert.assertNotNull(step, firstStepTarget(session, step))
    }

    @Test fun turningThePhoneKeepsThePageAndTheAnswers() {
        me = me.copy(unit_system = "metric")
        val vm = compose.loggedInTestViewModel(api.repository(), testSession(onboarding = emptyMap()).copy(me = me))
        val restoration = StateRestorationTester(compose)
        restoration.setContent { com.dossiermd.ui.theme.DossierMDTheme { (vm.auth as? AuthState.LoggedIn)?.let { WelcomeSetup(vm, it.session) } } }
        compose.awaitText(UNITS_QUESTION); tap("Continue"); compose.awaitText("About you")
        compose.onNodeWithText("Birth year").performTextInput("1985")
        restoration.emulateSavedInstanceStateRestore()
        compose.awaitText("About you")
        compose.onNodeWithText("1985").assertExists()
    }

    @Test fun answersRestoredAfterTheAppWasClosedAreNotShownToTheNextAccount() {
        me = me.copy(unit_system = "metric")
        val vm = compose.loggedInTestViewModel(api.repository(), testSession(onboarding = emptyMap()).copy(me = me))
        var account by mutableStateOf(me.id)
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            com.dossiermd.ui.theme.DossierMDTheme { (vm.auth as? AuthState.LoggedIn)?.let { WelcomeSetup(vm, it.session.copy(me = it.session.me.copy(id = account))) } }
        }
        compose.awaitText(UNITS_QUESTION); tap("Continue"); compose.awaitText("About you")
        compose.onNodeWithText("Birth year").performTextInput("1985")
        account = "someone-else"
        restoration.emulateSavedInstanceStateRestore()
        compose.awaitText(UNITS_QUESTION)
        compose.onNodeWithText("1985").assertDoesNotExist()
    }

    /** Signed in while the phone still thinks it is offline: the first reads answered "nothing" without asking. */
    @Test fun anAccountInUseIsNotSetUpAgainWhenItSignsInOnAFlakyConnection() {
        api.on("$base/records", """[{"id":"r1","member_id":"mem-1","record_type":"condition","title":"Asthma"}]""", bodyDelayMs = 1500)
        val vm = compose.loggedInTestViewModel(api.repository(), testSession(onboarding = emptyMap()).copy(me = me))
        OfflineState.markOffline(null)
        compose.renderScreen { AppRootContent(vm, foregroundServices = false) }
        compose.settleFakeApi()
        compose.runOnIdle { OfflineState.markOnline() }
        neverAsked()
    }

    /** The copy saved on the phone is empty, but it does not reach back to this account's data. */
    @Test fun anEmptySavedCopyDoesNotSetUpAnAccountInUse() {
        val key = javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES")
        val vault = com.dossiermd.data.offline.OfflineVault(tmp.root, { key })
        val repo = api.repository(vault)
        api.on("$base/measurements", """[{"id":"w1","member_id":"mem-1","metric_type":"weight","value":72.0,"unit":"kg","measured_at":"2024-09-07T10:00:00Z"}]""", bodyDelayMs = 1500)
        val vm = compose.loggedInTestViewModel(repo, testSession(onboarding = emptyMap(), featureFlags = TEST_FEATURE_FLAGS + ("documents" to false)).copy(me = me))
        vault.setActiveScope(me.id, FAMILY_ID)
        vault.write(me.id, FAMILY_ID, VaultDatasets.MEMBERS, """[{"id":"mem-1","display_name":"Robert","is_self":true}]""")
        vault.write(me.id, FAMILY_ID, VaultDatasets.RECORDS, """{"rows":[],"complete":true}""")
        for (dataset in listOf(VaultDatasets.SUPPLEMENTS, VaultDatasets.MEASUREMENTS)) vault.write(me.id, FAMILY_ID, dataset, "[]")
        OfflineState.markOffline(null)
        compose.renderScreen { AppRootContent(vm, foregroundServices = false) }
        compose.settleFakeApi()
        compose.runOnIdle { OfflineState.markOnline() }
        neverAsked()
    }
}

private const val UNITS_QUESTION = "Which units do you use? You can change this later."
