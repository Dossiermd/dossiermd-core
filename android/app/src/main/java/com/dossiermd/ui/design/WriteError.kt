package com.dossiermd.ui.design

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.ErrorOutline
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.theme.ControlShape
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneTint
import kotlinx.coroutines.delay

/**
 * The one way a rejected write is shown — and **spoken**.
 *
 * Android announces newly appearing content only for a **live region** or on a focus move, and a
 * form rejection is neither: focus stays on the button the user just double-tapped, its label
 * flips "Saving…" → "Save", and a TalkBack user gets silence — which reasonably reads as success.
 * `FormWriteState` is state only, so a call site that draws its own red text
 * loses the announcement. The message stands on a tinted banner in the text colour, never in red
 * text. A check on one field stays under that field, in the field's supporting text.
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
    // A wait that has run out leaves an empty message behind (AuthRetryState.errorMessage).
    val text = message?.takeUnless { it.isBlank() } ?: return
    val failure = remember { AnnouncedFailure() }.apply { show(text) }
    // A wait can tick right after it is first drawn, so TalkBack gets a second to read the banner
    // before a countdown goes quiet.
    var readOut by remember { mutableIntStateOf(0) }
    LaunchedEffect(failure.revision) {
        delay(1_000)
        readOut = failure.revision
    }
    val spoken = text == failure.firstWording || readOut != failure.revision
    val scheme = MaterialTheme.colorScheme
    Row(
        // The outer edge keeps the banner off the sentence above it in a dialog without row spacing.
        modifier.fillMaxWidth().padding(vertical = 4.dp)
            .semantics(mergeDescendants = true) { if (spoken) liveRegion = LiveRegionMode.Polite }
            .background(
                // The sign-in cover is dark in both themes, so the light tint would hide its text.
                if (LocalOnCover.current) scheme.error.copy(alpha = 0.16f) else toneTint(Tone.CLAY),
                ControlShape,
            )
            .padding(horizontal = 12.dp, vertical = 10.dp),
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Icon(Icons.Outlined.ErrorOutline, contentDescription = null, tint = scheme.error, modifier = Modifier.size(18.dp))
        Text(text, style = MaterialTheme.typography.bodySmall, color = scheme.onSurface)
    }
}

/**
 * Tells a new failure from the countdown of one already announced. A wait (`retryWaitText`) rewrites
 * its sentence every second, and spoken each time it would talk over the whole form.
 */
private class AnnouncedFailure {
    var revision = 0
        private set
    var firstWording = ""
        private set
    private var sentence: String? = null
    private var seconds = 0L

    fun show(text: String) {
        val wait = WAIT.find(text)
        val left = wait?.let { (it.groupValues[1].toLongOrNull() ?: 0) * if (it.groupValues[2] == "minute") 60 else 1 } ?: 0
        val around = if (wait == null) text else text.removeRange(wait.range)
        // The same sentence with more time left is a new refusal.
        if (around != sentence || left > seconds) {
            revision++
            firstWording = text
        }
        sentence = around
        seconds = left
    }

    private companion object {
        val WAIT = Regex("""(\d+) (minute|second)s?""")
    }
}
