package com.dossiermd.ui

import androidx.compose.runtime.BroadcastFrameClock
import androidx.compose.runtime.AbstractApplier
import androidx.compose.runtime.Composition
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.Recomposer
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** Host registration belongs to RememberObserver commit, never speculative composition. */
@OptIn(ExperimentalCoroutinesApi::class)
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class FocusHandoffHostTest {
    private class NoNodes : AbstractApplier<Unit>(Unit) {
        override fun insertTopDown(index: Int, instance: Unit) {}
        override fun insertBottomUp(index: Int, instance: Unit) {}
        override fun remove(index: Int, count: Int) {}
        override fun move(from: Int, to: Int, count: Int) {}
        override fun onClear() {}
    }

    @Test fun abandonedPresentationNeitherConsumesPendingLaunchNorSuppressesRouteHeading() = runTest {
        val clock = BroadcastFrameClock()
        val host = FocusHandoffHost(CoroutineScope(backgroundScope.coroutineContext + clock))
        val calls = mutableListOf<String>()
        host.routeChanged("route", "person")
        host.registerHeading("heading", "route", FocusReturnTarget({ true }) { calls += "heading"; true })
        host.begin(FocusReturnTarget({ true }) { calls += "launcher"; true }, "route")
        val recomposer = Recomposer(coroutineContext)
        val abandoned = Composition(NoNodes(), recomposer)
        val failure = assertThrows(IllegalStateException::class.java) {
            abandoned.setContent {
                CompositionLocalProvider(LocalFocusHandoff provides host, LocalFocusRoute provides "route") {
                    FocusPresentation { error("Abandon this composition") }
                }
            }
        }
        assertEquals("Abandon this composition", failure.message)
        abandoned.dispose()
        recomposer.cancel()
        runCurrent(); clock.sendFrame(1L); runCurrent()
        assertEquals(listOf("heading"), calls)
        val committedRecomposer = Recomposer(coroutineContext)
        val committed = Composition(NoNodes(), committedRecomposer)
        committed.setContent {
            CompositionLocalProvider(LocalFocusHandoff provides host, LocalFocusRoute provides "route") {
                FocusPresentation { }
            }
        }
        runCurrent(); clock.sendFrame(2L); runCurrent()
        committed.dispose()
        runCurrent(); clock.sendFrame(3L); runCurrent()
        assertEquals(listOf("heading", "launcher"), calls)
        committedRecomposer.cancel()
        host.clear()
    }

    @Test fun unclaimedTransferFinishesOnceAndCannotDonateItsLauncherToTheNextDialog() = runTest {
        val clock = BroadcastFrameClock()
        val host = FocusHandoffHost(CoroutineScope(backgroundScope.coroutineContext + clock))
        val calls = mutableListOf<String>()
        host.registerHeading("heading", null, FocusReturnTarget({ true }) { calls += "heading"; true })
        host.begin(FocusReturnTarget({ true }) { calls += "launcher"; true })
        val first = FocusPresentationState(host, null, null)
        first.onRemembered()
        runCurrent(); clock.sendFrame(1L); runCurrent()
        host.handoff()
        first.onForgotten()
        runCurrent(); clock.sendFrame(2L); runCurrent()
        assertEquals(listOf("launcher"), calls)
        val unrelated = FocusPresentationState(host, null, null)
        unrelated.onRemembered()
        runCurrent(); clock.sendFrame(3L); runCurrent()
        unrelated.onForgotten()
        runCurrent(); clock.sendFrame(4L); runCurrent()
        assertEquals(listOf("launcher", "heading"), calls)
        host.clear()
    }

    @Test fun claimedTransferDoesNotReturnUntilItsDestinationCloses() = runTest {
        val clock = BroadcastFrameClock()
        val host = FocusHandoffHost(CoroutineScope(backgroundScope.coroutineContext + clock))
        var returns = 0
        host.begin(FocusReturnTarget({ true }) { returns++; true })
        val first = FocusPresentationState(host, null, null)
        first.onRemembered()
        runCurrent(); clock.sendFrame(1L); runCurrent()
        host.handoff()
        val destination = FocusPresentationState(host, null, null)
        destination.onRemembered()
        first.onForgotten()
        runCurrent(); clock.sendFrame(2L); runCurrent()
        assertEquals(0, returns)
        destination.onForgotten()
        runCurrent(); clock.sendFrame(3L); runCurrent()
        assertEquals(1, returns)
        host.clear()
    }

    @Test fun routedClaimWaitsSeveralFramesForDestinationResume() = delayedRoutedClaim("today")
    @Test fun explicitlyRoutedSamePathAlsoWaitsForResume() = delayedRoutedClaim("target")

    // Routed launches start from the shell's Add (no route) and its root-level quick-add sheet, as in
    // MainShell: only a launcher begun without a route may outlive the route it was begun on.
    private fun delayedRoutedClaim(sourcePath: String) = runTest {
        val clock = BroadcastFrameClock()
        val host = FocusHandoffHost(CoroutineScope(backgroundScope.coroutineContext + clock))
        val calls = mutableListOf<String>()
        host.routeChanged("source", sourcePath)
        host.begin(FocusReturnTarget({ true }) { calls += "launcher"; true })
        val sheet = FocusPresentationState(host, null, null)
        sheet.onRemembered()
        runCurrent(); clock.sendFrame(1L); runCurrent()
        host.handoff("target")
        sheet.onForgotten()
        host.routeChanged("destination", "target")
        host.registerHeading("heading", "destination", FocusReturnTarget({ true }) { calls += "heading"; true })
        // NavHost has composed the destination, but its enter transition has not resumed it.
        repeat(4) { frame -> runCurrent(); clock.sendFrame(frame + 2L); runCurrent() }
        assertEquals(emptyList<String>(), calls)
        // ConsumeQuickAdd resumes and triggers the editor; its composition commits next.
        host.destinationConsumed("destination")
        val editor = FocusPresentationState(host, null, "destination")
        editor.onRemembered()
        runCurrent(); clock.sendFrame(6L); runCurrent()
        assertEquals(emptyList<String>(), calls)
        editor.onForgotten()
        runCurrent(); clock.sendFrame(7L); runCurrent()
        assertEquals(listOf("launcher"), calls)
        host.clear()
    }

    @Test fun routedConsumptionWithoutPresentationExpiresAfterTriggerAndCannotLeak() = runTest {
        val clock = BroadcastFrameClock()
        val host = FocusHandoffHost(CoroutineScope(backgroundScope.coroutineContext + clock))
        val calls = mutableListOf<String>()
        host.routeChanged("source", "today")
        host.begin(FocusReturnTarget({ true }) { calls += "launcher"; true })
        val sheet = FocusPresentationState(host, null, null)
        sheet.onRemembered()
        runCurrent(); clock.sendFrame(1L); runCurrent()
        host.handoff("target")
        sheet.onForgotten()
        host.routeChanged("destination", "target")
        host.registerHeading("heading", "destination", FocusReturnTarget({ true }) { calls += "heading"; true })
        repeat(4) { frame -> runCurrent(); clock.sendFrame(frame + 2L); runCurrent() }
        assertEquals(emptyList<String>(), calls)
        host.destinationConsumed("destination")
        assertEquals(emptyList<String>(), calls)
        runCurrent(); clock.sendFrame(6L); runCurrent()
        assertEquals(listOf("launcher"), calls)
        val unrelated = FocusPresentationState(host, null, "destination")
        unrelated.onRemembered()
        runCurrent(); clock.sendFrame(7L); runCurrent()
        unrelated.onForgotten()
        runCurrent(); clock.sendFrame(8L); runCurrent()
        assertEquals(listOf("launcher", "heading"), calls)
        host.clear()
    }

    @Test fun consumedDestinationExpiryCannotCancelANewerLaunch() = runTest {
        val clock = BroadcastFrameClock()
        val host = FocusHandoffHost(CoroutineScope(backgroundScope.coroutineContext + clock))
        val calls = mutableListOf<String>()
        host.routeChanged("destination", "target")
        host.begin(FocusReturnTarget({ true }) { calls += "old"; true }, "destination")
        val sheet = FocusPresentationState(host, null, "destination")
        sheet.onRemembered()
        runCurrent(); clock.sendFrame(1L); runCurrent()
        host.handoff("target")
        sheet.onForgotten()
        host.destinationConsumed("destination")
        host.begin(FocusReturnTarget({ true }) { calls += "new"; true }, "destination")
        runCurrent(); clock.sendFrame(2L); runCurrent()
        val replacement = FocusPresentationState(host, null, "destination")
        replacement.onRemembered()
        runCurrent(); clock.sendFrame(3L); runCurrent()
        replacement.onForgotten()
        runCurrent(); clock.sendFrame(4L); runCurrent()
        assertEquals(listOf("new"), calls)
        host.clear()
    }

    @Test fun leavingTheRoutedDestinationClearsItsUnclaimedReturn() = runTest {
        val clock = BroadcastFrameClock()
        val host = FocusHandoffHost(CoroutineScope(backgroundScope.coroutineContext + clock))
        val calls = mutableListOf<String>()
        host.routeChanged("source", "today")
        host.begin(FocusReturnTarget({ true }) { calls += "launcher"; true }, "source")
        val sheet = FocusPresentationState(host, null, "source")
        sheet.onRemembered()
        runCurrent(); clock.sendFrame(1L); runCurrent()
        host.handoff("target")
        sheet.onForgotten()
        host.routeChanged("destination", "target")
        runCurrent(); clock.sendFrame(2L); runCurrent()
        assertEquals(emptyList<String>(), calls)
        host.routeChanged("other", "people")
        host.registerHeading("heading", "other", FocusReturnTarget({ true }) { calls += "heading"; true })
        host.destinationConsumed("destination") // A late consumer cannot affect the new route.
        runCurrent(); clock.sendFrame(3L); runCurrent()
        assertEquals(listOf("heading"), calls)
        host.clear()
    }

    @Test fun aConsumedMeasurementCanContinueToItsReadingEditorRoute() = runTest {
        val clock = BroadcastFrameClock()
        val host = FocusHandoffHost(CoroutineScope(backgroundScope.coroutineContext + clock))
        val calls = mutableListOf<String>()
        host.routeChanged("source", "today")
        host.begin(FocusReturnTarget({ true }) { calls += "launcher"; true })
        val sheet = FocusPresentationState(host, null, null)
        sheet.onRemembered()
        runCurrent(); clock.sendFrame(1L); runCurrent()
        host.handoff("measurements/mem-1")
        sheet.onForgotten()
        host.routeChanged("measurements-entry", "measurements/mem-1")
        // The measurement screen is resumed only after its NavHost enter transition and
        // member read; its continuation must still own the original Add launcher.
        repeat(4) { frame -> runCurrent(); clock.sendFrame(frame + 2L); runCurrent() }
        host.destinationContinues("measurements-entry", "person/mem-1/reading")
        host.routeChanged("reading-entry", "person/mem-1/reading")
        val editor = FocusPresentationState(host, null, "reading-entry")
        editor.onRemembered()
        runCurrent(); clock.sendFrame(6L); runCurrent()
        assertEquals(emptyList<String>(), calls)
        editor.onForgotten()
        runCurrent(); clock.sendFrame(7L); runCurrent()
        assertEquals(listOf("launcher"), calls)
        host.clear()
    }

    /** A routed launch from the shell's quick-add sheet, arrived at "destination": its arrival
     *  heading is held. Add has no route, so only the expiry (never the route check) keeps it unfocused. */
    private fun TestScope.routedLaunch(clock: BroadcastFrameClock, host: FocusHandoffHost, calls: MutableList<String>) {
        host.routeChanged("source", "today")
        host.begin(FocusReturnTarget({ true }) { calls += "launcher"; true })
        val sheet = FocusPresentationState(host, null, null)
        sheet.onRemembered()
        runCurrent(); clock.sendFrame(1L); runCurrent()
        host.handoff("target")
        sheet.onForgotten()
        host.routeChanged("destination", "target")
        host.registerHeading("heading", "destination", FocusReturnTarget({ true }) { calls += "heading"; true })
        repeat(3) { frame -> runCurrent(); clock.sendFrame(frame + 2L); runCurrent() }
        assertEquals(emptyList<String>(), calls)
    }

    /** After expiry the next dialog on the route keeps its own launch; it never inherits Add's. */
    private fun TestScope.nextDialogReturnsLocally(clock: BroadcastFrameClock, host: FocusHandoffHost, frame: Long) {
        val next = FocusPresentationState(host, null, "destination")
        next.onRemembered()
        runCurrent(); clock.sendFrame(frame); runCurrent()
        next.onForgotten()
        runCurrent(); clock.sendFrame(frame + 1); runCurrent()
    }

    @Test fun inlineResolutionExpiresTheLaunchAndFocusesTheArrivalHeading() = runTest {
        val clock = BroadcastFrameClock()
        val host = FocusHandoffHost(CoroutineScope(backgroundScope.coroutineContext + clock))
        val calls = mutableListOf<String>()
        routedLaunch(clock, host, calls)
        host.destinationClaimed("destination")
        host.destinationInline("destination")
        runCurrent(); clock.sendFrame(10L); runCurrent()
        assertEquals(listOf("heading"), calls)
        nextDialogReturnsLocally(clock, host, 11L)
        assertEquals(listOf("heading", "heading"), calls)
        host.clear()
    }

    @Test fun resumeBackstopWaitsForAClaimOrWaitingIntentButAGateExpiresTheLaunch() = runTest {
        val clock = BroadcastFrameClock()
        val host = FocusHandoffHost(CoroutineScope(backgroundScope.coroutineContext + clock))
        val calls = mutableListOf<String>()
        routedLaunch(clock, host, calls)
        // Content whose consumer composes after a read: the intent still waits in PendingAdd.
        host.destinationResumed("destination", gated = false, intentWaiting = true)
        // A consumer took it and resolves later (Workout's online editor).
        host.destinationClaimed("destination")
        host.destinationResumed("destination", gated = false, intentWaiting = false)
        repeat(2) { frame -> runCurrent(); clock.sendFrame(frame + 10L); runCurrent() }
        assertEquals(emptyList<String>(), calls)
        // A feature-off, operator-disabled or offline gate never consumes, claimed or not.
        host.destinationResumed("destination", gated = true, intentWaiting = true)
        runCurrent(); clock.sendFrame(12L); runCurrent()
        assertEquals(listOf("heading"), calls)
        nextDialogReturnsLocally(clock, host, 13L)
        assertEquals(listOf("heading", "heading"), calls)
        host.clear()
    }

    @Test fun resumeBackstopExpiresContentThatNeitherClaimedNorAwaitsTheIntent() = runTest {
        val clock = BroadcastFrameClock()
        val host = FocusHandoffHost(CoroutineScope(backgroundScope.coroutineContext + clock))
        val calls = mutableListOf<String>()
        routedLaunch(clock, host, calls)
        host.destinationResumed("other-entry", gated = true, intentWaiting = false) // not this route
        runCurrent(); clock.sendFrame(10L); runCurrent()
        assertEquals(emptyList<String>(), calls)
        host.destinationResumed("destination", gated = false, intentWaiting = false)
        runCurrent(); clock.sendFrame(11L); runCurrent()
        assertEquals(listOf("heading"), calls)
        nextDialogReturnsLocally(clock, host, 12L)
        assertEquals(listOf("heading", "heading"), calls)
        host.clear()
    }

    /** A registered launcher (as the shell's Add) whose attachment the test controls. */
    private fun registeredLauncher(calls: MutableList<String>): Pair<FocusReturnTarget, FocusAttachment> {
        val attachment = FocusAttachment().apply { attached = true }
        val target = FocusReturnTarget({ attachment.attached }) { calls += "launcher"; true }
        target.attachment = attachment
        return target to attachment
    }

    @Test fun finalCloseWaitsForAReattachingLauncherAndHoldsTheArrivalHeading() = runTest {
        val clock = BroadcastFrameClock()
        val host = FocusHandoffHost(CoroutineScope(backgroundScope.coroutineContext + clock))
        val calls = mutableListOf<String>()
        val (launcher, attachment) = registeredLauncher(calls)
        host.routeChanged("track", "track")
        host.registerHeading("track-heading", "track", FocusReturnTarget({ true }) { calls += "track-heading"; true })
        // Add → Reading: the add sheet hands the shell's launch to the full-page reading route.
        host.begin(launcher)
        val sheet = FocusPresentationState(host, null, null)
        sheet.onRemembered()
        runCurrent(); clock.sendFrame(1L); runCurrent()
        host.handoff("person/mem-1/reading")
        sheet.onForgotten()
        host.routeChanged("reading", "person/mem-1/reading")
        val page = FocusPresentationState(host, null, "reading")
        page.onRemembered()
        runCurrent(); clock.sendFrame(2L); runCurrent()
        // That route hid the bar holding Add; closing the page pops back to Track.
        attachment.attached = false
        page.onForgotten()
        host.routeChanged("track", "track")
        repeat(3) { frame -> runCurrent(); clock.sendFrame(frame + 3L); runCurrent() }
        // No arrival heading while the final close still owes its launcher a return.
        assertEquals(emptyList<String>(), calls)
        attachment.attached = true
        runCurrent(); clock.sendFrame(6L); runCurrent()
        assertEquals(listOf("launcher"), calls)
        host.clear()
    }

    @Test fun aLauncherThatNeverReattachesFallsBackToTheHeadingAfterTheBound() = runTest {
        val clock = BroadcastFrameClock()
        val host = FocusHandoffHost(CoroutineScope(backgroundScope.coroutineContext + clock))
        val calls = mutableListOf<String>()
        val (launcher, attachment) = registeredLauncher(calls)
        host.routeChanged("track", "track")
        host.registerHeading("track-heading", "track", FocusReturnTarget({ true }) { calls += "track-heading"; true })
        host.begin(launcher, "track")
        val dialog = FocusPresentationState(host, null, "track")
        dialog.onRemembered()
        runCurrent(); clock.sendFrame(1L); runCurrent()
        attachment.attached = false
        dialog.onForgotten()
        repeat(20) { frame -> runCurrent(); clock.sendFrame(frame + 2L); runCurrent() }
        assertEquals(listOf("track-heading"), calls)
        // A disabled launcher is not waited for at all: it will not come back by re-attaching.
        calls.clear()
        attachment.enabled = false
        host.begin(launcher, "track")
        val next = FocusPresentationState(host, null, "track")
        next.onRemembered()
        runCurrent(); clock.sendFrame(30L); runCurrent()
        next.onForgotten()
        runCurrent(); clock.sendFrame(31L); runCurrent()
        assertEquals(listOf("track-heading"), calls)
        host.clear()
    }

    /** Person → Manage → Remove person → confirm: the confirmation's success pops the person page.
     *  Compose forgets the dialog before the shell sees the new route, in the same apply, and
     *  navigation-compose keeps the departing page, Manage still attached, while it fades out. */
    private fun TestScope.finalCloseLeavesItsRoute(clock: BroadcastFrameClock, host: FocusHandoffHost, calls: MutableList<String>) {
        val (manage, _) = registeredLauncher(calls)
        host.routeChanged("person", "person/mem-2")
        host.begin(manage, "person")
        val confirm = FocusPresentationState(host, null, "person")
        confirm.onRemembered()
        runCurrent(); clock.sendFrame(1L); runCurrent()
        confirm.onForgotten()
        host.routeChanged("people", "people")
    }

    @Test fun aFinalCloseThatLeavesItsRouteFocusesTheArrivalHeadingNotTheDepartingLauncher() = runTest {
        val clock = BroadcastFrameClock()
        val host = FocusHandoffHost(CoroutineScope(backgroundScope.coroutineContext + clock))
        val calls = mutableListOf<String>()
        finalCloseLeavesItsRoute(clock, host, calls)
        host.registerHeading("people-heading", "people", FocusReturnTarget({ true }) { calls += "people-heading"; true })
        repeat(3) { frame -> runCurrent(); clock.sendFrame(frame + 2L); runCurrent() }
        assertEquals(listOf("people-heading"), calls)
        host.clear()
    }

    @Test fun anArrivalHeadingThatRegistersTwoFramesLateStillTakesTheLeavingCloseFocus() = runTest {
        val clock = BroadcastFrameClock()
        val host = FocusHandoffHost(CoroutineScope(backgroundScope.coroutineContext + clock))
        val calls = mutableListOf<String>()
        finalCloseLeavesItsRoute(clock, host, calls)
        repeat(2) { frame -> runCurrent(); clock.sendFrame(frame + 2L); runCurrent() }
        assertEquals(emptyList<String>(), calls)
        host.registerHeading("people-heading", "people", FocusReturnTarget({ true }) { calls += "people-heading"; true })
        repeat(2) { frame -> runCurrent(); clock.sendFrame(frame + 4L); runCurrent() }
        assertEquals(listOf("people-heading"), calls)
        host.clear()
    }

    @Test fun aDeclinedRoutedLaunchHoldsTheArrivalHeadingWhileItsLauncherReattaches() = runTest {
        val clock = BroadcastFrameClock()
        val host = FocusHandoffHost(CoroutineScope(backgroundScope.coroutineContext + clock))
        val calls = mutableListOf<String>()
        val (add, attachment) = registeredLauncher(calls)
        host.routeChanged("track", "track")
        host.begin(add)
        val sheet = FocusPresentationState(host, null, null)
        sheet.onRemembered()
        runCurrent(); clock.sendFrame(1L); runCurrent()
        host.handoff("target")
        sheet.onForgotten()
        host.routeChanged("destination", "target")
        repeat(3) { frame -> runCurrent(); clock.sendFrame(frame + 2L); runCurrent() }
        // A full-page destination hid the bar. Its consumer declines; the return waits for Add.
        attachment.attached = false
        host.destinationConsumed("destination")
        runCurrent(); clock.sendFrame(5L); runCurrent()
        // Back to a tab while that return still waits: the tab's heading must not race it.
        host.routeChanged("other", "other")
        host.registerHeading("other-heading", "other", FocusReturnTarget({ true }) { calls += "other-heading"; true })
        runCurrent(); clock.sendFrame(6L); runCurrent()
        assertEquals(emptyList<String>(), calls)
        attachment.attached = true
        repeat(2) { frame -> runCurrent(); clock.sendFrame(frame + 7L); runCurrent() }
        assertEquals(listOf("launcher"), calls)
        host.clear()
    }

    /** Regimen page → its own dose sheet → "Add a new medication" (the OTHER kind): `openRegimenAdd`
     *  hands the sheet's flow, begun ON the Supplements route, to Medications as a routed quick-add
     *  (SupplementsScreen onAddNew → AppRoot openCaptureDestination(routedQuickAdd = true)). The form
     *  claims it there; its final close belongs to Medications, so that route's heading takes focus,
     *  never the departing page's still-attached launcher. iOS twin: FocusHandoffTests
     *  testRoutedLaunchBegunOnARouteEndsOnTheDestinationHeading. */
    @Test fun aRoutedLaunchBegunOnARouteEndsOnTheDestinationHeadingNotItsLauncher() = runTest {
        val clock = BroadcastFrameClock()
        val host = FocusHandoffHost(CoroutineScope(backgroundScope.coroutineContext + clock))
        val calls = mutableListOf<String>()
        val (logDose, _) = registeredLauncher(calls)
        host.routeChanged("supplements", "supplements/mem-1")
        host.registerHeading("supplements-heading", "supplements",
            FocusReturnTarget({ true }) { calls += "supplements-heading"; true })
        host.begin(logDose, "supplements")
        val doseSheet = FocusPresentationState(host, null, "supplements")
        doseSheet.onRemembered()
        runCurrent(); clock.sendFrame(1L); runCurrent()
        host.handoff("medications/mem-1")
        doseSheet.onForgotten()
        host.routeChanged("medications", "medications/mem-1")
        host.registerHeading("medications-heading", "medications",
            FocusReturnTarget({ true }) { calls += "medications-heading"; true })
        repeat(3) { frame -> runCurrent(); clock.sendFrame(frame + 2L); runCurrent() }
        // Mid-chain: neither the departing launcher nor an arrival heading takes focus.
        assertEquals(emptyList<String>(), calls)
        host.destinationClaimed("medications")
        val form = FocusPresentationState(host, null, "medications")
        form.onRemembered()
        runCurrent(); clock.sendFrame(5L); runCurrent()
        assertEquals(emptyList<String>(), calls)
        form.onForgotten()
        repeat(2) { frame -> runCurrent(); clock.sendFrame(frame + 6L); runCurrent() }
        assertEquals(listOf("medications-heading"), calls)
        host.clear()
    }

    @Test fun pathlessNavigationFocusesItsHeadingAndCannotLeakIntoTheFirstEditor() = runTest {
        val clock = BroadcastFrameClock()
        val host = FocusHandoffHost(CoroutineScope(backgroundScope.coroutineContext + clock))
        val calls = mutableListOf<String>()
        host.routeChanged("source", "cycle")
        host.begin(FocusReturnTarget({ true }) { calls += "old-launcher"; true }, "source")
        val source = FocusPresentationState(host, null, "source")
        source.onRemembered()
        runCurrent(); clock.sendFrame(1L); runCurrent()
        host.handoff()
        source.onForgotten()
        host.routeChanged("history", "cycle/mem-1/intimacy")
        host.registerHeading("heading", "history", FocusReturnTarget({ true }) { calls += "heading"; true })
        runCurrent(); clock.sendFrame(2L); runCurrent()
        assertEquals(listOf("heading"), calls)
        host.clear()
    }
}
