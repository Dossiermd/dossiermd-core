package com.dossiermd.notify

import android.app.AlarmManager
import android.app.Application
import android.app.NotificationManager
import android.content.Context
import android.content.Intent
import androidx.core.app.NotificationCompat
import com.dossiermd.data.DoseScheduleDto
import com.dossiermd.data.DoseSlotDto
import com.dossiermd.data.SupplementIntakeOut
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.TokenPair
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.ui.FAMILY_ID
import com.dossiermd.ui.displayZone
import com.dossiermd.ui.isoAtLocal
import com.dossiermd.ui.lateDoseDay
import com.dossiermd.ui.takenAt
import java.time.Clock
import java.time.Instant
import java.time.ZoneOffset
import kotlinx.coroutines.async
import kotlinx.coroutines.test.runTest
import com.dossiermd.awaitWithTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

/** The dose times an alarm is armed for: pure, by the server's own surfacing rules. */
class DoseSlotsTest {
    private val now = Instant.parse("2026-10-19T11:00:00Z")
    private val living = setOf("mem-1")
    private fun times(item: SupplementOut, at: Instant = now) =
        upcomingDoseSlots(listOf(item), living, at).filter { it.dosesLeft > 0 }.map { Instant.ofEpochMilli(it.atMs).toString() }

    @Test fun `the next day of doses is listed earliest first`() {
        assertEquals(listOf("2026-10-19T20:00:00Z", "2026-10-20T08:00:00Z"), times(dose("08:00", "20:00")))
    }

    @Test fun `a slot is the schedule's own wall clock across a clock change`() {
        // Berlin leaves summer time on 25 October 2026 at 03:00.
        val at = Instant.parse("2026-10-24T18:30:00Z")
        assertEquals(listOf("2026-10-25T07:00:00Z", "2026-10-25T17:00:00Z"),
            times(dose("08:00", "18:00", tz = "Europe/Berlin"), at))
    }

    @Test fun `a dose just after midnight tomorrow is known today`() {
        assertEquals(listOf("2026-10-20T00:05:00Z"), times(dose("00:05")))
    }

    @Test fun `each dose gets a second look, also when it has just passed`() {
        fun looks(at: String) = upcomingDoseSlots(listOf(dose("20:00")), living, Instant.parse(at))
            .map { Instant.ofEpochMilli(it.atMs).toString() to it.dosesLeft }.take(2)
        assertEquals(listOf("2026-10-19T20:00:00Z" to 1, "2026-10-19T20:06:00Z" to 0), looks("2026-10-19T19:59:00Z"))
        assertEquals("2026-10-19T20:06:00Z" to 0, looks("2026-10-19T20:02:00Z").first())
    }

    @Test fun `nothing is armed where the server would not remind`() {
        val item = dose("20:00")
        val schedule = item.schedule!!
        for ((why, off) in mapOf(
            "reminders off" to item.copy(schedule = schedule.copy(remind = false)),
            "no zone" to item.copy(schedule = schedule.copy(tz = null)),
            "as needed" to item.copy(schedule = schedule.copy(pattern = "as_needed")),
            "stopped" to item.copy(active = false),
            "course over" to item.copy(course_complete = true),
            "not started" to item.copy(started_on = "2026-10-21"),
            "ended yesterday" to item.copy(ended_on = "2026-10-18"),
            "deceased or removed person" to item.copy(member_id = "mem-2"),
            "untimed" to item.copy(schedule = schedule.copy(slots = listOf(DoseSlotDto(null))), reminder_times = emptyList()),
            "not a dose day" to item.copy(schedule = schedule.copy(pattern = "weekdays", weekdays = listOf(4))),
        )) assertEquals(why, emptyList<String>(), times(off))
    }

    @Test fun `a reminder moved or deleted in the calendar is followed`() {
        assertEquals(listOf("2026-10-19T21:00:00Z"), times(dose("20:00").copy(reminder_times = listOf("21:00"))))
        assertEquals(emptyList<String>(), times(dose("20:00").copy(reminder_times = emptyList())))
    }

    @Test fun `a day whose target is met drops out and tomorrow stays`() {
        assertEquals(listOf("2026-10-20T08:00:00Z"), times(dose("08:00", "20:00").copy(doses_today = 2)))
        // One of two taken: the server still reminds of the evening, so the alarm does too.
        assertEquals(1, upcomingDoseSlots(listOf(dose("08:00", "20:00").copy(doses_today = 1)), living, now).first().dosesLeft)
    }

    @Test fun `each logged dose covers the day's earliest reminder`() {
        val early = Instant.parse("2026-10-19T06:00:00Z")
        fun today(item: SupplementOut) = times(item, early).filter { it.startsWith("2026-10-19") }
        assertEquals(listOf("2026-10-19T20:00:00Z"), today(dose("08:00", "20:00").copy(doses_today = 1)))
        assertEquals("the evening one was answered early", listOf("2026-10-19T08:00:00Z"),
            today(dose("08:00", "20:00").copy(doses_today = 1, answered_times = listOf("20:00"))))
        val thrice = dose("08:00", "14:00", "20:00")
        assertEquals(listOf(1, 0, 2), thrice.reminder_times.map { doseCover(thrice, "2026-10-19", it, 1, listOf("14:00")) })
        assertEquals(listOf(0, 0, 1), thrice.reminder_times.map { doseCover(thrice, "2026-10-19", it, 2, listOf("14:00")) })
        fun covers(item: SupplementOut, logged: Int) = item.reminder_times.map { doseCover(item, "2026-10-19", it, logged) }
        val twice = dose("08:00", "20:00")
        assertEquals(listOf(1, 2), covers(twice, 0))
        assertEquals(listOf(0, 1), covers(twice, 1))
        assertEquals(listOf(0, 0), covers(twice, 2))
        val untimed = twice.copy(schedule = twice.schedule!!.copy(slots = listOf(DoseSlotDto(null), DoseSlotDto("20:00"))),
            reminder_times = listOf("20:00"))
        assertEquals("the slot without a time comes first", listOf(1), covers(untimed, 1))
        val elsewhere = dose("08:00").let { it.copy(schedule = it.schedule!!.copy(pattern = "weekdays", weekdays = listOf(4))) }
        assertEquals("a reminder moved to a day without doses asks for one", listOf(1), covers(elsewhere, 0))
    }

    @Test fun `a cycle day has its own reminder times`() {
        // Tomorrow's evening reminder was moved to 06:00: today keeps its two.
        val item = dose("08:00", "20:00").copy(reminder_times = listOf("06:00", "08:00", "20:00"),
            reminder_times_by_day = mapOf("2026-10-19" to listOf("08:00", "20:00"), "2026-10-20" to listOf("06:00", "08:00")))
        val early = Instant.parse("2026-10-19T05:00:00Z")
        assertEquals(listOf("2026-10-19T08:00:00Z", "2026-10-19T20:00:00Z"),
            times(item, early).filter { it.startsWith("2026-10-19") })
        assertEquals(listOf("2026-10-20T06:00:00Z", "2026-10-20T08:00:00Z"),
            times(item, Instant.parse("2026-10-19T21:00:00Z")))
        assertEquals("the first dose covers the morning", listOf(0, 1),
            listOf("08:00", "20:00").map { doseCover(item, "2026-10-19", it, 1) })
        assertEquals("a day not named has the usual times", listOf(0, 1),
            listOf("06:00", "08:00").map { doseCover(item, "2026-10-25", it, 1) })
        // The morning's was moved to another day after its dose was logged: one more dose is enough.
        val answered = item.copy(reminder_times_by_day = mapOf("2026-10-19" to listOf("20:00")))
        assertEquals(1, doseCover(answered, "2026-10-19", "20:00", 1, listOf("08:00")))
    }

    @Test fun `queued doses cover a day only once enough are logged, that day, for that item`() {
        val slot = DoseSlot(now.toEpochMilli(), "sup-1", "2026-10-19", "UTC", dosesLeft = 2)
        val one = queuedDose("sup-1", now.toEpochMilli())
        assertFalse(coveredByQueue(slot, listOf(one)))
        assertTrue(coveredByQueue(slot, listOf(one, one)))
        assertFalse(coveredByQueue(slot, listOf(one, one.copy(pathSuffix = "supplements/sup-2/log"))))
        assertFalse("captured yesterday", coveredByQueue(slot, listOf(one, one.copy(capturedAtEpochMs = now.toEpochMilli() - 86_400_000))))
        assertFalse("logged today for yesterday", coveredByQueue(slot, listOf(one, one.copy(bodyJson = "{\"taken_on\":\"2026-10-18\"}"))))
        assertFalse("taken yesterday, no day given",
            coveredByQueue(slot, listOf(one, one.copy(bodyJson = "{\"taken_at\":\"2026-10-18T23:59:00Z\"}"))))
        assertTrue("the schedule's own day", coveredByQueue(slot.copy(day = "2026-10-20", tz = "Pacific/Auckland"), listOf(one, one)))
        assertFalse("refused", coveredByQueue(slot, listOf(one, one.copy(failureStatus = 404))))
        // A dose logged from a reminder covers that one, and no earlier one.
        val noon = one.copy(bodyJson = "{\"reminder_time\":\"12:00\"}")
        assertTrue(coveredByQueue(slot, listOf(noon), "12:00"))
        assertFalse(coveredByQueue(slot.copy(dosesLeft = 1), listOf(noon), "08:00"))
        assertTrue(coveredByQueue(slot, listOf(noon, one), "20:00"))
        val yesterdays = one.copy(bodyJson = "{\"reminder_time\":\"12:00\",\"reminder_on\":\"2026-10-18\"}")
        assertFalse("filed today, for yesterday's reminder", coveredByQueue(slot, listOf(yesterdays), "12:00"))
    }

    @Test fun `a skipped dose taken after all leaves the next reminder standing`() {
        val twice = dose("08:00", "20:00")
        fun evening(item: SupplementOut) = upcomingDoseSlots(listOf(item), living, now).first { it.dosesLeft > 0 }
        val taken = queuedDose("sup-1", now.toEpochMilli())
        val morning = taken.copy(bodyJson = "{\"reminder_time\":\"08:00\"}")
        val skip = taken.copy(bodyJson = "{\"reminder_time\":\"08:00\",\"status\":\"skipped\"}")
        // The skip is on the server, the dose still on the phone.
        val skipped = evening(twice.copy(skipped_today = 1, answered_times = listOf("08:00")))
        assertEquals("2026-10-19T20:00:00Z", Instant.ofEpochMilli(skipped.atMs).toString())
        assertFalse(coveredByQueue(skipped, listOf(taken)))
        // Both still on the phone, in either order.
        val open = evening(twice)
        for (queue in listOf(listOf(skip, taken), listOf(taken, skip), listOf(skip, morning), listOf(skip, skip))) {
            assertFalse(coveredByQueue(open, queue))
        }
        assertTrue("two doses taken", coveredByQueue(open, listOf(morning, taken)))
        // Taken shortly before the evening dose is due, or after: it is that one.
        for (at in listOf("19:50", "20:10")) {
            val late = taken.copy(capturedAtEpochMs = Instant.parse("2026-10-19T${at}:00Z").toEpochMilli())
            assertTrue(at, coveredByQueue(skipped, listOf(late)))
            assertTrue(at, coveredByQueue(open, listOf(skip, late)))
        }
        val unnamed = taken.copy(bodyJson = "{\"status\":\"skipped\"}")
        assertTrue("both skipped", coveredByQueue(open, listOf(unnamed, unnamed)))
        // Only the evening dose was skipped, ahead of time: a dose taken before it is another one.
        val noon = upcomingDoseSlots(listOf(dose("14:00", "20:00").copy(skipped_today = 1, answered_times = listOf("20:00"))), living, now)
            .first { it.dosesLeft > 0 }
        assertTrue(coveredByQueue(noon, listOf(taken)))
    }

    @Test fun `the reminder dialog files a late dose on its own day`() {
        val late = Instant.parse("2026-12-22T23:05:00Z") // 00:05 on the 23rd in Zurich
        val item = dose("23:59", tz = "Europe/Zurich")
        assertEquals("2026-12-22", lateDoseDay(item, "2026-12-22", late))
        assertEquals("its day still lasts", null, lateDoseDay(item, "2026-12-22", Instant.parse("2026-12-22T22:59:30Z")))
        assertEquals(null, lateDoseDay(item, "2026-12-23", late))
        assertEquals("no zone, no day to compare", null,
            lateDoseDay(item.copy(schedule = item.schedule!!.copy(tz = null)), "2026-12-22", late))
        assertEquals(null, lateDoseDay(null, "2026-12-22", late))
    }

    @Test fun `a typed time over an hour ahead is yesterday's for a late dose`() {
        val at = Instant.parse("2026-12-22T12:00:00Z")
        fun day(back: Long) = at.atZone(displayZone()).toLocalDate().minusDays(back).toString()
        fun clock(seconds: Long) = at.plusSeconds(seconds).atZone(displayZone()).toLocalTime().toString()
        assertEquals(isoAtLocal(day(0), clock(-60)), takenAt(clock(-60), day(1), at))
        assertEquals(isoAtLocal(day(0), clock(300)), takenAt(clock(300), day(1), at))
        assertEquals(isoAtLocal(day(1), clock(7_200)), takenAt(clock(7_200), day(1), at))
        assertEquals(isoAtLocal(day(0), clock(7_200)), takenAt(clock(7_200), null, at))
    }

    @Test fun `saved slots read back, and damage reads as none`() {
        val slots = upcomingDoseSlots(listOf(dose("08:00", "20:00")), living, now)
        assertEquals(slots, decodeDoseSlots(encodeDoseSlots(slots)))
        for (raw in listOf(null, "", "x", "1,2;3", "a,b,c,d,e,f")) assertEquals(emptyList<DoseSlot>(), decodeDoseSlots(raw))
    }
}

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = Application::class)
class DoseAlarmsTest {
    private val evening = Instant.parse("2026-10-19T20:00:00Z")

    @Test fun aPollArmsOneMomentWithBothAlarmsAndRearmingReplacesIt() = runTest {
        ReminderPollFixture().use { f ->
            f.regimen = listOf(dose("08:00", "20:00"))
            f.runLive()
            assertEquals(listOf(evening, evening), f.armed())
            assertEquals("setAndAllowWhileIdle is what fires in Doze", 1, f.alarms().count { it.isAllowWhileIdle })
            f.regimen = listOf(dose("21:00"))
            f.runLive()
            assertEquals(List(2) { evening.plusSeconds(3600) }, f.armed())
            // Reminders switched off for the item: no alarm stays behind.
            f.regimen = listOf(dose("21:00").let { it.copy(schedule = it.schedule!!.copy(remind = false)) })
            f.runLive()
            assertEquals(emptyList<Instant>(), f.armed())
        }
    }

    @Test fun aFailedRegimenReadKeepsTheArmedSet() = runTest {
        ReminderPollFixture().use { f ->
            f.regimen = listOf(dose("20:00"))
            f.runLive()
            f.regimen = null
            f.runLive()
            assertEquals(listOf(evening, evening), f.armed())
        }
    }

    @Test fun everyExitLeavesNoAlarmAndNoSavedTimes() = runTest {
        for (exit in Exit.entries) ReminderPollFixture().use { f ->
            f.regimen = listOf(dose("20:00"))
            f.runLive()
            assertEquals("$exit", 2, f.armed().size)
            f.begin(exit); f.finishTeardown()
            assertEquals("$exit", emptyList<Instant>(), f.armed())
            assertEquals("$exit", null, f.tokens.doseSlots())
        }
    }

    @Test fun aRegimenReadThatOutlivesItsOwnerArmsNothing() = runTest {
        for (exit in Exit.entries) ReminderPollFixture().use { f ->
            f.regimen = listOf(dose("20:00"))
            val work = f.start(ParkPoint.WIDGETS, ignoreCancellation = true)
            f.awaitEntered(work)
            f.begin(exit); f.finishTeardown()
            f.release.complete(Unit)
            runCatching { work.awaitWithTimeout() }
            assertEquals("$exit", emptyList<Instant>(), f.armed())
            assertEquals("$exit", null, f.tokens.doseSlots())
        }
    }

    @Test fun aNewSignInNeverInheritsSavedTimes() = runTest {
        ReminderPollFixture().use { f ->
            f.tokens.setDoseSlots("1,2026-10-19,UTC,1,0,sup-1")
            f.tokens.save(TokenPair("other", "header.payload.other"))
            assertEquals(null, f.tokens.doseSlots())
        }
    }

    @Test fun theAlarmPostsTheRealReminderAndArmsTheNextDose() = runTest {
        ReminderPollFixture().use { f ->
            f.regimen = listOf(dose("08:00", "20:00"))
            f.runLive()
            f.context.getSystemService(NotificationManager::class.java).cancelAll()
            f.tokens.clearShownNotificationIds()
            f.fireAt(evening)
            assertEquals(setOf("n-$FAMILY_ID".hashCode()), f.shadeIds())
            f.fireAt(evening.plusSeconds(360)) // its second look
            assertEquals(List(2) { Instant.parse("2026-10-20T08:00:00Z") }, f.armed())
        }
    }

    @Test fun aHeadlessAlarmBindsItsOwnOwner() = runTest {
        ReminderPollFixture(adopted = false).use { f ->
            f.regimen = listOf(dose("08:00", "20:00"))
            f.tokens.setDoseSlots(encodeDoseSlots(upcomingDoseSlots(f.regimen!!, setOf("mem-1"), f.clock.instant())))
            f.fireAt(evening)
            assertEquals(setOf("n-$FAMILY_ID".hashCode()), f.shadeIds())
        }
    }

    @Test fun aDoseAlreadyLoggedPostsNothingOnline() = runTest {
        ReminderPollFixture().use { f ->
            f.regimen = listOf(dose("20:00")); f.feedEmpty = true
            f.runLive()
            f.fireAt(evening)
            assertEquals(emptySet<Int>(), f.shadeIds())
        }
    }

    @Test fun aDoseTheServerListsAFewMinutesLateIsFoundByTheSecondLook() = runTest {
        ReminderPollFixture().use { f ->
            f.regimen = listOf(dose("20:00")); f.feedEmpty = true
            f.runLive()
            f.fireAt(evening)
            assertEquals(emptySet<Int>(), f.shadeIds())
            val again = evening.plusSeconds(360)
            assertEquals(listOf(again, again), f.armed())
            f.feedEmpty = false
            f.fireAt(again)
            assertEquals(setOf("n-$FAMILY_ID".hashCode()), f.shadeIds())
        }
    }

    @Test fun offlineTheSecondLookAddsNoNoticeOfItsOwn() = runTest {
        ReminderPollFixture().use { f ->
            f.regimen = listOf(dose("20:00")); f.feedEmpty = true
            f.runLive()
            f.offline = true
            f.fireAt(evening)
            f.context.getSystemService(NotificationManager::class.java).cancelAll() // dismissed
            f.fireAt(evening.plusSeconds(360))
            assertEquals(emptySet<Int>(), f.shadeIds())
        }
    }

    @Test fun offlineTheAlarmPostsOneNoticeThatNamesNothingAndTheNextFeedReplacesIt() = runTest {
        ReminderPollFixture().use { f ->
            f.regimen = listOf(dose("08:00", "20:00")); f.feedEmpty = true
            f.runLive()
            f.offline = true
            f.fireAt(evening)
            val notice = f.context.getSystemService(NotificationManager::class.java).activeNotifications.single()
            assertEquals(DOSE_FALLBACK_NOTIF_ID, notice.id)
            assertEquals(CHANNEL_MEDICATION, notice.notification.channelId)
            assertEquals(NotificationCompat.CATEGORY_REMINDER, notice.notification.category)
            assertEquals("DossierMD", notice.notification.extras.getString(NotificationCompat.EXTRA_TITLE))
            assertEquals("1 reminder due", notice.notification.extras.getString(NotificationCompat.EXTRA_TEXT))
            assertEquals(null, notice.notification.actions)
            assertEquals("the next dose is armed first", 2, f.armed().size)
            assertEquals("and a poll waits for the network", 1, f.active("mm-reminders-now").size)
            f.offline = false; f.feedEmpty = false
            f.runLive()
            assertEquals(setOf("n-$FAMILY_ID".hashCode()), f.shadeIds())
        }
    }

    @Test fun aFamilyThisLoginLeftGetsNoNotice() = runTest {
        ReminderPollFixture().use { f ->
            f.regimen = listOf(dose("20:00")); f.feedEmpty = true
            f.runLive()
            f.removedFromFamily = true
            f.fireAt(evening)
            assertEquals(emptySet<Int>(), f.shadeIds())
        }
    }

    @Test fun theDoseTimeFollowsTheAccountNotThePhone() = runTest {
        ReminderPollFixture().use { f ->
            f.doseTime = "20:00"
            val shown = mutableListOf<String>()
            for (style in listOf("h12", "h24")) {
                val me = com.dossiermd.ui.testSession().me.copy(country = "GB", time_style = style)
                f.vault.write("user-1", FAMILY_ID, com.dossiermd.data.offline.VaultDatasets.ME, com.google.gson.Gson().toJson(me))
                f.tokens.clearShownNotificationIds()
                f.tokens.setDoseSlots("${evening.toEpochMilli()},2026-10-19,UTC,1,0,sup-1")
                f.fireAt(evening)
                shown += f.context.getSystemService(NotificationManager::class.java).activeNotifications.single()
                    .notification.extras.getCharSequence(NotificationCompat.EXTRA_TEXT).toString().substringAfterLast(" · ")
            }
            assertEquals(listOf("8:00 PM", "20:00"), shown)
        }
    }

    /** Without its family keys a new process is refused the feed, and the notice could name nothing. */
    @Test fun anAlarmBringsTheKeysBackBeforeItReadsTheFeed() = runTest {
        ReminderPollFixture(appContext = androidx.test.core.app.ApplicationProvider.getApplicationContext()).use { f ->
            f.tokens.setDoseSlots("${evening.toEpochMilli()},2026-10-19,UTC,1,0,sup-1")
            val feedsWhenRestored = mutableListOf<Int>()
            f.repo.scheduleSessionReplay = { feedsWhenRestored += f.feeds.size }
            f.repo.noteReplayAwaitsVaultKeys()
            withKeysInMemory { f.fireAt(evening) }
            assertEquals(listOf(0), feedsWhenRestored)
            assertEquals(1, f.feeds.size)
        }
    }

    @Test fun aSlowServerCannotHoldTheAlarmPastItsBudget() = runTest {
        ReminderPollFixture().use { f ->
            f.regimen = listOf(dose("20:00")); f.feedEmpty = true
            f.runLive()
            f.stalled = true
            f.fireAt(evening, budgetMs = 300)
            assertEquals(setOf(DOSE_FALLBACK_NOTIF_ID), f.shadeIds())
        }
    }

    @Test fun offlineADoseLoggedOnThisPhoneGetsNoNotice() = runTest {
        ReminderPollFixture().use { f ->
            f.regimen = listOf(dose("20:00")); f.feedEmpty = true
            f.runLive()
            f.offline = true
            f.repo.offlineQueue()!!.enqueue(queuedDose("sup-1", evening.toEpochMilli() - 60_000))
            f.fireAt(evening)
            assertEquals(emptySet<Int>(), f.shadeIds())
        }
    }

    @Test fun aRunCutOffBeforeItPostedStillGetsANotice() = runTest {
        ReminderPollFixture().use { f ->
            f.regimen = listOf(dose("08:00", "20:00")); f.feedEmpty = true
            f.runLive()
            f.feedEmpty = false
            // One of two doses is queued, so the reminder needs the regimen read that never answers.
            f.repo.offlineQueue()!!.enqueue(queuedDose("sup-1", evening.toEpochMilli() - 60_000))
            f.regimenStalled = true
            f.fireAt(evening, budgetMs = 300)
            assertEquals(setOf(DOSE_FALLBACK_NOTIF_ID), f.shadeIds())
        }
    }

    @Test fun aReadFromBeforeTheClockWentBackDoesNotSilenceTheNotice() = runTest {
        ReminderPollFixture().use { f ->
            f.regimen = listOf(dose("20:00")); f.feedEmpty = true
            f.runLive()
            f.publication.feedReadAtMs = evening.plusSeconds(6 * 3600).toEpochMilli()
            f.offline = true
            f.fireAt(evening)
            assertEquals(setOf(DOSE_FALLBACK_NOTIF_ID), f.shadeIds())
        }
    }

    @Test fun aDoseFromADayThatIsOverGetsNoNotice() = runTest {
        ReminderPollFixture().use { f ->
            f.regimen = listOf(dose("20:00")); f.feedEmpty = true
            f.runLive()
            f.offline = true
            // Off from before 20:00 until the next morning.
            f.fireAt(Instant.parse("2026-10-20T07:00:00Z"))
            assertEquals(emptySet<Int>(), f.shadeIds())
            assertEquals("the poll still catches up", 1, f.active("mm-reminders-now").size)
        }
    }

    @Test fun aDoseJustBeforeMidnightIsRemindedWhenItsAlarmRunsAfterIt() = runTest {
        val due = Instant.parse("2026-10-19T23:59:00Z")
        for ((lateSeconds, shown) in listOf(330L to setOf(DOSE_FALLBACK_NOTIF_ID), 7_200L to emptySet()))
            ReminderPollFixture().use { f ->
                f.regimen = listOf(dose("23:59")); f.feedEmpty = true
                f.runLive()
                f.offline = true
                f.fireAt(due.plusSeconds(lateSeconds))
                assertEquals("$lateSeconds s late", shown, f.shadeIds())
            }
        ReminderPollFixture().use { f ->
            f.regimen = listOf(dose("23:59")); f.feedEmpty = true
            f.runLive()
            f.offline = true
            f.repo.offlineQueue()!!.enqueue(queuedDose("sup-1", due.toEpochMilli() - 60_000))
            f.fireAt(due.plusSeconds(330))
            assertEquals("logged here before midnight", emptySet<Int>(), f.shadeIds())
        }
    }

    @Test fun yesterdaysLateDoseIsHeldBackOnlyOnceTheQueueCoversThatDay() = runTest {
        val due = Instant.parse("2026-10-19T23:59:00Z")
        val shown = setOf("n-$FAMILY_ID".hashCode())
        suspend fun poll(why: String, loggedAt: Long, sent: Int, expected: Set<Int>, vararg times: String) =
            ReminderPollFixture().use { f ->
                f.clock = Clock.fixed(due.plusSeconds(360), ZoneOffset.UTC)
                f.regimen = listOf(dose(*times)); f.dueOn = "2026-10-19"
                f.intakes = List(sent) { SupplementIntakeOut("i$it", "sup-1", "mem-1", "2026-10-19") }
                f.repo.offlineQueue()!!.enqueue(queuedDose("sup-1", due.toEpochMilli() + loggedAt * 1_000))
                f.runLive()
                assertEquals(why, expected, f.shadeIds())
            }
        poll("logged before midnight", -60, 0, emptySet(), "23:59")
        poll("logged for the new day", 120, 0, shown, "23:59")
        poll("only the morning dose is waiting", -57_000, 0, shown, "08:00", "23:59")
        poll("the morning dose was sent, the late one is waiting", -60, 1, emptySet(), "08:00", "23:59")
    }

    @Test fun backOnlineADoseStillInTheQueueIsNotRemindedAgain() = runTest {
        ReminderPollFixture().use { f ->
            f.clock = Clock.fixed(evening, ZoneOffset.UTC)
            f.regimen = listOf(dose("08:00", "20:00").copy(doses_today = 1))
            f.repo.offlineQueue()!!.enqueue(queuedDose("sup-1", evening.toEpochMilli() - 60_000))
            f.runLive()
            assertEquals(emptySet<Int>(), f.shadeIds())
            assertEquals("held back, not marked shown", emptySet<String>(), f.tokens.shownNotificationIds())
            // The queued dose covers only one of the two still needed.
            f.regimen = listOf(dose("08:00", "20:00"))
            f.runLive()
            assertEquals(setOf("n-$FAMILY_ID".hashCode()), f.shadeIds())
        }
    }

    @Test fun oneOfTwoDosesInTheQueueHoldsBackOnlyTheEarlierReminder() = runTest {
        ReminderPollFixture().use { f ->
            f.clock = Clock.fixed(evening, ZoneOffset.UTC)
            f.regimen = listOf(dose("08:00", "20:00")); f.doseTime = "08:00"
            f.repo.offlineQueue()!!.enqueue(queuedDose("sup-1", evening.toEpochMilli() - 60_000))
            f.runLive()
            assertEquals(emptySet<Int>(), f.shadeIds())
        }
    }

    @Test fun offlineADoseLoggedBeforeTheMorningOneGetsNoMorningNotice() = runTest {
        val morning = Instant.parse("2026-10-19T08:00:00Z")
        for ((at, shown) in listOf(morning to emptySet(), evening to setOf(DOSE_FALLBACK_NOTIF_ID)))
            ReminderPollFixture().use { f ->
                f.clock = Clock.fixed(morning.minusSeconds(3600), ZoneOffset.UTC)
                f.regimen = listOf(dose("08:00", "20:00")); f.feedEmpty = true
                f.runLive()
                f.offline = true
                f.repo.offlineQueue()!!.enqueue(queuedDose("sup-1", morning.toEpochMilli() - 60_000))
                f.fireAt(at)
                assertEquals("$at", shown, f.shadeIds())
            }
    }

    @Test fun anAlarmLeavesTheOpeningAppsSessionReadAlone() = runTest {
        for (adopted in listOf(true, false)) ReminderPollFixture(adopted).use { f ->
            f.tokens.setDoseSlots("${evening.toEpochMilli()},2026-10-19,UTC,1,0,sup-1")
            f.park(ParkPoint.SESSION)
            val opening = f.scope.async { runCatching { f.repo.loadSession() } }
            f.awaitParked()
            f.fireAt(evening)
            assertEquals("named by the feed while the app still loads", setOf("n-$FAMILY_ID".hashCode()), f.shadeIds())
            f.release.complete(Unit)
            while (!opening.isCompleted) { org.robolectric.shadows.ShadowLooper.idleMainLooper(); Thread.sleep(10) }
            assertTrue("the alarm must not cancel the app's read", opening.awaitWithTimeout().isSuccess)
        }
    }

    @Test fun aNoticeFromBeforeTheProcessDiedStillTakesItsAction() = runTest {
        for (headless in listOf(true, false)) ReminderPollFixture(adopted = false).use { f ->
            val process = com.dossiermd.data.TokenStore(f.context, apiBase = { f.api.baseUrl }).also { it.loadCredentials() }
            val publication = process.reminderPublication
            val entry = publication.enter()!!
            val scope = ReminderScope("user-1", FAMILY_ID)
            if (headless) publication.bindBootstrap(scope, entry.identity, entry.generation) else publication.bind(scope, entry.identity)
            val lease = publication.capture()!!
            assertEquals(ReminderActionOwner.Bound(lease), publication.captureActionOwner(FAMILY_ID, "earlier process"))
            assertEquals(ReminderActionOwner.Rejected, publication.captureActionOwner("family-2", "earlier process"))
            publication.retire()
            assertEquals(ReminderActionOwner.Rejected, publication.captureActionOwner(FAMILY_ID, "earlier process"))
        }
    }

    @Test fun aSentDoseEndsInAPoll() = runTest {
        ReminderPollFixture().use { f ->
            f.repo.offlineQueue()!!.enqueue(queuedDose("sup-1", evening.toEpochMilli()))
            f.api.onMethod("families/$FAMILY_ID/supplements/sup-1/log", "POST", """{"id":"i1"}""", statusCode = 201)
            com.dossiermd.data.offline.ReplayWorker(f.app, reminderWorkerParameters()).doWork()
            assertEquals(emptyList<Any>(), f.repo.offlineQueue()!!.snapshot())
            assertEquals(1, f.active("mm-reminders-now").size)
        }
    }

    @Test fun aFailedAlarmLeavesTheReminderToThePoll() = runTest {
        ReminderPollFixture().use { f ->
            f.tokens.setDoseSlots("1,2026-10-19,UTC,1,0,sup-1")
            val broken = object : Clock() {
                override fun getZone() = ZoneOffset.UTC
                override fun withZone(zone: java.time.ZoneId) = this
                override fun instant(): Instant = throw java.io.UncheckedIOException(java.io.IOException("disk full"))
            }
            deliverDoseAlarm(f.app, f.repo, broken)
            assertEquals(1, f.active("mm-reminders-now").size)
        }
    }

    @Test fun signingOutWhileTheAlarmReadsPostsNothing() = runTest {
        for (exit in Exit.entries) ReminderPollFixture().use { f ->
            f.regimen = listOf(dose("20:00")); f.feedEmpty = true
            f.runLive()
            f.park(ParkPoint.FEED)
            f.clock = Clock.fixed(evening.plusSeconds(30), ZoneOffset.UTC)
            val alarm = f.scope.async { runDoseAlarm(f.app, f.repo, f.clock, budgetMs = 300) }
            f.awaitParked()
            f.begin(exit); f.finishTeardown()
            f.release.complete(Unit)
            runCatching { alarm.awaitWithTimeout() }
            assertEquals("$exit", emptySet<Int>(), f.shadeIds())
            assertEquals("$exit", emptyList<Instant>(), f.armed())
            assertEquals("$exit", emptyList<Any>(), f.active("mm-reminders-now"))
        }
    }

    @Test fun afterARestartTheRemainingDosesAreArmedFromTheDevice() = runTest {
        ReminderPollFixture().use { f ->
            f.regimen = listOf(dose("08:00", "20:00"))
            f.runLive()
            val feeds = f.feeds.size
            DoseAlarms.cancel(f.context) // what a restart does
            runDoseAlarm(f.app, f.repo, f.clock)
            assertEquals(listOf(evening, evening), f.armed())
            assertEquals("nothing was due, so the read is left to a poll", feeds, f.feeds.size)
            assertEquals(1, f.active("mm-reminders-now").size)
        }
    }

    @Test fun theReceiverIsRegisteredForEveryEventThatDropsAlarms() {
        val context = androidx.test.core.app.ApplicationProvider.getApplicationContext<Context>()
        for (action in listOf(Intent.ACTION_BOOT_COMPLETED, Intent.ACTION_MY_PACKAGE_REPLACED,
            Intent.ACTION_TIME_CHANGED, Intent.ACTION_TIMEZONE_CHANGED)) {
            val found = context.packageManager.queryBroadcastReceivers(Intent(action).setPackage(context.packageName), 0)
                .map { it.activityInfo }.single { it.name == DoseAlarmReceiver::class.java.name }
            assertFalse(action, found.exported)
        }
    }
}

private fun dose(vararg times: String, tz: String = "UTC") = SupplementOut(
    id = "sup-1", member_id = "mem-1", name = "Fictional medicine",
    schedule = DoseScheduleDto(pattern = "daily", anchor_date = "2026-10-01", remind = true, tz = tz,
        slots = times.map { DoseSlotDto(it) }),
    reminder_times = times.toList(),
)

private fun queuedDose(item: String, at: Long) = OfflineQueue.PendingWrite(
    idempotencyKey = java.util.UUID.randomUUID().toString(), kind = "supplement_intake", familyId = FAMILY_ID,
    pathSuffix = "supplements/$item/log", bodyJson = "{}", capturedAtEpochMs = at)

private fun ReminderPollFixture.alarms() =
    shadowOf(context.getSystemService(AlarmManager::class.java)).scheduledAlarms

/** The dose times armed now, without the slack. */
private fun ReminderPollFixture.armed(): List<Instant> =
    alarms().map { Instant.ofEpochMilli(it.triggerAtMs - WAKE_SLACK_MS) }

/** The alarm for [dose] going off: the system removes it, then runs the receiver. */
private suspend fun ReminderPollFixture.fireAt(dose: Instant, budgetMs: Long = 8_000) {
    DoseAlarms.cancel(context)
    clock = Clock.fixed(dose.plusSeconds(30), ZoneOffset.UTC)
    runAlarm(budgetMs)
}

/** Stand in for the wrap a new process restores its keys from, which needs a real Keystore. */
internal suspend fun withKeysInMemory(block: suspend () -> Unit) {
    val keys = org.robolectric.util.ReflectionHelpers.getField<MutableMap<String, ByteArray>>(
        com.dossiermd.security.VaultCustody, "journalKeys")
    keys["user-1"] = ByteArray(32)
    try { block() } finally { keys.remove("user-1") }
}
