package com.dossiermd.ui.design

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.SwitchDefaults
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier

/**
 * The app's switch. Material draws an off switch's knob and outline in `outline`, which here is the
 * hairline between cards and all but disappears; they take the muted text colour instead.
 * `ButtonRuleTest` keeps screens on this one. TWIN: web shared/src/ui/switch.tsx.
 */
@Composable
fun Switch(
    checked: Boolean,
    onCheckedChange: ((Boolean) -> Unit)?,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
) {
    val changed = LocalFormChanged.current
    androidx.compose.material3.Switch(
        checked, onCheckedChange?.let { change -> { on -> changed(); change(on) } }, modifier, enabled = enabled,
        colors = SwitchDefaults.colors(
            uncheckedThumbColor = MaterialTheme.colorScheme.onSurfaceVariant,
            uncheckedBorderColor = MaterialTheme.colorScheme.onSurfaceVariant,
        ),
    )
}
