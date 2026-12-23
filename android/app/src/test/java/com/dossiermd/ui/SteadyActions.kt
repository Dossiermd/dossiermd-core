package com.dossiermd.ui

import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.layout.findRootCoordinates
import androidx.compose.ui.semantics.SemanticsNode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsNodeInteraction
import androidx.compose.ui.test.performClick as composePerformClick
import androidx.compose.ui.test.performScrollTo as composePerformScrollTo
import androidx.compose.ui.unit.toSize

/** How long an action waits for its node, in real time. */
private const val ACTION_WAIT_MS = 10_000L

/**
 * The tap every test uses instead of Compose's own `performClick`.
 *
 * Compose taps the middle of the node whatever is there. A button a request still holds disabled, or one
 * that a late answer has just pushed off the screen, swallows the tap without a word, and the test fails
 * later on something else: the cause of most random Android failures. This one waits until the node is
 * there and enabled, brings its middle on screen, and says so when that never happens.
 *
 * In this package it wins over the star import `androidx.compose.ui.test.*`; `ComposeRuleVersionTest` refuses
 * an explicit import of Compose's. Use [tapEvenIfDisabled] to prove that a locked button does nothing.
 */
fun SemanticsNodeInteraction.performClick(): SemanticsNodeInteraction {
    val node = awaitNode("be enabled") { SemanticsProperties.Disabled !in it.config }
    if (!node.middleIsOnScreen()) {
        val scroll = runCatching { composePerformScrollTo() }
        if (!fetchSemanticsNode().middleIsOnScreen()) {
            throw AssertionError("The middle of the node is off the screen, so a tap would miss it", scroll.exceptionOrNull())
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

private fun SemanticsNode.middleIsOnScreen(): Boolean {
    val middle = positionInRoot + Offset(size.width / 2f, size.height / 2f)
    // The bounds are cut by a scrolling parent, but not by the edge of the window.
    val window = layoutInfo.coordinates.findRootCoordinates().size.toSize()
    return middle in boundsInRoot && middle in Rect(Offset.Zero, window)
}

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
