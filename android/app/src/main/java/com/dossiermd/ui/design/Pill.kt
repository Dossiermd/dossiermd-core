package com.dossiermd.ui.design

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.selection.selectable
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.theme.LocalHighContrast
import com.dossiermd.ui.theme.PillShape
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import com.dossiermd.ui.theme.toneTint

/**
 * A filled, tinted pill for a "pick one/tap to add" row — the app's own pill language, not a bare
 * Material `FilterChip`/`AssistChip`. Unselected reads as a filled `surfaceVariant` pill; selected
 * takes [tone]'s tint and text colour. Always wrap the row in a `FlowRow`, never a
 * `horizontalScroll` `Row` — a pill past the edge of a scroller is invisible with no affordance.
 *
 * Selection is never colour-alone: a selected pill also goes semibold and carries `selected`
 * semantics (via [Modifier.selectable]), and in high contrast — where the tone tints deliberately
 * don't move (`theme/Theme.kt`) — it gains a hairline border, the same "tone doesn't move, so add
 * an outline" rule `SectionCard`'s tinted cards already follow.
 */
@Composable
fun ChoicePill(
    text: String,
    selected: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    tone: Tone = Tone.TEAL,
    role: Role = Role.Checkbox,
    enabled: Boolean = true,
) {
    val changed = LocalFormChanged.current
    val highContrast = LocalHighContrast.current
    val scheme = MaterialTheme.colorScheme
    // The tones are the app's own colours, too dark to read on the green cover.
    val onCover = LocalOnCover.current
    Box(
        modifier
            .selectable(selected = selected, onClick = { changed(); onClick() }, enabled = enabled, role = role)
            .defaultMinSize(minWidth = 44.dp, minHeight = 44.dp)
            .padding(horizontal = 2.dp, vertical = 4.dp),
        contentAlignment = Alignment.Center,
    ) {
        Box(
            Modifier
                .alpha(if (enabled) 1f else 0.38f)
                .clip(PillShape)
                .background(if (!selected) scheme.surfaceVariant else if (onCover) scheme.primary else toneTint(tone))
                .let {
                    if (selected && highContrast) {
                        it.border(1.dp, MaterialTheme.colorScheme.outline, PillShape)
                    } else {
                        it
                    }
                }
                .padding(horizontal = 14.dp, vertical = 8.dp),
        ) {
            Text(
                text,
                style = MaterialTheme.typography.labelMedium,
                fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
                color = if (!selected) scheme.onSurfaceVariant else if (onCover) scheme.onPrimary else toneColor(tone),
            )
        }
    }
}
