package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsNode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsNodeInteraction
import androidx.compose.ui.test.performClick as composePerformClick
import androidx.compose.ui.test.performScrollTo as composePerformScrollTo

/** How long an action waits for its node, in real time. */
private const val ACTION_WAIT_MS = 10_000L

/**
 * The tap every test uses instead of Compose's own `performClick`.
 *
 * Compose taps the middle of the node's visible part, whatever is there. A button a request still holds
 * disabled, or one that a late answer has just pushed out of a scrolling list, swallows the tap without a word, and
 * the test fails later on something else: the cause of most random Android failures. This one waits until
 * the node is there and enabled, scrolls to it when it is hidden, and says so when that never happens.
 *
 * In this package it wins over the star import `androidx.compose.ui.test.*`; `ComposeRuleVersionTest` refuses
 * an explicit import of Compose's. Use [tapEvenIfDisabled] to prove that a locked button does nothing.
 */
fun SemanticsNodeInteraction.performClick(): SemanticsNodeInteraction {
    val node = awaitNode("be enabled") { SemanticsProperties.Disabled !in it.config }
    if (node.isCutOff()) {
        val scroll = runCatching { composePerformScrollTo() }
        if (fetchSemanticsNode().isCutOff()) {
            throw AssertionError("No part of the node is showing, so a tap would miss it", scroll.exceptionOrNull())
        }
    }
    return composePerformClick()
}

/** Compose's `performScrollTo`, once the node is there. */
fun SemanticsNodeInteraction.performScrollTo(): SemanticsNodeInteraction {
    awaitNode("appear") { true }
    return composePerformScrollTo()
}

/** A tap on a button that is expected to be locked: it must do nothing. */
fun SemanticsNodeInteraction.tapEvenIfDisabled(): SemanticsNodeInteraction = composePerformClick()

/** A parent that scrolls or clips hides all of it. A tap past the edge of the window still lands in a test. */
private fun SemanticsNode.isCutOff() = boundsInRoot.isEmpty

private fun SemanticsNodeInteraction.awaitNode(goal: String, ready: (SemanticsNode) -> Boolean): SemanticsNode {
    val deadline = System.nanoTime() + ACTION_WAIT_MS * 1_000_000
    while (true) {
        val found = runCatching { fetchSemanticsNode() }
        found.getOrNull()?.takeIf(ready)?.let { return it }
        found.exceptionOrNull()?.let { if (it !is AssertionError) throw it }
        if (System.nanoTime() > deadline) {
            throw AssertionError("The node did not $goal within $ACTION_WAIT_MS ms", found.exceptionOrNull())
        }
        Thread.sleep(10)
    }
}
