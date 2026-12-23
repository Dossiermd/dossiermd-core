package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.junit4.StateRestorationTester
import com.dossiermd.data.*
import com.google.gson.Gson
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class NavigationWorkflowRegressionTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    private val members = """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},{"id":"mem-2","display_name":"Maya Ellison"}]"""
    private val notification = NotificationOut("survey", member_id = "mem-2", event_type = "assessment",
        questionnaire_key = "phq9", title = "Retake PHQ-9", read = true)

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"; PendingAdd.target = null; PendingNav.route = null
        // One upcoming appointment each, so Today's Coming up card — and its Calendar action — is
        // there for whichever person is selected.
        api = FakeApi().on("$base/members", members).on("$base/notifications", "[]")
            .on("$base/events", EVENTS).on("$base/assessments", "[]").on("$base/usage", "{}")
        val definition = QuestionnaireDefOut("phq9", "Test questionnaire", "PHQ-9", "mental_health",
            "Symptoms", "Choose one answer.", disclaimer = "Screening aid", citation = "PHQ-9", max_score = 3,
            bands = listOf(QuestionnaireBandOut(0, 3, "Example band", "none")),
            questions = listOf(QuestionnaireQuestionOut("q9", "One question", listOf(QuestionnaireOptionOut("Selected answer", 3)))))
        api.on("$base/questionnaire-catalog", gson.toJson(QuestionnaireCatalogOut(listOf(definition),
            CrisisResourcesOut("GB", emptyList(), "https://example.test/help", "Call emergency services."))), bodyDelayMs = 500)
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null; PendingAdd.target = null; PendingNav.route = null }
    private fun render(initial: String = "home", session: Session = testSession()) {
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            MainShell(vm, AuthState.LoggedIn(session), foregroundServices = false, initialDestination = initial,
                homeToday = { java.time.LocalDate.of(2026, 9, 7) })
        }
    }
    private fun tab(label: String) = compose.onNode((hasText(label) or hasContentDescription(label)) and isSelectable())
    /** Today's Coming up card action — the calendar door Home's "Nothing scheduled" card used to be. */
    private fun calendarAction() = compose.onNode(hasText("Calendar", substring = false) and hasClickAction())
    private fun awaitToday() {
        compose.waitUntil(20_000) {
            compose.onAllNodes(hasText("Calendar", substring = false) and hasClickAction()).fetchSemanticsNodes().isNotEmpty()
        }
    }
    private fun todayRoundTrip(initial: String) {
        render(initial)
        if (initial != "home") { compose.waitForIdle(); tab("Today").performClick() }
        awaitToday()
        calendarAction().performScrollTo().performClick()
        compose.awaitText("Calendar options")
        tab("Records").performClick()
        compose.awaitText("Profile & emergency info")
        tab("Today").performClick()
        awaitToday()
        tab("Today").assertIsSelected()
        compose.onNodeWithText("Calendar options").assertDoesNotExist()
    }
    @Test fun todayTabDropsCalendarChildFromTodayStart() = todayRoundTrip("home")
    @Test fun todayTabDropsCalendarChildFromMeStart() = todayRoundTrip("me")

    @Test fun eventQuickAddOpensForSelectedPersonAndDoesNotReopenAfterCancel() {
        ActivePerson.memberId = "mem-2"
        render()
        awaitToday()
        compose.onNodeWithContentDescription("Add something").performClick()
        compose.awaitText("Event")
        compose.onNodeWithText("Event").performClick()
        compose.awaitText("Add event")
        compose.onNode(hasText("Maya Ellison") and hasAnyAncestor(isDialog())).assertExists()
        Assert.assertNull(PendingAdd.target)
        compose.onNodeWithContentDescription("Close").performClick()
        tab("Today").performClick()
        awaitToday()
        calendarAction().performScrollTo().performClick()
        compose.awaitText("Calendar options")
        compose.onAllNodes(isDialog()).assertCountEquals(0)
    }

    @Test fun eventIntentWaitsForRosterThenOpensOnceForSelectedPerson() {
        ActivePerson.memberId = "mem-2"
        PendingAdd.target = "event"
        api.on("$base/members", members, bodyDelayMs = 800)
        val repo = api.repository()
        compose.renderScreen { CalendarScreen(repo, testSession(), {}) }
        compose.onNodeWithText("Add event", substring = false).assertDoesNotExist()
        compose.awaitText("Add event")
        compose.onNode(hasText("Maya Ellison") and hasAnyAncestor(isDialog())).assertExists()
        Assert.assertNull(PendingAdd.target)
    }

    @Test fun filteredCalendarAddUsesFilterRatherThanActivePerson() {
        val repo = api.repository()
        compose.renderScreen { CalendarScreen(repo, testSession(), {}, preselectMemberId = "mem-2") }
        compose.awaitText("Calendar options")
        compose.settleFakeApi() // the roster, which names the person in the form
        compose.onNodeWithText("Add an event", substring = false).performClick()
        compose.onNode(hasText("Maya Ellison") and hasAnyAncestor(isDialog())).assertExists()
    }

    @Test fun calendarQuickAddUsesSelectedPersonThenOrdinaryAddUsesFilter() {
        ActivePerson.memberId = "mem-2"
        PendingAdd.target = "event"
        val repo = api.repository()
        compose.renderScreen { CalendarScreen(repo, testSession(), {}, preselectMemberId = "mem-1") }
        compose.awaitText("Add event")
        compose.onNode(hasText("Maya Ellison") and hasAnyAncestor(isDialog())).assertExists()
        compose.onNodeWithContentDescription("Close").performClick()
        compose.onNodeWithText("Add an event", substring = false).performClick()
        compose.onNode(hasText("Robert Ellison") and hasAnyAncestor(isDialog())).assertExists()
        Assert.assertNull(PendingAdd.target)
    }

    @Test fun scopedVaultDestinationsRemainAvailableOffline() {
        for (route in listOf("sleep/{memberId}?log={log}", "calendar/{memberId}?event={eventId}", "documents/{memberId}")) {
            Assert.assertTrue(route, offlineRouteAvailable(route))
        }
    }

    @Test fun viewerConsumesEventIntentWithoutOpeningEditor() {
        PendingAdd.target = "event"
        val repo = api.repository()
        compose.renderScreen { CalendarScreen(repo, testSession(role = "viewer"), {}) }
        compose.awaitText("Calendar options")
        compose.onNodeWithText("Add event", substring = false).assertDoesNotExist()
        Assert.assertNull(PendingAdd.target)
    }

    @Test fun sleepQuickAddReplacesPersonAndTargetsSelectedMember() {
        var picked: Pair<String, String>? = null
        compose.renderScreen { QuickAddSheet(testSession(), {}, { route, key -> picked = route to key }, null, "mem-2", "Maya Ellison") }
        compose.onNodeWithText("Log sleep").performClick()
        Assert.assertEquals("sleep/mem-2" to "sleep", picked)
        // "Person" used to be absent from this sheet — the drawings' seventh target had been
        // dropped. It is a card again, and it is a route
        // to the tree's add form rather than an in-sheet person picker, which is what this case
        // was really guarding.
        compose.onNodeWithText("Person", substring = false).assertExists()
        Assert.assertEquals(
            "family-tree",
            quickAddTargets(testSession(), "mem-2").single { it.key == "person" }.route,
        )
        Assert.assertFalse(quickAddTargets(testSession().copy(featureFlags = mapOf("sleep" to false)), "mem-2").any { it.key == "sleep" })
        Assert.assertTrue(quickAddTargets(testSession(), null).isEmpty())
    }

    @Test fun systemAssessmentOpensRequestedQuestionnaireForOtherPersonAfterCatalogLoads() {
        render()
        awaitToday()
        compose.runOnIdle { PendingNav.route = "assessments/mem-2?take=phq9" }
        saveAssessmentForMaya()
    }
    @Test fun inAppAssessmentOpensRequestedQuestionnaireForOtherPerson() {
        api.on("$base/notifications", gson.toJson(listOf(notification)))
        render("notifications")
        compose.awaitText("Retake PHQ-9")
        compose.onNodeWithText("Retake PHQ-9").performClick()
        saveAssessmentForMaya()
    }
    @Test fun repeatedSystemTapOpensAgainWithoutSaving() {
        render()
        awaitToday()
        fun deliver() { compose.runOnIdle { PendingNav.route = "assessments/mem-2?take=phq9" }; compose.awaitText("Selected answer") }
        deliver()
        compose.onNodeWithText("Cancel", substring = false).performClick()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        deliver()
        compose.onNodeWithText("Cancel", substring = false).performClick()
        tab("Records").performClick()
        compose.awaitText("Profile & emergency info")
        tab("Track").performClick()
        compose.waitForIdle()
        compose.onNodeWithText("Selected answer").assertDoesNotExist()
        Assert.assertTrue(api.requests.none { it.startsWith("POST ") })
    }
    @Test fun cancelledQuestionnaireDoesNotReopenAfterStateRestoration() {
        val restoration = StateRestorationTester(compose)
        val repo = api.repository()
        restoration.setContent {
            com.dossiermd.ui.theme.DossierMDTheme {
                AssessmentsScreen(repo, testSession(), preselectMemberId = "mem-2", initialTakeKey = "phq9")
            }
        }
        compose.awaitText("Selected answer")
        compose.onNodeWithText("Cancel", substring = false).performClick()
        restoration.emulateSavedInstanceStateRestore()
        compose.awaitText("No assessments yet")
        compose.onNodeWithText("Selected answer").assertDoesNotExist()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
    }
    @Test fun unknownPersonCannotFallBackToActivePerson() {
        render("assessments/unknown?take=phq9")
        compose.awaitText("Assessments are unavailable for this person.")
        compose.onNodeWithText("Selected answer").assertDoesNotExist()
        Assert.assertFalse(api.requests.any { it.contains("questionnaire-catalog") || it.contains("/assessments") })
    }
    @Test fun unknownQuestionnaireDoesNotOpenAReplacementPicker() {
        render("assessments/mem-2?take=unknown")
        compose.awaitText("No assessments yet")
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        Assert.assertTrue(api.requests.none { it.startsWith("POST ") })
    }
    @Test fun viewerCannotOpenAssessmentEditorFromSystemRoute() {
        render("assessments/mem-2?take=phq9", testSession(role = "viewer"))
        compose.awaitText("No assessments yet")
        compose.onNodeWithText("Selected answer").assertDoesNotExist()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
    }
    @Test fun disabledAssessmentsDoNotFetchQuestionnaireFromSystemRoute() {
        render("assessments/mem-2?take=phq9", testSession().copy(featureFlags = mapOf("assessments" to false)))
        awaitToday()
        Assert.assertFalse(api.requests.any { it.contains("questionnaire-catalog") || it.contains("/assessments") })
    }
    private companion object {
        val EVENTS = """[
          {"id":"e-1","member_id":"mem-1","event_type":"appointment","scheduled_for":"2026-09-12","status":"scheduled","title":"Cardiology follow-up"},
          {"id":"e-2","member_id":"mem-2","event_type":"appointment","scheduled_for":"2026-09-14","status":"scheduled","title":"Maya's dentist"}]"""
    }
    private fun saveAssessmentForMaya() {
        compose.awaitText("Selected answer")
        Assert.assertTrue(api.requests.none { it.startsWith("POST ") })
        api.onMethod("$base/assessments", "POST", """{"id":"saved-assessment","member_id":"mem-2","questionnaire_key":"phq9","taken_on":"2026-10-16","answers":{"q9":3},"score":3,"max_score":3,"flags":[],"created_at":"2026-10-16T12:00:00Z"}""", 200)
        compose.onNodeWithText("Selected answer").performClick()
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText("Track PHQ-9 over time?")
        val payload = api.requestBodies.single { it.first == "POST" && it.second == "$base/assessments" }.third
        Assert.assertEquals("mem-2", gson.fromJson(payload, AssessmentCreate::class.java).member_id)
    }
    @Test fun trackCustomBucketOpensTheMatchingUnitInTheRealShell() {
        api.on("$base/metric-ranges","[]")
        api.on("$base/measurements/daily", """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[
            {"member_id":"mem-1","metric_type":"other","custom_metric":"hydration","day":"2026-09-05","grain":"day","count":1,"mean":500,"min":500,"max":500,"first":500,"last":500,"total":500,"unit":"ml","mixed_units":false},
            {"member_id":"mem-1","metric_type":"other","custom_metric":"hydration","day":"2026-09-06","grain":"day","count":1,"mean":0.5,"min":0.5,"max":0.5,"first":0.5,"last":0.5,"total":0.5,"unit":"l","mixed_units":false}
        ]}""")
        val rows=listOf(
            MeasurementOut("ml","mem-1","other","ml","2026-09-05T08:00:00Z",500.0,custom_metric="hydration",canonical_status="custom",canonical_version=1),
            MeasurementOut("l","mem-1","other","l","2026-09-06T08:00:00Z",0.5,custom_metric="hydration",canonical_status="custom",canonical_version=1),
        )
        api.on("$base/measurements",gson.toJson(rows),bodyDelayMs=100)
        render(initial=TRENDS_ROUTE,session=testSession(onboarding=mapOf("measurements" to "done")))
        compose.awaitText("Hydration (ml)")
        compose.onNodeWithText("Hydration (ml)").performScrollTo().performClick()
        compose.awaitText("500  ml")
        Assert.assertEquals(0,compose.countOf("0.5  l"))
        Assert.assertEquals("mem-1",ActivePerson.memberId)
        Assert.assertFalse(api.requests.any { it.startsWith("POST ") || it.startsWith("PATCH ") || it.startsWith("DELETE ") })
    }

}
