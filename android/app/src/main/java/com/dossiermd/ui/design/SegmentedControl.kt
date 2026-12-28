package com.dossiermd.ui.design

import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.theme.PillShape
import com.dossiermd.ui.theme.Space

/** One grouped selection track from the design system; full touch targets surround each label. */
@Composable
fun SegmentedControl(options: List<Pair<String, String>>, selected: String, onSelect: (String) -> Unit, modifier: Modifier = Modifier, enabled: Boolean = true) {
    Box(modifier.horizontalScroll(rememberScrollState())) {
        // Paint a 32dp track inside the normal 48dp interaction row. Larger text grows both.
        Box(Modifier.matchParentSize().padding(vertical = 8.dp).clip(PillShape)
            .background(MaterialTheme.colorScheme.surfaceVariant))
        Row(verticalAlignment = Alignment.CenterVertically) {
            options.forEach { (key, label) ->
                Box(Modifier
                    .selectable(selected = key == selected, enabled = enabled, role = Role.Tab, onClick = { onSelect(key) })
                    .defaultMinSize(minWidth = Space.hitTarget, minHeight = Space.hitTarget)
                    .padding(horizontal = 4.dp, vertical = 8.dp), contentAlignment = Alignment.Center) {
                    Box(Modifier.clip(PillShape)
                        .background(if (key == selected) MaterialTheme.colorScheme.surface else androidx.compose.ui.graphics.Color.Transparent)
                        .heightIn(min = 28.dp).padding(horizontal = 10.dp, vertical = 4.dp), contentAlignment = Alignment.Center) {
                        Text(label, style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.SemiBold,
                            color = if (key == selected) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
            }
        }
    }
}
