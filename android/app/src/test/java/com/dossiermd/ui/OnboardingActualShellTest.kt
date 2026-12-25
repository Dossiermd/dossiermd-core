package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.AppGson
import com.dossiermd.data.Me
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
        ActivePerson.memberId = null; PendingAdd.target = null; PendingNav.route = null
        OfflineState.markOnline()
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Robert","is_self":true}]""")
            .on("$base/notifications", "[]").on("$base/usage", "{}")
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
            .onMethod("$base/members", "POST", """{"id":"mem-2","display_name":"Anna"}""", 201)
            .onMethod("$base/records", "POST", """{"id":"r1","member_id":"mem-1","record_type":"condition","title":"Asthma"}""", 201)
    }
    @After fun teardown() { api.stop(); ActivePerson.memberId = null; OfflineState.markOnline() }

    private fun show(): MainViewModel {
        val vm = compose.loggedInTestViewModel(api.repository(), testSession(onboarding = emptyMap()).copy(me = me))
        compose.renderScreen { (vm.auth as? AuthState.LoggedIn)?.let { MainShell(vm, it, foregroundServices = false) } }
        return vm
    }
    private fun chooseUnits() {
        compose.awaitText("Measurement units")
        tap("Metric (kg, cm, °C)"); tap("Get started")
        compose.awaitText("Complete your profile")
    }
    private fun tap(text: String) = compose.onNode(hasText(text) and hasClickAction()).performScrollTo().performClick()

    @Test fun aWholeRunEndsOnTodayWithoutACrash() {
        show()
        chooseUnits()
        compose.onNodeWithText("Birth year").performScrollTo().performTextInput("1990")
        tap("Male"); tap("Save")
        compose.awaitText("Their name")
        compose.onNodeWithText("Their name").performScrollTo().performTextInput("Anna")
        tap("Mother"); tap("Save")
        compose.awaitText("What is it? (e.g. Asthma)")
        compose.onNodeWithText("What is it? (e.g. Asthma)").performScrollTo().performTextInput("Asthma")
        tap("Save")
        compose.awaitText("Log a measurement")
        tap("Skip step"); compose.awaitText("Upload a document")
        tap("Skip step"); compose.awaitText(GOAL_GATE_TITLE)
        for (goal in listOf("Manage a condition", "Track my family", "Store documents", "Track everyday health"))
            compose.onNodeWithText(goal).performScrollTo().performClick()
        tap("Next")
        for (step in listOf("Add a medication", "Add a lab result", "Add your close relatives", "Invite someone to join", "Upload more documents")) {
            compose.awaitText(step); compose.settleFakeApi(); tap("Skip step")
        }
        compose.settleFakeApi()
        while (compose.onAllNodesWithText("Skip step").fetchSemanticsNodes().isNotEmpty()) { compose.settleFakeApi(); tap("Skip step") }
        compose.awaitText("You're all set")
        tap("Finish")
        compose.waitUntilShowing(10_000) { me.onboarding["welcome"] == "done" }
        compose.settleFakeApi()
        compose.onNodeWithText("Welcome to DossierMD").assertDoesNotExist()
    }

    @Test fun savingInEveryStepEndsOnTodayWithoutACrash() {
        api.onMethod("$base/measurements", "POST", """{"id":"w1","member_id":"mem-1","metric_type":"weight","value":72.0,"unit":"kg","measured_at":"2026-09-07T10:00:00Z"}""", 201)
            .onMethod("$base/supplements", "POST", """{"id":"med-1","member_id":"mem-1","kind":"medication","name":"Tonic"}""", 201)
            .onMethod("$base/lab-panels", "POST", """{"id":"l1","member_id":"mem-1","panel_type":"custom","panel_name":"HbA1c","collected_on":"2026-09-07","results":[]}""", 201)
            .on("$base/nutrition-goal", """{"member_id":"mem-1"}""").on("$base/workout-goal", """{"member_id":"mem-1"}""")
            .on("$base/sleep-target", "{}")
        val vm = compose.loggedInTestViewModel(api.repository(), testSession(onboarding = emptyMap(), featureFlags = TEST_FEATURE_FLAGS + ("email_in" to true)).copy(me = me))
        compose.renderScreen { AppRootContent(vm, foregroundServices = false) }
        fun field(label: String, text: String) = compose.onNode(hasSetTextAction() and hasText(label, substring = true)).performScrollTo().performTextInput(text)
        fun at(step: String) { compose.awaitText(step); compose.settleFakeApi() }
        chooseUnits(); field("Birth year", "1990"); tap("Male"); tap("Save")
        at("Add a family member"); field("Their name", "Anna"); tap("Mother"); tap("Save")
        at("What is it? (e.g. Asthma)"); field("What is it?", "Asthma"); tap("Save")
        at("Log a measurement"); field("Value", "72"); tap("Save")
        at("Upload a document"); tap("Skip step"); at(GOAL_GATE_TITLE)
        for (goal in listOf("Manage a condition", "Track my family", "Store documents", "Track everyday health"))
            compose.onNodeWithText(goal).performScrollTo().performClick()
        tap("Next")
        at("Add a medication"); field("Medication", "Tonic"); tap("Add medication")
        at("Add a lab result"); field("Test name", "HbA1c"); field("Result", "6,2"); tap("Save result")
        at("Add your close relatives"); field("Their name", "Ben"); tap("Brother"); tap("Save"); compose.awaitText("Add another"); tap("Done")
        at("Invite someone to join"); tap("Skip step")
        at("Upload more documents"); tap("Skip step")
        compose.settleFakeApi()
        if (compose.onAllNodes(hasText("Set up your email-in address")).fetchSemanticsNodes().isNotEmpty()) tap("Skip step")
        at("Connect a device"); tap("Skip step")
        at("Set your targets"); field("Daily steps", "8000"); tap("Save")
        compose.settleFakeApi()
        if (compose.onAllNodes(hasText("Set your targets")).fetchSemanticsNodes().isNotEmpty()) { tap("Skip step"); compose.waitForIdle()
            if (compose.onAllNodes(hasText(DISCARD_TITLE)).fetchSemanticsNodes().isNotEmpty()) compose.onNodeWithText(DISCARD_CONFIRM).performClick() }
        at("You're all set"); tap("Finish")
        compose.waitUntilShowing(10_000) { me.onboarding["welcome"] == "done" }
        compose.settleFakeApi()
        compose.onNodeWithText("Welcome to DossierMD").assertDoesNotExist()
    }

    /** Signed in while the phone still thinks it is offline: the first reads answered "nothing" without asking. */
    @Test fun anAccountInUseIsNotSetUpAgainWhenItSignsInOnAFlakyConnection() {
        api.on("$base/records", """[{"id":"r1","member_id":"mem-1","record_type":"condition","title":"Asthma"}]""", bodyDelayMs = 1500)
        val vm = compose.loggedInTestViewModel(api.repository(), testSession(onboarding = emptyMap()).copy(me = me))
        OfflineState.markOffline(null)
        compose.renderScreen { (vm.auth as? AuthState.LoggedIn)?.let { MainShell(vm, it, foregroundServices = false) } }
        compose.settleFakeApi()
        compose.runOnIdle { OfflineState.markOnline() }
        repeat(20) {
            compose.waitForIdle()
            compose.onNodeWithText("Welcome to DossierMD").assertDoesNotExist()
            Thread.sleep(100)
        }
    }

    /** The copy saved on the phone is empty, but it does not reach back to this account's data. */
    @Test fun anEmptySavedCopyDoesNotSetUpAnAccountInUse() {
        val key = javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES")
        val repo = api.repository(com.dossiermd.data.offline.OfflineVault(tmp.root, { key }).also { it.setActiveScope("user-1", FAMILY_ID) })
        for (path in listOf("records", "documents", "supplements", "measurements")) api.on("$base/$path", "[]")
        kotlinx.coroutines.runBlocking {
            repo.api.members(FAMILY_ID); repo.api.records(FAMILY_ID, limit = 1); repo.api.documents(FAMILY_ID, ungrouped = true)
            repo.api.supplements(FAMILY_ID, includeInactive = true, kind = "medication"); repo.api.measurements(FAMILY_ID, "mem-1", limit = 1)
        }
        api.on("$base/measurements", """[{"id":"w1","member_id":"mem-1","metric_type":"weight","value":72.0,"unit":"kg","measured_at":"2024-09-07T10:00:00Z"}]""", bodyDelayMs = 1500)
        val vm = compose.loggedInTestViewModel(repo, testSession(onboarding = emptyMap(), featureFlags = TEST_FEATURE_FLAGS + ("documents" to false)).copy(me = me))
        OfflineState.markOffline(null)
        compose.renderScreen { (vm.auth as? AuthState.LoggedIn)?.let { MainShell(vm, it, foregroundServices = false) } }
        compose.settleFakeApi()
        compose.runOnIdle { OfflineState.markOnline() }
        repeat(20) {
            compose.waitForIdle()
            compose.onNodeWithText("Welcome to DossierMD").assertDoesNotExist()
            Thread.sleep(100)
        }
    }

    @Test fun theRecapOpensWhatWasSaved() {
        show()
        chooseUnits(); tap("Skip step"); compose.awaitText("Their name"); tap("Skip step")
        compose.awaitText("What is it? (e.g. Asthma)")
        compose.onNodeWithText("What is it? (e.g. Asthma)").performScrollTo().performTextInput("Asthma")
        tap("Save")
        compose.awaitText("Log a measurement"); tap("Skip step"); compose.awaitText("Upload a document"); tap("Skip step")
        compose.awaitText(GOAL_GATE_TITLE); tap("Next")
        compose.awaitText("You're all set")
        compose.onNodeWithContentDescription("Open Asthma").performScrollTo().performClick()
        compose.settleFakeApi()
        compose.onNodeWithText("Welcome to DossierMD").assertDoesNotExist()
    }
}
