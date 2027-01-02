package com.dossiermd.ui.design

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material3.Icon
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.trimTouchTarget
import com.dossiermd.ui.theme.CardShape
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.tabular
import com.dossiermd.ui.theme.toneTint

/**
 * The trailing metadata on a record row: either a tinted [StatusTag] or a plain muted string.
 *
 * A tag is for a *status* — something that changes what you do next. A plain trailing string is for
 * a fact: a date, a role, a count. Rendering a date as a tag makes the eye read it as a warning.
 */
sealed interface RowTrail {
    data class Tag(val text: String, val tone: Tone) : RowTrail
    data class Plain(val text: String) : RowTrail
    /** Decorative navigation affordance; the whole row owns the click action. */
    data object Chevron : RowTrail
    /** Changes the row's setting in place. [label] is its accessible name; the rest of the row
     *  keeps its own click. */
    data class Toggle(val checked: Boolean, val enabled: Boolean, val label: String, val onChange: (Boolean) -> Unit) : RowTrail
}

/** One row in a [RecordSection]. */
data class RecordRow(
    val title: String,
    val subtitle: String? = null,
    val trail: RowTrail? = null,
    val onClick: (() -> Unit)? = null,
    /** Null preserves ordinary rows; true/false opts into single-selection presentation. */
    val selected: Boolean? = null,
    /** Optional leading content (a kind badge, an icon) before the title/subtitle column — e.g.
     *  Sharing's DOC/SET/DICOM kind badge. Additive: null (the default) renders exactly as
     *  before at every existing call site. */
    val leading: (@Composable () -> Unit)? = null,
    /** Optional content below the row, such as Users' pending-role actions. Null preserves
     *  ordinary row geometry; the extra content is outside the row's navigation target. */
    val extra: (@Composable () -> Unit)? = null,
    /** Suggestion actions opt into a button role for hardware keyboard/TalkBack users. */
    val role: Role? = null,
    /** History rows must keep all dated metadata visible at ordinary font sizes too. */
    val subtitleMaxLines: Int = 2,
)

/**
 * One card on a record screen.
 *
 * [tone] fills the whole card rather than a tag inside it, and is reserved for a section that must
 * be read before the rest of the screen — the severe-allergy card is the drawn case, and it is the
 * only one in the set. A tinted card changes how its rows are coloured: subtitles move from
 * `--muted-foreground` to `--foreground` at reduced alpha, because muted is calibrated against the
 * page background and drops below AA once it sits on a tint.
 */
data class RecordSection(
    val label: String,
    val rows: List<RecordRow>,
    val tone: Tone? = null,
    /** A control beside the label, such as "Add". */
    val action: (@Composable () -> Unit)? = null,
    /** A control under the last row, such as "2 resolved". */
    val footer: (@Composable () -> Unit)? = null,
)

/**
 * **One list archetype, sixteen configurations.**
 *
 * Care team, Insurance, Immunisations, Medical history, Condition hubs, Allergies, Genetics,
 * Screening, Reports, Data quality, Import, Users, Help, API keys, Reminders and Devices are all
 * this: a header, then section cards of title / subtitle / trailing tag. Building them as sixteen
 * layouts is the mistake the drawings deliberately argue against — the screens differ in their
 * content, their grouping and their tone assignment, and in nothing else.
 *
 * The screens that are *not* this are the ones with a chart, a form or a conversation in them. If a
 * new screen fits the shape, it belongs here rather than in a seventeenth file.
 */
@Composable
fun RecordListBody(
    sections: List<RecordSection>,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(Space.cardGap),
    ) {
        sections.forEach { section -> RecordSectionCard(section) }
    }
}

@Composable
private fun RecordSectionCard(section: RecordSection) {
    val tinted = section.tone != null
    Card(
        shape = CardShape,
        colors = CardDefaults.cardColors(
            containerColor = if (tinted) {
                toneTint(section.tone!!)
            } else {
                MaterialTheme.colorScheme.surface
            },
        ),
        // A tinted card carries its own edge; a hairline on top of a tint reads as a second border.
        border = if (tinted) null else BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
        elevation = CardDefaults.cardElevation(defaultElevation = 0.dp),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(
            Modifier.padding(
                horizontal = Space.cardPaddingH,
                vertical = Space.cardPaddingV,
            ),
            verticalArrangement = Arrangement.spacedBy(Space.rowGap),
        ) {
            val label: @Composable () -> Unit = { Text(
                section.label.uppercase(),
                style = MaterialTheme.typography.labelSmall,
                // The design system renders this label in --ink-3, which is a hairline token and
                // measures 2.6-2.9:1 across the 78 instances in the set. It is not a text token;
                // secondary text in this system is --muted-foreground, and on a tint it is
                // --foreground. See android/CLAUDE.md, "UI conventions".
                color = if (tinted) {
                    MaterialTheme.colorScheme.onSurface
                } else {
                    MaterialTheme.colorScheme.onSurfaceVariant
                },
                modifier = Modifier.announcedAs(section.label),
            ) }
            if (section.action == null) label() else Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                label()
                Box(Modifier.trimTouchTarget()) { section.action.invoke() }
            }
            section.rows.forEach { row -> RecordRowItem(row, tinted) }
            section.footer?.invoke()
        }
    }
}

@Composable
private fun RecordRowItem(row: RecordRow, onTint: Boolean) {
    val placement = StatusTagPlacement.forFontScale(LocalDensity.current.fontScale)
    val trailBelow = placement == StatusTagPlacement.BelowValue && row.trail != RowTrail.Chevron && row.trail !is RowTrail.Toggle
    val subtitleColor = if (onTint) {
        // Foreground at 0.8 on a tint, rather than muted-foreground: hierarchy without dropping
        // the contrast the tint already costs.
        MaterialTheme.colorScheme.onSurface.copy(alpha = 0.8f)
    } else {
        MaterialTheme.colorScheme.onSurfaceVariant
    }

    Row(
        Modifier
            .fillMaxWidth()
            .let { base ->
                row.selected?.let { selected ->
                    base
                        .clip(CardShape)
                        .background(
                            if (selected) MaterialTheme.colorScheme.secondaryContainer else MaterialTheme.colorScheme.surface,
                        )
                        .semantics { this.selected = selected }
                } ?: base
            }
            .let {
                if (row.onClick != null) {
                    it.clickable(role = row.role, onClick = row.onClick).defaultMinSize(minHeight = Space.hitTarget)
                } else {
                    it
                }
            }
            .let {
                if (row.selected != null) {
                    // Keep text and intrinsic-width metadata clear of the 18dp clipped corners;
                    // the outer clickable still owns the whole 44dp target and rounded ripple.
                    it.padding(horizontal = 10.dp, vertical = 4.dp)
                } else {
                    it
                }
            },
        verticalAlignment = Alignment.Top,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        row.leading?.invoke()
        // A title on its own lines up with its chevron; with a subtitle the row starts at the top.
        Column(Modifier.weight(1f).let { if (row.subtitle == null) it.align(Alignment.CenterVertically) else it }) {
            Text(
                row.title,
                style = MaterialTheme.typography.titleSmall,
                color = MaterialTheme.colorScheme.onSurface,
                // At standard size titles take two lines; enlarged text can grow the row.
                maxLines = if (placement == StatusTagPlacement.BelowValue) Int.MAX_VALUE else 2,
                overflow = TextOverflow.Ellipsis,
            )
            if (row.subtitle != null) {
                Text(
                    row.subtitle,
                    style = MaterialTheme.typography.bodySmall,
                    color = subtitleColor,
                    // A one-line cap clipped multi-part subtitles mid-word ("Blood glu…"). Two
                    // lines covers every configuration this archetype carries without growing the
                    // row unboundedly; enlarged text still wraps freely.
                    maxLines = if (placement == StatusTagPlacement.BelowValue) Int.MAX_VALUE else row.subtitleMaxLines,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.padding(top = Space.titleToSubtitle),
                )
            }
            // Past 1.3x the tag leaves the trailing edge and sits under the value. It is the same
            // tag at the same size — the pill does not grow with the text, or it starts reading as
            // a button.
            if (trailBelow) {
                row.trail?.let { trail ->
                    Row(Modifier.padding(top = 6.dp)) { Trail(trail, subtitleColor) }
                }
            }
        }
        if (!trailBelow) {
            row.trail?.let { trail ->
                if (trail == RowTrail.Chevron) {
                    Icon(Icons.AutoMirrored.Filled.KeyboardArrowRight, contentDescription = null,
                        tint = subtitleColor, modifier = Modifier.align(Alignment.CenterVertically))
                } else Trail(trail, subtitleColor)
            }
        }
    }
    row.extra?.invoke()
}

@Composable
private fun Trail(trail: RowTrail, plainColor: Color) {
    when (trail) {
        RowTrail.Chevron -> Icon(Icons.AutoMirrored.Filled.KeyboardArrowRight, contentDescription = null, tint = plainColor)
        is RowTrail.Tag -> StatusTag(trail.text, trail.tone)
        is RowTrail.Toggle -> Switch(checked = trail.checked, onCheckedChange = trail.onChange, enabled = trail.enabled,
            modifier = Modifier.semantics { contentDescription = trail.label })
        // A trailing figure never truncates and never shrinks: a clipped dose, date or count is
        // a safety problem, not a layout one. It is unweighted, so it takes its intrinsic width and
        // the title beside it gives way instead. Tabular figures, because it sits in a column.
        is RowTrail.Plain -> Text(
            trail.text,
            style = MaterialTheme.typography.bodySmall.tabular(),
            fontWeight = FontWeight.Normal,
            color = plainColor,
            maxLines = 1,
        )
    }
}

/** Same un-tinted section geometry as RecordListBody, with rows composed only as needed.
 * The enclosing lazy list must use zero item spacing; this adds its own section gap. */
internal fun androidx.compose.foundation.lazy.LazyListScope.recordSectionItems(
    key: String,
    label: String,
    count: Int,
    rowAt: (Int) -> RecordRow,
) {
    item(key = "$key/header") {
        LazyCardRow(first = true, last = count == 0, showDivider = false) {
            Text(label.uppercase(), style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.fillMaxWidth().padding(top = Space.cardPaddingV,
                    bottom = if (count == 0) Space.cardPaddingV else Space.rowGap).announcedAs(label))
        }
    }
    items(count = count, key = { "$key/row/$it" }) { index ->
        LazyCardRow(first = false, last = index == count - 1, showDivider = false) {
            Column(Modifier.fillMaxWidth().padding(bottom = if (index == count - 1) Space.cardPaddingV else Space.rowGap)) {
                RecordRowItem(rowAt(index), onTint = false)
            }
        }
    }
    item(key = "$key/gap") {
        androidx.compose.foundation.layout.Spacer(Modifier.padding(top = Space.cardGap))
    }
}
