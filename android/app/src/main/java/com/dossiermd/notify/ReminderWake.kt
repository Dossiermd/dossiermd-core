package com.dossiermd.notify

import android.content.Context
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.offline.OfflinePolicy
import java.time.Clock
import java.time.Instant
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneOffset
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.withTimeoutOrNull

/**
 * The one-shot reminder wake. A reminder with a clock time, or a refill alert held until morning, only appears in the feed once its `due_at` has
 * passed, and the periodic [ReminderWorker] runs every 1–6 hours — so on its own a 21:00
 * medication reminder could surface hours late. After each successful poll the worker asks the
 * server when the next one falls due and arms a single poll just after it.
 *
 * Android-only: iOS has no background poll (tracked as an issue). The decision is pure and pinned
 * by ReminderWakeTest; the WorkManager wiring ([Reminders.pollAfter]) is device-only.
 */

/** Look no further ahead than this: anything later is picked up (and re-armed) by a periodic poll
 *  long before it is due. */
const val WAKE_MAX_AHEAD_MS = 24 * 60 * 60 * 1000L

/** Run the wake this long after `due_at`, so the reminder is already due (the feed hides rows
 *  whose `due_at` is still ahead). */
const val WAKE_SLACK_MS = 30_000L

/** A due time at most this far behind [nextWakeDelayMs]'s `now` is still armed. The server only names
 *  one that is ahead of its own clock, so it either fell due while the answer was on its way or `now`
 *  is a phone clock that runs ahead. It can't loop: the server stops naming it once it is due. */
const val WAKE_MAX_BEHIND_MS = 5 * 60 * 1000L

/** How long to wait before the next wake: null when there is nothing to arm (nothing due, a due
 *  time long past, or further ahead than [maxAheadMs]); never under [WAKE_SLACK_MS]. */
fun nextWakeDelayMs(nextDueAt: Instant?, now: Instant, maxAheadMs: Long = WAKE_MAX_AHEAD_MS): Long? {
    if (nextDueAt == null) return null
    val ahead = nextDueAt.toEpochMilli() - now.toEpochMilli()
    if (ahead < -WAKE_MAX_BEHIND_MS || ahead > maxAheadMs) return null
    return ahead.coerceAtLeast(0) + WAKE_SLACK_MS
}

/** The server's `next_due_at`: an ISO-8601 instant with `Z` or an offset; a stamp without one is
 *  read as UTC. Null when missing or unreadable. */
fun parseDueAt(raw: String?): Instant? {
    if (raw.isNullOrBlank()) return null
    return runCatching { OffsetDateTime.parse(raw).toInstant() }
        .recoverCatching { LocalDateTime.parse(raw).toInstant(ZoneOffset.UTC) }
        .getOrNull()
}

/** Arm (or re-arm) the one-shot poll for [familyId]'s next timed reminder or refill alert. Best-effort:
 *  when the server can't say, or nothing is due soon, the periodic poll carries on as before.
 *
 *  The wait is counted from the answer's own `Date`, the server's clock, so a phone clock that is
 *  wrong moves no wake; [clock] stands in only when a proxy dropped the header.
 *
 *  Headless, so the RAW client and a bounded read, like the rest of [ReminderWorker]: `repo.api`
 *  short-circuits once the process is latched offline — and a headless process has no recovery
 *  loop to clear that latch, so no wake would ever be armed again — and the main client has no
 *  call timeout, so a trickling proxy would hold the worker. */
// TWIN: iOS ReminderPublication lease checks (iOS has no WorkManager wake).
suspend fun armReminderWake(context: Context, repo: DossierMDRepository, familyId: String, lease: ReminderLease, clock: Clock = Clock.systemUTC()) {
    val nextDue = try {
        withTimeoutOrNull(OfflinePolicy.READ_DEADLINE_MS) { repo.rawApi.nextDue(familyId) }
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (_: Exception) {
        null
    }
    val publication = repo.tokens.reminderPublication
    if (!publication.isCurrent(lease)) return
    val now = nextDue?.headers()?.getDate("Date")?.toInstant() ?: clock.instant()
    val delay = nextWakeDelayMs(parseDueAt(nextDue?.body()?.next_due_at), now) ?: return
    publication.withLease(lease) { Reminders.pollAfter(context, delay) }
}
