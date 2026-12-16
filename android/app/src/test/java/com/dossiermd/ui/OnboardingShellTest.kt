package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MemberDto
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

private val MANAGER = GoalContext(canManage = true, soloMembers = false, soloUsers = false, emailInEnabled = true)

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
        val member = GoalContext(canManage = false, soloMembers = false, soloUsers = false, emailInEnabled = false)
        assertEquals(base + "goals" + "moreDocuments" + "recap", wizardKeys(base, listOf("documents"), member))
        val keys = wizardKeys(base, listOf("condition", "family", "documents", "everyday"), member)
        assertTrue(keys.none { it in setOf("device", "invite", "emailIn") })
    }

    @Test fun theGatePreTicksStoredGoalsAndDropsUnknownOrUnofferedOnes() {
        assertEquals(listOf("condition", "documents"), gateSelection(listOf("documents", "bogus", "condition"), MANAGER))
        val solo = GoalContext(canManage = true, soloMembers = true, soloUsers = true, emailInEnabled = true)
        assertEquals(listOf("condition"), gateSelection(listOf("family", "condition"), solo))
        assertEquals(emptyList<String>(), gateSelection(null, MANAGER))
        assertEquals(emptyList<String>(), gateSelection("family", MANAGER))
    }

    @Test fun togglingKeepsRegistryOrderAndIgnoresAnOfferedOutGoal() {
        assertEquals(listOf("condition", "everyday"), toggleGoal(listOf("everyday"), "condition", MANAGER))
        assertEquals(listOf("everyday"), toggleGoal(listOf("condition", "everyday"), "condition", MANAGER))
        val solo = GoalContext(canManage = true, soloMembers = true, soloUsers = true, emailInEnabled = true)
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

    @Test fun theSheetMayNotSlideAwayOverTypedInputAnUnconfirmedSaveOrASaveInFlight() {
        assertFalse(sheetHideBlocked(dirty = false, unresolved = false, busy = false))
        assertTrue(sheetHideBlocked(dirty = true, unresolved = false, busy = false))
        assertTrue(sheetHideBlocked(dirty = false, unresolved = true, busy = false))
        assertTrue(sheetHideBlocked(dirty = false, unresolved = false, busy = true))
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
        assertEquals("Pick daily goals for steps, sleep, calories and weight. All optional.",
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
            .onMethod("me", "PATCH", "{}")
    }

    @After fun teardown() {
        api.stop()
        ActivePerson.memberId = null
        OfflineState.markOnline()
    }

    private fun host(goals: List<String> = emptyList(), usage: com.dossiermd.data.UsageOut? = null, flags: Map<String, Boolean>? = null) {
        val vm = testViewModel(api.repository())
        val session = testSession(onboarding = emptyMap(), usage = usage).let { s ->
            s.copy(
                me = s.me.copy(disclaimer_acknowledged_at = "2026-09-08T08:00:00Z", goals = goals),
                featureFlags = flags ?: s.featureFlags,
            )
        }
        val self = MemberDto("mem-1", "Robert Ellison", is_self = true)
        compose.renderScreen { GettingStartedCard(vm, session, true, listOf(self), emptyList(), emptyList(), emptyList()) }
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
}
