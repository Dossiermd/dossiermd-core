package com.dossiermd.ui

import androidx.activity.OnBackPressedDispatcher
import androidx.activity.compose.LocalOnBackPressedDispatcherOwner
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.input.InputMode
import androidx.compose.ui.input.InputModeManager
import androidx.compose.ui.platform.LocalInputModeManager
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session
import com.dossiermd.data.TokenPair
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.ui.theme.DossierMDTheme
import java.time.LocalDate
import javax.crypto.spec.SecretKeySpec
import org.junit.After
import org.junit.Assert
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowToast

/**
 * The add sheet's targets, tapped through the real shell.
 *
 * `QuickAddTargetRedesignTest` proves the registry offers the right things; this proves each one
 * is a door that opens. The failure it exists to catch is the one the branch actually shipped:
 * a card that navigates somewhere and opens no form, leaving `PendingAdd.target` set for the next
 * screen to pick up. Asserting that a label is tappable would not have caught it — "Log a dose"
 * was tappable the whole time — so every case here follows the tap to the destination's own entry
 * surface (`entry-page` for a `FullPageForm`/`EntryPage`, `editor-surface` for `EditorDialog`) and
 * checks the intent was consumed exactly once.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class QuickAddShellTargetTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()

    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val day = LocalDate.of(2026, 9, 7)

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        // Permissive on purpose (the JourneyInventoryTest precedent): this is about which doors
        // open, not about what is behind them. The regimen fixture supplies the roster the sheet
        // labels itself with and the medications the destination lists.
        api = FakeApi()
            .withMedicationIntegrationFixture(day)
            .on("$base/notifications", "[]")
            .on("$base/usage", "{}")
            .on(
                "$base/tree",
                """{"root_member_id":"mem-1","nodes":[
                  {"id":"mem-1","display_name":"Maya Ellison","is_self":true,"degree":0,"generation":0},
                  {"id":"mem-2","display_name":"Robert Ellison","degree":1,"generation":0}],"edges":[]}""",
            )
            .on(
                "$base/tree/connected",
                """{"root_logical_id":"mem-1","units":[{"family_id":"$FAMILY_ID","name":"Ellison household"}],"nodes":[],"edges":[]}""",
            )
            .on("$base/family-history", """{"entries":[]}""")
            .on("$base/records", "[]")
            // The shell now starts on Home rather than Me, and Home rides in `add-sheet-light`
            // behind the sheet's full-screen window. Its metric cards read the rollup, whose shape
            // is an OBJECT — the permissive `[]` fallback does not parse, so without this the
            // golden photographs the sheet over three "Couldn't load" cards.
            .on(
                "$base/measurements/daily",
                """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[]}""",
            )
    }

    @After fun teardown() {
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        ShadowToast.reset()
    }

    private lateinit var back: OnBackPressedDispatcher
    private lateinit var vm: MainViewModel
    private lateinit var inputMode: InputModeManager

    private fun render(
        session: Session = testSession(),
        widthDp: Int = PHONE_WIDTH_DP,
        repository: DossierMDRepository = api.repository(),
        afterLogin: () -> Unit = {},
    ) {
        vm = compose.loggedInTestViewModel(repository, session)
        afterLogin()
        showShell(session, widthDp)
    }

    private fun showShell(session: Session, widthDp: Int) {
        compose.renderScreen(widthDp = widthDp, heightDp = 1200) {
            inputMode = LocalInputModeManager.current
            back = LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            DossierMDTheme {
                // A fixed day: Today's date line sits behind the sheet in its golden.
                MainShell(
                    vm, AuthState.LoggedIn(session), foregroundServices = false,
                    homeToday = { java.time.LocalDate.of(2026, 9, 7) },
                )
            }
        }
        compose.waitForIdle()
    }

    private fun openSheet() {
        compose.onNodeWithContentDescription("Add something").performClick()
        compose.awaitText("Add something")
    }

    private fun holdAdd() {
        compose.onNodeWithContentDescription("Add something").performTouchInput { longClick() }
    }

    @Test fun holdingAddOpensListeningWithoutTheSheetOrAWrite() {
        enableSpeechRecognition()
        render()
        awaitVoiceRoster()
        holdAdd()
        compose.awaitText("Listening for Maya")
        compose.onNodeWithText("Recording for", substring = false).assertExists()
        compose.onNodeWithContentDescription("Finish speaking").assertExists()
        compose.onNodeWithText("Add something").assertDoesNotExist()
        Assert.assertTrue(api.requestBodies.none { it.first == "POST" })
    }

    @Test fun holdingRailAddAlsoOpensListening() {
        enableSpeechRecognition()
        render(widthDp = 700)
        awaitVoiceRoster()
        holdAdd()
        compose.awaitText("Listening for Maya")
        compose.onNodeWithText("Add something").assertDoesNotExist()
    }

    private fun awaitVoiceRoster() {
        // Home itself has no person chip; Track exposes the shell's loaded roster before
        // returning to Today and exercising the same Add control and voice callback.
        compose.onNode((hasText("Track") or hasContentDescription("Track")) and isSelectable()).performClick()
        compose.awaitText("Maya")
        compose.onNode((hasText("Today") or hasContentDescription("Today")) and isSelectable()).performClick()
    }

    @Test fun holdingAddInDemoOpensTheSheet() {
        val session = testSession().let { it.copy(me = it.me.copy(is_demo = true)) }
        render(session)
        holdAdd()
        compose.awaitText("Add something")
        compose.onNodeWithText("Just say it").assertDoesNotExist()
        compose.onNodeWithText("Recording for Maya").assertDoesNotExist()
    }

    @Test fun holdingAddWithVoiceOffOpensTheSheet() {
        render(testSession().copy(featureFlags = mapOf("voice" to false)))
        holdAdd()
        compose.awaitText("Add something")
        compose.onNodeWithText("Just say it").assertDoesNotExist()
        compose.onNodeWithText("Recording for Maya").assertDoesNotExist()
    }

    @Test fun holdingAddWithoutATargetOpensTheSheet() {
        api.on("$base/members", "[]")
        render(testSession(selfMemberId = null))
        holdAdd()
        compose.awaitText("Add something")
        compose.onNodeWithText("Just say it").assertDoesNotExist()
        compose.onNodeWithText("Start speaking").assertDoesNotExist()
    }

    @Test fun viewerHasNoAddActionOrVoice() {
        render(testSession(role = "viewer"))
        compose.onNodeWithContentDescription("Add something").assertDoesNotExist()
        compose.onNodeWithText("Recording for Maya").assertDoesNotExist()
        Assert.assertTrue(api.requestBodies.none { it.first == "POST" })
    }

    @Test fun sheetVoiceOpensIdleAfterDismissingAHoldCapture() {
        enableSpeechRecognition()
        render()
        awaitVoiceRoster()
        holdAdd()
        compose.awaitText("Listening for Maya")
        compose.onNodeWithText("Cancel", substring = false).performClick()
        openSheet()
        compose.onNodeWithText("Just say it").performClick()
        compose.awaitText("Recording for Maya")
        compose.onNodeWithContentDescription("Start speaking").assertExists()
        compose.onNodeWithContentDescription("Finish speaking").assertDoesNotExist()
    }

    /**
     * Tap a target and wait for the destination's own entry surface.
     *
     * Matched inside the sheet's own window: the page behind it is live, and a loaded regimen row
     * carries the tag "Medication" in its merged text, so an unqualified matcher picks up five
     * nodes the moment the Me card settles. The wait is on the destination's TAG, so a screen
     * that merely navigated cannot satisfy it with a heading that happens to match.
     */
    private fun tapTarget(label: String, surface: String) {
        compose.onNode(hasText(label, substring = false) and hasClickAction() and hasAnyAncestor(isDialog()))
            .performScrollTo()
            .performClick()
        compose.waitUntil(20_000) {
            compose.onAllNodesWithTag(surface).fetchSemanticsNodes().isNotEmpty()
        }
        // Consumed exactly once: left set, the next screen to mount would open its own form.
        Assert.assertNull("The destination did not consume the quick-add intent", PendingAdd.target)
    }

    /** The form's own text, not the screen's: "Add medication" is also the regimen screen's
     *  pinned footer action, and a match on the page behind the form would prove nothing. */
    private fun inSurface(surface: String, text: String) = compose.onNode(
        hasText(text, substring = false) and hasAnyAncestor(hasTestTag(surface)),
    )

    @Test fun medicationOpensTheRegimenAddFormForTheSelectedPerson() {
        render()
        openSheet()
        compose.awaitText("For Maya Ellison")
        compose.onNode(hasText("For Maya Ellison", substring = true) and hasAnyAncestor(isDialog())).assertExists()
        tapTarget("Medication", "entry-page")
        // The sheet gives the title and submit action the same kind-specific vocabulary.
        val addMedication = hasText("Add medication", substring = false) and hasAnyAncestor(hasTestTag("entry-page"))
        val button = SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Button)
        compose.onNode(addMedication and hasClickAction().not()).assertExists()
        compose.onNode(addMedication and button and hasClickAction()).assertIsNotEnabled()
        Assert.assertTrue(
            "Opening a form must not write a regimen",
            api.requestBodies.none { it.first == "POST" && it.second.contains("/supplements") },
        )
    }

    /**
     * The owner's report, end to end: "+" → Dose → a dose form, in two taps.
     *
     * Before this, `dose` had no consumer anywhere in the app — Search's "Log a dose" set the key
     * and landed the user on a profile page with nothing open. The form is the TRACKED-dose sheet
     * (a quick-add dose is one of the person's own medications or
     * supplements, so it counts toward adherence), never the free-text one-off dose form.
     */
    @Test fun doseOpensTheTrackedDoseSheetForTheSelectedPerson() {
        render()
        openSheet()
        tapTarget("Dose", QUICK_DOSE_SHEET_TAG)
        inSurface(QUICK_DOSE_SHEET_TAG, "Log a dose").assertExists()
        inSurface(QUICK_DOSE_SHEET_TAG, "Log dose").assertExists()
        Assert.assertTrue(
            "Opening the dose sheet must not log a dose",
            api.requestBodies.none { it.first == "POST" && (it.second.endsWith("/doses") || it.second.endsWith("/log")) },
        )
    }

    /** A pick is what Today's Quick log learns from: the sheet and Today's tiles share one capture path, and
     *  that path records the pick for the signed-in user. */
    @Test fun aPickIsRecordedForTheQuickLogRanking() {
        render()
        openSheet()
        tapTarget("Medication", "entry-page")
        compose.waitUntil(10_000) {
            decodeQuickLogUsage(kotlinx.coroutines.runBlocking { vm.repo.tokens.quickLogUsageRaw("user-1") })
                .any { it.key == "medication" }
        }
    }

    @Test fun personOpensTheAddPersonEditorOnTheTree() {
        render()
        openSheet()
        tapTarget("Person", "editor-surface")
        inSurface("editor-surface", "Add a person").assertExists()
    }

    /** Reading is the one target whose route IS the form, so it has no key to consume — and the
     *  shell must therefore not leave one set. */
    @Test fun readingOpensTheManualReadingPageAndLeavesNoStaleIntent() {
        render()
        openSheet()
        tapTarget("Reading", "entry-page")
        inSurface("entry-page", "Log a reading").assertExists()
    }

    @Test fun readingBackReturnsToTheReattachedAddOnTrack() {
        render()
        openSheet()
        tapTarget("Reading", "entry-page")
        compose.runOnIdle { back.onBackPressed() }
        awaitReadingClosed()
        Assert.assertTrue(api.requestBodies.none { it.first == "POST" })
    }

    @Test fun readingCancelReturnsToAddOnTrackWithoutWriting() {
        render()
        openSheet()
        tapTarget("Reading", "entry-page")
        compose.onNodeWithContentDescription("Close").performClick()
        awaitReadingClosed()
        Assert.assertTrue(api.requestBodies.none { it.first == "POST" })
    }

    @Test fun confirmedReadingReturnsToTrackWithExactlyOneWrite() {
        api.onMethod("$base/measurements", "POST", """{"id":"reading-1"}""", statusCode = 201)
        render()
        openSheet()
        tapTarget("Reading", "entry-page")
        enterReading()
        compose.onNodeWithText("Save reading").performClick()
        awaitReadingClosed()
        Assert.assertEquals(1, api.requestBodies.count { it.first == "POST" && it.second == "$base/measurements" })
    }

    @Test fun unknownSaveKeepEditingAndRetryRetainFocusAndOriginalWrite() {
        api.onMethod("$base/measurements", "POST", """{"detail":"Unavailable"}""", statusCode = 503)
        render()
        openSheet()
        tapTarget("Reading", "entry-page")
        enterReading()
        compose.onNodeWithText("Save reading").performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        val first = api.requestBodies.single { it.first == "POST" && it.second == "$base/measurements" }.third
        val firstKey = api.requestIdempotencyKeys.single { it.first == "$base/measurements" }.second
        // Keyboard activation: under NATIVE graphics the window is in Touch mode, where a plain
        // icon button cannot hold focus, and a touch would return it there.
        compose.runOnIdle { Assert.assertTrue(inputMode.requestInputMode(InputMode.Keyboard)) }
        compose.onNodeWithContentDescription("Close").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
        compose.onNodeWithContentDescription("Close").assertIsFocused()
        compose.onNodeWithContentDescription("Close").performSemanticsAction(SemanticsActions.OnClick) { it() }
        compose.awaitText("Keep editing")
        compose.onNodeWithText("Keep editing").performSemanticsAction(SemanticsActions.OnClick) { it() }
        compose.waitUntil { compose.onAllNodesWithText("Keep editing").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithContentDescription("Close").assertIsFocused()
        Assert.assertEquals(1, api.requestBodies.count { it.first == "POST" })
        api.onMethod("$base/measurements", "POST", """{"id":"reading-1","idempotent_replay":true}""", statusCode = 201)
        OfflineState.markOnline()
        compose.onNodeWithText("Retry", substring = false).performClick()
        awaitReadingClosed()
        Assert.assertEquals(listOf(first, first), api.requestBodies.filter { it.first == "POST" }.map { it.third })
        Assert.assertEquals(listOf(firstKey, firstKey), api.requestIdempotencyKeys.filter { it.first == "$base/measurements" }.map { it.second })
    }

    @Test fun doseToNewMedicationReturnsToOriginalAddOnlyAfterFinalClose() {
        render()
        compose.runOnIdle { Assert.assertTrue(inputMode.requestInputMode(InputMode.Touch)) }
        compose.onNodeWithContentDescription("Add something").performTouchInput { click() }
        compose.awaitText("Add something")
        tapTarget("Dose", QUICK_DOSE_SHEET_TAG)
        compose.awaitText("Add a new medication")
        compose.onNodeWithText("Add a new medication").performScrollTo().performTouchInput { click() }
        compose.waitUntil { compose.onAllNodesWithTag("entry-page").fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithContentDescription("Add something").assertIsNotFocused()
        compose.onNodeWithContentDescription("Close").performTouchInput { click() }
        compose.waitUntil { compose.onAllNodesWithTag("entry-page").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithContentDescription("Add something").assertIsFocused()
        compose.runOnIdle { Assert.assertEquals(InputMode.Touch, inputMode.inputMode) }
        Assert.assertTrue(api.requestBodies.none { it.first == "POST" })
    }

    @Test fun workoutQuickAddKeepsAddSuspendedUntilTheOnlineEditorCloses() {
        render()
        compose.runOnIdle { Assert.assertTrue(inputMode.requestInputMode(InputMode.Touch)) }
        compose.onNodeWithContentDescription("Add something").performTouchInput { click() }
        compose.awaitText("Add something")
        compose.onNode(hasText("Workout", substring = false) and hasAnyAncestor(isDialog()))
            .performScrollTo().performTouchInput { click() }
        compose.awaitText("Log a workout")
        Assert.assertNull(PendingAdd.target)
        compose.onNodeWithContentDescription("Add something").assertIsNotFocused()

        compose.onNodeWithContentDescription("Close the workout editor").performTouchInput { click() }
        compose.waitUntil { compose.onAllNodesWithText("Log a workout", substring = false).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithContentDescription("Add something").assertIsFocused()
        compose.runOnIdle { Assert.assertEquals(InputMode.Touch, inputMode.inputMode) }
        Assert.assertTrue(api.requestBodies.none { it.first == "POST" })
    }

    @Test fun workoutQuickAddKeepsAddSuspendedUntilTheOfflineEditorCloses() {
        val vault = OfflineVault(temp.newFolder("offline-workout")) {
            SecretKeySpec(ByteArray(32) { 5 }, "AES")
        }
        val repository = api.repository(vault)
        render(repository = repository, afterLogin = {
            vault.setActiveScope("user-1", FAMILY_ID)
            vault.write(
                "user-1",
                FAMILY_ID,
                VaultDatasets.MEMBERS,
                """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""",
            )
            OfflineState.markOffline(1L)
        })
        compose.runOnIdle { Assert.assertTrue(inputMode.requestInputMode(InputMode.Touch)) }
        compose.onNodeWithContentDescription("Add something").performTouchInput { click() }
        compose.awaitText("Add something")
        compose.onNode(hasText("Workout", substring = false) and hasAnyAncestor(isDialog()))
            .performScrollTo().performTouchInput { click() }
        compose.awaitText("Log a workout")
        Assert.assertNull(PendingAdd.target)
        compose.onNodeWithContentDescription("Add something").assertIsNotFocused()

        compose.onNodeWithContentDescription("Close the workout editor").performTouchInput { click() }
        compose.waitUntil { compose.onAllNodesWithText("Log a workout", substring = false).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithContentDescription("Add something").assertIsFocused()
        compose.runOnIdle { Assert.assertEquals(InputMode.Touch, inputMode.inputMode) }
        Assert.assertTrue("offline quick-add must not write: ${api.requestBodies}", api.requestBodies.none { it.first == "POST" })
    }

    @Test fun measurementQuickAddContinuesToReadingWithoutRestoringAddMidChain() {
        api.on(
            "$base/members",
            """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""",
            bodyDelayMs = 2_500,
        )
        ActivePerson.memberId = null
        render(session = testSession(selfMemberId = null))
        compose.runOnIdle { Assert.assertTrue(inputMode.requestInputMode(InputMode.Touch)) }
        compose.onNodeWithContentDescription("Add something").performTouchInput { click() }
        compose.awaitText("Add something")
        compose.onNode(hasText("For Maya Ellison", substring = true) and hasAnyAncestor(isDialog())).assertDoesNotExist()
        compose.onNode(hasText("Reading", substring = false) and hasAnyAncestor(isDialog()))
            .performScrollTo().performTouchInput { click() }
        compose.waitUntil(20_000) { compose.onAllNodesWithTag("entry-page").fetchSemanticsNodes().isNotEmpty() }
        Assert.assertNull("The destination did not consume the quick-add intent", PendingAdd.target)
        inSurface("entry-page", "Log a reading").assertExists()
        // The full-page reading route hides the shell bar, so Add is absent here, not merely unfocused.
        compose.onAllNodes(hasContentDescription("Add something") and isFocused()).assertCountEquals(0)

        compose.onNodeWithContentDescription("Close").performTouchInput { click() }
        compose.waitUntil { compose.onAllNodesWithTag("entry-page").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithContentDescription("Add something").assertIsFocused()
        compose.runOnIdle { Assert.assertEquals(InputMode.Touch, inputMode.inputMode) }
        Assert.assertTrue(api.requestBodies.none { it.first == "POST" })
    }

    /** Add → Document: the upload sheet claims the routed launch (it used to be a bare sheet, so the
     *  launch stayed pending and the library's next sheet returned focus to Add instead). */
    @Test fun documentQuickAddSheetReturnsToAddAndTheLibrarysNextSheetKeepsItsOwnLaunch() {
        render()
        openSheet()
        tapSheetTarget("Document")
        awaitInDialog("Add a document")
        Assert.assertNull("The destination did not consume the quick-add intent", PendingAdd.target)
        compose.onNodeWithContentDescription("Add something").assertIsNotFocused()
        closeDialogWith("Cancel")
        compose.onNodeWithContentDescription("Add something").assertIsFocused()

        val scan = hasText("Scan a document", substring = false) and hasClickAction() and hasAnyAncestor(isDialog()).not()
        compose.waitUntil(20_000) { compose.onAllNodes(scan).fetchSemanticsNodes().isNotEmpty() }
        // Keyboard activation throughout: a touch would return to Touch mode, where a plain button
        // cannot hold focus, and the check would prove nothing about which launcher was kept.
        compose.runOnIdle { Assert.assertTrue(inputMode.requestInputMode(InputMode.Keyboard)) }
        compose.onNode(scan).performSemanticsAction(SemanticsActions.RequestFocus) { it() }
        compose.onNode(scan).assertIsFocused()
        compose.onNode(scan).performSemanticsAction(SemanticsActions.OnClick) { it() }
        awaitInDialog("Add a document")
        activateInDialog("Cancel")
        // Its own launch, not the stranded one: the launcher is restored where the shell's root
        // capture reaches it, else this route's heading; Add (the stranded launcher) never.
        assertReturnedLocally(scan, heading("Documents"))
        assertNoWrites()
    }

    /** The upload sheet's "Folder or scan series" replaces it with the collection sheet: one chain,
     *  so only that sheet's final close returns to Add. */
    @Test fun documentScanSeriesKeepsTheOriginalAddUntilTheCollectionSheetCloses() {
        render()
        openSheet()
        tapSheetTarget("Document")
        awaitInDialog("Add a document")
        compose.onNode(hasText("Folder or scan series", substring = false) and hasClickAction() and hasAnyAncestor(isDialog()))
            .performScrollTo()
            .performClick()
        awaitInDialog("Upload a scan or folder")
        compose.onNodeWithContentDescription("Add something").assertIsNotFocused()
        closeDialogWith("Close")
        compose.onNodeWithContentDescription("Add something").assertIsFocused()
        assertNoWrites()
    }

    /** Add → Cycle day opens the INLINE day editor, which no presentation owns: the routed launch
     *  expires, the arrival heading takes focus, and the page's next dialog keeps its own launch. */
    @Test fun cycleQuickAddFocusesTheArrivalHeadingAndTheNextDialogKeepsItsOwnLaunch() {
        render()
        // After render: the account format is published, so this is the day the screen opens on.
        val loggedToday = today()
        api.on("$base/cycle-logs", """[{"id":"c1","member_id":"mem-1","logged_on":"$loggedToday","flow":"light","symptoms":[]}]""")
            .on("$base/pregnancies", "[]")
            .on("$base/cycle-preference", """{"member_id":"mem-1","expected_cycle_length":28,"expected_period_length":5}""")
        openSheet()
        tapSheetTarget("Cycle day")
        val clear = hasText("Clear this day", substring = false) and hasClickAction()
        compose.waitUntil(20_000) { compose.onAllNodes(clear).fetchSemanticsNodes().isNotEmpty() }
        Assert.assertNull("The destination did not consume the quick-add intent", PendingAdd.target)
        compose.onNode(heading("Cycle")).assertIsFocused()
        compose.onNodeWithContentDescription("Add something").assertIsNotFocused()

        compose.runOnIdle { Assert.assertTrue(inputMode.requestInputMode(InputMode.Keyboard)) }
        compose.onNode(clear).performScrollTo()
        compose.onNode(clear).performSemanticsAction(SemanticsActions.RequestFocus) { it() }
        compose.onNode(clear).assertIsFocused()
        compose.onNode(clear).performSemanticsAction(SemanticsActions.OnClick) { it() }
        awaitInDialog("Delete this day?")
        activateInDialog("Cancel")
        assertReturnedLocally(clear, heading("Cycle"))
        assertNoWrites()
    }

    /** A destination that renders a gate (here offline-unavailable: the tree is not cached) composes
     *  no consumer. The shell's resume backstop expires the launch: the gate's heading is focused. */
    @Test fun offlineGatedDestinationExpiresTheRoutedLaunchAndFocusesItsHeading() {
        render()
        openSheet()
        compose.runOnIdle { OfflineState.markOffline(1L) }
        tapSheetTarget("Person")
        compose.waitUntil(20_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        val gateHeading = heading("Family tree")
        compose.waitUntil(20_000) { compose.onAllNodes(gateHeading).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(hasText("You're offline", substring = false)).assertExists()
        compose.onNode(gateHeading).assertIsFocused()
        compose.onNodeWithContentDescription("Add something").assertIsNotFocused()
        assertNoWrites()
    }

    private fun tapSheetTarget(label: String) {
        compose.onNode(hasText(label, substring = false) and hasClickAction() and hasAnyAncestor(isDialog()))
            .performScrollTo()
            .performClick()
    }

    private fun awaitInDialog(text: String) = compose.waitUntil(20_000) {
        compose.onAllNodes(hasText(text, substring = false) and hasAnyAncestor(isDialog())).fetchSemanticsNodes().isNotEmpty()
    }

    private fun closeDialogWith(label: String) {
        compose.onNode(hasText(label, substring = false) and hasClickAction() and hasAnyAncestor(isDialog())).performClick()
        compose.waitUntil(10_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
    }

    /** The keyboard/accessibility activation of a dialog action: no touch, so the input mode stays. */
    private fun activateInDialog(label: String) {
        compose.onNode(hasText(label, substring = false) and hasClickAction() and hasAnyAncestor(isDialog()))
            .performSemanticsAction(SemanticsActions.OnClick) { it() }
        compose.waitUntil(10_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
    }

    private fun heading(text: String) = hasText(text, substring = false) and SemanticsMatcher.keyIsDefined(SemanticsProperties.Heading)

    /** After a dialog on the destination closes: focus is on [launcher] or the route [fallback]. */
    private fun assertReturnedLocally(launcher: SemanticsMatcher, fallback: SemanticsMatcher) {
        compose.waitForIdle()
        val local = compose.onAllNodes((launcher or fallback) and isFocused()).fetchSemanticsNodes()
        Assert.assertEquals("focus must return to the launcher or this route's heading", 1, local.size)
        compose.onNodeWithContentDescription("Add something").assertIsNotFocused()
    }

    private fun assertNoWrites() = Assert.assertTrue(
        "opening and dismissing must not write: ${api.requestBodies.map { it.first + " " + it.second }}",
        api.requestBodies.none { it.first in setOf("POST", "PUT", "PATCH", "DELETE") },
    )

    private fun enterReading() {
        compose.onNodeWithContentDescription("Systolic value").performTextReplacement("128")
        compose.onNodeWithContentDescription("Diastolic value").performTextReplacement("82")
    }

    /** The reading page hides the shell bar; its final close waits for the bar's Add to come back
     *  (bounded) and returns there, like every other quick-add chain, with Track still selected. */
    private fun awaitReadingClosed() {
        compose.waitUntil(10_000) { compose.onAllNodesWithTag("entry-page").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithContentDescription("Add something").assertIsFocused()
        compose.onNode((hasText("Track") or hasContentDescription("Track")) and isSelectable()).assertIsSelected()
    }

    /** The sheet itself, through the shell, at the drawn width. */
    @Test fun addSheetLight() {
        render()
        // The sheet's window is full-screen, so the page behind it rides in this golden: settle
        // it first. A card still reading "Loading your regimen…" would make the capture flip
        // between runs with no change to the sheet — the one signal reviewers are told to trust,
        // spent on noise.
        compose.waitUntil(20_000) { compose.countOf("Loading") == 0 }
        // Home's household check is its own read: its pending line would shift the page too.
        compose.waitUntil(20_000) { compose.countOf("Checking household blood pressure") == 0 }
        compose.awaitNoLoader()
        openSheet()
        compose.onNode(hasText("For Maya Ellison", substring = true) and hasAnyAncestor(isDialog())).assertExists()
        compose.waitForIdle()
        compose.captureDialog("add-sheet-light")
        compose.shows("Add something")
        compose.shows("Dose")
        compose.shows("Person")
    }

    /**
     * Merge review: the sheet's "n of t today" is counted from a landed intakes read (plus the queue),
     * the checklist's way — never the list's `doses_today`, which a vault copy (offline) or a list
     * read before the latest dose leaves short, so a dose already taken read "0 of 2 today" and was
     * offered again.
     */
    @Test fun theDoseSheetCountsLandedIntakesNotTheListsDosesToday() {
        val today = todayDate()
        api.on(
            "families/$FAMILY_ID/supplements",
            """[{"id":"metformin","member_id":"mem-1","kind":"medication","active":true,"name":"Metformin","dose":500,"dose_unit":"mg","frequency":"twice_daily","target_per_day":2,"doses_today":0,"started_on":"2026-08-01"}]""",
        )
        api.on(
            "families/$FAMILY_ID/supplement-intakes",
            """[{"id":"i1","supplement_id":"metformin","member_id":"mem-1","taken_on":"$today","taken_at":"${today}T08:30:00Z"}]""",
        )
        render()
        openSheet()
        tapTarget("Dose", QUICK_DOSE_SHEET_TAG)
        compose.waitUntil(20_000) {
            compose.onAllNodes(hasText("1 of 2 today", substring = false) and hasAnyAncestor(hasTestTag(QUICK_DOSE_SHEET_TAG)))
                .fetchSemanticsNodes().isNotEmpty()
        }
        inSurface(QUICK_DOSE_SHEET_TAG, "0 of 2 today").assertDoesNotExist()
    }
}
