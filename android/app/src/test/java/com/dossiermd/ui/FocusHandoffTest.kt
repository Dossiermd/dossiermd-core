package com.dossiermd.ui

import org.junit.Assert.assertEquals
import org.junit.Test

/** Policy twin for the planned iOS FocusHandoffTests; no platform focus mocks. */
class FocusHandoffTest {
    @Test fun detachedLauncherFallsBackOnceAfterTheFinalClose() {
        var attached = true
        var launcherCalls = 0
        var headingCalls = 0
        val focus = FocusHandoff()
        focus.begin(FocusReturnTarget({ attached }) { launcherCalls++; true })
        focus.handoff()
        assertEquals(0, launcherCalls)
        attached = false
        val heading = FocusReturnTarget({ true }) { headingCalls++; true }
        focus.finish(heading)
        focus.finish(heading)
        focus.clear()
        assertEquals(0, launcherCalls)
        assertEquals(1, headingCalls)
    }

    @Test fun failedRequestFallsThroughToHeading() {
        val calls = mutableListOf<String>()
        val focus = FocusHandoff()
        focus.begin(FocusReturnTarget({ true }) { calls += "launcher"; false })
        focus.finish(FocusReturnTarget({ true }) { calls += "heading"; true })
        assertEquals(listOf("launcher", "heading"), calls)
    }

    // These are independent policies. Real nesting is exercised in FocusHandoffComposeTest.
    @Test fun independentFlowsRetainTheirOwnLaunchers() {
        val calls = mutableListOf<String>()
        val parent = FocusHandoff()
        val child = FocusHandoff()
        val fallback = FocusReturnTarget({ true }) { calls += "heading"; true }
        parent.begin(FocusReturnTarget({ true }) { calls += "page launcher"; true })
        child.begin(FocusReturnTarget({ true }) { calls += "editor control"; true })
        child.finish(fallback)
        assertEquals(listOf("editor control"), calls)
        parent.finish(fallback)
        assertEquals(listOf("editor control", "page launcher"), calls)
    }

    @Test fun sessionClearCancelsPendingReturn() {
        var calls = 0
        val target = FocusReturnTarget({ true }) { calls++; true }
        val focus = FocusHandoff()
        focus.begin(target)
        focus.handoff()
        focus.clear()
        focus.finish(target)
        assertEquals(0, calls)
    }

    @Test fun hiddenOrDisabledTargetsAreNeverRequested() {
        var calls = 0
        val unavailable = FocusReturnTarget({ false }) { calls++; true }
        val focus = FocusHandoff()
        focus.begin(unavailable)
        focus.finish(unavailable)
        assertEquals(0, calls)
    }

    @Test fun successfulLauncherConsumesThePresentationBeforeCallingOut() {
        var calls = 0
        val focus = FocusHandoff()
        val fallback = FocusReturnTarget({ true }) { calls += 100; true }
        focus.begin(FocusReturnTarget({ true }) { calls++; focus.finish(fallback); true })
        focus.finish(fallback)
        assertEquals(1, calls)
    }
}
