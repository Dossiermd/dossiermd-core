package com.dossiermd.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.layout
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.design.announcedAs
import com.dossiermd.ui.theme.LocalHighContrast
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.tabular
import com.dossiermd.ui.theme.toneTint
import com.dossiermd.ui.theme.toneColor

/** Small uppercase micro-label — the design's section/eyebrow tracking-wide caps (web
 *  `SectionLabel`). `tone = TEAL` for an eyebrow above a page title; default is muted.
 *
 *  The uppercasing is visual only: [text] is what a screen reader announces, via
 *  [announcedAs] (as `StatusTag` does) — otherwise the glyphs' own
 *  `.uppercase()` leaked into the semantics tree too, so anything that read this label back (a
 *  test's `onNodeWithText`, TalkBack) saw shouted text nothing on screen actually says that way. */
@Composable
fun SectionLabel(
    text: String,
    modifier: Modifier = Modifier,
    tone: Tone = Tone.MUTED,
) {
    Text(
        text.uppercase(),
        // 10.5sp, semibold, 0.1em tracking — all three from `labelSmall`, which is the eyebrow's
        // own style in the type scale rather than a local override of a general label.
        style = MaterialTheme.typography.labelSmall,
        color = if (tone == Tone.TEAL) {
            MaterialTheme.colorScheme.primary
        } else {
            MaterialTheme.colorScheme.onSurfaceVariant
        },
        modifier = modifier.announcedAs(text),
    )
}

/** The canonical content card (web `SectionCard`): flat, hairline-bordered, 18dp radius, with
 *  an optional uppercase section label and a trailing [action] (e.g. a "View all" link). */
@Composable
fun SectionCard(
    title: String? = null,
    action: (@Composable () -> Unit)? = null,
    onClick: (() -> Unit)? = null,
    tone: Tone? = null,
    /** Null preserves ordinary cards; true/false opts into list-detail selection. */
    selected: Boolean? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    val containerColor = when {
        selected == true -> MaterialTheme.colorScheme.secondaryContainer
        tone != null -> toneTint(tone)
        else -> MaterialTheme.colorScheme.surface
    }
    Card(
        modifier = Modifier
            .fillMaxWidth()
            .let { base ->
                selected?.let { value -> base.semantics { this.selected = value } } ?: base
            }
            .let { if (onClick != null) it.clickable(onClick = onClick) else it },
        colors = CardDefaults.cardColors(containerColor = containerColor,
            contentColor = MaterialTheme.colorScheme.onSurface),
        // A tint carries its own edge, so a toned card needs no hairline — EXCEPT in high
        // contrast, where the tints flatten towards the page and the emergency card (the one
        // that matters) was the only card on the screen without an outline.
        border = if (tone == null || LocalHighContrast.current) {
            BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant)
        } else {
            null
        },
        elevation = CardDefaults.cardElevation(defaultElevation = 0.dp),
    ) {
        Column(
            // The measured card: 16dp horizontal, 12dp vertical, 11dp between rows.
            modifier = Modifier.padding(
                horizontal = Space.cardPaddingH,
                vertical = Space.cardPaddingV,
            ),
            verticalArrangement = Arrangement.spacedBy(Space.rowGap),
        ) {
            if (title != null || action != null) {
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    // Neither side is given a share of the row's width by default, so a long
                    // action label (a meal-card "Add to {Meal}") has nothing to wrap
                    // against and grows across several lines at 2x text scale instead. `weight(1f,
                    // fill = false)` bounds each side to a fair share — enough to wrap sanely —
                    // without forcing a short title/action to stretch the rest of the row.
                    if (title != null) {
                        SectionLabel(title, modifier = Modifier.weight(1f, fill = false))
                    } else {
                        Box(Modifier)
                    }
                    action?.let {
                        Box(Modifier.weight(1f, fill = false).trimTouchTarget(), contentAlignment = Alignment.CenterEnd) { it() }
                    }
                }
            }
            content()
        }
    }
}

/** A header action keeps its 48dp touch target but takes only about the height of its words, so a
 *  card with an action has the same header height as one without. A plain status line is not a touch
 *  target and keeps its own height. */
internal fun Modifier.trimTouchTarget(): Modifier = layout { measurable, constraints ->
    val placeable = measurable.measure(constraints)
    val target = 48.dp.roundToPx()
    val height = when {
        placeable.height < target -> placeable.height
        placeable.height == target -> 24.dp.roundToPx()
        else -> placeable.height - 16.dp.roundToPx() // enlarged words: only the button's own padding
    }
    layout(placeable.width, height) { placeable.place(0, (height - placeable.height) / 2) }
}

/**
 * A single stat tile — a tinted leading icon, a big value, and a label, in a flat
 * bordered card. Tappable when [onClick] is set (the dashboard overview). Mirrors the
 * web app's `StatCard`, so the two clients' overviews look like one product.
 */
@Composable
fun StatCard(
    label: String,
    value: String,
    icon: ImageVector,
    modifier: Modifier = Modifier,
    onClick: (() -> Unit)? = null,
    // The accessible action name for a tappable tile whose visible label doesn't say where it
    // goes (Records' strip: "Conditions" is a fact, not a destination).
    onClickLabel: String? = null,
    hint: String? = null,
    tone: Tone = Tone.TEAL,
) {
    val base = modifier.fillMaxWidth()
    Card(
        modifier = if (onClick != null) base.clickable(onClickLabel = onClickLabel, onClick = onClick) else base,
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
        elevation = CardDefaults.cardElevation(defaultElevation = 0.dp),
    ) {
        // The stat tile: a small tinted glyph, then the figure, then a label and optional hint. The
        // tone is on the icon and never on the figure — a count drawn in ochre is both below AA and
        // the wrong emphasis, since the number is the thing being read.
        Column(
            Modifier.padding(
                horizontal = Space.cardPaddingH,
                vertical = Space.cardPaddingVFigure,
            ),
        ) {
            Icon(
                icon,
                contentDescription = null,
                tint = toneColor(tone),
                modifier = Modifier.size(20.dp),
            )
            Text(
                value,
                style = MaterialTheme.typography.headlineMedium.tabular(),
                modifier = Modifier.padding(top = 10.dp),
            )
            Text(
                label,
                style = MaterialTheme.typography.bodySmall,
                fontWeight = FontWeight.Medium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(top = 6.dp),
            )
            if (hint != null) {
                Text(
                    hint,
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(top = 2.dp),
                )
            }
        }
    }
}

@Composable
fun MutedText(text: String) {
    Text(
        text,
        style = MaterialTheme.typography.bodyMedium,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
}

/** A chart's colours, each beside what it means. Decorative swatches: the words carry the key.
 *  [dashed] is a dashed line's colour and meaning. */
@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
internal fun ColourKey(
    entries: List<Pair<androidx.compose.ui.graphics.Color, String>>,
    dashed: Pair<androidx.compose.ui.graphics.Color, String>? = null,
) {
    androidx.compose.foundation.layout.FlowRow(horizontalArrangement = Arrangement.spacedBy(14.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        entries.forEach { (colour, label) ->
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Box(Modifier.size(12.dp).background(colour, RoundedCornerShape(3.dp)))
                Text(label, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
        dashed?.let { (colour, label) ->
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Row(horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                    repeat(2) { Box(Modifier.size(width = 7.dp, height = 2.dp).background(colour)) }
                }
                Text(label, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}
