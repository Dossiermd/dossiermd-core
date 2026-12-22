package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Info
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.theme.ControlShape

internal enum class ConnectionScopeStage { CONNECT, LINK }

/** The frozen disclosure text for a stage; [otherFamilyName] fills every mention of the other family.
 *  TWIN: web components/ConnectionScopeNotice.tsx ↔ iOS UI/ConnectionScope.swift, pinned by
 *  tests/fixtures/connection_scope_v1.json. It says what the server exposes: never soften or broaden it. */
internal fun connectionScopeText(stage: ConnectionScopeStage, otherFamilyName: String? = null): String {
    if (stage == ConnectionScopeStage.CONNECT) {
        return "Connecting shares no health records. Once the request is accepted, owners and admins in " +
            "each family can see the other family's list of people — names, sex, birth year, whether " +
            "they have died, and who holds the account — so relatives can be matched. Either family can " +
            "disconnect later, but what has already been seen can't be taken back."
    }
    val family = otherFamilyName ?: "their family"
    return "While your families are linked, your family tree shows everyone in $family — names, sex, " +
        "birth year, whether they've died and how they're related — and everyone with access to " +
        "$family sees everyone in yours. From families linked only through them, you see just the " +
        "close blood relatives of people in your family, and families that $family is linked with, " +
        "now or later, see the people in yours who are their close blood relatives. After linking, a " +
        "condition recorded for someone can be shared automatically with a linked family that holds a " +
        "blood relative of theirs. By default this covers only hereditary conditions and only a parent, " +
        "child or sibling; the recording family's sharing settings can turn it off, or extend it to more " +
        "distant relatives and to other records. Records marked private are never shared."
}

/** The one data-scope notice for connecting families, shown before the action it describes. The
 *  accept and link confirmations carry the same text as their dialog body. */
@Composable
internal fun ConnectionScopeNotice(stage: ConnectionScopeStage, otherFamilyName: String? = null) {
    Row(
        Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surfaceVariant, ControlShape).padding(12.dp),
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Icon(Icons.Outlined.Info, contentDescription = null, tint = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.size(16.dp))
        MutedText(connectionScopeText(stage, otherFamilyName))
    }
}
