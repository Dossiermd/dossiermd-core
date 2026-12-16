package com.dossiermd.ui.design

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.text
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import com.dossiermd.ui.theme.PillShape
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneTint

/**
 * The tinted status tag that sits on the trailing edge of almost every list row.
 *
 * **This is not a Badge, and it is deliberately built once.** The distinction is the colour rule
 * that the whole redesign turns on: the tag takes its *fill* from a tone token and its *text* from
 * `--foreground`. Material's Badge — and the design system's own — render status variants as tone
 * text on a tone tint (`bg-sage-tint text-sage`), which measures 3.32:1 on sage and 2.47:1 on ochre
 * at this size. Those are the highest-stakes strings in the app when they carry a lab flag, so the
 * Android side takes the corrected form and this component is the only place it is expressed.
 *
 * Tone assignment is fixed app-wide and is not a per-call decision:
 *
 * | Tone | Means |
 * | --- | --- |
 * | [Tone.SAGE] | in range, done, complete |
 * | [Tone.OCHRE] | due, elevated, needs attention |
 * | [Tone.CLAY] | overdue, severe, destructive |
 * | [Tone.STEEL], [Tone.PLUM] | categorical only — no severity |
 * | [Tone.MUTED] | scheduled, inactive, or simply a label |
 *
 * **Tone is never the only signal.** Every tag states its status in words as well, which is what
 * makes the set survive high contrast, where the tint moves and the tone does not.
 *
 * The pill does not grow with the font scale — 11.5sp semibold, 3dp x 9dp — because a status tag
 * that grows starts reading as a button. At 2.0x it leaves the trailing edge and sits under the
 * value instead; see [StatusTagPlacement].
 *
 * **The casing and tracking are applied here and nowhere else.** The drawings render every row tag
 * as a tracked uppercase micro-label (`VOICE`, `DEVICE`, `TYPED`), but the transform used to live
 * at the call site — `Documents` shouted, All entries and Notifications did not — so the same
 * status read as two different things on two screens. The tracking is the app's own uppercase-label
 * token, not a second number.
 *
 * What is *announced* stays sentence case: a screen reader spelling out "Q-U-E-U-E-D" is the known
 * cost of shouting in the semantics tree, so the pill carries [text] as given and only the glyphs
 * are uppercased.
 */
@Composable
fun StatusTag(
    text: String,
    tone: Tone,
    modifier: Modifier = Modifier,
    maxLines: Int = 1,
) {
    val announced = AnnotatedString(text)
    Box(
        modifier
            // Shape the fill, not the glyphs: a wrapped label can reach the capsule's corners.
            // Twins: web Badge and iOS Pill also round the background without masking text.
            .background(toneTint(tone), PillShape)
            .padding(PaddingValues(horizontal = Space.pillPaddingH, vertical = Space.pillPaddingV))
            .clearAndSetSemantics { this.text = announced },
    ) {
        Text(
            text.uppercase(),
            style = MaterialTheme.typography.bodySmall.copy(
                letterSpacing = MaterialTheme.typography.labelSmall.letterSpacing,
            ),
            fontWeight = FontWeight.SemiBold,
            // Text on a tinted fill is --foreground, never --muted-foreground: muted is calibrated
            // against the page background and lands near 4.4:1 once it moves onto a tint.
            color = MaterialTheme.colorScheme.onSurface,
            maxLines = maxLines,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

/**
 * Where a row's status tag sits, which changes with the font scale rather than with the screen.
 *
 * At 1.0x the tag is trailing metadata on the row's right edge. Past [TRAILING_LIMIT] it moves
 * below the value: at that size a trailing pill either squeezes the title into two words or wraps,
 * and once it is wide enough to notice it reads as a button. Rows grow rather than truncate, so the
 * tag follows the content down.
 */
enum class StatusTagPlacement {
    Trailing,
    BelowValue,
    ;

    companion object {
        /** Above this font scale the tag leaves the trailing edge. */
        const val TRAILING_LIMIT = 1.3f

        fun forFontScale(fontScale: Float): StatusTagPlacement =
            if (fontScale > TRAILING_LIMIT) BelowValue else Trailing
    }
}
