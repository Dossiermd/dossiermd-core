package com.dossiermd.ui

import androidx.compose.foundation.border
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.heightIn
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.error
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Add
import androidx.compose.material.icons.outlined.Check
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DoseScheduleDto
import com.dossiermd.data.DoseSlotDto
import com.dossiermd.data.SupplementOut
import com.dossiermd.ui.design.DropdownMenu
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.OutlinedTextField

/**
 * The one "when do I take this" editor, used by the add AND edit dialogs for medications AND
 * supplements. One concept, one component — a second copy per dialog would drift.
 *
 * Controlled and pure: no API calls. Every change goes through the editor operations in
 * ui/DoseSchedule.kt (the web twin's rules, 1:1), so the three editors can't disagree about
 * what a tap does. Transient invalid states (a cleared number, a duplicate time) are passed
 * through [onChange]; the dialogs block Save while `scheduleProblem` is non-null.
 *
 * Twin editors: web `components/DoseScheduleEditor.tsx`, iOS `UI/DoseScheduleEditor.swift`.
 *
 * [enabled] false while the form around it is saving: every control disables rather than
 * unmounts (the regimen forms' rule — the page cannot change under a write on the wire).
 */
@Composable
fun DoseScheduleEditor(
    value: DoseScheduleDto,
    enabled: Boolean = true,
    /** The schedule as it opened (edit only): a conflict it already held is a legacy one,
     *  reviewed with "Use 21:00" / "Keep 08:00 without a label"; one just typed is asked about
     *  with "Use time only" / "Keep label time". */
    originalSchedule: DoseScheduleDto? = null,
    /** The server's typed timing refusal: its slot is focused and offered both choices. */
    refusal: ScheduleTimingRefusal? = null,
    /** Called once the person has chosen for the refused slot. */
    onRefusalResolved: () -> Unit = {},
    onChange: (DoseScheduleDto) -> Unit,
) {
    val conflicts = timingConflicts(value)
    val rawProblem = scheduleProblem(value)
    // A timing conflict is shown on its own row, with its choices; the summary stays readable.
    val problem = rawProblem.takeUnless { p ->
        p != null && conflicts.isNotEmpty() && p == timingWarning(conflicts[0].label, conflicts[0].time)
    }
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Text("How often", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
        ChipRow(PATTERN_OPTIONS.map { it.value to it.label }, value.pattern, enabled = enabled) { picked ->
            // setPattern re-seeds the pattern's inputs, so re-tapping the current one would
            // silently reset the days just picked.
            if (picked != value.pattern) onChange(setPattern(value, picked, today()))
        }
        PatternFields(value, enabled, onChange)

        if (value.pattern != "as_needed") {
            TimesSection(value, enabled, originalSchedule, refusal, onRefusalResolved, onChange)
            val own = resolvedTimeZone()
            // The whole row is the switch, so TalkBack reads the label, the zone and the state
            // as one control.
            Row(
                Modifier
                    .fillMaxWidth()
                    .border(1.dp, MaterialTheme.colorScheme.outlineVariant, RoundedCornerShape(8.dp))
                    .toggleable(value = value.remind, enabled = enabled, role = Role.Switch) { onChange(setRemind(value, it)) }
                    .padding(12.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Column(Modifier.weight(1f)) {
                    Text("Remind me at these times", style = MaterialTheme.typography.bodyMedium)
                    // The zone the times are in: an edited schedule keeps its own.
                    Text(
                        scheduleZoneLine(value, own),
                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                Switch(checked = value.remind, onCheckedChange = null, enabled = enabled)
            }
            if (scheduleZone(value, own) != own) {
                OutlinedButton(enabled = enabled, modifier = Modifier.heightIn(min = 44.dp),
                    onClick = { onChange(setZone(value, own)) }) {
                    Text(adoptZoneLabel(own))
                }
                Text(adoptZoneHint(own), style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }

        // One live region: the summary, or — while the schedule has a problem, when
        // describeSchedule would read nonsense ("Every 0 days") — only the problem.
        Box(Modifier.fillMaxWidth().semantics { liveRegion = LiveRegionMode.Polite }) {
            if (problem == null) {
                Surface(
                    color = MaterialTheme.colorScheme.surfaceVariant,
                    shape = RoundedCornerShape(8.dp),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(
                        describeSchedule(value, ::fmtHhmm),
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                    )
                }
            } else {
                Text(problem, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.error)
            }
        }
    }
}

// Visible initial + the full name TalkBack reads, Monday-first (the schedule's 0 = Mon … 6 =
// Sun). The web and iOS editors show the same letters and read the same names.
private val WEEKDAY_CHIPS = listOf(
    "M" to "Monday", "T" to "Tuesday", "W" to "Wednesday", "T" to "Thursday",
    "F" to "Friday", "S" to "Saturday", "S" to "Sunday",
)

private val LABEL_GROUPS = listOf("routine" to "Routine", "meals" to "Meals")

/** The inputs the chosen pattern needs (days, every-N, day of month, cycle length, start). */
@Composable
private fun PatternFields(value: DoseScheduleDto, enabled: Boolean, onChange: (DoseScheduleDto) -> Unit) {
    when (value.pattern) {
        "weekdays" -> {
            WeekdayChips(value.weekdays, enabled) { onChange(toggleWeekday(value, it)) }
            CountField("Repeat every", value.every, "week(s)", enabled) { onChange(value.copy(every = it)) }
        }
        "interval" -> {
            CountField("Every", value.every, "days", enabled) { onChange(value.copy(every = it)) }
            DateField("Starting", value.anchor_date.orEmpty(), enabled = enabled) { onChange(value.copy(anchor_date = it.ifBlank { null })) }
        }
        "monthly" -> {
            CountField("On day", value.month_day, null, enabled) { onChange(value.copy(month_day = it)) }
            CountField("Every", value.every, "month(s)", enabled) { onChange(value.copy(every = it)) }
            if (value.every > 1) {
                DateField("Starting", value.anchor_date.orEmpty(), enabled = enabled) { onChange(value.copy(anchor_date = it.ifBlank { null })) }
            }
        }
        "cycle" -> {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Box(Modifier.weight(1f)) {
                    CountField("Days on", value.cycle_on, null, enabled) { onChange(value.copy(cycle_on = it)) }
                }
                Box(Modifier.weight(1f)) {
                    CountField("Days off", value.cycle_off, null, enabled) { onChange(value.copy(cycle_off = it)) }
                }
            }
            DateField("Cycle starts", value.anchor_date.orEmpty(), enabled = enabled) { onChange(value.copy(anchor_date = it.ifBlank { null })) }
        }
        "as_needed" -> MutedText("No schedule — log a dose whenever you take one.")
    }
}

/**
 * The seven day chips — MultiChipRow's look, but "M", "T", … on screen with the full day name
 * as each chip's accessible name (MultiChipRow has no slot for a name that differs from its
 * label, and two chips read "T"). The chip still reports its checked state.
 */
@Composable
private fun WeekdayChips(selected: List<Int>, enabled: Boolean, onToggle: (Int) -> Unit) {
    Row(
        Modifier
            .fillMaxWidth()
            .horizontalScroll(rememberScrollState())
            .semantics { contentDescription = "Days of the week" },
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        WEEKDAY_CHIPS.forEachIndexed { day, (letter, name) ->
            val sel = day in selected
            FilterChip(
                selected = sel,
                onClick = { onToggle(day) },
                enabled = enabled,
                label = { Text(letter, modifier = Modifier.clearAndSetSemantics { contentDescription = name }) },
                leadingIcon =
                    if (sel) {
                        { Icon(Icons.Outlined.Check, contentDescription = null, modifier = Modifier.size(16.dp)) }
                    } else {
                        null
                    },
            )
        }
    }
}

/**
 * A whole-number field. It keeps its own text so an emptied field stays empty while someone
 * types: the value it reports is then 0, which scheduleProblem flags as out of range (the web
 * editor's NaN), instead of snapping a number back in.
 */
@Composable
private fun CountField(label: String, value: Int?, unit: String?, enabled: Boolean, onChange: (Int) -> Unit) {
    var text by remember { mutableStateOf(value?.takeIf { it > 0 }?.toString().orEmpty()) }
    OutlinedTextField(
        value = text,
        onValueChange = { raw ->
            text = raw.filter { it.isDigit() }.take(3)
            onChange(text.toIntOrNull() ?: 0)
        },
        enabled = enabled,
        label = { Text(label) },
        suffix = unit?.let { { Text(it) } },
        singleLine = true,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
        modifier = Modifier.fillMaxWidth(),
    )
}

/** What one slot row says about its timing (TWIN: web `RowTiming`, iOS `RowTiming`). */
private sealed interface RowTiming {
    val label: String
    val time: String
    val message: String
    /** A conflict the schedule already had, or the server's refusal: "Use 21:00" / "Keep 08:00 without a label". */
    data class Review(override val label: String, override val time: String, val defaultTime: String,
        override val message: String, val refused: Boolean) : RowTiming
    /** A conflict the person just typed: "Use time only" / "Keep label time". */
    data class Pending(override val label: String, override val time: String, override val message: String) : RowTiming
}

/** A slot's remove button names the exact dose: "Remove the 08:00 dose", or its number when it
 *  has no time ("Remove dose 2"). TWIN: web `slotRemovalName`, iOS `slotRemovalName`. */
internal fun slotRemovalName(slot: DoseSlotDto, index: Int): String =
    slot.time?.let { "Remove the $it dose" } ?: "Remove dose ${index + 1}"

/** Quick picks, the every-N-hours helper, then one row per dose time. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun TimesSection(
    value: DoseScheduleDto,
    enabled: Boolean,
    originalSchedule: DoseScheduleDto?,
    refusal: ScheduleTimingRefusal?,
    onRefusalResolved: () -> Unit,
    onChange: (DoseScheduleDto) -> Unit,
) {
    var announcement by remember { mutableStateOf("") }
    val target = refusal?.let { refusalSlotIndex(value.slots, it.slot_index, it.time) }
    val requesters = remember(value.slots.size) { List(value.slots.size) { FocusRequester() } }
    // The refused slot is focused once, when a refusal arrives — never re-stolen while editing.
    LaunchedEffect(refusal) {
        if (refusal != null && target != null) runCatching { requesters[target].requestFocus() }
    }
    val legacy = originalSchedule?.let(::timingConflicts).orEmpty()
    fun rowTiming(i: Int): RowTiming? {
        if (refusal != null && target == i) {
            return RowTiming.Review(refusal.label, refusal.time, refusal.default_time, refusal.message, refused = true)
        }
        val c = timingConflicts(value).firstOrNull { it.slot_index == i } ?: return null
        val message = timingWarning(c.label, c.time)
        return if (legacy.any { it.label == c.label && it.time == c.time }) {
            RowTiming.Review(c.label, c.time, c.default_time, message, refused = false)
        } else {
            RowTiming.Pending(c.label, c.time, message)
        }
    }
    var spacingOpen by remember { mutableStateOf(false) }
    var hours by remember { mutableStateOf("4") }
    var from by remember { mutableStateOf("08:00") }
    var to by remember { mutableStateOf("20:00") }
    val step = hours.toIntOrNull()?.takeIf { it >= 1 }
    val spaced = if (step != null && from.isNotBlank() && to.isNotBlank()) evenlySpacedTimes(from, step, to) else emptyList()

    Text("Times", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
    ChipRow(
        SCHEDULE_PRESETS.map { it.key to it.label },
        SCHEDULE_PRESETS.firstOrNull { it.slots == value.slots }?.key.orEmpty(),
        enabled = enabled,
    ) { onChange(applyPreset(value, it)) }

    // A disclosure: TalkBack hears whether the spacing panel is open (web: aria-expanded).
    TextButton(
        onClick = { spacingOpen = !spacingOpen },
        enabled = enabled,
        modifier = Modifier.semantics { stateDescription = if (spacingOpen) "Expanded" else "Collapsed" },
    ) { Text("Every few hours…") }
    if (spacingOpen) {
        Column(
            Modifier
                .fillMaxWidth()
                .border(1.dp, MaterialTheme.colorScheme.outlineVariant, RoundedCornerShape(8.dp))
                .padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            OutlinedTextField(
                value = hours,
                onValueChange = { raw -> hours = raw.filter { it.isDigit() }.take(2) },
                enabled = enabled,
                label = { Text("Hours between doses") },
                singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                modifier = Modifier.fillMaxWidth(),
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Box(Modifier.weight(1f)) { TimeField("From", from, enabled = enabled) { from = it } }
                Box(Modifier.weight(1f)) { TimeField("To", to, enabled = enabled) { to = it } }
            }
            OutlinedButton(
                enabled = enabled && spaced.isNotEmpty(),
                // Replaces every row: the helper describes the whole day, not extra doses.
                onClick = { onChange(value.copy(slots = spaced.map { DoseSlotDto(it, null) })) },
            ) { Text("Apply") }
        }
    }

    value.slots.forEachIndexed { i, slot ->
        val timing = rowTiming(i)
        FlowRow(
            Modifier.fillMaxWidth(),
            itemVerticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Box(Modifier.widthIn(min = 128.dp).weight(1f)) {
                // The focus request lands on the time field itself (the refused slot's "Time N").
                TimeField(
                    "Time ${i + 1}", slot.time.orEmpty(), enabled = enabled,
                    modifier = Modifier
                        .testTag("dose-slot-time-$i")
                        .then(requesters.getOrNull(i)?.let { Modifier.focusRequester(it) } ?: Modifier)
                        .semantics { if (timing != null) error(timing.message) },
                ) {
                    announcement = ""
                    onChange(setSlotTime(value, i, it))
                }
            }
            Box(Modifier.widthIn(min = 160.dp).weight(1.2f)) {
                SlotLabelPicker(i, slot.label, enabled) {
                    announcement = it?.let(::labelTimeAnnouncement).orEmpty()
                    onChange(setSlotLabel(value, i, it))
                }
            }
            IconButton(onClick = { onChange(removeSlot(value, i)) }, enabled = enabled && value.slots.size > 1) {
                Icon(Icons.Outlined.Close, contentDescription = slotRemovalName(slot, i))
            }
        }
        if (timing != null) TimingChoices(timing, enabled) { next, refused ->
            onChange(next(value, i))
            if (refused) onRefusalResolved()
        }
    }
    // The label-time announcement, a polite live region like the web's role="status".
    if (announcement.isNotEmpty()) {
        Text(
            announcement,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
        )
    }
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        OutlinedButton(onClick = { onChange(addSlot(value)) }, enabled = enabled && value.slots.size < MAX_SLOTS) {
            Icon(Icons.Outlined.Add, contentDescription = null, modifier = Modifier.size(18.dp))
            Text("Add a time", modifier = Modifier.padding(start = 4.dp))
        }
        Text(
            "Up to $MAX_SLOTS times a day",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

/** The review sentence for one slot and its two explicit choices — never a silent repair. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun TimingChoices(
    timing: RowTiming,
    enabled: Boolean,
    choose: (next: (DoseScheduleDto, Int) -> DoseScheduleDto, refused: Boolean) -> Unit,
) {
    Column(
        Modifier
            .fillMaxWidth()
            .border(1.dp, MaterialTheme.colorScheme.outline, RoundedCornerShape(8.dp))
            .padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(timing.message, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            when (timing) {
                is RowTiming.Pending -> {
                    OutlinedButton(enabled = enabled, modifier = Modifier.heightIn(min = 44.dp),
                        onClick = { choose({ s, i -> timingUseTimeOnly(s, i, timing.time) }, false) }) {
                        Text(TIMING_USE_TIME_ONLY)
                    }
                    OutlinedButton(enabled = enabled, modifier = Modifier.heightIn(min = 44.dp),
                        onClick = { choose({ s, i -> timingUseLabelTime(s, i, timing.label) }, false) }) {
                        Text(TIMING_KEEP_LABEL_TIME)
                    }
                }
                is RowTiming.Review -> {
                    OutlinedButton(enabled = enabled, modifier = Modifier.heightIn(min = 44.dp),
                        onClick = { choose({ s, i -> timingUseLabelTime(s, i, timing.label) }, timing.refused) }) {
                        Text(timingUseDefaultChoice(timing.defaultTime))
                    }
                    OutlinedButton(enabled = enabled, modifier = Modifier.heightIn(min = 44.dp),
                        onClick = { choose({ s, i -> timingUseTimeOnly(s, i, timing.time) }, timing.refused) }) {
                        Text(timingKeepTimeChoice(timing.time))
                    }
                }
            }
        }
    }
}

/** The "When" label for one dose: "No label", then the routine and meal labels, grouped. */
@Composable
private fun SlotLabelPicker(index: Int, label: String?, enabled: Boolean, onPick: (String?) -> Unit) {
    var open by remember { mutableStateOf(false) }
    val shown = label?.let(::slotLabelText) ?: "No label"
    Box {
        OutlinedButton(
            onClick = { open = true },
            enabled = enabled,
            modifier = Modifier
                .fillMaxWidth()
                .semantics { contentDescription = "When ${index + 1}: $shown" },
        ) {
            Text(shown)
        }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            DropdownMenuItem(text = { Text("No label") }, onClick = { open = false; onPick(null) })
            LABEL_GROUPS.forEach { (group, heading) ->
                Text(
                    heading,
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp),
                )
                SLOT_LABELS.filter { it.group == group }.forEach { option ->
                    DropdownMenuItem(
                        text = { Text(option.label) },
                        onClick = { open = false; onPick(option.value) },
                    )
                }
            }
        }
    }
}

// --- display helpers shared by the regimen screens -------------------------------------------

/** The viewer's own zone: the account's timezone, else the device's (the web
 *  `resolvedTimeZone`). A new or zoneless schedule is saved in it ([scheduleZone]). */
fun resolvedTimeZone(): String = displayZone().id

/** A schedule clock time ("21:00") in the account's 12/24-hour format. */
fun fmtHhmm(hhmm: String): String =
    fmtTime(hhmm)

/** The item's schedule in one line ("Mon, Wed, Fri · 8:00 AM") — every regimen summary on
 *  Android reads it through here. */
fun scheduleSummary(s: SupplementOut): String = describeSchedule(scheduleOf(s, today()), ::fmtHhmm)
