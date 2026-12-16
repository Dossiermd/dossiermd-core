package com.dossiermd.ui.design

import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics

/**
 * The one way a rejected write is shown — and **spoken**.
 *
 * Android announces newly appearing content only for a **live region** or on a focus move, and a
 * form rejection is neither: focus stays on the button the user just double-tapped, its label
 * flips "Saving…" → "Save", and a TalkBack user gets silence — which reasonably reads as success.
 * `FormWriteState` is state only, so each of ~136 call sites renders its own
 * `write.error?.let { Text(it, color = error) }`, and only six of them marked it live. That six
 * exist, with comments naming this exact failure mode, is what makes it drift rather than a
 * decision.
 *
 * **Polite, never Assertive.** All six correct sites are Polite, `RegimenActionReceiptTest` pins
 * Polite, and Assertive interrupts whatever is mid-utterance for a message that then sits on
 * screen indefinitely — the wrong trade for a form error the user is already looking at.
 *
 * Renders nothing when there is nothing to say, so it is safe to drop in unconditionally.
 * Deliberately NOT used for `OfflineBanner`: that is a persistent strip describing a condition,
 * not a transient rejection, and the quick-log path already fires a toast TalkBack speaks.
 */
@Composable
fun WriteError(message: String?, modifier: Modifier = Modifier) {
    val text = message ?: return
    Text(
        text,
        modifier = modifier.fillMaxWidth().semantics { liveRegion = LiveRegionMode.Polite },
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.error,
    )
}
