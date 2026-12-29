package com.dossiermd.ui

import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.data.MemberDto
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneTint

// Who an entry is for, in every person picker and entry form.
// TWIN: web components/MemberChip.tsx `livingFirst`, MemberSelect.tsx and DeceasedNotice.tsx ↔
// iOS UI/PersonOptions.swift.

internal fun personLabel(name: String, deceased: Boolean): String = if (deceased) "$name (deceased)" else name

/** A person picker's options: living people first (otherwise in roster order), the others marked. */
internal fun personOptions(members: List<MemberDto>): List<Pair<String, String>> =
    members.sortedBy { it.is_deceased }.map { it.id to personLabel(it.display_name, it.is_deceased) }

internal const val DECEASED_PAST_ONLY = ". Only continue if you are recording past history."

/** For anything that would remind: the server never reminds about a deceased person. */
internal const val DECEASED_NO_REMINDERS = ", so no reminders will be sent."

/** Says that the entry is for someone marked deceased; nothing for anyone else. */
@Composable
internal fun DeceasedNotice(person: MemberDto?, advice: String = DECEASED_PAST_ONLY) {
    if (person?.is_deceased != true) return
    Surface(color = toneTint(Tone.OCHRE), shape = RoundedCornerShape(8.dp), modifier = Modifier.fillMaxWidth()) {
        Text(
            "${person.display_name} is marked deceased$advice",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurface,
            modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp).semantics { liveRegion = LiveRegionMode.Polite },
        )
    }
}
