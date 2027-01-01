package com.dossiermd.ui

import androidx.compose.material3.LinearProgressIndicator

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.selection.selectable
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.dossiermd.data.AssessmentCreate
import com.dossiermd.data.AssessmentOut
import com.dossiermd.data.CrisisResourcesOut
import com.dossiermd.data.EventCreate
import com.dossiermd.data.EventOut
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.QuestionnaireCatalogOut
import com.dossiermd.data.QuestionnaireDefOut
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.ReadFactSection
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.readFact
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.design.SectionLoading
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.severityTone
import com.dossiermd.ui.theme.toneColor
import java.time.LocalDate
import kotlinx.coroutines.launch

private data class RetakeCadence(val label: String, val interval: Int, val unit: String, val months: Long)

private val RETAKE_CADENCES = listOf(
    RetakeCadence("Every month", 1, "month", 1),
    RetakeCadence("Every 3 months", 3, "month", 3),
    RetakeCadence("Every 6 months", 6, "month", 6),
    RetakeCadence("Every year", 1, "year", 12),
)

/** ISO date `months` calendar months from today (in the display zone). */
private fun retakeDate(months: Long): String = LocalDate.parse(today()).plusMonths(months).toString()

/** Same-scope catalog retention. Twin: iOS AssessmentCatalogState. */
internal class AssessmentCatalogState {
    var value by mutableStateOf<QuestionnaireCatalogOut?>(null)
        private set

    fun accept(next: Result<QuestionnaireCatalogOut>?) {
        next?.getOrNull()?.let { value = it }
    }
}

/** Same-scope people retention. Twin: iOS AssessmentMembersState. */
internal class AssessmentMembersState {
    var value by mutableStateOf<List<MemberDto>?>(null)
        private set

    fun accept(next: Result<List<MemberDto>>?) {
        next?.getOrNull()?.let { value = it }
    }
}

/** Same-person history retention. Twins: iOS AssessmentHistoryState and web readState. */
internal class AssessmentHistoryState {
    var value by mutableStateOf<List<AssessmentOut>?>(null)
        private set

    fun accept(next: Result<List<AssessmentOut>>?) {
        next?.getOrNull()?.let { value = it }
    }
}

/**
 * Clinical assessments — completed standardized questionnaires (whatever the server
 * catalog offers, e.g. PHQ-9, GAD-7). Renders the *actual* instrument from
 * the Tier-0 catalog; scoring is authoritative server-side. Mirrors the web
 * AssessmentsPage / AssessmentsCard. Shared logic in Questionnaires.kt (twin).
 */
@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
fun AssessmentsScreen(
    repo: com.dossiermd.data.DossierMDRepository,
    session: com.dossiermd.data.Session,
    preselectMemberId: String? = null,
    initialTakeKey: String? = null,
    onOpenMeasurements: (memberId: String, metricKey: String) -> Unit = { _, _ -> },
    todayDate: LocalDate = LocalDate.now(displayZone()),
) {
    androidx.compose.runtime.key(repo, session.me.id, session.activeFamilyId,
        preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId) {
        ScopedAssessmentsScreen(
            repo, session, preselectMemberId, initialTakeKey, onOpenMeasurements, todayDate,
        )
    }
}

@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
private fun ScopedAssessmentsScreen(
    repo: com.dossiermd.data.DossierMDRepository,
    session: com.dossiermd.data.Session,
    preselectMemberId: String?,
    initialTakeKey: String?,
    onOpenMeasurements: (memberId: String, metricKey: String) -> Unit,
    todayDate: LocalDate,
) {
    val fid = session.activeFamilyId
    val editable = canEdit(session) // read-only viewers see results only
    val scope = rememberCoroutineScope()
    var refresh by remember { mutableStateOf(0) }
    var showTake by remember { mutableStateOf(false) }
    var takeKey by remember { mutableStateOf<String?>(null) }

    val membersState by androidx.compose.runtime.key(fid) { load(fid to refresh) { repo.api.members(fid) } }
    val retainedMembers = remember(fid) { AssessmentMembersState() }
    LaunchedEffect(retainedMembers, membersState) { retainedMembers.accept(membersState) }
    val loadedMembers = membersState?.getOrNull() ?: retainedMembers.value
    val members = loadedMembers ?: emptyList()

    // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
    val memberId = preselectMemberId
        ?: ActivePerson.memberId
        ?: session.selfMemberId
        ?: members.firstOrNull()?.id

    val person = members.firstOrNull { it.id == memberId }
    if (loadedMembers == null || person == null || person.linked_unit_name != null || !session.flag("assessments")) {
        ScreenColumn("Assessments", eyebrow = "Track · Assessments") {
            if (membersState?.isFailure == true) ReadFactSection(membersState.readFact(), "people", onRetry = { refresh++ }) { }
            else if (loadedMembers == null) ListState(membersState, empty = "No people available.", onRetry = { refresh++ }) { }
            else MutedText("Assessments are unavailable for this person.")
        }
        return
    }

    val catalogInFlight = remember(fid) { mutableStateOf(false) }
    val catalogState by load(fid to refresh, inFlight = catalogInFlight) { repo.api.questionnaireCatalog(fid) }
    // A failed refresh must not unmount a filled questionnaire.
    val retainedCatalog = remember(fid) { AssessmentCatalogState() }
    LaunchedEffect(retainedCatalog, catalogState) { retainedCatalog.accept(catalogState) }
    val loadedCatalog = catalogState?.getOrNull() ?: retainedCatalog.value
    val catalog = loadedCatalog?.questionnaires ?: emptyList()
    // Where to actually get help, keyed on the account country — served with the catalog so
    // the table stays correctable without a client release.
    val crisis = loadedCatalog?.crisis_resources

    val assessmentsState by androidx.compose.runtime.key(fid, memberId) { load(Triple(fid, memberId, refresh)) {
        if (memberId == null) emptyList() else repo.api.assessments(fid, memberId)
    } }
    val retainedHistory = remember(fid, memberId) { AssessmentHistoryState() }
    LaunchedEffect(retainedHistory, assessmentsState) { retainedHistory.accept(assessmentsState) }
    val loadedHistory = assessmentsState?.getOrNull() ?: retainedHistory.value

    // Existing recurring assessment reminders for this member, keyed by questionnaire — so a
    // questionnaire that's already scheduled is greyed out (never stacked) and offers "Edit".
    val eventsInFlight = remember(fid, memberId) { mutableStateOf(false) }
    val eventsState by androidx.compose.runtime.key(fid, memberId) { load(Triple(fid, memberId, refresh), inFlight = eventsInFlight) {
        if (memberId == null) emptyList() else repo.api.events(fid, memberId = memberId, includeOff = true)
    } }
    // Read-safe: the reminder card shows its own error when events fail.
    val scheduledByKey = (eventsState?.getOrNull() ?: emptyList())
        .filter { it.event_type == "assessment" && it.questionnaire_key != null && it.status == "scheduled" }
        .sortedBy { it.remind } // one that is on wins over one that is off
        .associateBy { it.questionnaire_key!! }

    var toDelete by remember(repo, fid, memberId) { mutableStateOf<AssessmentOut?>(null) }
    // (questionnaire_key, short_name) — set after a save to offer a recurring re-take.
    var scheduleRetake by remember { mutableStateOf<Pair<String, String>?>(null) }
    var retakeOpen by remember { mutableStateOf(true) }
    // Standalone "set up a recurring reminder" flow (the Reminders button) — no take required.
    var showReminder by remember(repo, fid, memberId) { mutableStateOf(false) }

    // Writers wait for the catalogue; nonwriters consume the intent silently without waiting.
    // Persist consumption across restoration so cancelling then returning cannot reopen it.
    var notice by androidx.compose.runtime.saveable.rememberSaveable(initialTakeKey) { mutableStateOf<String?>(null) }
    var takeConsumed by androidx.compose.runtime.saveable.rememberSaveable(initialTakeKey) { mutableStateOf(false) }
    LaunchedEffect(initialTakeKey, loadedCatalog, editable) {
        if (!takeConsumed && initialTakeKey != null) {
            if (!editable) {
                takeConsumed = true
            } else if (loadedCatalog != null) {
                takeConsumed = true
                if (catalog.any { it.key == initialTakeKey && canStartQuestionnaire(it) }) {
                    takeKey = initialTakeKey
                    showTake = true
                } else {
                    notice = "This questionnaire isn't available for new assessments."
                }
            }
        }
    }

    ScreenColumn("Assessments", eyebrow = "Track · Assessments",
        intro = "Standardised screening questionnaires. Screening aids, not diagnoses.") {
        notice?.let { Text(it, modifier = Modifier.semantics { liveRegion = androidx.compose.ui.semantics.LiveRegionMode.Polite }) }
        if (membersState?.isFailure == true) {
            ReadFactSection(membersState.readFact(), "people", onRetry = { refresh++ }) { }
        }

        if (editable) {
            Button(
                onClick = { takeKey = null; showTake = true },
                modifier = Modifier.fillMaxWidth(),
                enabled = memberId != null && catalog.any(::canStartQuestionnaire),
            ) {
                Text("Take questionnaire")
            }
        }

        if (memberId != null) {
            androidx.compose.runtime.key(repo, session.me.id, fid, memberId) {
                MoodCheckinCard(repo, fid, memberId, editable, onOpenTrend = onOpenMeasurements,
                    todayDate = todayDate) { refresh++ }
            }
        }
        if (catalogState?.isFailure == true) {
            ReadFactSection(catalogState.readFact(), "questionnaires", onRetry = { refresh++ }) { }
        }
        if (loadedCatalog == null) {
            if (catalogState == null) ListState(catalogState, empty = "No questionnaire catalogue.", onRetry = { refresh++ }) { }
            return@ScreenColumn
        }
        if (assessmentsState?.isFailure == true) {
            ReadFactSection(assessmentsState.readFact(), "this person's assessments", onRetry = { refresh++ }) { }
        }
        if (loadedHistory == null) {
            if (assessmentsState == null) ListState(assessmentsState, empty = "No assessments yet.", onRetry = { refresh++ }) { }
            return@ScreenColumn
        }

        // Group results by instrument, in catalog order, keeping the API's newest-first order.
        val byKey = loadedHistory.groupBy { it.questionnaire_key }
        val sections = catalog.filter { byKey.containsKey(it.key) }
        if (loadedHistory.isEmpty()) {
            BlurredPreview(
                title = "No assessments yet",
                description = "Take a standardised questionnaire — your scores and trends appear like the preview behind this.",
                sample = SampleKind.LIST,
            )
        } else {
            sections.forEach { def ->
                val rows = byKey[def.key].orEmpty().sortedByDescending { it.taken_on }
                SectionCard(def.name) {
                    MutedText(def.description + (audienceHint(def)?.let { " · $it" } ?: ""))
                    // What the LATEST take flagged, and where to get help — carried through
                    // from the server so it is on the record, not only in the moment of
                    // answering.
                    rows.firstOrNull()?.let { latest ->
                        AssessmentFlagCallout(
                            flagLabels = latest.flags.map { it.label to it.advice },
                            anyCrisis = latest.flags.any { it.crisis },
                            bandSeverity = latest.band_severity,
                            category = def.category,
                            advice = severeAdvice(def, latest.score),
                            crisis = crisis,
                        )
                    }
                    rows.firstOrNull()?.let { latest ->
                        Text("${latest.score}/${latest.max_score}", style = MaterialTheme.typography.headlineLarge, fontFamily = com.dossiermd.ui.theme.HankenGrotesk, fontWeight = FontWeight.SemiBold)
                        SeverityBadge(latest.severity ?: "none", if (latest.flags.isNotEmpty()) "Flagged result" else latest.interpretation ?: "Recorded result")
                        MutedText("${fmtDate(latest.taken_on)} · ${rows.size} ${if (rows.size == 1) "sitting" else "sittings"}")
                    }
                    if (rows.size > 1) HomeSparkline(rows.reversed().map { it.score.toDouble() }, Tone.TEAL,
                        Modifier.fillMaxWidth().height(48.dp))
                    MutedText(if (def.higher_is_worse) "Lower scores indicate fewer symptoms" else "Higher scores indicate greater ability")
                    // The band legend — the chart's tint is never the only way to read which band
                    // a score is in.
                    androidx.compose.foundation.layout.FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        def.bands.forEach { band -> StatusTag("${band.min}–${band.max} ${band.label}", Tone.MUTED) }
                    }
                    // Both draw a change between sittings, so one sitting has nothing to open.
                    if (rows.size > 1) ExpandSection("Score chart & question trends") {
                        InstrumentChart(def, rows)
                        PerQuestionTrend(def, rows)
                    }
                    // History is collapsible, closed by default (mirrors web AssessmentsPage).
                    var historyOpen by remember(def.key) { mutableStateOf(false) }
                    Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                        TextButton(onClick = { historyOpen = !historyOpen }) {
                            Text(if (historyOpen) "Hide history" else "History (${rows.size})")
                        }
                        // The header's "Take questionnaire" is the one entry point for starting a
                        // questionnaire (a full-width "Take" button here duplicated it); this
                        // stays only as a same-instrument shortcut, styled like the history link.
                        if (editable && canStartQuestionnaire(def)) {
                            TextButton(onClick = { takeKey = def.key; showTake = true }, enabled = memberId != null) {
                                Text("Take")
                            }
                        }
                    }
                    if (historyOpen) {
                        rows.forEach { a ->
                            AssessmentRow(a, onDelete = if (editable) ({ toDelete = a }) else null)
                        }
                    }
                }
            }
        }

        if (editable) {
            SectionCard {
                RowItem(
                    title = "Reminders",
                    subtitle = "Retake reminders",
                    onClick = if (memberId != null && catalog.any(::canStartQuestionnaire)) ({ if (scheduleRetake != null && !retakeOpen) retakeOpen = true else showReminder = true }) else null,
                    showDivider = false,
                )
            }
        }
    }

    if (editable && memberId != null && catalog.isNotEmpty()) {
        PersistedAssessmentDialog(
            visible = showTake,
            repo = repo, fid = fid, memberId = memberId,
            catalog = catalog,
            defaultKey = takeKey,
            crisis = crisis,
            todayDate = todayDate,
            onDismiss = { showTake = false },
            onSaved = { create ->
                showTake = false
                val sn = catalog.firstOrNull { it.key == create.questionnaire_key }?.short_name
                    ?: create.questionnaire_key
                // TWIN: web TakeAssessmentDialog / iOS AssessmentsScreen. A retained reminder
                // owns its attempt until acknowledged or explicitly reviewed, even after another take.
                if (scheduleRetake == null) scheduleRetake = create.questionnaire_key to sn
                retakeOpen = true
                refresh++
            },
        )
    }

    scheduleRetake?.let { (qkey, sn) ->
        memberId?.let { target ->
            PersistedRetakeDialog(repo, fid, target, qkey, sn, open = retakeOpen,
                onDismiss = { retained -> retakeOpen = false; if (!retained) scheduleRetake = null },
                onSaved = { scheduleRetake = null; refresh++ })
        }
    }

    if (memberId != null) {
        androidx.compose.runtime.key(repo, fid, memberId) {
            val write = rememberCreateFormWrite(repo, fid, "assessment-reminder")
            // One Idempotency-Key per questionnaire for its create: a schedule retried after a lost
            // answer replays instead of adding a second reminder, while another questionnaire's
            // reminder is its own create — a receipt matches on the endpoint only, so a shared key
            // replayed the first questionnaire's reminder for the second. A cadence change for the
            // same questionnaire keeps its key (rememberCreateKey).
            val requests = remember { mutableMapOf<Triple<String?, String?, RetakeCadence>, EventCreate>() }
            var selectedCadence by remember { mutableStateOf<String?>(null) }
            fun eventRequest(eventId: String?, qkey: String?, sn: String, cadence: RetakeCadence): EventCreate =
                requests.getOrPut(Triple(eventId, qkey, cadence)) {
                    EventCreate(member_id = memberId, event_type = "assessment", questionnaire_key = qkey,
                        scheduled_for = retakeDate(cadence.months), recurrence_interval = cadence.interval,
                        recurrence_unit = cadence.unit, reminder_days_before = 0, title = "Take $sn")
                }
            fun saved() { showReminder = false; refresh++ }
            AssessmentReminderDialog(
                open = showReminder,
                catalogState = catalogState,
                eventsState = eventsState,
                inFlight = catalogInFlight.value || eventsInFlight.value,
                onRetry = { refresh++ },
                catalog = catalog,
                memberName = person.display_name,
                scheduled = scheduledByKey,
                saving = write.busy, write = write,
                error = write.error,
                selectedCadence = selectedCadence,
                onDismiss = { if (!write.busy) showReminder = false },
                onSchedule = { qkey, sn, cadence ->
                    val request = eventRequest(null, qkey, sn, cadence)
                    selectedCadence = cadence.label
                    write.runKeyed(repo, fid, memberId, "events", request,
                        write = { frozen -> repo.api.createEvent(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                        onSuccess = { saved() })
                },
                onUpdate = { event, sn, cadence ->
                    val request = eventRequest(event.id, event.questionnaire_key, sn, cadence)
                    selectedCadence = cadence.label
                    write.run("Could not save reminder. Your schedule is still here. Try again.",
                        write = { repo.api.updateEvent(fid, event.id, request.copy(remind = true).toUpdateBody()) }, onSuccess = ::saved)
                },
                onRemove = { event ->
                    selectedCadence = null
                    write.run("Could not remove reminder. Try again.",
                        write = { repo.api.deleteEvent(fid, event.id) }, onSuccess = ::saved)
                },
            )
        }
    }

    toDelete?.let { assessment ->
        val write = rememberFormWrite(Triple(repo, fid, assessment.id))
        ConfirmDialog(
            title = "Delete assessment?",
            body = "This removes the recorded result. This cannot be undone.",
            confirmLabel = "Delete",
            destructive = true,
            busy = write.busy,
            error = write.error?.let { if (it == VIEW_ONLY_MESSAGE) it else "Could not delete assessment. Try again." },
            onDismiss = { if (!write.busy) { toDelete = null; write.clear() } },
            onConfirm = {
                write.run("Could not delete assessment. Try again.",
                    write = { repo.api.deleteAssessment(fid, assessment.id) },
                    onSuccess = { toDelete = null; refresh++ })
            },
        )
    }

}

@Composable
private fun InstrumentChart(def: QuestionnaireDefOut, rows: List<AssessmentOut>) {
    // Reversed first (rows are newest-first), so two takes of one day stay in order too.
    val sorted = rows.asReversed().sortedBy { it.taken_on }
    if (sorted.size < 2) return
    val pts = sorted.map { a ->
        MeasurementOut(
            id = a.id,
            member_id = a.member_id,
            metric_type = "other",
            custom_metric = def.short_name,
            unit = null,
            measured_at = civilNoonIso(a.taken_on),
            value = a.score.toDouble(),
            value2 = null,
            notes = a.interpretation,
            source = "manual",
        )
    }
    val dir = if (def.higher_is_worse) "lower is better" else "higher is better"
    MutedText("Score over time (0–${def.max_score}; $dir)")
    MeasurementChart(
        points = pts,
        refLow = null,
        refHigh = null,
        trendCaption = true,
        yLabel = "${def.short_name} score",
        // The instrument's real scale, its severity regions, and discrete markers — sittings
        // are point-in-time events, not a continuous signal (twin of web).
        yDomain = 0.0 to def.max_score.toDouble(),
        scoreBands = def.bands.map {
            ScoreBand(it.min.toDouble(), it.max.toDouble(), it.label, it.severity)
        },
        discrete = true,
    )
}

/** Map a scheduled assessment event's recurrence back to its cadence label. */
private fun cadenceLabel(e: EventOut): String =
    RETAKE_CADENCES.firstOrNull {
        it.interval == e.recurrence_interval && it.unit == e.recurrence_unit
    }?.label ?: "Recurring"

/** Standalone "set up a recurring reminder" flow (the Reminders button) — pick a questionnaire,
 *  then a cadence; no take required. A questionnaire that ALREADY has a reminder is shown as
 *  "Reminder set" (not schedulable again) with an "Edit" that reuses this dialog to change the
 *  cadence or remove it. Reuses RETAKE_CADENCES + the createEvent shape (one definition).
 *  Twin: web AssessmentReminderDialog. */
@Composable
private fun AssessmentReminderDialog(
    catalogState: Result<QuestionnaireCatalogOut>?,
    eventsState: Result<List<EventOut>>?,
    inFlight: Boolean,
    onRetry: () -> Unit,
    catalog: List<QuestionnaireDefOut>,
    memberName: String,
    scheduled: Map<String, EventOut>,
    onDismiss: () -> Unit,
    onSchedule: (qkey: String, shortName: String, cadence: RetakeCadence) -> Unit,
    onUpdate: (event: EventOut, shortName: String, cadence: RetakeCadence) -> Unit,
    onRemove: (event: EventOut) -> Unit,
    saving: Boolean = false,
    error: String? = null,
    write: FormWriteState? = null,
    open: Boolean = true,
    selectedCadence: String? = null,
) {
    val locked = saving || write?.editsLocked == true
    var picked by remember { mutableStateOf<QuestionnaireDefOut?>(null) }
    var leaving by remember { mutableStateOf(false) }
    val dismiss = { if (!saving) { if (write?.unconfirmed == true) leaving = true else onDismiss() } }
    FormLeaveConfirmation(open && leaving, onKeep = { leaving = false }, onLeave = { leaving = false; onDismiss() })
    if (open) FormSheet(
        write = write, busy = saving, asksToDiscard = false,
        onDismissRequest = dismiss,
        confirmButton = { OutlinedButton(enabled = !saving, onClick = dismiss) { Text("Cancel") } },
        title = { Text("Assessment reminders") },
        text = {
            val def = catalog.firstOrNull { it.key == picked?.key && canStartQuestionnaire(it) }
            val editing = def?.let { scheduled[it.key] }
            Column(
                Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                // These reads decide a write, so retained display data cannot unlock a series.
                // Twins: web/iOS AssessmentReminderDialog.
                if (inFlight) {
                    SectionLoading()
                } else if (catalogState?.isFailure == true) {
                    ReadFactSection(catalogState.readFact(), "questionnaires", onRetry = onRetry) { }
                } else if (eventsState?.isFailure == true) {
                    ReadFactSection(eventsState.readFact(), "this person's events", onRetry = onRetry) { }
                } else if (catalogState == null || eventsState == null) {
                    SectionLoading()
                } else if (def == null) {
                    MutedText(
                        "Get a recurring reminder to take a questionnaire for $memberName, so you " +
                            "can track changes over time.",
                    )
                    // The SAME grouped/filterable list the take flow uses — this was a
                    // copy-pasted second implementation. The already-scheduled row's
                    // extra line rides the `trailing` slot.
                    QuestionnaireGroupedList(
                        catalog = catalog,
                        onPick = { key -> if (!locked) picked = catalog.firstOrNull { it.key == key && canStartQuestionnaire(it) } },
                        trailing = { d ->
                            scheduled[d.key]?.let { existing ->
                                Text(
                                    "Reminder ${if (existing.remind) "set" else "off"} · ${cadenceLabel(existing)} · tap to edit",
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.primary,
                                )
                            }
                        },
                    )
                } else {
                    MutedText(
                        if (editing != null) {
                            "Change how often we remind $memberName to take the ${def.short_name}."
                        } else {
                            "How often should we remind $memberName to take the ${def.short_name}?"
                        },
                    )
                    RETAKE_CADENCES.forEach { c ->
                        val current = editing != null &&
                            editing.recurrence_interval == c.interval &&
                            editing.recurrence_unit == c.unit
                        OutlinedButton(
                            enabled = !locked,
                            onClick = {
                                if (editing != null) onUpdate(editing, def.short_name, c)
                                else onSchedule(def.key, def.short_name, c)
                            },
                            modifier = Modifier.fillMaxWidth(),
                        ) { Text(c.label + if (current) " · current" else "") }
                    }
                    if (editing != null) {
                        TextButton(enabled = !locked, onClick = { onRemove(editing) }) {
                            Text("Remove reminder", color = MaterialTheme.colorScheme.error)
                        }
                    }
                    TextButton(enabled = !locked, onClick = { picked = null }) {
                        Text("← Choose a different questionnaire")
                    }
                }
                selectedCadence?.let { MutedText("Selected schedule: $it") }
                if (saving) MutedText("Saving…")
                FormActionMessage(write?.error ?: error, onRetry = if (write?.canRetry == true) ({ write.retry() }) else null, failureRevision = write?.failureRevision ?: 0, onStartNewAfterReview = if (write?.phase == WritePhase.PARKED) ({ write.startNewAfterReview() }) else null)
            }
        },
    )
}

/** Retain the chosen event payload until transport acknowledges it, in both actual callers. */
@Composable
private fun PersistedRetakeDialog(
    repo: com.dossiermd.data.DossierMDRepository,
    fid: String,
    memberId: String,
    questionnaireKey: String,
    shortName: String,
    onDismiss: (retained: Boolean) -> Unit,
    onSaved: () -> Unit,
    open: Boolean = true,
) = androidx.compose.runtime.key(repo, fid, memberId, questionnaireKey) {
    val write = rememberCreateFormWrite(repo, fid, listOf(memberId, questionnaireKey))
    var pending by remember { mutableStateOf<RetakeCadence?>(null) }
    ScheduleRetakeDialog(shortName, open = open,
        onDismiss = { if (!write.busy) onDismiss(write.snapshot != null) },
        saving = write.busy, error = write.error, retryCadence = pending, write = write,
        onSchedule = { cadence ->
            if (!write.editsLocked) {
                pending = cadence
                val request = EventCreate(member_id = memberId, event_type = "assessment", questionnaire_key = questionnaireKey,
                    scheduled_for = retakeDate(cadence.months), recurrence_interval = cadence.interval,
                    recurrence_unit = cadence.unit, reminder_days_before = 0, title = "Re-take $shortName")
                write.runKeyed(repo, fid, memberId, "events", request,
                    write = { frozen -> repo.api.createEvent(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                    onSuccess = { onSaved() })
            }
        })
}

/** Post-save prompt to schedule a recurring re-take, to track changes over time. */
@Composable
private fun ScheduleRetakeDialog(
    shortName: String,
    onDismiss: () -> Unit,
    onSchedule: (RetakeCadence) -> Unit,
    saving: Boolean = false,
    error: String? = null,
    write: FormWriteState? = null,
    open: Boolean = true,
    retryCadence: RetakeCadence? = null,
) {
    val locked = saving || write?.editsLocked == true
    var leaving by remember { mutableStateOf(false) }
    val dismiss = { if (!saving) { if (write?.unconfirmed == true) leaving = true else onDismiss() } }
    FormLeaveConfirmation(open && leaving, onKeep = { leaving = false }, onLeave = { leaving = false; onDismiss() })
    if (open) FormSheet(
        write = write, busy = saving, asksToDiscard = false,
        onDismissRequest = dismiss,
        confirmButton = { OutlinedButton(enabled = !saving, onClick = dismiss) { Text("No thanks") } },
        title = { Text("Track $shortName over time?") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                MutedText(
                    "Get a reminder to re-take this on a schedule. Each re-take is charted " +
                        "against this one — overall score and per-question — so you can see changes.",
                )
                RETAKE_CADENCES.forEach { c ->
                    OutlinedButton(enabled = !locked, onClick = { onSchedule(c) }, modifier = Modifier.fillMaxWidth()) {
                        Text(if (saving && c == retryCadence) "Scheduling…" else if (error != null && c == retryCadence) "Retry ${c.label.lowercase()}" else c.label)
                    }
                }
                FormActionMessage(write?.error ?: error, onRetry = if (write?.canRetry == true) ({ write.retry() }) else null, failureRevision = write?.failureRevision ?: 0, onStartNewAfterReview = if (write?.phase == WritePhase.PARKED) ({ write.startNewAfterReview() }) else null)
            }
        },
    )
}

/** Collapsible per-question trend: each question's answer over takes, with a mini sparkline
 *  and a better/worse arrow. Mirrors the web AssessmentsPage per-question trend. */
@Composable
internal fun PerQuestionTrend(def: QuestionnaireDefOut, rows: List<AssessmentOut>) {
    if (rows.size < 2) return
    var expanded by remember { mutableStateOf(false) }
    val oldestFirst = remember(rows) { rows.asReversed().sortedBy { it.taken_on } }
    TextButton(onClick = { expanded = !expanded }) {
        Text(if (expanded) "Hide per-question trend" else "Per-question trend")
    }
    if (expanded) {
        QuestionnaireAttribution(def.attribution)
        def.questions.forEachIndexed { i, q ->
            val series = oldestFirst.mapNotNull { it.answers[q.id] }
            if (series.size >= 2) {
                val latest = series.last()
                val delta = latest - series[series.size - 2]
                val max = if (q.input == "count") maxOf(q.count_max, series.max())
                else (q.options.maxOfOrNull { it.value } ?: 1)
                Row(
                    Modifier.fillMaxWidth().padding(vertical = 2.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        "${i + 1}",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Text(
                        q.text,
                        modifier = Modifier.weight(1f),
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        style = MaterialTheme.typography.bodySmall,
                    )
                    QuestionSparkline(series, max)
                    Text(
                        "$latest",
                        style = MaterialTheme.typography.bodySmall,
                        fontWeight = FontWeight.Medium,
                    )
                    if (delta != 0) TrendArrow(delta, def.higher_is_worse)
                }
            }
        }
    }
}

@Composable
private fun QuestionSparkline(values: List<Int>, max: Int) {
    val color = MaterialTheme.colorScheme.primary
    Canvas(Modifier.size(width = 56.dp, height = 16.dp)) {
        val n = values.size
        if (n < 2) return@Canvas
        val span = max.coerceAtLeast(1).toFloat()
        val pts = values.mapIndexed { i, v ->
            val x = i.toFloat() / (n - 1) * size.width
            val y = size.height - (v.coerceIn(0, max).toFloat() / span) * size.height
            Offset(x, y)
        }
        for (i in 0 until pts.size - 1) {
            drawLine(color, pts[i], pts[i + 1], strokeWidth = 3f)
        }
    }
}

@Composable
private fun TrendArrow(delta: Int, higherIsWorse: Boolean) {
    val worse = (delta > 0) == higherIsWorse
    Text(
        if (delta > 0) "▲" else "▼",
        // An arrow is a glyph, which is one of the two things a tone may be. Clay for a move in
        // the wrong direction, sage for the right one.
        color = if (worse) toneColor(Tone.CLAY) else toneColor(Tone.SAGE),
        style = MaterialTheme.typography.labelSmall,
    )
}

@Composable
private fun AssessmentRow(a: AssessmentOut, onDelete: (() -> Unit)?) {
    RowItem(
        title = "${a.score}/${a.max_score}",
        subtitle = listOfNotNull(fmtDate(a.taken_on), a.notes).joinToString(" · "),
        trailing = {
            a.severity?.let { SeverityBadge(it, a.interpretation ?: "") }
            onDelete?.let { RowDeleteButton("Delete assessment of ${fmtDate(a.taken_on)}", onClick = it) }
        },
    )
}

@Composable
fun SeverityBadge(severity: String, label: String) {
    if (label.isBlank()) return
    StatusTag(label, severityTone(severity))
}

/**
 * The canonical "choose an instrument" list — grouped by the catalog's own `category`,
 * with a filter once the list is long enough to need one. Sixteen identically-weighted
 * rows meant finding a depression screen involved scrolling past four alcohol screens and
 * a prostate one. ONE component, reused by the take and
 * reminder flows. TWIN: web `components/QuestionnairePicker.tsx`.
 */
@Composable
fun QuestionnaireGroupedList(
    catalog: List<QuestionnaireDefOut>,
    onPick: (String) -> Unit,
    trailing: @Composable (QuestionnaireDefOut) -> Unit = {},
) {
    var query by remember { mutableStateOf("") }
    val available = catalog.filter(::canStartQuestionnaire)
    val filtered = filterQuestionnaires(available, query)
    val groups = groupByCategory(filtered)

    // Above this many the flat list stops being scannable and earns a filter.
    if (available.size > 6) {
        OutlinedTextField(
            value = query,
            onValueChange = { query = it },
            label = { Text("Find a questionnaire") },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
    }
    if (filtered.isEmpty()) {
        MutedText("No questionnaire matches “${query.trim()}”.")
    }
    groups.forEach { (category, defs) ->
        Text(
            categoryLabel(category).uppercase(),
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        defs.forEach { d ->
            Column(
                Modifier
                    .fillMaxWidth()
                    .border(1.dp, MaterialTheme.colorScheme.outlineVariant, RoundedCornerShape(8.dp))
                    .clickable { onPick(d.key) }
                    .padding(10.dp),
            ) {
                Text(d.name, fontWeight = FontWeight.Medium)
                Text(
                    d.description + (audienceHint(d)?.let { " · $it" } ?: ""),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                trailing(d)
            }
        }
    }
}

@Composable
fun QuestionnairePickerDialog(
    catalog: List<QuestionnaireDefOut>,
    onPick: (String) -> Unit,
    onDismiss: () -> Unit,
    title: String = "Take a questionnaire",
) {
    FormSheet(
        asksToDiscard = false,
        onDismissRequest = onDismiss,
        confirmButton = { OutlinedButton(onClick = onDismiss) { Text("Cancel") } },
        title = { Text(title) },
        text = {
            Column(
                Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                QuestionnaireGroupedList(catalog = catalog, onPick = onPick)
            }
        },
    )
}

/**
 * The item-level rules a set of answers trips, plus where to actually get help.
 *
 * Bands answer "how bad is the total"; some items matter on their own. Before this,
 * answering PHQ-9 item 9 "Nearly every day" and nothing else scored 3/27 and showed a green
 * "Minimal depression" badge with no advice at all — and the band text that DID mention a
 * crisis line never named one.
 * TWIN: web `components/AssessmentRisk.tsx`, iOS `UI/AssessmentRisk.swift`.
 */
@Composable
fun AssessmentFlagCallout(
    flagLabels: List<Pair<String, String>>,
    anyCrisis: Boolean,
    bandSeverity: String?,
    category: String?,
    crisis: CrisisResourcesOut?,
    // The severe band's own advice (`severeAdvice`). A form shows it separately.
    advice: String? = null,
) {
    // TWIN: web AssessmentRisk / iOS AssessmentRisk.CrisisResources. Help never locks with inputs.
    val context = androidx.compose.ui.platform.LocalContext.current
    val helpAction = remember { ExternalActivityAction("phone or browser app") }
    val showCrisis = needsCrisisResources(anyCrisis, bandSeverity, category)
    if (flagLabels.isEmpty() && advice == null && !showCrisis) return
    Column(
        Modifier
            .fillMaxWidth()
            .border(1.dp, MaterialTheme.colorScheme.error, RoundedCornerShape(8.dp))
            .padding(10.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        flagLabels.forEach { (label, advice) ->
            Text(label, fontWeight = FontWeight.SemiBold, style = MaterialTheme.typography.bodyMedium)
            // Body size, full contrast — this is the most important text on the screen.
            Text(advice, style = MaterialTheme.typography.bodyMedium)
        }
        advice?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
        if (showCrisis && crisis != null) {
            Text("Where to get help", fontWeight = FontWeight.SemiBold, style = MaterialTheme.typography.bodyMedium)
            crisis.lines.forEach { line ->
                TextButton(onClick = {
                    helpAction.launch {
                        val number = android.telephony.PhoneNumberUtils.normalizeNumber(line.number)
                        context.startActivity(android.content.Intent(android.content.Intent.ACTION_DIAL, android.net.Uri.parse("tel:$number")))
                    }
                }) { Text("${line.number} · ${line.name}") }
                line.sms?.let { MutedText(it) }
            }
            // A server-supplied link opens only as https (the same guard as OAuth links).
            safeAuthorizeUrl(crisis.fallback_url)?.let { url ->
                TextButton(onClick = {
                    helpAction.launch {
                        context.startActivity(android.content.Intent(android.content.Intent.ACTION_VIEW, android.net.Uri.parse(url)))
                    }
                }) { Text("Find a helpline near you") }
            }
            helpAction.error?.let { com.dossiermd.ui.design.WriteError(it) }
            MutedText(crisis.emergency_hint)
        }
    }
}

/**
 * Interactive "Take a questionnaire" flow: instrument picker (when no defaultKey), then
 * each question + its options, a live preview score/band, and Save (POSTs raw answers;
 * the server computes the authoritative score). Mirrors web TakeAssessmentDialog.
 */
@Composable
@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
internal fun TakeAssessmentDialog(
    catalog: List<QuestionnaireDefOut>,
    defaultKey: String?,
    crisis: CrisisResourcesOut? = null,
    onDismiss: () -> Unit,
    onSave: (AssessmentCreate) -> Unit,
    todayDate: java.time.LocalDate = com.dossiermd.ui.todayDate(),
    saving: Boolean = false,
    saveError: String? = null,
    onDraftChanged: () -> Unit = {},
    createWrite: FormWriteState? = null,
    visible: Boolean = true,
    memory: CreateFormMemory? = null,
) {
    var key by rememberField(memory, "key") { defaultKey }
    var attemptDef by remember(memory) { memory?.state<QuestionnaireDefOut?>("attemptDef") { null } ?: mutableStateOf(null) }
    val answers by rememberField(memory, "answers") { mutableStateMapOf<String, Int>() }
    val rawCounts by rememberField(memory, "rawCounts") { mutableStateMapOf<String, String>() }
    var takenOn by rememberField(memory, "takenOn") { todayDate.toString() }
    var notes by rememberField(memory, "notes") { "" }
    var wasVisible by rememberField(memory, "wasVisible") { false }
    // TWIN: iOS TakeAssessmentDialog / web TakeAssessmentDialog's fresh-open generation.
    // A different launcher selection must not replace an unresolved instrument or its answers.
    LaunchedEffect(visible, memory) {
        if (visible && !wasVisible && createWrite?.snapshot == null) {
            key = defaultKey; attemptDef = null
            answers.clear(); rawCounts.clear(); takenOn = todayDate.toString(); notes = ""
        }
        wasVisible = visible
    }
    val def = attemptDef?.takeIf { createWrite?.snapshot != null } ?: catalog.firstOrNull { it.key == key && canStartQuestionnaire(it) }

    if (def == null) {
        if (visible) QuestionnairePickerDialog(catalog = catalog, onPick = {
            onDraftChanged(); answers.clear(); rawCounts.clear(); key = it
        }, onDismiss = onDismiss)
        return
    }

    val score = previewScore(answers)
    val band = bandForScore(def, score)
    val complete = allAnswered(def, answers)
    val fired = firedFlags(def, answers)

    val locked = createWrite?.editsLocked ?: saving
    val close = leaveGuard(createWrite, busy = saving, onDismiss = onDismiss)
    if (visible) FormSheet(
        write = createWrite, page = true,
        onDismissRequest = close,
        confirmButton = {
            // Keep the live summary and actions visible while the questions scroll.
            Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                // Live preview — cosmetic; the server's computed score is canonical.
                androidx.compose.foundation.layout.FlowRow(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text("Score so far: $score / ${def.max_score}", fontWeight = FontWeight.SemiBold)
                    // The badge takes the ESCALATED severity, so a 3/27 PHQ-9 with item 9
                    // endorsed can never render as a calm green "Minimal depression".
                    if (fired.isNotEmpty()) {
                        SeverityBadge(
                            severityWithFlags(band?.severity, fired.map { it.severity }) ?: fired.first().severity,
                            "Needs attention",
                        )
                    } else if (complete && band != null) {
                        SeverityBadge(band.severity, band.label)
                    }
                }
                FormActionMessage(error = saveError, blockedReason = if (createWrite != null) networkFormBlockReason(OfflineState.offline) else null,
                onRetry = createWrite?.takeIf { it.canRetry }?.let { { it.retry() } }, retryEnabled = !saving,
                failureRevision = createWrite?.failureRevision ?: 0,
                onStartNewAfterReview = createWrite?.takeIf { it.phase == WritePhase.PARKED }?.let { { it.startNewAfterReview() } })
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(modifier = Modifier.weight(1f), enabled = !saving, onClick = {
                        if (createWrite?.snapshot != null) close() else if (defaultKey == null) { onDraftChanged(); key = null } else close()
                    }) {
                        Text(if (defaultKey == null) "Back" else "Cancel")
                    }
                    Button(
                        modifier = Modifier.weight(1f),
                        shape = RoundedCornerShape(12.dp),
                        enabled = complete && !locked,
                        onClick = {
                            attemptDef = def
                            onSave(
                                AssessmentCreate(
                                    member_id = "",
                                    questionnaire_key = def.key,
                                    taken_on = takenOn,
                                    answers = answers.toMap(),
                                    notes = notes.ifBlank { null },
                                ),
                            )
                        },
                    ) { Text(if (saving) "Saving…" else "Save") }
                }
            }
        },
        title = { Text(def.name) },
        text = {
            Column(
                Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                MutedText(def.instructions)
                QuestionnaireAttribution(def.attribution)
                val changed = com.dossiermd.ui.design.LocalFormChanged.current
                def.questions.forEachIndexed { qi, q ->
                    Text("${qi + 1}. ${q.text}", fontWeight = FontWeight.Medium)
                    if (q.input == "count") {
                        // Bounded integer answer (e.g. "how many days…"); only an
                        // in-range value lands in `answers` (mirrors the web dialog).
                        val raw = rawCounts[q.id] ?: answers[q.id]?.toString() ?: ""
                        OutlinedTextField(
                            enabled = !locked,
                            value = raw,
                            onValueChange = { text ->
                                rawCounts[q.id] = text
                                val v = text.trim().toIntOrNull()
                                if (v != null && v >= q.count_min && v <= q.count_max) {
                                    answers[q.id] = v
                                } else {
                                    answers.remove(q.id)
                                }
                            },
                            label = { Text("${q.count_min}\u2013${q.count_max}") },
                            singleLine = true,
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }
                    // A count question has no options.
                    q.options.forEach { o ->
                        val selected = answers[q.id] == o.value
                        Row(
                            Modifier
                                .fillMaxWidth()
                                .border(
                                    1.dp,
                                    if (selected) MaterialTheme.colorScheme.primary
                                    else MaterialTheme.colorScheme.outlineVariant,
                                    RoundedCornerShape(12.dp),
                                )
                                .background(
                                    if (selected) MaterialTheme.colorScheme.primary.copy(alpha = 0.10f)
                                    else MaterialTheme.colorScheme.surfaceVariant,
                                    RoundedCornerShape(12.dp),
                                )
                                .selectable(selected=selected, enabled=!locked, role=Role.RadioButton, onClick={ changed(); answers[q.id] = o.value })
                                .defaultMinSize(minHeight=48.dp)
                                .padding(horizontal = 10.dp, vertical = 8.dp),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            // The numeric scoring weight is deliberately NOT shown beside the
                            // label — it invites optimising the answer. The band table below
                            // carries the numbers (twin of web's OptionRadioGroup).
                            Text(o.label, style = MaterialTheme.typography.bodyMedium)
                        }
                    }
                    // Keep an item-triggered warning beside the answer that caused it,
                    // including before the remaining questions have been answered.
                    val itemFlags = fired.filter { it.question_id == q.id }
                    if (itemFlags.isNotEmpty()) {
                        Box(Modifier.semantics { liveRegion = LiveRegionMode.Polite }) {
                            AssessmentFlagCallout(
                                flagLabels = itemFlags.map { it.label to it.advice },
                                anyCrisis = itemFlags.any { it.crisis },
                                bandSeverity = null,
                                category = def.category,
                                crisis = crisis,
                            )
                        }
                    }
                }

                // A severe total still brings up where to get help, where that fits, unless a
                // crisis answer already shows it above.
                if (fired.none { it.crisis } && needsCrisisResources(false, band?.severity, def.category)) {
                    Box(Modifier.semantics { liveRegion = LiveRegionMode.Polite }) {
                        AssessmentFlagCallout(
                            flagLabels = emptyList(),
                            anyCrisis = false,
                            bandSeverity = band?.severity,
                            category = def.category,
                            crisis = crisis,
                        )
                    }
                }
                if (complete) band?.advice?.let {
                    Box(Modifier.semantics { liveRegion = LiveRegionMode.Polite }) { MutedText(it) }
                }

                DateField("Date", takenOn, enabled = !locked) { takenOn = it }
                OutlinedTextField(
                    enabled = !locked,
                    value = notes,
                    onValueChange = { notes = it },
                    label = { Text("Notes (optional)") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                MutedText(def.disclaimer)
            }
        },
    )
}

/**
 * Compact person-screen summary mirroring the web AssessmentsCard: the latest result per
 * instrument + a "Take questionnaire" button reusing the shared TakeAssessmentDialog.
 * Self-contained so PersonScreen reuses one component (one concept, one home).
 */
@Composable
fun AssessmentsPersonSection(
    repo: com.dossiermd.data.DossierMDRepository,
    fid: String,
    memberId: String,
    editable: Boolean,
) = androidx.compose.runtime.key(repo, fid, memberId, formEpoch(repo)) {
    val scope = rememberCoroutineScope()
    var refresh by remember { mutableStateOf(0) }
    var showTake by remember { mutableStateOf(false) }
    var scheduleRetake by remember { mutableStateOf<Pair<String, String>?>(null) }
    var retakeOpen by remember { mutableStateOf(true) }

    val catalogState by load(fid to refresh) { repo.api.questionnaireCatalog(fid) }
    val retainedCatalog = remember(repo, fid, memberId) { AssessmentCatalogState() }
    LaunchedEffect(retainedCatalog, catalogState) { retainedCatalog.accept(catalogState) }
    val loadedCatalog = catalogState?.getOrNull() ?: retainedCatalog.value
    val catalog = loadedCatalog?.questionnaires ?: emptyList()
    // Where to actually get help, keyed on the account country — served with the catalog so
    // the table stays correctable without a client release.
    val crisis = loadedCatalog?.crisis_resources
    val assessmentsState by androidx.compose.runtime.key(repo, fid, memberId) {
        load(Triple(fid, memberId, refresh)) { repo.api.assessments(fid, memberId) }
    }
    val retainedHistory = remember(repo, fid, memberId) { AssessmentHistoryState() }
    LaunchedEffect(retainedHistory, assessmentsState) { retainedHistory.accept(assessmentsState) }
    val loadedHistory = assessmentsState?.getOrNull() ?: retainedHistory.value

    val shortName = remember(catalog) { catalog.associate { it.key to it.short_name } }
    SectionCard("Assessments") {
        if (editable) {
            OutlinedButton(
                onClick = { showTake = true },
                modifier = Modifier.fillMaxWidth(),
                enabled = catalog.any(::canStartQuestionnaire),
            ) { Text("Take questionnaire") }
        }
        if (loadedCatalog == null || catalogState?.isFailure == true) {
            ReadFactSection(catalogState.readFact(), "questionnaires", onRetry = { refresh++ }) { }
        }
        if (loadedCatalog != null) {
        if (assessmentsState?.isFailure == true) {
            ReadFactSection(assessmentsState.readFact(), "this person's assessments", onRetry = { refresh++ }) { }
        }
        if (loadedHistory == null) {
            if (assessmentsState == null) ReadFactSection(assessmentsState.readFact(), "this person's assessments", onRetry = { refresh++ }) { }
        } else {
        // Latest per instrument (rows arrive newest-first).
        val latest = loadedHistory.distinctBy { it.questionnaire_key }
        if (latest.isEmpty()) {
            MutedText("No assessments yet — record a PHQ-9, GAD-7, fall-risk check, and more.")
        } else {
            latest.forEach { a ->
                val def = catalog.find { it.key == a.questionnaire_key }
                RowItem(
                    title = "${shortName[a.questionnaire_key] ?: a.questionnaire_key}  ${a.score}/${a.max_score}",
                    subtitle = fmtDate(a.taken_on),
                    // `severity` arrives ESCALATED by any fired item flag, so a 3/27 PHQ-9
                    // with item 9 endorsed never shows as a calm green band.
                    trailing = { a.severity?.let { SeverityBadge(it, a.interpretation ?: "") } },
                )
                AssessmentFlagCallout(
                    flagLabels = a.flags.map { it.label to it.advice },
                    anyCrisis = a.flags.any { it.crisis },
                    bandSeverity = a.band_severity,
                    category = def?.category,
                    advice = severeAdvice(def, a.score),
                    crisis = crisis,
                )
            }
            MedicalDisclaimer(
                "Screening scores are a starting point for a conversation with a healthcare " +
                    "professional, not a diagnosis.",
            )
        }
        }
        }
    }

    if (catalog.isNotEmpty()) {
        PersistedAssessmentDialog(
            visible = showTake,
            repo = repo, fid = fid, memberId = memberId,
            catalog = catalog,
            defaultKey = null,
            crisis = crisis,
            onDismiss = { showTake = false },
            onSaved = { create ->
                showTake = false
                val sn = catalog.firstOrNull { it.key == create.questionnaire_key }?.short_name
                    ?: create.questionnaire_key
                // TWIN: web TakeAssessmentDialog / iOS AssessmentsScreen. A retained reminder
                // owns its attempt until acknowledged or explicitly reviewed, even after another take.
                if (scheduleRetake == null) scheduleRetake = create.questionnaire_key to sn
                retakeOpen = true
                refresh++
            },
        )
    }

    if (scheduleRetake != null && !retakeOpen) TextButton(onClick = { retakeOpen = true }) { Text("Continue reminder") }
    scheduleRetake?.let { (qkey, sn) ->
        PersistedRetakeDialog(repo, fid, memberId, qkey, sn, open = retakeOpen,
            onDismiss = { retained -> retakeOpen = false; if (!retained) scheduleRetake = null },
            onSaved = { scheduleRetake = null; refresh++ })
    }

}


/**
 * Daily mood check-in — one-tap 0–10 scales for mood / stress / energy, stored as
 * ordinary custom-metric measurements so they chart, correlate (episode Patterns),
 * and ride the archive like any series. TWIN: web AssessmentsPage MoodCheckinCard
 * (the cycle-diary mood note is tracked as an issue).
 */
@Composable
private fun MoodCheckinCard(
    repo: com.dossiermd.data.DossierMDRepository,
    fid: String,
    memberId: String,
    editable: Boolean,
    onOpenTrend: (memberId: String, metricKey: String) -> Unit = { _, _ -> },
    todayDate: LocalDate = LocalDate.now(displayZone()),
    onLogged: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    val today = todayDate.toString()
    var version by remember { mutableStateOf(0) }
    // A second tap before the refetch lands would read a cache with no row for today and
    // CREATE one — the duplicate this card exists to stop. TWIN: web `log.isPending`.
    var busy by remember { mutableStateOf(false) }
    // A successful create does not return its id through the offline-capable wrapper.
    // Keep that scale locked until a read supplies the row to PATCH, including queued saves.
    val awaitingRows = remember(fid, memberId, today) { mutableStateMapOf<String, Int>() }
    val queuedScales = remember(fid, memberId, today) { mutableStateMapOf<String, Boolean>() }
    // Each scale's first rating of the day is a keyed create with its own retained attempt; a
    // lost answer locks that scale and offers Retry of the frozen reading. Corrections PATCH.
    val createMemory = rememberCreateFormMemory(repo, fid, listOf(memberId, today, "mood-checkin"))
    val readings by androidx.compose.runtime.key(fid, memberId, today, version) { load(listOf(Triple(memberId, today, version), displayZone().id)) {
        measurementRequestBounds(start = today.toString(), end = today.toString(), tz = null).let { measurementBounds -> repo.api.measurements(
            fid,
            memberId = memberId,
            metricType = "other",
            start = measurementBounds.start,
            end = measurementBounds.end, tz = measurementBounds.tz,
) }
    } }

    // The LATEST reading for the scale, not the first the API happens to return. Tapping 3
    // then 8 used to leave the card showing 3 — the value the user had just changed their
    // mind about. TWIN: web/iOS MoodCheckinCard.
    fun todayReading(name: String): com.dossiermd.data.MeasurementOut? = readings?.getOrNull()
        ?.filter { (it.custom_metric ?: "").lowercase() == name }
        ?.maxByOrNull { it.measured_at }

    fun todayValue(name: String): Int? = awaitingRows[name] ?: todayReading(name)?.value?.toInt()
    LaunchedEffect(readings) {
        awaitingRows.keys.toList().filter { todayReading(it) != null }.forEach {
            awaitingRows.remove(it)
            queuedScales.remove(it)
        }
    }

    // Anchors matter: without them "Mood 8" and "Stress 8" read as two good things. Stress
    // runs the other way, so it carries the inverse wording as well as the inverse tint.
    data class Scale(val name: String, val label: String, val low: String, val high: String, val higherIsWorse: Boolean)
    val scales = listOf(
        Scale("mood", "Mood", "Low", "Great", false),
        Scale("stress", "Stress", "Calm", "Stressed", true),
        Scale("energy", "Energy", "Drained", "Energised", false),
    )

    var editingScale by remember(memberId) { mutableStateOf<String?>(null) }
    var checkinError by remember(memberId) { mutableStateOf<String?>(null) }
    SectionCard("Daily mood check-in") {
        when {
            readings == null -> MutedText("Loading daily ratings…")
            readings?.isFailure == true -> {
                WriteError("Daily ratings are unavailable. Try again.")
                TextButton(onClick = { version++ }, enabled = !busy) { Text("Retry daily ratings") }
            }
        }
        checkinError?.let { WriteError(it) }
        scales.forEach { scale ->
            val name = scale.name
            val label = scale.label
            val v = todayValue(name)
            val createWrite = createMemory.write("scale-$name")
            val scaleLocked = busy || createWrite.editsLocked
            Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Column(Modifier.weight(1f)) {
                        Text(label + (v?.let { " · $it/10" } ?: when {
                            readings == null -> " · loading…"
                            readings?.isFailure == true -> " · unavailable"
                            else -> " · not yet"
                        }),
                            style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
                        MutedText("${scale.low} → ${scale.high}")
                    }
                    if (editable) TextButton(
                        enabled = !scaleLocked && readings?.isSuccess == true && name !in awaitingRows,
                        onClick = { editingScale = if (editingScale == name) null else name },
                    ) {
                        Text(if (editingScale == name) "Close $label rating" else "Rate $label")
                    }
                }
                if (v != null) LinearProgressIndicator(progress = { v / 10f }, modifier = Modifier.fillMaxWidth(),
                    color = toneColor(if (scale.higherIsWorse) Tone.OCHRE else Tone.TEAL))
                FormActionMessage(createWrite.error, onRetry = createWrite.retryAction,
                    failureRevision = createWrite.failureRevision, onStartNewAfterReview = createWrite.startNewAction)
                if (!editable) TextButton(onClick = { onOpenTrend(memberId, "other:$name") }) { Text("View $label trend") }
                if (name in awaitingRows) {
                    MutedText(if (queuedScales[name] == true) "Queued — available to edit after sync" else "Saved — refreshing before another edit")
                    TextButton(onClick = { version++ }, enabled = readings != null) { Text("Refresh $label") }
                }
                if (editingScale == name) {
                    TextButton(onClick = { onOpenTrend(memberId, "other:$name") }) { Text("View $label trend") }
            Row(
                Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                (0..10).forEach { i ->
                    FilterChip(
                        selected = v == i,
                        enabled = editable && !scaleLocked && readings?.isSuccess == true && name !in awaitingRows,
                        onClick = {
                            if (scaleLocked || name in awaitingRows || readings?.isSuccess != true) return@FilterChip
                            checkinError = null
                            // Upsert per (member, metric, day): a check-in is ONE answer for one
                            // day, so a second tap corrects it rather than appending a conflicting
                            // point to a series the trend chart and the Patterns engine read.
                            val existing = todayReading(name)
                            if (existing == null) {
                                // Offline-capable quick-log (queued + replayed on transport
                                // failure), frozen once so Retry resends this exact reading.
                                val reading = com.dossiermd.data.MeasurementCreate(
                                    member_id = memberId,
                                    metric_type = "other",
                                    custom_metric = name,
                                    unit = "",
                                    value = i.toDouble(),
                                    // Midday anchor keeps the reading inside this day's window,
                                    // CLAMPED to now so a morning check-in isn't stamped in the
                                    // future (the server's no-future rule 422'd it — the "could
                                    // not save check-in" bug). Shared helper (TWIN: web/iOS
                                    // hydrationMeasuredAt).
                                    measured_at = hydrationMeasuredAt(today),
                                    source = "manual",
                                )
                                createWrite.runKeyed(createWrite.snapshotFor(repo, fid, memberId, "measurements", reading),
                                    write = { frozen ->
                                        // The row says "Queued — available to edit after sync" in
                                        // place, so the headless toast would be a second receipt.
                                        repo.logMeasurement(frozen.owner.familyId, frozen.decoded<com.dossiermd.data.MeasurementCreate>(),
                                            confirmOffline = false, frozenBodyJson = frozen.bodyJson, idempotencyKey = frozen.key, dayLogZone = displayZone())
                                    },
                                    onSuccess = { outcome ->
                                        // Acknowledged creates keep the value while the refetch lands.
                                        awaitingRows[name] = i
                                        queuedScales[name] = outcome == com.dossiermd.data.QuickLogOutcome.SAVED_OFFLINE
                                        version++
                                        onLogged()
                                    })
                                return@FilterChip
                            }
                            busy = true
                            scope.launch {
                                runCatching {
                                    repo.api.updateMeasurement(
                                        fid,
                                        existing.id,
                                        com.dossiermd.data.MeasurementUpdate(value = i.toDouble()),
                                    )
                                }.onSuccess {
                                    // Acknowledged edits need the same protection as creates:
                                    // failed refetch must not discard the value just accepted.
                                    awaitingRows[name] = i
                                    queuedScales[name] = false
                                    version++
                                    onLogged()
                                }
                                    .onFailure {
                                        if (it is kotlinx.coroutines.CancellationException) throw it
                                        checkinError = friendlyWriteError(it, "Could not save check-in.")
                                    }
                                busy = false
                            }
                        },
                        label = { Text(i.toString()) },
                    )
                }
            }
            }
            }
        }
    }
}
