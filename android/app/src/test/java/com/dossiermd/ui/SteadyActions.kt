package com.dossiermd.ui

import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsNode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.test.SemanticsNodeInteraction
import androidx.compose.ui.test.performClick as composePerformClick
import androidx.compose.ui.test.performScrollTo as composePerformScrollTo
import org.robolectric.shadows.ShadowLooper

/** How long an action waits for its node, in real time. */
private const val ACTION_WAIT_MS = 10_000L

/**
 * The tap every test uses instead of Compose's own `performClick`.
 *
 * Compose taps the middle of the node's visible part, whatever is there. A button a request still holds
 * disabled, or one that a late answer has just pushed out of a scrolling list, swallows the tap without a
 * word, and the test fails later on something else: the cause of most random Android failures. This one
 * waits until the node is there and enabled, scrolls to it when it is hidden, and says so when that never
 * happens. It never moves the test clock. For a button that a `delay` in the app unlocks, wait with
 * `waitUntil` first; when the test has stopped the clock, with `awaitUiWithFrames` and
 * `scrollIntoViewWithFrames`.
 *
 * In this package it wins over the star import `androidx.compose.ui.test.*`; `ComposeRuleVersionTest` refuses
 * an explicit import of Compose's. Use [tapEvenIfDisabled] to prove that a locked button does nothing.
 */
fun SemanticsNodeInteraction.performClick(): SemanticsNodeInteraction {
    awaitNode("enabled") { SemanticsProperties.Disabled !in it.config }
    return bringOnScreen().composePerformClick()
}

/** Compose's `performScrollTo`, once the node is there. */
fun SemanticsNodeInteraction.performScrollTo(): SemanticsNodeInteraction {
    awaitNode("there") { true }
    return composePerformScrollTo()
}

/** A tap that lands on a button expected to be locked: it must do nothing. */
fun SemanticsNodeInteraction.tapEvenIfDisabled(): SemanticsNodeInteraction {
    awaitNode("there") { true }
    return bringOnScreen().composePerformClick()
}

private fun SemanticsNodeInteraction.bringOnScreen(): SemanticsNodeInteraction {
    if (fetchSemanticsNode().isCutOff() && canScroll()) composePerformScrollTo()
    if (fetchSemanticsNode().isCutOff()) {
        throw AssertionError("No part of the node is showing, so a tap would miss it. If the test stopped the clock, use scrollIntoViewWithFrames")
    }
    return this
}

/** A parent that scrolls or clips hides all of it. A tap past the edge of the window still lands in a test. */
private fun SemanticsNode.isCutOff() = boundsInRoot.isEmpty

/** Whether a scroll moves the node. Compose's `performScrollTo` never returns when the clock is stopped. */
private fun SemanticsNodeInteraction.canScroll(): Boolean {
    val node = fetchSemanticsNode()
    val before = node.positionInRoot
    return generateSequence(node.parent) { it.parent }
        .mapNotNull { it.config.getOrNull(SemanticsActions.ScrollBy)?.action }
        .any { scrollBy -> listOf(1f, -1f).any { scrollBy(it, it); fetchSemanticsNode().positionInRoot != before } }
}

private fun SemanticsNodeInteraction.awaitNode(state: String, ready: (SemanticsNode) -> Boolean): SemanticsNode {
    val deadline = System.nanoTime() + ACTION_WAIT_MS * 1_000_000
    while (true) {
        ShadowLooper.idleMainLooper()
        Snapshot.sendApplyNotifications()
        val found = runCatching { transientLayoutAs(null) { fetchSemanticsNode() } }
        found.getOrNull()?.takeIf(ready)?.let { return it }
        found.exceptionOrNull()?.let { if (it !is AssertionError) throw it }
        if (System.nanoTime() > deadline) {
            throw AssertionError("The node was not $state within $ACTION_WAIT_MS ms", found.exceptionOrNull())
        }
        Thread.sleep(10)
    }
}
