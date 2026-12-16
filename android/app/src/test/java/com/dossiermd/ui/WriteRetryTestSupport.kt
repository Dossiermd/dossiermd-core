package com.dossiermd.ui

import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.ComposeContentTestRule
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo

/**
 * After a keyed write ends in an unknown outcome ([KEYED_WRITE_UNKNOWN]) the form locks (the bytes
 * and key are frozen) and offers Retry in place — the only way to re-send, always under the same
 * key. The old flow re-pressed the form's own Save, which is now disabled while the form is locked.
 *
 * Retry sits in the form's message region, which can be scrolled out of a tall form: a touch on a
 * node outside the viewport lands on nothing, so it is scrolled into view first (when it has a
 * scrolling ancestor at all).
 */
internal fun ComposeContentTestRule.retryUnknownWrite() {
    val retry = onNode(hasText("Retry") and hasClickAction())
    runCatching { retry.performScrollTo() }
    retry.performClick()
}
