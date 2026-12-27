package com.dossiermd.ui

import androidx.compose.foundation.border
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowRight
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.design.DossierScreen
import com.dossiermd.ui.design.ScreenHeader
import com.dossiermd.ui.design.ScreenTitleVariant
import com.dossiermd.ui.theme.CardShape
import com.dossiermd.ui.theme.ControlShape
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneTint

/**
 * One row of an index tab — More or Records.
 *
 * [group] is the heading it sits under. [status] is the one-line summary the drawings put beneath
 * each row — "3 of 5 today", "Nothing this week" — and is null where the screen has nothing worth
 * summarising, which renders as a row with no subtitle rather than as an empty line.
 */
data class HubEntry(
    val route: String,
    val label: String,
    val icon: ImageVector,
    val group: String,
    val status: String? = null,
    val tone: Tone = Tone.MUTED,
    val badge: String? = null,
    val badgeDescription: String? = null,
)

/** A tab that is an index of destinations — More, and Records (one component). [top] draws above
 *  the groups (Records' summary strip and profile row). A group with no entries does not render. */
@Composable
internal fun IndexScreen(
    title: String,
    intro: String?,
    entries: List<HubEntry>,
    groupOrder: List<String>,
    onSelect: (String) -> Unit,
    titleVariant: ScreenTitleVariant = ScreenTitleVariant.STANDARD,
    top: (@Composable ColumnScope.() -> Unit)? = null,
) {
    DossierScreen(
        header = { ScreenHeader(title = title, intro = intro, titleVariant = titleVariant) },
        contentSpacing = 14.dp,
    ) {
        top?.invoke(this)
        val byGroup = entries.groupBy { it.group }
        groupOrder.forEach { group ->
            val rows = byGroup[group].orEmpty()
            if (rows.isNotEmpty()) HubGroup(group, rows, onSelect)
        }
    }
}

/**
 * More — the household, the schedule and the settings, not the daily surface.
 *
 * Household, Schedule, Sharing, Data and System ([moreGroups]). **A group with no enabled children does
 * not render** — gone, not greyed. Settings never hides its own switches, or a unit that switched
 * something off would have no way to switch it back on.
 */
@Composable
fun MoreScreen(
    entries: List<HubEntry>,
    groupOrder: List<String>,
    onSelect: (String) -> Unit,
    repo: com.dossiermd.data.DossierMDRepository? = null,
    session: com.dossiermd.data.Session? = null,
    titleVariant: ScreenTitleVariant = moreHeaderTitleVariant(entries),
) {
    if (repo != null && session != null) {
        MoreLiveSummaries(repo, session, entries, groupOrder, onSelect)
        return
    }
    IndexScreen(
        title = "More",
        intro = if (titleVariant == ScreenTitleVariant.PROMINENT) "Household, schedule, sharing, data and settings" else null,
        entries = entries,
        groupOrder = groupOrder,
        onSelect = onSelect,
        titleVariant = titleVariant,
    )
}

/** The index's group frame: an uppercase heading and one bordered card. [HubGroup] and the Trends library
 *  both draw their rows inside it — one component for "a titled group of rows". */
@Composable
internal fun IndexGroupCard(title: String, content: @Composable ColumnScope.() -> Unit) {
    Column {
        Text(
            title.uppercase(),
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Spacer(Modifier.height(Space.rowCardGap))
        Column(
            Modifier
                .fillMaxWidth()
                .clip(CardShape)
                .background(MaterialTheme.colorScheme.surface)
                .border(1.dp, MaterialTheme.colorScheme.outlineVariant, CardShape),
            content = content,
        )
    }
}

@Composable
private fun HubGroup(
    group: String,
    rows: List<HubEntry>,
    onSelect: (String) -> Unit,
) {
    IndexGroupCard(group) {
        rows.forEach { row ->
            HubRow(label = row.label, status = row.status, badge = row.badge, badgeDescription = row.badgeDescription, onClick = { onSelect(row.route) })
        }
    }
}

/** An index row: the label, its one-line summary, and a badge or a chevron. The index is a quiet filing
 *  list and deliberately has no leading icon column. */
@Composable
internal fun HubRow(
    label: String,
    status: String?,
    badge: String? = null,
    badgeDescription: String? = null,
    onClick: () -> Unit,
) {
    Row(
        Modifier
            .fillMaxWidth()
            .heightIn(min = 44.dp)
            .clickable(onClick = onClick)
            .padding(horizontal = 14.dp, vertical = Space.cardPaddingV),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(11.dp),
    ) {
        Column(Modifier.weight(1f)) {
            Text(
                label,
                style = MaterialTheme.typography.titleSmall,
                color = MaterialTheme.colorScheme.onSurface,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
            if (status != null) {
                Text(
                    status,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.padding(top = Space.titleToSubtitle),
                )
            }
        }
        if (badge != null) {
            Surface(
                shape = ControlShape,
                color = toneTint(Tone.MUTED),
                modifier = if (badgeDescription != null) Modifier.clearAndSetSemantics {
                    contentDescription = badgeDescription
                } else Modifier,
            ) {
                Text(
                    badge,
                    modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurface,
                )
            }
        } else {
            Icon(
                Icons.AutoMirrored.Outlined.KeyboardArrowRight,
                contentDescription = null,
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.size(18.dp),
            )
        }
    }
}
