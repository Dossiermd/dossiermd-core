package com.dossiermd.ui

import androidx.compose.ui.focus.focusRequester
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.outlined.Check
import androidx.compose.material3.Icon
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.EditorDialog
import com.dossiermd.ui.design.EditorPresentation
import com.dossiermd.ui.design.SegmentedControl
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.listSaver
import androidx.compose.ui.Modifier
import androidx.compose.ui.Alignment
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.data.ConditionConceptOut
import com.dossiermd.data.EventCreate
import com.dossiermd.data.EventOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.RecordCreate
import com.dossiermd.data.RecordOut
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.theme.Tone
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay

// `today()` moved to ui/DateFormat.kt, beside displayZone(), and now answers in the ACCOUNT's
// zone rather than the device's — see its KDoc for why that is a correctness fix.

@Composable
fun ChipRow(
    options: List<Pair<String, String>>,
    selected: String,
    onSelect: (String) -> Unit,
) = ChipRow(options, selected, enabled = true, onSelect = onSelect)

/**
 * Single-select chip row — the one component every "pick one of these" control in the app is.
 *
 * It **wraps** onto as many lines as it needs. A horizontally scrolling row gives no hint that
 * anything is past its right edge, so an option there is simply invisible: four labels the length
 * of the clinical-coding options leave the last one off-screen at ordinary text sizes and all but
 * the first at 2x, and short rows overflow too once the text scale rises.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun ChipRow(
    options: List<Pair<String, String>>,
    selected: String,
    enabled: Boolean = true,
    /** Chips wrap onto as many lines as they need. The old default was a `horizontalScroll` Row
     *  with NO overflow affordance — no fade, no chevron, no scrollbar — so an option past the
     *  right edge was simply invisible, at 102 of 108 call sites. Worse, the selected chip
     *  carries a leading Check (below) that widens it ~24dp, so when IT was the chip straddling
     *  the edge the user could not read their own selection. `FlowRow` was already imported and already used here; three call
     *  sites had found it by hand, and three more had reached for it only above a 1.6x font
     *  scale — which is to say they kept the defect at every ordinary text size. Pass
     *  `wrap = false` only for a row that is deliberately a scrolling strip, and say why at the
     *  call site. */
    wrap: Boolean = true,
    onSelect: (String) -> Unit,
) {
    // Renders on ChoicePill (K15 design-system sweep) rather than a bare M3 FilterChip: this and
    // Journal's "pick one/tap to add" pills are the same drawn concept (frames 41/46/49/52), so
    // they now share one rendering primitive. ChoicePill already carries the non-colour selected
    // signal (semibold text + `selected` semantics + a high-contrast border) the leading check
    // mark used to be the only one of, so the check is dropped rather than duplicated.
    val chips: @Composable () -> Unit = {
        options.forEach { (value, label) ->
            val sel = selected == value
            com.dossiermd.ui.design.ChoicePill(
                text = label,
                selected = sel,
                onClick = { onSelect(value) },
                enabled = enabled,
            )
        }
    }
    if (wrap) {
        FlowRow(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) { chips() }
    } else {
        Row(
            Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) { chips() }
    }
}

/** Multi-select chip row (toggle in/out of a set) — twin of the web checkbox picker used to
 *  book a class for several people at once. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun MultiChipRow(options: List<Pair<String, String>>, selected: Set<String>, enabled: Boolean = true, wrap: Boolean = true, onToggle: (String) -> Unit) {
    val chips: @Composable () -> Unit = {
        options.forEach { (value, label) ->
            val sel = selected.contains(value)
            FilterChip(
                selected = sel,
                onClick = { onToggle(value) },
                enabled = enabled,
                label = { Text(label) },
                leadingIcon =
                    if (sel) {
                        { Icon(Icons.Outlined.Check, contentDescription = null, modifier = Modifier.size(16.dp)) }
                    } else {
                        null
                    },
            )
        }
    }
    if (wrap) {
        FlowRow(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) { chips() }
    } else {
        Row(
            Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) { chips() }
    }
}

@Composable
fun field(
    value: String,
    label: String,
    enabled: Boolean = true,
    keyboardType: androidx.compose.ui.text.input.KeyboardType = androidx.compose.ui.text.input.KeyboardType.Text,
    onChange: (String) -> Unit,
) {
    // The one shared field style — see `design/TextField.kt`.
    com.dossiermd.ui.design.DossierTextField(
        value = value,
        label = label,
        onChange = onChange,
        enabled = enabled,
        keyboardType = keyboardType,
    )
}

@Composable
fun ToggleRow(
    label: String,
    checked: Boolean,
    enabled: Boolean = true,
    subtitle: String? = null,
    onChange: (Boolean) -> Unit,
) {
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(label, style = MaterialTheme.typography.bodyMedium)
            subtitle?.let { MutedText(it) }
        }
        Switch(
            checked = checked,
            onCheckedChange = onChange,
            enabled = enabled,
            modifier = Modifier.semantics { contentDescription = label },
        )
    }
}

/** Prominent destructive action (shown at the top when editing) with two-tap confirm. */
@Composable
fun DeleteRow(noun: String, onDelete: () -> Unit) {
    DeleteRow(noun = noun, enabled = true, onDelete = onDelete)
}

@Composable
fun DeleteRow(noun: String, enabled: Boolean, onDelete: () -> Unit) {
    var armed by remember { mutableStateOf(false) }
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
        TextButton(
            enabled = enabled,
            onClick = { if (armed) onDelete() else armed = true },
        ) {
            Text(
                if (armed) "Tap again to delete" else "Delete $noun",
                color = MaterialTheme.colorScheme.error,
            )
        }
    }
}

/**
 * The `Idempotency-Key` for ONE create form.
 *
 * Call it in the same composition group as the form's fields — inside the dialog, or beside it
 * under the `if (open)` that shows it — so the key is minted with the fields, re-sent by every
 * submit and discarded with them (on success, reset or close). A retry after a response lost to
 * a timeout then replays the first create instead of filing a second. Editing a field does NOT
 * rotate it. [inputs] are whatever else resets those fields (a dialog's own `key(...)`).
 *
 * Plain remembered fields need a plain remembered key: restoring only a key would replay an old
 * create against newly empty fields. Saved draft owners use [rememberSaveableCreateKey] instead.
 */
@Composable
internal fun rememberCreateKey(vararg inputs: Any?): String = remember(*inputs) { newCreateKey() }

/** Only for a form whose draft fields restore together. Twin: iOS CreateSubmit held in @State. */
@Composable
internal fun rememberSaveableCreateKey(vararg inputs: Any?): String = rememberSaveable(*inputs) { newCreateKey() }

/** A fresh `Idempotency-Key`. A one-tap create keys on its tap target with this and takes a new
 *  one once its create has landed. */
internal fun newCreateKey(): String = java.util.UUID.randomUUID().toString()

/**
 * The key of a "Save to my foods / supplements" catalogue parent for the next save:
 * - a definitively REFUSED parent filed nothing: a new key (refused wins over everything);
 * - a CONFIRMED parent is kept ONLY for the same entry attempt ([entryKey] == [priorEntryKey], a
 *   Retry or correction of that entry): its item exists, so that entry never files a second row.
 *   Any new entry (Park → "Start a new entry", another item) gets a new key and a new parent POST;
 * - an unconfirmed parent's key is reused ONLY for an identical body (data-class equality): a retry
 *   or a Start new of the same item replays it; an edited body mints a new key, since a reused key
 *   would make the server replay the OLD item and drop the edit silently.
 * TWIN: web lib/catalogParent.ts / iOS UI/WriteSubmit.swift nextCatalogParentKey.
 */
internal fun <B> nextCatalogParentKey(
    priorKey: String?, priorBody: B?, priorRefused: Boolean, priorConfirmed: Boolean, priorEntryKey: String?,
    body: B, entryKey: String?,
    mint: () -> String = ::newCreateKey,
): String = when {
    priorKey == null || priorRefused -> mint()
    priorConfirmed -> if (entryKey != null && entryKey == priorEntryKey) priorKey else mint()
    priorBody == body -> priorKey
    else -> mint()
}

private fun label(value: String) = value.replace('_', ' ').replaceFirstChar { it.uppercase() }

// --- Add / edit event ------------------------------------------------------

private val EVENT_TYPES = listOf(
    "appointment", "test", "screening", "vaccination", "treatment",
    "review", "medication", "measurement", "class", "other",
).map { it to label(it) }
private val RECUR_UNITS = listOf("day", "week", "month", "year").map { it to label(it) }

// Mon=0 … Sun=6 (Python/back-end weekday convention) — matches the web AddEventDialog.
private val WEEKDAYS = listOf(
    0 to "Mon", 1 to "Tue", 2 to "Wed", 3 to "Thu", 4 to "Fri", 5 to "Sat", 6 to "Sun",
)

private fun parseWeekdays(csv: String?): Set<Int> =
    (csv ?: "").split(",").mapNotNull { it.trim().toIntOrNull() }.filter { it in 0..6 }.toSet()

@Composable
internal fun AddEventDialog(
    members: List<MemberDto>,
    defaultMemberId: String?,
    onDismiss: () -> Unit,
    onSave: (EventCreate) -> Unit,
    existing: EventOut? = null,
    open: Boolean = true,
    onDelete: (() -> Unit)? = null,
    defaultType: String = "appointment",
    // A fresh reminder the person words themselves. Ignored in edit, which reads the event.
    customReminder: Boolean = false,
    // Book a fresh event for several people at once — the base event is created once per
    // selected member (each gets its own reminder + resolves separately). Ignored in edit.
    allowMultipleMembers: Boolean = false,
    onSaveMembers: ((List<String>, EventCreate) -> Unit)? = null,
    busy: Boolean = false,
    error: String? = null,
    write: FormWriteState? = null,
    onRetry: (() -> Unit)? = null,
    defaultDate: String = today(),
    // TWIN: web AddEventDialog draft/onSubmitDraft ↔ iOS AddEventDialog(draft:).
    // Return only the Inbox proposal's editable fields, locally, through onSave.
    draft: EventCreate? = null,
    // Twin: iOS AddEventDialog.draftTimeZoneNote — proposals retain their own wall clock.
    draftTimeZoneNote: String? = null,
    bookingStatuses: List<Pair<String, String>> = emptyList(),
    membersLocked: Boolean = false,
    onStartNewAfterReview: (() -> Unit)? = null,
) {
    val locked = busy || write?.editsLocked == true
    val saving = busy || write?.busy == true
    var leaving by remember { mutableStateOf(false) }
    val dismiss = {
        if (!saving) {
            if (write?.snapshot != null) leaving = true else onDismiss()
        }
    }
    FormLeaveConfirmation(open && leaving, onKeep = { leaving = false }, onLeave = {
        leaving = false; onDismiss()
    })
    val draftMode = existing == null && draft != null
    // A custom reminder: its type is fixed, and it needs a title.
    // TWIN: web AddEventDialog.tsx ↔ iOS Screens/WriteDialogs.swift AddEventDialog.
    val custom = !draftMode && if (existing != null) existing.event_type == "other" && existing.is_reminder else customReminder
    // Opened from the Reminders screen: the type is fixed, and it starts today, every day.
    val reminderMode = existing == null && !draftMode && (custom || defaultType == "measurement")
    var memberId by rememberSaveable {
        mutableStateOf(existing?.member_id ?: draft?.member_id ?: defaultMemberId ?: members.firstOrNull()?.id ?: "")
    }
    val multiMember = allowMultipleMembers && existing == null && !draftMode
    var selectedMembers by rememberSaveable {
        mutableStateOf(if (memberId.isNotBlank()) setOf(memberId) else emptySet())
    }
    var type by rememberSaveable { mutableStateOf(existing?.event_type ?: draft?.event_type ?: if (custom) "other" else defaultType) }
    var metric by rememberSaveable { mutableStateOf(existing?.metric_type ?: "weight") }
    var customMetric by rememberSaveable { mutableStateOf(existing?.custom_metric ?: "") }
    var date by rememberSaveable { mutableStateOf(existing?.scheduled_for ?: draft?.scheduled_for ?: defaultDate) }
    var time by rememberSaveable { mutableStateOf(existing?.scheduled_time ?: draft?.scheduled_time ?: "") }
    var adoptZone by rememberSaveable { mutableStateOf(false) }
    var title by rememberSaveable { mutableStateOf(existing?.title ?: draft?.title ?: "") }
    var notes by rememberSaveable { mutableStateOf(existing?.notes ?: draft?.notes ?: "") }
    var location by rememberSaveable { mutableStateOf(existing?.location ?: draft?.location ?: "") }
    var reminder by rememberSaveable { mutableStateOf((existing?.reminder_days_before ?: 7).toString()) }
    var repeatEvery by rememberSaveable { mutableStateOf(existing?.recurrence_interval?.toString() ?: if (reminderMode) "1" else "") }
    var repeatUnit by rememberSaveable { mutableStateOf(existing?.recurrence_unit ?: if (reminderMode) "day" else "week") }
    var weekdays by rememberSaveable { mutableStateOf(parseWeekdays(existing?.recurrence_weekdays)) }
    // Ends: "never" | "on" (a date) | "after" (N occurrences). Seeded from the event.
    var endMode by rememberSaveable {
        mutableStateOf(
            when {
                existing?.recurrence_until != null -> "on"
                existing?.recurrence_count != null -> "after"
                else -> "never"
            },
        )
    }
    var endDate by rememberSaveable { mutableStateOf(existing?.recurrence_until ?: "") }
    var endCount by rememberSaveable { mutableStateOf(existing?.recurrence_count?.toString() ?: "10") }

    val isMeasurement = type == "measurement" && !draftMode
    val isReminder = isMeasurement || custom
    // A measurement reminder can fall back to an auto title ("Measure Weight").
    val hasMember = draftMode || (if (multiMember) selectedMembers.isNotEmpty() else memberId.isNotBlank())
    val valid = hasMember && date.isNotBlank() && (title.isNotBlank() || isMeasurement) &&
        // An oversized field is refused locally (inline error below it), nothing is sent.
        listOf(title, notes, location).none(::clinicalTextTooLarge)
    val blockedReason = networkFormBlockReason(OfflineState.offline, localOnly = draftMode)
    val headerMemberId = if (multiMember) selectedMembers.singleOrNull() else memberId

    // TWIN: web AddEventDialog / iOS AddEventDialog.formPresentation retain the draft while hidden.
    if (!open) return
    com.dossiermd.ui.design.FullPageForm(
        onDismissRequest = dismiss,
        busy = saving,
        person = if (draftMode) null else ({
            Text(
                if (multiMember && selectedMembers.size != 1) "${selectedMembers.size} people"
                else members.firstOrNull { it.id == headerMemberId }?.display_name?.substringBefore(' ').orEmpty().ifBlank { "Person" },
                modifier = Modifier.padding(horizontal = 12.dp),
                style = MaterialTheme.typography.labelLarge,
            )
        }),
        confirmButton = {
            Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                if (bookingStatuses.isNotEmpty()) {
                    Text("Booked for ${bookingStatuses.count { it.second == "Booked" }} of ${bookingStatuses.size}")
                    bookingStatuses.forEach { (name, status) -> Text("$name: $status") }
                }
                FormActionMessage(write?.error ?: error, blockedReason, onRetry = onRetry?.takeIf { write?.canRetry == true }, retryEnabled = write?.canRetry == true, failureRevision = write?.failureRevision ?: 0, onStartNewAfterReview = if (write?.phase == WritePhase.PARKED) ({ if (onStartNewAfterReview != null) onStartNewAfterReview() else write.startNewAfterReview() }) else null)
                Button(
                    modifier = Modifier.fillMaxWidth().heightIn(min = 44.dp),
                    shape = androidx.compose.foundation.shape.RoundedCornerShape(12.dp),
                    enabled = valid && !locked && blockedReason == null,
                    onClick = {
                        if (locked || !valid || blockedReason != null) return@Button
                        val every = repeatEvery.trim().toIntOrNull()
                        val repeats = every != null
                        val finalTitle = title.trim().ifBlank {
                            if (isMeasurement) {
                                val what =
                                    if (metric == "other") customMetric.trim().ifBlank { "reading" }
                                    else prettyMetric(metric, null)
                                "Measure $what"
                            } else {
                                ""
                            }
                        }
                        val base = EventCreate(
                            member_id = if (multiMember) selectedMembers.firstOrNull().orEmpty() else memberId,
                            event_type = type,
                            is_reminder = custom.takeIf { it },
                            scheduled_for = date.trim(),
                            scheduled_time = time.trim().ifBlank { null },
                            timezone = eventTimezone(time.trim(), existing, adoptZone),
                            title = finalTitle,
                            notes = notes.trim().ifBlank { null },
                            location = location.trim().ifBlank { null },
                            recurrence_interval = every,
                            recurrence_unit = if (repeats) repeatUnit else null,
                            // Weekday CSV is weekly-only; empty set = use the start day.
                            recurrence_weekdays =
                                if (repeats && repeatUnit == "week" && weekdays.isNotEmpty()) {
                                    weekdays.sorted().joinToString(",")
                                } else {
                                    null
                                },
                            recurrence_until =
                                if (repeats && endMode == "on") endDate.trim().ifBlank { null } else null,
                            recurrence_count =
                                if (repeats && endMode == "after") endCount.trim().toIntOrNull() else null,
                            // A reminder fires on the day itself, so no days before.
                            reminder_days_before = if (isReminder) 0 else (reminder.trim().toIntOrNull() ?: 7),
                            metric_type = if (isMeasurement) metric else null,
                            custom_metric =
                                if (isMeasurement && metric == "other") {
                                    customMetric.trim().ifBlank { null }
                                } else {
                                    null
                                },
                        )
                        if (multiMember && onSaveMembers != null) {
                            onSaveMembers(selectedMembers.toList(), base)
                        } else {
                            onSave(base)
                        }
                    },
                ) { Text(if (saving) "Saving…" else "Save") }
            }
        },
        title = {
            Text(
                when {
                    draftMode -> "Edit event"
                    existing == null && isReminder -> "Add a reminder"
                    existing == null -> "Add event"
                    isReminder -> "Edit reminder"
                    else -> "Edit event"
                },
            )
        },
        text = {
            Column(
                modifier = Modifier.fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (onDelete != null) DeleteRow("event", enabled = !locked && blockedReason == null, onDelete = onDelete)
                if (members.isNotEmpty() && existing == null && !draftMode) {
                    if (multiMember) {
                        MutedText("People")
                        MultiChipRow(members.map { it.id to it.display_name }, selectedMembers, enabled = !membersLocked && !locked && write?.snapshot == null) { id ->
                            if (!membersLocked && !locked && write?.snapshot == null) selectedMembers =
                                if (selectedMembers.contains(id)) selectedMembers - id
                                else selectedMembers + id
                        }
                        MutedText("Each person gets their own class booking and reminder.")
                    } else {
                        MutedText("Person")
                        ChipRow(members.map { it.id to it.display_name }, memberId, enabled = !locked) { if (!locked) memberId = it }
                    }
                }
                if (!reminderMode && !draftMode && !custom) {
                    MutedText("Type")
                    // A medication's reminders come from its own schedule.
                    ChipRow(EVENT_TYPES.filter { it.first != "medication" || existing?.event_type == "medication" }, type, enabled = !locked) { if (!locked) type = it }
                }
                if (isMeasurement) {
                    MutedText("What to record each time")
                    ChipRow(
                        METRIC_OPTIONS.map { it.first to prettyMetric(it.first, null) } +
                            ("other" to "Other"),
                        metric,
                    enabled = !locked,) {
                        if (!locked) {
                            metric = it
                            if (it != "other") customMetric = ""
                        }
                    }
                    if (metric == "other") {
                        // Name the exact series (e.g. hydration) so logging it clears
                        // this reminder — and only this reminder.
                        field(customMetric, "Custom metric name (e.g. hydration)", enabled = !locked) {
                            if (!locked) customMetric = it
                        }
                    }
                }
                field(title, if (isMeasurement) "Title (optional)" else "Title", enabled = !locked) { if (!locked) title = it }
                ClinicalTextError(title)
                DateField(if (isReminder) "Start date" else "Date", date, enabled = !locked) { if (!locked) date = it }
                TimeField("Time (optional)", time, enabled = !locked) { if (!locked) time = it }
                if (isReminder) MutedText("Without a time, it shows all day.")
                (if (existing != null) proposalZoneNote(existing.timezone, displayZone().id) else draftTimeZoneNote)
                    ?.let { MutedText(it) }
                if (existing != null && time.trim() == existing.scheduled_time && reminderZoneMissing(existing)) {
                    ToggleRow(adoptZoneLabel(displayZone().id), adoptZone, enabled = !locked) { adoptZone = it }
                }
                field(location, "Location (optional)", enabled = !locked) { if (!locked) location = it }
                ClinicalTextError(location)
                if (!draftMode) field(notes, "Notes (optional)", enabled = !locked) { if (!locked) notes = it }
                if (!draftMode) ClinicalTextError(notes)
                if (!isReminder && !draftMode) field(reminder, "Remind days before", enabled = !locked) { if (!locked) reminder = it }
                if (!draftMode) {
                    MutedText("Repeat (optional)")
                    field(repeatEvery, "Every N (blank = no repeat)", enabled = !locked) { if (!locked) repeatEvery = it }
                    ChipRow(RECUR_UNITS, repeatUnit, enabled = !locked) { if (!locked) repeatUnit = it }
                    val repeats = repeatEvery.trim().toIntOrNull() != null
                    // Specific weekdays — weekly recurrence only (matches the web form).
                    if (repeats && repeatUnit == "week") {
                        MutedText("On days (leave empty to use the start day)")
                        Row(
                            Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            WEEKDAYS.forEach { (value, short) ->
                                FilterChip(
                                    selected = weekdays.contains(value),
                                    enabled = !locked,
                                    onClick = {
                                        weekdays = if (weekdays.contains(value)) {
                                            weekdays - value
                                        } else {
                                            weekdays + value
                                        }
                                    },
                                    label = { Text(short) },
                                )
                            }
                        }
                    }
                    // End condition — never / on a date / after N occurrences.
                    if (repeats) {
                        MutedText("Ends")
                        ChipRow(
                            listOf("never" to "Never", "on" to "On date", "after" to "After N"),
                            endMode,
                        enabled = !locked,) { if (!locked) endMode = it }
                        when (endMode) {
                            "on" -> DateField("End date", endDate, enabled = !locked) { if (!locked) endDate = it }
                            "after" -> field(endCount, "Occurrences", enabled = !locked) { if (!locked) endCount = it }
                        }
                    }
                }
            }
        },
    )
}

// --- Add / edit medical record ---------------------------------------------

private val RECORD_TYPES = listOf(
    "condition", "medication", "allergy", "intolerance", "procedure",
    "visit", "incident", "immunization", "lab_result", "note",
).map { it to label(it) }

// The generic "Add record" picker only offers types with no richer dedicated tool —
// allergies/intolerances live on the Allergies screen, medications on the Medications
// screen, labs in Labs (one concept = one home). Twin: web AddRecordDialog GENERIC_RECORD_TYPES.
val GENERIC_RECORD_TYPES = listOf("condition", "procedure", "visit", "incident", "immunization", "note")
private val INHERITANCE = listOf(
    "autosomal_dominant", "autosomal_recessive", "x_linked",
    "mitochondrial", "multifactorial", "unknown",
).map { it to label(it) }

// Procedure/surgery outcome options (mirror web AddRecordDialog).
private val PROCEDURE_OUTCOMES = listOf(
    "successful" to "Successful",
    "partial" to "Partial",
    "complications" to "Complications",
    "ongoing" to "Ongoing",
)

// Twins: iOS Screens/WriteDialogs.swift and web AddRecordDialog selection state.
// Lookup results never choose a term. Only an explicit selection supplies coding.
internal class ConditionCatalogSelection {
    var concept by mutableStateOf<ConditionConceptOut?>(null)
        private set
    private var scope: String? = null
    private fun normalise(value: String) = value.replace(Regex("(?U)[\\s\\uFEFF]+"), " ").trim().lowercase(java.util.Locale.ROOT)
    fun choose(concept: ConditionConceptOut, scope: String) { this.scope = scope; this.concept = concept }
    fun retain(title: String, scope: String) {
        if (this.scope != scope || concept?.let { normalise(it.label) } != normalise(title)) clear()
    }
    fun clear() { concept = null; scope = null }
    fun codeFor(taxonomy: String): String? = codeFor(concept, taxonomy)
    fun codeFor(candidate: ConditionConceptOut?, taxonomy: String): String? = when (taxonomy) {
        "icd10" -> candidate?.icd10
        "snomed" -> candidate?.snomed
        "loinc" -> candidate?.loinc
        else -> null
    }?.takeIf { it.isNotBlank() }
    // Twins: iOS ConditionCatalogSelection.alternatives and web AddRecordDialog conceptItems.
    fun alternatives(catalog: List<ConditionConceptOut>, taxonomy: String, retained: RecordOut? = null): List<ConditionConceptOut> {
        val currentCode = if (retained != null) retained.code else codeFor(taxonomy)
        val currentSystem = if (retained != null) retained.code_system else taxonomy
        return catalog.filterNot {
            it.label == concept?.label || (!currentCode.isNullOrBlank() && currentSystem == taxonomy && codeFor(it, taxonomy) == currentCode)
        }.take(8)
    }
    companion object {
        val Saver = listSaver<ConditionCatalogSelection, String?>(
            save = { value -> value.concept?.let { listOf(it.label, it.icd10, it.snomed, it.loinc, it.category, value.scope) } ?: emptyList() },
            restore = { values -> ConditionCatalogSelection().apply {
                if (values.isNotEmpty()) choose(ConditionConceptOut(values[0]!!, values[1], values[2], values[3], values[4]), values[5]!!)
            } },
        )
    }

}

// Twin: iOS AddRecordDialog repair error handling. Keep clinical/server detail out of the notice.
internal fun recordWriteError(error: Throwable, fallback: String): String =
    if (fallback == "Couldn't correct the code. Try again.") {
        if ((error as? retrofit2.HttpException)?.code() == 409) "This code may need review" else fallback
    } else friendlyWriteError(error, fallback)

@Composable
internal fun AddRecordDialog(
    memberId: String,
    repo: DossierMDRepository,
    familyId: String,
    onDismiss: () -> Unit,
    onSave: (RecordCreate) -> Unit,
    preferredTaxonomy: String = "none",
    existing: RecordOut? = null,
    memberName: String? = null,
    onDelete: (() -> Unit)? = null,
    onRepairCatalogCode: (() -> Unit)? = null,
    defaultType: String = "condition",
    // Seed the title on a fresh add — e.g. enabling a condition hub pre-fills the matching
    // condition so it's genuinely one tap. Still fully editable. TWIN: web `defaultTitle`.
    defaultTitle: String = "",
    allowedTypes: List<String> = GENERIC_RECORD_TYPES,
    // A new record starts at "I don't know" (never today); a caller may seed a known day.
    defaultOccurredOn: String = "",
    busy: Boolean = false,
    error: String? = null,
    write: FormWriteState? = null,
    onRetry: (() -> Unit)? = null,
    open: Boolean = true,
    onReadFailure: (Throwable) -> Unit = {},
    session: com.dossiermd.data.Session,
    // Only the family-history capture seeds a new record as relevant to blood relatives.
    defaultHereditary: Boolean = false,
    // A caller's status line above the fields (the capture's "Relative saved. …").
    notice: String? = null,
) = androidx.compose.runtime.key(familyId, memberId, existing?.id, write) {
    val locked = busy || write?.editsLocked == true
    val saving = busy || write?.busy == true
    var leaving by remember { mutableStateOf(false) }
    val dismiss = {
        if (!saving) {
            if (write?.snapshot != null) leaving = true else onDismiss()
        }
    }
    FormLeaveConfirmation(open && leaving, onKeep = { leaving = false }, onLeave = {
        leaving = false; onDismiss()
    })
    val d = existing?.details ?: emptyMap()
    var type by rememberSaveable { mutableStateOf(existing?.record_type ?: defaultType) }
    var title by rememberSaveable { mutableStateOf(existing?.title ?: defaultTitle) }
    val coreOwner = rememberFeatureReadOwner(session, emptyList(), listOf(familyId, memberId, existing?.id, type, title, preferredTaxonomy))
    var body by rememberSaveable { mutableStateOf(existing?.body ?: "") }
    // Date precision model (ui/Records.kt): switching precision keeps every typed value.
    val initialDates = existing?.let(::recordFormState)
        ?: if (defaultOccurredOn.isNotBlank()) RecordFormState(precision = "day", occurredOn = defaultOccurredOn) else RecordFormState()
    var precision by rememberSaveable { mutableStateOf(initialDates.precision) }
    var occurredOn by rememberSaveable { mutableStateOf(initialDates.occurredOn) }
    var occurredYear by rememberSaveable { mutableStateOf(initialDates.occurredYear) }
    var approximate by rememberSaveable { mutableStateOf(initialDates.approximate) }
    // The edit's explicit coding decision (preserve | replace | clear | choice_required).
    var codingWire by rememberSaveable { mutableStateOf(RecordCoding.PRESERVE.wire) }
    var ongoing by rememberSaveable { mutableStateOf(existing == null || existing.ended_on == null) }
    var endedOn by rememberSaveable { mutableStateOf(existing?.ended_on ?: "") }
    var hereditary by rememberSaveable { mutableStateOf(existing?.is_hereditary ?: defaultHereditary) }
    // Typed age at onset (ui/RecordOnset.kt); an old record without it reads unknown.
    val initialOnset = onsetFormState(existing)
    var onsetPrecision by rememberSaveable { mutableStateOf(initialOnset.precision) }
    var onsetAge by rememberSaveable { mutableStateOf(initialOnset.age) }
    var inheritance by rememberSaveable { mutableStateOf(existing?.inheritance_pattern ?: "unknown") }
    // "Keep private": on edit, the record's own flag; on a new record, seeded from the unit's
    // default_private below (mirrors the web AddRecordDialog).
    var keepPrivate by rememberSaveable { mutableStateOf(existing?.exclude_from_processing) }
    // Twin: iOS AddRecordDialog.privacyTouched — a restored user choice beats a fresh default read.
    var privacyTouched by rememberSaveable { mutableStateOf(false) }
    if (existing == null) {
        LaunchedEffect(familyId) {
            runCatching { recordDialogRead(onReadFailure) { repo.api.usage(familyId).default_private } }
                .getOrNull()
                ?.let { if (write?.snapshot == null && !privacyTouched) keepPrivate = it }
        }
    }
    var dose by rememberSaveable { mutableStateOf(d["dose"] ?: "") }
    var frequency by rememberSaveable { mutableStateOf(d["frequency"] ?: "") }
    var route by rememberSaveable { mutableStateOf(d["route"] ?: "") }
    var intakeTiming by rememberSaveable { mutableStateOf(d["intake_timing"] ?: "") }
    var reaction by rememberSaveable { mutableStateOf(d["reaction"] ?: "") }
    var severity by rememberSaveable { mutableStateOf(d["severity"] ?: "") }
    var pattern by rememberSaveable { mutableStateOf(d["pattern"] ?: "") }
    // Procedure / surgery structured fields.
    var surgeon by rememberSaveable { mutableStateOf(d["surgeon"] ?: "") }
    var facility by rememberSaveable { mutableStateOf(d["facility"] ?: "") }
    var bodySite by rememberSaveable { mutableStateOf(d["body_site"] ?: "") }
    var outcome by rememberSaveable { mutableStateOf(d["outcome"] ?: "") }
    var followUp by rememberSaveable { mutableStateOf(d["follow_up"] ?: "") }
    // Incident (fall/injury) structured fields.
    var injury by rememberSaveable { mutableStateOf(d["injury"] ?: "") }
    var erVisit by rememberSaveable { mutableStateOf(d["er_visit"] == "true") }

    // Per-type field logic: only medications have a course/end date; only conditions &
    // family history carry an inheritance pattern; coding applies to conditions/allergies.
    val isExistingCondition = existing != null && type == "condition"
    val isMed = type == "medication"
    val isAllergy = type == "allergy" || type == "intolerance"
    val isProcedure = type == "procedure"
    val isIncident = type == "incident"
    val canHereditary = type == "condition" || type == "family_history"
    val canCode = isCodeableRecordType(type)
    val hasCode = !existing?.code.isNullOrBlank()
    val endForSave = if ((isMed || type == "condition") && !ongoing) endedOn.trim() else if (isMed || type == "condition") "" else existing?.ended_on.orEmpty()
    val dateState = RecordFormState(precision, occurredOn, occurredYear, approximate, endForSave)
    val dateError = recordDateError(dateState)
    val onsetState = OnsetFormState(onsetPrecision, onsetAge)
    val showOnset = showsOnsetField(type, existing)
    // Title, notes and every detail value are clinical text — an oversized one is refused
    // locally (inline error), the draft stays and nothing is sent.
    val detailTexts = listOf(dose, frequency, route, reaction, surgeon, facility, bodySite, followUp, injury)
    val valid = title.isNotBlank() && dateError == null && (!showOnset || onsetError(onsetState) == null) &&
        (listOf(title, body) + detailTexts).none(::clinicalTextTooLarge)
    val blockedReason = networkFormBlockReason(OfflineState.offline)

    // Server-side search as you type: the full ICD-10/SNOMED set lives behind the
    // endpoint, so we query it (debounced ~280ms, q length >= 2) rather than fetching
    // everything and filtering locally. `category` scopes Condition vs Allergy.
    val category = if (isAllergy) "Allergy" else "Condition"
    var debouncedTitle by rememberSaveable { mutableStateOf("") }
    LaunchedEffect(title, canCode) {
        if (!canCode) {
            debouncedTitle = ""
        } else {
            delay(280)
            debouncedTitle = title.trim()
        }
    }
    val query = if (canCode && debouncedTitle.length >= 2) debouncedTitle else ""
    val selectionScope = "$familyId|$memberId|$type|$preferredTaxonomy"
    val selection = rememberSaveable(selectionScope, saver = ConditionCatalogSelection.Saver) { ConditionCatalogSelection() }
    LaunchedEffect(title, selectionScope) { selection.retain(title, selectionScope) }
    var catalogRetry by remember(selectionScope, query) { mutableStateOf(0) }
    val catalogState by androidx.compose.runtime.key(selectionScope, query, category, catalogRetry) {
        featureLoad(session, emptyList(), listOf(selectionScope, query, title, category, catalogRetry)) {
            if (query.isBlank() || query != title.trim()) emptyList()
            else if (session.activeFamilyId != familyId) throw kotlinx.coroutines.CancellationException("Record catalogue owner changed")
            else recordDialogRead(onReadFailure) {
                repo.api.conditionCatalog(familyId, q = query, category = category).concepts
            }
        }
    }
    // One condition, once, per person: mark what they already hold (the server refuses a repeat with
    // 409 `condition_exists`). Twins: web AddRecordDialog `held`, iOS AddRecordDialog.
    val holdsConditions = existing == null && type == "condition"
    val heldState by androidx.compose.runtime.key(familyId, memberId, holdsConditions) {
        featureLoad(session, emptyList(), listOf(familyId, memberId, holdsConditions)) {
            if (!holdsConditions) emptyList()
            else if (session.activeFamilyId != familyId) throw kotlinx.coroutines.CancellationException("Record catalogue owner changed")
            else recordDialogRead(onReadFailure) {
                repo.api.records(familyId, memberId).filter { it.record_type == "condition" }
            }
        }
    }
    // Read-safe: the server refuses a duplicate condition.
    val heldConditions = heldState?.getOrNull().orEmpty()
    var catalogFailed by remember(selectionScope, query) { mutableStateOf(false) }
    LaunchedEffect(catalogState) {
        catalogState?.let { catalogFailed = it.isFailure }
    }
    // Read-safe: a failed search shows its own message.
    val catalog = if (debouncedTitle == title.trim()) catalogState?.getOrNull().orEmpty() else emptyList()

    val coding = RecordCoding.of(codingWire)
    // A replace whose picked concept was dropped (the title moved off it) is re-decided from the
    // saved name. An edit never changes the type, and a coded record of a type the picker can't
    // code (e.g. an intake family_history) keeps its code until a rename asks for free text.
    val effectiveCoding = if (existing == null) RecordCoding.REPLACE
        else effectiveRecordCoding(coding, selection.concept != null, hasCode, existing.title, title)
    val retainCode = existing != null && effectiveCoding == RecordCoding.PRESERVE
    val codingChoiceRequired = existing != null && effectiveCoding == RecordCoding.CHOICE_REQUIRED
    val titleFocus = remember { androidx.compose.ui.focus.FocusRequester() }
    val matched = if (canCode) selection.concept else null
    val matchedCode = if (canCode) selection.codeFor(preferredTaxonomy) else null
    val suggestions = if (canCode && title.trim().length >= 2) {
        selection.alternatives(catalog, preferredTaxonomy, existing.takeIf { retainCode })
    } else {
        emptyList()
    }

    val heldMatch = if (holdsConditions) {
        activeConditionMatch(heldConditions, title, if (matchedCode != null) preferredTaxonomy else null, matchedCode,
            if (ongoing) null else endedOn.trim().ifBlank { null })
    } else null

    // Compare every editable field, including untouched type-specific details and coding selection.
    val repairDirty = existing != null && (selection.concept != null ||
        listOf(type, title, body, precision, occurredOn, occurredYear, approximate, ongoing, endedOn, hereditary, inheritance, keepPrivate, onsetPrecision, onsetAge,
            dose, frequency, route, intakeTiming, reaction, severity, pattern, surgeon, facility, bodySite,
            outcome, followUp, injury, erVisit) !=
        listOf(existing.record_type, existing.title, existing.body ?: "", initialDates.precision, initialDates.occurredOn,
            initialDates.occurredYear, initialDates.approximate, existing.ended_on == null, existing.ended_on ?: "",
            existing.is_hereditary, existing.inheritance_pattern ?: "unknown", existing.exclude_from_processing, initialOnset.precision, initialOnset.age,
            d["dose"] ?: "", d["frequency"] ?: "", d["route"] ?: "", d["intake_timing"] ?: "",
            d["reaction"] ?: "", d["severity"] ?: "", d["pattern"] ?: "", d["surgeon"] ?: "",
            d["facility"] ?: "", d["body_site"] ?: "", d["outcome"] ?: "", d["follow_up"] ?: "",
            d["injury"] ?: "", d["er_visit"] == "true"))
    var repairRequested by remember { mutableStateOf(false) }
    val repairFocus = remember { androidx.compose.ui.focus.FocusRequester() }
    LaunchedEffect(busy, error) {
        if (repairRequested && !locked && error != null) repairFocus.requestFocus()
    }

    if (open) EditorDialog(
        presentation = EditorPresentation.Sheet,
        sheetMaxHeightFraction = if (isExistingCondition && androidx.compose.ui.platform.LocalDensity.current.fontScale < 1.6f) .68f else .9f,
        onDismissRequest = dismiss,
        confirmButton = {
            Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                FormActionMessage(if (repairRequested) null else write?.error ?: error, blockedReason, onRetry = onRetry?.takeIf { write?.canRetry == true }, retryEnabled = write?.canRetry == true, failureRevision = write?.failureRevision ?: 0, onStartNewAfterReview = if (write?.phase == WritePhase.PARKED) ({ write.startNewAfterReview() }) else null)
                androidx.compose.material3.Button(
                    modifier = Modifier.fillMaxWidth(),
                    shape = androidx.compose.foundation.shape.RoundedCornerShape(12.dp),
                    enabled = coreOwner.allowed && session.activeFamilyId == familyId && valid && !locked && blockedReason == null && !repairRequested && heldMatch == null && !codingChoiceRequired,
                    onClick = {
                        if (coreOwner.allowed && session.activeFamilyId == familyId && !locked && valid && blockedReason == null && !repairRequested && heldMatch == null && !codingChoiceRequired) {
                            val details = buildMap {
                                // Keep fields supplied by other clients; rebuild only fields this editor owns.
                                if (existing?.record_type == type) putAll(d)
                                listOf("dose", "frequency", "route", "intake_timing", "reaction", "severity", "pattern", "surgeon", "facility", "body_site", "outcome", "follow_up", "injury", "er_visit").forEach { remove(it) }
                                if (isMed) {
                                    if (dose.isNotBlank()) put("dose", dose.trim())
                                    if (frequency.isNotBlank()) put("frequency", frequency.trim())
                                    if (route.isNotBlank()) put("route", route.trim())
                                    if (intakeTiming.isNotBlank()) put("intake_timing", intakeTiming)
                                }
                                if (isAllergy) {
                                    if (reaction.isNotBlank()) put("reaction", reaction.trim())
                                    if (severity.isNotBlank()) put("severity", severity)
                                    if (pattern.isNotBlank()) put("pattern", pattern)
                                }
                                if (isProcedure) {
                                    if (surgeon.isNotBlank()) put("surgeon", surgeon.trim())
                                    if (facility.isNotBlank()) put("facility", facility.trim())
                                    if (bodySite.isNotBlank()) put("body_site", bodySite.trim())
                                    if (outcome.isNotBlank()) put("outcome", outcome)
                                    if (followUp.isNotBlank()) put("follow_up", followUp.trim())
                                }
                                if (isIncident) {
                                    if (injury.isNotBlank()) put("injury", injury.trim())
                                    if (erVisit) put("er_visit", "true")
                                }
                            }
                            val onset = onsetWirePair(onsetState, if (existing == null) null else initialOnset, showOnset)
                            onSave(
                                RecordCreate(
                                    member_id = memberId,
                                    record_type = type,
                                    title = title.trim(),
                                    body = body.trim().ifBlank { null },
                                    is_hereditary = hereditary && canHereditary,
                                    inheritance_pattern = if (hereditary && canHereditary) inheritance else null,
                                    code_system = if (retainCode) existing?.code_system else if (matchedCode != null) preferredTaxonomy else null,
                                    code = if (retainCode) existing?.code else matchedCode,
                                    code_display = if (retainCode) existing?.code_display else if (matchedCode != null) matched?.label else null,
                                    // The typed onset pair, never the reserved keys echoed back in details.
                                    details = withoutOnsetKeys(details),
                                    // On a new record an "off" nobody chose is left out: the server
                                    // applies the family's setting as it is at save time.
                                    exclude_from_processing = keepPrivate.takeIf { existing != null || it == true || privacyTouched },
                                    onset_age_years = onset?.first,
                                    onset_age_precision = onset?.second,
                                    coding = existing?.let { effectiveCoding.wire },
                                ).withDates(recordDates(dateState)),
                            )
                        }
                    },
                // The keyed create names its busy state in text; a repair or delete in flight is not "Saving…".
                ) { Text(if (write?.busy == true) "Saving…" else "Save") }
            }
        },
        dismissButton = {
            if (isExistingCondition && onDelete != null) {
                var deleteArmed by rememberSaveable { mutableStateOf(false) }
                TextButton(enabled = !locked && blockedReason == null, modifier = Modifier.widthIn(max = 160.dp), onClick = { if (deleteArmed) onDelete() else deleteArmed = true }) {
                    Text(if (deleteArmed) "Tap again to delete" else "Delete", color = MaterialTheme.colorScheme.error)
                }
            } else TextButton(onClick = dismiss, enabled = !saving) { Text("Cancel") }
        },
        title = {
            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(if (existing == null) "Add record" else "Edit record")
                if (existing != null) {
                    val context = listOfNotNull(
                        memberName?.substringBefore(" ")?.takeIf { it.isNotBlank() },
                        existing.takeIf { recordDateGroup(it) != RecordDateGroup.Unknown }?.let { recordDateLabel(it) },
                    ).joinToString(" · ")
                    if (context.isNotBlank()) {
                        Text(
                            context,
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
        },
        text = {
            Column(
                modifier = Modifier.fillMaxWidth().verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                notice?.let { Text(it, style = MaterialTheme.typography.bodyMedium, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite }) }
                if (onDelete != null && !isExistingCondition) {
                    DeleteRow("record", enabled = !locked && blockedReason == null, onDelete = onDelete)
                }
                // The type is chosen on create only; an edit keeps the record's type (twin: web RecordForm).
                if (existing == null && allowedTypes.size > 1) {
                    SectionLabel("Type")
                    // A short allowed set IS the segmented control — the Allergies sheet offers
                    // exactly "allergy" and "intolerance", and filtering to the three generic
                    // primaries left it a one-segment control with Intolerance an extra tap away.
                    val primaryTypes = if (allowedTypes.size <= 3) {
                        allowedTypes
                    } else {
                        allowedTypes.filter { it in listOf("condition", "medication", "allergy") }
                    }
                    SegmentedControl(primaryTypes.map { it to label(it) }, type, onSelect = { if (!locked) type = it }, enabled = !locked)
                    var moreTypes by rememberSaveable { mutableStateOf(type !in primaryTypes) }
                    if (allowedTypes.any { it !in primaryTypes }) {
                        TextButton(enabled = !locked, onClick = { moreTypes = !moreTypes }) { Text(if (moreTypes) "Fewer record types" else "More record types") }
                        if (moreTypes) ChipRow(allowedTypes.filter { it !in primaryTypes }.map { it to label(it) }, type, enabled = !locked) { if (!locked) type = it }
                    }
                }
                Column(Modifier.focusRequester(titleFocus)) {
                    field(title, if (isMed) "Medication" else if (isExistingCondition) "Condition" else "Title", enabled = !locked) {
                        if (!locked) {
                            selection.retain(it, selectionScope); title = it
                            if (existing != null) codingWire = codingAfterTitleEdit(coding, hasCode, existing.title, it).wire
                        }
                    }
                }
                ClinicalTextError(title)
                if (codingChoiceRequired) {
                    RecordCodingChoice(enabled = !locked,
                        // No picker for an uncodable type: only "Save as free text" is offered.
                        onChooseCode = if (canCode) ({ titleFocus.requestFocus(); OfflineState.retry(); catalogRetry += 1 }) else null,
                        onSaveFreeText = { selection.clear(); codingWire = RecordCoding.CLEAR.wire })
                }
                // While a coding choice is due nothing is decided yet: no "Saved as free text" claim.
                if (canCode && title.isNotBlank() && !codingChoiceRequired) {
                    val codingLabel = if (retainCode && existing?.code != null) "Coded as ${existing.code_system?.uppercase().orEmpty()} ${existing.code}"
                        else if (matchedCode != null) "Coded as ${preferredTaxonomy.uppercase()} $matchedCode"
                        else "Saved as free text"
                    if (isExistingCondition) {
                        androidx.compose.material3.Surface(color = com.dossiermd.ui.theme.toneTint(com.dossiermd.ui.theme.Tone.TEAL),
                            shape = androidx.compose.foundation.shape.RoundedCornerShape(12.dp), modifier = Modifier.fillMaxWidth()) {
                            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                                Row(
                                    Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                                    verticalAlignment = Alignment.Top,
                                ) {
                                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                        Text(if (retainCode) existing?.code_display ?: title else matched?.label ?: title, style = MaterialTheme.typography.titleSmall)
                                        Text(codingLabel, style = MaterialTheme.typography.bodySmall,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                                    }
                                    if (matchedCode != null || retainCode) StatusTag("Match", Tone.SAGE)
                                }
                                suggestions.forEach { concept ->
                                    val codes = listOfNotNull(concept.icd10?.takeIf { it.isNotBlank() }?.let { "ICD-10 $it" }, concept.snomed?.takeIf { it.isNotBlank() }?.let { "SNOMED $it" }, concept.loinc?.takeIf { it.isNotBlank() }?.let { "LOINC $it" }).joinToString(" · ")
                                    Row(
                                        Modifier.fillMaxWidth().clickable(enabled = !locked && coreOwner.allowed, role = Role.Button) { if (coreOwner.allowed) { selection.choose(concept, selectionScope); title = concept.label; codingWire = RecordCoding.REPLACE.wire } },
                                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                                        verticalAlignment = Alignment.CenterVertically,
                                    ) {
                                        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                            Text(concept.label, style = MaterialTheme.typography.titleSmall)
                                            MutedText(codes.ifBlank { "Free text" })
                                        }
                                        Icon(Icons.AutoMirrored.Filled.KeyboardArrowRight, contentDescription = null)
                                    }
                                }
                            }
                        }
                    } else Text(codingLabel, style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                }
                if (heldMatch != null) {
                    Text(conditionExistsCopy(memberName ?: "This person"),
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                }
                if (existing?.catalog_repair_status == "needs_review" || (repairRequested && error == "This code may need review")) {
                    Text("This code may need review", modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                }
                if (existing?.catalog_repair_status == "available" && onRepairCatalogCode != null) {
                    TextButton(
                        modifier = Modifier.focusRequester(repairFocus),
                        enabled = !locked && blockedReason == null && !repairDirty,
                        onClick = {
                            if (!locked && blockedReason == null && !repairDirty) {
                                repairRequested = true
                                onRepairCatalogCode()
                            }
                        },
                    ) { Text("Correct catalogue code") }
                    if (repairDirty) MutedText("Save or discard your changes before correcting the code.")
                    if (repairRequested && busy) Text("Correcting catalogue code…", modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                    if (repairRequested && error != null && error != "This code may need review") {
                        com.dossiermd.ui.design.WriteError("Couldn't correct the code. Try again.")
                    }
                }
                if (canCode && catalogFailed) {
                    com.dossiermd.ui.design.WriteError(RecordCopy.CODING_ERROR)
                    TextButton(enabled = !locked, onClick = { OfflineState.retry(); catalogRetry += 1 }) { Text("Try again") }
                }
                if (canCode && existing == null) {
                    TextButton(enabled = !locked, onClick = { selection.clear() }) { Text(RecordCopy.SAVE_FREE_TEXT) }
                }
                if (!isExistingCondition && suggestions.isNotEmpty()) {
                    com.dossiermd.ui.design.RecordListBody(listOf(com.dossiermd.ui.design.RecordSection("Suggestions", suggestions.map { concept ->
                        val codes = listOfNotNull(concept.icd10?.takeIf { it.isNotBlank() }?.let { "ICD-10 $it" }, concept.snomed?.takeIf { it.isNotBlank() }?.let { "SNOMED $it" }, concept.loinc?.takeIf { it.isNotBlank() }?.let { "LOINC $it" }).joinToString(" · ")
                        val alreadyHeld = holdsConditions && activeConditionMatch(heldConditions, concept.label,
                            selection.codeFor(concept, preferredTaxonomy)?.let { preferredTaxonomy }, selection.codeFor(concept, preferredTaxonomy),
                            if (ongoing) null else endedOn.trim().ifBlank { null }) != null
                        com.dossiermd.ui.design.RecordRow(concept.label, if (alreadyHeld) ALREADY_ADDED_LABEL else codes.ifBlank { "Free text" }, com.dossiermd.ui.design.RowTrail.Chevron,
                            { if (!locked && coreOwner.allowed) { selection.choose(concept, selectionScope); title = concept.label; codingWire = RecordCoding.REPLACE.wire } }, role = Role.Button)
                    })))
                }
                if (!isExistingCondition) field(body, "Notes (optional)", enabled = !locked) { if (!locked) body = it }
                ClinicalTextError(body)
                ClinicalTextError(detailTexts.firstOrNull(::clinicalTextTooLarge))
                RecordDateFields(dateState, recordVocabulary(type).dateLabel, enabled = !locked) { next ->
                    if (!locked) { precision = next.precision; occurredOn = next.occurredOn; occurredYear = next.occurredYear; approximate = next.approximate }
                }
                if (type == "condition") {
                    DateField("Resolved (optional)", endedOn, enabled = !locked) { if (!locked) { endedOn = it; ongoing = it.isBlank() } }
                    if (!isExistingCondition) MutedText("Leave resolution blank while ongoing.")
                }
                if (showOnset) {
                    RecordOnsetFields(onsetState, enabled = !locked) { next ->
                        if (!locked) { onsetPrecision = next.precision; onsetAge = next.age }
                    }
                }
                if (isExistingCondition && canHereditary) {
                    SectionCard {
                        ToggleRow(
                            OnsetCopy.HEREDITARY,
                            hereditary,
                            subtitle = OnsetCopy.HEREDITARY_EXPLANATION,
                        enabled = !locked,) { if (!locked) hereditary = it }
                    }
                    if (hereditary) {
                        MutedText("Inheritance pattern")
                        ChipRow(INHERITANCE, inheritance, enabled = !locked) { if (!locked) inheritance = it }
                    }
                }
                if (isExistingCondition) field(body, "Notes (optional)", enabled = !locked) { if (!locked) body = it }
                if (isMed) {
                    ToggleRow("Ongoing (no end date)", ongoing, enabled = !locked) { if (!locked) ongoing = it }
                    if (!ongoing) DateField("End date", endedOn, enabled = !locked) { if (!locked) endedOn = it }
                    field(dose, "Dose (optional)", enabled = !locked) { if (!locked) dose = it }
                    field(frequency, "Frequency (optional)", enabled = !locked) { if (!locked) frequency = it }
                    field(route, "Route (optional)", enabled = !locked) { if (!locked) route = it }
                    MutedText("How to take it")
                    ChipRow(INTAKE_TIMING, intakeTiming, enabled = !locked) { if (!locked) intakeTiming = it }
                }
                if (isAllergy) {
                    field(reaction, "Reaction (optional)", enabled = !locked) { if (!locked) reaction = it }
                    MutedText("Severity (optional)")
                    ChipRow(ALLERGY_SEVERITY_OPTIONS, severity, enabled = !locked) { if (!locked) severity = if (severity == it) "" else it }
                    MutedText("Pattern (optional)")
                    ChipRow(ALLERGY_PATTERN_OPTIONS, pattern, enabled = !locked) { if (!locked) pattern = if (pattern == it) "" else it }
                }
                if (isProcedure) {
                    field(surgeon, "Surgeon / clinician (optional)", enabled = !locked) { if (!locked) surgeon = it }
                    field(facility, "Facility (optional)", enabled = !locked) { if (!locked) facility = it }
                    field(bodySite, "Body site (optional)", enabled = !locked) { if (!locked) bodySite = it }
                    MutedText("Outcome")
                    ChipRow(PROCEDURE_OUTCOMES, outcome, enabled = !locked) { if (!locked) outcome = if (outcome == it) "" else it }
                    field(followUp, "Follow-up (optional)", enabled = !locked) { if (!locked) followUp = it }
                }
                if (isIncident) {
                    field(injury, "Injury (optional)", enabled = !locked) { if (!locked) injury = it }
                    ToggleRow("Seen in A&E / ER for this", erVisit, enabled = !locked) { if (!locked) erVisit = it }
                }
                if (canHereditary && !isExistingCondition) {
                    ToggleRow(OnsetCopy.HEREDITARY, hereditary, enabled = !locked) { if (!locked) hereditary = it }
                    MutedText(OnsetCopy.HEREDITARY_EXPLANATION)
                    if (hereditary) {
                        MutedText("Inheritance pattern")
                        ChipRow(INHERITANCE, inheritance, enabled = !locked) { if (!locked) inheritance = it }
                    }
                }
                ToggleRow("Keep private", keepPrivate == true, enabled = !locked) { if (!locked) { keepPrivate = it; privacyTouched = true } }
                if (keepPrivate == null) Text("Uses the family privacy default.", style = MaterialTheme.typography.bodySmall)
                MutedText("Excluded from reports, the caregiver digest, and the assistant.")
            }
        },
    )
}

private suspend fun <T> recordDialogRead(
    onReadFailure: (Throwable) -> Unit,
    request: suspend () -> T,
): T = try {
    request()
} catch (cancelled: CancellationException) {
    throw cancelled
} catch (failure: Exception) {
    onReadFailure(failure)
    throw failure
}

/** The one question before a form closes over a save whose answer never arrived.
 * TWIN: web components/LeaveFormDialog.tsx / iOS UI/DialogSheet.swift `leaveFormPrompt`. */
@Composable
internal fun FormLeaveConfirmation(open: Boolean, onKeep: () -> Unit, onLeave: () -> Unit) {
    if (open) com.dossiermd.ui.design.ConfirmDialog(
        title = "This save hasn't been confirmed. Leave this form?",
        body = "Check your saved history before starting a new entry.",
        confirmLabel = "Leave form", dismissLabel = "Keep editing",
        onConfirm = onLeave, onDismiss = onKeep,
    )
}

/** What closes a form: nothing while its save is on the wire, and [FormLeaveConfirmation] first
 * while [write] holds a save whose answer never arrived. */
@Composable
internal fun leaveGuard(write: FormWriteState?, busy: Boolean, onDismiss: () -> Unit): () -> Unit {
    var confirmLeave by remember { mutableStateOf(false) }
    FormLeaveConfirmation(confirmLeave, onKeep = { confirmLeave = false }, onLeave = { confirmLeave = false; onDismiss() })
    return { if (!busy) { if (write?.snapshot != null) confirmLeave = true else onDismiss() } }
}
