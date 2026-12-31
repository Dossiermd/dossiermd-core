package com.dossiermd.widget

import android.content.Context
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import com.dossiermd.DevLog
import com.dossiermd.DossierMDApp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.EventOut
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.Session
import com.dossiermd.data.SupplementOut
import com.dossiermd.ui.answeredToday
import com.dossiermd.ui.isReminderEvent
import com.dossiermd.ui.measurementForAccount
import com.dossiermd.ui.measurementComputationKey
import com.dossiermd.ui.SummaryState
import com.dossiermd.ui.drawableBand
import com.dossiermd.ui.readingStatus
import com.dossiermd.ui.summaryForDisplay
import com.dossiermd.ui.visibleSpanScope
import com.dossiermd.ui.metricValueOrNull
import com.dossiermd.ui.display
import com.dossiermd.ui.displayZone
import com.dossiermd.ui.effectiveRange
import com.dossiermd.ui.formatWater
import com.dossiermd.ui.hydrationMl
import com.dossiermd.ui.isDueToday
import com.dossiermd.ui.metricGoodDirection
import com.dossiermd.ui.prettyMetric
import com.dossiermd.ui.scheduleOf
import com.dossiermd.ui.seriesKeyOf
import com.dossiermd.ui.fmtReadingValue
import com.dossiermd.ui.waterQuickAdds
import java.time.OffsetDateTime
import java.util.concurrent.TimeUnit
import kotlin.math.abs
import kotlin.math.roundToInt
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.update

/**
 * Builds the widgets' cached snapshot and pushes it to the placed widgets and the watch.
 *
 * Runs inside the already-authenticated `ReminderWorker` (and after a widget quick-log), so the
 * widget process itself never touches the network or crypto — it only ever reads one JSON blob out
 * of DataStore. Keeping that split is the whole architecture; see CLAUDE.md "glanceable surfaces".
 *
 * The fetches here degrade independently wherever a slice can stand alone. A widget that shows four
 * of its five slices because the sleep call timed out is useful; one that renders empty because a
 * single call failed is a bug report — and so is one that renders a failed read as "nothing due
 * today", which is why the day's two lists (events, medications) keep the last good snapshot
 * instead ([refreshWidget]).
 *
 * **Every read goes to the server over the raw client, never through `repo.api`.** Nearly every
 * caller is headless — `ReminderWorker`, the CGM and Health Connect workers, `CgmLiveService`, a
 * widget tap — and `repo.api` is the screens' read fallback: it answers an unreachable server from
 * the offline vault AND marks the whole process offline. A screen's process has a recovery loop that
 * clears that flag; a headless one has none, so one proxy 502 during a background rebuild left every
 * later `repo.api` call in the process — the CGM broadcast flush, the next widget tap —
 * short-circuited on a network that was fine. (`ReminderWorker`, the replay worker and the vault
 * refresher read `rawApi` for the same reason.) So the snapshot only ever holds what the server said,
 * stamped when it said it, and a read that fails leaves the cached figures as they stand.
 */

/** How many rows a list widget draws — also the cap `WidgetSnapshot.*Total` compensates for. */
internal const val ROWS = 6

/** How many metrics the vitals surfaces carry, and how many points each sparkline gets. */
private const val VITAL_SERIES = 4
private const val SPARK_POINTS = 24

/** Category colour for an event, matching the app's own event-type tones. */
private fun eventTone(type: String): String = when (type) {
    "supplement", "medication" -> "plum"
    "measurement" -> "ochre"
    "sleep" -> "steel"
    "exercise", "class" -> "sage"
    else -> "primary"
}

/** Category colour for a metric — the design's semantic set, resolved once at build time. */
private fun metricTone(metric: String, custom: String?): String = when (metric) {
    "blood_pressure", "temperature" -> "ochre"
    "blood_glucose" -> "steel"
    "steps", "active_calories", "calories_burned", "vo2max" -> "sage"
    "heart_rate", "resting_heart_rate", "hrv", "hrv_sdnn" -> "primary"
    "other" -> if ((custom ?: "").lowercase() == "hydration") "steel" else "primary"
    else -> "primary"
}

/** The measurement-derived slices, which are the only ones a new reading can change. */
private data class MeasurementSlices(
    val measurements: List<WidgetItem>,
    val measurementsTotal: Int,
    val vitals: List<VitalSnap>,
    val water: WaterSnap?,
    /** False when the readings read failed outright: every slice above is then a placeholder (no
     *  readings, 0 ml of water), not data, and must not be stamped as if it were. */
    val readingsOk: Boolean,
    /** When the head reading of [measurements] was taken, and its metric type — see
     *  `WidgetSnapshot.latestReadingAt`. */
    val latestAt: Long,
    val latestMetric: String,
    /** The readings themselves, for the full rebuild's readiness score — the same response, so the
     *  rebuild does not fetch its heaviest read twice. Empty when the read failed. */
    val readings: List<MeasurementOut>,
)

/**
 * Fetch and derive everything a new READING affects — two calls (measurements + the Tier-0 range
 * overrides), against the seven a full refresh makes.
 *
 * This split is what makes a fast glucose path affordable. A CGM posts every few minutes; running
 * the full refresh at that cadence would mean seven network round trips per sync in the
 * background, which is a battery and data cost nobody asked for. The hydration total is folded in
 * because it is derived from the same `measurements` response we already have — free.
 */
/** TWIN: iOS WidgetRefresh.waterSnap — assign instants to the captured account day. */
internal fun widgetHydrationMl(readings: List<MeasurementOut>, window: com.dossiermd.ui.MeasurementWindow): Double = com.dossiermd.ui.hydrationDailyMl(readings
    .filter { it.metric_type == "other" && (it.custom_metric ?: "").trim().lowercase() == "hydration" && com.dossiermd.ui.measurementContains(it.measured_at, window) }) ?: 0.0

private suspend fun loadMeasurementSlices(
    repo: DossierMDRepository,
    session: Session,
    memberId: String,
    window: com.dossiermd.ui.MeasurementWindow,
): MeasurementSlices {
    val formatContext = com.dossiermd.ui.resolveFormatContext(com.dossiermd.ui.accountFormatPreferences(session.me), com.dossiermd.ui.deviceDisplayRuntime())
    val familyId = session.activeFamilyId
    val fetched = runCatching {
        repo.rawApi.measurements(familyId, memberId = memberId, maxPoints = 400, tz = window.tz)
    }
    val readings = fetched.getOrDefault(emptyList())
    val zone = runCatching { java.time.ZoneId.of(window.tz) }.getOrDefault(displayZone())

    val bySeries = readings.groupBy { measurementComputationKey(it) }
    val latestPerSeries = bySeries
        .mapNotNull { (_, rows) -> rows.maxByOrNull { it.measured_at } }
        .sortedByDescending { it.measured_at }

    val items = latestPerSeries.take(ROWS).map { m ->
        val date = com.dossiermd.ui.fmtDate(m.measured_at, formatContext)
        WidgetItem(
            title = prettyMetric(m.metric_type, m.custom_metric),
            sub = listOfNotNull(measurementForAccount(m, session.me)?.display() ?: "Unit needs review — excluded from calculations", date.ifBlank { null }).joinToString(" · "),
            tone = metricTone(m.metric_type, m.custom_metric),
        )
    }

    // Vitals: the most-recently-updated series, each with its own reference band so the sparkline
    // means something. Hydration is excluded — it has its own dedicated surface, and a cumulative
    // daily total charts as a sawtooth that reads as wild instability.
    // Each vital's status, band and delta come from the complete label summary for its
    // latest reading's account date (the SERVER-RESOLVED policy); a failed read keeps the facts
    // and drops only the dependent status — never a local band.
    val vitalOriginals = latestPerSeries.filterNot { it.metric_type == "other" && it.custom_metric == "hydration" }.take(VITAL_SERIES)
    val policies = vitalOriginals.associate { original ->
        original.id to (visibleSpanScope(listOf(original), zone)?.let { scope ->
            // Over the raw client like every widget read (file header): `repo.api` is answered from the vault
            // while the app is known offline and would latch this headless process offline.
            runCatching { repo.measurementSummaryState(familyId, scope, viaRaw = true) }.getOrNull()
        } ?: SummaryState.Unavailable())
    }
    val vitals = widgetApiVitals(latestPerSeries,bySeries,policies,session.me)

    // Hydration: today's total against the nutrition goal, in the family's own units. The goal is
    // a third call, but it changes about once a year — reuse the cached one when we have it.
    val imperial = (session.usage?.nutrition_units ?: "metric") == "imperial"
    val cachedTarget = WidgetSnapshot
        .parse(runCatching { repo.tokens.widgetSnapshot() }.getOrNull())
        .water?.targetMl
    val targetMl = cachedTarget
        ?: runCatching { repo.rawApi.nutritionGoal(familyId, memberId).water_target_ml }.getOrDefault(0)
    val loggedMl = widgetHydrationMl(readings, window)
    val waterOriginals = readings.filter {
        it.metric_type == "other" && (it.custom_metric ?: "").trim().lowercase() == "hydration" &&
            com.dossiermd.ui.measurementContains(it.measured_at, window)
    }
    val hasWaterOriginals = waterOriginals.isNotEmpty()
    val hasCompatibleWater = waterOriginals.any { hydrationMl(it) != null }
    val quick = waterQuickAdds(imperial).first()
    val head = latestPerSeries.firstOrNull()

    return MeasurementSlices(
        measurements = items,
        measurementsTotal = latestPerSeries.size,
        vitals = vitals,
        water = WaterSnap(
            loggedMl = loggedMl.roundToInt(),
            targetMl = targetMl,
            display = if(hasWaterOriginals && !hasCompatibleWater) "Unavailable" else formatWater(loggedMl, imperial),
            unit = if (targetMl > 0) formatWater(targetMl.toDouble(), imperial) else "",
            quickAddMl = quick.second.roundToInt(),
            quickAddLabel = quick.first,
        ),
        readingsOk = fetched.isSuccess,
        latestAt = head?.let { takenAtMs(it.measured_at) } ?: 0L,
        latestMetric = head?.metric_type.orEmpty(),
        readings = readings,
    )
}

/** A reading's `measured_at` as epoch ms, or 0: an unreadable stamp is an unknown age, never "now". */
private fun takenAtMs(measuredAt: String): Long =
    runCatching { OffsetDateTime.parse(measuredAt).toInstant().toEpochMilli() }.getOrDefault(0L)

/**
 * The FAST path: patch only the reading-derived slices into the cached snapshot, then update the
 * widgets and push to the watch.
 *
 * Called whenever a new reading lands — after a CGM or Health Connect sync, on the realtime
 * `measurements` event, and when the app comes to the foreground. Without it the freshest glucose
 * on the phone sat behind the 3-hourly `ReminderWorker` before it reached a widget or a wrist,
 * which is the whole reason this exists.
 *
 * No-ops before there is anything to patch: with no cached snapshot the full refresh has never
 * run, so there is no agenda/meds/readiness to preserve and running this would write a half-empty
 * one over nothing.
 */
suspend fun refreshMeasurements(context: Context, repo: DossierMDRepository, session: Session) {
    val formatContext = com.dossiermd.ui.resolveFormatContext(com.dossiermd.ui.accountFormatPreferences(session.me), com.dossiermd.ui.deviceDisplayRuntime())
    val zone = displayZone(formatContext)
    val memberId = session.selfMemberId ?: return
    val cached = WidgetSnapshot.parse(
        runCatching { repo.tokens.widgetSnapshot() }.getOrNull(),
    )
    // Nothing cached yet — do the real thing once so the other slices exist. Likewise when the day's
    // figures it holds have expired (a new day, or a cache older than the stamps): the widgets say
    // "Not synced today" over those, and this path only patches readings in, so it could never put
    // that right — not even on the refresh that runs when the app is opened. A rebuild that could not
    // read the day publishes nothing; over a cached snapshot the readings are then still patched in
    // below, under their own stamps, or every sync's fresh glucose was dropped with the day's figures
    // — which keep their stamp here, and so go on saying "Not synced today".
    if (cached.familyId.isBlank() || !widgetFreshness(cached, System.currentTimeMillis(), zone).day) {
        if (refreshWidget(context, repo, session) || cached.familyId.isBlank()) return
    }
    // Taken BEFORE `today()`, so the stamp can never fall on a later day than the one the water
    // total below is computed for.
    val startedAt = System.currentTimeMillis()
    val day = com.dossiermd.ui.todayAt(startedAt, formatContext)
    val waterWindow = com.dossiermd.ui.measurementFetchBounds(com.dossiermd.ui.TimeRangeSel("custom", day, day), zone)
    val slices = loadMeasurementSlices(repo, session, memberId, waterWindow)
    // A readings read that FAILED has nothing to patch in: its slices are placeholders, and written
    // over the cache they blanked the widgets' readings and set hydration to 0 ml — which, stamped,
    // would then be vouched for on the wrist. The last good snapshot, and its stamps, stand. This is
    // also the whole offline case: the read is never answered from the vault (see the file header),
    // so older vault readings can no longer roll back a glucose the CGM broadcast patched in.
    if (!slices.readingsOk) {
        DevLog.i(WEAR_LOG_TAG) { "readings read failed: kept the cached snapshot" }
        return
    }
    // Patched into the snapshot as it stands NOW, not as it stood on entry: the readings read is the
    // slow one, and a full rebuild or a tap's local dose count that published meanwhile was written
    // back over with the older copy — yesterday's day figures over today's. Another person's snapshot,
    // or readings a later read has already published, are left as they stand.
    val current = WidgetSnapshot.parse(runCatching { repo.tokens.widgetSnapshot() }.getOrNull())
    if (current.familyId != cached.familyId || current.memberId != cached.memberId ||
        // A stamp later than now is a clock that was set back, not a later read (as in `refreshWidget`).
        (current.readingsSyncedAt > startedAt && current.readingsSyncedAt <= System.currentTimeMillis())
    ) {
        DevLog.i(WEAR_LOG_TAG) { "a newer snapshot landed during the readings read: kept it" }
        return
    }
    val snapshot = current.copy(
        measurements = slices.measurements,
        measurementsTotal = slices.measurementsTotal,
        vitals = slices.vitals,
        water = slices.water ?: current.water,
        zone = zone.id,
        readingsSyncedAt = startedAt,
        latestReadingAt = slices.latestAt,
        latestReadingMetric = slices.latestMetric,
    )
    // Same rule as `refreshWidget`: every fetch above swallows its own cancellation, so a refresh
    // cancelled mid-flight — the foreground job re-keyed, `CgmLiveService` stopping — would run on
    // and publish what it had. A cancelled refresh publishes nothing.
    currentCoroutineContext().ensureActive()
    runCatching { repo.tokens.setWidgetSnapshot(snapshot.toJson()) }
    // The reading VALUE used to be interpolated here, at Log.i, in release: a CGM feed ran this
    // about once a minute (privacy-egress-07). The count is the diagnostic; the value never was.
    DevLog.i(WEAR_LOG_TAG) { "fast refresh: ${snapshot.measurementsTotal} series" }
    updateAllWidgets(context)
    // The render swallows a cancellation too, and a sign-out has already blanked the watch by then.
    currentCoroutineContext().ensureActive()
    runCatching { pushSnapshot(context, repo, snapshot) }
}

/**
 * Patch ONE freshly-received glucose reading into the cached snapshot, with no network at all.
 *
 * This is the point of the pushed-broadcast path. `refreshMeasurements` is already the "fast"
 * refresh, but it still costs two API round trips; a broadcast feed delivers a reading about every
 * minute, and re-fetching the series each time would be absurd. So a pushed reading updates the
 * glanceable surfaces **locally and immediately** — the wrist moves in seconds — while the actual
 * POST is batched behind the receiver's debounce. The next `refreshMeasurements` reconciles
 * against the server and overwrites whatever we patched here, so a dropped/rejected reading
 * self-corrects rather than sticking.
 *
 * No-ops with no cached snapshot: the full refresh has never run, so there is no agenda/meds to
 * preserve and writing one now would leave a half-empty snapshot over nothing (same rule as
 * [refreshMeasurements]).
 */
suspend fun applyGlucoseReading(
    context: Context,
    repo: DossierMDRepository,
    mgdl: Double,
    at: java.time.Instant,
) {
    val cached = WidgetSnapshot.parse(runCatching { repo.tokens.widgetSnapshot() }.getOrNull())
    if (cached.familyId.isBlank()) return

    val vital = cached.vitals.firstOrNull { it.key == GLUCOSE_KEY }
    // The unit the user actually sees. Taken from the existing series when we have one, else the
    // unit `buildGlucoseDrafts` posts — never hardcoded, or a mg/dL user's widget would silently
    // switch units the moment a broadcast arrived.
    val unit = vital?.unit?.ifBlank { null } ?: GLUCOSE_FALLBACK_UNIT
    val value = metricValueOrNull("blood_glucose",mgdl,"mg/dL",unit) ?: return
    // The canonical reading figure (web `formatReading`), the same text a full refresh writes.
    val shown = fmtReadingValue(value)
    val formatContext = repo.storedDisplayContext()
    val date = com.dossiermd.ui.fmtDate(at.toString(), formatContext)

    // Only touch the head row when it is ALREADY the glucose row. Promoting it here would invent
    // an ordering the next full refresh disagrees with (it orders by measured_at across series).
    val glucoseTitle = prettyMetric(GLUCOSE_KEY, null)
    val patchesHead = cached.measurements.firstOrNull()?.title == glucoseTitle
    val measurements = cached.measurements.mapIndexed { i, item ->
        if (i == 0 && patchesHead) {
            item.copy(sub = listOfNotNull("$shown $unit", date.ifBlank { null }).joinToString(" · "))
        } else {
            item
        }
    }

    val vitals = cached.vitals.map { v ->
        if (v.key != GLUCOSE_KEY) {
            v
        } else {
            v.copy(
                value = shown,
                unit = unit,
                latest = value,
                series = (v.series + value).takeLast(SPARK_POINTS),
                status = statusOf(value, v.bandLow, v.bandHigh),
            )
        }
    }

    val snapshot = cached.copy(measurements = measurements, vitals = vitals).let {
        // The head row now shows THIS reading, so the wrist ages it from this reading's time.
        if (patchesHead) it.copy(latestReadingAt = at.toEpochMilli(), latestReadingMetric = GLUCOSE_KEY) else it
    }
    currentCoroutineContext().ensureActive()
    runCatching { repo.tokens.setWidgetSnapshot(snapshot.toJson()) }
    updateAllWidgets(context)
    // The render swallows a cancellation too, and a sign-out has already blanked the watch by then.
    currentCoroutineContext().ensureActive()
    runCatching { pushSnapshot(context, repo, snapshot) }
}

/** The glucose series' key — `seriesKeyOf` yields the bare metric type for non-custom metrics. */
private const val GLUCOSE_KEY = GLUCOSE_METRIC

/** What `buildGlucoseDrafts` posts, and so the unit to assume before any series exists. */
private const val GLUCOSE_FALLBACK_UNIT = "mmol/L"

/**
 * Push a snapshot to the watch. One definition, used by every push site, so the wrist can never
 * disagree with the widgets about what the phone knows.
 */
private fun pushSnapshot(context: Context, repo: DossierMDRepository, snapshot: WidgetSnapshot) {
    pushWearPayload(
        context,
        buildWearPayload(
            snapshot = snapshot,
            // Read back off the snapshot, not recomputed — that is what lets a fast refresh keep
            // the next-item complication populated without refetching the event list.
            nextReminderTime = snapshot.nextTime.ifBlank { null },
            latestReading = latestReadingValue(snapshot),
            nextTitle = snapshot.nextTitle.ifBlank { null },
            metricLabel = snapshot.measurements.firstOrNull()?.title,
            nowMs = System.currentTimeMillis(),
            // Only a fallback: a snapshot records the zone its day was built in, and that one wins.
            zone = displayZone(com.dossiermd.ui.resolveFormatContext(com.dossiermd.ui.AccountFormatPreferences(timezone = snapshot.zone), com.dossiermd.ui.deviceDisplayRuntime())),
        ),
    )
}

internal data class MedsSlices(val doses: DosesSnap?, val meds: List<MedSnap>)

/**
 * The Meds slices from a person's ACTIVE regimen items. Only items due today count toward
 * "n of target" — a Monday-only medication is not owed on a Tuesday — and a scheduled item that
 * isn't due today has nothing to tick, so it leaves the checklist too; as-needed items stay,
 * because a tap is how a dose gets logged whenever one is taken. `isDueToday` (ui/DoseSchedule.kt)
 * decides from the schedule on the schedule's own day — never the server's `due_today`, so a
 * cached snapshot still answers for today. Pure, so it is unit-tested in
 * TwinLogicTest.kt.
 * Port twin: ios/DossierMD/Data/WidgetRefresh.swift `medsSlices`.
 */
internal fun medsSlices(active: List<SupplementOut>, today: String, formatContext: com.dossiermd.ui.FormatContext = com.dossiermd.ui.DateFormatPrefs.context): MedsSlices {
    val due = active.filter { isDueToday(it, today) }
    val dueIds = due.map { it.id }.toSet()
    val target = due.sumOf { it.target_per_day ?: 0 }
    val doses = if (target > 0) {
        DosesSnap(taken = due.sumOf { s -> s.doses_today.coerceAtMost(s.target_per_day ?: 0) }, target = target)
    } else {
        null
    }
    // The checklist rows. Ordered so what's still due floats to the top — a checklist whose
    // outstanding item is below the fold has failed at its one job.
    val meds = active
        .filter { it.id in dueIds || scheduleOf(it, today).pattern == "as_needed" }
        // The rest of today's doses skipped: neither still due nor taken, so not a row to tick.
        .filterNot { it.skipped_today > 0 && it.target_per_day?.let { n -> it.doses_today < n && it.answeredToday >= n } == true }
        .sortedWith(compareBy({ it.doses_today >= (it.target_per_day ?: 1) }, { it.name }))
        .take(4)
        .map { s ->
            MedSnap(
                id = s.id,
                // The first timed dose slot — the schedule's, or the legacy reminder times'.
                time = scheduleOf(s, today).slots.firstOrNull { it.time != null }?.time?.let { com.dossiermd.ui.fmtTime(it, formatContext) }.orEmpty(),
                name = if (s.exclude_from_processing) {
                    if (s.kind == "supplement") "Supplement reminder" else "Medication reminder"
                } else s.name,
                taken = s.doses_today >= (s.target_per_day ?: 1),
                // What a widget tap counts its own dose in from when the rebuild that would
                // confirm it doesn't land (`withDoseLogged`) — the same figures as the tally.
                dosesToday = s.doses_today,
                perDay = s.target_per_day,
                skippedToday = s.skipped_today,
            )
        }
    return MedsSlices(doses, meds)
}

/** The one title a glanceable surface shows for a "Keep private" event. TWIN: iOS
 *  Data/WidgetRefresh.swift `WidgetRefresh.privateEventTitle` — byte-identical. */
internal const val PRIVATE_EVENT_TITLE = "Reminder"

/**
 * An event's title on the widgets, and — through the snapshot's `nextTitle` — on the watch. Neutral
 * when the server says the event or anything it links to is private (`effective_private`), or the
 * event carries its own marker: the agenda and the LONG_TEXT complication, which a third-party face
 * can host, are read by anyone who glances at them.
 * TWIN: iOS Data/WidgetRefresh.swift `WidgetRefresh.widgetEventTitle`.
 */
internal fun widgetEventTitle(e: EventOut): String =
    if (e.effective_private || e.exclude_from_processing) PRIVATE_EVENT_TITLE else e.title

/**
 * The FULL rebuild: every slice from the server, published to the widgets and the watch. Returns
 * whether it published.
 *
 * The day's figures — agenda, reminders, the next item, the medication checklist and its tally —
 * share one stamp ([WidgetSnapshot.syncedAt]), so they stand or fall together: when the events or
 * the medications cannot be read, nothing is published and the last good snapshot, stamps and all,
 * stands ([dayUnread]). Publishing the failed read's empty list under a fresh stamp told the widget
 * "nothing due today" and vouched for it. A readings read that fails keeps this person's cached
 * readings and their stamps instead, the fast path's rule — the 400-point read is the one a slow
 * link times out, and its placeholder blanked the reading widgets. What the rest is built from — a
 * sleep log, a check-in, a range override, the water goal — still degrades on its own. Nor does a
 * rebuild publish over a newer one: one that began later and has already published read everything
 * later, so this one publishes nothing.
 *
 * The answer is for a widget tap: a rebuild that ran but published nothing has not shown the tap's
 * effect, so the tap counts it in itself (`refreshAfterWrite`). The fast path it stands in for past
 * midnight then still patches the readings in ([refreshMeasurements]). Both day reads come before the
 * readings read, so a rebuild that publishes nothing has not spent the 400-point read either.
 */
suspend fun refreshWidget(context: Context, repo: DossierMDRepository, session: Session, nowMs: Long? = null): Boolean {
    // Taken BEFORE `today()`, so the stamp can never fall on a later day than the one every figure
    // below is computed for.
    val startedAt = nowMs ?: System.currentTimeMillis()
    // `today()`, in a zone held on to: the snapshot records it, so a later push from a process whose
    // account zone was never primed still ends this day at this zone's midnight.
    val formatContext = com.dossiermd.ui.resolveFormatContext(com.dossiermd.ui.accountFormatPreferences(session.me), com.dossiermd.ui.deviceDisplayRuntime())
    val zone = displayZone(formatContext)
    val today = java.time.Instant.ofEpochMilli(startedAt).atZone(zone).toLocalDate().toString()
    val familyId = session.activeFamilyId
    val selfId = session.selfMemberId
    // doses_today / target_per_day are already derived server-side on SupplementOut. Read FIRST, so
    // `startedAt` also says when the doses were read: a widget tap trusts a snapshot stamped after its
    // write to hold its dose (`refreshAfterWrite`). Read five reads later, a rebuild already running
    // when the dose was tapped took it in under an earlier stamp, and the tap counted it again.
    val shortMeds = com.dossiermd.ui.PrivateOmitted.answers("supplements")
    val supplements = if (selfId == null) {
        emptyList()
    } else {
        runCatching { repo.rawApi.supplements(familyId, memberId = selfId) }.getOrElse { return dayUnread() }
    }
    val medsLeftOut = com.dossiermd.ui.PrivateOmitted.answers("supplements") != shortMeds
    val shortEvents = com.dossiermd.ui.PrivateOmitted.answers("events")
    val events = runCatching { repo.rawApi.events(familyId) }.getOrElse { return dayUnread() }
    val eventsLeftOut = com.dossiermd.ui.PrivateOmitted.answers("events") != shortEvents
    val upcoming = events
        .filter { it.status == "scheduled" && it.scheduled_for >= today }
        .sortedWith(compareBy({ it.scheduled_for }, { it.scheduled_time ?: "" }))

    fun toItems(list: List<EventOut>): List<WidgetItem> =
        list.take(ROWS).map { e ->
            val date = com.dossiermd.ui.fmtDate(e.scheduled_for, formatContext)
            val sub = listOfNotNull(date, com.dossiermd.ui.eventTimeLabel(e, formatContext), e.event_type.replace('_', ' '))
                .joinToString(" · ")
            WidgetItem(
                title = widgetEventTitle(e),
                sub = sub,
                time = e.scheduled_time?.let { com.dossiermd.ui.fmtTime(it, formatContext) }.orEmpty(),
                tone = eventTone(e.event_type),
            )
        }

    // Reminders feed the Reminders widget; appointments, tests and visits feed the Calendar widget.
    // The day-plan surface interleaves both.
    val (reminderEvents, calendarEvents) = upcoming.partition(::isReminderEvent)

    // The day plan is TODAY only — an agenda that quietly includes next Tuesday is not a day plan.
    val agenda = upcoming.filter { it.scheduled_for == today }.take(ROWS).map { e ->
        WidgetItem(
            title = widgetEventTitle(e),
            sub = listOfNotNull(e.event_type.replace('_', ' '), com.dossiermd.ui.eventZoneNote(e, formatContext)).joinToString(" · "),
            time = e.scheduled_time?.let { com.dossiermd.ui.fmtTime(it, formatContext) }.orEmpty(),
            tone = eventTone(e.event_type),
        )
    }

    var measurementItems = emptyList<WidgetItem>()
    var measurementsTotal = 0
    var readiness: ReadinessSnap? = null
    var doses: DosesSnap? = null
    var water: WaterSnap? = null
    var meds: List<MedSnap> = emptyList()
    var vitals: List<VitalSnap> = emptyList()
    var adherence: List<Double> = emptyList()
    var adherencePct: Int? = null
    var readingsOk = false
    var latestAt = 0L
    var latestMetric = ""

    if (selfId != null) {
        val slices = loadMeasurementSlices(repo, session, selfId, com.dossiermd.ui.measurementFetchBounds(com.dossiermd.ui.TimeRangeSel("custom", today, today), zone))
        measurementItems = slices.measurements
        measurementsTotal = slices.measurementsTotal
        vitals = slices.vitals
        water = slices.water
        readingsOk = slices.readingsOk
        latestAt = slices.latestAt
        latestMetric = slices.latestMetric

        // Readiness needs the raw readings — only on the FULL path (readiness moves on the scale
        // of a night, not a glucose sample, so the fast path deliberately leaves it alone). Taken
        // from the slice loader's response rather than fetched again: this rebuild also runs on a
        // widget tap's budget, and the 400-point read is its heaviest.
        val readings = slices.readings

        // Readiness reuses the pure twin in ui/Readiness.kt — the same score the Me screen shows.
        // Each fetch degrades independently: computeReadiness needs only ONE objective signal, so
        // a failed sleep call still yields a score from HRV/resting HR.
        val sleep = runCatching {
            repo.rawApi.sleepEntries(familyId, memberId = selfId, limit = 40)
        }.getOrDefault(emptyList())
        val subjective = runCatching {
            repo.rawApi.assessments(
                familyId,
                memberId = selfId,
                questionnaireKey = "readiness_checkin",
                limit = 10,
            ).firstOrNull { it.taken_on == today }?.score?.toDouble()
        }.getOrNull()
        readiness = com.dossiermd.ui.computeReadiness(
            com.dossiermd.ui.ReadinessInput(
                hrv = readings,
                restingHr = readings,
                sleep = sleep,
                subjective = subjective,
                on = today,
            ),
        )?.let { ReadinessSnap(it.score, it.band, it.headline) }

        val active = supplements.filter { it.active && !it.course_complete }
        val medsNow = medsSlices(active, today, formatContext)
        doses = medsNow.doses.takeUnless { medsLeftOut }
        meds = medsNow.meds
        val target = doses?.target ?: 0
        // 30-day adherence is server-derived; the pips want the last seven days, which we don't
        // have per-day without another call — so show the regimen's own 30-day figure and leave
        // the pips to today's completeness. Honest: no invented per-day history.
        val adherences = active.mapNotNull { it.adherence_30d }
        if (adherences.isNotEmpty() && !medsLeftOut) {
            adherencePct = (adherences.average() * 100).roundToInt().coerceIn(0, 100)
        }
        adherence = if (target > 0) {
            listOf((doses?.taken ?: 0).toDouble() / target.toDouble())
        } else {
            emptyList()
        }
    }

    // The next thing still ahead of us TODAY. Only today's, and only a time we haven't passed:
    // "09:00" for something five days out would be a lie on a watch face. `upcoming` is already
    // sorted by (date, time), and HH:MM sorts as text.
    val nowHm = java.time.Instant.ofEpochMilli(startedAt).atZone(zone).toLocalTime().withSecond(0).withNano(0).toString()
    val next = upcoming.firstOrNull {
        it.scheduled_for == today && (it.scheduled_time?.take(5) ?: "") >= nowHm && it.scheduled_time != null
    }

    val rebuilt = WidgetSnapshot(
        events = toItems(calendarEvents),
        reminders = toItems(reminderEvents),
        measurements = measurementItems,
        eventsTotal = calendarEvents.size,
        remindersTotal = reminderEvents.size,
        measurementsTotal = measurementsTotal,
        readiness = readiness,
        doses = doses,
        agenda = agenda,
        water = water,
        meds = meds,
        vitals = vitals,
        adherence = adherence,
        adherencePct = adherencePct,
        familyId = familyId,
        memberId = selfId.orEmpty(),
        nextTime = next?.scheduled_time?.let { com.dossiermd.ui.fmtTime(it, formatContext) }.orEmpty(),
        // Neutral before it crosses to the watch (pushSnapshot → WearSync `nextTitle`).
        nextTitle = next?.let(::widgetEventTitle).orEmpty(),
        syncedAt = startedAt,
        // Unstamped when the readings read failed: `water` is then a 0 ml placeholder, and must
        // never reach the wrist as today's hydration.
        readingsSyncedAt = if (readingsOk) startedAt else 0L,
        latestReadingAt = latestAt,
        latestReadingMetric = latestMetric,
        zone = zone.id,
        medsLeftOut = medsLeftOut,
        eventsLeftOut = eventsLeftOut,
    )
    val cached = WidgetSnapshot.parse(runCatching { repo.tokens.widgetSnapshot() }.getOrNull())
    val ours = cached.familyId == familyId && cached.memberId == selfId
    // A rebuild that began after this one has already published, and its reads are the newer: this
    // one's — the doses before a tap's write, the day before midnight — must not go over them. A stamp
    // later than now is no such rebuild but a clock that was set back, and must not freeze the widgets.
    if (ours && cached.syncedAt > startedAt && cached.syncedAt <= System.currentTimeMillis()) {
        DevLog.i(WEAR_LOG_TAG) { "a newer rebuild already published: kept its snapshot" }
        return false
    }
    // A readings read that FAILED has nothing to put in: this person's cached readings, and their
    // stamps, stand — and so does today's readiness, which is scored from them and would otherwise be
    // today's "not enough signal". Only with nothing of theirs cached does the unstamped placeholder go
    // in. Twin: iOS `WidgetRefresh.swift` keeps the cached readiness on the same terms.
    val fromServer = if (readingsOk || !ours) {
        rebuilt
    } else {
        rebuilt.copy(
            measurements = cached.measurements,
            measurementsTotal = cached.measurementsTotal,
            vitals = cached.vitals,
            water = cached.water,
            readingsSyncedAt = cached.readingsSyncedAt,
            latestReadingAt = cached.latestReadingAt,
            latestReadingMetric = cached.latestReadingMetric,
            readiness = cached.readiness?.takeIf { widgetFreshness(cached, startedAt, zone).day } ?: rebuilt.readiness,
        )
    }
    // A dose a widget tap counted in locally after its write was answered (`withDoseLogged`) is not in
    // the medications this rebuild read if it began before that answer — the read may have crossed the
    // write. The tap's count stands, until a rebuild that began after it reads the dose from the server.
    // It is kept as the larger of the two counts, never added to the server's: a read that reached the
    // server after the commit already holds the dose, and one more on top of it showed a twice-daily
    // regimen done after its first dose.
    val snapshot = cached.localDoses.orEmpty()
        .filter { (_, countedAt) -> ours && countedAt > startedAt }
        .entries.fold(fromServer) { s, (id, countedAt) -> s.keepingTapCount(cached, id, countedAt) }
    // A rebuild cancelled mid-flight — the widget tap's deadline in `refreshAfterWrite` — still
    // arrives here, because every fetch above swallows its own failure, the cancellation included,
    // and hands on whatever slices it had. Degrading because one call FAILED is the design above;
    // publishing because we were CANCELLED would overwrite a good snapshot and push a half-empty one
    // to the wrist. So a cancelled rebuild publishes nothing.
    currentCoroutineContext().ensureActive()
    runCatching { repo.tokens.setWidgetSnapshot(snapshot.toJson()) }
    // readiness= carried the SCORE and doses= the taken/target adherence figure. Both are PHI and
    // both shipped in release (privacy-egress-07 cites only the reading value above; this second
    // statement was uncited). Presence is all the diagnostic ever needed: it says which slices the
    // rebuild managed to fill, which is what the independent-degradation design above is about.
    DevLog.i(WEAR_LOG_TAG) {
        "snapshot rebuilt: ${snapshot.remindersTotal} reminders, ${snapshot.eventsTotal} events, " +
            "vitals=${snapshot.vitals.size}, meds=${snapshot.meds.size}, " +
            "readiness=${snapshot.readiness != null}, doses=${snapshot.doses != null}"
    }
    updateAllWidgets(context)

    // Wear: everything the watch shows now rides the snapshot, so this is the same one-liner every
    // other push site uses.
    currentCoroutineContext().ensureActive()
    runCatching { pushSnapshot(context, repo, snapshot) }
    return true
}

/**
 * This rebuild's server snapshot with a widget tap's count of [supplementId] kept from [tapped], the
 * snapshot the tap counted into ([withDoseLogged]) — only where the tap's count is the larger: a
 * server read at or above it already holds the dose, and then the marker is dropped. The tally moves
 * by the doses due today that the server read is missing, capped at the row's daily target as
 * [withDoseLogged] caps it.
 */
private fun WidgetSnapshot.keepingTapCount(tapped: WidgetSnapshot, supplementId: String, countedAt: Long): WidgetSnapshot {
    val mine = tapped.meds.firstOrNull { it.id == supplementId }?.dosesToday ?: return this
    val row = meds.firstOrNull { it.id == supplementId } ?: return this
    val server = row.dosesToday ?: return this
    if (mine <= server) return this
    val perDay = row.perDay ?: 0
    val missing = minOf(mine, perDay) - minOf(server, perDay)
    return copy(
        meds = meds.map { if (it.id == supplementId) it.copy(dosesToday = mine, taken = mine + it.skippedToday >= (it.perDay ?: 1)) else it },
        doses = doses?.let { if (missing > 0) it.copy(taken = it.taken + missing) else it },
        localDoses = localDoses.orEmpty() + (supplementId to countedAt),
    )
}

/** The day's figures could not be read: [refreshWidget] publishes nothing, and says so. */
private fun dayUnread(): Boolean {
    DevLog.i(WEAR_LOG_TAG) { "day's figures unread: kept the cached snapshot" }
    return false
}

/**
 * Newer-half vs older-half mean, rendered as the design's "▼ 4" pill and toned by SEMANTICS —
 * a falling resting heart rate is sage-good, a rising one ochre-concerning. Same rule as
 * `metricGoodDirection` drives in the app, so the widget and the chart never disagree.
 */
private fun deltaPill(diff: Double, metric: String, custom: String?): Pair<String, String> {
    if (abs(diff) < 0.01) return "—" to "muted"
    val arrow = if (diff > 0) "▲" else "▼"
    val magnitude = abs(diff).let { if (it >= 10) it.roundToInt().toString() else String.format("%.1f", it) }
    val good = metricGoodDirection(metric, custom)
    val tone = when {
        good == "higher" -> if (diff > 0) "sage" else "ochre"
        good == "lower" -> if (diff < 0) "sage" else "ochre"
        else -> "steel"
    }
    return "$arrow $magnitude" to tone
}

/** A vital's widget status: a formatter over the one per-reading classifier — the
 *  latest reading's OWN canonical values against the delivered server policy ([readingStatus];
 *  BP on both values, high winning a split). No policy → blank. Twin: iOS `WidgetRefresh.vitalStatus`. */
internal fun vitalStatus(original: MeasurementOut, policy: SummaryState): String = when (readingStatus(original, policy)) {
    "high" -> "HIGH"
    "low" -> "LOW"
    "normal" -> "IN RANGE"
    else -> ""
}

/** The vital's delta pill from the SERVER summary trend of its exact scope, in the shown
 *  unit; no summary trend → no figure ("", muted) — never a sampled half-mean. */
internal fun summaryDeltaPill(policy: SummaryState, metric: String, custom: String?, unit: String?): Pair<String, String> {
    val summary = (policy as? SummaryState.Ready)?.summary ?: return "" to "muted"
    val shown = if (unit.isNullOrBlank()) summary else summaryForDisplay(summary, unit) ?: return "" to "muted"
    val diff = shown.trend?.delta ?: return "" to "muted"
    return deltaPill(diff, metric, custom)
}

/** IN RANGE / HIGH / LOW against the person's own band, or blank for a metric without one. IN RANGE
 *  needs BOTH edges (user-owned ranges): with one edge only HIGH / LOW can be said, never IN RANGE.
 *  Twin of Python `classify_component`. */
internal fun statusOf(value: Double, low: Double?, high: Double?): String = when {
    low == null && high == null -> ""
    high != null && value > high -> "HIGH"
    low != null && value < low -> "LOW"
    low != null && high != null -> "IN RANGE"
    else -> ""
}

/**
 * The latest reading's VALUE, with no metric name attached.
 *
 * `WidgetItem.sub` is "<value+unit> · <date>", so the leading segment is the value alone; the
 * metric NAME lives in `title` and must never reach a watch face.
 */
internal fun latestReadingValue(snap: WidgetSnapshot): String? =
    snap.measurements.firstOrNull()?.sub?.substringBefore(" · ")?.ifBlank { null }

internal suspend fun updateAllWidgets(context: Context) {
    widgetRevision.update { it + 1 }
    val manager = androidx.glance.appwidget.GlanceAppWidgetManager(context)
    for (widget in listOf(CalendarWidget(), RemindersWidget(), MeasurementsWidget(), ReadinessWidget(), WaterWidget(), MedsWidget(), QuickLogWidget())) {
        runCatching {
            for (id in manager.getGlanceIds(widget.javaClass)) {
                widget.update(context, id)
            }
        }
    }
    runCatching { scheduleDeadlineRender(context) }
}

/**
 * Ask for a re-render at the first instant a figure the widgets show goes stale
 * ([nextWidgetDeadline]).
 *
 * Glance renders only when something asks, and on a phone that cannot reach DossierMD nothing does:
 * the workers stop before the rebuild and no push arrives. So the render-time freshness check had
 * nothing to run it, and the widgets went on presenting yesterday's figures as today's until the
 * network came back. One-off work named for its deadline, kept if already queued: the many
 * publishes of a day (a broadcasting CGM publishes every minute) all name the same midnight and
 * cost a lookup, not a re-enqueue, while a snapshot with a different deadline gets its own.
 */
private suspend fun scheduleDeadlineRender(context: Context) {
    val repo = (context.applicationContext as? DossierMDApp)?.repository ?: return
    val now = System.currentTimeMillis()
    val lockDue = if (repo.tokens.biometricEnabled() || repo.tokens.pinLockEnabled()) repo.tokens.lockDueAtMs() else null
    val at = nextWidgetDeadline(WidgetSnapshot.parse(repo.tokens.widgetSnapshot()), now, displayZone(repo.storedDisplayContext()), lockDue) ?: return
    WorkManager.getInstance(context).enqueueUniqueWork(
        "widget-deadline-$at",
        ExistingWorkPolicy.KEEP,
        OneTimeWorkRequestBuilder<WidgetDeadlineWorker>().setInitialDelay(at - now, TimeUnit.MILLISECONDS).build(),
    )
}

/** Re-renders the widgets from the cache at a deadline — no network, so it runs the same offline. */
class WidgetDeadlineWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        refreshWidgetsNow(applicationContext)
        return Result.success()
    }
}

/**
 * Re-render every placed widget from the CACHED snapshot — no refetch. For settings changes
 * (e.g. toggling lock-screen detail) that alter how existing data is displayed. [mayPush] is asked
 * last, between reading the snapshot and sending it to the watch; an app lock's own push must go out
 * even from a cancelled job, so only a caller that can be overtaken by a sign-out passes one.
 */
suspend fun refreshWidgetsNow(context: Context, mayPush: () -> Boolean = { true }) {
    runCatching { scheduleDeadlineRender(context) }
    updateAllWidgets(context)
    // Re-push so a settings change reaches the wrist too — the widgets re-read their settings
    // when they render, the watch can't, so the phone has to resend. The next-item complication
    // survives this now that its time/title live in the snapshot rather than being recomputed
    // from the event list at push time.
    runCatching {
        val repo = (context.applicationContext as com.dossiermd.DossierMDApp).repository
        val snap = WidgetSnapshot.parse(runCatching { repo.tokens.widgetSnapshot() }.getOrNull())
        if (mayPush()) pushSnapshot(context, repo, snap)
    }
}

/**
 * Wipe the cached widget snapshot and re-render the widgets empty — called when a duress PIN
 * opens the decoy, so the home-screen widgets can't keep showing real data. Best-effort.
 */
suspend fun clearWidgets(context: Context) {
    val repo = runCatching {
        (context.applicationContext as com.dossiermd.DossierMDApp).repository
    }.getOrNull() ?: return
    runCatching { repo.tokens.clearWidgetSnapshot() }
    updateAllWidgets(context)
    // A duressed phone must not leave a readiness score and a dose tally on the wrist. Overwrite
    // the watch's copy with an empty payload rather than deleting the item: a delete is a
    // best-effort no-urgency operation, an urgent put is a deterministic "now show nothing".
    runCatching { pushWearPayload(context, emptyWearPayload()) }
}

/** API-only projection, shown in the account's display unit (`measurementForAccount`); direct
 * CGM applyGlucoseReading keeps its capture conversion path. TWIN: iOS WidgetRefresh.vitalsFrom. */
internal fun widgetApiVitals(latestPerSeries: List<MeasurementOut>, bySeries: Map<String,List<MeasurementOut>>, policies: Map<String, SummaryState>, me: com.dossiermd.data.Me? = null): List<VitalSnap> =
    latestPerSeries.filterNot { it.metric_type == "other" && it.custom_metric == "hydration" }.take(VITAL_SERIES).map { original ->
        val key=measurementComputationKey(original)
        val latest=measurementForAccount(original,me)
        if (latest == null) VitalSnap(key,prettyMetric(original.metric_type,original.custom_metric).uppercase(),"—",original.unit.orEmpty(),"","muted","unavailable",metricTone(original.metric_type,original.custom_metric),emptyList())
        else {
            val series=bySeries[key].orEmpty().sortedBy { it.measured_at }.takeLast(SPARK_POINTS).mapNotNull { measurementForAccount(it,me)?.value }
            val policy=policies[original.id] ?: SummaryState.Unavailable()
            val range=drawableBand(effectiveRange((policy as? SummaryState.Ready)?.summary?.resolved_range,latest.metric_type,latest.unit))
            val (delta,deltaTone)=summaryDeltaPill(policy,latest.metric_type,latest.custom_metric,latest.unit)
            VitalSnap(key,prettyMetric(latest.metric_type,latest.custom_metric).uppercase(),latest.display().substringBefore(" "),latest.unit.orEmpty(),delta,deltaTone,
                vitalStatus(original,policy),metricTone(latest.metric_type,latest.custom_metric),series,range.low,range.high,range.target,latest.value)
        }
    }
