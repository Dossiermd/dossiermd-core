package com.dossiermd.ui

import androidx.activity.OnBackPressedDispatcher
import androidx.activity.compose.LocalOnBackPressedDispatcherOwner
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.input.InputMode
import androidx.compose.ui.input.InputModeManager
import androidx.compose.ui.platform.LocalInputModeManager
import androidx.navigation.NavHostController
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import androidx.navigation.navArgument
import com.dossiermd.data.MeasurementReferenceOut
import androidx.test.platform.app.InstrumentationRegistry
import com.dossiermd.data.Session
import com.dossiermd.data.UrgentMedicalResourcesOut
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PersonShellParityTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private lateinit var back: OnBackPressedDispatcher
    private lateinit var inputMode: InputModeManager
    private val base = "families/$FAMILY_ID"
    private val robert = """{"id":"mem-1","display_name":"Robert Ellison","is_self":true}"""
    private val maya = """{"id":"mem-2","display_name":"Maya Ellison"}"""
    @Before fun setup() {
        api = FakeApi().strict().withEmptyAssessments().on("$base/members", "[$robert,$maya]")
            .on("$base/members/mem-1", robert).on("$base/members/mem-2", maya)
            .on("$base/relationships", "[]").on("$base/measurements", canonicalReadingsJson("""[
                {"id":"bp1","member_id":"mem-2","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-01T08:00:00Z","value":128,"value2":82,"source":"manual"},
                {"id":"bp2","member_id":"mem-2","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-02T08:00:00Z","value":132,"value2":84,"source":"manual"}
            ]"""))
            .on("measurement-reference", Gson().toJson(MeasurementReferenceOut(
                MEASUREMENT_REGISTRY_VERSION, MEASUREMENT_REGISTRY_V1,
                UrgentMedicalResourcesOut(1, "GB", "call 999 or 112", "call your local emergency number"),
            )))
            .on("$base/metric-ranges", "[]").on("$base/lab-panels", "[]")
            // The person page's vital tiles read the summary; with no personal range the server
            // delivers the general reference (90-120 / 60-80), which the tiles rank against.
            .onSummaryPolicies(FAMILY_ID) { _, metric -> if (metric == "blood_pressure") testGeneralBpRange() else null }
            .on("$base/records", "[]").on("$base/care-providers", "[]").on("$base/documents", "[]")
            .on("$base/supplements", "[]").on("$base/supplement-intakes", "[]")
            .on("$base/notifications", "[]").on("$base/usage", "{}")
            .on("support/tickets", "[]")
            .on("$base/lab-catalog", """{"analytes":[],"panels":[]}""")
            .on("$base/members/mem-2/hereditary-risk", "[]")
            .on("$base/collections", "[]")
            .on("$base/sleep-entries", "[]")
            .on("$base/cycle-logs", "[]")
            .on("$base/pregnancies", "[]")
            .on("$base/food-entries", "[]")
            .on("$base/cycle-preference", """{"member_id":"mem-2","expected_cycle_length":28,"expected_period_length":5,"suppresses_ovulation":false}""")
            .on("$base/nutrition-goal", """{"member_id":"mem-2","calorie_target":2000,"protein_g":100,"carbs_g":250,"fat_g":67,"water_target_ml":2000,"dri_preset":"","nutrient_targets":{}}""")
            .on("$base/workout-sessions", "[]")
            // The remove-person confirm reads the 2FA status for its code field.
            .on("auth/2fa/status", """{"enabled":false,"recovery_acknowledged":false,"recovery_codes_remaining":0}""")
            .on("$base/workout-goal", """{"member_id":"mem-2","weekly_sessions_target":3,"weekly_active_minutes_target":150}""")
            .on("$base/measurements/daily", """{"coverage":{"complete":true},"days":[]}""")
            .on("$base/events", "[]")
            // Profile-tab reads (assessments, social history, weight goal, pending intake).
            .on("$base/members/mem-2/hubs", "[]")
            .on("$base/intake-submissions", "[]")
            .on("$base/genetic-variants", "[]")
            .on("$base/members/mem-2/social-history", """{"member_id":"mem-2"}""")
            .on("$base/members/mem-2/weight-goal", """{"member_id":"mem-2","target_value":70,"unit":"kg","active":false}""")
            // Today's own day reads, for when Back lands there.
            .on("$base/treatment-cycles", "[]")
            .on("$base/newborn-logs", "[]")
        ActivePerson.memberId = "mem-1"; PendingAdd.target = null; PendingNav.route = null
    }
    @After fun close() {
        api.stop(); ActivePerson.clear(); PendingAdd.target = null; PendingNav.route = null
    }
    private fun getCount(path: String) = api.requests.count { it == "GET $path" }

    private fun awaitGet(path: String, atLeast: Int = 1) {
        compose.waitUntil(10_000) { getCount(path) >= atLeast }
    }

    /** What the VITALS tab draws, and therefore all it may read. */
    private val vitalsReads get() = listOf(
        "$base/members/mem-2",
        "$base/events",
        "$base/measurements/index",
        "$base/metric-ranges",
        "$base/lab-panels",
        "$base/sleep-entries",
        "$base/cycle-logs",
        "$base/pregnancies",
        "$base/food-entries",
        "$base/cycle-preference",
        "$base/nutrition-goal",
        "$base/workout-sessions",
        "$base/workout-goal",
        "$base/usage",
        // The nutrient card counts supplement intake towards the day's micronutrients, so ONE
        // unfiltered supplements read belongs to Vitals. The Meds stack's two (kind=medication,
        // kind=supplement) do not — hence the exact count below rather than a presence check.
        "$base/supplements",
    )

    /** Reads owned by the four OTHER tabs. Opening a profile used to issue every one of them. */
    private val otherTabReads get() = listOf(
        "$base/records",
        "$base/relationships",
        "$base/members/mem-2/hereditary-risk",
        "$base/genetic-variants",
        "$base/assessments",
        "$base/lab-catalog",
        "$base/documents",
        "$base/collections",
    )

    private fun awaitProfileReads() {
        (listOf("support/tickets", "$base/notifications") + vitalsReads).forEach(::awaitGet)
        awaitGet("$base/members", atLeast = 2)
    }

    /**
     * What Today reads when Back lands on it with the viewed person still selected: the roster,
     * both people's blood pressure for the household check, the calendar, and the selected
     * person's day — doses, treatment days, steps / water / glucose, sleep, food and its goal,
     * workouts and the life-stage reads. Quick log's pinned-metric read is an editor's only.
     */
    private fun todayReadIncrements(editable: Boolean = true) = mapOf(
        "$base/members" to 1,
        "$base/measurements" to 5,
        "$base/metric-ranges" to if (editable) 1 else 0,
        "$base/events" to 1,
        "$base/supplements" to 1,
        "$base/supplement-intakes" to 1,
        "$base/treatment-cycles" to 1,
        "$base/sleep-entries" to 1,
        "$base/nutrition-goal" to 1,
        "$base/food-entries" to 1,
        "$base/workout-sessions" to 1,
        "$base/cycle-logs" to 1,
        "$base/pregnancies" to 1,
        "$base/cycle-preference" to 1,
        "$base/newborn-logs" to 1,
    )

    private fun readCounts(paths: Set<String>) = paths.associateWith(::getCount)

    private fun awaitAdditionalTodayReads(before: Map<String, Int>, editable: Boolean = true) {
        todayReadIncrements(editable).forEach { (path, increment) ->
            awaitGet(path, atLeast = before.getValue(path) + increment)
        }
    }

    private fun assertReadAudit() {
        api.assertNoUnmatchedRequests()
        val writes = api.requests.filterNot { it.startsWith("GET ") }
        Assert.assertTrue("Expected only GET requests, got: ${writes.joinToString()}", writes.isEmpty())
    }
    // testSession()'s flags already include voice. An absent operator flag is OFF (operatorFlagValue),
    // so the former `mapOf("voice" to true)` switched every other domain off and Vitals never read
    // sleep, cycle, food or workouts: awaitProfileReads timed out for every test that rendered.
    private fun render(session: Session = testSession(), large: Boolean = false, landscape: Boolean = false) {
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        compose.renderScreen(widthDp = if (landscape) 900 else 412, heightDp = if (landscape) 412 else 892,
            fontScale = if (large) 2f else 1f, theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT) {
            back = LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            inputMode = LocalInputModeManager.current
            MainShell(vm, AuthState.LoggedIn(session), foregroundServices = false, initialDestination = "person/mem-2")
        }
        compose.awaitText("Timeline")
        compose.awaitText("132/84")
        awaitProfileReads()
    }
    private fun tab(label: String) = compose.onAllNodes((hasText(label) or hasContentDescription(label)) and isSelectable())
    private fun assertDetailChrome() {
        listOf("Today", "Track", "Records", "More").forEach { tab(it).assertCountEquals(0) }
        compose.onNodeWithContentDescription("Add something").assertDoesNotExist()
        compose.onNodeWithText("Speak an entry").assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText("Log manually").assertIsDisplayed().assertIsEnabled()
        Assert.assertEquals("mem-2", ActivePerson.memberId)
    }
    // Focus twin: web PersonPage.test.tsx More → Remove → Cancel.
    @Test fun cancellingRemovePersonReturnsFocusToManageWithoutWriting() {
        render()
        repeat(2) { round ->
            // The confirmation is its own window, so the page keeps the node it last focused. Round 0
            // left it on Manage: move it to another registered launcher (which may take focus in
            // Touch mode), so this round's early or final return to Manage is observable again.
            if (round == 1) {
                compose.onNodeWithText("Edit details").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
                compose.onNodeWithText("Edit details").assertIsFocused()
                compose.onNodeWithText("Manage", substring = false).assertIsNotFocused()
            }
            // Pointer activation must retain Manage even without prior keyboard focus.
            compose.onNodeWithText("Manage", substring = false).performClick()
            compose.awaitText("Manage this person")
            compose.onNodeWithText("Remove person", substring = false).performScrollTo().performClick()
            compose.awaitText("Remove Maya Ellison?")
            compose.onNodeWithText("Manage this person").assertDoesNotExist()
            compose.onNodeWithText("Manage", substring = false).assertIsNotFocused()
            compose.onNodeWithText("Cancel", substring = false).performClick()
            compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
            compose.onNodeWithText("Manage", substring = false).assertIsFocused()
        }
        assertReadAudit()
    }

    // Twin: web IntakeDialog.focus.test.tsx restores intake, then an unrelated editor's trigger.
    @Test fun untouchedIntakeReturnsToManageAndDoesNotHijackTheNextEditor() = intakeFocusJourney(dirty = false)
    @Test fun intakeKeepEditingStaysInsideAndFinalDiscardReturnsToManage() = intakeFocusJourney(dirty = true)
    @Test fun failedIntakeCatalogReturnsToManageAndDoesNotHijackTheNextEditor() = intakeFocusJourney(dirty = false, failed = true)
    @Test fun intakeKeepEditingByKeyboardReturnsToCloseAndFinalDiscardReturnsToManage() =
        intakeFocusJourney(dirty = true, keyboard = true)

    private fun intakeFocusJourney(dirty: Boolean, failed: Boolean = false, keyboard: Boolean = false) {
        api.on("$base/intake-catalog", """{"version":1,"groups":[{"key":"demographics","label":"About you","kind":"fields",
            "questions":[{"id":"sex","group":"demographics","kind":"text","label":"Sex"}]}]}""",
            statusCode = if (failed) 503 else 200)
        api.on("$base/questionnaire-catalog", """{"questionnaires":[],"crisis_resources":{"country":null,"lines":[],"fallback_url":"https://example.test/help","emergency_hint":"Synthetic emergency guidance."}}""")
        render()
        compose.onNodeWithText("Manage", substring = false).performTouchInput { click() }
        // Robolectric adds each window in the session's touch mode (NATIVE graphics: Touch). Leave it
        // before the wizard's window is added, so that window is in Keyboard mode, where Close can
        // hold focus. Robolectric resets the window session between tests.
        if (keyboard) compose.runOnIdle { InstrumentationRegistry.getInstrumentation().setInTouchMode(false) }
        compose.onNodeWithText("Health-history intake").performScrollTo().performTouchInput { click() }
        compose.awaitText(if (failed) "Couldn't load the questionnaire." else "About you")
        compose.onNodeWithText("Manage this person").assertDoesNotExist()
        compose.onNodeWithText("Manage", substring = false).assertIsNotFocused()
        if (dirty) {
            compose.onNodeWithText("Sex").performTextInput("female")
            repeat(2) {
                if (keyboard) {
                    compose.onNodeWithContentDescription("Close").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
                    compose.onNodeWithContentDescription("Close").assertIsFocused()
                }
                compose.onNodeWithContentDescription("Close").performSemanticsAction(SemanticsActions.OnClick) { it() }
                if (keyboard) {
                    // The wizard keeps its own focused node behind the confirmation's window: move
                    // it, so that only a real return can put it back on Close.
                    compose.onNodeWithText("female").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
                    compose.onNodeWithContentDescription("Close").assertIsNotFocused()
                }
                compose.onNodeWithText("Keep editing").performSemanticsAction(SemanticsActions.OnClick) { it() }
                compose.waitUntil { compose.onAllNodesWithText("Keep editing").fetchSemanticsNodes().isEmpty() }
                compose.waitForIdle()
                if (keyboard) {
                    compose.onNodeWithContentDescription("Close").assertIsFocused()
                } else {
                    // The wizard is its own window, in Touch mode under NATIVE graphics: a plain icon
                    // button cannot hold focus there, so Keep editing returns to the wizard's heading.
                    // Stays inside the intake: its Close, else the wizard's own heading; never Manage.
                    val inside = compose.onAllNodes(
                        (hasContentDescription("Close") or (hasText("Health history") and SemanticsMatcher.keyIsDefined(SemanticsProperties.Heading))) and isFocused(),
                    ).fetchSemanticsNodes()
                    Assert.assertEquals("Keep editing must return within the intake", 1, inside.size)
                }
                compose.onNodeWithText("Manage", substring = false).assertIsNotFocused()
                compose.onNodeWithText("female").assertExists()
            }
            compose.onNodeWithContentDescription("Close").performClick()
            compose.onNodeWithText("Discard", substring = false).performClick()
        } else if (failed) {
            compose.onNodeWithText("Close", substring = false).performClick()
        } else {
            compose.onNodeWithContentDescription("Close").performClick()
        }
        compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Manage", substring = false).assertIsFocused()
        // This launcher never calls host.begin: stale pending state cannot be masked by
        // replacing it with another explicit flow. Capture real keyboard focus instead.
        tabSegment("Profile").performClick()
        compose.awaitText("Allergies & intolerances")
        compose.onNodeWithText("Add relationship").performScrollTo()
        compose.runOnIdle { Assert.assertTrue(inputMode.requestInputMode(InputMode.Keyboard)) }
        compose.onNodeWithText("Add relationship").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
        compose.onNodeWithText("Add relationship").assertIsFocused().performClick()
        compose.onNodeWithText("Cancel", substring = false).performClick()
        compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        assertReturnedLocally("Add relationship")
        // The next, unrelated editor owns its own launch, including after a tap. Edit details is a
        // REGISTERED launcher (focusReturnTarget + begin) in the fixed header, so it is restored
        // exactly; the page-heading allowance is only for root-captured page launchers.
        compose.onNodeWithText("Edit details").performTouchInput { click() }
        compose.onNodeWithText("Cancel", substring = false).performClick()
        compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Edit details").assertIsFocused()
        compose.onNodeWithText("Manage", substring = false).assertIsNotFocused()
        assertReadAudit()
    }

    // TWIN: iOS ErasureChoiceWiringTests delete refusals (no SwiftUI interaction harness there).
    @Test fun deletingLoginOwnedPersonShowsDepartureGuidanceWithoutConnections() {
        val message = "This person has their own login. They can leave this family from Settings → Families and choose what stays."
        render()
        // The last read showed a managed person; another login claims them before DELETE.
        // A person already known to have a login has no Remove action (covered below).
        val loginOwned = """{"id":"mem-2","display_name":"Maya Ellison","user_id":"target-user"}"""
        api.on("$base/members/mem-2", loginOwned).on("$base/members", "[$robert,$loginOwned]")
        api.onMethod("$base/members/mem-2", "DELETE", """{"detail":{"code":"person_has_login","message":"$message"}}""", statusCode = 409)
        compose.onNodeWithText("Manage", substring = false).performClick()
        compose.awaitText("Manage this person")
        compose.onNodeWithText("Remove person", substring = false).performScrollTo().performClick()
        // The confirm needs the password.
        compose.onNodeWithText("Your password").performTextInput("correct horse")
        compose.onNodeWithText("Remove person", substring = false).performClick()
        compose.awaitText(message)
        Assert.assertEquals(1, api.requests.count { it == "DELETE $base/members/mem-2" })
        compose.onNodeWithText("person_has_login", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Connections", substring = false).assertDoesNotExist()
        compose.onNodeWithText("OK", substring = false).performClick()
        compose.onNodeWithText("Can't remove this person").assertDoesNotExist()
    }

    @Test fun deletingLinkedPersonStillOffersConnections() {
        val message = "This person is shared from a connected account. To remove them, unlink the accounts on the Connections page."
        api.onMethod("$base/members/mem-2", "DELETE", """{"detail":"$message"}""", statusCode = 409)
        render()
        compose.onNodeWithText("Manage", substring = false).performClick()
        compose.awaitText("Manage this person")
        compose.onNodeWithText("Remove person", substring = false).performScrollTo().performClick()
        // The confirm needs the password.
        compose.onNodeWithText("Your password").performTextInput("correct horse")
        compose.onNodeWithText("Remove person", substring = false).performClick()
        compose.awaitText(message)
        compose.onNodeWithText("Connections", substring = false).assertIsDisplayed().performClick()
        compose.onNodeWithText("Can't remove this person").assertDoesNotExist()
    }

    @Test fun anotherLoginsPersonNeverOffersAdminMoveOutOrDelete() {
        val linked = """{"id":"mem-2","display_name":"Maya Ellison","user_id":"target-user"}"""
        api.on("$base/members/mem-2", linked).on("$base/members", "[$robert,$linked]")
        render(testSession(role = "admin"))
        compose.onNodeWithText("Manage", substring = false).performClick()
        compose.onNodeWithText("Move out to own family").assertDoesNotExist()
        compose.onNodeWithText("Remove person").assertDoesNotExist()
        assertReadAudit()
    }

    @Test fun actualViewerLoginMayMoveOutEvenWhenStoredNonRoot() {
        val session = testSession(role = "viewer")
        val subject = """{"id":"mem-2","display_name":"Maya Ellison","user_id":"${session.me.id}","is_self":false}"""
        api.on("$base/members/mem-2", subject).on("$base/members", "[$robert,$subject]")
        render(session)
        compose.onNodeWithText("Manage", substring = false).performClick()
        compose.awaitText("Move out to own family")
        compose.onNodeWithText("Remove person").assertDoesNotExist()
        compose.onNodeWithText("Leave family…").assertExists()
    }

    /** The vital tile ranks its reading only once the summary's delivered policy lands; until then it
     *  reads "Targets unavailable", which a capture must not bake in. */
    private fun awaitDeliveredRange() {
        compose.awaitText("systolic range 90–120")
        // The Snapshot tile reads the policy on its own, so it can land after the vital card does.
        // The vital card shows the bare words too; only the tile adds its bounds after them.
        compose.awaitText("Above your range · ")
        compose.onAllNodesWithText("Targets unavailable", substring = true).assertCountEquals(0)
    }

    @Test fun standaloneProfileHasTwoActionsAndBackRestoresTodayNavigation() {
        render(); assertDetailChrome()
        awaitDeliveredRange()
        compose.capture("person-shell-two-actions-light")
        val todayReadsBefore = readCounts(todayReadIncrements().keys)
        compose.runOnIdle { back.onBackPressed() }
        compose.waitUntil { tab("Today").fetchSemanticsNodes().isNotEmpty() }
        tab("Today").onFirst().assertIsSelected()
        Assert.assertEquals("mem-2", ActivePerson.memberId)
        awaitAdditionalTodayReads(todayReadsBefore)
        assertReadAudit()
    }
    @Test fun doubleTextManualActionUsesViewedPersonAndBackRestoresProfile() {
        render(large = true); assertDetailChrome()
        Assert.assertEquals(0, getCount("measurement-reference"))
        // The mounted form reads the versioned registry.
        val reference = com.dossiermd.data.MeasurementReferenceOut(1, MEASUREMENT_REGISTRY_V1,
            com.dossiermd.data.UrgentMedicalResourcesOut(1, "GB", "call 999 or 112", "call your local emergency number"))
        api.on("measurement-reference", com.google.gson.Gson().toJson(reference))
        awaitDeliveredRange()
        compose.capture("person-shell-two-actions-dark-large")
        compose.onNodeWithText("Log manually").performClick()
        compose.awaitText("Save reading")
        compose.onNodeWithText("Log a reading", substring = false).assertExists()
        awaitGet("measurement-reference")
        Assert.assertEquals(1, getCount("measurement-reference"))
        Assert.assertEquals("mem-2", ActivePerson.memberId)
        compose.runOnIdle { back.onBackPressed() }
        compose.awaitText("Timeline"); assertDetailChrome()
        Assert.assertEquals(1, getCount("measurement-reference"))
        assertReadAudit()
    }
    @Test fun landscapeDetailHasNoRailAndVoiceUsesViewedPerson() {
        render(landscape = true); assertDetailChrome()
        awaitDeliveredRange()
        compose.capture("person-shell-two-actions-landscape")
        compose.onNodeWithText("Speak an entry").performClick()
        compose.awaitText("New entry for Maya")
        compose.onNodeWithText("Type instead").assertExists()
        Assert.assertEquals("mem-2", ActivePerson.memberId)
        assertReadAudit()
    }
    @Test fun demoDoesNotExposeNoOpVoiceAction() {
        val session = testSession().let { it.copy(me = it.me.copy(is_demo = true)) }
        render(session)
        compose.onNodeWithText("Speak an entry").assertDoesNotExist()
        compose.onNodeWithText("Log manually").assertIsDisplayed().assertIsEnabled()
        assertReadAudit()
    }
    /** A one-person unit's profile keeps the bar (it is Records' profile row's page), with Records lit. */
    @Test fun soloProfileKeepsTheBarWithRecordsSelected() {
        api.on("$base/members", "[$maya]")
        render(testSession(selfMemberId = "mem-2", usage = com.dossiermd.data.UsageOut(members_used = 1, member_seats = 1)))
        compose.waitUntil { tab("Records").fetchSemanticsNodes().isNotEmpty() }
        tab("Records").onFirst().assertIsSelected()
        tab("Today").onFirst().assertExists()
        tab("My profile").assertCountEquals(0)
        assertReadAudit()
    }
    /** A page launcher deep in the profile is restored where the shell's root capture reaches it,
     *  else the page heading (the person's name) takes focus (an accepted deviation); the
     *  intake's Manage never. */
    private fun assertReturnedLocally(launcher: String, pageHeading: String = "Maya Ellison") {
        compose.waitForIdle()
        val heading = hasText(pageHeading, substring = false) and SemanticsMatcher.keyIsDefined(SemanticsProperties.Heading)
        val local = compose.onAllNodes((hasText(launcher, substring = false) or heading) and isFocused()).fetchSemanticsNodes()
        Assert.assertEquals("focus must return to $launcher or the $pageHeading heading", 1, local.size)
        compose.onNodeWithText("Manage", substring = false).assertIsNotFocused()
    }

    private fun tabSegment(label: String) =
        compose.onNode(hasText(label, substring = false) and isSelectable())

    /**
     * The record and every action on it used to sit behind a bottom "Profile, history
     * & access" text link, below three vital cards — Records, Allergies, Emergency, Relationships,
     * Edit, Remove, Share, Give login access, Intake, Move out, all of it, one undiscoverable tap
     * away. The gate is gone: the actions are in the header and the record is a named tab.
     */
    @Test fun ownerSeesTheRecordAndEveryActionWithoutAHiddenLink() {
        render()
        compose.onNodeWithText("Profile, history & access").assertDoesNotExist()
        compose.onNodeWithText("Edit details").assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText("Manage").assertIsDisplayed().assertIsEnabled()
        tabSegment("Profile").assertIsDisplayed().performClick()
        compose.awaitText("Allergies & intolerances")
        compose.onNodeWithText("Add record").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Add allergy / intolerance").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Add relationship").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Emergency (ICE)").performScrollTo().assertIsDisplayed()
        assertReadAudit()
    }

    /** Every entry in the Manage sheet writes, so a read-only session is offered none of them. */
    @Test fun viewerSeesNoPersonWriteAffordances() {
        render(testSession(role = "viewer"))
        compose.onNodeWithText("Edit details").assertDoesNotExist()
        compose.onNodeWithText("Manage").assertDoesNotExist()
        tabSegment("Profile").performClick()
        compose.awaitText("Allergies & intolerances")
        compose.onNodeWithText("Add record").assertDoesNotExist()
        compose.onNodeWithText("Add allergy / intolerance").assertDoesNotExist()
        compose.onNodeWithText("Add relationship").assertDoesNotExist()
        assertReadAudit()
    }

    /** The Manage sheet is the ONE home of the person-level actions (design/AddSheet). */
    @Test fun manageSheetCarriesEveryPersonLevelAction() {
        render()
        // The page shows through the sheet's scrim: let it settle before the sheet covers it.
        awaitDeliveredRange()
        compose.onNodeWithText("Manage").performClick()
        compose.awaitText("Manage this person")
        listOf(
            "Ask assistant",
            DoctorSharingCopy.ENTRY,
            "Give login access",
            "Allow a login to claim this person",
            "Health-history intake",
            "Send intake questionnaire",
            "Remove person",
        ).forEach { compose.onNodeWithText(it).performScrollTo().assertIsDisplayed() }
        compose.onNodeWithText("Manage this person").performScrollTo()
        compose.waitForIdle()
        compose.captureDialog("person-manage-sheet")
        assertReadAudit()
    }

    /**
     * Every read is keyed to the tab that draws it. Twenty reads fired on every profile open
     * for a page that then showed three cards, so the slowest of them decided how long the profile
     * took to settle.
     */
    @Test fun firstCompositionReadsTheVitalsTabAndNothingElse() {
        render()
        Assert.assertEquals("hubs belong to Profile, not Vitals", 0, getCount("$base/members/mem-2/hubs"))
        otherTabReads.forEach {
            Assert.assertEquals("$it belongs to another tab and must not be read on Vitals", 0, getCount(it))
        }
        Assert.assertEquals(
            "Vitals reads supplements once, for the nutrient card — never the Meds tab's stack",
            1,
            getCount("$base/supplements"),
        )
        tabSegment("Profile").performClick()
        listOf("$base/records", "$base/relationships", "$base/members/mem-2/hereditary-risk").forEach {
            awaitGet(it)
        }
        awaitGet("$base/members/mem-2/hubs")
        Assert.assertEquals("documents belong to the Docs tab", 0, getCount("$base/documents"))
        assertReadAudit()
    }

    /**
     * Switching people on the rail REPLACED the profile rather than stacking a new one.
     * Three taps along a household used to leave three profiles behind, so Back walked backwards
     * through the family instead of leaving it.
     */
    @Test fun railSwitchReplacesTheProfileRatherThanStackingIt() {
        render()
        compose.onNode(hasContentDescription("Robert Ellison") and hasClickAction()).performClick()
        compose.awaitText("Robert Ellison")
        compose.waitUntil(10_000) { ActivePerson.memberId == "mem-1" }
        compose.runOnIdle { back.onBackPressed() }
        compose.waitUntil(10_000) { tab("Today").fetchSemanticsNodes().isNotEmpty() }
        tab("Today").onFirst().assertIsSelected()
        compose.onNodeWithText("Edit details").assertDoesNotExist()
        assertReadAudit()
    }

    /**
     * The vital stories are drawn from the READINGS. A lab-panel read that never answers
     * used to hold the blood-pressure card on a skeleton for the whole 20 s read deadline, with
     * the reading in hand the entire time.
     */
    @Test fun aLabPanelReadThatNeverAnswersStillRendersTheBloodPressureStory() {
        api.on("$base/lab-panels", "[]", bodyDelayMs = 5_000)
        render()
        compose.onNodeWithText("Loading vitals…").assertDoesNotExist()
    }

    /**
     * The Meds tab told you to "add them on the Medications page" and offered no way to
     * reach that page — the one screen where a reader expects to manage a person's medications
     * was a dead end.
     */
    @Test fun medsTabManageOpensTheMedicationsPageForThisPerson() {
        val vm = testViewModel(api.repository())
        lateinit var nav: NavHostController
        compose.renderScreen(widthDp = 412, heightDp = 892) {
            nav = rememberNavController()
            NavHost(nav, startDestination = "person/mem-1") {
                composable("person/{memberId}") {
                    PersonScreen(
                        vm, testSession(), "mem-1", {},
                        showHouseholdRail = false,
                        onOpenMedications = { nav.navigate("medications/$it") },
                    )
                }
                composable(
                    "medications/{memberId}",
                    arguments = listOf(navArgument("memberId") { type = NavType.StringType }),
                ) { androidx.compose.material3.Text("Medications destination") }
            }
        }
        compose.awaitText("Log manually")
        tabSegment("Meds").performClick()
        compose.awaitText("Medications")
        compose.onNodeWithContentDescription("Manage Medications").performScrollTo().performClick()
        compose.awaitText("Medications destination")
        compose.runOnIdle {
            Assert.assertEquals("mem-1", nav.currentBackStackEntry?.arguments?.getString("memberId"))
        }
    }

    @Test fun viewerHasNoWriteFooterAndCanGoBack() {
        render(testSession(role = "viewer"))
        compose.onNodeWithText("Speak an entry").assertDoesNotExist()
        compose.onNodeWithText("Log manually").assertDoesNotExist()
        val todayReadsBefore = readCounts(todayReadIncrements(editable = false).keys)
        compose.runOnIdle { back.onBackPressed() }
        compose.waitUntil { tab("Today").fetchSemanticsNodes().isNotEmpty() }
        awaitAdditionalTodayReads(todayReadsBefore, editable = false)
        assertReadAudit()
    }
}
