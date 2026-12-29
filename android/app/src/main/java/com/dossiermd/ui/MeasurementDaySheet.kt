package com.dossiermd.ui

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.Saver
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.snapshots.SnapshotStateMap
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.data.AppGson
import com.dossiermd.data.MeasurementCreate
import com.dossiermd.data.QuickLogOutcome
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.EntryPage
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.design.WriteError
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

// The day sheet ("Enter several readings") inside the canonical measurement editor.
// Each row is ONE ordinary keyed create (the repository's encrypted capture/replay path) with its own FormWriteState; this sheet only
// validates every row first and walks one cursor in order. A durably captured row is queued, not
// confirmed, and stays the queue's to recover (Retry sync / Needs review), never this form's.
// TWIN: web components/MeasurementDaySheet.tsx (+ AddMeasurementDialog day mode) ↔ iOS
// Screens/MeasurementDaySheet.swift. Copy and progress vocabulary: ui/MeasurementBackEntry.kt.

/** One row's draft. [key] is set once the row is first sent and never changes afterwards. */
internal data class DayRowDraft(
    val id: String, val time: String = "", val value: String = "", val value2: String = "",
    val notes: String = "", val offsetAt: Long? = null, val softAck: Boolean = false, val key: String? = null,
)

private val gson = AppGson

/** A row's preflight refusal in its visual order: time, then the value(s). Null = sendable. */
internal fun dayRowError(row: DayRowDraft, date: String, metric: String, unit: String, paired: Boolean,
    zone: java.time.ZoneId, nowMs: Long): String? {
    if (row.time.isBlank()) return "Enter a time for this reading."
    val options = measurementTimeOptions(date, row.time, zone)
    if (options.isEmpty()) return MEASUREMENT_TIME_GAP
    val chosen = if (options.size == 1) options[0] else options.firstOrNull { it.instantMs == row.offsetAt }
        ?: return MEASUREMENT_OFFSET_REQUIRED
    if (chosen.instantMs > nowMs) return MEASUREMENT_FUTURE_TIME
    measurementDraftError(metric, row.value, if (paired) row.value2 else null, unit)?.let { return it.message }
    if (paired && row.value2.isBlank()) return "Enter the diastolic value."
    return null
}

internal fun dayRowInstant(row: DayRowDraft, date: String, zone: java.time.ZoneId): Long? {
    val options = measurementTimeOptions(date, row.time, zone)
    return if (options.size == 1) options[0].instantMs else options.firstOrNull { it.instantMs == row.offsetAt }?.instantMs
}

@Composable
internal fun MeasurementDaySheet(
    scope: CoroutineScope,
    owner: WriteOwner,
    newWriteState: () -> FormWriteState,
    repo: com.dossiermd.data.DossierMDRepository,
    queue: OfflineQueue?,
    captures: List<OfflineQueue.PendingWrite>,
    clock: com.dossiermd.data.offline.RetryClock,
    memberId: String,
    memberName: String,
    metric: String,
    customMetric: String?,
    unit: String,
    initialDate: String,
    prev: com.dossiermd.data.MeasurementOut?,
    importRoute: String?,
    onImport: (String) -> Unit,
    onDismiss: () -> Unit,
    onDone: () -> Unit,
    onReadingSaved: () -> Unit,
    onSingle: () -> Unit,
) {
    val zone = displayZone()
    val paired = metric == "blood_pressure"
    var date by rememberSaveable(owner, metric, customMetric) { mutableStateOf(initialDate) }
    var rows by rememberSaveable(owner, metric, customMetric, stateSaver = Saver<List<DayRowDraft>, String>(
        save = { list -> gson.toJson(list) },
        restore = { json -> gson.fromJson(json, Array<DayRowDraft>::class.java).toList() },
    )) { mutableStateOf(listOf(DayRowDraft(java.util.UUID.randomUUID().toString()))) }
    // Each row's write state survives rotation with its frozen attempt (same Saver as the editor).
    val writes = rememberSaveable(owner, metric, customMetric, saver = Saver<SnapshotStateMap<String, FormWriteState>, HashMap<String, String>>(
        save = { m -> HashMap(m.mapValues { it.value.saveAttempt().orEmpty() }) },
        restore = { saved ->
            mutableStateMapOf<String, FormWriteState>().apply {
                saved.forEach { (id, encoded) -> put(id, newWriteState().also { if (encoded.isNotEmpty()) it.restoreAttempt(encoded) }) }
            }
        },
    )) { mutableStateMapOf() }
    DisposableEffect(writes) { onDispose { writes.values.forEach { it.invalidate() } } }
    fun writeFor(id: String) = writes.getOrPut(id) { newWriteState() }
    var errors by remember(owner) { mutableStateOf<Map<String, String>>(emptyMap()) }
    var running by remember(owner) { mutableStateOf(false) }
    var leaving by remember(owner) { mutableStateOf<String?>(null) }
    fun update(id: String, change: (DayRowDraft) -> DayRowDraft) {
        rows = rows.map { if (it.id == id) change(it) else it }
        errors = errors - id
    }
    // A captured row's later server ACK (or refusal) comes from the queue, never from this form.
    fun captureOf(row: DayRowDraft) = row.key?.let { k -> captures.firstOrNull { it.idempotencyKey == k && it.kind == "measurement" } }
    fun isConfirmed(row: DayRowDraft) = writeFor(row.id).phase == WritePhase.CONFIRMED || captureOf(row)?.confirmedId != null
    fun isQueued(row: DayRowDraft) = !isConfirmed(row) && writeFor(row.id).phase == WritePhase.QUEUED && captureOf(row)?.failureStatus == null
    fun needsReview(row: DayRowDraft) = !isConfirmed(row) && (writeFor(row.id).phase == WritePhase.PARKED ||
        (writeFor(row.id).phase == WritePhase.QUEUED && captureOf(row)?.failureStatus != null))
    fun handedOff(row: DayRowDraft) = writeFor(row.id).phase in setOf(WritePhase.CONFIRMED, WritePhase.QUEUED)
    val started = running || rows.any { it.key != null }
    // Refused rows were not stored, and closing drops them.
    val refused = rows.any { writeFor(it.id).snapshot != null && !writeFor(it.id).unconfirmed && !handedOff(it) }
    // Beside refused rows, saved ones and ones that need review are a reason to check the saved history too.
    val unresolved = running || rows.any { writeFor(it.id).unconfirmed || needsReview(it) } || (refused && rows.any(::handedOff))
    var discardingFor by remember(owner) { mutableStateOf<String?>(null) }
    fun prompt(row: DayRowDraft): String? {
        val v = parseNumber(row.value)?.takeIf { it.isFinite() }
        val v2 = if (paired) parseNumber(row.value2)?.takeIf { it.isFinite() } else null
        val at = dayRowInstant(row, date, zone) ?: clock.wallMs()
        return measurementSoftPrompt(metric, v, v2, unit, prev, at, row.value)
    }
    fun bodyFor(row: DayRowDraft): MeasurementCreate = MeasurementCreate(
        member_id = memberId, metric_type = metric, custom_metric = customMetric?.trim()?.takeIf { metric == "other" },
        value = parseNumber(row.value)!!, value2 = if (paired) parseNumber(row.value2) else null,
        unit = unit.trim().ifBlank { null },
        measured_at = java.time.Instant.ofEpochMilli(dayRowInstant(row, date, zone)!!).toString(),
        source = "manual", notes = row.notes.trim().ifBlank { null },
    )
    fun acknowledgedRow(id: String): (QuickLogOutcome) -> Unit = { onReadingSaved() }
    // Recreated after rotation or process restart: an already durable capture is handed back to
    // its row without enqueueing it again.
    LaunchedEffect(captures, writes.size) {
        for (row in rows) {
            val w = writes[row.id] ?: continue
            val attempt = w.snapshot ?: continue
            val captured = captures.firstOrNull { it.idempotencyKey == attempt.key && it.bodyJson == attempt.bodyJson } ?: continue
            w.reconcileCaptured(attempt, if (captured.confirmedId != null) QuickLogOutcome.SYNCED else QuickLogOutcome.CAPTURED, acknowledgedRow(row.id))
        }
    }
    val runDay: () -> Unit = run@{
        if (running) return@run // a second tap while a row is on the wire sends nothing
        if (metric == "other" && customMetric.isNullOrBlank()) { errors = mapOf("" to "Enter a measurement name."); return@run }
        val now = clock.wallMs()
        val found = mutableMapOf<String, String>()
        var asked = false
        val acked = mutableSetOf<String>()
        for (row in rows) {
            val w = writeFor(row.id)
            if (handedOff(row) || w.editsLocked) continue // a frozen attempt keeps its bytes and key
            dayRowError(row, date, metric, unit, paired, zone, now)?.let { found[row.id] = it; continue }
            if (prompt(row) != null && !row.softAck) { acked += row.id; asked = true }
        }
        errors = found
        if (found.isNotEmpty()) return@run
        if (asked) { rows = rows.map { if (it.id in acked) it.copy(softAck = true) else it }; return@run }
        running = true
        scope.launch {
            try {
                for (row in rows.toList()) {
                    val w = writeFor(row.id)
                    if (handedOff(row)) continue // confirmed or durably queued: never resent
                    // A row awaiting history review (spent key, expired attempt) is skipped, never
                    // resent and never a wall for the rows after it. TWIN: web/iOS day sheets.
                    if (writeFor(row.id).phase == WritePhase.PARKED) continue
                    val existing = w.snapshot
                    val attempt = when {
                        existing != null && !w.editsLocked -> existing.copy(bodyJson = gson.toJson(bodyFor(row)))
                        existing != null -> existing
                        else -> {
                            // A fresh key for this row's first send; equal rows still get their own.
                            val key = java.util.UUID.randomUUID().toString()
                            rows = rows.map { if (it.id == row.id) it.copy(key = key) else it }
                            WriteSnapshot(owner, gson.toJson(bodyFor(row)), key, clock.wallMs())
                        }
                    }
                    // The same ordinary keyed create as the single form (never /measurements/batch).
                    w.runKeyed(attempt, write = { frozen ->
                        // Never re-arm a refused/parked capture by re-enqueueing it.
                        val captured = queue?.let {
                            kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
                                measurementCaptureOutcome(frozen, it.projectionSnapshot())
                            }
                        }
                        captured ?: kotlinx.coroutines.withContext(com.dossiermd.data.offline.CaptureIdentity(
                            frozen.key, capturedAtEpochMs = frozen.capturedAtEpochMs, ownerGeneration = frozen.owner.epoch,
                            frozenBodyJson = frozen.bodyJson, userId = frozen.owner.userId, familyId = frozen.owner.familyId, endpoint = frozen.owner.endpoint,
                        )) {
                            repo.logMeasurement(frozen.owner.familyId, gson.fromJson(frozen.bodyJson, MeasurementCreate::class.java),
                                confirmOffline = false, frozenBodyJson = frozen.bodyJson, idempotencyKey = frozen.key)
                        }
                    }, acknowledgedRow(row.id))
                    w.awaitFlight()
                    // CAPTURED is enough to hand the next row to the queue's FIFO; a row that now needs
                    // review is passed; anything else (unknown, 5xx, 429, 422) stops here.
                    if (w.phase != WritePhase.CONFIRMED && w.phase != WritePhase.QUEUED && w.phase != WritePhase.PARKED) break
                }
            } finally { running = false }
        }
    }
    val confirmed = rows.count(::isConfirmed)
    val queued = rows.count(::isQueued)
    val review = rows.count(::needsReview)
    val allHandedOff = rows.all(::handedOff)
    FormLeaveConfirmation(leaving != null, onKeep = { leaving = null }, onLeave = {
        val to = leaving; leaving = null; if (to == "") onDismiss() else to?.let(onImport)
    })
    discardingFor?.let { route ->
        com.dossiermd.ui.design.DiscardEntryDialog(onDiscard = { discardingFor = null; onImport(route) }, onKeep = { discardingFor = null })
    }
    EntryPage(
        title = { Text("Enter several readings") },
        onDismiss = { if (unresolved) leaving = "" else onDismiss() },
        busy = running,
        dirty = refused && !unresolved,
        person = { Text(memberName.substringBefore(" ").ifBlank { "Person" }) },
        footer = {
            if (started) Text(measurementDaySummary(rows.size, confirmed, queued, review),
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
            OutlinedButton(enabled = !started && rows.size < MAX_DAY_READINGS, modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                onClick = { rows = rows + DayRowDraft(java.util.UUID.randomUUID().toString()) }) { Text("Add row") }
            if (allHandedOff) Button(modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp), onClick = onDone) { Text("Done") }
            else Button(enabled = !running, modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp), onClick = runDay) {
                Text(if (rows.any { it.softAck && !handedOff(it) }) "Save readings anyway" else "Save readings")
            }
            TextButton(enabled = !started, modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp), onClick = onSingle) { Text("Enter one reading") }
            // The importer is reachable offline too; uploading itself needs a connection.
            if (importRoute != null) TextButton(modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                onClick = { if (unresolved) leaving = importRoute else if (refused) discardingFor = importRoute else onImport(importRoute) }) { Text("Import readings from a file") }
            else MutedText(IMPORT_UNAVAILABLE)
        },
    ) {
        Text(prettyMetric(metric, customMetric) + if (unit.isNotBlank()) " · $unit" else "",
            style = MaterialTheme.typography.titleMedium, modifier = Modifier.semantics { heading() })
        DateField("Date", date, maxDate = java.time.LocalDate.now(zone).toString(), enabled = !started) { if (it.isNotBlank()) date = it }
        errors[""]?.let { WriteError(it) }
        MutedText(DECIMAL_HINT)
        rows.forEachIndexed { index, row ->
            val w = writeFor(row.id)
            val locked = running || handedOff(row) || w.editsLocked
            val options = measurementTimeOptions(date, row.time, zone)
            OutlinedCard(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Reading ${index + 1}", style = MaterialTheme.typography.titleSmall, modifier = Modifier.semantics { heading() })
                    when {
                        isConfirmed(row) -> Text("Saved")
                        isQueued(row) -> Text(READING_SAVED_ON_DEVICE)
                        needsReview(row) -> Text("Needs review")
                    }
                    TimeField("Time", row.time, enabled = !locked) { t -> update(row.id) { it.copy(time = t, offsetAt = null, softAck = false) } }
                    if (options.size == 2) {
                        SectionLabel("Time offset")
                        com.dossiermd.ui.design.SegmentedControl(options.map { it.instantMs.toString() to "${fmtTime(it.time)} ${utcOffsetLabel(it.offsetMinutes)}" },
                            row.offsetAt?.toString().orEmpty(), onSelect = { sel -> if (!locked) update(row.id) { it.copy(offsetAt = sel.toLong()) } })
                    }
                    val label = if (paired) "Systolic" else prettyMetric(metric, customMetric)
                    DecimalField(row.value, label, { raw, _ -> if (measurementValueAllowed(metric, raw)) update(row.id) { it.copy(value = raw, softAck = false) } },
                        enabled = !locked, modifier = Modifier.fillMaxWidth())
                    if (paired) DecimalField(row.value2, "Diastolic", { raw, _ -> if (measurementValueAllowed(metric, raw)) update(row.id) { it.copy(value2 = raw, softAck = false) } },
                        enabled = !locked, modifier = Modifier.fillMaxWidth())
                    OutlinedTextField(row.notes, { n -> update(row.id) { it.copy(notes = n) } }, enabled = !locked,
                        label = { Text("Notes (optional)") }, modifier = Modifier.fillMaxWidth())
                    errors[row.id]?.let { Text(it, color = MaterialTheme.colorScheme.error, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite }) }
                    if (row.softAck && !handedOff(row)) prompt(row)?.let {
                        Text(it, color = MaterialTheme.colorScheme.tertiary, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                    }
                    // A row the queue now owns is excluded from form Retry (Retry sync lives in the shell).
                    if (!handedOff(row)) FormActionMessage(w.error,
                        onRetry = if (w.canRetry) runDay else null, retryEnabled = !running, failureRevision = w.failureRevision)
                    if (row.key == null && rows.size > 1 && !started) TextButton(modifier = Modifier.heightIn(min = 48.dp),
                        onClick = { rows = rows.filter { it.id != row.id }; writes.remove(row.id) }) { Text("Remove reading ${index + 1}") }
                }
            }
        }
    }
}
