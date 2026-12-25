package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.runtime.mutableStateOf
import com.dossiermd.data.MemberDto
import com.dossiermd.ui.theme.DossierMDTheme
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

// TWIN: web onboardingRecap.test.ts / GettingStartedWizard goal-gate tests ↔ iOS OnboardingShellTests.swift.

private val MANAGER = GoalContext(canManage = true, soloMembers = false, soloUsers = false, emailInEnabled = true, medicationsEnabled = true, labsEnabled = true, documentsEnabled = true)

/** The pure shell decisions: screen order, goal-gate state, the discard decision, the recap. */
class OnboardingShellLogicTest {
    private val base = listOf("profile", "member", "record", "measurement", "document")

    @Test fun zeroGoalsGoStraightFromTheGateToTheRecap() {
        assertEquals(base + "goals" + "recap", wizardKeys(base, emptyList(), MANAGER))
    }

    @Test fun tickedGoalsAddTheirStepsInFixedOrderBetweenTheGateAndTheRecap() {
        assertEquals(
            base + "goals" + listOf("medication", "lab", "device", "targets") + "recap",
            wizardKeys(base, listOf("everyday", "condition"), MANAGER),
        )
    }

    @Test fun aGoalWhoseStepsAreAllFilteredOutAddsNoEmptyScreen() {
        // A viewer-level member ticking "everyday" still gets the targets step; "documents" without the
        // flag or manager role keeps only moreDocuments. Nothing is left over: no dead "Step 1 of 0".
        val member = GoalContext(canManage = false, soloMembers = false, soloUsers = false, emailInEnabled = false, medicationsEnabled = true, labsEnabled = true, documentsEnabled = true)
        assertEquals(base + "goals" + "moreDocuments" + "recap", wizardKeys(base, listOf("documents"), member))
        val keys = wizardKeys(base, listOf("condition", "family", "documents", "everyday"), member)
        assertTrue(keys.none { it in setOf("device", "invite", "emailIn") })
    }

    @Test fun theGatePreTicksStoredGoalsAndDropsUnknownOrUnofferedOnes() {
        assertEquals(listOf("condition", "documents"), gateSelection(listOf("documents", "bogus", "condition"), MANAGER))
        val solo = GoalContext(canManage = true, soloMembers = true, soloUsers = true, emailInEnabled = true, medicationsEnabled = true, labsEnabled = true, documentsEnabled = true)
        assertEquals(listOf("condition"), gateSelection(listOf("family", "condition"), solo))
        assertEquals(emptyList<String>(), gateSelection(null, MANAGER))
        assertEquals(emptyList<String>(), gateSelection("family", MANAGER))
    }

    @Test fun togglingKeepsRegistryOrderAndIgnoresAnOfferedOutGoal() {
        assertEquals(listOf("condition", "everyday"), toggleGoal(listOf("everyday"), "condition", MANAGER))
        assertEquals(listOf("everyday"), toggleGoal(listOf("condition", "everyday"), "condition", MANAGER))
        val solo = GoalContext(canManage = true, soloMembers = true, soloUsers = true, emailInEnabled = true, medicationsEnabled = true, labsEnabled = true, documentsEnabled = true)
        assertEquals(emptyList<String>(), toggleGoal(emptyList(), "family", solo))
    }

    @Test fun goalsAreSavedOnlyWhenTheyDifferFromWhatIsStored() {
        assertFalse(goalsChanged(listOf("family", "condition"), listOf("condition", "family")))
        assertFalse(goalsChanged(emptyList<String>(), emptyList()))
        assertTrue(goalsChanged(emptyList<String>(), listOf("condition")))
        assertTrue(goalsChanged(listOf("condition"), emptyList()))
    }

    @Test fun theDiscardPromptShowsOnlyForTypedInputAndNeverBesideTheUnconfirmedSavePrompt() {
        assertFalse(needsDiscardConfirm(dirty = false, unresolved = false))
        assertTrue(needsDiscardConfirm(dirty = true, unresolved = false))
        assertFalse(needsDiscardConfirm(dirty = true, unresolved = true))
        assertFalse(needsDiscardConfirm(dirty = false, unresolved = true))
    }

    @Test fun theDiscardCopyIsTheFrozenCopy() {
        assertEquals("Discard what you've typed?", DISCARD_TITLE)
        assertEquals("Discard", DISCARD_CONFIRM)
        assertEquals("Keep editing", DISCARD_KEEP)
    }

    @Test fun recapGroupsFollowTheFixedKindOrderAndKeepEachKindsItemsInSaveOrder() {
        val items = listOf(
            RecapItem("document", "", "Document", "documents/m"),
            RecapItem("member", "p2", "Anna", "person/p2"),
            RecapItem("record", "r1", "Asthma", "records"),
            RecapItem("member", "p3", "Ben", "person/p3"),
        )
        val groups = recapGroups(items)
        assertEquals(listOf("member", "record", "document"), groups.map { it.kind })
        assertEquals(listOf("People", "Health records", "Documents"), groups.map { it.title })
        assertEquals(listOf("Anna", "Ben"), groups[0].items.map { it.label })
    }

    @Test fun aRetriedSaveListsOnceButUnidentifiedItemsAreNeverCollapsed() {
        val twice = listOf(RecapItem("record", "r1", "Asthma", "records"), RecapItem("record", "r1", "Asthma", "records"))
        assertEquals(1, recapGroups(twice).single().items.size)
        val readings = listOf(RecapItem("measurement", "", "Weight reading", "m"), RecapItem("measurement", "", "Weight reading", "m"))
        assertEquals(2, recapGroups(readings).single().items.size)
    }

    @Test fun nothingSavedIsAnEmptyRecapWithTheFrozenSentence() {
        assertEquals(emptyList<RecapGroup>(), recapGroups(emptyList()))
        assertEquals("Nothing was saved this time. You can add anything later from the menu.", RECAP_NOTHING_SAVED)
    }

    @Test fun anUnknownKindStillGetsAGroupAfterTheKnownOnes() {
        val groups = recapGroups(listOf(RecapItem("zzz", "1", "Thing", "r"), RecapItem("member", "2", "Anna", "p")))
        assertEquals(listOf("member", "zzz"), groups.map { it.kind })
    }

    @Test fun replayStartsOnTheScreenHoldingAnUnresolvedAttemptElseTheFirst() {
        val keys = base + "goals" + "medication" + "recap"
        assertEquals(0, replayStartStep(keys, null))
        assertEquals(0, replayStartStep(keys, "lab")) // not on the list
        assertEquals(base.size + 1, replayStartStep(keys, "medication"))
        assertEquals(1, replayStartStep(keys, "member"))
    }

    @Test fun nativeCopyEqualsTheWebCopy() {
        // TWIN: web onboardingRecap.ts GROUPS, GoalGate.tsx hint and followUps.tsx titles/descriptions.
        assertEquals("Measurements", RECAP_KIND_TITLES["measurement"])
        assertEquals("Connected devices", RECAP_KIND_TITLES["device"])
        assertEquals("Pick any that fit, or none. We'll suggest a few extra steps to match.", GOAL_GATE_HINT)
        val lab = com.dossiermd.ui.onboarding.followUpDef(FollowUpKey.LAB)
        assertEquals("Type in one result from a recent test. You can add the full report later.", lab.description)
        assertEquals("Add your close relatives", com.dossiermd.ui.onboarding.followUpDef(FollowUpKey.RELATIVES).title)
        assertEquals("Invite someone to join", com.dossiermd.ui.onboarding.followUpDef(FollowUpKey.INVITE).title)
        assertEquals("Set up your email-in address", com.dossiermd.ui.onboarding.followUpDef(FollowUpKey.EMAIL_IN).title)
        assertEquals("Pick a few daily goals. All optional.",
            com.dossiermd.ui.onboarding.followUpDef(FollowUpKey.TARGETS).description)
    }

    @Test fun draftHoldersReportDirtyOnlyForTypedInput() {
        val write = com.dossiermd.ui.FormWriteState(CoroutineScope(Job()))
        val member = OnboardMemberDraft(write)
        assertFalse(member.isDirty)
        member.term = "Father" // a chip tap alone is not typed input
        assertFalse(member.isDirty)
        member.name = "  "
        assertFalse(member.isDirty)
        member.name = "Anna"
        assertTrue(member.isDirty)
        member.reset()
        assertFalse(member.isDirty)
        // Nothing is preselected after a discard.
        assertEquals(UNSELECTED_RELATIONSHIP, member.term)

        val record = OnboardRecordDraft(write)
        assertFalse(record.isDirty)
        record.title = "Asthma"
        assertTrue(record.isDirty)
        record.reset()
        assertFalse(record.isDirty)
        // The onboarding record starts at "I don't know" (never today); a typed year is input.
        assertEquals(RecordFormState(), record.dates)
        record.dates = RecordFormState(precision = "year", occurredYear = "2015")
        assertTrue(record.isDirty)
        record.reset()
        assertEquals(RecordFormState(), record.dates)

        val document = OnboardDocumentDraft()
        assertFalse(document.isDirty)
        document.chosen = true
        assertTrue(document.isDirty)
    }
}

/** The wizard end to end under Robolectric: gate, follow-ups, recap and the discard guard. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class OnboardingWizardShellTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        OfflineState.markOnline()
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .onMethod("me", "PATCH", com.google.gson.Gson().toJson(testSession().me))
    }

    @After fun teardown() {
        api.stop()
        ActivePerson.memberId = null
        OfflineState.markOnline()
    }

    /** The flags the wizard sees; a test can switch one while it is open. */
    private val liveFlags = androidx.compose.runtime.mutableStateOf(emptyMap<String, Boolean>())

    private val liveResolution = androidx.compose.runtime.mutableStateOf(com.dossiermd.data.FlagResolution.RESOLVED)
    private val liveDocuments = androidx.compose.runtime.mutableStateOf<List<com.dossiermd.data.DocumentOut>?>(emptyList())

    private fun host(goals: List<String> = emptyList(), usage: com.dossiermd.data.UsageOut? = null, flags: Map<String, Boolean>? = null) {
        val vm = testViewModel(api.repository())
        val session = testSession(onboarding = emptyMap(), usage = usage).let { s ->
            s.copy(me = s.me.copy(disclaimer_acknowledged_at = "2026-09-08T08:00:00Z", goals = goals))
        }
        liveFlags.value = flags ?: session.featureFlags
        val self = MemberDto("mem-1", "Robert Ellison", is_self = true)
        compose.renderScreen { GettingStartedCard(vm, session.copy(featureFlags = liveFlags.value, flagResolution = liveResolution.value), true, listOf(self), emptyList(), emptyList(), liveDocuments.value) }
    }

    private fun skipBaseSteps() {
        repeat(5) { compose.onNodeWithText("Skip step").performScrollTo().performClick() }
        compose.awaitText(GOAL_GATE_TITLE)
    }

    private fun patchBodies() = api.requestBodies.filter { it.first == "PATCH" && it.second == "me" }.map { it.third }

    @Test fun skippingEveryPristineStepNeverAsksToDiscard() {
        host()
        skipBaseSteps()
        compose.onNodeWithText(DISCARD_TITLE).assertDoesNotExist()
    }

    @Test fun nothingTickedGoesFromTheGateStraightToTheRecapAndFinishRecordsDone() {
        host()
        skipBaseSteps()
        compose.onNodeWithText("Next").performScrollTo().performClick()
        compose.awaitText(RECAP_NOTHING_SAVED)
        compose.onNodeWithText("Skip step").assertDoesNotExist()
        assertTrue("an unchanged (empty) goal list is not written", patchBodies().none { it.contains("goals") })
        compose.onNodeWithText("Finish").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { patchBodies().any { it.contains("\"welcome\":\"done\"") } }
    }

    @Test fun aTickedGoalIsStoredAndItsFollowUpStepFollowsTheGate() {
        host()
        skipBaseSteps()
        compose.onNodeWithText("Manage a condition").performScrollTo().performClick()
        compose.onNodeWithText("Next").performScrollTo().performClick()
        compose.awaitText("Add a medication")
        assertTrue(patchBodies().toString(), patchBodies().any { it.contains("\"goals\":[\"condition\"]") })
        compose.onNodeWithText("Skip step").performScrollTo().performClick()
        compose.awaitText("Add a lab result")
        compose.onNodeWithText("Skip step").performScrollTo().performClick()
        compose.awaitText(RECAP_NOTHING_SAVED)
    }

    @Test fun aSwitchedOffPageLeavesOutItsGoalStep() {
        host(goals = listOf("condition"), flags = TEST_FEATURE_FLAGS + ("medications" to false))
        skipBaseSteps()
        compose.onNodeWithText("Next").performScrollTo().performClick()
        compose.awaitText("Add a lab result")
        compose.onNodeWithText("Skip step").performScrollTo().performClick()
        compose.awaitText(RECAP_NOTHING_SAVED)
    }

    @Test fun aPageSwitchedOffLaterKeepsItsStepItsRetryAndTheNextStep() {
        api.on("$base/supplement-catalog", "[]")
            .onMethod("$base/supplements", "POST", """{"id":"med-1","member_id":"mem-1","kind":"medication","name":"Family tonic"}""", statusCode = 201)
            .loseResponses("$base/supplements")
        host(goals = listOf("condition"))
        skipBaseSteps()
        compose.onNodeWithText("Next").performScrollTo().performClick()
        compose.awaitText("Add a medication")
        typeMedication("Family tonic")
        compose.onNodeWithText("Add medication").performScrollTo().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        liveFlags.value = TEST_FEATURE_FLAGS + ("medications" to false)
        compose.waitForIdle()
        compose.onNodeWithText("Add a medication").assertExists()
        compose.retryUnknownWrite()
        compose.awaitText("Add a lab result")
        assertEquals(2, posts("supplements").size)
        assertEquals(1, posts("supplements").distinct().size)
        assertEquals(1, api.requestIdempotencyKeys.filter { it.first == "$base/supplements" }.distinct().size)
    }

    @Test fun documentsSwitchedOffLeavesOutBothDocumentSteps() {
        host(goals = listOf("documents"), usage = com.dossiermd.data.UsageOut(), flags = TEST_FEATURE_FLAGS + mapOf("documents" to false, "email_in" to true))
        repeat(4) { compose.onNodeWithText("Skip step").performScrollTo().performClick() }
        compose.awaitText(GOAL_GATE_TITLE)
        compose.onNodeWithText("Next").performScrollTo().performClick()
        compose.awaitText("Set up your email-in address")
        compose.onNodeWithText("Skip step").performScrollTo().performClick()
        compose.awaitText(RECAP_NOTHING_SAVED)
    }

    @Test fun documentsSwitchedOffAfterTheFirstScreenKeepsTheDocumentStep() {
        host()
        compose.onNodeWithText("Skip step").performScrollTo().performClick()
        compose.awaitText("Their name")
        liveFlags.value = TEST_FEATURE_FLAGS + ("documents" to false)
        compose.waitForIdle()
        repeat(3) { compose.onNodeWithText("Skip step").performScrollTo().performClick() }
        compose.awaitText("Upload a document")
    }

    @Test fun documentsSwitchedOnMidSetupNeverClosesTheWizardOrDropsTypedText() {
        host(flags = TEST_FEATURE_FLAGS + ("documents" to false))
        compose.onNodeWithText("Skip step").performScrollTo().performClick()
        compose.awaitText("Their name")
        compose.onNodeWithText("Their name").performTextInput("Anna")
        liveFlags.value = TEST_FEATURE_FLAGS
        liveDocuments.value = null // the read has only just started
        compose.waitForIdle()
        compose.onNodeWithText("Anna").assertExists()
    }

    @Test fun theDocumentStepReturnsWhenTheFlagsReloadAfterTheFirstScreen() {
        host()
        liveResolution.value = com.dossiermd.data.FlagResolution.PENDING
        compose.waitForIdle()
        compose.onNodeWithText("Skip step").performScrollTo().performClick()
        compose.awaitText("Their name")
        liveResolution.value = com.dossiermd.data.FlagResolution.RESOLVED
        compose.waitForIdle()
        repeat(3) { compose.onNodeWithText("Skip step").performScrollTo().performClick() }
        compose.awaitText("Upload a document")
    }

    @Test fun targetsLeaveOutThePagesThatAreSwitchedOff() {
        host(goals = listOf("everyday"), usage = com.dossiermd.data.UsageOut(),
            flags = TEST_FEATURE_FLAGS + mapOf("nutrition" to false, "exercise" to false, "sleep" to false))
        skipBaseSteps()
        compose.onNodeWithText("Next").performScrollTo().performClick()
        compose.awaitText("Connect a device")
        compose.onNodeWithText("Skip step").performScrollTo().performClick()
        compose.awaitText("Set your targets")
        compose.onNodeWithText("Body weight goal", substring = true).assertExists()
        compose.onNodeWithText("Daily steps").assertExists()
        for (hidden in listOf("Daily calories", "Workouts per week", "Sleep target")) {
            compose.onNodeWithText(hidden, substring = true).assertDoesNotExist()
        }
    }

    @Test fun replaySetupPreTicksTheStoredGoals() {
        host(goals = listOf("documents"))
        skipBaseSteps()
        compose.onNodeWithText("Store documents").assertIsOn()
        compose.onNodeWithText("Manage a condition").assertIsOff()
    }

    @Test fun aOnePersonUnitIsNotOfferedTheFamilyGoal() {
        host(usage = com.dossiermd.data.UsageOut(member_seats = 1, members_used = 1, user_seats = 1, users_used = 1))
        // The member step is dropped on a one-person unit, so four base steps remain.
        repeat(4) { compose.onNodeWithText("Skip step").performScrollTo().performClick() }
        compose.awaitText(GOAL_GATE_TITLE)
        compose.onNodeWithText("Track my family").assertDoesNotExist()
        compose.onNodeWithText("Store documents").assertExists()
    }

    @Test fun skippingOverATypedPersonNameAsksFirstAndKeepEditingKeepsTheName() {
        host()
        compose.onNodeWithText("Skip step").performClick() // profile
        compose.awaitText("Their name")
        compose.onNodeWithText("Their name").performTextInput("Anna")
        compose.onNodeWithText("Skip step").performScrollTo().performClick()
        compose.awaitText(DISCARD_TITLE)
        compose.onNodeWithText(DISCARD_KEEP).performClick()
        compose.onNodeWithText(DISCARD_TITLE).assertDoesNotExist()
        compose.onNodeWithText("Anna").assertExists()
        compose.onNodeWithText("Skip step").performScrollTo().performClick()
        compose.awaitText(DISCARD_TITLE)
        compose.onNodeWithText(DISCARD_CONFIRM).performClick()
        compose.awaitText("Record a condition, medication or allergy")
    }

    @Test fun skippingOverATypedReadingAsksFirst() {
        host()
        repeat(3) { compose.onNodeWithText("Skip step").performScrollTo().performClick() }
        compose.awaitText("Log a measurement")
        compose.onNode(hasSetTextAction() and hasText("Value", substring = true)).performScrollTo().performTextInput("72")
        compose.onNodeWithText("Skip step").performScrollTo().performClick()
        compose.awaitText(DISCARD_TITLE)
    }

    // --- The record step's Medication type saves a real medication. TWIN: web GettingStartedWizard.test.tsx
    // "record step, Medication" / iOS OnboardingWriteSitesTests.

    private val metformin = """[{"id":"c1","name":"Metformin","kind":"medication","category":"other","form":"tablet","default_dose":500.0,"default_unit":"mg","unii":"9100L32L2N"}]"""

    private fun openMedicationForm() {
        host()
        repeat(2) { compose.onNodeWithText("Skip step").performScrollTo().performClick() }
        compose.awaitText("What is it? (e.g. Asthma)")
        compose.onNode(hasText("Medication") and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Add medication")
    }
    private fun typeMedication(name: String) =
        compose.onNode(hasSetTextAction() and hasText("Medication")).performScrollTo().performTextInput(name)
    private fun posts(path: String) = api.requestBodies.filter { it.first == "POST" && it.second == "$base/$path" }.map { it.third }

    @Test fun aMedicationPickedInTheRecordStepIsSavedAsARealMedicationWithoutAReminder() {
        api.on("$base/supplement-catalog", metformin)
            .onMethod("$base/supplements", "POST", """{"id":"med-1","member_id":"mem-1","kind":"medication","name":"Metformin"}""", statusCode = 201)
        openMedicationForm()
        typeMedication("metf")
        compose.waitUntilShowing(10_000) { compose.onAllNodesWithText("500 mg", substring = true).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("500 mg", substring = true).performScrollTo().performClick()
        compose.onNodeWithText("Add medication").performScrollTo().performClick()
        compose.awaitText("Log a measurement")

        val body = com.google.gson.JsonParser.parseString(posts("supplements").single()).asJsonObject
        assertEquals("medication", body["kind"].asString)
        assertEquals("Metformin", body["name"].asString)
        assertEquals(500.0, body["dose"].asDouble, 0.0)
        assertEquals("9100L32L2N", body["unii_code"].asString)
        assertFalse(body["schedule"].asJsonObject["remind"].asBoolean)
        assertTrue("no medication record is created", posts("records").isEmpty())
    }

    @Test fun aTypedNameIsKeptAcrossTypesAndALostSaveResendsTheSameMedication() {
        api.on("$base/supplement-catalog", "[]")
            .onMethod("$base/supplements", "POST", """{"id":"med-1","member_id":"mem-1","kind":"medication","name":"Family tonic"}""", statusCode = 201)
            .loseResponses("$base/supplements")
        host()
        repeat(2) { compose.onNodeWithText("Skip step").performScrollTo().performClick() }
        compose.awaitText("What is it? (e.g. Asthma)")
        compose.onNodeWithText("What is it? (e.g. Asthma)").performTextInput("Family tonic")
        compose.onNode(hasText("Medication") and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Family tonic")
        compose.onNodeWithText("Add medication").performScrollTo().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Condition").assertIsNotEnabled()
        compose.onNodeWithText("Skip step").assertIsNotEnabled()
        compose.retryUnknownWrite()
        compose.awaitText("Log a measurement")

        assertEquals(2, posts("supplements").size)
        assertEquals(1, posts("supplements").distinct().size)
        assertEquals(1, api.requestIdempotencyKeys.filter { it.first == "$base/supplements" }.distinct().size)
        assertTrue(posts("records").isEmpty())
    }

    @Test fun aMedicationConfirmedAfterTheWizardWasReopenedMovesItOn() {
        api.on("$base/supplement-catalog", "[]")
            .onMethod("$base/supplements", "POST", """{"id":"med-1","member_id":"mem-1","kind":"medication","name":"Tonic"}""", statusCode = 201)
            .loseResponses("$base/supplements")
        val vm = testViewModel(api.repository())
        val session = testSession(onboarding = mapOf("welcome" to "done"), unitSystem = "metric")
            .let { it.copy(me = it.me.copy(disclaimer_acknowledged_at = "2026-09-08T08:00:00Z")) }
        val open = androidx.compose.runtime.mutableStateOf(true)
        compose.renderScreen {
            GettingStartedCard(vm, session, open.value, listOf(MemberDto("mem-1", "Robert Ellison", is_self = true)),
                emptyList(), emptyList(), emptyList())
        }
        repeat(2) { compose.onNodeWithText("Skip step").performScrollTo().performClick() }
        compose.awaitText("What is it? (e.g. Asthma)")
        compose.onNode(hasText("Medication") and hasClickAction()).performScrollTo().performClick()
        typeMedication("Tonic")
        compose.onNodeWithText("Add medication").performScrollTo().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.runOnIdle { open.value = false }
        compose.waitForIdle()
        compose.onNodeWithText("Welcome to DossierMD").assertDoesNotExist()
        compose.runOnIdle { open.value = true }
        compose.awaitText("Tonic")
        compose.retryUnknownWrite()
        compose.awaitText("Log a measurement")
        assertEquals(1, api.requestIdempotencyKeys.filter { it.first == "$base/supplements" }.distinct().size)
    }

    @Test fun changingTheTypeEndsARefusedMedicationAttempt() {
        api.on("$base/supplement-catalog", "[]")
            .onMethod("$base/supplements", "POST", """{"detail":"Check the name."}""", statusCode = 422, bodyDelayMs = 500)
            .onMethod("$base/records", "POST", """{"id":"r1","member_id":"mem-1","record_type":"note","title":"Tonic"}""", statusCode = 201)
        openMedicationForm()
        typeMedication("Tonic")
        compose.onNodeWithText("Add medication").performScrollTo().performClick()
        // Cancel is there from the tap on, and the types stay locked until the refusal lands.
        compose.awaitText("Check the name.")
        compose.onNodeWithText("Note").performScrollTo().performClick()
        compose.awaitText("What is it? (e.g. Asthma)")
        compose.onNodeWithText("Save").performScrollTo().performClick()
        compose.awaitText("Log a measurement")
        assertEquals(1, posts("records").size)
    }

    @Test fun medicationIsNotOfferedWhileTheFeatureIsOff() {
        host(flags = TEST_FEATURE_FLAGS + ("medications" to false))
        repeat(2) { compose.onNodeWithText("Skip step").performScrollTo().performClick() }
        compose.awaitText("Record a condition or allergy")
        compose.onNodeWithText("Medication").assertDoesNotExist()
        compose.onNodeWithText("Allergy").assertExists()
    }

    /** First run (not a replay): the card decides for itself whether to open. */
    private fun firstRun(medications: List<com.dossiermd.data.SupplementOut>?, units: String? = null) {
        val vm = testViewModel(api.repository())
        val session = testSession(onboarding = emptyMap()).let { it.copy(me = it.me.copy(disclaimer_acknowledged_at = "2026-09-08T08:00:00Z", unit_system = units)) }
        compose.renderScreen {
            GettingStartedCard(vm, session, false, listOf(MemberDto("mem-1", "Robert Ellison", is_self = true)),
                emptyList(), emptyList(), emptyList(), medications)
        }
        compose.waitForIdle()
    }

    @Test fun aSavedMedicationKeepsTheRecordStepDoneAfterAReload() {
        firstRun(listOf(com.dossiermd.data.SupplementOut(id = "med-1", member_id = "mem-1", kind = "medication", name = "Metformin")))
        compose.onNodeWithText("Welcome to DossierMD").assertDoesNotExist()
    }

    @Test fun theWizardWaitsForTheMedicationRead() {
        firstRun(null)
        compose.onNodeWithText("Welcome to DossierMD").assertDoesNotExist()
    }

    @Test fun anEmptySpaceStillOpensTheWizard() {
        firstRun(emptyList())
        compose.awaitText("Welcome to DossierMD")
    }

    /** The units are the first thing setup saves: an account that has them is not new, even with nothing else in it. */
    @Test fun anAccountWithItsUnitsIsNotSetUpAgain() {
        firstRun(emptyList(), units = "metric")
        compose.onNodeWithText("Welcome to DossierMD").assertDoesNotExist()
    }

    @Test fun turningThePhoneKeepsSetupOnItsStep() {
        val vm = testViewModel(api.repository())
        val base = testSession(onboarding = emptyMap()).let { it.copy(me = it.me.copy(disclaimer_acknowledged_at = "2026-09-08T08:00:00Z", unit_system = null)) }
        val session = mutableStateOf(base)
        val online = mutableStateOf(true)
        val restoration = androidx.compose.ui.test.junit4.StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { GettingStartedCard(vm, session.value, false, listOf(MemberDto("mem-1", "Robert Ellison", is_self = true)),
                emptyList(), emptyList(), emptyList(), mayOpen = online.value) }
        }
        compose.awaitText("Measurement units")
        compose.runOnIdle { session.value = base.copy(me = base.me.copy(unit_system = "metric")) }
        compose.awaitText("Complete your profile")
        compose.onNodeWithText("Skip step").performScrollTo().performClick()
        compose.awaitText("Add a family member")
        restoration.emulateSavedInstanceStateRestore()
        compose.awaitText("Add a family member")
        compose.runOnIdle { online.value = false }
        compose.awaitText("Add a family member")
    }

    @Test fun whatWasSavedStaysInTheRecapWhenThePhoneIsTurned() {
        val restoration = androidx.compose.ui.test.junit4.StateRestorationTester(compose)
        lateinit var items: androidx.compose.runtime.snapshots.SnapshotStateList<RecapItem>
        restoration.setContent {
            items = androidx.compose.runtime.saveable.rememberSaveable(saver = RecapItemsSaver) { androidx.compose.runtime.mutableStateListOf() }
        }
        val saved = listOf(RecapItem("member", "p2", "Anna", "person/p2"), RecapItem("record", "", "Asthma", "records"))
        compose.runOnIdle { items.addAll(saved) }
        restoration.emulateSavedInstanceStateRestore()
        compose.runOnIdle { assertEquals(saved, items.toList()) }
    }

    // --- The measurement units are required. TWIN: web GettingStartedWizard.test.tsx "required basics".

    private fun unitsNotChosen(): MainViewModel {
        val session = testSession(onboarding = emptyMap(), unitSystem = null)
            .let { it.copy(me = it.me.copy(disclaimer_acknowledged_at = "2026-09-08T08:00:00Z")) }
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        compose.renderScreen {
            val live = (vm.auth as AuthState.LoggedIn).session
            GettingStartedCard(vm, live, false, listOf(MemberDto("mem-1", "Robert Ellison", is_self = true)),
                emptyList(), emptyList(), emptyList())
        }
        compose.awaitText("Measurement units")
        return vm
    }

    private fun pressBack() {
        val dialog = org.robolectric.shadows.ShadowDialog.getLatestDialog() as androidx.activity.ComponentDialog
        compose.runOnUiThread { dialog.onBackPressedDispatcher.onBackPressed() }
        compose.waitForIdle()
    }

    @Test fun theSetupCannotBeLeftBeforeTheUnitsAreChosen() {
        unitsNotChosen()
        compose.onNodeWithText("Get started").assertIsNotEnabled()
        for (way in listOf("Skip step", "Finish later")) compose.onNodeWithText(way).assertDoesNotExist()
        compose.onNodeWithText("Sign out").assertExists()
        pressBack()
        compose.onNodeWithText("Measurement units").assertExists()
        assertTrue(patchBodies().toString(), patchBodies().none { it.contains("welcome") })
    }

    @Test fun choosingUnitsSavesThemAndOpensTheOptionalSteps() {
        unitsNotChosen()
        api.onMethod("me", "PATCH", com.google.gson.Gson().toJson(
            testSession(onboarding = emptyMap(), unitSystem = "imperial").me.copy(disclaimer_acknowledged_at = "2026-09-08T08:00:00Z")))
        compose.onNodeWithText("Imperial (lb, in, °F)").performClick()
        compose.onNodeWithText("Get started").performClick()
        compose.awaitText("Complete your profile")
        val body = com.google.gson.JsonParser.parseString(patchBodies().single()).asJsonObject
        assertEquals("imperial", body["unit_system"].asString)
        assertEquals("f", body["temperature_unit"].asString)
        compose.onNodeWithText("Finish later").performClick()
        compose.onNodeWithText("Welcome to DossierMD").assertDoesNotExist()
        compose.waitUntilShowing(10_000) { patchBodies().any { it.contains("\"welcome\":\"skipped\"") } }
    }

    @Test fun theFirstReadingIsAskedForInTheChosenUnits() {
        val vm = testViewModel(api.repository())
        val session = testSession(onboarding = emptyMap(), unitSystem = "imperial")
            .let { it.copy(me = it.me.copy(disclaimer_acknowledged_at = "2026-09-08T08:00:00Z", temperature_unit = "f")) }
        compose.renderScreen {
            GettingStartedCard(vm, session, true, listOf(MemberDto("mem-1", "Robert Ellison", is_self = true)),
                emptyList(), emptyList(), emptyList())
        }
        repeat(3) { compose.onNodeWithText("Skip step").performScrollTo().performClick() }
        compose.awaitText("Value (lb)")
        compose.onNodeWithText("Temperature").performScrollTo().performClick()
        compose.awaitText("Value (°F)")
    }

    @Test fun aFailedUnitsSaveStaysOnTheUnits() {
        unitsNotChosen()
        api.onMethod("me", "PATCH", "{}", statusCode = 503)
        compose.onNodeWithText("Metric (kg, cm, °C)").performClick()
        compose.onNodeWithText("Get started").performClick()
        compose.awaitText("Couldn't save your units. Try again.")
        compose.onNodeWithText("Get started").assertIsEnabled()
        compose.onNodeWithText("Finish later").assertDoesNotExist()
        compose.capture("onboarding-units-failed")
    }
}
