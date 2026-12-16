package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Button
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusDirection
import androidx.compose.ui.focus.FocusManager
import androidx.compose.ui.input.InputMode
import androidx.compose.ui.input.InputModeManager
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalInputModeManager
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.design.EditorDialog
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.EditorPresentation
import com.dossiermd.ui.design.EntryPage
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.ScreenHeader
import com.dossiermd.ui.design.AddSheet
import com.dossiermd.ui.design.AddTarget
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotSame
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Actual scaffold lifetimes and keyboard focus; TalkBack remains a device gate. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class FocusHandoffComposeTest {
    @get:Rule val compose = createComposeRule()

    // NATIVE graphics: Robolectric then adds windows in Touch mode, as a phone starts; under the
    // default LEGACY mode a window is never in Touch mode and requestInputMode(Touch) refuses.
    @GraphicsMode(GraphicsMode.Mode.NATIVE)
    @Test fun touchLaunchedDialogReturnsToClickableWithoutChangingInputMode() {
        lateinit var input: InputModeManager
        compose.renderScreen {
            ProvideFocusHandoff(owner = "fixture") {
                input = LocalInputModeManager.current
                val host = LocalFocusHandoff.current!!
                val target = rememberFocusReturnTarget()
                var open by remember { mutableStateOf(false) }
                Column {
                    ScreenHeader("Current route")
                    Button(modifier = Modifier.focusReturnTarget(target), onClick = {
                        host.begin(target); open = true
                    }) { Text("Launch") }
                    if (open) FormDialog(onDismissRequest = { open = false }, title = { Text("Form") },
                        confirmButton = { Button(onClick = { open = false }) { Text("Done") } })
                }
            }
        }
        compose.runOnIdle { assertTrue(input.requestInputMode(InputMode.Touch)) }
        compose.onNodeWithText("Launch").performTouchInput { click() }
        compose.onNodeWithText("Done").performTouchInput { click() }
        compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Launch").assertIsFocused()
        compose.runOnIdle { assertEquals(InputMode.Touch, input.inputMode) }
    }

    // Twin: web RouteFocus.test.tsx programmatic headings (tabIndex=-1).
    @Test fun routeHeadingAcceptsReturnButIsSkippedInBothTabDirections() {
        lateinit var manager: FocusManager
        lateinit var input: InputModeManager
        lateinit var host: FocusHandoffHost
        compose.renderScreen {
            ProvideFocusHandoff(owner = "fixture") {
                manager = LocalFocusManager.current
                input = LocalInputModeManager.current
                host = LocalFocusHandoff.current!!
                Column {
                    Button(onClick = {}) { Text("Before") }
                    ScreenHeader("Current route")
                    Button(onClick = {}) { Text("After") }
                }
            }
        }
        compose.runOnIdle { assertTrue(input.requestInputMode(InputMode.Keyboard)) }
        repeat(2) {
            compose.onNodeWithText("Before").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
            compose.runOnIdle { assertTrue(manager.moveFocus(FocusDirection.Next)) }
            compose.onNodeWithText("After").assertIsFocused()
            compose.runOnIdle { assertTrue(manager.moveFocus(FocusDirection.Previous)) }
            compose.onNodeWithText("Before").assertIsFocused()
            // Returning to the heading must not permanently enroll it in traversal.
            compose.runOnIdle { assertTrue(host.root.fallback.focus()) }
            compose.onNodeWithText("Current route").assertIsFocused()
        }
    }

    @Test fun emptyHandoffExpiresBeforeAnUnrelatedDialogOpens() {
        compose.renderScreen {
            ProvideFocusHandoff(owner = "fixture") {
                val host = LocalFocusHandoff.current!!
                val target = rememberFocusReturnTarget()
                var step by remember { mutableIntStateOf(0) }
                Column {
                    ScreenHeader("Current route")
                    Button(modifier = Modifier.focusReturnTarget(target), onClick = { host.begin(target); step = 1 }) { Text("Launch") }
                    Button(onClick = { step = 2 }) { Text("Unrelated") }
                    if (step == 1) FormDialog(onDismissRequest = { step = 0 }, title = { Text("First") },
                        confirmButton = { Button(onClick = { host.handoff(); step = 0 }) { Text("No destination") } })
                    if (step == 2) FormDialog(onDismissRequest = { step = 0 }, title = { Text("Second") },
                        confirmButton = { Button(onClick = { step = 0 }) { Text("Done") } })
                }
            }
        }
        compose.onNodeWithText("Launch").performTouchInput { click() }
        compose.onNodeWithText("No destination").performClick()
        compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Launch").assertIsFocused()
        compose.onNodeWithText("Unrelated").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
        compose.onNodeWithText("Unrelated").performClick()
        compose.onNodeWithText("Done").performClick()
        compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Unrelated").assertIsFocused()
    }

    // NATIVE graphics: windows start in Touch mode, where the pointer tap below leaves no focused
    // child to restore (under LEGACY it focuses "Inspect", which is then correctly restored).
    @GraphicsMode(GraphicsMode.Mode.NATIVE)
    @Test fun addSheetSuppliesTheLocalFallbackForItsNestedConfirmation() {
        compose.renderScreen {
            ProvideFocusHandoff(owner = "fixture") {
                var confirm by remember { mutableStateOf(false) }
                // The confirm is a surviving sibling, like legacy editor confirmations.
                AddSheet(forPersonName = "Robin", targets = listOf(AddTarget("Inspect", "", "", "inspect")),
                    onVoice = null, onTarget = { confirm = true }, onDismiss = {})
                if (confirm) ConfirmDialog(title = "Continue?", body = "Nothing will be saved.",
                    confirmLabel = "Continue",
                    onConfirm = { confirm = false }, onDismiss = { confirm = false })
            }
        }
        // Pointer activation has no saved keyboard child, so the sheet heading is the fallback.
        compose.onNodeWithText("Inspect").performTouchInput { click() }
        compose.onNodeWithText("Cancel").performClick()
        compose.onNode(hasText("Add something") and SemanticsMatcher.keyIsDefined(SemanticsProperties.Heading)).assertIsFocused()
    }

    @Test fun quickAddConsumptionWithoutAPresentationExpiresItsRoutedReturn() {
        PendingAdd.target = null
        try {
            compose.renderScreen {
                ProvideFocusHandoff(owner = "fixture") {
                    val host = LocalFocusHandoff.current!!
                    val launcher = rememberFocusReturnTarget()
                    var step by remember { mutableIntStateOf(0) }
                    var consumed by remember { mutableIntStateOf(0) }
                    DisposableEffect(host) { host.routeChanged("destination", "target"); onDispose { } }
                    CompositionLocalProvider(LocalFocusRoute provides "destination") {
                        Column {
                            ScreenHeader("Destination")
                            Button(modifier = Modifier.focusReturnTarget(launcher), onClick = {
                                host.begin(launcher, "destination"); step = 1
                            }) { Text("Launch") }
                            if (step == 1) FormDialog(onDismissRequest = { step = 0 }, title = { Text("First") },
                                confirmButton = { Button(onClick = {
                                    host.handoff("target")
                                    PendingAdd.target = "focus-no-presentation"
                                    step = 2
                                }) { Text("Consume only") } })
                            if (step == 2) ConsumeQuickAdd("focus-no-presentation") { resolve ->
                                consumed++
                                resolve(QuickAddResolution.Declined)
                            }
                            Text("Consumed $consumed")
                        }
                    }
                }
            }
            compose.onNodeWithText("Launch").performClick()
            compose.onNodeWithText("Consume only").performClick()
            compose.awaitText("Consumed 1")
            compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
            compose.onNodeWithText("Launch").assertIsFocused()
            compose.runOnIdle { assertEquals(null, PendingAdd.target) }
        } finally { PendingAdd.target = null }
    }

    /** A root-captured dialog whose confirm pops its page (Person → Remove person → confirm). The
     *  dialog is forgotten before the shell sees the new route, and the departing page stays
     *  composed, its launcher attached, through its exit transition: the arrival heading takes
     *  focus, never the departing launcher (which would lose it when the page is disposed). */
    @Test fun aRootCapturedCloseThatLeavesItsRouteFocusesTheArrivalHeading() {
        var route by mutableStateOf("person")
        compose.renderScreen {
            ProvideFocusHandoff(owner = "fixture") {
                val host = LocalFocusHandoff.current!!
                var open by remember { mutableStateOf(false) }
                DisposableEffect(host, route) { host.routeChanged(route, route); onDispose { } }
                Column {
                    CompositionLocalProvider(LocalFocusRoute provides "person") {
                        Button(onClick = { open = true }) { Text("Remove person") }
                        if (open) FormDialog(onDismissRequest = { open = false }, title = { Text("Remove?") },
                            confirmButton = { Button(onClick = { open = false; route = "people" }) { Text("Confirm") } })
                    }
                    if (route == "people") CompositionLocalProvider(LocalFocusRoute provides "people") {
                        ScreenHeader("People")
                    }
                }
            }
        }
        // A keyboard launch: the root capture saves the focused launcher.
        compose.onNodeWithText("Remove person").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
        compose.onNodeWithText("Remove person").assertIsFocused().performClick()
        compose.onNodeWithText("Confirm").performClick()
        compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        compose.onNode(hasText("People") and SemanticsMatcher.keyIsDefined(SemanticsProperties.Heading)).assertIsFocused()
        compose.onNodeWithText("Remove person").assertIsNotFocused()
    }

    @Test fun pathlessHistoryNavigationFocusesItsHeadingAndItsFirstDialogReturnsLocally() {
        var history by mutableStateOf(false)
        var sourceOpen by mutableStateOf(false)
        var destinationOpen by mutableStateOf(false)
        lateinit var host: FocusHandoffHost
        compose.renderScreen {
            ProvideFocusHandoff(owner = "fixture") {
                host = LocalFocusHandoff.current!!
                val oldLauncher = rememberFocusReturnTarget()
                val localLauncher = rememberFocusReturnTarget()
                CompositionLocalProvider(LocalFocusRoute provides if (history) "history" else "source") {
                    SideEffect {
                        if (history) host.routeChanged("history", "cycle/mem-1/intimacy")
                        else host.routeChanged("source", "cycle")
                    }
                    Column {
                        Button(modifier = Modifier.focusReturnTarget(oldLauncher), onClick = {}) {
                            Text("Add something")
                        }
                        if (!history) {
                            Button(onClick = {
                                host.begin(oldLauncher, "source")
                                sourceOpen = true
                            }) { Text("Launch intimacy") }
                        } else {
                            ScreenHeader("Intimacy")
                            Button(modifier = Modifier.focusReturnTarget(localLauncher), onClick = {
                                destinationOpen = true
                            }) { Text("Log intimacy") }
                        }
                        if (sourceOpen) FormDialog(
                            onDismissRequest = { sourceOpen = false },
                            title = { Text("Log intimacy") },
                            confirmButton = { Button(onClick = {
                                host.handoff()
                                sourceOpen = false
                                history = true
                            }) { Text("View history") } },
                        )
                        if (destinationOpen) FormDialog(
                            onDismissRequest = { destinationOpen = false },
                            title = { Text("First history editor") },
                            confirmButton = { Button(onClick = { destinationOpen = false }) { Text("Save") } },
                        )
                    }
                }
            }
        }
        compose.onNodeWithText("Launch intimacy").performClick()
        compose.onNodeWithText("View history").performClick()
        compose.onNodeWithText("Intimacy").assertIsFocused()
        compose.onNodeWithText("Log intimacy").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
        compose.onNodeWithText("Log intimacy").assertIsFocused().performClick()
        compose.onNodeWithText("Save").performClick()
        compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Log intimacy").assertIsFocused()
        compose.onNodeWithText("Add something").assertIsNotFocused()
    }

    @Test fun dirtyKeepEditingReturnsInsideEntryAndFinalDiscardReturnsToLauncher() {
        compose.renderScreen {
            ProvideFocusHandoff(owner = "fixture") {
                var open by remember { mutableStateOf(false) }
                Column {
                    Button(onClick = { open = true }) { Text("Open entry") }
                    if (open) EntryPage(
                        title = { Text("Entry") }, onDismiss = { open = false }, busy = false,
                        dirty = true, footer = { Text("Unsaved entry") }, content = {},
                    )
                }
            }
        }
        compose.onNodeWithText("Open entry").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
        compose.onNodeWithText("Open entry").performClick()
        repeat(2) {
            compose.onNodeWithContentDescription("Close").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
            compose.onNodeWithContentDescription("Close").performClick()
            compose.awaitText("Keep editing")
            compose.onNodeWithText("Keep editing").performClick()
            compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
            compose.onNodeWithContentDescription("Close").assertIsFocused()
            compose.onNodeWithText("Open entry").assertIsNotFocused()
        }
        compose.onNodeWithContentDescription("Close").performClick()
        compose.onNodeWithText("Discard").performClick()
        compose.waitUntil { compose.onAllNodesWithTag("entry-page").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Open entry").assertIsFocused()
    }

    @Test fun pageEditorSaveReturnsToItsKeyboardLauncher() = editorClose(EditorPresentation.Page)
    @Test fun sheetEditorSaveReturnsToItsKeyboardLauncher() = editorClose(EditorPresentation.Sheet)

    private fun editorClose(presentation: EditorPresentation) {
        compose.renderScreen {
            ProvideFocusHandoff(owner = "fixture") {
                var open by remember { mutableStateOf(false) }
                Column {
                    Button(onClick = { open = true }) { Text("Open editor") }
                    if (open) EditorDialog(
                        presentation = presentation,
                        onDismissRequest = { open = false },
                        title = { Text("Editor") }, text = { Text("Draft") },
                        confirmButton = { Button(onClick = { open = false }) { Text("Save editor") } },
                    )
                }
            }
        }
        compose.onNodeWithText("Open editor").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
        compose.onNodeWithText("Open editor").performClick()
        compose.awaitText("Save editor")
        compose.onNodeWithText("Save editor").performClick()
        compose.waitUntil { compose.onAllNodesWithTag("editor-surface").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Open editor").assertIsFocused()
    }

    @Test fun removedLauncherUsesCurrentHeadingAfterActualDialogDisposal() = fallback(remove = true)
    @Test fun disabledLauncherUsesCurrentHeadingAfterActualDialogDisposal() = fallback(remove = false)

    private fun fallback(remove: Boolean) {
        var available by mutableStateOf(true)
        compose.renderScreen {
            ProvideFocusHandoff(owner = "fixture") {
                val host = LocalFocusHandoff.current!!
                val target = rememberFocusReturnTarget(enabled = available)
                var open by remember { mutableStateOf(false) }
                Column {
                    ScreenHeader("Current route")
                    if (!remove || available) Button(
                        enabled = available,
                        modifier = Modifier.focusReturnTarget(target),
                        onClick = { host.begin(target); open = true },
                    ) { Text("Open dialog") }
                    if (open) FormDialog(onDismissRequest = { open = false }, title = { Text("Form") },
                        confirmButton = { Button(onClick = { open = false }) { Text("Close form") } })
                }
            }
        }
        compose.onNodeWithText("Open dialog").performClick()
        compose.runOnIdle { available = false }
        compose.onNodeWithText("Close form").performClick()
        compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Current route").assertIsFocused()
    }

    @Test fun delayedRouteHeadingFocusesOnceAndBackgroundChangesDoNotStealFocus() {
        var loaded by mutableStateOf(false)
        var refresh by mutableIntStateOf(0)
        compose.renderScreen {
            ProvideFocusHandoff(owner = "fixture") {
                val host = LocalFocusHandoff.current!!
                DisposableEffect(host) { host.routeChanged("cycle-entry", "cycle"); onDispose { } }
                CompositionLocalProvider(LocalFocusRoute provides "cycle-entry") {
                    Column {
                        if (loaded) ScreenHeader("Cycle")
                        Button(onClick = { refresh++ }) { Text("Retry $refresh") }
                    }
                }
            }
        }
        compose.runOnIdle { loaded = true }
        compose.onNodeWithText("Cycle").assertIsFocused()
        compose.onNodeWithText("Retry 0").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
        compose.onNodeWithText("Retry 0").performClick()
        compose.onNodeWithText("Retry 1").assertIsFocused()
    }

    @Test fun sessionReplacementCancelsOldDisposalAndDoesNotFocusNewOwner() {
        var owner by mutableStateOf("old")
        compose.renderScreen {
            ProvideFocusHandoff(owner = owner) {
                // The consumer owns its session-bound state; the focus provider only owns focus.
                var open by remember(owner) { mutableStateOf(false) }
                Column {
                    ScreenHeader("Route $owner")
                    Button(onClick = { open = true }) { Text("Open $owner") }
                    Button(onClick = {}) { Text("Elsewhere") }
                    if (open) FormDialog(onDismissRequest = { open = false }, title = { Text("Form") }, confirmButton = {})
                }
            }
        }
        compose.onNodeWithText("Open old").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
        compose.onNodeWithText("Open old").performClick()
        // The dialog is its own window, so the page keeps its own focused node: move it elsewhere,
        // so only a (wrongly) surviving old return could put it back on the launcher.
        compose.onNodeWithText("Elsewhere").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
        compose.onNodeWithText("Open old").assertIsNotFocused()
        compose.runOnIdle { owner = "new" }
        compose.onNodeWithText("Route new").assertIsNotFocused()
        compose.onNodeWithText("Open new").assertIsNotFocused()
        compose.onNode(isDialog()).assertDoesNotExist()
    }

    @Test fun ownerReplacementPreservesConsumerStateButRetiresTheOldFocusFlow() {
        var owner by mutableStateOf("old")
        var oldReturnCalls = 0
        lateinit var currentHost: FocusHandoffHost
        compose.renderScreen {
            ProvideFocusHandoff(owner = owner) {
                currentHost = LocalFocusHandoff.current!!
                val host = currentHost
                var acceptedRequest by remember { mutableStateOf<String?>(null) }
                var open by remember { mutableStateOf(false) }
                Column {
                    ScreenHeader("Route $owner")
                    Text("Accepted: ${acceptedRequest ?: "none"}")
                    Button(onClick = {
                        acceptedRequest = "erase-1"
                        host.begin(FocusReturnTarget({ true }) { oldReturnCalls++; true })
                        open = true
                    }) { Text("Accept request") }
                    if (open) FormDialog(onDismissRequest = { open = false }, title = { Text("Status") },
                        confirmButton = { Button(onClick = { open = false }) { Text("Close status") } })
                }
            }
        }
        compose.onNodeWithText("Accept request").performClick()
        val oldHost = compose.runOnIdle { currentHost }
        compose.runOnIdle { owner = "new" }
        compose.onNodeWithText("Accepted: erase-1").assertExists()
        compose.onNodeWithText("Close status").assertIsDisplayed().performClick()
        compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        compose.runOnIdle {
            assertNotSame(oldHost, currentHost)
            assertEquals(0, oldReturnCalls)
        }
    }

    @Test fun replacementSiblingDoesNotBecomeTheDepartingDialogsChild() = replaceSibling(explicitLaunch = true)
    @Test fun unannouncedReplacementFallsBackToHeadingInsteadOfADeadSibling() = replaceSibling(explicitLaunch = false)

    private fun replaceSibling(explicitLaunch: Boolean) {
        compose.renderScreen {
            ProvideFocusHandoff(owner = "fixture") {
                val host = LocalFocusHandoff.current!!
                val launcher = rememberFocusReturnTarget()
                var step by remember { mutableIntStateOf(0) }
                Column {
                    ScreenHeader("Current route")
                    Button(modifier = Modifier.focusReturnTarget(launcher), onClick = { step = 1 }) {
                        Text("Open first")
                    }
                    if (step == 1) FormDialog(onDismissRequest = { step = 0 }, title = { Text("First") },
                        confirmButton = { Button(onClick = {
                            // A new root flow can be launched while its sibling is still disposing.
                            if (explicitLaunch) host.begin(launcher)
                            step = 2
                        }) { Text("Replace") } })
                    if (step == 2) FormDialog(onDismissRequest = { step = 0 }, title = { Text("Second") },
                        confirmButton = { Button(onClick = { step = 0 }) { Text("Close second") } })
                }
            }
        }
        compose.onNodeWithText("Open first").performClick()
        compose.onNodeWithText("Replace").performClick()
        compose.onNodeWithText("First").assertDoesNotExist()
        compose.onNodeWithText("Close second").performClick()
        compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText(if (explicitLaunch) "Open first" else "Current route").assertIsFocused()
    }

    @Test fun siblingConfirmationReturnsWithinItsSurvivingEditorBeforeFinalClose() {
        compose.renderScreen {
            ProvideFocusHandoff(owner = "fixture") {
                var open by remember { mutableStateOf(false) }
                var confirming by remember { mutableStateOf(false) }
                Column {
                    ScreenHeader("Current route")
                    Button(onClick = { open = true }) { Text("Open editor") }
                    Button(onClick = {}) { Text("Elsewhere") }
                    if (open) FormDialog(onDismissRequest = { confirming = true }, title = { Text("Editor") },
                        confirmButton = { Button(onClick = { confirming = true }) { Text("Close editor") } })
                    // Existing consumers also render confirmations beside their surviving form.
                    if (confirming) ConfirmDialog(title = "Discard?", body = "Unsaved changes",
                        confirmLabel = "Discard", dismissLabel = "Keep editing",
                        onConfirm = { confirming = false; open = false }, onDismiss = { confirming = false })
                }
            }
        }
        compose.onNodeWithText("Open editor").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
        compose.onNodeWithText("Open editor").performClick()
        // The editor is its own window, so the page keeps its own focused node: move it elsewhere,
        // so a confirmation that wrongly returned to the launcher would be observable.
        compose.onNodeWithText("Elsewhere").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
        compose.onNodeWithText("Open editor").assertIsNotFocused()
        compose.onNodeWithText("Close editor").performSemanticsAction(SemanticsActions.RequestFocus) { it() }
        compose.onNodeWithText("Close editor").performClick()
        compose.onNodeWithText("Keep editing").performClick()
        compose.onNodeWithText("Close editor").assertIsFocused()
        compose.onNodeWithText("Open editor").assertIsNotFocused()
        compose.onNodeWithText("Close editor").performClick()
        compose.onNodeWithText("Discard").performClick()
        compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Open editor").assertIsFocused()
    }
}
