package com.dossiermd.notify

import android.app.AlarmManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import com.dossiermd.DevLog
import com.dossiermd.DossierMDApp
import com.dossiermd.data.AppGson
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.SupplementIntakeCreate
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.ui.answeredToday
import com.dossiermd.ui.doseDueAt
import com.dossiermd.ui.feedInstant
import com.dossiermd.ui.isDoseDay
import com.dossiermd.ui.scheduleOf
import com.dossiermd.ui.todayIn
import java.time.Clock
import java.time.Instant
import java.time.LocalDate
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

/**
 * System alarms for timed doses. The background poll is deferrable work, so an idle phone can hold
 * an 08:00 reminder for hours. After each poll the next 24 hours of dose times are saved on the
 * device and an alarm is armed for the earliest. When it fires, the next one is armed and the
 * reminder feed is read at once.
 *
 * The server feed stays the authority on what is due: it is what clears a dose already logged. Only
 * when it can't be read does the alarm post something itself, one notice that names nothing.
 *
 * iOS hands the notices themselves to the system instead (Notify/DoseNotices.swift); web has no
 * counterpart. Schedules without a time zone and measurement
 * reminders have no due instant, so they stay with the poll.
 */

/** One timed dose. Saved in the app's private preferences, so it carries an opaque item id and no
 *  name, dose or person. [day] is the dose's date in the schedule's own zone [tz], and [dosesLeft]
 *  how many more doses logged that day cover this one ([doseCover]); 0 marks a dose's second look,
 *  which reads the feed again but never posts the offline notice. [skips]: the doses skipped that day
 *  that one logged later may still replace. */
data class DoseSlot(val atMs: Long, val supplementId: String, val day: String, val tz: String, val dosesLeft: Int, val skips: Int = 0)

/** A dose logged this long before a reminder is due is that reminder's.
 *  TWIN: server `DOSE_TAKEN_EARLY` (app/services/supplement.py), iOS Notify/DoseNotices.swift. */
private const val DOSE_TAKEN_EARLY_MS = 60 * 60 * 1000L

/** The server lists a dose on a five-minute tick, once its schedule is saved and its day has begun. A
 *  dose minutes after either isn't in the feed at its own time, so each is looked for once more. */
private const val SECOND_LOOK_MS = 6 * 60 * 1000L

/** How long after its time a dose is still reminded once its day has ended: an alarm can run up to an
 *  hour late. TWIN: server `DOSE_LATE_GRACE` (app/services/schedule.py). */
private const val DOSE_LATE_MS = 2 * 60 * 60 * 1000L

/** The clock times of the reminders on [day]. TWIN: iOS Notify/DoseNotices.swift. */
internal fun reminderTimesOn(item: SupplementOut, day: String): List<String> =
    (item.reminder_times_by_day.orEmpty()[day] ?: item.reminder_times).distinct().sorted()

/** How many more doses logged on [day] would make the reminder at [time] unnecessary, with [logged]
 *  recorded already; 0 or less when it is covered. [answered]: the times of the reminders some of
 *  those were logged from, each covering its own. The rest use up the day's earliest, after any
 *  slots that have none.
 *  TWIN: server `covered_dose_reminders` (app/services/supplement.py), iOS Notify/DoseNotices.swift. */
internal fun doseCover(item: SupplementOut, day: String, time: String?, logged: Int, answered: List<String> = emptyList()): Int {
    val schedule = scheduleOf(item, day)
    val target = if (isDoseDay(schedule, day)) maxOf(1, schedule.slots.size) else 1
    val times = reminderTimesOn(item, day)
    if (logged >= target || time !in times) return target - logged
    if (time in answered) return 0
    // A reminder a dose answered still has its time here, even moved to another day since.
    val untimed = maxOf(0, target - (times + answered).toSet().size)
    return (times - answered.toSet()).indexOf(time) + 1 + untimed - (logged - answered.size)
}

/** Every timed dose in the 24 hours after [now], earliest first, by the server's own rules: an
 *  active item with reminders on and a zoned schedule, for a living person, inside its course, on a
 *  dose day, and not covered by a logged dose. The times are the item's live reminders, not its
 *  schedule's slots: one moved or deleted in the calendar changes only the reminder. */
fun upcomingDoseSlots(supplements: List<SupplementOut>, livingMemberIds: Set<String>, now: Instant): List<DoseSlot> =
    supplements.flatMap { item ->
        val zone = item.schedule?.takeIf { it.remind }?.tz?.takeIf { it.isNotBlank() }
        if (zone == null || !item.active || item.course_complete || item.member_id !in livingMemberIds) {
            return@flatMap emptyList()
        }
        val today = LocalDate.parse(todayIn(zone, now))
        listOf(today, today.plusDays(1)).flatMap day@{ date ->
            val day = date.toString()
            val schedule = scheduleOf(item, day)
            if (item.started_on?.let { day < it } == true || item.ended_on?.let { day > it } == true ||
                !isDoseDay(schedule, day)) return@day emptyList()
            reminderTimesOn(item, day).flatMap { time ->
                val left = if (date == today) doseCover(item, day, time, item.answeredToday, item.answered_times)
                    else doseCover(item, day, time, 0)
                if (left <= 0) return@flatMap emptyList()
                val skips = if (date == today) minOf(item.skipped_today, item.answeredToday - item.answered_times.count { it > time }) else 0
                val at = doseDueAt(day, time, zone).toEpochMilli()
                listOf(DoseSlot(at, item.id, day, zone, left, skips), DoseSlot(at + SECOND_LOOK_MS, item.id, day, zone, 0))
            }.filter { it.atMs > now.toEpochMilli() && it.atMs <= now.toEpochMilli() + WAKE_MAX_AHEAD_MS }
        }
    }.sortedBy { it.atMs }

/** Whether doses logged on this device and still waiting to be sent already cover [slot]'s reminder
 *  at [time]. Each counts for the day the server will file it on, as in `regimenQueuedCounts`. One
 *  that answers this reminder covers it; one that answers a later reminder doesn't count. A dose
 *  taken well before this one is due may be a skipped one after all, which the server then replaces:
 *  the two count once together.
 *  TWIN: iOS Notify/DoseNotices.swift `doseCovered`. */
fun coveredByQueue(
    slot: DoseSlot, queued: List<OfflineQueue.PendingWrite>,
    time: String? = runCatching {
        Instant.ofEpochMilli(slot.atMs).atZone(java.time.ZoneId.of(slot.tz)).toLocalTime().toString().take(5)
    }.getOrNull(),
): Boolean {
    val answers = queued.filter { it.willReplay && it.kind == "supplement_intake" &&
        it.pathSuffix == "supplements/${slot.supplementId}/log" }.mapNotNull {
        runCatching {
            val body = AppGson.fromJson(it.bodyJson, SupplementIntakeCreate::class.java)
            val at = body.taken_at?.let(::feedInstant) ?: Instant.ofEpochMilli(it.capturedAtEpochMs)
            if ((body.taken_on ?: todayIn(slot.tz, at)) != slot.day) return@mapNotNull null
            QueuedAnswer(body.reminder_time?.takeIf { body.reminder_on in listOf(null, slot.day) }, body.status == "skipped", at.toEpochMilli())
        }.getOrNull()
    }
    if (time != null && answers.any { it.time == time }) return true
    val (skips, taken) = answers.filter { it.time == null || time == null || it.time < time }.partition { it.skipped }
    val skipped = skips.count { it.time == null } +
        (skips.mapNotNull { it.time }.toSet() - taken.mapNotNull { it.time }.toSet()).size
    val dueMs = time?.let { doseDueAt(slot.day, it, slot.tz).toEpochMilli() }
    val early = taken.count { it.time == null && dueMs != null && it.atMs < dueMs - DOSE_TAKEN_EARLY_MS }
    return taken.size + skipped - minOf(early, slot.skips + skipped) >= slot.dosesLeft
}

/** A dose in the queue: the [time] of the reminder it names, and when it was logged. */
private class QueuedAnswer(val time: String?, val skipped: Boolean, val atMs: Long)

internal fun encodeDoseSlots(slots: List<DoseSlot>): String =
    slots.joinToString(";") { "${it.atMs},${it.day},${it.tz},${it.dosesLeft},${it.skips},${it.supplementId}" }

internal fun decodeDoseSlots(raw: String?): List<DoseSlot> = raw.orEmpty().split(";").mapNotNull { entry ->
    val parts = entry.split(",")
    if (parts.size != 6) return@mapNotNull null
    DoseSlot(parts[0].toLongOrNull() ?: return@mapNotNull null, parts[5], parts[1], parts[2],
        parts[3].toIntOrNull() ?: return@mapNotNull null, parts[4].toIntOrNull() ?: return@mapNotNull null)
}

object DoseAlarms {
    internal const val ACTION_DUE = "com.dossiermd.DOSE_DUE"

    /** The shortest window the system accepts without the exact-alarm permission. */
    private const val WINDOW_MS = 10 * 60 * 1000L

    /** Arm the alarm for the earliest of [slots], replacing whatever was armed; none clears it.
     *
     *  Two alarms for the same moment, because neither inexact kind is enough alone: `setWindow`
     *  lands within ten minutes but Doze holds it back, and `setAndAllowWhileIdle` fires in Doze but
     *  may be up to an hour late. Whichever fires first re-arms both. */
    fun arm(context: Context, slots: List<DoseSlot>) {
        val next = slots.minOfOrNull { it.atMs } ?: return cancel(context)
        val at = next + WAKE_SLACK_MS
        val manager = context.getSystemService(AlarmManager::class.java)
        manager.setWindow(AlarmManager.RTC_WAKEUP, at, WINDOW_MS, pending(context, 0))
        manager.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, at, pending(context, 1))
    }

    fun cancel(context: Context) {
        val manager = context.getSystemService(AlarmManager::class.java)
        manager.cancel(pending(context, 0))
        manager.cancel(pending(context, 1))
    }

    private fun pending(context: Context, requestCode: Int): PendingIntent = PendingIntent.getBroadcast(
        context, requestCode, Intent(context, DoseAlarmReceiver::class.java).setAction(ACTION_DUE),
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
    )
}

/** Read the family's schedules, save the coming dose times and arm the alarm. Best effort: when the
 *  read fails the saved set stands. Doses are counted from [feedReadAt], not from now, so one that fell
 *  due while the feed was being read keeps its alarm. RAW client and bounded reads, like [armReminderWake]. */
internal suspend fun refreshDoseAlarms(
    context: Context, repo: DossierMDRepository, lease: ReminderLease, feedReadAt: Instant,
) {
    val familyId = lease.scope.familyId
    val slots = try {
        withTimeoutOrNull(OfflinePolicy.READ_DEADLINE_MS) {
            val timed = repo.rawApi.supplements(familyId).filter { it.schedule?.remind == true }
            val living = if (timed.isEmpty()) emptySet() else {
                repo.rawApi.members(familyId).filterNot { it.is_deceased }.map { it.id }.toSet()
            }
            upcomingDoseSlots(timed, living, feedReadAt.minusMillis(WAKE_SLACK_MS))
        }
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (_: Exception) {
        null
    } ?: return
    val publication = repo.tokens.reminderPublication
    publication.commit({ publication.isCurrent(lease) }) {
        repo.tokens.setDoseSlots(encodeDoseSlots(slots))
        DoseAlarms.arm(context, slots)
    }
}

/** The system keeps the phone awake for about ten seconds after an idle-mode alarm. */
private const val ALARM_BUDGET_MS = 8_000L

/** An alarm fired, or the phone restarted, the app was updated or the clock changed: arm the next
 *  dose, then deliver whatever fell due. With no session (signed out, or sealed behind an app lock
 *  since the process died) it posts nothing; the next poll with a session arms again. */
internal suspend fun runDoseAlarm(
    context: Context, repo: DossierMDRepository, clock: Clock = Clock.systemUTC(), budgetMs: Long = ALARM_BUDGET_MS,
) {
    val tokens = repo.tokens
    val publication = tokens.reminderPublication
    val entry = publication.enter() ?: return
    val job = currentCoroutineContext().job
    publication.currentRetirement?.finish()
    currentCoroutineContext().ensureActive()
    if (!publication.registerPoll(job, entry.identity, entry.generation)) return
    try {
        val owned = { publication.isCurrentBootstrap(entry.identity, entry.generation) }
        var due = emptyList<DoseSlot>()
        publication.commit(owned) {
            val (past, ahead) = decodeDoseSlots(tokens.doseSlots()).partition { it.atMs <= clock.millis() }
            if (past.isNotEmpty()) tokens.setDoseSlots(encodeDoseSlots(ahead))
            DoseAlarms.arm(context, ahead)
            due = past
            // A restart, an update or a clock change: the saved times may be too few or wrong.
            if (past.isEmpty()) Reminders.pollNow(context)
        }
        if (due.isEmpty()) return
        val feed = withTimeoutOrNull(budgetMs) {
            publishFeed(context, repo, entry, clock) {
                // Never `loadSession`: it would cancel the read of an app that is just opening, and the
                // alarm needs only the keys and whose feed to ask for. The family is the one
                // `loadSession` starts in.
                repo.restoreBackgroundKeys()
                entry.lease?.scope ?: repo.rawApi.me().let { me ->
                    ReminderScope(me.id, (me.units.firstOrNull { it.is_personal } ?: me.units.first()).id)
                }
            }
        }
        if (feed is FeedRun.Published || feed is FeedRun.Superseded) return
        // The server answered: this login is no longer in the family.
        val refused = OfflinePolicy.isApiRejection((feed as? FeedRun.Failed)?.cause, setOf(403))
        // Unreachable: say only that something is due, unless its day is over and the dose is hours
        // late (the phone was off; the server no longer reminds for it either) or the doses are logged
        // here already. A queue that can't be opened proves nothing, so the notice still goes out.
        val queued = runCatching { repo.offlineQueue()?.snapshot() }.getOrNull().orEmpty()
        val missed = due.filter {
            (it.day >= todayIn(it.tz, clock.instant()) || clock.millis() - it.atMs < DOSE_LATE_MS) &&
                !coveredByQueue(it, queued)
        }
        val disclosure = currentDisclosure(tokens)
        publication.commit(owned) {
            if (missed.isNotEmpty() && !refused &&
                // Read since the dose fell due? A stamp ahead of now is from before the clock went back.
                publication.feedReadAtMs !in missed.last().atMs..clock.millis()) {
                postDoseFallback(context, disclosure)
            }
            Reminders.pollNow(context)
        }
    } finally {
        publication.unregisterPoll(job)
    }
}

/** [runDoseAlarm] for the receiver, which has no WorkManager to catch a failure: an unreadable or full
 *  disk leaves the reminder to the poll instead of ending the process. */
internal suspend fun deliverDoseAlarm(context: Context, repo: DossierMDRepository, clock: Clock = Clock.systemUTC()) {
    try {
        runDoseAlarm(context, repo, clock)
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (failed: Exception) {
        DevLog.w("DoseAlarms", failed) { "dose alarm failed" }
        pollForSession(context, repo)
    }
}

/** Not exported: only the system's own broadcasts and our own alarm reach it. */
class DoseAlarmReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val app = context.applicationContext as? DossierMDApp ?: return
        val pending = goAsync()
        CoroutineScope(Dispatchers.IO).launch {
            try {
                deliverDoseAlarm(app, app.repository)
            } finally {
                pending.finish()
            }
        }
    }
}
