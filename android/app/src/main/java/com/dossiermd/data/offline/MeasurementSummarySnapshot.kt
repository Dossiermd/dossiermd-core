package com.dossiermd.data.offline

import com.dossiermd.data.AppGson
import com.dossiermd.data.SeriesSummaryOut
import com.dossiermd.ui.MeasurementWindow
import com.dossiermd.ui.SUMMARY_CANONICAL_VERSION
import com.dossiermd.ui.SUMMARY_POLICY_VERSION
import com.dossiermd.ui.SummaryScope
import com.dossiermd.ui.SummaryState
import com.dossiermd.ui.summaryForScope
import com.dossiermd.ui.summaryInstant
import java.security.MessageDigest
import java.time.Instant

/*
 * Complete summaries saved in the encrypted vault, one envelope per EXACT
 * summary scope (person, series and unit, half-open window and zone, histogram bins, AGP slots).
 * The envelope keeps the whole `SeriesSummaryOut` — resolved range numbers, states, sources and
 * inclusivity, both versions, suppressions, latest identity — never a mean or a preformatted
 * status. An empty `summaries` array is saved only when a successful complete response proved
 * the series absent from that window; it carries no policy and can classify nothing.
 * TWIN: iOS Data/Offline/MeasurementSummarySnapshot.swift. Shared key vectors:
 * tests/fixtures/measurement_summary_snapshot_v1.json.
 */

const val SUMMARY_SNAPSHOT_VERSION = 1
/** At most this many summary envelopes per family; the oldest synced is evicted first. */
const val SUMMARY_SNAPSHOT_CAP = 16
const val SUMMARY_SNAPSHOT_PREFIX = "measurement_summary_v1_"

// Every field defaults to null, never to a current version: Gson builds this class through its
// generated no-argument constructor, so a default version would make an envelope that has none
// read as current.
data class MeasurementSummarySnapshot(
    val snapshot_version: Int? = null,
    val policy_version: Int? = null,
    val canonical_version: Int? = null,
    val family_id: String? = null,
    val member_id: String? = null,
    val metric_type: String? = null,
    val custom_metric: String? = null,
    val unit: String? = null,
    val window_start: String? = null,
    val window_end_exclusive: String? = null,
    val tz: String? = null,
    val hist_bins: Int? = null,
    val agp_slots: Int? = null,
    val generated_at: String? = null,
    val summaries: List<SeriesSummaryOut>? = null,
)

/** Decimal UTC epoch microseconds — the key's spelling of an instant, identical for `Z`/`+00:00`. */
internal fun epochMicros(instant: Instant): String =
    (Math.multiplyExact(instant.epochSecond, 1_000_000L) + instant.nano / 1_000).toString()

private fun jsonString(value: String): String = buildString {
    append('"')
    for (c in value) when {
        c == '"' -> append("\\\"")
        c == '\\' -> append("\\\\")
        c == '\n' -> append("\\n")
        c == '\r' -> append("\\r")
        c == '\t' -> append("\\t")
        c == '\b' -> append("\\b")
        c == '\u000c' -> append("\\f")
        c < ' ' -> append("\\u").append(String.format("%04x", c.code))
        else -> append(c) // non-ASCII and '/' stay as they are
    }
    append('"')
}

/**
 * The canonical request JSON: `[familyId,memberId,metric,customMetric,unit,startUTC,endExclusiveUTC,
 * tz,1,1,histBins,agpSlots]`, compact, explicit nulls, non-ASCII and '/' unescaped, instants as
 * decimal epoch-microsecond strings. Hand-written (not Gson) so both clients produce the same bytes.
 */
fun summaryKeyPreimage(familyId: String, scope: SummaryScope): String {
    fun s(v: String?) = v?.let(::jsonString) ?: "null"
    return listOf(
        s(familyId), s(scope.memberId), s(scope.metric), s(scope.customMetric), s(scope.unit),
        s(epochMicros(scope.window.startInstant)), s(epochMicros(scope.window.endExclusiveInstant)),
        s(scope.window.tz), SUMMARY_POLICY_VERSION.toString(), SUMMARY_CANONICAL_VERSION.toString(),
        scope.histBins.toString(), scope.agpSlots.toString(),
    ).joinToString(",", "[", "]")
}

/** The vault dataset for one scope: no names or values in the file name, only a SHA-256. */
fun summaryDatasetName(familyId: String, scope: SummaryScope): String =
    SUMMARY_SNAPSHOT_PREFIX + MessageDigest.getInstance("SHA-256")
        .digest(summaryKeyPreimage(familyId, scope).toByteArray(Charsets.UTF_8))
        .joinToString("") { "%02x".format(it) }

fun summarySnapshotFor(familyId: String, scope: SummaryScope, summaries: List<SeriesSummaryOut>) = MeasurementSummarySnapshot(
    snapshot_version = SUMMARY_SNAPSHOT_VERSION, policy_version = SUMMARY_POLICY_VERSION,
    canonical_version = SUMMARY_CANONICAL_VERSION, family_id = familyId, member_id = scope.memberId, metric_type = scope.metric, custom_metric = scope.customMetric,
    unit = scope.unit, window_start = scope.window.start, window_end_exclusive = scope.window.end, tz = scope.window.tz,
    hist_bins = scope.histBins, agp_slots = scope.agpSlots,
    generated_at = summaries.firstOrNull()?.generated_at, summaries = summaries,
)

/**
 * Whether a saved envelope answers exactly [scope] for [familyId]: current versions (absent is
 * ineligible), the same person, series, unit, both instants, zone and options, and at most one
 * series — which must itself be a complete, current summary of that scope.
 */
fun summarySnapshotMatches(snapshot: MeasurementSummarySnapshot?, familyId: String, scope: SummaryScope): Boolean {
    if (snapshot == null) return false
    if (snapshot.snapshot_version != SUMMARY_SNAPSHOT_VERSION || snapshot.policy_version != SUMMARY_POLICY_VERSION ||
        snapshot.canonical_version != SUMMARY_CANONICAL_VERSION) return false
    if (snapshot.family_id != familyId || snapshot.member_id != scope.memberId || snapshot.metric_type != scope.metric ||
        snapshot.custom_metric != scope.customMetric || snapshot.unit != scope.unit || snapshot.tz != scope.window.tz ||
        snapshot.hist_bins != scope.histBins || snapshot.agp_slots != scope.agpSlots) return false
    if (summaryInstant(snapshot.window_start) != scope.window.startInstant ||
        summaryInstant(snapshot.window_end_exclusive) != scope.window.endExclusiveInstant) return false
    val rows = snapshot.summaries ?: return false
    return rows.size <= 1 && rows.all { summaryForScope(it, scope) is SummaryState.Ready }
}

/** The scope a response row belongs to, inside the request's own window and options. */
fun summaryRowScope(row: SeriesSummaryOut, memberId: String, window: MeasurementWindow, histBins: Int, agpSlots: Int) =
    SummaryScope(memberId, row.metric_type, row.custom_metric, row.unit, window, histBins, agpSlots)

/**
 * Split one SUCCESSFUL response for (person, window, options) into per-series envelopes. Every
 * row must be a complete current summary of this exact request, or the whole batch supplies
 * nothing. [absent] are series identities this same-option response proves absent from the window
 * (seen in another window's successful response): each gets an EMPTY envelope.
 */
fun summaryEnvelopes(
    familyId: String, memberId: String, window: MeasurementWindow, histBins: Int, agpSlots: Int,
    rows: List<SeriesSummaryOut>, absent: Collection<SummarySeriesId> = emptyList(),
): List<Pair<SummaryScope, MeasurementSummarySnapshot>> {
    val scoped = rows.map { summaryRowScope(it, memberId, window, histBins, agpSlots) to it }
    if (scoped.any { (scope, row) -> summaryForScope(row, scope) !is SummaryState.Ready }) return emptyList()
    if (scoped.map { it.first }.toSet().size != scoped.size) return emptyList()
    val present = scoped.map { (scope, _) -> SummarySeriesId(scope.metric, scope.customMetric, scope.unit) }.toSet()
    val empties = absent.filter { it !in present }.map { id ->
        val scope = SummaryScope(memberId, id.metric, id.customMetric, id.unit, window, histBins, agpSlots)
        scope to summarySnapshotFor(familyId, scope, emptyList())
    }
    return scoped.map { (scope, row) -> scope to summarySnapshotFor(familyId, scope, listOf(row)) } + empties
}

data class SummarySeriesId(val metric: String, val customMetric: String?, val unit: String?)

fun SeriesSummaryOut.seriesId() = SummarySeriesId(metric_type, custom_metric, unit)

/**
 * The vault side of the envelopes. Every call runs under the caller's existing publication
 * fence (sweep, write-through) or inside the vault's own monitor; nothing here decides scope.
 */
object MeasurementSummaryVault {
    private val gson = AppGson

    /**
     * Write [envelopes] — ordered LOWEST priority first — then evict beyond [SUMMARY_SNAPSHOT_CAP].
     * Returns false and writes nothing when [epoch] (captured before the fetch) is no longer the
     * family's summary epoch: the answer predates an invalidation. Callers hold the vault monitor.
     *
     * Eviction removes, in order: envelopes this call did not write (oldest `synced_at`, then
     * name), then this call's own envelopes from the lowest priority up — so a sweep never evicts
     * a higher-priority scope it wrote in the same pass, whatever the clock resolution.
     * Only this prefix is evicted: readings, queue and every other dataset stay.
     */
    fun save(
        vault: OfflineVault, userId: String, familyId: String,
        envelopes: List<Pair<SummaryScope, MeasurementSummarySnapshot>>, epoch: Long? = null,
    ): Boolean = synchronized(vault) {
        if (epoch != null && vault.summaryEpoch(userId, familyId) != epoch) return false
        val written = envelopes.map { (scope, envelope) ->
            summaryDatasetName(familyId, scope).also { vault.write(userId, familyId, it, gson.toJson(envelope)) }
        }
        evict(vault, userId, familyId, written)
        true
    }

    fun evict(vault: OfflineVault, userId: String, familyId: String, written: List<String> = emptyList()) {
        val saved = vault.datasetsWithPrefix(userId, familyId, SUMMARY_SNAPSHOT_PREFIX).map { it.first }
        val excess = saved.size - SUMMARY_SNAPSHOT_CAP
        if (excess <= 0) return
        val mine = written.distinct().filter { it in saved }
        val order = saved.filter { it !in mine } + mine
        order.take(excess).forEach { vault.remove(userId, familyId, it) }
    }

    /** Retire every saved summary of this family — a measurement, range, condition or roster
     *  change makes them stale before any refetch has answered. The epoch moves first, so a fetch
     *  already on the wire can no longer save its pre-change answer. */
    fun invalidate(vault: OfflineVault, userId: String, familyId: String) {
        synchronized(vault) {
            vault.bumpSummaryEpoch(userId, familyId)
            vault.datasetsWithPrefix(userId, familyId, SUMMARY_SNAPSHOT_PREFIX).forEach { vault.remove(userId, familyId, it.first) }
        }
        // Everything computed from those summaries retires on the same change (the widget's
        // saved status). The listener only schedules work; it never runs under this lock's caller.
        vault.onSummariesRetired?.invoke(userId, familyId)
    }

    /** The saved envelope for exactly [scope] with its `synced_at`, or null (absent, corrupt or ineligible). */
    fun read(vault: OfflineVault, userId: String, familyId: String, scope: SummaryScope): Pair<MeasurementSummarySnapshot, Long>? {
        val stored = vault.read(userId, familyId, summaryDatasetName(familyId, scope)) ?: return null
        val snapshot = runCatching { gson.fromJson(stored.first, MeasurementSummarySnapshot::class.java) }.getOrNull()
        return snapshot?.takeIf { summarySnapshotMatches(it, familyId, scope) }?.let { it to stored.second }
    }
}
