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
 * The one-shot reminder wake. A reminder with a clock time only appears in the feed once its `due_at` has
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
 *  whose `due_at` is still ahead) even if the phone's clock runs a little ahead of the server's. */
const val WAKE_SLACK_MS = 30_000L

/** How long to wait before the next wake: null when there is nothing to arm (nothing due, a due
 *  time already past, or further ahead than [maxAheadMs]); never negative. */
fun nextWakeDelayMs(nextDueAt: Instant?, now: Instant, maxAheadMs: Long = WAKE_MAX_AHEAD_MS): Long? {
    if (nextDueAt == null) return null
    val ahead = nextDueAt.toEpochMilli() - now.toEpochMilli()
    if (ahead <= 0 || ahead > maxAheadMs) return null
    return ahead + WAKE_SLACK_MS
}

/** The server's `next_due_at`: an ISO-8601 instant with `Z` or an offset; a stamp without one is
 *  read as UTC. Null when missing or unreadable. */
fun parseDueAt(raw: String?): Instant? {
    if (raw.isNullOrBlank()) return null
    return runCatching { OffsetDateTime.parse(raw).toInstant() }
        .recoverCatching { LocalDateTime.parse(raw).toInstant(ZoneOffset.UTC) }
        .getOrNull()
}

/** Arm (or re-arm) the one-shot poll for [familyId]'s next timed reminder. Best-effort: when the
 *  server can't say, or nothing is due soon, the periodic poll carries on as before.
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
    val delay = nextWakeDelayMs(parseDueAt(nextDue?.next_due_at), clock.instant()) ?: return
    publication.withLease(lease) { Reminders.pollAfter(context, delay) }
}
