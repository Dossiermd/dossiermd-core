package com.dossiermd.ui.design

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Check
import androidx.compose.material.icons.outlined.ExpandMore
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.personLabel
import com.dossiermd.ui.theme.PillShape
import com.dossiermd.ui.theme.Space

/** A person the switcher can select. [displayName] is the full name; the chip shows the first word. */
data class SwitchablePerson(val id: String, val displayName: String, val deceased: Boolean = false)

/** A household action offered at the foot of the person menu — "Manage people…", "Add a person". */
data class PersonMenuAction(val label: String, val icon: androidx.compose.ui.graphics.vector.ImageVector, val onClick: () -> Unit)

/**
 * The person-switcher chip in a screen header, and the menu it opens.
 *
 * This is the app's **shipped** dropdown, moved out of `AppRoot.kt` and given the redesign's chip
 * treatment: a 28dp avatar, the first name, and `ExpandMore`, on an accent-tinted pill. The menu is
 * unchanged from what already worked — avatar, full name, and a check on the active person. An
 * earlier pass at this invented headings and status subtitles; none of that is in the source and
 * none of it is here. It now ends with the household [actions] the shell passes — "Manage
 * people…", "Add a person" — below a divider, once People left the bar.
 *
 * **It applies on every person-scoped screen and nowhere else.** Home, People and More are about the
 * household or the account rather than about one person, so they carry the rail or nothing at all.
 * A screen that shows one person's data without saying whose is the failure this prevents.
 *
 * Hidden entirely below two people: in a one-person unit there is nothing to switch between, and
 * solo mode is a rendering difference rather than a separate build.
 */
@Composable
fun PersonSwitcherChip(
    people: List<SwitchablePerson>,
    selectedId: String?,
    onSelect: (SwitchablePerson) -> Unit,
    avatar: @Composable (SwitchablePerson, androidx.compose.ui.unit.Dp) -> Unit,
    modifier: Modifier = Modifier,
    actions: List<PersonMenuAction> = emptyList(),
) {
    if (people.size < 2) return
    val active = people.find { it.id == selectedId } ?: people.first()
    var open by remember { mutableStateOf(false) }

    Box(modifier) {
        Row(
            Modifier
                .clip(PillShape)
                .background(MaterialTheme.colorScheme.secondaryContainer)
                .clickable { open = true }
                .defaultMinSize(minHeight = Space.hitTarget)
                .padding(start = 4.dp, end = 9.dp, top = 3.dp, bottom = 3.dp)
                .semantics {
                    contentDescription = "Showing ${active.displayName}. Switch person"
                },
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            avatar(active, 28.dp)
            Text(
                active.displayName.substringBefore(" "),
                style = MaterialTheme.typography.bodySmall,
                fontWeight = FontWeight.SemiBold,
                // Text on a tinted fill: the accent tint's own foreground role, never a tone.
                color = MaterialTheme.colorScheme.onSecondaryContainer,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Icon(
                Icons.Outlined.ExpandMore,
                contentDescription = null,
                tint = MaterialTheme.colorScheme.onSecondaryContainer,
                modifier = Modifier.size(16.dp),
            )
        }

        PersonMenu(
            people = people,
            activeId = active.id,
            expanded = open,
            onDismiss = { open = false },
            onSelect = {
                onSelect(it)
                open = false
            },
            avatar = avatar,
            actions = actions,
        )
    }
}

/** The list both chips open: full names, a tick on the active one, wide enough at 1.6× text. */
@Composable
private fun PersonMenu(
    people: List<SwitchablePerson>,
    activeId: String,
    expanded: Boolean,
    onDismiss: () -> Unit,
    onSelect: (SwitchablePerson) -> Unit,
    avatar: (@Composable (SwitchablePerson, androidx.compose.ui.unit.Dp) -> Unit)?,
    actions: List<PersonMenuAction>,
) {
    // Expanded text needs the available window width, rather than Material's
    // compact menu width, to keep full person names legible.
    val menuModifier = if (LocalDensity.current.fontScale >= 1.6f) {
        Modifier.width((LocalConfiguration.current.screenWidthDp - 32).coerceAtLeast(0).dp)
    } else Modifier
    DropdownMenu(expanded = expanded, onDismissRequest = onDismiss, modifier = menuModifier) {
        people.sortedBy { it.deceased }.forEach { person ->
            DropdownMenuItem(
                text = { Text(personLabel(person.displayName, person.deceased)) },
                onClick = { onSelect(person) },
                leadingIcon = avatar?.let { { it(person, 24.dp) } },
                trailingIcon = {
                    if (person.id == activeId) {
                        Icon(Icons.Outlined.Check, contentDescription = "Selected")
                    }
                },
            )
        }
        if (actions.isNotEmpty()) {
            androidx.compose.material3.HorizontalDivider(Modifier.padding(vertical = 4.dp))
            actions.forEach { action ->
                DropdownMenuItem(
                    text = { Text(action.label) },
                    onClick = {
                        onDismiss()
                        action.onClick()
                    },
                    leadingIcon = { Icon(action.icon, contentDescription = null) },
                )
            }
        }
    }
}
