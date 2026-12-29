package com.dossiermd.ui

import com.dossiermd.data.episodeHistory

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Delete
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.FullPageForm
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.SwipeAction
import com.dossiermd.ui.design.SwipeRow
import com.dossiermd.ui.theme.Tone
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.EpisodeCreate
import com.dossiermd.data.EpisodeOut
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.QuickLogOutcome
import com.dossiermd.data.Session
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.design.SectionLoading
import com.dossiermd.ui.design.SegmentedControl
import com.dossiermd.ui.design.WriteError
import kotlinx.coroutines.launch

// Common kinds offered by the log dialog — suggestions, not a closed set (a custom
// kind saves as free text). Two families: recurring flares/attacks of a condition you
// carry, then one-off bouts of ordinary illness (a dose of flu, a stomach bug) — those
// are episodes too, and without them nothing tells you where a week of flu belongs.
// TWIN: web `web/src/lib/episodes.ts` EPISODE_KINDS and iOS `Screens/EpisodesScreen.swift`.
val EPISODE_KINDS = listOf(
    "migraine" to "Migraine",
    "headache" to "Headache",
    "asthma_attack" to "Asthma attack",
    "ibd_flare" to "IBD flare",
    "gut_flare" to "Gut / IBS flare",
    "pain_flare" to "Pain flare",
    "hot_flush" to "Hot flush",
    "night_sweat" to "Night sweat",
    "seizure" to "Seizure",
    "hypo" to "Hypo (low blood sugar)",
    "panic_attack" to "Panic attack",
    "allergy_reaction" to "Allergic reaction",
    "vertigo" to "Vertigo / dizziness",
    "pots_flare" to "POTS flare",
    "flu" to "Flu",
    "cold" to "Cold",
    "covid" to "COVID-19",
    "fever" to "Fever",
    "sore_throat" to "Sore throat",
    "chest_infection" to "Chest infection",
    "stomach_bug" to "Stomach bug",
    "food_poisoning" to "Food poisoning",
    "uti" to "UTI",
    "sprain" to "Sprain / strain",
    "dose_change" to "Medication dose change",
)

/** Plain-language severity band for a 0–10 score. TWIN: web `severityWord`. */
fun episodeSeverityWord(v: Int): String =
    when {
        v == 0 -> "None"
        v <= 3 -> "Mild"
        v <= 6 -> "Moderate"
        else -> "Severe"
    }

/** Kinds where an "aura" flag is meaningful (migraine hub badge). TWIN: web `AURA_KINDS`. */
val EPISODE_AURA_KINDS = setOf("migraine", "headache")

/** TWIN: web `episodeKindLabel`. */
fun episodeKindLabel(kind: String): String =
    EPISODE_KINDS.firstOrNull { it.first == kind }?.second
        ?: kind.replace('_', ' ').replaceFirstChar { it.uppercase() }

/**
 * The calendar day an episode started (YYYY-MM-DD), for the day-grouped surfaces that merge
 * episodes with dated records — the medical-history timeline. Deliberately the LOCAL day (the
 * account timezone), not `started_at.take(10)`: an episode that starts at 23:30 would otherwise
 * be filed under the following UTC day. Matches the local month key the frequency bars use.
 * TWIN: web `episodeDay`, iOS `episodeDay`.
 */
fun episodeDay(e: EpisodeOut): String =
    java.time.Instant.ofEpochMilli(measuredMillis(e.started_at))
        .atZone(displayZone())
        .toLocalDate()
        .toString()

/** TWIN: web `episodeDuration` — "3 h 30 m", or "ongoing" with no end. */
fun episodeDuration(e: EpisodeOut): String {
    if (e.ended_at == null) return "ongoing"
    val ms = measuredMillis(e.ended_at) - measuredMillis(e.started_at)
    if (ms <= 0) return "—"
    val mins = kotlin.math.round(ms / 60_000.0).toInt()
    if (mins < 60) return "$mins m"
    val h = mins / 60
    val m = mins % 60
    return if (m > 0) "$h h $m m" else "$h h"
}

/**
 * The instants a typed episode covers. The date and clock time are what the user SAW on the
 * picker, so they are read in the zone the app renders in ([displayZone] — the account timezone
 * when set, otherwise device-local) and sent as an offset-aware timestamp.
 *
 * A naive `"2026-09-07T23:30:00"` is stored by the server as 23:30 **UTC**
 * (`app/api/episodes.py` `_aware`), so on a UTC+2 phone the episode read back an hour and a day
 * out, landed in the wrong month bucket, and "End now" — which already sends an aware
 * `OffsetDateTime.now()` — was rejected with 422 "ended_at before started_at" until the offset
 * had elapsed. TWIN: web `lib/episodes.ts` and iOS `Screens/EpisodesScreen.swift` `episodeWindow`.
 *
 * [hours] is the typed duration; the end is added as elapsed time, so a night that crosses a DST
 * change still lasts what the user said it lasted. Returns `started to ended` (ended null when
 * the episode is ongoing or the duration is not a positive number).
 */
internal fun episodeWindow(
    date: String,
    time: String,
    hours: Double?,
    zone: java.time.ZoneId = displayZone(),
): Pair<String, String?> {
    val day = java.time.LocalDate.parse(date)
    val clock = runCatching { java.time.LocalTime.parse(time) }.getOrDefault(java.time.LocalTime.NOON)
    val start = java.time.ZonedDateTime.of(day, clock, zone)
    val end = if (hours != null && hours > 0) start.plusMinutes(Math.round(hours * 60)) else null
    fun iso(t: java.time.ZonedDateTime) = t.toOffsetDateTime().withNano(0).toString()
    return iso(start) to end?.let { iso(it) }
}

/** When a dose change on [date] is stamped: midday in the account's zone, so the marker stays on the
 *  day picked, or now while today's midday is still to come. TWIN: web and iOS `doseChangeStart`. */
internal fun doseChangeStart(
    date: String,
    now: java.time.Instant = java.time.Instant.now(),
    zone: java.time.ZoneId = displayZone(),
): String {
    val noon = episodeWindow(date, "12:00", null, zone).first
    val local = now.atZone(zone)
    val early = date == local.toLocalDate().toString() && now.isBefore(java.time.OffsetDateTime.parse(noon).toInstant())
    return if (early) local.toOffsetDateTime().withNano(0).toString() else noon
}

/** A captured-but-unsent episode rendered as the row the synced list would build for it, so it
 *  appears in place with its own start time (`id` is [QueuedWrite.id] — never a server id). */
internal fun queuedEpisodeOut(queued: QueuedWrite<EpisodeCreate>): EpisodeOut = EpisodeOut(
    id = queued.id,
    member_id = queued.body.member_id,
    started_at = queued.body.started_at,
    ended_at = queued.body.ended_at,
    kind = queued.body.kind,
    severity = queued.body.severity,
    notes = queued.body.notes,
    fields = queued.body.fields,
)

data class TriggerCorrelation(val label: String, val r: Double, val n: Int, val episodeDays: Int)

/**
 * "What precedes my episodes?" — prior-day factor values correlated against next-day
 * episode occurrence (point-biserial via `pearson`), gated on n ≥ 8 observed days and
 * ≥ 3 episode days. TWIN: web `web/src/lib/episodes.ts` `episodeTriggerCorrelations`.
 */
fun episodeTriggerCorrelations(
    episodes: List<EpisodeOut>,
    factors: List<Pair<String, Map<String, Double>>>,
): List<TriggerCorrelation> {
    val episodeDays = episodes.map(::episodeDay).toSet()
    fun nextDay(day: String): String =
        java.time.LocalDate.parse(day).plusDays(1).toString()
    val out = mutableListOf<TriggerCorrelation>()
    for ((label, byDay) in factors) {
        val outcome = byDay.keys.associateWith { if (nextDay(it) in episodeDays) 1.0 else 0.0 }
        val (xs, ys) = alignByDay(byDay, outcome)
        val hits = ys.count { it == 1.0 }
        if (xs.size < 8 || hits < 3 || hits == xs.size) continue
        val r = pearson(xs, ys) ?: continue
        out.add(TriggerCorrelation(label, r, xs.size, hits))
    }
    return out.sortedByDescending { kotlin.math.abs(it.r) }
}

/**
 * Episode / flare diary (mirrors the web EpisodesPage): bounded symptom events —
 * started, lasted, how bad, resolved. The kind is encrypted (never Tier-0), so all
 * per-kind filtering happens client-side over the decrypted list.
 */
@Composable
fun EpisodesScreen(
    repo: DossierMDRepository,
    session: Session,
    preselectMemberId: String? = null,
    todayDate: java.time.LocalDate = com.dossiermd.ui.todayDate(),
) {
    val fid = session.activeFamilyId
    val editable = canEdit(session)
    val scope = rememberCoroutineScope()

    var membersRetry by remember { mutableStateOf(0) }
    val members by androidx.compose.runtime.key(fid) { load(fid to membersRetry) { repo.api.members(fid) } }
    // Read-safe: people's names and the picker; a failed roster only drops names.
    val memberList = members?.getOrNull().orEmpty()
    val memberId = preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId
        ?: memberList.firstOrNull()?.id

    if (memberId == null) {
        ScreenColumn("Episodes", eyebrow = "Track · Episodes") {
            ListState(members, empty = "Add a person first.", onRetry = { membersRetry++ }) { SectionLoading() }
        }
        return
    }

    val person = memberList.firstOrNull { it.id == memberId }
    if (members?.isSuccess != true || person == null || person.linked_unit_name != null || !session.flag("episodes")) {
        ScreenColumn("Episodes", eyebrow = "Track · Episodes") {
            if (members?.isSuccess != true) ListState(members, empty = "Add a person first.", onRetry = { membersRetry++ }) { }
            else MutedText("Episodes are unavailable for this person.")
        }
        return
    }
    var refresh by remember { mutableStateOf(0) }
    var kindFilter by remember { mutableStateOf("") }
    var confirmDelete by remember(session.me.id, fid, memberId) { mutableStateOf<EpisodeOut?>(null) }
    // The episode opened from its row, and the one being edited, each as it was when tapped.
    var opened by remember(session.me.id, fid, memberId) { mutableStateOf<EpisodeOut?>(null) }
    var editing by remember(session.me.id, fid, memberId) { mutableStateOf<EpisodeOut?>(null) }
    // One retained create attempt for the logger: the frozen original survives the sheet closing
    // and rotation, its fields lock once sent, and the form closes only once the episode is saved
    // — here or on this device. TWIN: web EpisodesPage AddEpisodeDialog / iOS EpisodesScreen.
    val addMemory = rememberCreateFormMemory(repo, fid, listOf(memberId, "episode-add"))
    val addWrite = rememberCreateFormWrite(repo, fid, "episode-add", memory = addMemory)
    var addOpen by remember(addMemory) { addMemory.state("open") { false } }
    var addReceipt by remember(memberId) { mutableStateOf<CaptureReceipt?>(null) }
    var reviewEpisode by remember(memberId) { mutableStateOf<com.dossiermd.data.offline.OfflineQueue.PendingWrite?>(null) }
    val captureRead = rememberPendingCaptures(repo, fid, session.me.id)
    val captures = captureRead.writes
    OnCaptureConfirmed(captures, fid, setOf("episode")) { refresh++ }
    val episodeWindow by androidx.compose.runtime.key(fid, memberId) { load(Triple(fid, memberId, refresh)) { loadEpisodeHistory(repo, fid, memberId) } }
    // Every page read so far, plus "Load more".
    val episodeHistory = rememberHistoryContinuation(episodeWindow?.getOrNull(), { it.id }) { cursor ->
        loadEpisodeHistory(repo, fid, memberId, cursor)
    }
    val episodes = episodeWindow?.map { episodeHistory.items ?: it.items }
    val sleep by androidx.compose.runtime.key(fid, memberId) { load(Triple(fid, memberId, refresh)) {
        kotlinx.coroutines.withTimeoutOrNull(com.dossiermd.data.offline.OfflinePolicy.READ_DEADLINE_MS) {
            repo.api.sleepEntries(fid, memberId, start = todayDate.minusDays(180).toString(), end = todayDate.toString())
        } ?: throw java.io.IOException("Pattern sleep history timed out")
    } }
    val factorReadings by androidx.compose.runtime.key(fid, memberId) { load(listOf(fid, memberId, refresh, todayDate, displayZone().id)) { loadEpisodeFactors(repo, fid, memberId, todayDate) } }
    val projection = remember(fid, session.me.id, memberId) { com.dossiermd.data.offline.PendingProjection<EpisodeOut>() }
    val saved = projection.baseline(episodes?.getOrNull(), !captureRead.ready ||
        (!OfflineState.shortCircuit && queuedEpisodes(captures.filter { it.willReplay }, fid, memberId).isNotEmpty()), episodes?.isFailure == true)
    val pending = projection.update(captures, saved.orEmpty().map { it.id }.toSet())
    val queuedWrites = queuedEpisodes(pending.filter { it.failureStatus == null }, fid, memberId)
    var mutationError by remember(memberId) { mutableStateOf<String?>(null) }
    var ending by remember(memberId) { mutableStateOf<String?>(null) }

    ScreenColumn("Episodes", eyebrow = "Track · Episodes", intro = "When it started, how long, how it felt.") {
        if (editable) {
            Button(onClick = { if (addWrite.snapshot == null) reviewEpisode = null; addOpen = true }, modifier = Modifier.fillMaxWidth(), shape = RoundedCornerShape(12.dp)) {
                Text("Log episode")
            }
        }
        mutationError?.let { WriteError(it) }
        addReceipt?.text(captures)?.let { MutedText(it) }
        queuedEpisodes(captures.filter { it.failureStatus != null }, fid, memberId).forEach { q ->
            val refused = captures.first { it.idempotencyKey == q.idempotencyKey }
            RefusedCaptureReceipt(repo, refused, "Episode refused: ${episodeKindLabel(q.body.kind)}", "episode",
                reviewLabel = "Review episode", onReview = { if (addWrite.snapshot == null) reviewEpisode = refused; addOpen = true })
            q.body.notes?.let { MutedText(it) }
        }

        // Queued rows ride the loaded list, so an episode captured offline is counted, charted
        // and read exactly where the synced one would be — and the empty state only speaks when
        // there is genuinely nothing, waiting to send included.
        val queuedIds = queuedWrites.map { it.id }.toSet()
        val queuedStatus = queuedWrites.associate { it.id to (it.statusLabel to it.tone) }
        ListState(
            if (saved != null || queuedWrites.isNotEmpty()) Result.success(saved.orEmpty() + queuedWrites.map(::queuedEpisodeOut)) else episodes,
            empty = "No episodes logged. Track bounded events — a migraine attack, an " +
                "asthma flare, a hypo, a week of flu: when it started, how long, how bad.",
            onRetry = { refresh++ },
        ) { list ->
            val kinds = list.map { it.kind }.distinct()
            if (kinds.size > 1 || kindFilter.isNotBlank()) {
                ChipRow(
                    listOf("" to "All") + kinds.map { it to episodeKindLabel(it) },
                    kindFilter,
                ) { kindFilter = it }
            }
            val shown = if (kindFilter.isBlank()) list else list.filter { it.kind == kindFilter }
            val ongoing = shown.filter { it.ended_at == null }
            val past = shown.filter { it.ended_at != null }

            // Severity over time — the shared chart (kind filter applies).
            val points = shown
                .filter { it.severity != null }
                .sortedBy { it.started_at }
                .map { e ->
                    MeasurementOut(
                        id = e.id,
                        member_id = e.member_id,
                        metric_type = "other",
                        unit = "",
                        measured_at = e.started_at,
                        value = e.severity!!.toDouble(),
                        custom_metric = "Severity",
                    )
                }
            val severityContent: @Composable () -> Unit = {
                HomeSparkline(points.map { it.value }, Tone.OCHRE, Modifier.fillMaxWidth().height(52.dp))
                MutedText("${points.size} scored episodes · severity 0–10")
                ExpandSection("Detailed severity chart") { MeasurementChart(points, yLabel = "Severity (0–10)", trendCaption = true) }
            }

            if (ongoing.isNotEmpty()) {
                Box(Modifier.fillMaxWidth().testTag("episodes-ongoing-card")) {
                    SectionCard("Ongoing") {
                        ongoing.forEach { e ->
                            Row(
                                Modifier.fillMaxWidth().padding(vertical = 6.dp),
                                horizontalArrangement = Arrangement.SpaceBetween,
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Column(Modifier.weight(1f).clickable(onClickLabel = "Open") { opened = e }) {
                                    Text(
                                        episodeKindLabel(e.kind),
                                        style = MaterialTheme.typography.bodyLarge,
                                        fontWeight = FontWeight.Medium,
                                    )
                                    MutedText(
                                        listOfNotNull(
                                            "started ${fmtInstant(measuredMillis(e.started_at))}",
                                            e.severity?.let { "severity $it/10" },
                                        ).joinToString(" · "),
                                    )
                                    queuedStatus[e.id]?.let { (label, tone) -> StatusTag(label, tone) }
                                }
                                // A queued episode has no server id yet, so it cannot be ended
                                // here — it ends after it syncs.
                                if (editable && e.id !in queuedIds) {
                                    OutlinedButton(
                                        shape = RoundedCornerShape(12.dp),
                                        enabled = ending == null,
                                        onClick = {
                                            ending = e.id
                                            scope.launch {
                                                runCatching {
                                                    repo.api.updateEpisode(
                                                        fid,
                                                        e.id,
                                                        episodePatch(mapOf("ended_at" to nowIso())),
                                                    )
                                                }.onSuccess { refresh++ }
                                                    .onFailure { mutationError = friendlyWriteError(it, "Could not end episode.") }
                                                ending = null
                                            }
                                        },
                                    ) { Text("End now") }
                                }
                            }
                            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                        }
                        if (points.size > 1) {
                            SectionLabel("Severity over time")
                            severityContent()
                        }
                    }
                }
            }

            if (ongoing.isEmpty() && points.size > 1) {
                SectionCard("Severity over time") { severityContent() }
            }

            // Frequency — episodes per month, last 6 months (TWIN: web episodesPerMonth).
            SectionCard("Frequency (last 6 months)") {
                val now = java.time.YearMonth.from(todayDate)
                // Bucketed by the day the list shows, in the account's zone.
                val monthly = (5 downTo 0).map { back ->
                    val key = now.minusMonths(back.toLong()).toString() // YYYY-MM
                    key to shown.count { episodeDay(it).startsWith(key) }
                }
                val max = maxOf(1, monthly.maxOf { it.second })
                MutedText("Episodes per month")
                Row(
                    Modifier.fillMaxWidth().clearAndSetSemantics { contentDescription = episodeMonthsSpoken(monthly) },
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.Bottom,
                ) {
                    monthly.forEach { (key, count) ->
                        Column(
                            Modifier.weight(1f),
                            horizontalAlignment = Alignment.CenterHorizontally,
                        ) {
                            Text(count.toString(), style = MaterialTheme.typography.labelMedium)
                            Box(
                                Modifier
                                    .fillMaxWidth()
                                    .height(((count.toFloat() / max) * 64 + 2).dp)
                                    .background(
                                        MaterialTheme.colorScheme.primary.copy(alpha = 0.7f),
                                        RoundedCornerShape(topStart = 4.dp, topEnd = 4.dp),
                                    ),
                            )
                            MutedText(episodeMonthLabel(key))
                        }
                    }
                }
            }

            if (past.isNotEmpty()) {
                SectionCard("History") {
                    past.forEach { e ->
                        // Swipe left reveals delete; the dialog below is what actually removes it.
                        SwipeRow(
                            end = if (!editable || e.id in queuedIds) null else SwipeAction(
                                label = "Delete",
                                icon = Icons.Outlined.Delete,
                                tone = Tone.CLAY,
                            ) { confirmDelete = e },
                        ) {
                        Row(
                            Modifier
                                .fillMaxWidth()
                                .clickable(onClickLabel = "Open") { opened = e }
                                .padding(vertical = 6.dp),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Column(Modifier.weight(1f)) {
                                Text(
                                    episodeKindLabel(e.kind) +
                                        (e.severity?.let { " · $it/10" } ?: ""),
                                    style = MaterialTheme.typography.bodyLarge,
                                    fontWeight = FontWeight.Medium,
                                )
                                MutedText(
                                    listOfNotNull(
                                        fmtInstant(measuredMillis(e.started_at)),
                                        episodeDuration(e),
                                        if (e.fields?.get("aura") == "yes") "aura" else null,
                                        e.notes,
                                    ).joinToString(" · "),
                                )
                                queuedStatus[e.id]?.let { (label, tone) -> StatusTag(label, tone) }
                            }
                        }
                        }
                        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                    }
                }
            }
            HistoryContinuation(episodeHistory)
            ExpandSection("Patterns (experimental)") {
                if (sleep?.isFailure == true || factorReadings?.isFailure == true) {
                    MutedText("Patterns unavailable — complete recent history could not be loaded.")
                }
            // "What tends to come before these?" — local, zero egress, honestly framed.
            // Worked out once per read: there can be thousands, and the screen draws again on every tap.
            // Read-safe: patterns are drawn only when both reads landed.
            val readingDays = remember(factorReadings) { measurementDailyFactors(factorReadings?.getOrNull().orEmpty()) }
            val factors = buildList {
                // Read-safe: patterns are drawn only when both reads landed.
                val sleepByDay = sleep?.getOrNull().orEmpty()
                    .filter { it.duration_min != null }
                    .associate { it.night_of to it.duration_min!!.toDouble() / 60 }
                if (sleepByDay.isNotEmpty()) {
                    add("Short/long sleep the night before" to sleepByDay)
                }
                readingDays.forEach { (label,days) ->
                    add("$label the day before" to days)
                }
            }
            val correlations = if (sleep?.isSuccess == true && factorReadings?.isSuccess == true)
                episodeTriggerCorrelations(shown.filter { episodeDay(it) >= todayDate.minusDays(179).toString() }, factors).take(3)
                else emptyList()
            if (correlations.isNotEmpty()) {
                SectionCard("What tends to come before this") {
                    correlations.forEach { c ->
                        Column(Modifier.fillMaxWidth().padding(vertical = 6.dp)) {
                            Text(
                                c.label,
                                style = MaterialTheme.typography.bodyLarge,
                                fontWeight = FontWeight.Medium,
                            )
                            MutedText(
                                "${correlationLabel(c.r)} ${if (c.r > 0) "positive" else "negative"} " +
                                    "association (r = ${"%.2f".format(c.r)}) · ${c.n} days observed · " +
                                    "${c.episodeDays} episode days",
                            )
                        }
                        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                    }
                    MutedText(
                        "Computed on this device over your own data — nothing leaves your record. " +
                            "Correlation is not cause; treat these as questions to explore with a " +
                            "clinician, not answers.",
                    )
                }
            } else if (sleep?.isSuccess == true && factorReadings?.isSuccess == true) {
                MutedText("No clear pattern found yet.")
            }

                MutedText("Last 180 days · complete readings only. Correlation is not cause.")
            }

        }
    }

    if (addOpen) {
        AddEpisodeDialog(
            personName = person.display_name,
            // An unresolved attempt reopens on exactly what was sent.
            initial = (addWrite.snapshot?.decoded<EpisodeCreate>() ?: reviewEpisode?.decodedBody<EpisodeCreate>())?.let {
                EpisodeOut("", memberId, it.started_at, it.ended_at, it.kind, it.severity, it.notes, it.fields)
            },
            busy = addWrite.busy,
            error = addWrite.error,
            createWrite = addWrite,
            onDismiss = { if (!addWrite.busy) { addOpen = false; if (addWrite.snapshot == null) addWrite.clear() } },
            onSave = { draft ->
                // The keyed runner drops a tap while the last one is in flight and retries only
                // the frozen original, so a slow link cannot log the same attack twice.
                var captured: CaptureReceipt? = null
                val minutes = if (draft.ongoing) null else episodeMinutes(draft.duration, draft.unit)
                val (started, ended) = episodeWindow(draft.date, draft.time, minutes?.let { it / 60.0 })
                val body = EpisodeCreate(
                    member_id = memberId, started_at = started, ended_at = ended, kind = draft.kind, severity = draft.severity,
                    notes = draft.notes.trim().ifBlank { null },
                    fields = if (draft.kind in EPISODE_AURA_KINDS && draft.aura) mapOf("aura" to "yes") else null,
                )
                val refused = reviewEpisode
                addWrite.runKeyed(addWrite.snapshotFor(repo, fid, memberId, "episodes", body),
                    write = { frozen ->
                        // A reviewed refusal is replaced by this new intent, never re-keyed.
                        captured = captureWithReceipt { replaceReviewed(repo, refused) {
                            repo.logEpisode(frozen.owner.familyId, frozen.decoded<EpisodeCreate>(), idempotencyKey = frozen.key)
                        } }
                        captured!!.outcome
                    },
                    onSuccess = {
                        addOpen = false
                        reviewEpisode = null
                        addReceipt = captured
                        if (captured?.outcome == QuickLogOutcome.SYNCED) refresh++
                    },
                )
            },
        )
    }

    opened?.let { e ->
        // Also after it has synced: this copy still has the queue's id, which the server doesn't know.
        val changeable = editable && !e.id.startsWith("queued:")
        EpisodeDetailSheet(
            repo, session, e, person.display_name,
            onDismiss = { opened = null },
            onEdit = if (changeable) ({ opened = null; editing = e }) else null,
            onDelete = if (changeable) ({ opened = null; confirmDelete = e }) else null,
        )
    }

    editing?.let { e ->
        val editWrite = rememberFormWrite(listOf(session.me.id, fid, memberId, e.id, "edit"))
        var sent by remember(e.id) { mutableStateOf(emptySet<String>()) }
        AddEpisodeDialog(
            personName = person.display_name,
            initial = e,
            edits = true,
            busy = editWrite.busy,
            error = editWrite.error,
            onDismiss = { if (!editWrite.busy) { editing = null; if (sent.isNotEmpty()) refresh++ } },
            onSave = { draft ->
                val changes = episodeResend(e, sent, episodeChanges(e, draft))
                if (changes.isEmpty()) editing = null
                else {
                    sent = changes.keys
                    editWrite.run("Could not save the episode.",
                        write = { repo.api.updateEpisode(fid, e.id, episodePatch(changes)) },
                        onSuccess = { editing = null; refresh++ })
                }
            },
        )
    }

    confirmDelete?.let { e ->
        val deleteWrite = rememberFormWrite(listOf(session.me.id, fid, memberId, e.id))
        ConfirmDialog(
            title = "Delete this ${episodeKindLabel(e.kind).lowercase()}?",
            body = "This removes the episode from the diary. This can't be undone.",
            confirmLabel = "Delete",
            destructive = true,
            busy = deleteWrite.busy,
            error = deleteWrite.error,
            onDismiss = { if (!deleteWrite.busy) confirmDelete = null },
            onConfirm = {
                deleteWrite.run("Could not delete episode.",
                    write = { repo.api.deleteEpisode(fid, e.id) },
                    onSuccess = { confirmDelete = null; refresh++ })
            },
        )
    }
}

private fun nowIso(): String =
    java.time.OffsetDateTime.now().withNano(0).toString()

/** The one form that logs an episode and, with [edits], changes [initial]. */
@Composable
private fun AddEpisodeDialog(
    personName: String,
    initial: EpisodeOut? = null,
    edits: Boolean = false,
    busy: Boolean = false,
    error: String? = null,
    createWrite: FormWriteState? = null,
    onDismiss: () -> Unit,
    onSave: (EpisodeDraft) -> Unit,
) {
    // Every control locks once an attempt is in flight or unresolved; the sheet still scrolls.
    val locked = createWrite?.editsLocked ?: busy
    val close = leaveGuard(createWrite, busy = busy, onDismiss = onDismiss)
    var draft by remember { mutableStateOf(initial?.let(::episodeDraft) ?: EpisodeDraft(kind = "migraine", date = today(), time = nowClock())) }
    val shownKind = initial?.kind.orEmpty().replace('_', ' ')
    var custom by remember { mutableStateOf(EPISODE_KINDS.none { it.first == draft.kind }) }
    var customKind by remember { mutableStateOf(if (custom) shownKind else "") }
    val openedKind = remember { if (custom) "custom" else draft.kind }

    val finalKind = when {
        !custom -> draft.kind
        initial != null && customKind == shownKind -> initial.kind
        else -> episodeKindValue(customKind)
    }
    val lengthKept = edits && initial != null && keepsEpisodeLength(initial, draft)
    val valid = finalKind.isNotBlank() && draft.date.isNotBlank() &&
        (draft.ongoing || lengthKept || episodeMinutes(draft.duration, draft.unit) != null)

    FullPageForm(
        onDismissRequest = close,
        busy = busy,
        person = {
            Text(
                personName.substringBefore(' ').ifBlank { "Person" },
                modifier = Modifier.padding(horizontal = 12.dp),
                style = MaterialTheme.typography.labelLarge,
            )
        },
        title = { Text(if (edits) "Edit episode" else "Log an episode") },
        confirmButton = {
            Button(
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(12.dp),
                enabled = valid && !locked,
                onClick = { if (!locked) onSave(draft.copy(kind = finalKind)) },
            ) { Text(if (busy) "Saving…" else if (edits) "Save changes" else "Save") }
        },
        text = {
            // No scroll of its own: the entry page already scrolls the body between the pinned
            // header and the pinned Save.
            Column(
                Modifier.fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                MutedText("A bounded event — an attack or flare: when it started, how long, how bad.")
                FormActionMessage(error, onRetry = createWrite.retryAction,
                    failureRevision = createWrite?.failureRevision ?: 0, onStartNewAfterReview = createWrite.startNewAction)
                MutedText("What kind")
                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    // An opened entry's own kind comes first: further along it would be out of sight.
                    (EPISODE_KINDS + ("custom" to "Other…")).sortedBy { it.first != openedKind }.forEach { (value, label) ->
                        FilterChip(
                            enabled = !locked,
                            selected = if (value == "custom") custom else !custom && draft.kind == value,
                            onClick = { custom = value == "custom"; if (!custom) draft = draft.copy(kind = value) },
                            label = { Text(label) },
                        )
                    }
                }
                if (custom) {
                    OutlinedTextField(
                        enabled = !locked,
                        value = customKind,
                        onValueChange = { customKind = it },
                        label = { Text("Kind (e.g. cluster headache)") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
                DateField("Date", draft.date, enabled = !locked) { draft = draft.copy(date = it) }
                TimeField("Start time", draft.time, enabled = !locked) { draft = draft.copy(time = it) }

                MutedText("How bad? (0–10, optional)")
                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    (0..10).forEach { i ->
                        FilterChip(
                            enabled = !locked,
                            selected = draft.severity == i,
                            onClick = { draft = draft.copy(severity = if (draft.severity == i) null else i) },
                            label = { Text(i.toString()) },
                        )
                    }
                }
                draft.severity?.let { MutedText(episodeSeverityWord(it)) }

                MutedText("Status")
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    FilterChip(enabled = !locked, selected = draft.ongoing, onClick = { draft = draft.copy(ongoing = true) }, label = { Text("Ongoing") })
                    FilterChip(enabled = !locked, selected = !draft.ongoing, onClick = { draft = draft.copy(ongoing = false) }, label = { Text("Resolved") })
                }
                if (!draft.ongoing) {
                    MutedText("How long did it last?")
                    Row(
                        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        EPISODE_DURATION_PRESETS.forEach { (label, value, unit) ->
                            FilterChip(
                                enabled = !locked,
                                selected = draft.duration == value && draft.unit == unit,
                                onClick = { draft = draft.copy(duration = value, unit = unit) },
                                label = { Text(label) },
                            )
                        }
                    }
                    SegmentedControl(listOf("minutes" to "Minutes", "hours" to "Hours"), draft.unit,
                        onSelect = { draft = draft.copy(unit = it) }, enabled = !locked)
                    DecimalField(value = draft.duration, label = "Duration (${draft.unit})", onChange = { raw, _ -> draft = draft.copy(duration = raw) },
                        error = if (lengthKept) null else episodeDurationError(draft.duration, draft.unit),
                        modifier = Modifier.fillMaxWidth(), enabled = !locked)
                }
                if (finalKind in EPISODE_AURA_KINDS) {
                    ToggleRow("Aura beforehand?", draft.aura, enabled = !locked) { draft = draft.copy(aura = it) }
                }
                OutlinedTextField(
                    enabled = !locked,
                    value = draft.notes,
                    onValueChange = { draft = draft.copy(notes = it) },
                    label = { Text("Notes (optional)") },
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        },
    )
}
