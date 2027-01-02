package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.text.font.FontWeight
import com.dossiermd.ui.design.ModalBottomSheet
import com.dossiermd.ui.design.SheetHeader
import com.dossiermd.ui.theme.ControlShape
import com.dossiermd.ui.theme.SheetShape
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
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowDropDown
import androidx.compose.material.icons.filled.Check
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.Alignment
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.OutlinedTextField

/**
 * A strict searchable dropdown (no free text) — the Android twin of the web SearchableSelect.
 * The visible field is read-only (like [DateField]); a transparent overlay opens a search
 * sheet with a filtered list; picking commits an option's stable value. Used for the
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
    sheetTitle: String = label,
    hints: Map<String, String> = emptyMap(),
    leading: (@Composable (label: String) -> Unit)? = null,
) = SearchablePickerField(label, value, listOf(PickerSection(null, options)), onPick, enabled, placeholder, supportingText, keywords, sheetTitle, hints, leading)

@Composable
@JvmName("SectionedPickerField")
internal fun SearchablePickerField(
    label: String,
    value: String,
    sections: List<PickerSection>,
    onPick: (String) -> Unit,
    enabled: Boolean = true,
    placeholder: String = "Tap to choose",
    supportingText: String? = null,
    keywords: Map<String, List<String>> = emptyMap(),
    /** The list's own heading, where the field's label says too little on its own. */
    sheetTitle: String = label,
    /** A quiet note at the end of an option's row, by value. */
    hints: Map<String, String> = emptyMap(),
    /** Drawn before each option, such as a person's avatar; the words beside it name the option. */
    leading: (@Composable (label: String) -> Unit)? = null,
) {
    val changed = com.dossiermd.ui.design.LocalFormChanged.current
    var show by remember { mutableStateOf(false) }
    val display = sections.firstNotNullOfOrNull { s -> s.options.firstOrNull { it.first == value } }?.second ?: value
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
        SearchPickerSheet(
            title = sheetTitle,
            sections = sections,
            value = value,
            keywords = keywords,
            hints = hints,
            leading = leading,
            onPick = { changed(); onPick(it); show = false },
            onDismiss = { show = false },
        )
    }
}

private sealed interface PickerRow {
    data class Heading(val text: String) : PickerRow
    data class Option(val key: String, val value: String, val label: String, val selected: Boolean) : PickerRow
}

private fun pickerRows(sections: List<PickerSection>, value: String): List<PickerRow> {
    // An option listed twice is marked where it comes first.
    val chosen = sections.indexOfFirst { section -> section.options.any { it.first == value } }
    return sections.flatMapIndexed { i, section ->
        listOfNotNull(section.title?.let { PickerRow.Heading(it) }) +
            section.options.map { (v, label) -> PickerRow.Option("$i:$v", v, label, i == chosen && v == value) }
    }
}

/**
 * The app's searchable list of choices, as a sheet. An empty search shows the sections; typing ranks
 * every option in one list. [onCreate] adds a last row that takes the typed words as a new choice.
 * TWIN: iOS SearchPickerSheet.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun SearchPickerSheet(
    title: String,
    sections: List<PickerSection>,
    value: String,
    keywords: Map<String, List<String>>,
    onPick: (String) -> Unit,
    onDismiss: () -> Unit,
    searchLabel: String = "Search",
    /** A quiet note at the end of an option's row, by value. */
    hints: Map<String, String> = emptyMap(),
    leading: (@Composable (label: String) -> Unit)? = null,
    createLabel: ((String) -> String)? = null,
    onCreate: ((String) -> Unit)? = null,
) {
    var query by remember { mutableStateOf("") }
    val options = remember(sections) { sections.flatMap { it.options }.distinctBy { it.first } }
    val index = remember(options, keywords) { buildSearchIndex(options, keywords) }
    val browse = remember(sections, value) { pickerRows(sections, value) }
    val searching = foldForSearch(query).isNotEmpty()
    val rows = if (searching) remember(query, index, value) { pickerRows(listOf(PickerSection(null, rankIndex(index, query))), value) } else browse
    val listState = rememberLazyListState(initialFirstVisibleItemIndex = pickerScrollIndex(sections, "", value))
    LaunchedEffect(query) { listState.scrollToItem(pickerScrollIndex(sections, query, value)) }
    FocusPresentation { focusModifier ->
        ModalBottomSheet(
            onDismissRequest = onDismiss,
            modifier = focusModifier,
            sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
            shape = SheetShape,
            containerColor = MaterialTheme.colorScheme.surface,
        ) {
            BoxWithConstraints(Modifier.fillMaxWidth().imePadding()) {
                Column(
                    // As tall as the whole list needs, so searching does not resize the sheet.
                    Modifier.fillMaxWidth().height(minOf(maxHeight * 0.92f, 170.dp + 52.dp * browse.size)).padding(horizontal = 16.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    SheetHeader(title, modifier = Modifier.padding(horizontal = 4.dp).routeFocusFallback().semantics { heading() })
                    // Searching the list changes nothing in the form behind it.
                    CompositionLocalProvider(com.dossiermd.ui.design.LocalFormChanged provides {}) {
                        OutlinedTextField(
                            value = query,
                            onValueChange = { query = it },
                            placeholder = { Text(searchLabel) },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth().semantics { contentDescription = searchLabel },
                        )
                    }
                    LazyColumn(Modifier.fillMaxWidth().weight(1f), state = listState) {
                        if (rows.isEmpty()) {
                            pickerAnnouncement(query, 0)?.let { announcement ->
                                item { Text(announcement, modifier = Modifier.padding(horizontal = 12.dp, vertical = 12.dp).semantics { liveRegion = LiveRegionMode.Polite }, style = MaterialTheme.typography.bodyMedium) }
                            }
                        }
                        items(rows, key = { if (it is PickerRow.Option) it.key else "heading:${(it as PickerRow.Heading).text}" }) { row ->
                            when (row) {
                                is PickerRow.Heading -> SectionLabel(row.text, Modifier.padding(start = 12.dp, top = 16.dp, bottom = 4.dp).semantics { heading() })
                                is PickerRow.Option -> PickerOptionRow(row.label, hints[row.value], row.selected, leading) { onPick(row.value) }
                            }
                        }
                        val typed = query.trim()
                        if (searching && onCreate != null && createLabel != null && options.none { foldForSearch(it.second) == foldForSearch(typed) }) {
                            item(key = "create") {
                                TextButton(onClick = { onCreate(typed) }, modifier = Modifier.heightIn(min = 48.dp)) { Text(createLabel(typed)) }
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
internal fun PickerOptionRow(label: String, hint: String?, chosen: Boolean, leading: (@Composable (String) -> Unit)? = null, onClick: () -> Unit) {
    Row(
        Modifier
            .fillMaxWidth()
            .clip(ControlShape)
            .background(if (chosen) MaterialTheme.colorScheme.secondaryContainer else Color.Transparent)
            .semantics { selected = chosen }
            .clickable(onClick = onClick)
            .heightIn(min = 48.dp)
            .padding(horizontal = 12.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        if (leading != null) Box(Modifier.clearAndSetSemantics {}) { leading(label) }
        Text(label, Modifier.weight(1f), style = MaterialTheme.typography.bodyLarge, fontWeight = if (chosen) FontWeight.SemiBold else FontWeight.Normal)
        if (hint != null) Text(hint, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        if (chosen) Icon(Icons.Default.Check, contentDescription = null, tint = MaterialTheme.colorScheme.primary)
    }
}
