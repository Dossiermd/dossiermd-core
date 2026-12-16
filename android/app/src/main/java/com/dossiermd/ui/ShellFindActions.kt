package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Forum
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp

/**
 * The two "find something" affordances a root screen carries in its header: search, and the
 * assistant.
 *
 * They live here, in one component used by Home and People, rather than twice — the app's rule is
 * one concept, one component, and a search icon drawn per screen is how two headers end up with
 * two different search icons. [onAssistant] is null where the assistant has no business being
 * (People is about the household, and the flag may be off), and the row then draws search alone.
 *
 * This exists because both destinations were registered and neither was reachable: `search` had no
 * `navigate` caller anywhere in `ui/`, and the bare `assistant` route was only opened by a person
 * page's pre-filled deep link. The drawings give
 * Home's header a single "Settings" link and no icons, so these two are a deliberate addition to
 * the drawn header — the alternative is shipping two screens nobody can open.
 *
 * Icon-only, so both carry an accessible name (the a11y convention in the root
 * CLAUDE.md): a header link's own text is its name, and an icon has none.
 */
@Composable
fun ShellFindActions(
    onSearch: () -> Unit,
    onAssistant: (() -> Unit)? = null,
) {
    Row(
        horizontalArrangement = Arrangement.spacedBy(0.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (onAssistant != null) {
            IconButton(onClick = onAssistant) {
                Icon(
                    Icons.Outlined.Forum,
                    contentDescription = "Ask the assistant",
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.size(20.dp),
                )
            }
        }
        IconButton(onClick = onSearch) {
            Icon(
                Icons.Outlined.Search,
                contentDescription = "Search",
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.size(20.dp),
            )
        }
    }
}
