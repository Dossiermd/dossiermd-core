package com.dossiermd.health

import android.app.AppOpsManager
import android.app.usage.UsageEvents
import android.app.usage.UsageStatsManager
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Process
import android.provider.Settings
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId

// UsageEvents.Event type codes, spelled as literals on purpose. ACTIVITY_STOPPED/DEVICE_SHUTDOWN/
// DEVICE_STARTUP are API-29 *fields* and SCREEN_NON_INTERACTIVE is an API-28 one, while minSdk is
// 26 — naming ANY of them would fail lint's NewApi (CI runs lintDebug with no baseline). The API-29
// renames kept the same integer values — they're persisted in the platform's usage DB and can never
// change — so one numeric branch covers 26→37 with no SDK_INT fork, and events absent below their
// API level simply never arrive. That last part is essential: below API 28 there is no
// SCREEN_NON_INTERACTIVE and below 29 no ACTIVITY_STOPPED or DEVICE_SHUTDOWN, so on those versions
// a dropped ACTIVITY_PAUSED leaves a session with no backstop closer at all — which is why the walk
// BOUNDS an unclosed session (see EV_ACTIVITY_RESUMED in [foregroundIntervals]) instead of trusting
// a closer to arrive.
//
//   name                                     value  API  effect
//   ACTIVITY_RESUMED / MOVE_TO_FOREGROUND        1   21  opens this activity, closes every other
//   ACTIVITY_PAUSED  / MOVE_TO_BACKGROUND        2   21  closes that activity
//   ACTIVITY_STOPPED                            23   29  closes that activity
//   SCREEN_NON_INTERACTIVE                      16   28  closes ALL open sessions
//   DEVICE_SHUTDOWN                             26   29  closes ALL open sessions
//   DEVICE_STARTUP                              27   29  closes ALL open sessions
//
// Deliberately NOT openers: SCREEN_INTERACTIVE(15)/KEYGUARD_HIDDEN(18) — screen-on is not
// app-in-foreground (always-on display, keyguard, notification peek), and treating them as openers
// would reintroduce the over-count; FOREGROUND_SERVICE_START/STOP(19/20) — music playing with the
// screen off is not screen time. Every other type falls through the walk and is ignored.
private const val EV_ACTIVITY_RESUMED = 1
private const val EV_ACTIVITY_PAUSED = 2
private const val EV_ACTIVITY_STOPPED = 23
private const val EV_SCREEN_NON_INTERACTIVE = 16
private const val EV_DEVICE_SHUTDOWN = 26
private const val EV_DEVICE_STARTUP = 27

/**
 * One UsageEvents record reduced to what the walk needs (no framework types → unit-testable).
 *
 * [className] is identity, not decoration: navigating A→B *inside* one app is
 * `A.onPause → B.onResume → A.onStop`, so a session keyed by package alone gets closed by the
 * PREVIOUS activity's stop (see [foregroundIntervals]).
 */
data class ScreenEvent(
    val timestampMs: Long,
    val packageName: String,
    val className: String,
    val type: Int,
)

/**
 * Start of the oldest local day in a [days]-day window ending on [nowMillis]'s date.
 *
 * This is the ONE definition of the **clip bound**: every interval is clipped to it and every day
 * bucket sits inside it, so what gets aggregated is exactly the window that was asked for. Two
 * independently-computed bounds that were *meant* to be equal are how you silently aggregate a
 * different window than you queried.
 *
 * The `queryEvents` range deliberately does NOT equal this — see [queryStartMs]. That asymmetry is
 * intentional and strictly one-directional (query wider, aggregate narrow), which is the opposite
 * of drift: extra events can only complete a session, never widen the window.
 */
fun windowStartMs(days: Int, zone: ZoneId, nowMillis: Long): Long {
    val today = Instant.ofEpochMilli(nowMillis).atZone(zone).toLocalDate()
    return today.minusDays((days - 1).coerceAtLeast(0).toLong())
        .atStartOfDay(zone).toInstant().toEpochMilli()
}

/**
 * How far before [windowStartMs] the event query reaches back. No foreground session legitimately
 * runs for a whole day, so a day is ample to pick up the RESUMED of a session that was already
 * running when the window opened.
 */
private const val QUERY_LOOKBACK_MS = 24L * 60L * 60L * 1000L

/**
 * Start of the `queryEvents` range for the same window: [windowStartMs] minus [QUERY_LOOKBACK_MS].
 *
 * Querying from the clip bound itself can never return the RESUMED that opened a session already
 * running at the window start; the in-window PAUSED is then an orphan and dropped, so the whole
 * cross-midnight session vanishes — always from the OLDEST day of the window. That is not cosmetic:
 * the caller re-posts a SLIDING 7-day window with `overwrite=true` every few hours, so each day is
 * written many times and the LAST writes are the ones taken when that day is oldest. Last write
 * wins, so every day would converge on its worst reading.
 *
 * Aggregation still clips to [windowStartMs], so the extra events can only complete a session.
 */
fun queryStartMs(days: Int, zone: ZoneId, nowMillis: Long): Long =
    windowStartMs(days, zone, nowMillis) - QUERY_LOOKBACK_MS

/**
 * The **union** of foreground intervals in [events], as disjoint ascending `(start, endExclusive)`
 * pairs clipped to `[windowStartMs, windowEndMs]`. Union is the whole point: wall-clock time is
 * counted once however many packages claim it, so the total is structurally incapable of exceeding
 * the window — clipping is the clamp, no separate guard needed.
 *
 * Sessions are keyed by **(package, class)**, the granularity Android actually emits at: navigating
 * A→B inside one app is `A.onPause → B.onResume → A.onStop`, so a package-keyed walk lets A's
 * STOPPED close B's freshly-opened session and then drops B's own PAUSED as an orphan — losing
 * about half of an ordinary in-app session. Finer keying cannot over-count, because the result is a
 * union over wall clock however many keys contribute to it.
 *
 * Every rule below biases toward UNDER-count — OEM builds batch and drop events, and a rule that
 * degrades upward is how you get an impossible number — with ONE exception, called out where it
 * happens: a session still open at the end is closed at the end of the window.
 */
fun foregroundIntervals(
    events: List<ScreenEvent>,
    windowStartMs: Long,
    windowEndMs: Long,
): List<Pair<Long, Long>> {
    if (windowEndMs <= windowStartMs) return emptyList()
    val open = HashMap<Pair<String, String>, Long>()
    val spans = ArrayList<Pair<Long, Long>>()
    // Stable sort (TimSort), so a PAUSE and a RESUME sharing a millisecond keep their emitted order.
    for (e in events.sortedBy { it.timestampMs }) {
        val t = e.timestampMs.coerceIn(windowStartMs, windowEndMs)
        val key = e.packageName to e.className
        when (e.type) {
            EV_ACTIVITY_RESUMED -> {
                // A resume is evidence every OTHER open session has ended — normally only one
                // thing is in front — and it is what BOUNDS a close that never arrived (dropped by an
                // OEM batcher, with no backstop closer below API 28/29 — see the constants block)
                // to "time until the next resume" instead of "time until now".
                //
                // Under a union it is free whenever the overlapping sessions end together: a
                // genuine split-screen pair A[09:00,10:00] + B[09:01,10:00] becomes
                // A[09:00,09:01] ∪ B[09:01,10:00], which merges straight back to [09:00,10:00].
                // What it does cost is the TAIL of a multi-resume (split-screen) session that
                // outlives the app resumed over it and never re-resumes — that tail is lost. A
                // bounded under-count in a rare layout is the deliberate price of not fabricating
                // hours in a common one. Iterator.remove() is the safe way to prune while walking.
                val others = open.entries.iterator()
                while (others.hasNext()) {
                    val other = others.next()
                    if (other.key == key) continue
                    if (t > other.value) spans.add(other.value to t)
                    others.remove()
                }
                // A duplicate RESUMED for an already-open activity keeps the EARLIER start.
                if (!open.containsKey(key)) open[key] = t
            }
            // An orphan close (no matching open) is DROPPED, never backfilled to windowStart:
            // backfilling would fabricate up to a full day, and Android routinely emits PAUSED then
            // STOPPED for one activity, so the second close would do exactly that.
            EV_ACTIVITY_PAUSED, EV_ACTIVITY_STOPPED ->
                open.remove(key)?.let { start -> if (t > start) spans.add(start to t) }
            // Screen off / reboot with no PAUSE. Without this, an app that was foreground when the
            // screen switched off keeps an interval open to the end of the window, silently
            // re-creating the over-count across every overnight period; DEVICE_STARTUP catches the
            // unclean reboot that wrote no shutdown. Clear AFTER the inner loop — never mutate the
            // map while iterating it.
            EV_SCREEN_NON_INTERACTIVE, EV_DEVICE_SHUTDOWN, EV_DEVICE_STARTUP -> {
                for (start in open.values) if (t > start) spans.add(start to t)
                open.clear()
            }
        }
    }
    // The one rule that can bias UPWARD. Because a RESUMED closes every other session, this set
    // holds at most the most-recently-resumed activity — normally genuinely in use: when the user
    // taps "Sync now", we are the resumed app. It stays a guess when THAT activity's close was
    // dropped and the phone was then never touched again, and no later event exists to bound it;
    // that residual is accepted, not solved.
    for (start in open.values) if (windowEndMs > start) spans.add(start to windowEndMs)

    spans.sortWith(compareBy({ it.first }, { it.second }))
    val merged = ArrayList<Pair<Long, Long>>(spans.size)
    for ((start, end) in spans) {
        val last = merged.lastOrNull()
        // `<=` so ADJACENT spans coalesce too, not just overlapping ones.
        if (last != null && start <= last.second) {
            if (end > last.second) merged[merged.lastIndex] = last.first to end
        } else {
            merged.add(start to end)
        }
    }
    return merged
}

/**
 * Per-local-day screen minutes for the [days] days ending on [nowMillis]'s date, oldest→newest.
 *
 * Intervals are merged across the WHOLE window first and split into days after, so a session
 * crossing midnight splits across both days instead of being counted twice. Each day's bounds come
 * from [zone], so the implicit cap is the day's REAL length — a Europe/London DST day is 25 hours
 * (1500 min) or 23 (1380), which a hardcoded 1440 would get wrong. Days totalling zero are omitted
 * (see [ScreenTimeManager.dailyScreenMinutes] for why that matters).
 */
fun dailyMinutesFromEvents(
    events: List<ScreenEvent>,
    days: Int,
    zone: ZoneId,
    nowMillis: Long,
): List<Pair<LocalDate, Int>> {
    val intervals = foregroundIntervals(events, windowStartMs(days, zone, nowMillis), nowMillis)
    val today = Instant.ofEpochMilli(nowMillis).atZone(zone).toLocalDate()
    val out = ArrayList<Pair<LocalDate, Int>>()
    var day = today.minusDays((days - 1).coerceAtLeast(0).toLong())
    while (!day.isAfter(today)) {
        val dayStart = day.atStartOfDay(zone).toInstant().toEpochMilli()
        val dayEnd = day.plusDays(1).atStartOfDay(zone).toInstant().toEpochMilli()
        var ms = 0L
        for ((s, e) in intervals) {
            val lo = maxOf(s, dayStart)
            val hi = minOf(e, dayEnd)
            if (hi > lo) ms += hi - lo
        }
        val minutes = (ms / 60_000L).toInt()
        if (minutes > 0) out.add(day to minutes)
        day = day.plusDays(1)
    }
    return out
}

/**
 * Reads Android "digital wellbeing" screen time via [UsageStatsManager] — the special
 * `PACKAGE_USAGE_STATS` / "Usage access" permission the user grants in system Settings (not a
 * runtime prompt). This is deliberately SEPARATE from Health Connect: screen time isn't a
 * Health Connect data type, so it needs its own reader. Everything here runs on-device;
 * only the daily minute totals the repository POSTs (`screen_time` measurements) ever leave.
 *
 * iOS has no equivalent — Apple walls Screen Time (DeviceActivity/FamilyControls) off from
 * third-party apps, so this feature is Android-only (a recorded parity exception).
 */
object ScreenTimeManager {
    /** Whether the user has granted this app "Usage access" (a Settings toggle). */
    fun hasUsageAccess(context: Context): Boolean {
        val appOps = context.getSystemService(Context.APP_OPS_SERVICE) as? AppOpsManager ?: return false
        val mode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            appOps.unsafeCheckOpNoThrow(
                AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), context.packageName,
            )
        } else {
            @Suppress("DEPRECATION")
            appOps.checkOpNoThrow(
                AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), context.packageName,
            )
        }
        return mode == AppOpsManager.MODE_ALLOWED
    }

    /** The system "Usage access" settings screen where the user grants the permission. */
    fun usageAccessSettingsIntent(): Intent =
        Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)

    /**
     * Total screen time (minutes) per local day for the last [days] days, including today up to
     * now, oldest→newest.
     *
     * Screen time here means the **union of foreground-app intervals**: wall-clock time counted
     * ONCE however many packages claim it. That is why this walks `queryEvents` rather than
     * `queryAndAggregateUsageStats` — the latter returns a map keyed by package, so summing its
     * values adds per-package totals ACROSS packages and counts every moment two packages are both
     * credited (launcher during transitions, split-screen, picture-in-picture, sticky foreground
     * entries). It de-duplicates buckets *within* a package and does nothing between them; summing
     * thirty apps produced a real, stored, charted 33-hour day.
     *
     * ONE query spans the whole window and days are split out after merging, so a session crossing
     * midnight is reasoned about once rather than at every day boundary. The query starts a
     * lookback EARLIER than the aggregation window ([queryStartMs]) so the oldest day doesn't lose
     * a session that began the night before.
     *
     * Days totalling zero are OMITTED rather than reported as a genuine zero. That is essential:
     * `queryEvents` is served only from daily interval files the platform prunes after roughly ten
     * days (less on some OEM ROMs; no retention is contractual), so a pruned day returns nothing —
     * and the caller writes with `overwrite=true`, meaning a hard zero would destroy real history.
     * A failed read returns empty for the same reason: no drafts posted beats bad drafts posted.
     */
    fun dailyScreenMinutes(context: Context, days: Int): List<Pair<LocalDate, Int>> {
        val usm = context.getSystemService(Context.USAGE_STATS_SERVICE) as? UsageStatsManager
            ?: return emptyList()
        val zone = ZoneId.systemDefault()
        val now = System.currentTimeMillis()
        if (windowStartMs(days, zone, now) >= now) return emptyList()
        val events = runCatching {
            val drained = ArrayList<ScreenEvent>()
            val stream = usm.queryEvents(queryStartMs(days, zone, now), now)
            val event = UsageEvents.Event()
            while (stream.hasNextEvent()) {
                // getNextEvent returns false when it could NOT fill the record. The reused instance
                // then still holds the previous iteration's fields, so accepting it would duplicate
                // an event (or invent one on the first pass) — stop instead.
                if (!stream.getNextEvent(event)) break
                // getNextEvent MUTATES and reuses this one Event instance, so the fields have to be
                // copied out here; getPackageName()/getClassName() are null for some system-scoped
                // events (a screen-off carries neither).
                drained.add(
                    ScreenEvent(
                        timestampMs = event.timeStamp,
                        packageName = event.packageName ?: "",
                        className = event.className ?: "",
                        type = event.eventType,
                    ),
                )
            }
            drained
        }.getOrNull() ?: return emptyList()
        return dailyMinutesFromEvents(events, days, zone, now)
    }
}
