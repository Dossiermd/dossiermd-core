package com.dossiermd.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.FormDialog
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowDropDown
import androidx.compose.material.icons.filled.Check
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.Alignment
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.unit.dp

/**
 * A strict searchable dropdown (no free text) — the Android twin of the web SearchableSelect.
 * The visible field is read-only (like [DateField]); a transparent overlay opens a search
 * dialog with a filtered list; picking commits an option's stable value. Used for the
 * Settings country + timezone pickers (the backend validates the value too).
 */
@Composable
fun SearchablePickerField(
    label: String,
    value: String,
    options: List<Pair<String, String>>, // value to display label
    onPick: (String) -> Unit,
    enabled: Boolean = true,
    placeholder: String = "Tap to choose",
    supportingText: String? = null,
    keywords: Map<String, List<String>> = emptyMap(),
) {
    var show by remember { mutableStateOf(false) }
    val display = options.firstOrNull { it.first == value }?.second ?: value
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Box {
            DossierTextField(
                value = display,
                label = label,
                onChange = {},
                enabled = enabled,
                readOnly = true,
                placeholder = placeholder,
                trailing = {
                    Icon(
                        Icons.Default.ArrowDropDown,
                        contentDescription = null,
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(end = 12.dp),
                    )
                },
            )
            Box(Modifier.matchParentSize().semantics { contentDescription = "$label picker" }.clickable(enabled = enabled, role = Role.Button) { show = true })
        }
        supportingText?.let { MutedText(it) }
    }
    if (show) {
        SearchPickerDialog(
            title = label,
            options = options,
            value = value,
            keywords = keywords,
            onPick = { onPick(it); show = false },
            onDismiss = { show = false },
        )
    }
}

@Composable
private fun SearchPickerDialog(
    title: String,
    options: List<Pair<String, String>>,
    value: String,
    keywords: Map<String, List<String>>,
    onPick: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    var query by remember { mutableStateOf("") }
    val index = remember(options, keywords) { buildSearchIndex(options, keywords) }
    val filtered = remember(query, index) { rankIndex(index, query) }
    val listState = rememberLazyListState(
        initialFirstVisibleItemIndex = options.indexOfFirst { it.first == value }.coerceAtLeast(0),
    )
    LaunchedEffect(query) {
        // TWIN: iOS SearchablePicker.swift — folded-empty returns to the committed row;
        // searching scrolls to the first ranked result (or row 0 when nothing matches).
        listState.scrollToItem(pickerScrollIndex(options, query, value))
    }
    FormDialog(
        onDismissRequest = onDismiss,
        confirmButton = {},
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
        title = { Text(title) },
        text = {
            Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(
                    value = query,
                    onValueChange = { query = it },
                    label = { Text("Search") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                LazyColumn(Modifier.fillMaxWidth().heightIn(max = 320.dp), state = listState) {
                    if (filtered.isEmpty()) {
                        pickerAnnouncement(query, filtered.size)?.let { announcement ->
                            item { Text(announcement, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite }, style = MaterialTheme.typography.bodyMedium) }
                        }
                    }
                    items(filtered, key = { it.first }) { (optionValue, label) ->
                        Row(
                            Modifier
                                .fillMaxWidth()
                                .semantics { selected = optionValue == value }
                                .clickable { onPick(optionValue) }
                                .padding(vertical = 12.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(label, Modifier.weight(1f), style = MaterialTheme.typography.bodyLarge)
                            if (optionValue == value) Icon(Icons.Default.Check, contentDescription = null)
                        }
                    }
                }
            }
        },
    )
}
