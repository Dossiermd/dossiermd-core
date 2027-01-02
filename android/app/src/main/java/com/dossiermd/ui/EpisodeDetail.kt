package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.EpisodeOut
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.Session
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.EditorDialog
import com.dossiermd.ui.design.EditorPresentation
import com.dossiermd.ui.design.OutlinedButton
import com.google.gson.GsonBuilder
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import java.time.Instant
import java.time.format.DateTimeFormatter

// One episode, opened and edited. TWIN: web `lib/episodes.ts` + `components/EpisodeDetailDialog.tsx`
// and iOS `Screens/EpisodeDetail.swift`.

/** The longest episode that can be typed: 30 days. Anything longer is an ongoing one that ended.
 *  TWIN: web and iOS `EPISODE_MAX_HOURS`. */
internal const val EPISODE_MAX_HOURS = 720

/** Quick-pick durations (label, typed value, unit), so a finished episode is one tap.
 *  TWIN: web and iOS `EPISODE_DURATION_PRESETS`. */
internal val EPISODE_DURATION_PRESETS = listOf(
    Triple("20 min", "20", "minutes"),
    Triple("30 min", "30", "minutes"),
    Triple("1 hour", "1", "hours"),
    Triple("2 hours", "2", "hours"),
)

/** A typed duration in whole minutes ([unit] is "minutes" or "hours"); null unless it is a number
 *  from one minute to [EPISODE_MAX_HOURS]. TWIN: web and iOS `episodeMinutes`. */
internal fun episodeMinutes(raw: String, unit: String): Long? {
    val minutes = (parseNumber(raw) ?: return null) * (if (unit == "hours") 60 else 1)
    return if (minutes <= EPISODE_MAX_HOURS * 60 && Math.round(minutes) >= 1) Math.round(minutes) else null
}

/** What is wrong with a typed duration; null for a good one and for an empty field.
 *  TWIN: web and iOS `episodeDurationError`. */
internal fun episodeDurationError(raw: String, unit: String): String? = when {
    raw.isBlank() || episodeMinutes(raw, unit) != null -> null
    (parseNumber(raw) ?: 0.0) * (if (unit == "hours") 60 else 1) > EPISODE_MAX_HOURS * 60 ->
        "Enter $EPISODE_MAX_HOURS hours (30 days) or less."
    else -> "Enter a positive duration."
}

/** What the form shows and the person can change. [kind] is the stored value. */
internal data class EpisodeDraft(
    val kind: String,
    val date: String,
    val time: String,
    val ongoing: Boolean = false,
    val duration: String = "",
    val unit: String = "minutes",
    val severity: Int? = null,
    val notes: String = "",
    val aura: Boolean = false,
)

/** A stored episode as the form shows it: whole hours as hours, anything else as minutes.
 *  TWIN: web and iOS `episodeDraft`. */
internal fun episodeDraft(e: EpisodeOut): EpisodeDraft {
    val minutes = e.ended_at?.let { Math.round((measuredMillis(it) - measuredMillis(e.started_at)) / 60_000.0) }
    val hours = minutes != null && minutes != 0L && minutes % 60 == 0L
    return EpisodeDraft(
        kind = e.kind,
        date = episodeDay(e),
        time = Instant.ofEpochMilli(measuredMillis(e.started_at)).atZone(displayZone()).format(DateTimeFormatter.ofPattern("HH:mm")),
        ongoing = e.ended_at == null,
        duration = minutes?.let { formatDecimalInput(it / (if (hours) 60.0 else 1.0)) }.orEmpty(),
        unit = if (hours) "hours" else "minutes",
        severity = e.severity,
        notes = e.notes.orEmpty(),
        aura = e.fields?.get("aura") == "yes",
    )
}

/** Whether the draft still holds the episode's own length: it needs no check, so a stored one that
 *  is longer than can be typed doesn't block another change. TWIN: web and iOS. */
internal fun keepsEpisodeLength(e: EpisodeOut, draft: EpisodeDraft): Boolean {
    val was = episodeDraft(e)
    if (draft.ongoing || was.ongoing) return false
    val typed = episodeMinutes(draft.duration, draft.unit)
    return if (typed != null) typed == episodeMinutes(was.duration, was.unit)
    else draft.duration == was.duration && draft.unit == was.unit
}

/** Only what the person changed, for PATCH: an untouched start or length keeps its seconds, a moved
 *  start keeps the length, and every other key in `fields` stays. TWIN: web and iOS
 *  `episodeChanges`. */
internal fun episodeChanges(e: EpisodeOut, draft: EpisodeDraft): Map<String, Any?> {
    val was = episodeDraft(e)
    val changes = linkedMapOf<String, Any?>()
    val moved = draft.date != was.date || draft.time != was.time
    val started = if (moved) episodeWindow(draft.date, draft.time, null).first else e.started_at
    if (moved) changes["started_at"] = started
    if (draft.ongoing) {
        if (e.ended_at != null) changes["ended_at"] = null
    } else {
        val kept = keepsEpisodeLength(e, draft)
        if (moved || !kept) {
            val length = if (kept) measuredMillis(e.ended_at!!) - measuredMillis(e.started_at)
            else (episodeMinutes(draft.duration, draft.unit) ?: 0) * 60_000
            changes["ended_at"] = Instant.ofEpochMilli(measuredMillis(started) + length).toString()
        }
    }
    if (draft.kind != was.kind) changes["kind"] = draft.kind
    if (draft.severity != was.severity) changes["severity"] = draft.severity
    if (draft.notes != was.notes) changes["notes"] = draft.notes.trim().ifEmpty { null }
    // The switch is shown only for some kinds: a new kind without it drops the answer.
    val aura = if (draft.kind in EPISODE_AURA_KINDS) draft.aura else was.aura && draft.kind == was.kind
    if (aura != was.aura) {
        val others = e.fields.orEmpty() - "aura"
        changes["fields"] = (if (aura) others + ("aura" to "yes") else others).ifEmpty { null }
    }
    return changes
}

/** [changes] for a form that already sent the keys in [sent] without a confirmed answer: any of them may
 *  be stored, so one put back as it was is sent as it was. TWIN: iOS `episodeResend`. */
internal fun episodeResend(e: EpisodeOut, sent: Set<String>, changes: Map<String, Any?>): Map<String, Any?> =
    mapOf("started_at" to e.started_at, "ended_at" to e.ended_at, "kind" to e.kind, "severity" to e.severity,
        "notes" to e.notes, "fields" to e.fields).filterKeys { it in sent } + changes

/** [changes] as a PATCH body that keeps its nulls: a null clears a field, and Gson drops them. */
internal fun episodePatch(changes: Map<String, Any?>): RequestBody =
    GsonBuilder().serializeNulls().create().toJson(changes).toRequestBody("application/json; charset=utf-8".toMediaType())

/** The value stored for a typed kind: a listed one's own, else the text itself. */
internal fun episodeKindValue(text: String): String {
    val typed = text.trim().lowercase()
    return EPISODE_KINDS.firstOrNull { it.second.lowercase() == typed }?.first ?: typed.replace(Regex("\\s+"), "_")
}

/** The hour before an episode to the hour after it, or to now while it is ongoing: where its
 *  glucose readings are looked for. TWIN: web and iOS `episodeSurroundings`. */
internal fun episodeSurroundings(e: EpisodeOut, now: Instant = Instant.now()): Pair<Instant, Instant> {
    val hour = 3_600_000L
    return Instant.ofEpochMilli(measuredMillis(e.started_at) - hour) to
        (e.ended_at?.let { Instant.ofEpochMilli(measuredMillis(it) + hour) } ?: now)
}

/** The label under a month's bar: "May", and "Jan 2027" where a year begins.
 *  TWIN: web and iOS `episodeMonthLabel`. */
internal fun episodeMonthLabel(month: String): String =
    fmtMonthName(month.takeLast(2).toInt()) + if (month.endsWith("-01")) " ${month.take(4)}" else ""

/** The month counts in words, for a screen reader. TWIN: web and iOS `episodeMonthsSpoken`. */
internal fun episodeMonthsSpoken(monthly: List<Pair<String, Int>>): String = monthly.joinToString(", ") { (month, count) ->
    "${fmtMonthName(month.takeLast(2).toInt())} ${month.take(4)}: $count ${if (count == 1) "episode" else "episodes"}"
}

/** Everything logged about an episode except its notes, as label and value. */
internal fun episodeFacts(episode: EpisodeOut): List<Pair<String, String>> =
    listOfNotNull(
        "Started" to fmtInstant(measuredMillis(episode.started_at)),
        "Ended" to (episode.ended_at?.let { fmtInstant(measuredMillis(it)) } ?: "Ongoing"),
        episode.ended_at?.let { "Duration" to episodeDuration(episode) },
        episode.severity?.let { "Severity" to "$it/10 · ${episodeSeverityWord(it)}" },
        if (episode.fields?.get("aura") == "yes") "Aura beforehand" to "Yes" else null,
    ) + episode.fields.orEmpty()
        // A stored link to another entry is kept, but its id tells a person nothing.
        .filter { (key, value) -> value.isNotEmpty() && key != "aura" && !key.endsWith("_id") }
        .map { (key, value) -> key.replace('_', ' ').replaceFirstChar { it.uppercase() } to value }

/** One episode, opened: everything logged about it, and the home of its Edit and Delete.
 *  [onEdit] and [onDelete] are null for someone who can't change it. */
@Composable
internal fun EpisodeDetailSheet(
    repo: DossierMDRepository,
    session: Session,
    episode: EpisodeOut,
    personName: String,
    onDismiss: () -> Unit,
    onEdit: (() -> Unit)?,
    onDelete: (() -> Unit)?,
) {
    val facts = episodeFacts(episode)
    EditorDialog(
        presentation = EditorPresentation.Sheet,
        onDismissRequest = onDismiss,
        title = { Text(episodeKindLabel(episode.kind)) },
        intro = personName,
        confirmButton = {
            if (onEdit != null) Button(onClick = onEdit, modifier = Modifier.fillMaxWidth()) { Text("Edit") }
            else OutlinedButton(onClick = onDismiss, modifier = Modifier.fillMaxWidth()) { Text("Close") }
        },
        dismissButton = onDelete?.let { { OutlinedButton(onClick = it) { Text("Delete episode") } } },
        text = {
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                facts.forEach { (label, value) ->
                    Column(Modifier.semantics(mergeDescendants = true) {}) {
                        MutedText(label)
                        Text(value, style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Medium)
                    }
                }
                episode.notes?.takeIf { it.isNotBlank() }?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
                if (episode.kind == "hypo") EpisodeGlucose(repo, session, episode)
            }
        },
    )
}

/** The person's glucose readings around a hypo, read only when asked for. */
@Composable
private fun EpisodeGlucose(repo: DossierMDRepository, session: Session, episode: EpisodeOut) {
    // Fixed when opened: an ongoing episode's window ends then, not a little later on every redraw.
    var window by remember(episode.id) { mutableStateOf<Pair<Instant, Instant>?>(null) }
    var retry by remember { mutableStateOf(0) }
    val (start, end) = window ?: run {
        OutlinedButton(onClick = { window = episodeSurroundings(episode) }) { Text("View glucose readings around this episode") }
        return
    }
    val fid = session.activeFamilyId
    val readings by load(listOf(fid, episode.id, start, end, retry)) { loadEpisodeGlucose(repo, fid, episode.member_id, start, end) }
    val unit = accountGlucoseUnit(session.me)
    Text("Glucose readings around this episode", style = MaterialTheme.typography.titleSmall)
    MutedText("${fmtInstant(start.toEpochMilli())} to ${fmtInstant(end.toEpochMilli())}")
    ListState(readings, empty = "No glucose readings were recorded in this time.", onRetry = { retry++ }) { rows ->
        val shown = rows.mapNotNull { measurementForDisplay(it, unit) }
        val unreadable = rows.size - shown.size
        if (shown.isNotEmpty()) {
            MeasurementChart(
                shown, showControls = false, yLabel = "Blood glucose ($unit)",
                domain = ChartDomain(start.toEpochMilli(), end.toEpochMilli()),
            )
        }
        if (unreadable > 0) MutedText("$unreadable ${if (unreadable == 1) "reading isn't" else "readings aren't"} shown: the unit needs review.")
    }
}

/** Read from the server only, like the pattern readings: the saved offline window is a sample. */
private suspend fun loadEpisodeGlucose(
    repo: DossierMDRepository, family: String, member: String, start: Instant, end: Instant,
): List<MeasurementOut> {
    if (OfflineState.shortCircuit) throw java.io.IOException("Glucose readings are unavailable offline")
    return withTimeoutOrNull(OfflinePolicy.READ_DEADLINE_MS) {
        val bounds = measurementRequestBounds(start = start.toString(), end = end.toString())
        repo.rawApi.measurements(family, memberId = member, metricType = "blood_glucose",
            start = bounds.start, end = bounds.end, maxPoints = 1000, tz = bounds.tz)
    } ?: throw java.io.IOException("Glucose readings timed out")
}
