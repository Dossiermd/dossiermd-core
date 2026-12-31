package com.dossiermd.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.Saver
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.activity.compose.BackHandler
import com.dossiermd.data.AppGson
import com.dossiermd.data.MeasurementCreate
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.MeasurementUpdate
import com.dossiermd.data.MemberDto
import com.dossiermd.ui.design.DropdownMenu
import com.dossiermd.ui.design.EntryPage
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.ReadFact
import com.dossiermd.ui.design.readFact
import com.dossiermd.ui.design.SegmentedControl
import com.dossiermd.ui.theme.Tone
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.error
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.semantics.contentDescription
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.design.WriteError
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.LocalTime
import java.time.ZoneId

internal fun measurementCaptureOutcome(attempt: WriteSnapshot, writes: List<com.dossiermd.data.offline.OfflineQueue.PendingWrite>): com.dossiermd.data.QuickLogOutcome? {
    val captured = writes.firstOrNull {
        it.idempotencyKey == attempt.key && it.familyId == attempt.owner.familyId &&
            it.kind == "measurement" && it.pathSuffix == attempt.owner.endpoint &&
            it.method == "POST" && it.bodyJson == attempt.bodyJson
    } ?: return null
    return if (captured.confirmedId != null) com.dossiermd.data.QuickLogOutcome.SYNCED else com.dossiermd.data.QuickLogOutcome.CAPTURED
}

@Composable
fun AddMeasurementDialog(
    memberId: String,
    onDismiss: () -> Unit,
    onSave: (MeasurementCreate) -> Unit,
    defaultMetric: String = METRIC_OPTIONS.first().first,
    // When set (e.g. opened from a "log <metric>" reminder), the metric is fixed:
    // the picker is hidden so you can only log the metric the reminder asked for.
    lockedMetric: String? = null,
    // Pre-filled custom-series name (metric "other") — e.g. from a reminder deep-link.
    defaultCustom: String = "",
    saving: Boolean = false,
    error: String? = null,
    memberName: String? = null,
    memberOptions: List<MemberDto> = emptyList(),
    onMemberChange: ((String) -> Unit)? = null,
    unitName: String? = null,
    repo: com.dossiermd.data.DossierMDRepository? = null,
    familyId: String? = null,
    initialCapturedAt: java.time.Instant = java.time.Instant.now(),
    /**
     * Edit mode: the stored reading being corrected. Its series is fixed (changing the metric would
     * move the row to another series), every field prefills — including the taken date/time, which
     * a delete-and-re-enter was previously the only way to correct — and the caller maps the
     * returned [MeasurementCreate] onto a `MeasurementUpdate`.
     */
    editing: MeasurementOut? = null,
    /** Edit mode only: a visible path to the same delete the row's swipe action reaches, so
     *  removing a reading is never reachable only by swiping. */
    onDelete: (() -> Unit)? = null,
    // Account country — drives the blood-glucose default unit (mg/dL vs mmol/L).
    country: String? = null,
    // The person's existing custom series names ([customMetricNames]), offered as chips under
    // "Other" so a reading joins its series instead of starting a near-duplicate. Empty = the page
    // reads them itself, and only once "Other" is picked (needs [repo] + [familyId]).
    customSuggestions: List<String> = emptyList(),
    // TWIN: iOS PersonScreen.swift AddMeasurementDialog ↔ web/src/components/AddMeasurementDialog.tsx.
    // Create launchers share this adapter; PATCH keeps onSave.
    userId: String? = null,
    onCreated: (() -> Unit)? = null,
    /** Open on one reading or on the bounded day sheet ("Enter several readings"). */
    initialMode: MeasurementEntryMode = MeasurementEntryMode.SINGLE,
    /** The unit the launching chart shows: a string wins over the remembered unit ("" = unitless);
     *  null keeps the remembered/account default. Applied only when the draft is first created. */
    initialUnit: String? = null,
    /** A notification after EACH acknowledged reading, including a kept-open one. Never a request
     *  to close or navigate — only [onCreated] (an ordinary Save or Done) does that. */
    onReadingSaved: (() -> Unit)? = null,
    /** The file importer for this person and series when it is usable here (edit rights + the
     *  `integration_file_import` flag); null shows why it isn't in the day sheet. */
    importRoute: String? = null,
    onImport: (String) -> Unit = {},
    /** The account, for the units of the last readings shown in the measurement list. */
    me: com.dossiermd.data.Me? = null,
) {
    val context = androidx.compose.ui.platform.LocalContext.current
    val scope = rememberCoroutineScope()
    val owner = WriteOwner(repo?.let { formEpoch(it) }, userId.orEmpty(), familyId.orEmpty(), memberId, "measurements")
    // Scope saved-instance slots too: restored rememberSaveable inputs are not compared.
    key(userId, owner.epoch, familyId, editing?.id) {
    val liveOwner by rememberUpdatedState(owner)
    val liveCreated by rememberUpdatedState(onCreated)
    val queue = repo?.offlineQueue()
    val clock = queue?.retryClock ?: com.dossiermd.data.offline.RetryClock.SYSTEM
    fun newWriteState() = FormWriteState(scope, retryClock = clock, isCurrent = { submitted ->
            liveOwner == submitted && repo?.tokens?.formEpoch?.value == submitted.epoch &&
                repo?.offlineQueue() === queue &&
                (repo?.offlineScope()?.let { it.first == submitted.userId && it.second == submitted.familyId } ?: true)
        })
    // TWIN: iOS AddMeasurementDialog keeps CreateSubmit and fields together in @State across
    // rotation. Android must save both; rememberSaveable inputs alone do not validate restoration.
    val keyed = rememberSaveable(repo, owner, saver = Saver(
        save = { state: FormWriteState -> state.saveAttempt() },
        restore = { encoded -> newWriteState().also { it.restoreAttempt(encoded) } },
    )) {
        newWriteState()
    }
    DisposableEffect(keyed) { onDispose { keyed.invalidate() } }
    val creates = editing == null && onCreated != null && repo != null && familyId != null
    val captures = if (creates) rememberPendingCaptures(repo!!, familyId!!, userId.orEmpty()) else CaptureRead(emptyList(), true)
    val displaySaving = saving || (creates && keyed.busy)
    val locked = displaySaving || (creates && keyed.editsLocked)
    val displayError = if (creates) keyed.error else error
    var leaving by remember(owner) { mutableStateOf(false) }
    var reviewed by remember(owner) { mutableStateOf(false) }
    val dismiss = {
        if (!displaySaving) {
            if (creates && (keyed.unconfirmed || keyed.phase == WritePhase.PARKED)) leaving = true
            else { if (creates) keyed.invalidate(); onDismiss() }
        }
    }
    BackHandler(enabled = creates && (displaySaving || keyed.snapshot != null)) { dismiss() }
    // An explicit header retarget keeps this form’s draft; a different routed owner resets it.
    val draftMemberId = if (onMemberChange == null) memberId else rememberSaveable(userId, owner.epoch, familyId, editing?.id) { memberId }
    // TWIN: iOS PersonScreen.swift AddMeasurementDialog @State. Scope the fields to the person
    // and record, never connectivity; a restored form keeps its originally captured instant.
    var metric by rememberSaveable(userId, owner.epoch, familyId, draftMemberId, editing?.id) { mutableStateOf(editing?.metric_type ?: lockedMetric ?: defaultMetric) }
    var customName by rememberSaveable(userId, owner.epoch, familyId, draftMemberId, editing?.id) { mutableStateOf(editing?.custom_metric ?: defaultCustom) }
    // The tile or list row chosen: a series key, where plain "other" is a new series still being named.
    val openedSeries = rememberSaveable(userId, owner.epoch, familyId, draftMemberId, editing?.id) { seriesKey(metric, customName.ifBlank { null }) }
    var pickedSeries by rememberSaveable(userId, owner.epoch, familyId, draftMemberId, editing?.id) { mutableStateOf(openedSeries) }
    var unit by rememberSaveable(userId, owner.epoch, familyId, draftMemberId, editing?.id) { mutableStateOf(if (editing != null) editing.unit.orEmpty() else initialUnit ?: rememberedUnit(context, metric, country)) }
    var mode by rememberSaveable(userId, owner.epoch, familyId, draftMemberId, editing?.id) { mutableStateOf(if (editing == null) initialMode else MeasurementEntryMode.SINGLE) }
    // "Save & add another": the disposition is frozen with the attempt, so a Retry or a
    // restored capture can never change what its acknowledgement does.
    var disposition by rememberSaveable(userId, owner.epoch, familyId, draftMemberId, editing?.id) { mutableStateOf(MeasurementSaveDisposition.CLOSE) }
    var savedNote by rememberSaveable(userId, owner.epoch, familyId, draftMemberId, editing?.id) { mutableStateOf<String?>(null) }
    // A kept-open save's next reading time: its exact instant while the shown date/time still say it.
    var generatedAt by rememberSaveable(userId, owner.epoch, familyId, draftMemberId, editing?.id) { mutableStateOf<Long?>(null) }
    var offsetAt by rememberSaveable(userId, owner.epoch, familyId, draftMemberId, editing?.id) { mutableStateOf<Long?>(null) }
    var value by rememberSaveable(userId, owner.epoch, familyId, draftMemberId, editing?.id) { mutableStateOf(editing?.let { formatDecimalInput(it.value) } ?: "") }
    var value2 by rememberSaveable(userId, owner.epoch, familyId, draftMemberId, editing?.id) { mutableStateOf(editing?.value2?.let { formatDecimalInput(it) } ?: "") }
    var notes by rememberSaveable(userId, owner.epoch, familyId, draftMemberId, editing?.id) { mutableStateOf(editing?.notes ?: "") }
    val capturedStamp = rememberSaveable(userId, owner.epoch, familyId, draftMemberId, editing?.id) {
        (editing?.let { java.time.Instant.ofEpochMilli(measuredMillis(it.measured_at)) } ?: initialCapturedAt).toString()
    }
    val capturedAt = java.time.Instant.parse(capturedStamp)
    val capturedNow = LocalDateTime.ofInstant(capturedAt, displayZone())
    var date by rememberSaveable(userId, owner.epoch, familyId, draftMemberId, editing?.id) { mutableStateOf(capturedNow.toLocalDate().toString()) }
    var time by rememberSaveable(userId, owner.epoch, familyId, draftMemberId, editing?.id) { mutableStateOf(capturedNow.toLocalTime().withSecond(0).withNano(0).toString()) }
    // A time the person picked is never changed; one that is this phone's clock may be put right.
    var typedTime by rememberSaveable(userId, owner.epoch, familyId, draftMemberId, editing?.id) { mutableStateOf(false) }
    // Nor one whose clock was changed while the form was open: how long that was is then not known.
    val clockAtOpen = rememberSaveable(userId, owner.epoch, familyId, draftMemberId, editing?.id) { clock.wallMs() - clock.monotonicMs() }
    fun takenNow() = !typedTime && kotlin.math.abs(clock.wallMs() - clock.monotonicMs() - clockAtOpen) <= com.dossiermd.data.offline.OfflineQueue.CLOCK_AGREEMENT_MS
    // A create reads its wall time strictly: a DST-gap time is refused and a repeated
    // hour asks which offset; an edit keeps its existing timestamp rules.
    val timeOptions = if (editing == null) measurementTimeOptions(date, time, displayZone()) else emptyList()
    val generated = generatedAt?.let { nextMeasurementTime(it, it, displayZone()) }?.takeIf { it.date == date && it.time == time }
    val createInstant = generated?.instantMs ?: when (timeOptions.size) {
        1 -> timeOptions[0].instantMs
        2 -> timeOptions.firstOrNull { it.instantMs == offsetAt }?.instantMs
        else -> null
    }
    val gapError = if (editing != null || generated != null) null
        else measurementTimeProblem(timeOptions.size, createInstant != null)
    val timestamp = if (editing != null && date == capturedNow.toLocalDate().toString() &&
        time == capturedNow.toLocalTime().withSecond(0).withNano(0).toString()) editing.measured_at
        else if (editing != null) readingTimestamp(date, time)
        else createInstant?.let { java.time.Instant.ofEpochMilli(it).toString() }
    // The server refuses a reading taken in the future. An edit that leaves the stored time alone is
    // not a new claim about when it was taken. The wait lifts the refusal once that time arrives.
    val takenMs = timestamp?.takeIf { it != editing?.measured_at }?.let(::measuredMillis)
    var nowMs by remember(takenMs) { mutableLongStateOf(clock.wallMs()) }
    LaunchedEffect(takenMs) {
        if (takenMs == null || takenMs <= nowMs) return@LaunchedEffect
        // Short steps, because a delay does not count the time a phone spends asleep.
        while (takenMs > clock.wallMs()) kotlinx.coroutines.delay((takenMs - clock.wallMs()).coerceIn(1L, 1_000L))
        nowMs = clock.wallMs()
    }
    val futureError = if (takenMs != null && takenMs > nowMs) MEASUREMENT_FUTURE_TIME else null
    val liveSaved by rememberUpdatedState(onReadingSaved)
    var focusTick by remember { mutableIntStateOf(0) }
    // The ONE acknowledgement: CLOSE hands back to the host; ANOTHER keeps person, series and unit,
    // clears the reading and advances its instant one minute (never past now). A durable capture
    // advances the same way but says it is waiting to sync; its later ACK changes nothing here.
    fun acknowledged(chosen: MeasurementSaveDisposition, attempt: WriteSnapshot): (com.dossiermd.data.QuickLogOutcome) -> Unit = { outcome ->
        if (chosen == MeasurementSaveDisposition.ANOTHER) {
            val savedAt = runCatching {
                measuredMillis(AppGson.fromJson(attempt.bodyJson, MeasurementCreate::class.java).measured_at!!)
            }.getOrDefault(clock.wallMs())
            val next = nextMeasurementTime(savedAt, clock.wallMs(), displayZone())
            disposition = MeasurementSaveDisposition.CLOSE
            value = ""; value2 = ""; notes = ""
            date = next.date; time = next.time; generatedAt = next.instantMs
            savedNote = if (outcome == com.dossiermd.data.QuickLogOutcome.SYNCED) READING_SAVED_NEXT else READING_SAVED_ON_DEVICE
            focusTick++
            liveSaved?.invoke()
        } else {
            liveSaved?.invoke()
            liveCreated?.invoke()
        }
    }
    // The one sender for Save and Retry: a Retry re-sends the retained attempt through this same
    // keyed runner, so a restored (rotated) editor never needs a separately bound sender.
    val send: (WriteSnapshot) -> Unit = { attempt ->
        keyed.runKeyed(attempt, write = { frozen ->
            // Retry may beat the observer or an old non-cancellable enqueue. Read under the queue's
            // existing lock before sending; never re-arm a refused/parked capture by re-enqueueing.
            val captured = queue?.let {
                kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
                    measurementCaptureOutcome(frozen, it.projectionSnapshot())
                }
            }
            captured ?: kotlinx.coroutines.withContext(com.dossiermd.data.offline.CaptureIdentity(
                frozen.key, capturedAtEpochMs = frozen.capturedAtEpochMs, ownerGeneration = frozen.owner.epoch,
                frozenBodyJson = frozen.bodyJson, userId = frozen.owner.userId, familyId = frozen.owner.familyId, endpoint = frozen.owner.endpoint,
            )) {
                repo!!.logMeasurement(frozen.owner.familyId,
                    AppGson.fromJson(frozen.bodyJson, MeasurementCreate::class.java),
                    confirmOffline = false, frozenBodyJson = frozen.bodyJson, idempotencyKey = frozen.key, takenNow = frozen.takenNow)
            }
        }, acknowledged(disposition, attempt))
    }
    LaunchedEffect(keyed, captures.writes, keyed.busy) {
        // (a recreated editor's restored attempt keeps its saved disposition)
        val attempt = keyed.snapshot ?: return@LaunchedEffect
        val outcome = measurementCaptureOutcome(attempt, captures.writes) ?: return@LaunchedEffect
        // Includes refused/parked captures: the existing shell receipt owns their review action.
        keyed.reconcileCaptured(attempt, outcome, acknowledged(disposition, attempt))
    }
    val save: (MeasurementCreate, MeasurementSaveDisposition) -> Unit = { body, chosen ->
        if (!locked) {
            if (!creates) onSave(body) else {
                val previous = keyed.snapshot
                if (previous == null) disposition = chosen
                savedNote = null
                send(WriteSnapshot(owner, AppGson.toJson(body),
                    previous?.key ?: java.util.UUID.randomUUID().toString(), previous?.capturedAtEpochMs ?: clock.wallMs(), takenNow = takenNow()))
            }
        }
    }
    val isBp = metric == "blood_pressure" || editing?.value2 != null
    // A reminder or an edit fixes the series; everything else may pick any metric.
    val metricLocked = lockedMetric != null || editing != null
    // "Other" = a free custom series (e.g. "Ketones") named by the user.
    val isOther = metric == "other"
    val reference = if (repo != null && familyId != null) {
        load(listOf(repo,familyId,"measurement-reference")) { repo.api.measurementReference() }.value?.getOrNull()
    } else null
    val registry = selectMeasurementRegistry(reference)
    val v = parseNumber(value)?.takeIf { it.isFinite() }
    val v2 = parseNumber(value2)?.takeIf { it.isFinite() }
    val allowNegativeValues = isOther
    val valid = v != null && (allowNegativeValues || v >= 0.0) &&
        (!isBp || (editing != null && value2.isBlank()) || (v2 != null && (allowNegativeValues || v2 >= 0.0))) && timestamp != null && futureError == null &&
        (!isOther || customName.isNotBlank())
    val updateValue: (String) -> Unit = { if (measurementValueAllowed(metric, it)) value = it }
    val updateValue2: (String) -> Unit = { if (measurementValueAllowed(metric, it)) value2 = it }
    val draftError = if (value.isNotEmpty() || value2.isNotEmpty()) measurementDraftError(metric, value, if (isBp) value2 else null, unit) else null
    val valueFocus = remember { FocusRequester() }
    // The series' own previous reading: its all-time newest (a limit alone lifts the
    // server's 90-day default), fetched only for the metrics the jump check covers and never when
    // correcting a stored reading (its own row would be the comparison). A failed fetch just means
    // no check — it never blocks Save.
    val prevLoad by load(listOf(listOf(repo, familyId, memberId, metric, editing?.id, "prev"), displayZone().id)) {
        if (repo == null || familyId == null || editing != null || !hasJumpRule(metric)) {
            emptyList()
        } else {
            repo.api.measurements(familyId, memberId, metric, limit = 1)
        }
    }
    // produceState keeps the PREVIOUS key's rows until the new ones land — previousReading
    // re-checks the series, or a just-switched metric is compared against the old one.
    val prev = if (editing != null) null else prevLoad?.getOrNull()?.let { previousReading(it, metric) }
    // A swapped blood pressure or a big jump / unit slip: a SOFT confirmation, shown as
    // the user types — the first Save acknowledges it, then "Save anyway" commits
    // ([softSaveLabel]). Unusual values precede swap and jump; edits have no jump baseline.
    val softPrompt = if (draftError != null) null else measurementSoftPrompt(
        metric, v, if (isBp) v2 else null, unit, prev,
        timestamp?.let(::measuredMillis) ?: System.currentTimeMillis(),
        value,
    )
    // Any edit that could change the answer asks again.
    var confirmedSoft by rememberSaveable(userId, owner.epoch, familyId, draftMemberId, editing?.id, value, value2, unit, metric, customName, date, time, memberId) { mutableStateOf(false) }
    // "Other" suggestions: the caller's, else the person's own custom series, read only once the
    // editable name field is showing (a locked series has none). A failed read shows no chips — it
    // never claims there are none.
    val suggestionsLoad = if (
        isOther && !metricLocked && customSuggestions.isEmpty() && repo != null && familyId != null
    ) {
        load(listOf(listOf(repo, familyId, memberId, "custom-suggestions"), displayZone().id)) {
            customMetricNames(repo.api.measurements(familyId, memberId, "other"))
        }.value
    } else {
        null
    }
    val suggestions = customSuggestions.ifEmpty {
        (suggestionsLoad.readFact() as? ReadFact.Known)?.value ?: customSuggestions
    }

    // What the person measured lately names the shortcut tiles. A failed read leaves the usual three.
    val recentReadings = if (!metricLocked && repo != null && familyId != null) {
        load(listOf(listOf(repo, familyId, memberId, "recent-series"), displayZone().id)) {
            repo.api.measurementIndex(familyId, memberId).readings
        }.value?.getOrDefault(emptyList())
    } else {
        emptyList()
    }
    fun selectSeries(series: String, name: String = readingSeriesCustom(series)) {
        if (locked || (series == pickedSeries && name == customName)) return
        pickedSeries = series
        metric = readingSeriesMetric(series)
        customName = name
        unit = if (metric != "other") rememberedUnit(context, metric, country)
            // A custom series keeps the unit it was last logged in.
            else recentReadings.orEmpty().filter { seriesKeyOf(it) == series }.maxByOrNull { measuredMillis(it.measured_at) }?.unit.orEmpty()
        value = ""
        value2 = ""
    }
    val metricPicker: @Composable () -> Unit = {
        MeasurementPicker(
            opened = openedSeries,
            picked = pickedSeries,
            readings = recentReadings,
            me = me,
            today = LocalDate.now(displayZone()),
            enabled = !locked,
            onPick = { selectSeries(it) },
            onCreate = { selectSeries("other", name = it) },
        )
    }
    val unitControls: @Composable () -> Unit = {
        MeasurementUnitField(metric, unit, { if (!locked) unit = it }, !locked, registry.registry,
            draftError?.takeIf { it.field == "unit" }?.message ?: displayError)
    }
    val customNameField: @Composable () -> Unit = {
        OutlinedTextField(
            value = customName,
            enabled = !locked,
            onValueChange = { if (!locked) customName = it },
            label = { Text("Measurement name") },
            placeholder = { Text("e.g. Ketones, Cravings, Mood (AM)") },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        if (suggestions.isNotEmpty()) {
            ChipRow(
                suggestions.map { it to customMetricLabel(it) },
                suggestions.firstOrNull { sameMetricName(it, customName) }.orEmpty(),
                enabled = !locked,
            ) { if (!locked) customName = it }
        }
        MutedText("Reuse the same name to build a series.")
    }

    LaunchedEffect(focusTick) { if (focusTick > 0) runCatching { valueFocus.requestFocus() } }
    // A typed time changes which instants it can name: drop a choice made for another time.
    LaunchedEffect(date, time) { if (generated == null && timeOptions.none { it.instantMs == offsetAt }) offsetAt = null }
    val submit: (MeasurementSaveDisposition) -> Unit = submit@{ chosen ->
        if (locked || !valid || draftError != null) return@submit
        // The first tap on a soft prompt only acknowledges it ([softSaveLabel]).
        if (softPrompt != null && !confirmedSoft) {
            confirmedSoft = true
            return@submit
        }
        if (metric != "other" && unit.isNotBlank()) rememberUnit(context, metric, unit)
        save(
            MeasurementCreate(
                member_id = memberId,
                metric_type = metric,
                custom_metric = if (isOther) customName.trim() else null,
                value = v!!,
                value2 = if (isBp) v2 else null,
                unit = unit.trim().ifBlank { null },
                measured_at = timestamp,
                source = "manual",
                notes = notes.trim().ifBlank { null },
            ),
            chosen,
        )
    }
    val saveAction: @Composable () -> Unit = {
        // Compose inside EntryPage's footer so this confirmation is its child. Keep editing
        // returns within the surviving page; it must not start a sibling replacement flow.
        FormLeaveConfirmation(leaving, onKeep = { leaving = false }, onLeave = { keyed.invalidate(); leaving = false; onDismiss() })
        FormActionMessage(if (creates) keyed.error else null,
            onRetry = if (creates && keyed.canRetry) { { keyed.snapshot?.let(send) } } else null,
            retryEnabled = !displaySaving, failureRevision = keyed.failureRevision)
        if (creates && keyed.phase == WritePhase.PARKED) TextButton(onClick = {
            keyed.clear(); reviewed = true
        }, modifier = Modifier.heightIn(min = 48.dp)) { Text("I've checked saved history") }
        if (reviewed) MutedText("Starting a new entry could create a duplicate if the earlier save completed.")
        if (softPrompt != null && confirmedSoft) {
            TextButton(enabled = !locked, onClick = { confirmedSoft = false; valueFocus.requestFocus() }) { Text("Go back") }
        }
            if (editing == null && generated == null && timeOptions.size == 2) {
                // The repeated hour of a clock change: nothing is chosen for the person.
                SectionLabel("Time offset")
                SegmentedControl(timeOptions.map { it.instantMs.toString() to "${fmtTime(it.time)} ${utcOffsetLabel(it.offsetMinutes)}" },
                    offsetAt?.toString().orEmpty(), onSelect = { if (!locked) offsetAt = it.toLong() })
            }
            if (gapError != null) WriteError(gapError)
            savedNote?.let { Text(it, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite }) }
            Button(
                modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                shape = androidx.compose.foundation.shape.RoundedCornerShape(12.dp),
                enabled = valid && draftError == null && !locked,
                onClick = { submit(MeasurementSaveDisposition.CLOSE) },
            ) {
                Text(
                    when {
                        displaySaving -> "Saving…"
                        // "Save anyway" only on the tap that commits; before it, the page's own label.
                        softPrompt != null && confirmedSoft -> softSaveLabel(softPrompt, confirmedSoft)
                        editing != null -> "Save changes"
                        else -> "Save reading"
                    },
                )
            }
            if (creates) FlowRow(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly) {
                // Keeps the person, series and unit for the next reading.
                TextButton(
                    enabled = valid && draftError == null && !locked,
                    modifier = Modifier.heightIn(min = 48.dp),
                    onClick = { submit(MeasurementSaveDisposition.ANOTHER) },
                ) { Text(if (softPrompt != null && confirmedSoft) "Save anyway & add another" else "Save & add another") }
                TextButton(
                    enabled = keyed.snapshot == null && !displaySaving,
                    modifier = Modifier.heightIn(min = 48.dp),
                    onClick = { mode = MeasurementEntryMode.DAY },
                ) { Text("Enter several readings") }
            }
    }
    // One presentation for one concept: the route-hosted page. A custom-series reminder names its
    // own series ("Log Ketones"), matching web's LogMeasurementPage title.
    val title = when {
        editing != null -> "Edit reading"
        lockedMetric == "other" && customName.isNotBlank() -> "Log ${prettyMetric("other", customName)}"
        else -> "Log a reading"
    }
    if (creates && mode == MeasurementEntryMode.DAY) {
        MeasurementDaySheet(
            scope = scope, owner = owner, newWriteState = ::newWriteState, repo = repo!!, queue = queue,
            captures = captures.writes, clock = clock, memberId = memberId, memberName = memberName.orEmpty(),
            metric = metric, customMetric = if (isOther) customName.ifBlank { null } else null, unit = unit,
            initialDate = date, prev = prev, importRoute = importRoute, onImport = onImport,
            onDismiss = onDismiss, onDone = { liveCreated?.invoke() }, onReadingSaved = { liveSaved?.invoke() },
            onSingle = { mode = MeasurementEntryMode.SINGLE },
        )
    } else ManualReadingPage(
            title = title,
            memberId = memberId,
            memberName = memberName.orEmpty(),
            memberOptions = memberOptions,
            onMemberChange = if (locked) null else onMemberChange,
            saving = displaySaving,
            editsLocked = locked,
            refused = creates && keyed.snapshot != null && !keyed.unconfirmed && keyed.phase != WritePhase.PARKED,
            error = draftError?.message ?: displayError,
            errorInFooter = creates && draftError == null,
            fieldError = draftError,
            valueFocus = valueFocus,
            paired = isBp,
            metric = metric,
            customMetric = if (isOther) customName.ifBlank { null } else null,
            metricLocked = metricLocked,
            metricPicker = {
                metricPicker()
                if (pickedSeries == "other") customNameField()
            },
            unitControls = unitControls,
            value = value,
            onValueChange = { if (!locked) updateValue(it) },
            value2 = value2,
            onValue2Change = { if (!locked) updateValue2(it) },
            unit = normaliseMeasurementUnit(metric, unit) ?: unit,
            date = date,
            onDateChange = { if (!locked) { date = it; typedTime = true } },
            time = time,
            onTimeChange = { if (!locked) { time = it; typedTime = true } },
            resolvedTimestamp = timestamp ?: capturedAt.toString(),
            lastDay = { todayAt(clock.wallMs(), DateFormatPrefs.context) },
            takenError = futureError,
            notes = notes,
            onNotesChange = { if (!locked) notes = it },
            repo = repo,
            familyId = familyId,
            capturedAt = capturedAt,
            today = capturedNow.toLocalDate(),
            unitName = unitName,
            onDismiss = dismiss,
            saveAction = saveAction,
            onDelete = if (editing != null) onDelete else null,
            softPrompt = if (locked) null else softPrompt,
            // Single-entry CREATE only (never an edit, never the day sheet);
            // locked with the rest of the form while the reading's save is pending.
            offerRange = if (creates) CaptureRangeOffer(memberId, memberName.orEmpty(), enabled = !locked) else null,
        )
    }
}

@Composable
private fun ManualReadingPage(
    title: String,
    memberId: String,
    memberName: String,
    memberOptions: List<MemberDto>,
    onMemberChange: ((String) -> Unit)?,
    saving: Boolean,
    editsLocked: Boolean,
    /** DossierMD refused this reading: it was not stored, and closing drops it. */
    refused: Boolean,
    error: String?,
    errorInFooter: Boolean,
    fieldError: MeasurementEntryError?,
    valueFocus: FocusRequester,
    paired: Boolean,
    metric: String,
    customMetric: String?,
    metricLocked: Boolean,
    /** The measurement tiles and, for a new custom series, its name field. */
    metricPicker: @Composable () -> Unit,
    /** Unit chips + custom-unit field, collapsed under "Unit options". */
    unitControls: @Composable () -> Unit,
    value: String,
    onValueChange: (String) -> Unit,
    value2: String,
    onValue2Change: (String) -> Unit,
    unit: String,
    date: String,
    onDateChange: (String) -> Unit,
    time: String,
    onTimeChange: (String) -> Unit,
    resolvedTimestamp: String,
    /** Today in the account zone, the last day a reading can be taken on. Read when the Taken dialog
     *  is shown, so a form left open past midnight offers the new day. */
    lastDay: () -> String,
    /** Why the taken date and time are refused, shown beside them, or null. */
    takenError: String?,
    notes: String,
    onNotesChange: (String) -> Unit,
    repo: com.dossiermd.data.DossierMDRepository?,
    familyId: String?,
    capturedAt: java.time.Instant,
    today: LocalDate,
    unitName: String?,
    onDismiss: () -> Unit,
    saveAction: @Composable () -> Unit,
    onDelete: (() -> Unit)? = null,
    /** The soft confirmation ([measurementSoftPrompt]) shown as the user types, or null. */
    softPrompt: String? = null,
    /** The person a "Choose a range" offer saves for, when the capture line may offer one. */
    offerRange: CaptureRangeOffer? = null,
) {
    var memberMenuOpen by remember { mutableStateOf(false) }
    var takenOpen by rememberSaveable(familyId, memberId) { mutableStateOf(false) }
    var noteOpen by rememberSaveable(familyId, memberId) { mutableStateOf(false) }
    val largeText = androidx.compose.ui.platform.LocalDensity.current.fontScale > 1.3f
    val shortName = memberName.substringBefore(" ").ifBlank { "Person" }
    val switchableMembers = memberOptions.filter { it.id != memberId }
    val takenProblem: @Composable () -> Unit = {
        takenError?.let {
            WriteError(it)
        }
    }

    EntryPage(
        title = { Text(title) },
        onDismiss = onDismiss,
        busy = saving,
        dirty = refused,
        person = {
            Box {
                val canSwitch = !editsLocked && switchableMembers.isNotEmpty() && onMemberChange != null
                TextButton(
                    enabled = canSwitch,
                    onClick = { memberMenuOpen = true },
                    modifier = Modifier.semantics {
                        contentDescription = if (canSwitch) "Person: ${memberName.ifBlank { shortName }}. Switch person" else memberName.ifBlank { shortName }
                    },
                ) {
                    Text(shortName + if (switchableMembers.isNotEmpty()) " ▾" else "")
                }
                DropdownMenu(
                    expanded = memberMenuOpen,
                    onDismissRequest = { memberMenuOpen = false },
                ) {
                    memberOptions.sortedBy { it.is_deceased }.forEach { member ->
                        DropdownMenuItem(
                            text = { Text(personLabel(member.display_name, member.is_deceased)) },
                            onClick = {
                                memberMenuOpen = false
                                if (member.id != memberId) onMemberChange?.invoke(member.id)
                            },
                        )
                    }
                }
            }
        },
        footer = {
            saveAction()
            onDelete?.let {
                TextButton(
                    enabled = !editsLocked,
                    onClick = it,
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("Delete reading", color = MaterialTheme.colorScheme.error) }
            }
            Text(
                "Encrypted on save · visible to co-members of ${unitName?.removeSuffix(" household")?.let { "$it family" } ?: "this family"}",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                textAlign = TextAlign.Center,
            )
        },
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            DeceasedNotice(memberOptions.find { it.id == memberId })
            if (metricLocked) {
                SectionLabel("Metric")
                Text(prettyMetric(metric, customMetric), style = MaterialTheme.typography.titleMedium)
            } else {
                metricPicker()
            }
        }
        if (!errorInFooter) error?.let { WriteError(it) }
        Card(
            modifier = Modifier.fillMaxWidth(),
            shape = androidx.compose.foundation.shape.RoundedCornerShape(16.dp),
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.background),
            elevation = CardDefaults.cardElevation(defaultElevation = 0.dp),
        ) {
            Column(
                Modifier.fillMaxWidth().padding(20.dp),
                verticalArrangement = Arrangement.spacedBy(14.dp),
            ) {
                if (paired) {
                    if (largeText) {
                        Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                            ManualBpValue("Systolic", value, !editsLocked, onValueChange, Modifier.fillMaxWidth(), valueFocus, fieldError?.takeIf { it.field == "value" }?.message ?: error)
                            ManualBpStepper("Systolic", value, !editsLocked, onValueChange, Modifier.fillMaxWidth())
                            ManualBpValue("Diastolic", value2, !editsLocked, onValue2Change, Modifier.fillMaxWidth(), fieldError = fieldError?.takeIf { it.field == "value2" }?.message ?: error)
                            ManualBpStepper("Diastolic", value2, !editsLocked, onValue2Change, Modifier.fillMaxWidth())
                            if (unit.isNotBlank()) {
                                Text(unit, Modifier.align(Alignment.CenterHorizontally), style = MaterialTheme.typography.labelMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                        }
                    } else {
                        Row(
                            Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.Bottom,
                            horizontalArrangement = Arrangement.Center,
                        ) {
                            ManualBpValue("Systolic", value, !editsLocked, onValueChange, Modifier.weight(1f), valueFocus, fieldError?.takeIf { it.field == "value" }?.message ?: error)
                            Text(
                                "/",
                                style = MaterialTheme.typography.headlineLarge,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.padding(bottom = 3.dp),
                            )
                            ManualBpValue("Diastolic", value2, !editsLocked, onValue2Change, Modifier.weight(1f), fieldError = fieldError?.takeIf { it.field == "value2" }?.message ?: error)
                            Text(
                                unit,
                                style = MaterialTheme.typography.labelMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.padding(start = 4.dp, bottom = 7.dp),
                            )
                        }
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                            ManualBpStepper("Systolic", value, !editsLocked, onValueChange, Modifier.weight(1f))
                            ManualBpStepper("Diastolic", value2, !editsLocked, onValue2Change, Modifier.weight(1f))
                        }
                    }
                    if (repo != null && familyId != null) {
                        ManualBpBandContext(
                            repo = repo,
                            familyId = familyId,
                            memberId = memberId,
                            memberName = memberName,
                            unit = unit,
                            value = parseNumber(value)?.takeIf { it.isFinite() },
                            value2 = parseNumber(value2)?.takeIf { it.isFinite() },
                            capturedAt = capturedAt,
                            measuredAt = resolvedTimestamp,
                            offerRange = offerRange,
                        )
                    }
                } else {
                    Row(
                        Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.Bottom,
                        horizontalArrangement = Arrangement.Center,
                    ) {
                        ManualBpValue(
                            "Value",
                            value,
                            !editsLocked,
                            onValueChange,
                            // As wide as the number, so the unit stands beside it.
                            Modifier.weight(1f, fill = false).width(heroValueWidth(value)),
                            valueFocus,
                            fieldError?.takeIf { it.field == "value" }?.message ?: error,
                            name = prettyMetric(metric, customMetric),
                        )
                        if (unit.isNotBlank()) Text(
                            unit,
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.padding(start = 6.dp, bottom = 7.dp),
                        )
                    }
                    ManualBpStepper(
                        prettyMetric(metric, customMetric),
                        value,
                        !editsLocked,
                        onValueChange,
                        Modifier.fillMaxWidth(),
                        allowNegative = metric == "other",
                        showLabel = false,
                    )
                    if (repo != null && familyId != null) {
                        // The draft's own value against the delivered policy of this
                        // person, series and proposed date. Informational; Save never waits.
                        val entered = parseNumber(value)?.takeIf { it.isFinite() }
                        CaptureRangeContext(
                            repo,
                            familyId,
                            entered?.takeIf { metric != "other" || !customMetric.isNullOrBlank() }?.let {
                                CaptureDraft(memberId, metric, customMetric?.trim()?.takeIf { metric == "other" },
                                    unit.ifBlank { null }, resolvedTimestamp, it, null)
                            },
                            offerRange,
                        )
                    }
                }
                if (error != DECIMAL_HINT) Text(DECIMAL_HINT, style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.clearAndSetSemantics {})
            }
        }
        // Right under the value it is about — "Did you mean 181 lb?", or a swapped pair — and
        // announced as it appears (web's role=status). The unit options it may point to are below.
        softPrompt?.let {
            Text(
                it,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.tertiary,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
            )
        }
        Card(
            modifier = Modifier.fillMaxWidth(),
            shape = androidx.compose.foundation.shape.RoundedCornerShape(16.dp),
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
            border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
            elevation = CardDefaults.cardElevation(defaultElevation = 0.dp),
        ) {
            Column(Modifier.padding(horizontal = 16.dp, vertical = 4.dp)) {
                ManualReadingSummaryRow(
                    title = "Taken",
                    trailing = manualTakenLabel(date, time, today) + " ▾",
                    enabled = !editsLocked,
                    onClick = { takenOpen = true },
                )
                if (!takenOpen) takenProblem()
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                ManualReadingSummaryRow(
                    title = "Note",
                    trailing = notes.ifBlank { "Optional" },
                    enabled = !editsLocked,
                    onClick = { noteOpen = true },
                )
            }
        }
        // A reading arriving in lb from a scale must be loggable in lb: the remembered unit is a
        // default, never the only choice the editor offers.
        ExpandSection("Unit options") { unitControls() }
    }

    if (takenOpen) {
        var draftDate by remember(date, time) { mutableStateOf(date) }
        var draftTime by remember(date, time) { mutableStateOf(time) }
        FormDialog(
            onDismissRequest = { takenOpen = false },
            title = { Text("Taken") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    // The picker answers blank for a typed day it refuses; keep the day already chosen.
                    DateField("Taken date", draftDate, maxDate = lastDay()) { if (it.isNotBlank()) draftDate = it }
                    TimeField("Taken time", draftTime, onChange = { draftTime = it })
                    takenProblem()
                }
            },
            confirmButton = {
                TextButton(onClick = {
                    if (draftDate != date) onDateChange(draftDate)
                    if (draftTime != time) onTimeChange(draftTime)
                    takenOpen = false
                }) { Text("Done") }
            },
            dismissButton = {
                TextButton(onClick = { takenOpen = false }) { Text("Cancel") }
            },
        )
    }
    if (noteOpen) {
        FormDialog(
            onDismissRequest = { noteOpen = false },
            title = { Text("Note") },
            text = {
                OutlinedTextField(
                    value = notes,
                    onValueChange = onNotesChange,
                    label = { Text("Optional note") },
                    modifier = Modifier.fillMaxWidth(),
                )
            },
            confirmButton = {
                TextButton(onClick = { noteOpen = false }) { Text("Done") }
            },
            dismissButton = {
                TextButton(onClick = {
                    onNotesChange("")
                    noteOpen = false
                }) { Text("Clear") }
            },
        )
    }
}

@Composable
private fun ManualBpValue(
    label: String,
    value: String,
    enabled: Boolean,
    onValueChange: (String) -> Unit,
    modifier: Modifier = Modifier,
    focus: FocusRequester? = null,
    fieldError: String? = null,
    /** What a screen reader calls the field, when the metric is already named above it. */
    name: String = label,
) {
    DecimalField(value = value, label = label, enabled = enabled, modifier = modifier,
        placeholder = "Tap to enter",
        hero = true, showHint = false,
        onChange = { raw, _ -> onValueChange(raw) },
        fieldModifier = Modifier.then(if (focus == null) Modifier else Modifier.focusRequester(focus)).semantics {
            contentDescription = "$name value"
            if (fieldError != null) error(fieldError) else stateDescription = DECIMAL_HINT
        })
}

@Composable
private fun ManualBpStepper(
    label: String,
    value: String,
    enabled: Boolean,
    onValueChange: (String) -> Unit,
    modifier: Modifier = Modifier,
    allowNegative: Boolean = false,
    /** Off where one metric is being logged: its name is already above the value. */
    showLabel: Boolean = true,
) {
    val canDecrease = enabled && (allowNegative || (parseNumber(value) ?: 0.0) > 0.0)
    Surface(
        modifier = modifier,
        shape = androidx.compose.foundation.shape.RoundedCornerShape(12.dp),
        color = MaterialTheme.colorScheme.surface,
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
    ) {
        Row(
            Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            IconButton(
                enabled = canDecrease,
                onClick = { onValueChange(steppedValue(value, -1L, allowNegative)) },
                modifier = Modifier.semantics { contentDescription = "Decrease $label" },
            ) { Text("−") }
            if (showLabel) Text(label.lowercase(), style = MaterialTheme.typography.labelMedium)
            IconButton(
                enabled = enabled,
                onClick = { onValueChange(steppedValue(value, 1L, allowNegative)) },
                modifier = Modifier.semantics { contentDescription = "Increase $label" },
            ) { Text("+") }
        }
    }
}
@Composable
private fun ManualBpBandContext(
    repo: com.dossiermd.data.DossierMDRepository,
    familyId: String,
    memberId: String,
    memberName: String,
    unit: String,
    value: Double?,
    value2: Double?,
    capturedAt: java.time.Instant,
    measuredAt: String,
    offerRange: CaptureRangeOffer? = null,
) {
    // The delivered server policy for this person and proposed date — never a local
    // override/default resolution. Unavailable says so and never blocks Save.
    val draft = value?.let { CaptureDraft(memberId, "blood_pressure", null, unit.ifBlank { null }, measuredAt, it, value2) }
    var reload by remember { mutableIntStateOf(0) }
    val policy = rememberCapturePolicy(repo, familyId, draft, reload)
    val history by load(listOf(listOf(repo, familyId, memberId, capturedAt, "manual-bp-history"), displayZone().id)) {
        // Known offline, no request is started (the sparkline simply has no history).
        if (OfflineState.shortCircuit) throw java.io.IOException("Recent readings are unavailable offline") else
        measurementRequestBounds(start = capturedAt.minusSeconds(30L * 24 * 60 * 60).toString(), end = capturedAt.toString(), tz = null).let { measurementBounds -> repo.rawApi.measurements(
            familyId,
            memberId = memberId,
            metricType = "blood_pressure",
            start = measurementBounds.start,
            end = measurementBounds.end,
            limit = 30, tz = measurementBounds.tz,
) }
    }
    val delivered = captureBand(policy, "blood_pressure", unit.ifBlank { null })
    val band = delivered?.second
    val low = band?.low
    val high = band?.high
    val low2 = band?.value2Low
    val high2 = band?.value2High
    if (draft == null) return
    // The pair's verdict: both values against the delivered band, high wins a split, a missing
    // partner is never Normal (captureStatus / classify_range).
    val status = captureStatus(draft, policy)
    // The offer row — or, once a band is delivered, the band and its verdict — is ONE polite live
    // region (the Box keeps one semantics node across the switch): saving a range from the offer
    // unmounts the focused "Choose a range" button, and TalkBack must still hear the verdict that
    // replaces it. No size modifiers, so the line lays out as it did unwrapped; the sparkline stays
    // outside it. TWIN: CaptureRangeContext ↔ web `aria-live` ↔ iOS announcement after a saved range.
    Box(if (offerRange != null) Modifier.semantics { liveRegion = LiveRegionMode.Polite } else Modifier) {
        if (delivered == null || low == null || high == null || low2 == null || high2 == null) {
            // No band of the person's own may offer "Choose a range" instead.
            CaptureRangeUnavailable(repo, familyId, draft, policy, offerRange) { reload++ }
        } else {
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    "${delivered.first.label} · ${fmtBand(low, high)} / ${fmtBand(low2, high2)}",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.weight(1f),
                )
                status?.let {
                    Text(
                        CAPTURE_LABELS.getValue(it),
                        style = MaterialTheme.typography.labelSmall,
                        fontWeight = FontWeight.SemiBold,
                        modifier = Modifier.padding(start = 10.dp),
                    )
                }
            }
        }
    }
    if (delivered == null || low == null || high == null || low2 == null || high2 == null) return
    val above = status == "high"
    val below = status == "low"
    val rows = history?.getOrNull()?.let {
        manualReadingHistory(it, memberId, "blood_pressure", unit, null, capturedAt)
    }.orEmpty()
    val points = rows.map(MeasurementOut::value) + listOfNotNull(value)
    if (points.size > 1) {
        HomeSparkline(
            values = points,
            tone = if (above || below) Tone.OCHRE else Tone.SAGE,
            band = low to high,
            modifier = Modifier.semantics {
                contentDescription = "Recent systolic readings against ${memberName.substringBefore(" ")}'s ${delivered.first.label.lowercase()}"
            },
        )
    }
}

private fun manualTakenLabel(date: String, time: String, today: LocalDate): String {
    val day = runCatching { LocalDate.parse(date) }.getOrNull()
    val dayLabel = if (day == today) "Today" else fmtDate(date)
    val timeLabel = fmtTime(time)
    return "$dayLabel, $timeLabel"
}

@Composable
private fun ManualReadingSummaryRow(
    title: String,
    trailing: String,
    enabled: Boolean,
    onClick: () -> Unit,
) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 48.dp).clickable(enabled = enabled, onClick = onClick),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text(title, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
        Text(
            trailing,
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            textAlign = TextAlign.End,
            modifier = Modifier.weight(1f),
        )
    }
}

/**
 * Correcting a stored reading uses the SAME page as logging one, in edit mode — one concept, one
 * form. It carries the taken date/time (a wrong timestamp used to need delete-and-re-enter), reads
 * commas as decimals like the add form, and keeps the row and a stated reason when the write fails.
 */
@Composable
fun EditMeasurementPage(
    repo: com.dossiermd.data.DossierMDRepository,
    familyId: String,
    reading: MeasurementOut,
    memberName: String? = null,
    onDelete: (() -> Unit)? = null,
    onDone: (changed: Boolean) -> Unit,
) {
    val write = rememberFormWrite(listOf(repo, familyId, reading.id, "edit-reading"))
    BackHandler(enabled = write.busy) {}
    AddMeasurementDialog(
        memberId = reading.member_id,
        onDismiss = { if (!write.busy) onDone(false) },
        onSave = { body ->
            write.run(
                "Couldn't save the change.",
                write = {
                    repo.api.updateMeasurement(
                        familyId,
                        reading.id,
                        MeasurementUpdate(
                            value = body.value,
                            value2 = body.value2.takeUnless { it == reading.value2 },
                            clearValue2 = reading.value2 != null && body.value2 == null,
                            unit = body.unit,
                            measured_at = body.measured_at,
                            // "" clears server-side; omitting keeps — we always send the text.
                            notes = body.notes ?: "",
                        ),
                    )
                },
                onSuccess = { onDone(true) },
            )
        },
        saving = write.busy,
        error = write.error,
        memberName = memberName,
        repo = repo,
        familyId = familyId,
        editing = reading,
        onDelete = onDelete,
    )
}

/** TWIN: iOS PersonScreen.swift readingTimestamp; the captured/editor clock, never Save-time now. */
internal fun readingTimestamp(date: String, time: String, zone: ZoneId = displayZone()): String? =
    runCatching { LocalDateTime.of(LocalDate.parse(date), LocalTime.parse(time)).atZone(zone).toInstant().toString() }.getOrNull()

/** The log dialog's soft confirmation, or null — a SOFT prompt, never a rejection: the first Save
 *  surfaces it, the second commits. A reversed blood pressure (diastolic ≥ systolic)
 *  first; else a big jump from [prev], the series' own previous reading ([bigJumpNote] —
 *  "Did you mean 181 lb?"). Unusual values precede swap and jump prompts.
 *  A blank [unit] means canonical. Twin: iOS `measurementSoftPrompt`, web
 *  AddMeasurementDialog `softPrompt`. */
internal fun measurementSoftPrompt(
    metric: String,
    v: Double?,
    v2: Double?,
    unit: String,
    prev: MeasurementOut?,
    atMs: Long,
    enteredText: String? = null,
): String? {
    if (v != null && measurementEntryRefusal(metric, v, v2, unit) != null) return null
    val swapped = metric == "blood_pressure" && v != null && v2 != null && looksSwapped(v, v2)
    // A reversed normal BP (e.g. 72/118) has a systolic below soft_min only because the fields were
    // swapped; check whether v2 would be a normal systolic so the user sees the swap hint.
    if (swapped && v2!! > v!! && unusualNote(metric, v2, unit) == null) return SWAP_PROMPT
    if (v != null) unusualNote(metric, v, unit, enteredText)?.let { return it }
    if (swapped) return SWAP_PROMPT
    if (v == null || prev == null) return null
    val checked=measurementForComputation(prev) ?: return null
    return bigJumpNote(
        metric, v, unit.trim().ifBlank { null }, checked.value, checked.unit, measuredMillis(prev.measured_at), atMs,
    )
}

/** The reversed-pair soft prompt, shared by the log and edit dialogs. Twin: iOS
 *  `swapPromptText`, web AddMeasurementDialog/EditMeasurementDialog `swapPrompt`. */
internal const val SWAP_PROMPT = "Diastolic is higher than systolic — did you swap them?"

/** The Save button of a dialog with a soft prompt. The prompt is on screen as the user types, so the
 *  first click reads "Save" and only acknowledges it; the button then reads "Save anyway" and the
 *  next click commits. (It used to read "Save anyway" on the click that did NOT save.) Any edit
 *  resets the acknowledgement. Twin: iOS `softSaveLabel`, web Add/EditMeasurementDialog. */
internal fun softSaveLabel(prompt: String?, confirmed: Boolean): String =
    if (prompt != null && confirmed) "Save anyway" else "Save"

/** The newest of [rows] in [metric]'s series — the reading a new one is compared against. Filtered
 *  because the rows a just-switched metric still holds belong to the OLD series (a first height
 *  was compared against the last weight on web). Returns the original newest even when excluded;
 *  measurementSoftPrompt projects it exactly once, so it cannot reveal an older baseline.
 *  Twin: iOS `previousReading`. */
internal fun previousReading(rows: List<MeasurementOut>, metric: String): MeasurementOut? =
    rows.filter { it.metric_type == metric }.maxByOrNull { measuredMillis(it.measured_at) }

/** Two custom series names the server treats as one (trim, collapse spaces, ignore case), so "keytones" and "Keytones " land on the same chip. */
private fun sameMetricName(a: String, b: String): Boolean {
    fun norm(s: String) = s.trim().replace(Regex("\\s+"), " ").lowercase()
    return norm(a) == norm(b)
}

/** The person's existing custom series names (metric "other"), one spelling per series, for
 *  the reading dialog's suggestions. Names now tracked as a first-class metric are left out. */
internal fun customMetricNames(readings: List<MeasurementOut>): List<String> {
    val out = mutableListOf<String>()
    for (m in readings) {
        val name = m.custom_metric?.trim()
        if (m.metric_type != "other" || name.isNullOrEmpty() || promotedMetricFor(name) != null) continue
        if (out.none { sameMetricName(it, name) }) out.add(name)
    }
    return out.sortedBy { it.lowercase() }
}

/**
 * Built-in physiological/count metrics cannot be negative; custom series may be signed.
 *
 * Twin: web `web/src/lib/measurementBounds.ts measurementValueAllowed` ↔ iOS
 * `UI/Metrics.swift measurementValueAllowed`.
 *
 * The sign comes from the shared decimal parse. A value that does not parse yet (a lone
 * "-" or an invalid paste) keeps the hyphen rule, so the field cannot settle on "-" and
 * swallow every digit after it. Exponents are outside the decimal-input contract.
 * `parseNumber` is the same parse this screen submits with.
 */
internal fun measurementValueAllowed(metric: String, value: String): Boolean {
    if (metric == "other") return true
    val parsed = parseNumber(value)?.takeIf { it.isFinite() }
    return if (parsed != null) parsed >= 0.0 else value.none { it == '-' || it == '−' }
}

private fun steppedValue(value: String, delta: Long, allowNegative: Boolean): String {
    val current = parseNumber(value)?.takeIf { it.isFinite() } ?: 0.0
    val next = current + delta
    val bounded = if (allowNegative) next else next.coerceAtLeast(0.0)
    return formatDecimalInput(bounded)
}


/** Closed registry choices for known metrics; only custom series admit text. Twins: web/iOS. */
@Composable
fun MeasurementUnitField(
    metric: String, unit: String, onChange: (String) -> Unit, enabled: Boolean = true,
    registry: Map<String, com.dossiermd.data.MetricUnitDefinitionOut> = MEASUREMENT_REGISTRY_V1,
    fieldError: String? = null,
) {
    if (metric == "other") {
        OutlinedTextField(value = unit, onValueChange = onChange, enabled = enabled,
            label = { Text("Unit") }, placeholder = { Text("Optional (e.g. mmol/L, score)") },
            singleLine = true, modifier = Modifier.fillMaxWidth(),
            isError = fieldError != null)
    } else {
        Column(Modifier.semantics { if (fieldError != null) error(fieldError) }) {
            MutedText("Unit")
            val selected = normaliseMeasurementUnit(metric, unit)
            if (selected == null) Text(unit)
            ChipRow(metricUnitOptions(metric, registry = registry).map { it to it.ifEmpty { "No unit" } },
                selected ?: unit, enabled = enabled, onSelect = onChange)
        }
    }
}
