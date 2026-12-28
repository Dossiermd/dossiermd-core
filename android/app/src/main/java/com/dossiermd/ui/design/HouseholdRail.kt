package com.dossiermd.ui.design

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.relocation.BringIntoViewRequester
import androidx.compose.foundation.relocation.bringIntoViewRequester
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import androidx.compose.runtime.withFrameNanos
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor

/**
 * One person on the household rail.
 *
 * [status] is the dot under the name and follows the app-wide tone assignment — sage for nothing
 * outstanding, ochre for something due, clay for something overdue. It is null where the person has
 * no state worth a dot, which renders as a gap rather than as a grey dot, so the eye is not drawn to
 * people who are fine.
 *
 * [statusWord] says what the dot means, on screen beside it; [statusLabel] is the full sentence a
 * screen reader hears. The dot is never the only signal.
 */
data class RailPerson(
    val id: String,
    val name: String,
    val shortName: String,
    val status: Tone? = null,
    val statusLabel: String? = null,
    /** The dot's meaning in a word or two, shown beside it. */
    val statusWord: String? = null,
)

/**
 * The household rail — who this record is about, at the top of Home.
 *
 * It is the piece of 1C the blend kept: "who is this for" is answered before you read anything or
 * record anything, rather than being buried in a picker. It persists onto the person profile and
 * into the capture sheet for the same reason.
 *
 * **A one-person unit does not render this at all.** Solo mode hides the rail and relabels People to
 * My profile; it is a rendering difference, not a separate build, so the caller passes a
 * single-element list and gets nothing rather than a rail of one.
 *
 * Up to four people share the width equally, which is the drawn case. Beyond four the row scrolls
 * horizontally at a fixed item width rather than shrinking every avatar — a household can hold more
 * people than a rail, and the drawn overflow affordance ("+3 more", a People sheet) was tried and
 * retired when the set consolidated on the five-tab model.
 *
 * Avatars are [MemberAvatar][com.dossiermd.ui.MemberAvatar], passed in through [avatar]. The
 * drawings show initials on a tinted tile; that was a drawing convenience, and the kit's avatar
 * fetches a photo where one exists and falls back to a name-seeded generated one.
 */
@Composable
fun HouseholdRail(
    people: List<RailPerson>,
    selectedId: String?,
    onSelect: ((RailPerson) -> Unit)?,
    avatar: @Composable (RailPerson) -> Unit,
    modifier: Modifier = Modifier,
) {
    if (people.size < 2) return

    // Up to four share the width equally; beyond that the row scrolls at a fixed item width. A
    // scroll state is only remembered in the branch that can scroll, so the common case allocates
    // nothing.
    val evenlyShared = people.size <= EVENLY_SHARED_LIMIT
    val selectedRequester = remember { BringIntoViewRequester() }
    LaunchedEffect(selectedId, people.map { it.id }) {
        if (!evenlyShared && people.any { it.id == selectedId }) {
            // The selected record may change outside this rail (for example the person chip).
            // Keep its existing position/order, but reveal it after its layout is attached.
            withFrameNanos { }
            selectedRequester.bringIntoView()
        }
    }
    val rowModifier = modifier
        .fillMaxWidth()
        .let { if (evenlyShared) it else it.horizontalScroll(rememberScrollState()) }

    Row(rowModifier, horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap)) {
        people.forEach { person ->
            val active = person.id == selectedId
            Column(
                Modifier
                    .let { if (active) it.bringIntoViewRequester(selectedRequester) else it }
                    .let { if (evenlyShared) it.weight(1f) else it.width(OVERFLOW_ITEM_WIDTH) }
                    .clip(RoundedCornerShape(14.dp))
                    .background(
                        if (active) MaterialTheme.colorScheme.secondaryContainer
                        else androidx.compose.ui.graphics.Color.Transparent,
                    )
                    .let { item ->
                        if (onSelect == null) item else item.clickable { onSelect(person) }
                    }
                    .padding(horizontal = 2.dp, vertical = 6.dp)
                    .semantics {
                        contentDescription = listOfNotNull(
                            person.name,
                            person.statusLabel,
                            if (active) "selected" else null,
                        ).joinToString(", ")
                    },
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(5.dp),
            ) {
                Box(
                    Modifier
                        .size(Space.iconTile)
                        .clip(CircleShape)
                        .let {
                            // The active person is ringed rather than tinted: the tile behind the
                            // whole item already carries the selection, and a second fill would
                            // put two selected-looking treatments on one item.
                            if (active) {
                                it.border(2.dp, MaterialTheme.colorScheme.primary, CircleShape)
                            } else {
                                it
                            }
                        },
                    contentAlignment = Alignment.Center,
                ) { avatar(person) }

                Text(
                    person.shortName,
                    style = MaterialTheme.typography.bodySmall,
                    fontWeight = if (active) FontWeight.SemiBold else FontWeight.Normal,
                    color = MaterialTheme.colorScheme.onSurface,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )

                if (person.status != null) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                        Box(
                            Modifier
                                .size(8.dp)
                                .clip(CircleShape)
                                .background(toneColor(person.status)),
                        )
                        person.statusWord?.let {
                            Text(
                                it,
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                    }
                }
            }
        }
    }
}

/** Above this many people the rail scrolls instead of sharing the width. */
private const val EVENLY_SHARED_LIMIT = 4

private val OVERFLOW_ITEM_WIDTH = 76.dp

/** The vertical gap between the rail and whatever sits above it in the header. */
@Composable
fun RailSpacer() = Spacer(Modifier.height(12.dp))
