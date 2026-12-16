package com.dossiermd

import com.dossiermd.health.ScreenEvent
import com.dossiermd.health.dailyMinutesFromEvents
import com.dossiermd.health.foregroundIntervals
import com.dossiermd.health.queryStartMs
import com.dossiermd.health.windowStartMs
import java.time.Duration
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.ZoneId
import kotlin.random.Random
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Pure-logic tests for the on-device screen-time reader (`health/ScreenTimeManager.kt`).
 *
 * These exist because a real sync produced ~2000 minutes of screen time in ONE day — impossible,
 * a day holds 1440 — and it was stored, charted and would have surfaced in Home Assistant as an
 * ordinary reading. The cause was summing `queryAndAggregateUsageStats` values, a map keyed by
 * PACKAGE, so every moment two packages were both credited with foreground time was counted twice.
 * The fix is a union of foreground intervals; the tests below pin the union property itself plus
 * every edge case of the event walk. Android unit tests are plain JUnit (no Robolectric), which is
 * why the logic is framework-free top-level functions taking plain data and an injected clock.
 */
class ScreenTimeTest {

    // UsageEvents.Event codes, mirrored from ScreenTimeManager.kt. Spelled as literals there and
    // here for the same reason: SCREEN_NON_INTERACTIVE is an API-28 field and ACTIVITY_STOPPED /
    // DEVICE_SHUTDOWN / DEVICE_STARTUP are API-29 ones, while minSdk is 26.
    private companion object {
        const val RESUMED = 1
        const val PAUSED = 2
        const val STOPPED = 23
        const val SCREEN_NON_INTERACTIVE = 16
        const val DEVICE_SHUTDOWN = 26
        const val DEVICE_STARTUP = 27
        const val CONFIGURATION_CHANGE = 5
        const val USER_INTERACTION = 7
        const val FOREGROUND_SERVICE_START = 19
        const val FOREGROUND_SERVICE_STOP = 20
    }

    // A fixed zone (never the machine default) so the numbers are the same on every runner. Most
    // dates are in January, where London is GMT and the arithmetic reads straight off the clock;
    // the DST tests below deliberately pick the 25-hour and the 23-hour day.
    private val zone: ZoneId = ZoneId.of("Europe/London")

    private fun at(date: String, time: String): Long =
        LocalDateTime.parse("${date}T$time").atZone(zone).toInstant().toEpochMilli()

    /** [cls] defaults to "" — the framework leaves it null for system-scoped events. */
    private fun ev(ts: Long, pkg: String, type: Int, cls: String = "") =
        ScreenEvent(timestampMs = ts, packageName = pkg, className = cls, type = type)

    private fun day(date: String): LocalDate = LocalDate.parse(date)

    /** The day's REAL length — 25 h across a DST fall-back, 23 h across a spring-forward. */
    private fun dayLengthMinutes(d: LocalDate): Long =
        Duration.between(d.atStartOfDay(zone), d.plusDays(1).atStartOfDay(zone)).toMinutes()

    // --- 1. The regression: concurrent packages union, they never sum ------------------------

    @Test
    fun two_packages_foreground_all_day_count_1440_not_2880() {
        // The exact shape that produced the ~2000-minute reading: more than one package credited
        // with the same wall-clock time. Union counts it once.
        val now = at("2025-01-16", "00:00")
        val events = listOf("com.a", "com.b").flatMap { pkg ->
            listOf(ev(at("2025-01-15", "00:00"), pkg, RESUMED), ev(now, pkg, PAUSED))
        }
        val result = dailyMinutesFromEvents(events, days = 2, zone = zone, nowMillis = now)
        assertEquals(listOf(day("2025-01-15") to 1440), result)
        assertNotEquals(
            "must not be the sum of the per-package totals (the old sumOf behaviour)",
            2880,
            result.single().second,
        )
    }

    @Test
    fun five_concurrent_packages_still_count_1440_not_7200() {
        // Launcher + split-screen pair + PiP + a sticky foreground entry all overlapping — routine
        // on a real device, and where the old reader ran up its impossible totals.
        val now = at("2025-01-16", "00:00")
        val packages = listOf("com.launcher", "com.split.a", "com.split.b", "com.pip", "com.sticky")
        val events = packages.flatMap { pkg ->
            listOf(ev(at("2025-01-15", "00:00"), pkg, RESUMED), ev(now, pkg, PAUSED))
        }
        val result = dailyMinutesFromEvents(events, days = 2, zone = zone, nowMillis = now)
        assertEquals(listOf(day("2025-01-15") to 1440), result)
        assertNotEquals("union, not sum", 7200, result.single().second)
    }

    // --- 2. The structural property: a day can never exceed its own length -------------------

    @Test
    fun randomised_event_streams_never_exceed_the_real_day_length() {
        // A genuine property test, because the shape of a bad stream is exactly what nobody
        // predicts: mixed packages AND activity classes, openers outnumbering closers, orphan
        // closes, duplicates, close-all events, types the walk must ignore, timestamps reaching
        // back before the window (the lookback range the real query uses) and forward to `now`,
        // and the whole thing shuffled so no ordering can be relied on. Union makes exceeding the
        // window unrepresentable, which is what makes "2000 minutes" impossible rather than
        // merely unlikely — and nothing may throw on any of it.
        val days = 7
        val now = at("2025-01-16", "09:37")
        val windowStart = windowStartMs(days, zone, now)
        val queryStart = queryStartMs(days, zone, now)
        val windowMinutes = (now - windowStart) / 60_000L
        val packages = listOf("com.a", "com.b", "com.c", "")
        val classes = listOf("Main", "Detail", "Settings", "")
        val types = listOf(
            RESUMED, RESUMED, RESUMED, RESUMED, // opens outnumber closers: the pathological way
            PAUSED, PAUSED, STOPPED, STOPPED,
            SCREEN_NON_INTERACTIVE, DEVICE_SHUTDOWN, DEVICE_STARTUP,
            USER_INTERACTION, CONFIGURATION_CHANGE, FOREGROUND_SERVICE_START, FOREGROUND_SERVICE_STOP,
        )
        for (seed in listOf(1L, 17L, 99L, 4242L, 20260730L)) { // fixed seeds: same run everywhere
            val rnd = Random(seed)
            repeat(200) {
                val events = ArrayList<ScreenEvent>()
                repeat(rnd.nextInt(0, 40)) {
                    val ts = queryStart + rnd.nextLong(now - queryStart)
                    events.add(ev(ts, packages.random(rnd), types.random(rnd), classes.random(rnd)))
                }
                // The platform re-emits records; a duplicate RESUMED must not restart a span.
                if (events.isNotEmpty()) repeat(rnd.nextInt(0, 4)) { events.add(events.random(rnd)) }

                val result = dailyMinutesFromEvents(events.shuffled(rnd), days, zone, now)
                var total = 0L
                var previous: LocalDate? = null
                for ((d, minutes) in result) {
                    assertTrue("seed $seed: $d had $minutes min", minutes >= 0)
                    assertTrue(
                        "seed $seed: $d had $minutes min of a ${dayLengthMinutes(d)}-minute day",
                        minutes <= dayLengthMinutes(d),
                    )
                    previous?.let { assertTrue("seed $seed: days must run oldest-first", it < d) }
                    previous = d
                    total += minutes
                }
                assertTrue(
                    "seed $seed: $total min across a $windowMinutes-minute window",
                    total <= windowMinutes,
                )
            }
        }
    }

    @Test
    fun a_25_hour_dst_day_caps_at_1500_not_1440() {
        // 2025-10-26 Europe/London: clocks go back, the day is 25 hours. A hardcoded 1440 cap would
        // silently shave 60 real minutes off it, which is why the bound is derived from ZoneId.
        val now = at("2025-10-27", "00:00")
        val start = windowStartMs(2, zone, now)
        val events = (1..10).map { i -> ev(start, "com.pkg$i", RESUMED) }
        val result = dailyMinutesFromEvents(events, days = 2, zone = zone, nowMillis = now)
        assertEquals(listOf(day("2025-10-26") to 1500), result)
        assertTrue("the 25-hour day legitimately exceeds 1440", result.single().second > 1440)
    }

    @Test
    fun a_23_hour_dst_day_caps_at_1380_not_1440() {
        // The other DST direction: 2025-03-30 Europe/London springs forward, so the day is 23 hours
        // and a device in the foreground from midnight to midnight can only reach 1380 minutes.
        // Deriving the bound from ZoneId gets this for free; the test exists so a "simplification"
        // back to a 1440 constant fails loudly instead of inventing an hour.
        val now = at("2025-03-31", "00:00")
        val start = windowStartMs(2, zone, now)
        assertEquals(1380L, dayLengthMinutes(day("2025-03-30")))
        val events = listOf(ev(start, "com.a", RESUMED))
        val result = dailyMinutesFromEvents(events, days = 2, zone = zone, nowMillis = now)
        assertEquals(listOf(day("2025-03-30") to 1380), result)
    }

    // --- 3. Close-all events end every open session ------------------------------------------

    @Test
    fun screen_off_shutdown_and_startup_close_every_open_session() {
        // Without this an app that was foreground when the screen switched off (and never emitted
        // a PAUSE) stays open to the end of the window — nine hours logged for a 20-minute session,
        // silently re-creating the over-count across every overnight period. DEVICE_STARTUP covers
        // the unclean reboot that wrote no shutdown event.
        val now = at("2025-01-16", "08:00")
        for (closer in listOf(SCREEN_NON_INTERACTIVE, DEVICE_SHUTDOWN, DEVICE_STARTUP)) {
            val events = listOf(
                ev(at("2025-01-15", "23:00"), "com.a", RESUMED, "Main"),
                // System-scoped events carry no package or class — the adapter maps both nulls to "".
                ev(at("2025-01-15", "23:20"), "", closer),
            )
            val result = dailyMinutesFromEvents(events, days = 2, zone = zone, nowMillis = now)
            assertEquals("closer $closer", listOf(day("2025-01-15") to 20), result)
        }
    }

    // --- 4. An orphan close contributes nothing ----------------------------------------------

    @Test
    fun a_lone_close_is_dropped_not_backfilled_to_the_window_start() {
        // The rejected alternative was to treat an unmatched close as a session running from the
        // window start — which would fabricate nine hours out of one 09:00 PAUSE. Every rule biases
        // downward except the open-at-end one, which is pinned separately below.
        val now = at("2025-01-16", "09:00")
        val events = listOf(ev(at("2025-01-15", "09:00"), "com.a", PAUSED))
        assertEquals(
            emptyList<Pair<Long, Long>>(),
            foregroundIntervals(events, windowStartMs(2, zone, now), now),
        )
        assertEquals(emptyList<Pair<LocalDate, Int>>(), dailyMinutesFromEvents(events, 2, zone, now))
    }

    @Test
    fun pause_then_stopped_for_one_activity_emits_one_interval() {
        // Android routinely emits ACTIVITY_PAUSED and then ACTIVITY_STOPPED for the same activity.
        // The second is an orphan and must vanish, not open a second span. (The benign half of the
        // lifecycle; the half that actually broke is the next test.)
        val now = at("2025-01-15", "12:00")
        val events = listOf(
            ev(at("2025-01-15", "09:00"), "com.a", RESUMED, "Main"),
            ev(at("2025-01-15", "09:30"), "com.a", PAUSED, "Main"),
            ev(at("2025-01-15", "09:31"), "com.a", STOPPED, "Main"),
        )
        val intervals = foregroundIntervals(events, windowStartMs(1, zone, now), now)
        assertEquals(1, intervals.size)
        assertEquals(listOf(day("2025-01-15") to 30), dailyMinutesFromEvents(events, 1, zone, now))
    }

    @Test
    fun navigating_between_activities_inside_one_app_keeps_the_whole_session() {
        // The real lifecycle for A→B *inside* one app is A.onPause → B.onResume → A.onStop, i.e.
        // PAUSED / RESUMED / STOPPED all carrying the SAME package. Keyed by package alone, Main's
        // STOPPED closed Detail's freshly-opened session and Detail's own PAUSED was then an
        // orphan: 60 real minutes came back as 30 (stop in the same millisecond) or 31 (a
        // millisecond later). Keyed by (package, class) the STOPPED is Main's own orphan and
        // Detail survives to its own PAUSE. Routine in Settings, Gmail, Play Store, the gallery.
        val now = at("2025-01-15", "12:00")
        for (stopOffset in listOf("09:30", "09:31")) {
            val events = listOf(
                ev(at("2025-01-15", "09:00"), "com.a", RESUMED, "Main"),
                ev(at("2025-01-15", "09:30"), "com.a", PAUSED, "Main"),
                ev(at("2025-01-15", "09:30"), "com.a", RESUMED, "Detail"),
                ev(at("2025-01-15", stopOffset), "com.a", STOPPED, "Main"),
                ev(at("2025-01-15", "10:00"), "com.a", PAUSED, "Detail"),
                ev(at("2025-01-15", "10:01"), "com.a", STOPPED, "Detail"),
            )
            val result = dailyMinutesFromEvents(events, 1, zone, now)
            assertEquals("stop at $stopOffset", listOf(day("2025-01-15") to 60), result)
        }
    }

    // --- 5-6. Open-at-end, and duplicate opens --------------------------------------------------

    @Test
    fun a_session_still_open_at_window_end_closes_at_now() {
        // Correct rather than a hack: when the user taps "Sync now", com.dossiermd genuinely is the
        // resumed app.
        val now = at("2025-01-15", "10:00")
        val events = listOf(ev(at("2025-01-15", "08:00"), "com.a", RESUMED))
        assertEquals(listOf(day("2025-01-15") to 120), dailyMinutesFromEvents(events, 1, zone, now))
    }

    @Test
    fun a_dropped_close_is_bounded_by_the_next_resume_not_by_now() {
        // com.a's close never arrives — dropped by an OEM batcher, or a device below API 28/29
        // where no backstop closer exists to end it. com.b resuming at 09:00 is proof com.a was no
        // longer in front, so com.a ends there: 60 + 30 = 90 minutes. Without that rule com.a ran
        // to `now` and this day read 900 — fifteen fabricated hours from one missing event, which
        // the old KDoc's "every rule biases toward UNDER-count" claim said could not happen.
        val now = at("2025-01-15", "23:00")
        val events = listOf(
            ev(at("2025-01-15", "08:00"), "com.a", RESUMED, "Main"),
            ev(at("2025-01-15", "09:00"), "com.b", RESUMED, "Main"),
            ev(at("2025-01-15", "09:30"), "com.b", PAUSED, "Main"),
        )
        val result = dailyMinutesFromEvents(events, 1, zone, now)
        assertEquals(listOf(day("2025-01-15") to 90), result)
        assertNotEquals("the pre-fix run-to-now value", 900, result.single().second)
    }

    @Test
    fun closing_on_resume_cannot_shrink_a_genuine_overlap() {
        // Why the rule above is affordable: for concurrent sessions that END TOGETHER it is lossless
        // under a union — the pair is split at the second resume and merges straight back, so
        // 09:00→10:00 is 60 minutes whether or not com.b shared the screen from 09:01. (Where it is
        // NOT lossless is pinned by the next test; that case is a deliberate trade, not an oversight.)
        val now = at("2025-01-15", "12:00")
        val overlapping = listOf(
            ev(at("2025-01-15", "09:00"), "com.a", RESUMED),
            ev(at("2025-01-15", "09:01"), "com.b", RESUMED),
            ev(at("2025-01-15", "10:00"), "com.a", PAUSED),
            ev(at("2025-01-15", "10:00"), "com.b", PAUSED),
        )
        val alone = listOf(
            ev(at("2025-01-15", "09:00"), "com.a", RESUMED),
            ev(at("2025-01-15", "10:00"), "com.a", PAUSED),
        )
        assertEquals(listOf(day("2025-01-15") to 60), dailyMinutesFromEvents(overlapping, 1, zone, now))
        assertEquals(
            dailyMinutesFromEvents(alone, 1, zone, now),
            dailyMinutesFromEvents(overlapping, 1, zone, now),
        )
    }

    @Test
    fun an_outer_session_is_truncated_by_a_resume_over_it() {
        // The known, accepted cost of the rule, pinned so it is a decision and not a surprise: on
        // Android 10+ multi-resume both split-screen panes are RESUMED at once, so an outer session
        // that outlives the app resumed over it and never re-resumes loses its tail — com.a is
        // credited 09:00→11:00, not 09:00→12:00. Bounded and rare; the alternative is unbounded
        // fabrication whenever a close is dropped, which is common. Real streams re-RESUME the app
        // when the covering one goes away (see the merge test below), which repairs it.
        val now = at("2025-01-15", "13:00")
        val events = listOf(
            ev(at("2025-01-15", "09:00"), "com.a", RESUMED),
            ev(at("2025-01-15", "10:00"), "com.b", RESUMED),
            ev(at("2025-01-15", "11:00"), "com.b", PAUSED),
            ev(at("2025-01-15", "12:00"), "com.a", PAUSED),
        )
        assertEquals(listOf(day("2025-01-15") to 120), dailyMinutesFromEvents(events, 1, zone, now))
    }

    @Test
    fun the_last_resumed_session_still_runs_to_now_which_is_the_one_upward_bias() {
        // Stated plainly so nobody assumes it was fixed. A stream with a single RESUMED and nothing
        // after it has nothing to bound the session against, so it runs to `now` — here 28 hours
        // from one event. It needs a phone that was never touched again for the rest of the window;
        // the realistic dropped-close case is bounded by the next resume (test above). Closing it
        // properly needs an inactivity timeout, which is a heuristic, not a fact in the stream.
        val now = at("2025-01-16", "12:00")
        val events = listOf(ev(at("2025-01-15", "08:00"), "com.a", RESUMED))
        assertEquals(
            listOf(day("2025-01-15") to 960, day("2025-01-16") to 720),
            dailyMinutesFromEvents(events, 2, zone, now),
        )
    }

    @Test
    fun a_duplicate_resume_neither_restarts_nor_double_counts() {
        val now = at("2025-01-15", "12:00")
        val events = listOf(
            ev(at("2025-01-15", "09:00"), "com.a", RESUMED),
            ev(at("2025-01-15", "09:10"), "com.a", RESUMED), // keeps the EARLIER start
            ev(at("2025-01-15", "10:00"), "com.a", PAUSED),
        )
        assertEquals(listOf(day("2025-01-15") to 60), dailyMinutesFromEvents(events, 1, zone, now))
    }

    // --- 7. Ordering and window clipping --------------------------------------------------------

    @Test
    fun out_of_order_input_matches_sorted_input() {
        val now = at("2025-01-15", "12:00")
        val events = listOf(
            ev(at("2025-01-15", "09:00"), "com.a", RESUMED),
            ev(at("2025-01-15", "09:30"), "com.b", RESUMED),
            ev(at("2025-01-15", "10:00"), "com.a", PAUSED),
            ev(at("2025-01-15", "10:30"), "com.b", PAUSED),
        )
        val sorted = dailyMinutesFromEvents(events, 1, zone, now)
        val shuffled = dailyMinutesFromEvents(events.shuffled(Random(7)), 1, zone, now)
        assertEquals(listOf(day("2025-01-15") to 90), sorted)
        assertEquals(sorted, shuffled)
    }

    @Test
    fun events_sharing_a_millisecond_keep_their_emitted_order() {
        // The walk sorts by timestamp and relies on that sort being STABLE, so a PAUSE and a RESUME
        // stamped in the same millisecond stay in the order the platform emitted them. The two
        // orders are genuinely different answers, which is what makes this observable: pause-then-
        // resume leaves a session open to `now` (90 min), resume-then-pause is a duplicate open
        // followed by the real close (60 min). Nothing else in the suite would notice a switch to
        // an unstable sort.
        val now = at("2025-01-15", "10:30")
        val pauseFirst = listOf(
            ev(at("2025-01-15", "09:00"), "com.a", RESUMED),
            ev(at("2025-01-15", "10:00"), "com.a", PAUSED),
            ev(at("2025-01-15", "10:00"), "com.a", RESUMED),
        )
        val resumeFirst = listOf(
            ev(at("2025-01-15", "09:00"), "com.a", RESUMED),
            ev(at("2025-01-15", "10:00"), "com.a", RESUMED),
            ev(at("2025-01-15", "10:00"), "com.a", PAUSED),
        )
        assertEquals(listOf(day("2025-01-15") to 90), dailyMinutesFromEvents(pauseFirst, 1, zone, now))
        assertEquals(listOf(day("2025-01-15") to 60), dailyMinutesFromEvents(resumeFirst, 1, zone, now))
    }

    @Test
    fun a_session_straddling_the_window_start_is_clipped_not_dropped() {
        // Only a real guarantee because the query reaches back BEFORE the clip bound: asking
        // queryEvents for [windowStart, now] could never return this 22:00 RESUMED, the in-window
        // PAUSED would be an orphan, and the session would vanish. So assert the lookback covers
        // the event first — otherwise this test asserts a property production doesn't have.
        val now = at("2025-01-15", "12:00")
        val windowStart = windowStartMs(1, zone, now)
        val queryStart = queryStartMs(1, zone, now)
        val resumedAt = at("2025-01-14", "22:00")
        assertTrue("the lookback must reach back at least a day", windowStart - queryStart >= 86_400_000L)
        assertTrue("the real query must be able to return this RESUMED", resumedAt in queryStart until windowStart)

        val events = listOf(
            ev(resumedAt, "com.a", RESUMED), // before the window, inside the lookback
            ev(at("2025-01-15", "00:30"), "com.a", PAUSED),
        )
        assertEquals(listOf(day("2025-01-15") to 30), dailyMinutesFromEvents(events, 1, zone, now))
    }

    @Test
    fun a_day_reads_the_same_whether_it_is_newest_or_oldest_in_the_window() {
        // Why the lookback matters beyond one clipped session: syncScreenTime re-posts a SLIDING
        // 7-day window with overwrite=true every 6 hours, so each day is written ~28 times and the
        // LAST writes are the ones taken when that day is the OLDEST. Last write wins, so if the
        // oldest day degraded — losing the session that opened the night before — every day would
        // converge on its worst reading (90 → 60 here, permanently).
        val events = listOf(
            ev(at("2025-01-09", "23:00"), "com.a", RESUMED), // opens the night before 01-10
            ev(at("2025-01-10", "00:30"), "com.a", PAUSED),
            ev(at("2025-01-10", "09:00"), "com.b", RESUMED),
            ev(at("2025-01-10", "10:00"), "com.b", PAUSED),
        )
        val asNewest = at("2025-01-10", "23:00") // 01-10 is the newest day in the window
        val asOldest = at("2025-01-16", "23:00") // six syncs later it is the oldest
        assertTrue(
            "the lookback must still return the 01-09 RESUMED when 01-10 is oldest",
            at("2025-01-09", "23:00") >= queryStartMs(7, zone, asOldest),
        )
        assertEquals(
            90,
            dailyMinutesFromEvents(events, 7, zone, asNewest).single { it.first == day("2025-01-10") }.second,
        )
        assertEquals(
            90,
            dailyMinutesFromEvents(events, 7, zone, asOldest).single { it.first == day("2025-01-10") }.second,
        )
    }

    // --- 8. Types that are not foreground time --------------------------------------------------

    @Test
    fun non_foreground_event_types_are_ignored() {
        // FOREGROUND_SERVICE_START/STOP especially: music playing with the screen off is not screen
        // time, and treating a service (or a screen-on event) as an opener would over-count again.
        val now = at("2025-01-15", "12:00")
        val events = listOf(
            ev(at("2025-01-15", "09:00"), "com.a", USER_INTERACTION),
            ev(at("2025-01-15", "09:05"), "com.a", CONFIGURATION_CHANGE),
            ev(at("2025-01-15", "09:10"), "com.music", FOREGROUND_SERVICE_START),
            ev(at("2025-01-15", "11:00"), "com.music", FOREGROUND_SERVICE_STOP),
        )
        assertEquals(emptyList<Pair<LocalDate, Int>>(), dailyMinutesFromEvents(events, 1, zone, now))
    }

    // --- 9. Interval merging --------------------------------------------------------------------

    private fun span(from: String, to: String, pkg: String) = listOf(
        ev(at("2025-01-15", from), pkg, RESUMED),
        ev(at("2025-01-15", to), pkg, PAUSED),
    )

    @Test
    fun overlapping_adjacent_and_nested_intervals_all_merge() {
        val start = at("2025-01-15", "00:00")
        val end = at("2025-01-16", "00:00")

        val partial = foregroundIntervals(
            span("09:00", "10:00", "com.a") + span("09:30", "11:00", "com.b"), start, end,
        )
        assertEquals(listOf(at("2025-01-15", "09:00") to at("2025-01-15", "11:00")), partial)

        // Adjacent, not overlapping: [9,10) + [10,11) is one continuous 120-minute span.
        val adjacent = foregroundIntervals(
            span("09:00", "10:00", "com.a") + span("10:00", "11:00", "com.b"), start, end,
        )
        assertEquals(1, adjacent.size)
        assertEquals(120L, (adjacent[0].second - adjacent[0].first) / 60_000L)

        // Nested: com.b covers com.a from 10:00 to 11:00 and com.a comes back to the front. The
        // 11:00 RESUMED is what a real stream emits when the covering app goes away, and it is
        // required here — the 09:00 RESUMED alone only carries com.a to 10:00 (see
        // an_outer_session_is_truncated_by_a_resume_over_it). Still one continuous 180-min span.
        val nested = foregroundIntervals(
            span("09:00", "12:00", "com.a") + span("10:00", "11:00", "com.b") +
                listOf(ev(at("2025-01-15", "11:00"), "com.a", RESUMED)),
            start, end,
        )
        assertEquals(1, nested.size)
        assertEquals(180L, (nested[0].second - nested[0].first) / 60_000L)
    }

    // --- 10. Day bucketing ----------------------------------------------------------------------

    @Test
    fun a_session_crossing_midnight_splits_across_both_days() {
        // Merging happens over the whole window and days are split out afterwards, which is what
        // makes this correct — per-day queries would have to close the session at every midnight.
        val now = at("2025-01-16", "09:00")
        val events = listOf(
            ev(at("2025-01-15", "23:30"), "com.a", RESUMED),
            ev(at("2025-01-16", "00:30"), "com.a", PAUSED),
        )
        assertEquals(
            listOf(day("2025-01-15") to 30, day("2025-01-16") to 30),
            dailyMinutesFromEvents(events, 2, zone, now),
        )
    }

    @Test
    fun empty_days_are_omitted_and_results_run_oldest_first() {
        // A day with no events must NOT be reported as a genuine zero: the caller writes with
        // overwrite=true, and queryEvents returns nothing for days the platform has pruned.
        val now = at("2025-01-16", "09:00")
        val events = span("09:00", "10:00", "com.a") + listOf(
            ev(at("2025-01-16", "08:00"), "com.b", RESUMED),
            ev(at("2025-01-16", "08:30"), "com.b", PAUSED),
        )
        assertEquals(
            listOf(day("2025-01-15") to 60, day("2025-01-16") to 30),
            dailyMinutesFromEvents(events, 3, zone, now), // day 2025-01-14 has nothing → omitted
        )
    }

    @Test
    fun sub_minute_totals_floor_to_whole_minutes() {
        val now = at("2025-01-15", "12:00")
        val events = listOf(
            ev(at("2025-01-15", "09:00:00"), "com.a", RESUMED),
            ev(at("2025-01-15", "09:01:30"), "com.a", PAUSED),
        )
        assertEquals(listOf(day("2025-01-15") to 1), dailyMinutesFromEvents(events, 1, zone, now))
    }
}
