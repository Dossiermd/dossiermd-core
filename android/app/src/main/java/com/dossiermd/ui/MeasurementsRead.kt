package com.dossiermd.ui

import androidx.compose.runtime.Composable
import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.liveMeasurementIndex
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.coroutines.TimeoutCancellationException
import java.io.IOException
import retrofit2.HttpException
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneOffset
import java.time.temporal.ChronoUnit

/** One committed query, keeping plotted aggregates separate from identifiable raw readings. */
internal data class MeasurementsQuery(
    val account: String, val family: String, val member: String,
    val start: String, val end: String, val pickerStart: String,
    val bucketStart: LocalDate, val bucketEnd: LocalDate,
    val grain: Grain, val requestedMetric: String?,
    /** Retain selection identity while promotion uses the same resolved bounds as its buckets. */
    val customRange: Boolean = false,
    val tz: String = measurementRequestBounds().tz,
    /** The account window the buckets cover ([bucketStart]..[bucketEnd] are its plan's UTC dates),
     *  and its partial first/last UTC buckets, read exactly over their slices ([bucketPlan]). */
    val bucketWindow: MeasurementWindow? = null,
    val edges: List<BucketEdge> = emptyList(),
)
internal data class MeasurementsSnapshot(
    val readings: List<MeasurementOut>, val ranges: List<MetricRangeOut>,
    val metric: String, val recent: List<MeasurementOut>, val feed: List<MeasurementOut>,
    val rollup: Result<MeasurementDailyResponse?>,
    val historyEmpty: Result<Boolean>?,
    val cachedAt: Long? = null,
    /** Every raw reading of the active series in a bucketed window that holds few enough of them
     *  to chart raw, oldest first by instant; null when the window was not promoted. */
    val promoted: List<MeasurementOut>? = null,
    /** The ACTIVE series' own raw window was refused (422 `raw_window_too_large`): a raw-grain
     *  window's buckets were read at [rollupGrain] instead (ui/Rollup.kt). Never set by the
     *  all-metric index's refusal, which a dense OTHER metric can cause. */
    val rawRefused: Boolean = false,
    /** The grain [rollup] was read at; null when it was not read live (the query's own grain). */
    val rollupGrain: Grain? = null,
    /** The active series' raw window, read on its own because the index was refused (then
     *  [readings] is only the index fallback and is never charted); null when not needed. */
    val seriesRaw: List<MeasurementOut>? = null,
)
internal suspend fun <T> measurementAttempt(block: suspend () -> T): Result<T> = try {
    Result.success(block())
} catch (error: CancellationException) { throw error
} catch (error: Exception) {
    // TWIN: iOS MeasurementsScreen — an integrity refusal cannot fall back to buckets.
    if (error is HttpException && error.code() in listOf(401, 403, 409, 422)) throw error
    Result.failure(error)
}
internal suspend fun readMeasurements(repo: DossierMDRepository, query: MeasurementsQuery, allowCache: Boolean = true): MeasurementsSnapshot {
    // `shortCircuit`, not `offline`: on a retry the user asked for, take the network-first path
    // below — it already falls back to this same cache when the attempt fails.
    if (OfflineState.shortCircuit) {
        if (!allowCache) throw IOException("Measurements are offline")
        val cached = repo.cachedMeasurements(query.account, query.family, query.member)
            ?: throw IOException("No saved measurements are available offline")
        return cachedMeasurementsSnapshot(query, cached.first, cached.second)
    }
    try {
        // An INNER bound, deliberately NOT `OfflinePolicy.READ_DEADLINE_MS`: this read is always
        // wrapped in `scopedRead`, whose own READ_DEADLINE_MS timer is installed first, and the
        // cache fallback below has to run inside what that outer bound leaves. At a tie the outer
        // timer wins and cancels the cache read before it starts — so a stalled network shows a
        // failed read with the saved readings on disk (the vault fallback's original bug; pinned
        // by MeasurementsReadDeadlineTest). It does not bound `OfflineFallbackApi`: every read in
        // here goes to `rawApi`.
        //
        // The same budget as that fallback's attempt, and for the same reason: what is left has to
        // read and decrypt MEASUREMENTS — the largest dataset in the vault — behind other readers on
        // the vault's monitor, on StrongBox in slow chunks. At 18 s that left 2 s, and lost.
        val attemptStarted = System.nanoTime()
        return withTimeout(OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS) { readOnlineMeasurements(repo, query, attemptStarted) }
    } catch (error: com.dossiermd.data.offline.AppLockedException) {
        throw error
    } catch (error: Exception) {
        // "Could not reach DossierMD" is the answer's meaning (`OfflinePolicy.isUnreachable`), not the
        // exception type: a proxy's 503 or a hotel portal's HTML 403 is an `HttpException`, and was
        // rethrown as a failed read while the saved copy sat on disk. DossierMD's own answers — a
        // 4xx, a JSON 401/403 — still surface.
        val couldNotReach = error is TimeoutCancellationException || error is IOException ||
            OfflinePolicy.isUnreachable(error)
        if (!couldNotReach) throw error
        if (!allowCache) throw error
        val cached = try {
            repo.cachedMeasurements(query.account, query.family, query.member)
        } catch (unreadable: com.dossiermd.data.offline.SavedCopyUnreadableException) {
            throw savedCopyFailure(error, unreadable)
        } ?: throw error
        // As OfflineFallbackApi does: without it the app never enters offline mode, and every later
        // read — this screen's included — waits out the whole attempt again.
        OfflineState.markOffline(cached.second)
        return cachedMeasurementsSnapshot(query, cached.first, cached.second)
    }
}

/** A limited sample is useful offline, but never establishes lifetime emptiness or statistics. */
internal fun cachedMeasurementsSnapshot(query: MeasurementsQuery, rows: List<MeasurementOut>, syncedAt: Long): MeasurementsSnapshot {
    val start = measurementInstant(query.start)
    val end = measurementInstant(query.end)
    val inWindow = rows.filter {
        it.member_id == query.member && measurementInstant(it.measured_at)?.let { at ->
            start != null && end != null && at >= start && at < end
        } == true
    }
    val metric = query.requestedMetric ?: inWindow.maxByOrNull { measurementInstant(it.measured_at) ?: Instant.MIN }
        ?.let { seriesKeyOf(it) } ?: "weight"
    return MeasurementsSnapshot(inWindow, emptyList(), metric, inWindow.filter { seriesKeyOf(it) == metric },
        inWindow.sortedByDescending { measurementInstant(it.measured_at) ?: Instant.MIN }.take(50),
        Result.success(null), null, syncedAt)
}

/** Requests are aware; tolerate older stored UTC stamps in saved vault snapshots. */
internal fun measurementInstant(value: String): Instant? =
    runCatching { OffsetDateTime.parse(value).toInstant() }
        .recoverCatching { LocalDateTime.parse(value).toInstant(ZoneOffset.UTC) }
        .getOrNull()

private suspend fun readOnlineMeasurements(
    repo: DossierMDRepository,
    query: MeasurementsQuery,
    attemptStarted: Long,
): MeasurementsSnapshot = coroutineScope {
    // Every metric of the person, so always decimated: an exact count comes from the summary or a
    // single-series read capped at RAW_PROMOTE_MAX_READINGS, never from this payload.
    // An index too dense to read raw (422 `raw_window_too_large`) — any one dense metric does it — is
    // an answer, not a failure: it comes back as null and the series is read on its own below.
    // The index read holds every series of its 90 days without a dense one in full; a longer or
    // earlier window still needs the raw read. Incomplete, it only names the series, as a refused one.
    val raw = async<Pair<Boolean, List<MeasurementOut>>?> {
        val now = Instant.now()
        val start = measurementInstant(query.pickerStart)
        val end = measurementInstant(query.end)
        if (start != null && end != null && start >= now.minus(TILE_WINDOW_DAYS, ChronoUnit.DAYS) && end >= now) {
            // Too dense even for the index: the window itself may still be read raw below.
            val index = try {
                liveMeasurementIndex(repo.rawApi, query.family, query.member)
            } catch (error: HttpException) {
                if (isRawWindowRefusal(error)) null else throw error
            }
            if (index != null) {
                val inWindow = index.readings.filter { r -> measurementInstant(r.measured_at)?.let { it >= start && it < end } == true }
                return@async index.complete to inWindow
            }
        }
        try {
            repo.rawApi.measurements(query.family, memberId=query.member, start=query.pickerStart, end=query.end, maxPoints=1000, tz=query.tz)
                .let { true to it }
        } catch (error: HttpException) {
            if (isRawWindowRefusal(error)) null else throw error
        }
    }
    val ranges = async { repo.rawApi.metricRanges(query.family, query.member) }
    val feed = async { repo.rawApi.measurements(query.family, memberId=query.member, start=query.start, end=query.end, limit=50, tz=query.tz) }
    val index = raw.await()
    val indexRefused = index?.first != true
    // The refused index names no series; the newest 50 of all time (a limited read, never refused)
    // do — the picker's index only, never charted (MeasurementsScreen charts `seriesRaw`).
    // TWIN: web `listMeasurementIndex` ↔ iOS MeasurementsScreen (the same all-time newest-50 read).
    val readings = index?.second ?: repo.rawApi.measurements(query.family, memberId=query.member, limit=50, tz=query.tz)
    val keys = METRIC_LABELS.keys + readings.filter { it.metric_type == "other" }.map { seriesKeyOf(it) }
    val selected = query.requestedMetric?.takeIf { it in keys }
        ?: readings.maxByOrNull { measuredMillis(it.measured_at) }?.let { seriesKeyOf(it) } ?: "weight"
    val custom = selected.takeIf { it.startsWith("other:") }?.removePrefix("other:")
    val metric = if (custom == null) selected else "other"
    // A custom series is narrowed server-side (`custom_metric`), so its siblings under `other`
    // can't crowd it out of the newest 50.
    val recent = async { repo.rawApi.measurements(query.family, query.member, metric, start=query.start, end=query.end, limit=50, customMetric=custom, tz=query.tz) }
    // The ACTIVE series' own raw window, read alone when the index was refused and a raw chart is
    // needed; only ITS refusal is "too many readings" (ui/Rollup.kt `needsSeriesRawRead`).
    suspend fun seriesRawRead(): List<MeasurementOut>? = try {
        repo.rawApi.measurements(query.family, query.member, metric, start=query.pickerStart, end=query.end, maxPoints=1000, customMetric=custom, tz=query.tz)
            .filter { seriesKeyOf(it) == selected }
    } catch (error: HttpException) {
        if (isRawWindowRefusal(error)) null else throw error
    }
    var seriesRaw: List<MeasurementOut>? = null
    var rawRefused = false
    if (query.grain == Grain.RAW && needsSeriesRawRead(indexRefused, Grain.RAW, bucketsUsable = false)) {
        seriesRaw = seriesRawRead()
        rawRefused = seriesRaw == null
    }
    // A refused raw-grain window is read at its bucket grain instead, over that grain's own plan.
    val rollupGrain = if (query.grain == Grain.RAW && rawRefused) {
        grainAfterRawRefusal((query.bucketWindow?.calendarDays ?: RAW_MAX_DAYS.toInt()).toLong())
    } else query.grain
    val refusedPlan = query.bucketWindow?.takeIf { rollupGrain != query.grain }?.let { bucketPlan(it, rollupGrain) }
    val bucketEdges = refusedPlan?.edges ?: query.edges
    val bucketStart = refusedPlan?.start ?: query.bucketStart.toString()
    val bucketEnd = refusedPlan?.end ?: query.bucketEnd.toString()
    val rollup = async { measurementAttempt {
        if (rollupGrain == Grain.RAW) null else coroutineScope {
            // The window's buckets are the /daily answer AND its edge slices: neither alone is the
            // window. Twin: web useMeasurementSeries, iOS MeasurementsScreen.
            val edges = bucketEdges.map { edge -> async {
                repo.rawApi.measurementsSummary(query.family, query.member, metric, custom,
                    start = Instant.ofEpochMilli(edge.startMs).toString(), end = Instant.ofEpochMilli(edge.endMs).toString(), tz = query.tz)
                    .filter { it.metric_type == metric && (custom == null || it.custom_metric == custom) }
                    .map { edgeBucket(it, edge, rollupGrain) }
            } }
            val daily = repo.rawApi.measurementsDaily(query.family, query.member,
                metric, custom, rollupGrain.param, start=bucketStart, end=bucketEnd)
            val edgeDays = edges.awaitAll().flatten()
            val window = query.bucketWindow
            if (window == null) daily else daily.copy(days = windowBuckets(daily.days, window, edgeDays))
        }
    } }
    val recentFeed = feed.await()
    val rollupResult = rollup.await()
    // A bucketed window whose buckets cannot stand in falls back to raw: with the index refused, that
    // raw is the series' own window (the screen's coverage fallback charts it).
    if (query.grain != Grain.RAW) {
        // Read-safe: the rollup result is carried on, failure included.
        val days = rollupResult.getOrNull()?.days.orEmpty().filter { custom == null || it.custom_metric == custom }
        val usable = canRenderBuckets(rollupResult.getOrNull()?.coverage) && days.none { it.mixed_units }
        if (needsSeriesRawRead(indexRefused, query.grain, usable)) {
            seriesRaw = seriesRawRead()
            rawRefused = seriesRaw == null
        }
    }
    // Never promote a refused window back into raw: raw is exactly what the server refused.
    val promoted = if (rawRefused) null else promotedReadings(repo, query, selected, metric, custom, rollupResult.getOrNull(),
        budgetMs = promotionBudgetMs(attemptStarted))
    // Read-safe: the rollup result is carried on, failure included.
    val history = if (readings.isEmpty() && recentFeed.isEmpty() && rollupResult.getOrNull()?.days.orEmpty().isEmpty()) measurementAttempt {
        // An explicit limit disables the server's default 90-day window.
        // One newest reading establishes existence without an arbitrary earliest date.
        repo.rawApi.measurements(query.family, memberId=query.member, limit=1, tz=query.tz).isEmpty()
    } else null
    MeasurementsSnapshot(readings, ranges.await(), selected, recent.await(), recentFeed, rollupResult, history,
        promoted = promoted, rawRefused = rawRefused, rollupGrain = rollupGrain, seriesRaw = seriesRaw)
}

/**
 * Sparse → raw: a bucketed window whose buckets hold 1…[RAW_PROMOTE_MAX_READINGS]
 * readings of the series is re-read as those readings, over the whole window. Decided in the SAME
 * read as the bucket fetch that counted them, so a stale count can never fire a decade-wide raw
 * read for a dense series. Only a usable, untruncated count is trusted (what was counted is what
 * is fetched); `rawApi` never answers from the vault, so a promoted window is always a live one.
 * A failed promotion keeps the buckets except for an explicit integrity refusal (409).
 * Twin: web `useMeasurementSeries`, iOS MeasurementsScreen.
 *
 * It is OPTIONAL, and runs after the bucket read inside the vault attempt's deadline, so it has its
 * own bound, [budgetMs] — what that deadline leaves ([promotionBudgetMs]). Expiring or failing, it
 * returns null and the buckets stand. Were it to run into the attempt's deadline instead, that
 * timeout reads as "could not reach DossierMD": the saved copy would answer and the whole app would
 * be marked offline over a read the screen could do without.
 */
private suspend fun promotedReadings(
    repo: DossierMDRepository,
    query: MeasurementsQuery,
    series: String,
    metric: String,
    custom: String?,
    rollup: MeasurementDailyResponse?,
    budgetMs: Long,
): List<MeasurementOut>? {
    if (query.grain == Grain.RAW || rollup == null || budgetMs <= 0) return null
    val days = rollup.days.filter { custom == null || it.custom_metric == custom }
    val promote = canRenderBuckets(rollup.coverage) && rollup.coverage?.truncated != true &&
        days.none { it.mixed_units } && shouldPromoteToRaw(days)
    if (!promote) return null
    return withTimeoutOrNull(budgetMs) {
        measurementAttempt {
            repo.rawApi.measurements(
                query.family, query.member, metric,
                // The counted window exactly: its account midnight, never its first UTC date.
                start = query.bucketWindow?.start ?: query.bucketStart.atStartOfDay(ZoneOffset.UTC).toInstant().toString(),
                end = query.end,
                maxPoints = RAW_PROMOTE_MAX_READINGS,
                customMetric = custom, tz = query.tz,
            )
        }.getOrNull()
    }?.filter { seriesKeyOf(it) == series }?.sortedByInstant()
}

/** What the vault attempt that began at [attemptStarted] (`System.nanoTime`) leaves the optional
 *  promotion read, less [PROMOTION_RESERVE_MS] for the reads the snapshot still awaits after it. */
private fun promotionBudgetMs(attemptStarted: Long): Long =
    OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS - (System.nanoTime() - attemptStarted) / 1_000_000L - PROMOTION_RESERVE_MS

/** Kept back from the promotion's budget so the ranges and recent reads the snapshot awaits after it
 *  (started alongside the bucket read, normally long answered) finish inside the vault attempt. */
private const val PROMOTION_RESERVE_MS = 1_000L

/** Optional streams reset with their exact query, and expose failure instead of turning it into empty data. */
@Composable
internal fun <T : Any> measurementSupplement(identity: Any, refresh: Int, read: suspend () -> T): Result<T>? {
    val state = scopedRead(listOf(identity, refresh), refresh, read=read)
    return state.error?.let { Result.failure(it) } ?: state.data?.let { Result.success(it) }
}
