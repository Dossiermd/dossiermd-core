package com.dossiermd.data

import com.dossiermd.health.healthConnectAppLabel
import java.time.Instant
import kotlin.math.min
import org.json.JSONArray
import org.json.JSONObject

/**
 * The pure core of the fast-CGM paths: parsing a pushed `glucodata.Minute` broadcast, deciding
 * whether we may ingest it, labelling who sent it, batching the flush, and telling the periodic
 * worker to stand down while the live service is running.
 *
 * **Why this is separate from the receiver.** `GlucoseBroadcastReceiver` is an **exported**
 * component — every app on the phone can invoke it with attacker-chosen extras. So the receiver
 * holds no policy: every decision that could crash us, admit junk into a medical record, or
 * misattribute a reading lives here as a pure function over plain values, and is unit-tested
 * (GlucoseBroadcastTest) case by case, where the Robolectric receiver test
 * (`notify/GlucoseBroadcastReceiverTest`) can only drive whole broadcasts. Same split, and the same
 * reasoning, as `widget/WidgetData.kt`'s `widgetMode(...)`.
 *
 * The broadcast is the Juggluco standard, which GlucoDataHandler re-broadcasts; it is how those
 * apps reach ~1-minute glucose without polling. No permission guards it, by design of that
 * standard — which is exactly why everything below is defensive.
 */

/** The Juggluco/GDH broadcast we listen for. */
const val GLUCODATA_ACTION = "glucodata.Minute"

private const val EXTRA_MGDL = "glucodata.Minute.mgdl"
private const val EXTRA_TIME = "glucodata.Minute.Time"

// GlucoDataHandler stamps the app a reading originally came from. Juggluco sends no such extra,
// and the platform's own answer is available only on API 34+, so a null label is an ordinary
// outcome rather than a failure (see broadcastSourceApp).
private val SOURCE_PACKAGE_EXTRAS = listOf("gdh.source.package", "glucodata.Minute.Package")

// Physiologically implausible readings are refused outright. A CGM cannot report 0 or 5000 mg/dL;
// anything outside this is a broken sender or a hostile one, and either way it must not land in
// someone's chart. These are the outer bounds of "conceivably real", not a clinical range.
internal const val GLUCOSE_MIN_MGDL = 10.0
internal const val GLUCOSE_MAX_MGDL = 1000.0

// Anti-replay. A reading older than this is refused even though it is otherwise well-formed:
// re-sending yesterday's broadcast must not be able to rewrite history, and a genuine live feed is
// never hours behind. Gaps are the CGM poller's job to backfill, not a stale broadcast's.
internal const val BROADCAST_MAX_AGE_MS = 6 * 60 * 60 * 1000L

// `Measurement.source_app` is String(120) server-side. Over-length does NOT fail loudly: the batch
// endpoint validates each row and SKIPS the invalid ones, returning 200 with a `skipped` count
// (app/api/measurement.py). Because this label is stamped on EVERY draft in a flush, one over-long
// value would make the server discard the whole batch, report success, and leave us clearing the
// buffer — silent total data loss, with nothing surfaced. Hence the hard cap, applied AFTER
// labelling. Do not relax it believing a rejection would be visible.
internal const val SOURCE_APP_MAX = 120

// Android's own package-name limit is 255. Shape-validated before it is used for anything, since
// this string is attacker-chosen and ends up in a request body.
private val PACKAGE_RE = Regex("[A-Za-z0-9_.]{3,255}")

/** How many pending readings the flush buffer holds before the oldest are dropped. */
internal const val BUFFER_MAX = 60

/** How long one flush POST may take. A slice is ten readings, so a link that needs longer is as good
 *  as none. */
internal const val FLUSH_SLICE_DEADLINE_MS = 60_000L

/** The most readings one flush POST carries (~10 minutes on a 1-minute feed) — see [flushSlices]
 *  for why a full buffer is never sent in one request — and the count at which a buffer with no
 *  debounce clock is sent anyway ([shouldFlush]). */
internal const val FLUSH_COUNT = 10

/** Send once we have been holding the oldest pending reading this long — or, after a failed
 *  flush, this long since that failure. */
internal const val FLUSH_DEBOUNCE_MS = 5 * 60 * 1000L

/**
 * Coerce a broadcast extra to a number without ever throwing.
 *
 * Senders disagree about the numeric type (`Int` mg/dL from GDH, `Float` from some Juggluco
 * builds, occasionally a `String`), and an unchecked cast inside an exported receiver turns a
 * malformed extra into a remote crash of the whole app.
 */
private fun numberOf(v: Any?): Double? = when (v) {
    is Number -> v.toDouble()
    is String -> v.trim().toDoubleOrNull()
    else -> null
}?.takeIf { !it.isNaN() && !it.isInfinite() }

/**
 * Parse one `glucodata.Minute` payload into a reading, or null if it is in any way unfit.
 *
 * Pure (clock injected via [nowMillis]) so every rule is unit-tested. Returning null rather than
 * throwing is deliberate: a bad extra is a dropped reading, never a crash.
 *
 * **A future timestamp is CLAMPED to now — never accepted, never merely rejected.** Both apps read
 * the same `System.currentTimeMillis()`, so a future reading is not clock skew; it is a broken or
 * hostile sender. The server refuses a future reading, and one at a wrong time does not belong in
 * a chart. (Contrast `LibreLinkUpClient`'s 5-minute future grace, which is right there because
 * those timestamps come from Abbott's *server* clock, not this device's.)
 */
fun parseGlucodataBroadcast(
    extras: Map<String, Any?>,
    nowMillis: Long = System.currentTimeMillis(),
): GlucoseReading? {
    val mgdl = numberOf(extras[EXTRA_MGDL]) ?: return null
    if (mgdl < GLUCOSE_MIN_MGDL || mgdl > GLUCOSE_MAX_MGDL) return null
    // A missing/zero timestamp means "just now" — senders that omit it are broadcasting live.
    val raw = numberOf(extras[EXTRA_TIME])?.toLong()?.takeIf { it > 0L } ?: nowMillis
    val at = min(raw, nowMillis)
    if (at < nowMillis - BROADCAST_MAX_AGE_MS) return null
    return GlucoseReading(Instant.ofEpochMilli(at), mgdl)
}

/**
 * A friendly label for the app that sent the broadcast, for `Measurement.source_app` provenance.
 *
 * **The sender is self-declared and unauthenticated.** The package extra is written by the sender,
 * and even [sentFromPackage] — the platform's own answer, `BroadcastReceiver.getSentFromPackage()`
 * on API 34+ — is used purely as a label here. This is a *label on a chart row*, never an input to
 * a trust decision; nothing anywhere may branch on it. It is validated only so an attacker-chosen
 * string can't break the request that carries it.
 *
 * There is deliberately **no `Intent.getPackage()` fallback**: that field is the package an intent
 * was addressed *to*, so on a received broadcast it is OUR package — it would label every Juggluco
 * reading "Dossiermd".
 */
fun broadcastSourceApp(extras: Map<String, Any?>, sentFromPackage: String?): String? {
    val raw = SOURCE_PACKAGE_EXTRAS.firstNotNullOfOrNull { extras[it] as? String } ?: sentFromPackage
    val pkg = raw?.trim()?.takeIf { PACKAGE_RE.matches(it) } ?: return null
    // Cap AFTER labelling: healthConnectAppLabel's unknown-package branch returns the package's
    // last segment, so a long dotless name comes back at full length (see SOURCE_APP_MAX).
    return healthConnectAppLabel(pkg).take(SOURCE_APP_MAX)
}

/**
 * The label a pushed reading is stored with. None when the LibreView connection on this phone files
 * to the same person: the server tells writers apart by this label, so a minute that both paths
 * send would be stored twice.
 */
internal fun storedSourceApp(app: String?, targetMember: String, libreMember: String?): String? =
    app.takeUnless { targetMember == libreMember }

/** The family + person a pushed reading may be written to. */
data class BroadcastTarget(val familyId: String, val memberId: String)

/**
 * The ONE decision about whether a pushed reading may be ingested, and for whom.
 *
 * Kept pure and out of the receiver so "opt-in off ⇒ nothing is ever ingested" is an executable
 * test rather than a claim about device-only code.
 *
 * Returns null — meaning drop the reading silently — unless the user opted in, we hold a usable
 * session, and we know exactly whose chart this is. There is deliberately **no fallback to "the
 * first member"**: a glucose reading filed against the wrong person is far worse than a lost one.
 *
 * @param enabled the user's explicit opt-in (default off — this path lets another app write to a
 *   medical record, so it is never on by default).
 * @param hasSession a usable token exists; false while the app lock is armed, when we could not
 *   authenticate the flush anyway.
 */
fun broadcastTarget(
    enabled: Boolean,
    hasSession: Boolean,
    familyId: String?,
    memberId: String?,
): BroadcastTarget? {
    if (!enabled || !hasSession) return null
    val family = familyId?.trim().orEmpty()
    val member = memberId?.trim().orEmpty()
    if (family.isEmpty() || member.isEmpty()) return null
    return BroadcastTarget(family, member)
}

/**
 * Whether the pending buffer should be POSTed now, or held for more readings.
 *
 * A 1-minute feed is ~1,440 readings a day; one POST each would be indefensible in battery, data
 * and server load, so this is what keeps the path batched. [bufferedSinceMillis] is when the
 * oldest pending reading was **received** — [bufferReading] is what guarantees that — or when
 * the last flush FAILED, which restarts it (`TokenStore.restartCgmBroadcastDebounce`).
 *
 * **A full buffer still waits for that clock.** A failed flush keeps its readings, so during an
 * outage the buffer climbs past [FLUSH_COUNT] and stays there (it is capped at [BUFFER_MAX], never
 * drained). The count used to return before the clock was read, so from then on every broadcast
 * was "due" — one POST attempt per reading for the rest of the outage, with the restarted clock
 * never consulted. A real 1-minute feed is unaffected: its clock is due at the sixth reading.
 * The count only decides a buffer with NO clock, and [bufferReading] — the only production
 * caller — always supplies one, so in practice batching is the clock alone.
 *
 * **A marker more than one debounce in the FUTURE is stale, and the buffer is due.** It means the
 * wall clock moved backwards after the marker was written (it ran fast, then network time
 * corrected it), and nothing else would ever rewrite it: appending keeps an existing marker, and
 * only a flush clears or restarts one. Waiting for the corrected clock to catch up would hold the
 * buffer for as long as the error was — hours — while a 1-minute feed rolls the oldest readings out
 * of [BUFFER_MAX]. A smaller step back is ordinary (an NTP nudge, or two overlapping receivers each
 * writing their own `now`) and costs at most one extra window. `liveSyncActive` treats a
 * heartbeat from the future as stale for the same reason.
 */
internal fun shouldFlush(pendingCount: Int, bufferedSinceMillis: Long?, nowMillis: Long): Boolean {
    if (pendingCount <= 0) return false
    if (bufferedSinceMillis != null && bufferedSinceMillis - nowMillis > FLUSH_DEBOUNCE_MS) return true
    if (pendingCount >= FLUSH_COUNT) {
        return bufferedSinceMillis == null || nowMillis - bufferedSinceMillis >= FLUSH_DEBOUNCE_MS
    }
    // Unknown start (a pref lost mid-batch) — hold; the next append re-establishes a marker.
    val since = bufferedSinceMillis ?: return false
    return nowMillis - since >= FLUSH_DEBOUNCE_MS
}

/** The pending buffer after appending one reading, and whether it is now due to be sent. */
internal data class BufferState(
    val pending: List<GlucoseReading>,
    val since: Long,
    val flush: Boolean,
    /** Readings that fell out of the full buffer and can no longer be sent. */
    val dropped: Int = 0,
)

/**
 * Append a received reading to the pending buffer and decide whether to flush.
 *
 * **The debounce clock starts at RECEIPT ([receivedAtMillis]), never at the reading's own
 * timestamp.** That distinction is the whole correctness of the batching: senders re-broadcast
 * values that are already minutes old (Libre 2 through GlucoDataHandler advances the value's
 * timestamp only every ~5 minutes while broadcasting every minute), so seeding the clock from
 * `reading.measuredAt` would make the very first reading of a batch look overdue and collapse this
 * straight back into a POST per reading — the exact thing the buffer exists to prevent.
 *
 * Keeping the newest [BUFFER_MAX] bounds the stored pref if flushes keep failing. A minute that waits
 * already, or was sent ([sentMinutes]), is not added again: senders repeat a reading, and the repeats
 * would push real readings out. Two apps that push one sensor would store each minute twice, because
 * the server tells writers apart by their label.
 */
internal fun bufferReading(
    existing: List<GlucoseReading>,
    existingSince: Long?,
    reading: GlucoseReading,
    receivedAtMillis: Long,
    sentMinutes: Set<Long> = emptySet(),
): BufferState {
    val since = existingSince ?: receivedAtMillis
    val known = reading.minute in sentMinutes || existing.any { it.minute == reading.minute }
    val all = if (known) existing else existing + reading
    val pending = all.takeLast(BUFFER_MAX)
    return BufferState(pending, since, shouldFlush(pending.size, since, receivedAtMillis), all.size - pending.size)
}

/**
 * The pending buffer as the POSTs one flush sends: oldest first, at most [FLUSH_COUNT] each.
 *
 * **Why a full buffer is never one request.** A full buffer is exactly what a flush carries after an
 * outage — [BUFFER_MAX] readings, plus the rows the server echoes back, over a link that is often
 * still poor. Each slice has its own [FLUSH_SLICE_DEADLINE_MS] and leaves the buffer as it lands, so
 * a slow link drains the buffer over one flush or a few, and never loses progress.
 *
 * **Oldest first**, because those are the next to roll out of the capped buffer.
 */
internal fun flushSlices(pending: List<GlucoseReading>): List<List<GlucoseReading>> =
    pending.sortedBy { it.measuredAt }.chunked(FLUSH_COUNT)

/**
 * The buffer a successful flush leaves behind: everything in it that the flush did NOT send.
 *
 * A flush sends the snapshot it was handed, but the buffer is shared — a second sender's
 * `onReceive` (GlucoDataHandler AND Juggluco is a real setup) can append while the POST is in
 * flight. Dropping the whole buffer on success lost that reading for good: the feed is push-only,
 * so nothing re-delivers it. Matched on measured time (to the millisecond the buffer stores) and
 * value, which is a reading's whole identity here.
 */
internal fun remainingAfterFlush(
    existing: List<GlucoseReading>,
    sent: List<GlucoseReading>,
): List<GlucoseReading> {
    val sentKeys = sent.mapTo(HashSet()) { it.measuredAt.toEpochMilli() to it.valueMgdl }
    return existing.filterNot { (it.measuredAt.toEpochMilli() to it.valueMgdl) in sentKeys }
}

/** The minute the server files a reading under. */
internal val GlucoseReading.minute: Long get() = measuredAt.epochSecond / 60L

/** Pushed readings that were dropped before they could be saved, and when the latest was dropped. */
data class DroppedReadings(val count: Int, val latestAtMillis: Long)

/**
 * Is the live foreground pull currently running and doing its job?
 *
 * `CgmSyncWorker` calls this to stand down rather than double-polling Abbott. It is a HEARTBEAT
 * rather than a "live enabled" flag on purpose: a flag would still read true after the service was
 * killed by process death (where `onDestroy` never runs), and cancelled periodic work does not
 * come back across a reboot — so the worker would skip forever and there would be **zero**
 * pollers. A stale heartbeat simply lets the worker take over again.
 */
internal fun liveSyncActive(heartbeatMillis: Long?, intervalMin: Int, nowMillis: Long): Boolean {
    val beat = heartbeatMillis ?: return false
    if (beat > nowMillis) return false // clock moved backwards — treat as stale, never as fresh
    return nowMillis - beat < 2L * intervalMin.coerceIn(1, 60) * 60_000L
}

/** Serialise the pending flush buffer. */
internal fun encodeBufferedReadings(readings: List<GlucoseReading>): String {
    val arr = JSONArray()
    readings.takeLast(BUFFER_MAX).forEach {
        arr.put(JSONObject().put("t", it.measuredAt.toEpochMilli()).put("v", it.valueMgdl).putOpt("a", it.sourceApp))
    }
    return arr.toString()
}

/**
 * Read the pending flush buffer back. Never throws — a corrupt pref reads as "nothing pending".
 *
 * The buffer is persisted rather than held in memory because this feed is **push-only**: if the OS
 * kills the process between broadcasts, nothing ever re-delivers what we were holding.
 */
internal fun decodeBufferedReadings(json: String?): List<GlucoseReading> {
    if (json.isNullOrBlank()) return emptyList()
    return runCatching {
        val arr = JSONArray(json)
        (0 until arr.length()).mapNotNull { i ->
            val o = arr.optJSONObject(i) ?: return@mapNotNull null
            val t = o.optLong("t", 0L).takeIf { it > 0L } ?: return@mapNotNull null
            val v = o.optDouble("v", Double.NaN).takeIf { !it.isNaN() } ?: return@mapNotNull null
            GlucoseReading(Instant.ofEpochMilli(t), v, o.optString("a").ifEmpty { null })
        }
    }.getOrDefault(emptyList())
}
