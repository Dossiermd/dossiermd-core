package com.dossiermd.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.material3.DatePicker
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.SelectableDates
import androidx.compose.material3.Text
import androidx.compose.material3.TimePicker
import androidx.compose.material3.rememberDatePickerState
import androidx.compose.material3.rememberTimePickerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.design.AlertDialog
import com.dossiermd.ui.design.DatePickerDialog
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.OutlinedTextField
import java.util.Locale

// Twins: web components/ui/input.tsx ↔ iOS UI/Pickers.swift; ISO callbacks, observable account format.
/**
 * Tap-to-pick date/time fields shared by the write dialogs — no more free-text
 * YYYY-MM-DD / HH:MM typing. The visible field is read-only; a transparent overlay
 * makes the whole row open the native Material picker.
 */

private fun dateToMillis(value: String): Long? = runCatching {
    java.time.LocalDate.parse(value).atStartOfDay(java.time.ZoneOffset.UTC).toInstant().toEpochMilli()
}.getOrNull()

private fun millisToDate(millis: Long?): String = millis?.let {
    java.time.Instant.ofEpochMilli(it).atZone(java.time.ZoneOffset.UTC).toLocalDate().toString()
} ?: ""

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DateField(
    label: String,
    value: String,
    maxDate: String? = null,
    enabled: Boolean = true,
    /** False where the same words already stand above the field; it is still announced by them. */
    showLabel: Boolean = true,
    onChange: (String) -> Unit,
) {
    val changed = com.dossiermd.ui.design.LocalFormChanged.current
    var show by remember { mutableStateOf(false) }
    Box {
        OutlinedTextField(
            // Display in the family-wide date format; the stored value stays ISO (YYYY-MM-DD).
            value = fmtDate(value),
            onValueChange = {},
            readOnly = true,
            enabled = enabled,
            label = if (showLabel) ({ Text(label) }) else null,
            placeholder = { Text("Pick a date") },
            modifier = Modifier.fillMaxWidth(),
        )
        Box(Modifier.matchParentSize().semantics { contentDescription = "$label picker"; stateDescription = fmtDate(value).ifEmpty { "No date" } }.clickable(enabled = enabled, role = Role.Button) { show = true })
    }
    if (show) {
        // An optional upper bound (e.g. "no future days" on a daily logger): the picker greys
        // those days out instead of letting through a date the API will reject.
        val selectable = remember(maxDate) {
            val limit = maxDate?.let { dateToMillis(it) }
            object : SelectableDates {
                override fun isSelectableDate(utcTimeMillis: Long): Boolean =
                    limit == null || utcTimeMillis <= limit

                override fun isSelectableYear(year: Int): Boolean =
                    limit == null || year <= java.time.Instant.ofEpochMilli(limit)
                        .atZone(java.time.ZoneOffset.UTC).year
            }
        }
        val state = rememberDatePickerState(
            initialSelectedDateMillis = dateToMillis(value),
            selectableDates = selectable,
        )
        DatePickerDialog(
            onDismissRequest = { show = false },
            confirmButton = {
                TextButton(
                    // A typed date past the limit counts as no selection: OK would clear the field.
                    enabled = maxDate == null || state.selectedDateMillis != null,
                    onClick = { changed(); onChange(millisToDate(state.selectedDateMillis)); show = false },
                ) {
                    Text("OK")
                }
            },
            dismissButton = { TextButton(onClick = { show = false }) { Text("Cancel") } },
        ) { DatePicker(state = state) }
    }
}

/**
 * Opens the shared date picker from arbitrary [content] (no text field) — for inline pickers
 * like the nutrition day stepper's centre label, where the date trigger lives *between* the
 * prev/next chevrons rather than on its own line.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DatePickerButton(value: String, onChange: (String) -> Unit, content: @Composable () -> Unit) {
    var show by remember { mutableStateOf(false) }
    Box(Modifier.clickable { show = true }) { content() }
    if (show) {
        val state = rememberDatePickerState(initialSelectedDateMillis = dateToMillis(value))
        DatePickerDialog(
            onDismissRequest = { show = false },
            confirmButton = {
                TextButton(onClick = { onChange(millisToDate(state.selectedDateMillis)); show = false }) {
                    Text("OK")
                }
            },
            dismissButton = { TextButton(onClick = { show = false }) { Text("Cancel") } },
        ) { DatePicker(state = state) }
    }
}

@Composable
fun TimeField(
    label: String,
    value: String,
    onChange: (String) -> Unit,
) = TimeField(label, value, enabled = true, onChange = onChange)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun TimeField(
    label: String,
    value: String,
    enabled: Boolean,
    /** Applied to the field itself (focus requests, test tags, error semantics). */
    modifier: Modifier = Modifier,
    onChange: (String) -> Unit,
) {
    val changed = com.dossiermd.ui.design.LocalFormChanged.current
    var show by remember { mutableStateOf(false) }
    Box {
        OutlinedTextField(
            // Display in the family-wide time format (12/24h); stored value stays "HH:MM".
            value = fmtTime(value),
            onValueChange = {},
            readOnly = true,
            enabled = enabled,
            label = { Text(label) },
            placeholder = { Text("Pick a time") },
            modifier = Modifier.fillMaxWidth().then(modifier),
        )
        Box(Modifier.matchParentSize().semantics { contentDescription = "$label picker"; stateDescription = fmtTime(value).ifEmpty { "No time" } }.clickable(enabled = enabled, role = Role.Button) { show = true })
    }
    if (show) {
        val parts = value.split(":")
        val is24Hour = DateFormatPrefs.context.hourCycle == "h24"
        val selection = rememberTimePickerState(
            initialHour = parts.getOrNull(0)?.toIntOrNull()?.takeIf { it in 0..23 } ?: 9,
            initialMinute = parts.getOrNull(1)?.toIntOrNull()?.takeIf { it in 0..59 } ?: 0,
            is24Hour = is24Hour,
        )
        // Material3 1.4's is24hour is a plain Boolean. Make the cycle observable while keeping
        // the remembered hour/minute/selection, so an open picker reacts to a profile event.
        val state = remember(selection) {
            object : androidx.compose.material3.TimePickerState by selection {
                override var is24hour by mutableStateOf(is24Hour)
            }
        }
        androidx.compose.runtime.SideEffect { state.is24hour = is24Hour }
        AlertDialog(
            onDismissRequest = { show = false },
            confirmButton = {
                TextButton(onClick = {
                    changed()
                    onChange(String.format(Locale.US, "%02d:%02d", state.hour, state.minute))
                    show = false
                }) { Text("OK") }
            },
            dismissButton = {
                Row2(
                    onClear = { changed(); onChange(""); show = false },
                    onCancel = { show = false },
                )
            },
            text = { TimePicker(state = state) },
        )
    }
}

@Composable
private fun Row2(onClear: () -> Unit, onCancel: () -> Unit) {
    androidx.compose.foundation.layout.Row {
        TextButton(onClick = onClear) { Text("Clear") }
        TextButton(onClick = onCancel) { Text("Cancel") }
    }
}

/**
 * Precision-aware date of birth: a chip toggle between **Exact date** (the calendar picker,
 * for children/growth) and **Year only** (a tap-a-year grid, for older relatives — no
 * calendar-spelunking). Owns both fields, deriving/clearing the other as the mode changes so
 * birth_date and birth_year never drift. Twin: web `BirthDateField` in components/BirthDateField.tsx.
 *
 * [allowUnknown] adds the web's **Unknown** choice: an explicit "nobody knows
 * when they were born" that clears both values (restored on leaving it), so nobody invents a year
 * for a relative. Only for people without a login.
 */
@Composable
fun BirthDateField(
    birthDate: String,
    birthYear: String,
    onChange: (birthDate: String, birthYear: String) -> Unit,
    required: Boolean = false,
    enabled: Boolean = true,
    allowUnknown: Boolean = false,
    unknown: Boolean = false,
    onUnknownChange: (Boolean) -> Unit = {},
) {
    var precision by remember {
        mutableStateOf(if (allowUnknown && unknown) "unknown" else if (birthDate.isNotBlank()) "date" else if (birthYear.isNotBlank()) "year" else "date")
    }
    var beforeUnknown by remember { mutableStateOf("" to "") }
    // The exact date left behind by Year only or Unknown: coming back restores it while its year still stands.
    var lastExactDate by remember { mutableStateOf("") }
    fun restored(year: String) = lastExactDate.takeIf { it.isNotBlank() && it.take(4) == year }.orEmpty()
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        PillLabel("Date of birth" + if (required) "" else " (optional)")
        val choices = listOf("date" to "Exact date", "year" to "Year only") + if (allowUnknown) listOf("unknown" to "Unknown") else emptyList()
        ChipRow(choices, precision, enabled = enabled) { p ->
            val wasUnknown = precision == "unknown"
            if (precision == "date" && p != "date") lastExactDate = birthDate
            precision = p
            when {
                p == "unknown" -> { beforeUnknown = birthDate to birthYear; onChange("", ""); onUnknownChange(true) }
                wasUnknown -> {
                    onUnknownChange(false)
                    val (d, y) = beforeUnknown
                    if (p == "year") onChange("", y.ifBlank { d.take(4) }) else onChange(d.ifBlank { restored(y) }, if (d.isNotBlank()) d.take(4) else y)
                }
                p == "year" -> onChange("", birthYear.ifBlank { birthDate.take(4) })
                birthDate.isBlank() -> restored(birthYear).takeIf { it.isNotBlank() }?.let { onChange(it, birthYear) }
            }
        }
        when (precision) {
            "date" -> DateField("Date of birth", birthDate, enabled = enabled, showLabel = false) { d -> onChange(d, d.take(4)) }
            "year" -> YearField(birthYear, enabled = enabled) { y -> onChange("", y) }
            else -> MutedText(BIRTH_UNKNOWN_NOTE)
        }
    }
}

/** Twin: web BirthDateField's Unknown note (byte-identical) ↔ iOS `birthUnknownNote`. */
const val BIRTH_UNKNOWN_NOTE = "Fine for a relative whose birth date isn't known. Age-based features (growth charts, vaccine timing, screening) stay off until you add it."

/** Read-only field that opens a tap-a-year grid (fast to reach 1948, unlike a calendar). */
@Composable
fun YearField(value: String, enabled: Boolean = true, onChange: (String) -> Unit) {
    val changed = com.dossiermd.ui.design.LocalFormChanged.current
    var show by remember { mutableStateOf(false) }
    Box {
        OutlinedTextField(
            value = value,
            onValueChange = {},
            readOnly = true,
            enabled = enabled,
            label = { Text("Year of birth") },
            placeholder = { Text("Pick a year") },
            modifier = Modifier.fillMaxWidth(),
        )
        Box(Modifier.matchParentSize().semantics { contentDescription = "Year of birth picker" }.clickable(enabled = enabled, role = Role.Button) { show = true })
    }
    if (show && enabled) {
        YearPickerDialog(
            selected = value.toIntOrNull(),
            onPick = { changed(); onChange(it.toString()); show = false },
            onDismiss = { show = false },
        )
    }
}

@Composable
private fun YearPickerDialog(selected: Int?, onPick: (Int) -> Unit, onDismiss: () -> Unit) {
    val currentYear = todayDate().year
    val years = remember(currentYear) { (currentYear downTo 1900).toList() }
    AlertDialog(
        onDismissRequest = onDismiss,
        confirmButton = {},
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
        title = { Text("Year of birth") },
        text = {
            LazyVerticalGrid(
                columns = GridCells.Fixed(4),
                modifier = Modifier.fillMaxWidth().heightIn(max = 320.dp),
            ) {
                items(years) { y ->
                    TextButton(onClick = { onPick(y) }) {
                        Text(
                            y.toString(),
                            color = if (y == selected) MaterialTheme.colorScheme.primary
                            else MaterialTheme.colorScheme.onSurface,
                            fontWeight = if (y == selected) FontWeight.Bold else FontWeight.Normal,
                        )
                    }
                }
            }
        },
    )
}
