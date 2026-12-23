package com.dossiermd.ui

import com.dossiermd.data.episodeHistory
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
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
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.ConditionPackDef
import com.dossiermd.data.DailyCheckinCreate
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.EpisodeCreate
import com.dossiermd.data.EpisodeOut
import com.dossiermd.data.StandTestOut
import com.dossiermd.data.DailyCheckinOut
import com.dossiermd.data.EventCreate
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.Session
import com.dossiermd.data.StandTestCreate
import com.dossiermd.data.StandTestReading
import com.dossiermd.data.TriggerFindingOut
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.ui.design.FullPageForm
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.Tone
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import com.dossiermd.data.EventOut
import com.dossiermd.data.MoodPoint
import com.dossiermd.data.ResolvedWindow
import com.dossiermd.data.SupplementIntakeOut
import com.dossiermd.data.SupplementOut
import java.time.Instant
import java.time.LocalDate
import kotlin.math.abs

/**
 * DIY hubs — the tile bodies. The condition panels (carbs, stand test, trigger finder) moved here
 * with the current durable capture flow from the retired fixed page; the glance/panel bodies below
 * render what the resolver returned (or, for self-fetching kinds, fetch like the screens they come
 * from). TWIN surfaces: web hub components, iOS `UI/HubPanels.swift`.
 */

/** Where a tile's "Open …" links go (wired to the nav graph in ui/AppRoot.kt). */
data class HubNav(
    val onOpenDocument: (String) -> Unit = {},
    val onOpenMedications: (String) -> Unit = {},
    val onOpenEpisodes: (String) -> Unit = {},
    val onOpenAssessments: (String) -> Unit = {},
    val onOpenLabs: (String) -> Unit = {},
)

/** Everything a tile renderer needs from its hub screen. */
data class HubTileContext(
    val repo: DossierMDRepository,
    val session: Session,
    val familyId: String,
    val memberId: String,
    val recordId: String?,
    val window: TimeRangeSel,
    val tz: String?,
    val openCheckin: Boolean = false,
    val nav: HubNav = HubNav(),
    val memberName: String? = null,
    val memberIsSelf: Boolean = false,
    val resolvedWindow: ResolvedWindow? = null,
)

/**
 * Daily carbohydrate trend for the diabetes hub — sums each day's logged carbs over the last
 * two weeks and charts it with the shared MeasurementChart. Renders nothing until there are
 * ≥2 days of entries. Reuses the food diary the Nutrition screen writes.
 * TWIN: web `CarbsTrendCard` in pages/ConditionHubPage.tsx.
 */
@Composable
internal fun CarbsPanel(repo: DossierMDRepository, fid: String, memberId: String) {
    val end = todayDate()
    val start = end.minusDays(13)
    var refresh by remember(memberId) { mutableStateOf(0) }
    val captures = rememberPendingCaptures(repo, fid, repo.offlineScope()?.first.orEmpty()).writes
    OnCaptureConfirmed(captures, fid, setOf("food_entry", "meal_preset_log")) { refresh++ }
    val entries by load(listOf(fid, memberId, HubsRefresh.data, refresh, "hub-carbs")) {
        repo.foodHistory(fid, memberId, start.toString(), end.toString()).requireFrom(start.toString())
    }
    // Read-safe: the pending and failed cases return just below.
    val read = entries?.getOrNull()
    val list = read?.rows.orEmpty()
    val waiting = foodWaiting(captures, fid, memberId, start.toString()..end.toString(), read)
    if (entries == null) { CenteredLoader(); return }
    if (entries?.isFailure == true) { MutedText("This tile couldn't be loaded."); return }
    if (list.isEmpty()) { MutedText(if (waiting) FOOD_WAITING else "Nothing logged in this window yet."); return }
    val byDay = sortedMapOf<String, Double>()
    list.forEach { e -> byDay[e.logged_on] = (byDay[e.logged_on] ?: 0.0) + e.nutrients.carbs_g }
    val points = byDay.entries.map { (day, carbs) ->
        MeasurementOut(
            id = day,
            member_id = memberId,
            metric_type = "other",
            unit = "g",
            measured_at = "${day}T12:00:00",
            value = kotlin.math.round(carbs),
        )
    }
    SectionCard("Carbohydrates") {
        MutedText("Daily carbs (g) · last 14 days")
        if (waiting) MutedText(FOOD_WAITING)
        MeasurementChart(points, refLow = null, refHigh = null, yLabel = "Carbs (g)")
    }
}

// A guided active-stand test: capture supine HR, then standing HR at these minutes.
private val STAND_MINUTES = listOf(1, 3, 5, 10)

/**
 * The POTS active-stand test panel: the orthostatic-HR-rise evidence pack (count, average/latest
 * delta, % meeting the ≥30 bpm criterion) + a trend chart + a guided stand-test logger. Framed as
 * organising your own measurements for a clinician — never a diagnosis. All stats are server-side.
 * TWIN: web `components/StandTestPanel.tsx`.
 */
@Composable
internal fun StandTestPanel(
    repo: DossierMDRepository,
    session: Session,
    fid: String,
    memberId: String,
    memberName: String? = null,
    pending: List<OfflineQueue.PendingWrite> = emptyList(),
    captureInstant: () -> String = { Instant.now().toString() },
) {
    var refresh by remember(memberId) { mutableStateOf(0) }
    var logOpen by remember { mutableStateOf(false) }
    var receipt by remember(memberId) { mutableStateOf<CaptureReceipt?>(null) }
    val standMemory = rememberCreateFormMemory(repo, fid, listOf(memberId, "hub-stand-test"))
    val standWrite = rememberCreateFormWrite(repo, fid, "hub-stand-test", memory = standMemory)
    val captures = rememberPendingCaptures(repo, fid, session.me.id).writes
    OnCaptureConfirmed(captures, fid, setOf("stand_test")) { refresh++ }
    val standRows by load(listOf(fid, memberId, refresh, HubsRefresh.data, "stand-rows")) { repo.api.standTests(fid, memberId) }
    val standProjection = remember(fid, memberId) { com.dossiermd.data.offline.PendingProjection<StandTestOut>() }
    // Read-safe: ids already synced; none known keeps every queued row.
    val queued = queuedStandTests(standProjection.update(pending.ifEmpty { captures }, standRows?.getOrNull().orEmpty().map { it.id }.toSet()), fid, memberId)
    val summaryState by load(listOf(fid, memberId, refresh, HubsRefresh.data, "orthostatic")) {
        repo.api.orthostaticSummary(fid, memberId)
    }
    val s = summaryState?.getOrNull()

    SectionCard("Active-stand test") {
        MutedText(
            "The heart-rate rise from lying to standing, tracked over time — the evidence a " +
                "clinician can review.",
        )
        if (canEdit(session)) {
            OutlinedButton(
                onClick = { standWrite.clear(); receipt = null; logOpen = true },
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("Log a test")
            }
        }
        receipt?.text(captures)?.let { MutedText(it) }
        captures.filter { it.familyId == fid && it.kind == "stand_test" && it.failureStatus != null &&
            runCatching { com.google.gson.Gson().fromJson(it.bodyJson, com.dossiermd.data.StandTestCreate::class.java).member_id == memberId }.getOrDefault(false)
        }.forEach { RefusedCaptureReceipt(repo, it, "Stand test refused", "stand test") }
        queued.forEach { q ->
            HubQueuedRow(
                "Active-stand test",
                listOfNotNull(
                    fmtInstant(measuredMillis(q.body.taken_at)),
                    "resting ${q.body.supine_hr} bpm",
                ).joinToString(" · "),
                q.statusLabel,
                q.tone,
            )
        }
        when {
            summaryState == null -> CenteredLoader()
            summaryState?.isFailure == true -> MutedText("This tile couldn't be loaded.")
            s == null || s.count == 0 -> MutedText(
                if (queued.isEmpty()) {
                    "No stand tests yet. Log one to start building your orthostatic trend."
                } else {
                    "The trend fills in once the test above reaches the server."
                },
            )
            else -> {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    StandTile(Modifier.weight(1f), "Tests", s.count.toString())
                    StandTile(Modifier.weight(1f), "Avg rise", "+${trim(s.avg_peak_delta ?: 0.0)}", "bpm")
                    StandTile(Modifier.weight(1f), "Latest", "+${trim(s.latest_peak_delta ?: 0.0)}", "bpm")
                    StandTile(Modifier.weight(1f), "≥${s.threshold} bpm", "${trim(s.pct_meeting_threshold ?: 0.0)}%")
                }
                val trend = s.trend
                if (trend.size >= 2) {
                    val points = trend.map { t ->
                        MeasurementOut(
                            id = t.date,
                            member_id = memberId,
                            metric_type = "other",
                            custom_metric = "Orthostatic ΔHR",
                            unit = "bpm",
                            measured_at = "${t.date}T12:00:00",
                            value = t.peak_delta,
                        )
                    }
                    MutedText("Standing HR rise (Δbpm) per test")
                    MeasurementChart(
                        points,
                        refLow = null,
                        refHigh = s.threshold.toDouble(),
                        yLabel = "Δ HR (bpm)",
                    )
                }
            }
        }
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        MutedText(
            "This organises your own measurements for a clinician — it is not a diagnosis of " +
                "POTS or any condition.",
        )
    }

    if (logOpen) {
        StandTestDialog(
            memberName = memberName,
            captureInstant = captureInstant,
            saving = standWrite.busy,
            error = standWrite.error,
            createWrite = standWrite, memory = standMemory,
            onDismiss = { if (!standWrite.busy) logOpen = false },
            onSave = { body ->
                // Queued wrapper: a transport failure is captured with an idempotency key, an
                // HTTP rejection still throws and keeps this page open with what was typed.
                var captured: CaptureReceipt? = null
                val draft = body.copy(member_id = memberId)
                standWrite.runKeyed(standWrite.snapshotFor(repo, fid, memberId, "stand-tests", draft),
                    write = { frozen ->
                        captured = captureWithReceipt { repo.logStandTest(frozen.owner.familyId,
                            frozen.decoded<StandTestCreate>(), idempotencyKey = frozen.key) }
                        captured!!.outcome
                    },
                    onSuccess = {
                        standMemory.clearForm()
                        receipt = captured
                        logOpen = false
                        refresh++
                    },
                )
            },
        )
    }
}

@Composable
private fun StandTile(modifier: Modifier, label: String, value: String, unit: String? = null) {
    Column(
        modifier
            .clip(RoundedCornerShape(14.dp))
            .background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.4f))
            .padding(vertical = 12.dp, horizontal = 6.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        Row(verticalAlignment = Alignment.Bottom) {
            Text(value, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
            if (unit != null) {
                Text(
                    " $unit",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
        Text(
            label,
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

/** Guided active-stand test logger — resting/supine HR + standing HR at minutes 1/3/5/10 +
 *  salt/fluids switches. Deltas are computed server-side. TWIN: web `StandTestDialog`.
 *
 *  A full page rather than a centred dialog: six fields and two switches is the reading page's
 *  shape, not a confirmation's, so it takes the same chrome — Close, person, pinned action. It
 *  dismisses only on [onSave] succeeding, so a rejection leaves every reading where it was typed. */
@Composable
private fun StandTestDialog(
    memberName: String? = null,
    captureInstant: () -> String = { Instant.now().toString() },
    saving: Boolean,
    error: String?,
    onDismiss: () -> Unit,
    onSave: (StandTestCreate) -> Unit,
    createWrite: FormWriteState? = null,
    memory: CreateFormMemory? = null,
) {
    var supine by remember(memory) { memory?.state("supine") { "" } ?: mutableStateOf("") }
    val hrs = remember(memory) { memory?.state("hrs") { mutableStateMapOf<Int, String>() }?.value ?: mutableStateMapOf<Int, String>() }
    var salt by remember(memory) { memory?.state("salt") { false } ?: mutableStateOf(false) }
    var fluids by remember(memory) { memory?.state("fluids") { false } ?: mutableStateOf(false) }
    val supineHr = supine.toIntOrNull() ?: 0
    val canSave = supineHr > 0 && STAND_MINUTES.any { (hrs[it]?.toIntOrNull() ?: 0) > 0 }
    val who = memberName.orEmpty()
    val locked = createWrite?.editsLocked ?: saving
    var confirmLeave by remember { mutableStateOf(false) }
    val close = { if (!saving) { if (createWrite?.snapshot != null) confirmLeave = true else onDismiss() } }
    if (confirmLeave) com.dossiermd.ui.design.ConfirmDialog(
        title = "This save hasn't been confirmed. Leave this form?",
        body = "Your details stay here while this page is open. Check your saved history before starting a new entry.",
        confirmLabel = "Leave form", dismissLabel = "Keep editing",
        onConfirm = { confirmLeave = false; onDismiss() }, onDismiss = { confirmLeave = false },
    )
    FullPageForm(
        onDismissRequest = close,
        busy = saving,
        title = { Text("Active-stand test") },
        person = if (who.isNotBlank()) ({ PersonSlot(who) }) else null,
        confirmButton = {
            Button(
                enabled = canSave && !locked,
                modifier = Modifier.fillMaxWidth().heightIn(min = 44.dp),
                shape = RoundedCornerShape(12.dp),
                onClick = {
                    if (saving || !canSave) return@Button
                    onSave(
                        StandTestCreate(
                            member_id = "",
                            taken_at = captureInstant(),
                            supine_hr = supineHr,
                            readings = STAND_MINUTES.mapNotNull { m ->
                                hrs[m]?.toIntOrNull()?.let { StandTestReading(minute = m, hr = it) }
                            },
                            salt = salt,
                            fluids = fluids,
                        ),
                    )
                },
            ) { Text(if (saving) "Saving…" else "Save test") }
        },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                FormActionMessage(error,
                    onRetry = createWrite?.takeIf { it.canRetry }?.let { { it.retry() } },
                    failureRevision = createWrite?.failureRevision ?: 0,
                    onStartNewAfterReview = createWrite?.takeIf { it.phase == WritePhase.PARKED }?.let { { it.startNewAfterReview() } })
                MutedText(
                    "Rest lying down for ~5 minutes and record your resting heart rate. Then " +
                        "stand and record your heart rate at each interval.",
                )
                OutlinedTextField(
                    value = supine,
                    enabled = !locked,
                    onValueChange = { supine = it },
                    label = { Text("Resting (lying) heart rate") },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    modifier = Modifier.fillMaxWidth(),
                )
                Text(
                    "Standing heart rate (bpm)",
                    style = MaterialTheme.typography.bodyMedium,
                    fontWeight = FontWeight.Medium,
                )
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    STAND_MINUTES.forEach { m ->
                        OutlinedTextField(
                            value = hrs[m] ?: "",
                            enabled = !locked,
                            onValueChange = { hrs[m] = it },
                            label = { Text("$m min") },
                            singleLine = true,
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                            modifier = Modifier.weight(1f),
                        )
                    }
                }
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        "Salt-loaded beforehand",
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.weight(1f),
                    )
                    Switch(checked = salt, enabled = !locked, onCheckedChange = { salt = it })
                }
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        "Well-hydrated beforehand",
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.weight(1f),
                    )
                    Switch(checked = fluids, enabled = !locked, onCheckedChange = { fluids = it })
                }
            }
        },
    )
}

/**
 * Trigger / pattern-finder panel inside a condition hub — the honest "unlock at N attacks"
 * progress, then FDR-corrected, tiered associations (association, never cause) once enough
 * attacks are logged, plus a one-tap daily check-in. All stats are computed server-side; this
 * only renders. TWIN: web `components/TriggersPanel.tsx`.
 */
@Composable
internal fun TriggersPanel(
    repo: DossierMDRepository,
    session: Session,
    fid: String,
    memberId: String,
    memberName: String? = null,
    packKey: String,
    recordId: String?,
    openCheckin: Boolean,
    fallbackEpisodeKind: String? = null,
    pending: List<OfflineQueue.PendingWrite> = emptyList(),
    captureInstant: () -> String = { Instant.now().toString() },
) {
    val scope = rememberCoroutineScope()
    var refresh by remember(memberId) { mutableStateOf(0) }
    var checkinOpen by remember { mutableStateOf(false) }
    var checkinReceipt by remember(memberId) { mutableStateOf<CaptureReceipt?>(null) }
    var episodeReceipt by remember(memberId) { mutableStateOf<CaptureReceipt?>(null) }
    val checkinMemory = rememberCreateFormMemory(repo, fid, listOf(memberId, "hub-checkin"))
    val checkinWrite = rememberCreateFormWrite(repo, fid, "hub-checkin", memory = checkinMemory)
    val episodeMemory = rememberCreateFormMemory(repo, fid, listOf(memberId, "hub-episode"))
    val episodeWrite = rememberCreateFormWrite(repo, fid, "hub-episode", memory = episodeMemory)
    val captures = rememberPendingCaptures(repo, fid, session.me.id).writes
    OnCaptureConfirmed(captures, fid, setOf("checkin", "episode")) { refresh++ }
    val checkinRows by load(listOf(fid, memberId, refresh, HubsRefresh.data, "checkin-rows")) { repo.api.dailyCheckins(fid, memberId) }
    val checkinProjection = remember(fid, memberId) { com.dossiermd.data.offline.PendingProjection<DailyCheckinOut>() }
    // Read-safe: ids already synced; none known keeps every queued row.
    val queuedHubCheckins = queuedCheckins(checkinProjection.update(pending.ifEmpty { captures }, checkinRows?.getOrNull().orEmpty().map { it.id }.toSet()), fid, memberId)
    // Deep-link from a check-in reminder opens the logger (mirrors web ?do=checkin).
    LaunchedEffect(openCheckin) {
        if (openCheckin) checkinOpen = true
    }
    val catalog by load(fid to "pack-catalog") { repo.api.conditionPackCatalog(fid) }
    val analysis by load(listOf(fid, memberId, packKey, refresh, HubsRefresh.data, "trigger-analysis")) {
        repo.api.triggerAnalysis(fid, memberId, packKey, days = 180)
    }
    // Is a daily "log your check-in" reminder already set for this person? (One per member —
    // the check-in is one shared row per day, so we don't stack a reminder per condition.)
    val events by load(listOf(fid, memberId, refresh, HubsRefresh.data, "checkin-rem")) {
        repo.api.events(fid, memberId)
    }
    val reminder = events?.getOrNull()?.firstOrNull { it.event_type == "checkin" }
    // The switch is a one-tap create keyed on its target — this person's check-in reminder — and
    // takes a fresh key once the reminder lands: switching it on again after a failed attempt
    // whose answer was lost replays that reminder instead of adding a second.
    val reminderWrite = rememberCreateFormWrite(repo, fid, "checkin-reminder/$memberId")
    // The switch has no form to carry its outcome, so a failure is said under it (web TriggersPanel).
    val pack = catalog?.getOrNull()?.packs?.firstOrNull { it.key == packKey }
    val a = analysis?.getOrNull()

    SectionCard("Trigger patterns") {
        MutedText(
            "What tends to precede an attack — found by comparing the days before your attacks " +
                "to your own typical days.",
        )
        // The pack catalog is vaulted so its capture vocabulary survives a cold offline launch.
        // A supplied fallback can also retain an already-known primary symptom kind.
        val attackKind = pack?.symptom_kinds?.firstOrNull() ?: fallbackEpisodeKind
        if (canEdit(session)) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (attackKind != null) {
                    // One-tap "I had one now" — logs an episode of the pack's primary symptom at
                    // now, so unlock progress ticks up without leaving the hub (editable later).
                    OutlinedButton(
                        enabled = !episodeWrite.editsLocked,
                        onClick = {
                            episodeReceipt = null
                            var captured: CaptureReceipt? = null
                            val draft = EpisodeCreate(member_id = memberId, started_at = captureInstant(), kind = attackKind)
                            episodeWrite.runKeyed(episodeWrite.snapshotFor(repo, fid, memberId, "episodes", draft),
                                write = { frozen ->
                                    captured = captureWithReceipt { repo.logEpisode(frozen.owner.familyId,
                                        frozen.decoded<EpisodeCreate>(), idempotencyKey = frozen.key) }
                                    captured!!.outcome
                                },
                                onSuccess = {
                                    episodeReceipt =
                                        captured
                                    refresh++
                                },
                            )
                        },
                        modifier = Modifier.weight(1f),
                    ) {
                        Text(
                            if (episodeWrite.busy) {
                                "Saving…"
                            } else {
                                "Log ${episodeKindLabel(attackKind).lowercase()}"
                            },
                        )
                    }
                }
                if (pack != null) {
                    OutlinedButton(
                        onClick = { checkinWrite.clear(); checkinReceipt = null; checkinOpen = true },
                        modifier = Modifier.weight(1f),
                    ) {
                        Text("Check in")
                    }
                }
            }
            // The one-tap button has no page to carry its outcome, so it is said here — never
            // silence, and never only a system toast.
            FormActionMessage(episodeWrite.error, onRetry = if (episodeWrite.canRetry) ({ episodeWrite.retry() }) else null,
                failureRevision = episodeWrite.failureRevision,
                onStartNewAfterReview = if (episodeWrite.phase == WritePhase.PARKED) ({ episodeWrite.startNewAfterReview() }) else null)
            episodeReceipt?.text(captures)?.let { MutedText(it) }
            checkinReceipt?.text(captures)?.let { MutedText(it) }
            if (pack != null) Row(
                Modifier.fillMaxWidth().padding(top = 4.dp),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f)) {
                    Text("Remind me to check in daily", style = MaterialTheme.typography.bodyMedium)
                    MutedText("A gentle 8pm nudge — logging is what makes the pattern-finder work.")
                }
                Switch(
                    checked = reminder != null,
                    enabled = !reminderWrite.editsLocked && !OfflineState.offline,
                    onCheckedChange = { on ->
                        if (on) reminderWrite.runKeyed(repo, fid, memberId, "events",
                            EventCreate(member_id = memberId, event_type = "checkin", title = "Daily check-in",
                                record_id = recordId, scheduled_for = today(), scheduled_time = "20:00",
                                timezone = eventTimezone("20:00"),
                                recurrence_interval = 1, recurrence_unit = "day", reminder_days_before = 0),
                            write = { frozen -> repo.api.createEvent(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                            onSuccess = { refresh++ })
                        else reminderWrite.run("Couldn't update the reminder.",
                            write = { reminder?.let { repo.api.deleteEvent(fid, it.id) } }, onSuccess = { refresh++ })

                    },
                )
            }
            if (pack != null) FormActionMessage(reminderWrite.error, onRetry = if (reminderWrite.canRetry) ({ reminderWrite.retry() }) else null, failureRevision = reminderWrite.failureRevision, onStartNewAfterReview = if (reminderWrite.phase == WritePhase.PARKED) ({ reminderWrite.startNewAfterReview() }) else null)
        }
        captures.filter { it.familyId == fid && it.kind in setOf("checkin", "episode") && it.failureStatus != null &&
            runCatching { com.google.gson.JsonParser.parseString(it.bodyJson).asJsonObject["member_id"].asString == memberId }.getOrDefault(false)
        }.forEach { RefusedCaptureReceipt(repo, it, if (it.kind == "checkin") "Check-in refused" else "Episode refused", "entry") }
        // A captured check-in belongs where it was logged, tagged, until it syncs.
        queuedHubCheckins.forEach { q ->
            HubQueuedRow(
                "Check-in",
                listOfNotNull(
                    fmtDate(q.body.logged_on),
                    q.body.stress?.let { "stress $it/5" },
                ).joinToString(" · "),
                q.statusLabel,
                q.tone,
            )
        }
        when {
            analysis == null -> CenteredLoader()
            analysis?.isFailure == true -> MutedText("This tile couldn't be loaded.")
            a?.status == "locked" -> UnlockProgress(a.attacks_logged, a.attacks_needed)
            a?.status == "ready" -> {
                val notable = a.findings.filter { isNotable(it.tier) }
                val insufficient = a.findings.filter { it.tier == "insufficient" }
                if (notable.isEmpty()) {
                    MutedText(
                        "No clear patterns yet across ${a.window_days} days — keep logging attacks " +
                            "and your daily check-in and the analysis will sharpen.",
                    )
                } else {
                    notable.forEach { f -> TriggerFindingRow(f) }
                }
                if (insufficient.isNotEmpty()) {
                    MutedText(
                        "Not enough data yet to assess: " +
                            insufficient.joinToString(", ") { it.label } + ".",
                    )
                }
            }
        }
        pack?.let {
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            // Older saved catalogs can lack this metadata; Gson can leave a non-null DTO field null.
            it.disclaimer?.let { disclaimer -> MutedText(disclaimer) }
        }
    }

    if (checkinOpen && pack != null) {
        CheckinDialog(
            pack = pack,
            memberName = memberName,
            saving = checkinWrite.busy,
            error = checkinWrite.error,
            createWrite = checkinWrite, memory = checkinMemory,
            onDismiss = { if (!checkinWrite.busy) checkinOpen = false },
            onSave = { body ->
                var captured: CaptureReceipt? = null
                val draft = body.copy(member_id = memberId)
                checkinWrite.runKeyed(checkinWrite.snapshotFor(repo, fid, memberId, "daily-checkins", draft),
                    write = { frozen ->
                        captured = captureWithReceipt { repo.logCheckin(frozen.owner.familyId,
                            frozen.decoded<DailyCheckinCreate>(), idempotencyKey = frozen.key) }
                        captured!!.outcome
                    },
                    onSuccess = {
                        checkinMemory.clearForm()
                        checkinReceipt = captured
                        checkinOpen = false
                        refresh++
                    },
                )
            },
        )
    }
}

@Composable
private fun UnlockProgress(logged: Int, needed: Int) {
    val frac = if (needed > 0) (logged.toFloat() / needed).coerceIn(0f, 1f) else 0f
    Column(
        Modifier.fillMaxWidth()
            .clip(RoundedCornerShape(14.dp))
            .background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.4f))
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            "Pattern-finding unlocks at $needed attacks",
            style = MaterialTheme.typography.bodyLarge,
            fontWeight = FontWeight.Medium,
        )
        MutedText(
            "You've logged $logged. We hold results until there are enough attacks to tell a " +
                "real pattern from a coincidence.",
        )
        LinearProgressIndicator(progress = { frac }, modifier = Modifier.fillMaxWidth())
    }
}

@Composable
private fun TriggerFindingRow(f: TriggerFindingOut) {
    Row(
        Modifier.fillMaxWidth().padding(vertical = 8.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalAlignment = Alignment.Top,
    ) {
        Column(Modifier.weight(1f)) {
            Text(f.label, style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Medium)
            MutedText(associationPhrase(f))
        }
        Column(horizontalAlignment = Alignment.End) {
            TierChip(f.tier)
            f.odds_ratio?.let { or ->
                val ci = if (f.ci_low != null && f.ci_high != null) {
                    " (${"%.1f".format(f.ci_low)}–${"%.1f".format(f.ci_high)})"
                } else {
                    ""
                }
                MutedText("${"%.1f".format(or)}×$ci")
            }
        }
    }
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
}

@Composable
private fun TierChip(tier: String) {
    // The shared tag: a tone-tinted fill with foreground text. This was the tier colour at 15%
    // alpha behind the same colour as type — the pairing the redesign measured and removed.
    StatusTag(TIER_LABEL[tier] ?: tier, tierTone(tier))
}

/** Today's check-in — renders the pack's scale (1–5) + toggle fields generically and saves a
 *  check-in through the queued wrapper. TWIN: web `CheckinDialog` in components/TriggersPanel.tsx.
 *
 *  A full page for the same reason the stand test is one: a pack carries several scales and
 *  toggles, which is a form, not a confirmation. It closes only once [onSave] has succeeded. */
@Composable
private fun CheckinDialog(
    pack: ConditionPackDef,
    memberName: String? = null,
    saving: Boolean,
    error: String?,
    onDismiss: () -> Unit,
    onSave: (DailyCheckinCreate) -> Unit,
    createWrite: FormWriteState? = null,
    memory: CreateFormMemory? = null,
) {
    val scales = pack.checkin_fields.filter { it.kind == "scale" }
    val toggleFields = pack.checkin_fields.filter { it.kind == "toggle" }
    val scaleVals = remember(memory) { memory?.state("scaleVals") { mutableStateMapOf<String, Int>() }?.value ?: mutableStateMapOf<String, Int>() }
    val toggles = remember(memory) { memory?.state("toggles") { mutableStateMapOf<String, Boolean>() }?.value ?: mutableStateMapOf<String, Boolean>() }
    val who = memberName.orEmpty()
    val locked = createWrite?.editsLocked ?: saving
    var confirmLeave by remember { mutableStateOf(false) }
    val close = { if (!saving) { if (createWrite?.snapshot != null) confirmLeave = true else onDismiss() } }
    if (confirmLeave) com.dossiermd.ui.design.ConfirmDialog(
        title = "This save hasn't been confirmed. Leave this form?",
        body = "Your details stay here while this page is open. Check your saved history before starting a new entry.",
        confirmLabel = "Leave form", dismissLabel = "Keep editing",
        onConfirm = { confirmLeave = false; onDismiss() }, onDismiss = { confirmLeave = false },
    )
    FullPageForm(
        onDismissRequest = close,
        busy = saving,
        title = { Text("Today's check-in") },
        person = if (who.isNotBlank()) ({ PersonSlot(who) }) else null,
        confirmButton = {
            Button(
                enabled = !locked,
                modifier = Modifier.fillMaxWidth().heightIn(min = 44.dp),
                shape = RoundedCornerShape(12.dp),
                onClick = {
                    if (locked) return@Button
                    onSave(
                        DailyCheckinCreate(
                            member_id = "",
                            logged_on = today(),
                            stress = scaleVals["stress"],
                            toggles = toggles.toMap(),
                        ),
                    )
                },
            ) { Text(if (saving) "Saving…" else "Save check-in") }
        },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                FormActionMessage(error,
                    onRetry = createWrite?.takeIf { it.canRetry }?.let { { it.retry() } },
                    failureRevision = createWrite?.failureRevision ?: 0,
                    onStartNewAfterReview = createWrite?.takeIf { it.phase == WritePhase.PARKED }?.let { { it.startNewAfterReview() } })
                MutedText("How today has been so far — it takes a moment and it is what the pattern-finder reads.")
                scales.forEach { f ->
                    ScaleField(f.label, scaleVals[f.key], !locked) { scaleVals[f.key] = it }
                }
                toggleFields.forEach { f ->
                    Row(
                        Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            f.label,
                            style = MaterialTheme.typography.bodyMedium,
                            modifier = Modifier.weight(1f),
                        )
                        Switch(
                            checked = toggles[f.key] == true,
                            enabled = !locked,
                            onCheckedChange = { toggles[f.key] = it },
                        )
                    }
                }
            }
        },
    )
}

/** The person a hub entry is recorded for. A hub is keyed on ONE record, so the header states
 *  whose entry this is rather than offering a switch the page could not honour. */
@Composable
private fun PersonSlot(name: String) {
    Text(
        name.substringBefore(" "),
        style = MaterialTheme.typography.labelLarge,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = Modifier
            .padding(end = 12.dp)
            .semantics { contentDescription = "Recording for $name" },
    )
}

/**
 * A captured-but-unsent entry, rendered in the hub's own list at the place it was logged
 * — never in a separate tray. The tag states the status in words;
 * the tone is never the only signal.
 */
@Composable
private fun HubQueuedRow(title: String, subtitle: String, statusLabel: String, tone: Tone) {
    Row(
        Modifier.fillMaxWidth().padding(vertical = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text(title, style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Medium)
            if (subtitle.isNotBlank()) MutedText(subtitle)
        }
        StatusTag(statusLabel, tone)
    }
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
}

@Composable
private fun ScaleField(label: String, value: Int?, enabled: Boolean, onChange: (Int) -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Text(label, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            (1..5).forEach { n ->
                FilterChip(
                    selected = value == n,
                    enabled = enabled,
                    onClick = { onChange(n) },
                    label = { Text("$n") },
                )
            }
        }
    }
}

// --- tile bodies ------------------------------------------------------------------------------

/** Glucose tile: time in range, GMI, CV and the AGP from RAW readings over at most
 *  [RAW_TIR_DAYS] (time in range integrates between readings — never from buckets). */
@Composable
internal fun HubGlucosePanel(ctx: HubTileContext) {
    if (OfflineState.offline) {
        MutedText("Individual glucose analytics need a connection.")
        return
    }
    // The hub answer's own zone; without a usable one, the account/device zone — never UTC.
    // TWIN: iOS HubGlucosePanel.
    val zone = ctx.tz?.let { runCatching { java.time.ZoneId.of(it) }.getOrNull() } ?: displayZone()
    val dates = ctx.resolvedWindow?.let { hubWindowDates(it, zone.id) }
    val selected = dates?.let { TimeRangeSel("custom", it.first.toString(), it.second.toString()) } ?: ctx.window
    val window = clampMeasurementWindow(measurementFetchBounds(selected, zone), RAW_TIR_DAYS.toInt())
    val start = java.time.LocalDate.parse(window.startDate)
    val winEnd = java.time.LocalDate.parse(window.endDate)
    val requestStart = ctx.resolvedWindow?.start?.let { maxOf(java.time.OffsetDateTime.parse(it).toInstant(), window.startInstant).toString() } ?: window.start
    val requestEnd = ctx.resolvedWindow?.end?.let { java.time.OffsetDateTime.parse(it).toInstant().plusNanos(1000).toString() } ?: window.end
    val state by load(listOf(ctx.familyId, ctx.memberId, requestStart, requestEnd, zone.id, HubsRefresh.data, "hub-glucose")) {
        ctx.repo.api.measurements(ctx.familyId, ctx.memberId, "blood_glucose", start = requestStart, end = requestEnd, tz = zone.id)
            .filter { com.dossiermd.data.offline.inMeasurementWindow(it.measured_at, requestStart, requestEnd) }
            .also { if (OfflineState.offline) throw java.io.IOException("Individual glucose analytics need a connection.") }
    }

    ListState(
        state,
        empty = "",
        emptyContent = { SectionCard(tileKindLabel("glucose")) { MutedText("No glucose readings in this window yet.") } },
    ) { points ->
        GlucoseAnalyticsCard(
            points.sortedBy { it.measured_at },
            controlledWindow = TimeRangeSel("custom", start.toString(), winEnd.toString()),
            windowNote = "Individual readings since ${fmtDate(start.toString())} — time in range needs every " +
                "reading, so it looks back at most $RAW_TIR_DAYS days.",
        )
    }
}

/** Adherence tile: one intake heatmap per item over the resolved window (the same levels as the
 *  Supplements history dialog — [intakeLevelOf]). */
@Composable
internal fun HubAdherenceBody(
    supplements: List<SupplementOut>,
    intakes: List<SupplementIntakeOut>,
    window: ResolvedWindow,
    tz: String,
) {
    if (supplements.isEmpty()) {
        // TWIN: iOS HubAdherenceBody, web GlanceTileBodies.AdherenceTileBody (also viewer).
        MutedText("No schedule to measure against")
        return
    }
    val zone = java.time.ZoneId.of(tz)
    val today = LocalDate.now(zone)
    val (start, end) = hubWindowDates(window, tz)
    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        supplements.forEach { s ->
            Text(s.name, style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Medium)
            IntakeHeatmap(s, intakes.filter { it.supplement_id == s.id }, start, end, onDayTap = null, statusToday = today)
        }
    }
}

/** Mood tile: average mood + what goes with brighter or harder days — the journal's own insight
 *  math over mood + tags (journal TEXT never reaches a hub payload). */
@Composable
internal fun HubMoodBody(points: List<MoodPoint>) {
    val annotated = points.map { p -> EntryFactors(p.mood, p.tags.map { FactorRef("tag:$it", it, "tag") }) }
    val impacts = moodInsights(annotated).filter { abs(it.delta) >= 0.25 }
    MoodInsightsBody(
        avg = averageMood(points.map { it.mood }),
        ratedDays = points.count { it.mood != null },
        brighter = impacts.filter { it.delta > 0 }.take(4),
        harder = impacts.filter { it.delta < 0 }.take(4),
    )
}

@Composable
internal fun HubAppointmentsBody(events: List<EventOut>) {
    val upcoming = events.filterNot(::isReminderEvent).sortedBy { it.scheduled_for }
    if (upcoming.isEmpty()) {
        MutedText("Nothing booked in this period.")
        return
    }
    upcoming.forEach { e ->
        Column(Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
            Text(e.title, style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Medium)
            MutedText(listOfNotNull(fmtDate(e.scheduled_for), eventTimeLabel(e)).joinToString(" · "))
        }
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
    }
}

@Composable
internal fun HubEpisodesBody(ctx: HubTileContext, kinds: List<String>) {
    var refresh by remember(ctx.familyId, ctx.memberId) { mutableStateOf(0) }
    val captureRead = rememberPendingCaptures(ctx.repo, ctx.familyId, ctx.session.me.id)
    val captures = captureRead.writes
    OnCaptureConfirmed(captures, ctx.familyId, setOf("episode")) { refresh++ }
    val (start, end) = rangeBounds(ctx.window)
    val zone = java.time.ZoneId.of(ctx.tz ?: displayZone().id)
    val startIso = start?.atStartOfDay(zone)?.toInstant()?.toString()
    val endIso = end.plusDays(1).atStartOfDay(zone).toInstant().minusNanos(1).toString()
    val state by load(listOf(ctx.familyId, ctx.memberId, startIso, endIso, refresh, HubsRefresh.data, "hub-episodes")) {
        ctx.repo.api.episodeHistory(ctx.familyId, ctx.memberId, start = startIso, end = endIso).completeOrThrow()
    }
    val projection = remember(ctx.familyId, ctx.session.me.id, ctx.memberId, startIso, endIso) {
        com.dossiermd.data.offline.PendingProjection<EpisodeOut>()
    }
    val saved = projection.baseline(state?.getOrNull(), !captureRead.ready ||
        (!OfflineState.shortCircuit && queuedEpisodes(captures.filter { it.willReplay }, ctx.familyId, ctx.memberId).isNotEmpty()), state?.isFailure == true)
    val queued = queuedEpisodes(projection.update(captures, saved.orEmpty().map { it.id }.toSet()), ctx.familyId, ctx.memberId)
        .filter { q -> (startIso == null || hubInstantMs(q.body.started_at) >= hubInstantMs(startIso)) &&
            hubInstantMs(q.body.started_at) <= hubInstantMs(endIso) }
    val pendingById = queued.associateBy { it.id }
    ListState(
        if (saved != null || queued.isNotEmpty()) Result.success(saved.orEmpty() + queued.map(::queuedEpisodeOut)) else state,
        empty = "", emptyContent = { MutedText("No episodes in this window.") }, onRetry = { refresh++ },
    ) { list ->
        val relevant = list.filter { kinds.isEmpty() || it.kind in kinds }.sortedByDescending { it.started_at }
        if (relevant.isEmpty()) MutedText("No episodes in this window.")
        relevant.take(5).forEach { e ->
            val subtitle = listOfNotNull(fmtInstant(measuredMillis(e.started_at)), e.severity?.let { "severity $it/10" }).joinToString(" · ")
            val pending = pendingById[e.id]
            if (pending != null) {
                HubQueuedRow(episodeKindLabel(e.kind), subtitle, pending.statusLabel, pending.tone)
            } else {
                Column(Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
                    Text(episodeKindLabel(e.kind), style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Medium)
                    MutedText(subtitle)
                }
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            }
        }
    }
    TextButton(onClick = { ctx.nav.onOpenEpisodes(ctx.memberId) }) { Text("All episodes") }
}

@Composable
internal fun HubAssessmentsBody(ctx: HubTileContext, questionnaireKey: String) {
    val bounds = rangeBounds(ctx.window)
    val state by load(listOf(ctx.familyId, ctx.memberId, questionnaireKey, ctx.window, HubsRefresh.data, "hub-assess")) {
        ctx.repo.api.assessments(ctx.familyId, ctx.memberId, questionnaireKey = questionnaireKey, start = bounds.first?.toString(), end = bounds.second.toString())
    }
    ListState(
        state,
        empty = "",
        emptyContent = { MutedText("Nothing taken yet — the ${questionnaireKey.uppercase()} fits this hub.") },
    ) { list ->
        list.sortedByDescending { it.taken_on }.take(5).forEach { a ->
            Column(Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
                Text(
                    "${a.questionnaire_key.uppercase()} — ${a.score}/${a.max_score}",
                    style = MaterialTheme.typography.bodyLarge,
                    fontWeight = FontWeight.Medium,
                )
                MutedText(listOfNotNull(fmtDate(a.taken_on), a.interpretation).joinToString(" · "))
            }
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        }
    }
    TextButton(onClick = { ctx.nav.onOpenAssessments(ctx.memberId) }) { Text("Open assessments") }
}

@Composable
internal fun HubDocumentsBody(ctx: HubTileContext) {
    val recordId = ctx.recordId
    if (recordId == null) {
        MutedText("Link this hub to a condition to show the documents linked to it.")
        return
    }
    val state by featureLoad(ctx.session, listOf("documents"), listOf(ctx.familyId, ctx.memberId, recordId, HubsRefresh.layout, HubsRefresh.data, "hub-docs")) {
        ctx.repo.api.documents(ctx.familyId, memberId = ctx.memberId)
    }
    ListState(state, empty = "", emptyContent = { MutedText("No documents linked to this condition yet.") }) { list ->
        val linked = list.filter { recordId in it.linked_record_ids }
        if (linked.isEmpty()) MutedText("No documents linked to this condition yet.")
        linked.take(6).forEach { d ->
            Column(Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
                TextButton(onClick = { ctx.nav.onOpenDocument(d.id) }) { Text(d.displayName) }
                d.document_date?.let { MutedText(fmtDate(it)) }
            }
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        }
    }
}

/** Screening tile: the Screening screen's coverage engine, scoped to this tile's keys. */
@Composable
internal fun HubScreeningBody(ctx: HubTileContext, keys: List<String>) {
    var refresh by remember { mutableStateOf(0) }
    var scheduling by remember { mutableStateOf<ScreeningDef?>(null) }
    val memberState by load(listOf(ctx.familyId, ctx.memberId, "hub-scr-member")) {
        ctx.repo.api.member(ctx.familyId, ctx.memberId)
    }
    val eventsState by load(listOf(ctx.familyId, ctx.memberId, refresh, HubsRefresh.data, "hub-scr-events")) {
        ctx.repo.api.events(ctx.familyId, ctx.memberId, start = SCREENING_EVENTS_START)
    }
    val defs = SCREENINGS.filter { it.key in keys }
    val m = memberState
    val ev = eventsState
    when {
        defs.isEmpty() -> MutedText("Choose which checks to follow in this tile's settings.")
        m == null || ev == null -> CircularProgressIndicator(Modifier.size(20.dp))
        m.isFailure || ev.isFailure -> MutedText("Couldn't load — pull again later.")
        else -> {
            val deceased = m.getOrThrow().is_deceased
            val plan = screeningPlan(m.getOrThrow(), ev.getOrThrow(), emptyList(), today(), defs)
            // Someone who has died has past checks only: no gaps, and nothing recommended.
            val shown = if (deceased) plan.filter { it.state == ScreeningState.PAST } else plan
            shown.forEach { p ->
                ScreeningRowItem(p, canEdit(ctx.session)) { scheduling = p.def }
            }
            if (deceased) { if (shown.isEmpty()) MutedText(NO_PAST_SCREENINGS) }
            else MutedText("Recommended checks for this condition — your local programme may differ.")
        }
    }
    defs.forEach { def -> androidx.compose.runtime.key(ctx.familyId, ctx.memberId, def.key) {
        val write = rememberCreateFormWrite(ctx.repo, ctx.familyId, listOf(ctx.memberId, def.key))
        if (scheduling?.key == def.key || write.snapshot != null) ScheduleScreeningDialog(def, open = scheduling?.key == def.key, onDismiss = { if (!write.busy && scheduling?.key == def.key) scheduling = null }, busy = write.busy, error = write.error, write = write) { date ->
            write.runKeyed(ctx.repo, ctx.familyId, ctx.memberId, "events",
                        EventCreate(
                            member_id = ctx.memberId,
                            event_type = "screening",
                            title = def.label,
                            scheduled_for = date,
                            reminder_days_before = 30,
                            recurrence_interval = if (def.intervalYears > 0) def.intervalYears else null,
                            recurrence_unit = if (def.intervalYears > 0) "year" else null,
                        ),
                write = { frozen -> ctx.repo.api.createEvent(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                onSuccess = { if (scheduling?.key == def.key) scheduling = null; refresh++ })
        }
    } }
}

/** Medications tile: the chosen items, or every active, unfinished medication when none are chosen. */
@Composable
internal fun HubMedicationsBody(ctx: HubTileContext, ids: List<String>) {
    var refresh by remember(ctx.familyId, ctx.memberId) { mutableStateOf(0) }
    val state by load(listOf(ctx.familyId, ctx.memberId, refresh, SupplementsRefresh.version, HubsRefresh.data, ids, "hub-meds")) {
        ctx.repo.api.supplements(ctx.familyId, ctx.memberId, includeInactive = ids.isNotEmpty(), kind = "medication")
    }
    if (state?.isFailure == true) {
        SectionReadError("This person's medications could not be loaded", onRetry = { refresh++ })
        return
    }
    ListState(state, empty = "", emptyContent = { MutedText("No current medications.") }) { list ->
        val shown = list.filter { s -> if (ids.isEmpty()) s.active && !s.course_complete else s.id in ids }
        if (shown.isEmpty()) MutedText("No current medications.")
        shown.forEach { s ->
            Column(Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
                Text(s.name, style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Medium)
                MutedText(
                    listOfNotNull(
                        s.dose?.let { d -> "${trim(d)}${s.dose_unit?.let { u -> " $u" } ?: ""}" },
                        scheduleSummary(s),
                    ).joinToString(" · "),
                )
            }
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        }
    }
    TextButton(onClick = { ctx.nav.onOpenMedications(ctx.memberId) }) { Text("Open medications") }
}
