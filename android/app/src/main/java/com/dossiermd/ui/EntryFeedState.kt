package com.dossiermd.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import com.dossiermd.data.*
import com.dossiermd.data.AppGson
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.ui.theme.Tone
import com.google.gson.Gson
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import kotlin.math.roundToInt
import kotlinx.coroutines.flow.MutableStateFlow

/** Date-only records retain their recorded day; timed records use the user's display timezone. */
internal fun feedInstant(date: String, zone: ZoneId = displayZone()): Instant =
    runCatching { Instant.parse(date) }.recoverCatching { java.time.OffsetDateTime.parse(date).toInstant() }
        .getOrElse { java.time.LocalDateTime.parse(date).atZone(zone).toInstant() }

internal fun feedDay(date: String, zone: ZoneId = displayZone()): String =
    if ('T' in date) feedInstant(date, zone).atZone(zone).toLocalDate().toString() else LocalDate.parse(date).toString()

internal fun sortFeedEntries(entries: List<FeedEntry>, zone: ZoneId = displayZone()): List<FeedEntry> =
    entries.sortedWith(compareByDescending<FeedEntry> { feedDay(it.date, zone) }
        .thenByDescending { if ('T' in it.date) feedInstant(it.date, zone).toEpochMilli() else Long.MIN_VALUE }.thenBy { it.id })

/** Only failed sources retain their last-good rows; successful deletions must not reappear. */
internal fun retainFailedFeed(previous: EntryFeed?, next: EntryFeed): EntryFeed {
    if (previous == null) return next
    val retained = previous.entries.filter { entry ->
        entry.scope in next.failedScopes || ("people" in next.failedScopes &&
            (entry.scope.startsWith("journal:") || entry.scope.startsWith("workout:")))
    }
    return next.copy(entries = sortFeedEntries((next.entries + retained).distinctBy { it.id }),
        regimens = if ("dose" in next.failedScopes && next.regimens.isEmpty()) previous.regimens else next.regimens,
        retained = retained.size)
}

/**
 * A queued entry the feed cannot draw a row for, but which the SERVER HAS REFUSED — so the
 * user must be able to reach it to retry or discard it, even though there is nothing to render.
 *
 * Carries the idempotency key alone: identifying it needs no body decode, which is what lets
 * one card serve a kind this build does not know AND a domain the user switched off, without
 * naming either.
 */
internal data class UndisplayedRefusal(val idempotencyKey: String, val failureStatus: Int)

internal data class PendingFeedProjection(
    val entries: List<FeedEntry>,
    val undisplayed: Int,
    /** Defaulted, so every existing construction site keeps compiling. */
    val undisplayedRefused: List<UndisplayedRefusal> = emptyList(),
)

/** Status vocabulary for a queued row — words, never only colour. "Queued" (ochre) is waiting
 *  to send; "Needs review" (clay) is a replay the server refused ([OfflineQueue.PendingWrite.failureStatus]). */
internal fun queuedStatusLabel(entry: FeedEntry): String = if (entry.needsReview) "Needs review" else "Queued"
internal fun queuedTone(entry: FeedEntry): Tone = if (entry.needsReview) Tone.CLAY else Tone.OCHRE

/** The decoded view of one queued write while it is being projected. */
private class QueuedBody(
    val write: OfflineQueue.PendingWrite,
    val json: JsonObject,
    val session: Session,
    val regimens: Map<String, SupplementOut>,
    val gson: Gson,
) {
    val id = "queued:${write.idempotencyKey}"
    val captured: String = Instant.ofEpochMilli(write.capturedAtEpochMs).toString()
    fun str(key: String): String? = json.get(key)?.takeUnless { it.isJsonNull }?.asString
    fun num(key: String): Double? = json.get(key)?.takeUnless { it.isJsonNull }?.asDouble
    fun size(key: String): Int? = json.get(key)?.takeIf { it.isJsonArray }?.asJsonArray?.size()
    fun requireFields(vararg fields: String) = require(fields.all { json.has(it) && !json.get(it).isJsonNull })
    fun entry(memberId: String, date: String, title: String, scope: String, source: String? = null, app: String? = null) =
        FeedEntry(id, memberId, date, title, source, queuedSourceLabel(source, app), "",
            queued = true, scope = scope, needsReview = write.failureStatus != null,
            failureStatus = write.failureStatus)
}

/** One replayable kind: which feature flag shows it and how its body reads as a feed row. The
 *  projector returns null when the row belongs to a domain the session has switched off. */
private class QueuedKind(val kind: String, val flag: (Session) -> Boolean, val project: QueuedBody.() -> FeedEntry?)

/** The one place a queued write becomes a feed row. Every kind in the quick-log contract
 * has an entry; a kind this build does not know is COUNTED as
 *  undisplayed, never dropped silently. Titles reuse the domains' own label twins. */
private val QUEUED_KINDS: Map<String, QueuedKind> = listOf(
    QueuedKind("measurement", { it.flag("measurements") }) {
        requireFields("member_id", "metric_type", "value")
        val body = gson.fromJson(json, MeasurementCreate::class.java)
        require(body.member_id.isNotBlank() && body.metric_type.isNotBlank())
        val reading = MeasurementOut(id, body.member_id, body.metric_type, body.unit,
            body.measured_at ?: captured, body.value, body.value2,
            source = body.source ?: "", source_app = body.source_app, custom_metric = body.custom_metric)
        entry(body.member_id, reading.measured_at, "${prettyMetric(body.metric_type, body.custom_metric)} ${reading.display()}",
            "measurement", body.source, body.source_app)
    },
    QueuedKind("sleep", { it.flag("sleep") }) {
        requireFields("member_id", "night_of")
        val body = gson.fromJson(json, SleepEntryCreate::class.java)
        LocalDate.parse(body.night_of)
        entry(body.member_id, body.night_of, "Sleep · ${fmtDuration(body.duration_min)}", "sleep", body.source)
    },
    QueuedKind("dose", { it.flag("medications") }) {
        requireFields("member_id", "name")
        val body = gson.fromJson(json, DoseLogCreate::class.java)
        entry(body.member_id, body.taken_at ?: captured,
            listOfNotNull(body.name, body.amount?.let(::trim), body.unit).joinToString(" "), "ad-hoc-dose", body.source)
    },
    QueuedKind("supplement_intake", { it.flag("medications") || it.flag("supplements") }) {
        val supplementId = Regex("^supplements/([^/]+)/log$").matchEntire(write.pathSuffix)?.groupValues?.get(1)
            ?: error("Unknown regimen path")
        val regimen = regimens[supplementId]
        val hidden = when {
            regimen?.kind == "medication" -> !session.flag("medications")
            regimen != null -> !session.flag("supplements")
            // Without regimen metadata we cannot infer which disabled domain this belongs to.
            else -> !(session.flag("medications") && session.flag("supplements"))
        }
        if (hidden) null else {
            val body = gson.fromJson(json, SupplementIntakeCreate::class.java)
            val date = body.taken_at?.let { if ('T' in it) it else "${body.taken_on}T$it" } ?: body.taken_on ?: captured
            entry(regimen?.member_id.orEmpty(), date,
                // Callers supply only aggregate-visible regimens. An omitted private row must
                // not regain its amount from the queued write body (no iOS/web feed counterpart).
                listOfNotNull(regimen?.name ?: "Dose", body.dose.takeIf { regimen != null }, "taken").joinToString(" "), "dose", body.source)
        }
    },
    QueuedKind("workout", { it.flag("exercise") }) {
        requireFields("member_id", "performed_on")
        val activity = str("activity_type") ?: "strength_training"
        val title = str("title")?.takeIf { it.isNotBlank() } ?: "${activityLabelW(activity)} workout"
        entry(str("member_id")!!, str("started_at") ?: str("performed_on")!!, title, "workout", str("source"))
    },
    QueuedKind("intimacy", { it.flag("intimacy_log") }) {
        requireFields("member_id", "logged_on")
        val activity = str("sexual_activity")?.takeIf { it != "none" }
        entry(str("member_id")!!, str("logged_on")!!, listOfNotNull("Intimacy", activity).joinToString(" · "), "intimacy")
    },
    QueuedKind("food_entry", { it.flag("nutrition") }) {
        requireFields("member_id", "logged_on", "name")
        val kcal = json.get("nutrients")?.takeIf { it.isJsonObject }?.asJsonObject
            ?.get("calories")?.takeUnless { it.isJsonNull }?.asDouble
        entry(str("member_id")!!, str("logged_on")!!,
            listOfNotNull(str("name"), kcal?.let { "${it.roundToInt()} kcal" }).joinToString(" · "), "food", str("source"))
    },
    QueuedKind("meal_preset_log", { it.flag("nutrition") }) {
        requireFields("member_id", "logged_on")
        val meal = str("meal")?.replaceFirstChar { it.uppercase() }
        entry(str("member_id")!!, str("logged_on")!!, listOfNotNull("Saved meal", meal).joinToString(" · "), "food")
    },
    QueuedKind("checkin", { it.flag("condition_hubs") }) {
        requireFields("member_id", "logged_on")
        entry(str("member_id")!!, str("logged_on")!!, "Daily check-in", "checkin")
    },
    QueuedKind("stand_test", { it.flag("condition_hubs") }) {
        requireFields("member_id", "taken_at")
        entry(str("member_id")!!, str("taken_at")!!, "Stand test", "stand-test")
    },
    QueuedKind("episode", { it.flag("episodes") }) {
        requireFields("member_id", "started_at")
        entry(str("member_id")!!, str("started_at")!!, str("kind")?.let(::episodeKindLabel) ?: "Episode", "episode")
    },
    QueuedKind("journal_entry", { it.flag("journal") }) {
        requireFields("member_id", "entry_date")
        LocalDate.parse(str("entry_date"))
        entry(str("member_id")!!, str("entry_date")!!, "Journal note", "journal")
    },
    QueuedKind("cycle_log", { it.flag("cycle") }) {
        requireFields("member_id", "logged_on")
        val symptoms = size("symptoms") ?: 0
        val summary = str("flow")?.let { "${FLOW_LABEL[it] ?: it} flow" }
            ?: symptoms.takeIf { it > 0 }?.let { if (it == 1) "1 symptom" else "$it symptoms" }
            ?: "Day logged"
        entry(str("member_id")!!, str("logged_on")!!, "Cycle · $summary", "cycle")
    },
    QueuedKind("newborn_log", { it.flag("newborn") }) {
        requireFields("member_id", "kind", "started_at")
        val row = NewbornLogOut(id, str("member_id")!!, str("kind")!!, str("started_at")!!, str("ended_at"),
            str("side"), num("volume_ml"), str("diaper"), str("notes"))
        entry(row.member_id, row.started_at, newbornEntryLine(row), "newborn")
    },
    QueuedKind("pregnancy_log", { it.flag("pregnancy") }) {
        requireFields("pregnancy_id", "kind", "started_at")
        val title = when (val kind = str("kind")) {
            "kick_session" -> listOfNotNull("Kick session", num("count")?.roundToInt()?.let { "$it kicks" }).joinToString(" · ")
            "contraction" -> listOfNotNull("Contraction", num("intensity")?.roundToInt()?.let { "intensity $it" }).joinToString(" · ")
            else -> kind!!.replace('_', ' ').replaceFirstChar { it.uppercase() }
        }
        // The body carries only the pregnancy id; the feed shows it without a person until replay.
        entry("", str("started_at")!!, title, "pregnancy")
    },
).associateBy { it.kind }

/** Read-only Android feed projection of the existing encrypted queue. Never consumes or edits it.
 * The native multi-domain feed has no iOS/web twin yet (tracked as an issue). */
internal fun projectQueuedEntries(
    pending: List<OfflineQueue.PendingWrite>, session: Session, regimens: Map<String, SupplementOut>,
): PendingFeedProjection {
    val gson = AppGson
    var undisplayed = 0
    val stranded = mutableListOf<UndisplayedRefusal>()

    // EVERY path that draws no row goes through here, and the two outcomes are mutually
    // exclusive: an entry still waiting to send is COUNTED (Home says so), while one the server
    // has REFUSED becomes a reachable card (only the All-entries feed draws it).
    //
    // The split matters because `undisplayed` has a second consumer: offline Home renders
    // "N saved entries cannot be previewed, but remain queued for syncing". Putting a refused
    // entry into that count would make Home promise a send that will never be attempted.
    // `countWhenUnrefused` preserves each funnel's EXISTING count semantics exactly, which two
    // tests pin deliberately:
    //  * an unknown kind or a corrupt body IS counted ("the feed never pretends it is not there");
    //  * a switched-off domain is NOT — hiding Medications must not leave Home saying "1 entry
    //    can't be previewed", which is the whole point of hiding it.
    // A REFUSED entry becomes reachable either way, because the server will never accept it and
    // only the user can clear it. So `undisplayed` keeps its present value for every input, and
    // this change only ADDS the stranded list.
    fun undisplayable(write: OfflineQueue.PendingWrite, countWhenUnrefused: Boolean) {
        val status = write.failureStatus
        if (status != null) {
            stranded += UndisplayedRefusal(write.idempotencyKey, status)
        } else if (countWhenUnrefused) {
            undisplayed++
        }
    }

    // The familyId filter deliberately does NOT go through `undisplayable`. A foreign-unit
    // entry is never attempted while this unit is active (`drainOfflineQueue` peeks with the
    // owning family), so offering a Retry would clear its failure, remove it from this card and
    // the banner count, and leave it invisible AND undrained — the same "promised a send nothing
    // will attempt" bug the enqueue path already had to fix.
    val entries = pending.filter { it.familyId == session.activeFamilyId }.mapNotNull { write ->
        val kind = QUEUED_KINDS[write.kind]
        if (kind == null) {
            // A kind newer or older than this build stays in the durable queue for its normal
            // replay policy — and is counted, so the feed never pretends it is not there.
            undisplayable(write, countWhenUnrefused = true)
            return@mapNotNull null
        }
        // A switched-off domain drops the row silently, as before — but a REFUSED one is now
        // reachable, because nothing else in the app can clear it.
        if (!kind.flag(session)) {
            undisplayable(write, countWhenUnrefused = false)
            return@mapNotNull null
        }
        try {
            val json = JsonParser.parseString(write.bodyJson).asJsonObject
            // The FIFTH funnel, and the one that mattered most: a projector returning null.
            // Its only producer is the supplement_intake projector's `if (hidden) null`, and
            // that kind's flag lambda is an OR — so the branch above never fires for it, and a
            // refused medication dose was unclearable for the life of the install. Worse,
            // `regimens` comes from the feed read, so a FAILED or offline feed collapses
            // `hidden` and drops EVERY refused dose whenever either domain is off.
            val entry = kind.project(QueuedBody(write, json, session, regimens, gson))
            if (entry == null) {
                undisplayable(write, countWhenUnrefused = false)
                return@mapNotNull null
            }
            feedDay(entry.date) // Reject corrupt timestamps before they reach sorting/rendering.
            entry
        } catch (_: Exception) {
            // A corrupt body remains in the durable queue for its normal replay policy.
            undisplayable(write, countWhenUnrefused = true)
            null
        }
    }
    return PendingFeedProjection(entries, undisplayed, stranded)
}

private fun queuedSourceLabel(source: String?, app: String? = null): String =
    source?.takeIf { it.isNotBlank() }?.let { sourceLabel(it, null, app) } ?: "Source not recorded"

// --- per-kind helpers for the domain lists ------------------------------------------------------
// A domain screen with its own list (journal day view, cycle calendar, newborn day summary,
// episodes list, hub check-ins) merges its queued rows in place with the "Queued"/"Needs review"
// tag, never in a separate tray. Get the snapshot from
// [rememberPendingWrites] and decode it with the helper for the kind; the bodies are the same
// Create DTOs the wrappers in DossierMDRepository sent, so a row is built from them the way the
// synced list builds it from its Out DTO.

/** One captured write, decoded, for a domain list to render at its captured position. */
internal data class QueuedWrite<T>(
    val idempotencyKey: String,
    val capturedAtEpochMs: Long,
    val failureStatus: Int?,
    val body: T,
    /** Copy [OfflineQueue.PendingWrite.willReplay]; never infer it from refusal status.
     *  TWIN: iOS Data/Offline/PendingProjection.swift keeps PendingWrite itself. */
    val willReplay: Boolean,
    /** The entry a sealed journal body is bound to ([OfflineQueue.PendingWrite.sealedEntryId]). */
    val sealedEntryId: String? = null,
) {
    val id: String get() = "queued:$idempotencyKey"
    val statusLabel: String get() = if (failureStatus != null) "Needs review" else "Queued"
    val tone: Tone get() = if (failureStatus != null) Tone.CLAY else Tone.OCHRE
}

private inline fun <reified T> queuedWrites(
    pending: List<OfflineQueue.PendingWrite>, kind: String, familyId: String,
): List<QueuedWrite<T>> {
    val gson = AppGson
    return pending.filter { it.kind == kind && it.familyId == familyId }.mapNotNull { w ->
        // Gson answers a literal `null` body — or an unparseable one — with null, and every caller
        // then reads a field off it. A body we cannot decode stays in the durable queue for its
        // normal replay policy rather than crashing the list that is merging it.
        val body = runCatching { gson.fromJson(w.bodyJson, T::class.java) }.getOrNull()
            ?: return@mapNotNull null
        QueuedWrite(w.idempotencyKey, w.capturedAtEpochMs, w.failureStatus, body, willReplay = w.willReplay, sealedEntryId = w.sealedEntryId)
    }
}

internal fun queuedJournalEntries(pending: List<OfflineQueue.PendingWrite>, familyId: String, memberId: String): List<QueuedWrite<JournalEntryUpsert>> =
    queuedWrites<JournalEntryUpsert>(pending, "journal_entry", familyId).filter { it.body.member_id == memberId }
internal fun queuedCycleLogs(pending: List<OfflineQueue.PendingWrite>, familyId: String, memberId: String): List<QueuedWrite<CycleLogCreate>> =
    queuedWrites<CycleLogCreate>(pending, "cycle_log", familyId).filter { it.body.member_id == memberId }
internal fun queuedIntimacyLogs(pending: List<OfflineQueue.PendingWrite>, familyId: String, memberId: String): List<QueuedWrite<IntimacyLogCreate>> =
    queuedWrites<IntimacyLogCreate>(pending, "intimacy", familyId).filter { it.body.member_id == memberId }
internal fun queuedNewbornLogs(pending: List<OfflineQueue.PendingWrite>, familyId: String, memberId: String): List<QueuedWrite<NewbornLogCreate>> =
    queuedWrites<NewbornLogCreate>(pending, "newborn_log", familyId).filter { it.body.member_id == memberId }
internal fun queuedEpisodes(pending: List<OfflineQueue.PendingWrite>, familyId: String, memberId: String): List<QueuedWrite<EpisodeCreate>> =
    queuedWrites<EpisodeCreate>(pending, "episode", familyId).filter { it.body.member_id == memberId }
internal fun queuedCheckins(pending: List<OfflineQueue.PendingWrite>, familyId: String, memberId: String): List<QueuedWrite<DailyCheckinCreate>> =
    queuedWrites<DailyCheckinCreate>(pending, "checkin", familyId).filter { it.body.member_id == memberId }
internal fun queuedDoses(pending: List<OfflineQueue.PendingWrite>, familyId: String, memberId: String): List<QueuedWrite<DoseLogCreate>> =
    queuedWrites<DoseLogCreate>(pending, "dose", familyId).filter { it.body.member_id == memberId }
internal fun queuedStandTests(pending: List<OfflineQueue.PendingWrite>, familyId: String, memberId: String): List<QueuedWrite<StandTestCreate>> =
    queuedWrites<StandTestCreate>(pending, "stand_test", familyId).filter { it.body.member_id == memberId }
internal fun queuedPregnancyLogs(pending: List<OfflineQueue.PendingWrite>, familyId: String, pregnancyId: String): List<QueuedWrite<PregnancyLogCreate>> =
    queuedWrites<PregnancyLogCreate>(pending, "pregnancy_log", familyId).filter { it.body.pregnancy_id == pregnancyId }
internal fun queuedFoodEntries(pending: List<OfflineQueue.PendingWrite>, familyId: String, memberId: String): List<QueuedWrite<FoodEntryCreate>> =
    queuedWrites<FoodEntryCreate>(pending, "food_entry", familyId).filter { it.body.member_id == memberId }
internal fun queuedMealPresetLogs(pending: List<OfflineQueue.PendingWrite>, familyId: String, memberId: String): List<QueuedWrite<MealPresetLog>> =
    queuedWrites<MealPresetLog>(pending, "meal_preset_log", familyId).filter { it.body.member_id == memberId }
internal fun queuedSleepEntries(pending: List<OfflineQueue.PendingWrite>, familyId: String, memberId: String): List<QueuedWrite<SleepEntryCreate>> =
    queuedWrites<SleepEntryCreate>(pending, "sleep", familyId).filter { it.body.member_id == memberId }
internal fun queuedWorkouts(pending: List<OfflineQueue.PendingWrite>, familyId: String, memberId: String): List<QueuedWrite<WorkoutSessionCreate>> =
    queuedWrites<WorkoutSessionCreate>(pending, "workout", familyId).filter { it.body.member_id == memberId }
internal fun queuedMeasurements(pending: List<OfflineQueue.PendingWrite>, familyId: String, memberId: String): List<QueuedWrite<MeasurementCreate>> =
    queuedWrites<MeasurementCreate>(pending, "measurement", familyId).filter { it.body.member_id == memberId }

/** A queued reading's series identity, so it merges into the same list as the stored rows.
 *  Mirrors [seriesKeyOf], which takes the stored DTO. */
internal fun queuedSeriesKey(body: MeasurementCreate): String =
    if (body.metric_type != "other" || body.custom_metric.isNullOrBlank()) body.metric_type
    else promotedMetricFor(body.custom_metric!!) ?: "other:${body.custom_metric}"

/** The live offline-queue snapshot for the signed-in user, re-read after every durable enqueue
 *  or replay removal ([OfflineQueue.revision]). Empty when no vault is wired. Decoding happens
 *  off the main thread; the queue is never consumed by observing it. A load that THROWS (a
 *  transient cipher failure, never treated as "empty" by [OfflineQueue.ensureLoaded]) keeps the
 *  last snapshot already shown rather than crashing the feed (see `readQueueOrKeep` in
 *  ui/OfflineState.kt); the next revision tick retries. */
@Composable
internal fun rememberPendingWrites(repo: DossierMDRepository, familyId: String, userId: String): List<OfflineQueue.PendingWrite> {
    val queue = remember(repo, familyId, userId) { repo.offlineQueue() }
    val revision by remember(queue) { queue?.revision ?: MutableStateFlow(0L) }.collectAsState()
    var pending by remember(queue) { mutableStateOf(emptyList<OfflineQueue.PendingWrite>()) }
    LaunchedEffect(queue, revision) {
        pending = readQueueOrKeep(queue, current = pending, default = emptyList()) { it.snapshot() }
    }
    return pending
}
