package com.dossiermd

import com.dossiermd.data.BUFFER_MAX
import com.dossiermd.data.FLUSH_COUNT
import com.dossiermd.data.FLUSH_DEBOUNCE_MS
import com.dossiermd.data.GlucoseReading
import com.dossiermd.data.broadcastSourceApp
import com.dossiermd.data.broadcastTarget
import com.dossiermd.data.bufferReading
import com.dossiermd.data.decodeBufferedReadings
import com.dossiermd.data.encodeBufferedReadings
import com.dossiermd.data.flushSlices
import com.dossiermd.data.liveSyncActive
import com.dossiermd.data.parseGlucodataBroadcast
import com.dossiermd.data.remainingAfterFlush
import com.dossiermd.data.shouldFlush
import com.dossiermd.data.storedSourceApp
import java.time.Instant
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Security tests for the pushed-glucose path (`glucodata.Minute`).
 *
 * These are not ordinary happy-path unit tests. `GlucoseBroadcastReceiver` is **exported**, so
 * every input below is attacker-controllable by any app installed on the phone. The receiver
 * holds no policy of its own — `notify/GlucoseBroadcastReceiverTest` drives it under Robolectric
 * for what only the device half can show (releasing the broadcast, draining the buffer) — so this
 * file is where the guards themselves are verified; each case says which attack or defect it
 * closes.
 */
class GlucoseBroadcastTest {

    private val now = Instant.parse("2026-07-30T12:00:00Z").toEpochMilli()

    private fun payload(mgdl: Any?, time: Any? = now): Map<String, Any?> = buildMap {
        put("glucodata.Minute.mgdl", mgdl)
        if (time != null) put("glucodata.Minute.Time", time)
    }

    // --- Parsing ---------------------------------------------------------------------------

    @Test
    fun parses_a_well_formed_payload() {
        val t = Instant.parse("2026-07-30T11:59:00Z")
        val r = parseGlucodataBroadcast(payload(126, t.toEpochMilli()), now)
        assertEquals(GlucoseReading(t, 126.0), r)
    }

    @Test
    fun tolerates_the_numeric_type_the_sender_happened_to_use() {
        // GDH sends an Int, some Juggluco builds a Float, and a String turns up in the wild. An
        // unchecked cast here would be a REMOTE CRASH of the whole app, triggerable by any
        // installed app — so every one of these must parse rather than throw.
        for (v in listOf<Any>(126, 126L, 126.0f, 126.0, "126")) {
            val r = parseGlucodataBroadcast(payload(v), now)
            assertNotNull("mgdl as ${v::class.simpleName} should parse", r)
            assertEquals(126.0, r!!.valueMgdl, 1e-6)
        }
    }

    @Test
    fun rejects_physiologically_impossible_values() {
        // The primary defence against a hostile or broken sender writing junk into a chart.
        // A CGM cannot report 9 or 1001 mg/dL; the bounds themselves must stay accepted.
        assertNull(parseGlucodataBroadcast(payload(9), now))
        assertNull(parseGlucodataBroadcast(payload(1001), now))
        assertNull(parseGlucodataBroadcast(payload(0), now))
        assertNull(parseGlucodataBroadcast(payload(-50), now))
        assertNotNull(parseGlucodataBroadcast(payload(10), now))
        assertNotNull(parseGlucodataBroadcast(payload(1000), now))
    }

    @Test
    fun clamps_a_future_timestamp_to_now() {
        // Both apps read the same device clock, so a future stamp is never legitimate skew, and
        // the server refuses one.
        // Clamping (not rejecting) keeps the reading itself, which is real data.
        for (ahead in listOf(60 * 1000L, 10 * 60 * 1000L, 365L * 24 * 60 * 60 * 1000L)) {
            val r = parseGlucodataBroadcast(payload(126, now + ahead), now)
            assertNotNull("a future reading should be kept, clamped", r)
            assertEquals(Instant.ofEpochMilli(now), r!!.measuredAt)
        }
    }

    @Test
    fun rejects_a_reading_older_than_the_recency_window() {
        // REPLAY: re-broadcasting an old reading must not be able to rewrite history. A live feed
        // is never hours behind; backfilling gaps is the CGM poller's job, not a stale push's.
        assertNull(parseGlucodataBroadcast(payload(126, now - 7 * 60 * 60 * 1000L), now))
        assertNotNull(parseGlucodataBroadcast(payload(126, now - 60 * 60 * 1000L), now))
    }

    @Test
    fun rejects_missing_or_garbage_extras_without_throwing() {
        // A malformed extra must be a DROPPED READING, never a crash — this runs in an exported
        // component, so throwing here is a denial-of-service any app could trigger at will.
        assertNull(parseGlucodataBroadcast(emptyMap(), now))
        assertNull(parseGlucodataBroadcast(mapOf("glucodata.Minute.mgdl" to null), now))
        assertNull(parseGlucodataBroadcast(payload("not-a-number"), now))
        assertNull(parseGlucodataBroadcast(payload(Any()), now))
        assertNull(parseGlucodataBroadcast(payload(Double.NaN), now))
        assertNull(parseGlucodataBroadcast(payload(Double.POSITIVE_INFINITY), now))
        assertNull(parseGlucodataBroadcast(mapOf("wrong.key" to 126), now))
    }

    @Test
    fun missing_time_falls_back_to_now() {
        // Senders that omit the timestamp are broadcasting live, so "now" is the honest reading.
        assertEquals(
            Instant.ofEpochMilli(now),
            parseGlucodataBroadcast(payload(126, time = null), now)?.measuredAt,
        )
        // A zero/negative timestamp is the same case wearing a different hat.
        assertEquals(
            Instant.ofEpochMilli(now),
            parseGlucodataBroadcast(payload(126, 0L), now)?.measuredAt,
        )
    }

    // --- The opt-in gate -------------------------------------------------------------------

    @Test
    fun opt_in_off_means_nothing_is_ever_ingested() {
        // The headline guarantee of the whole feature: until the user explicitly opts in, an
        // exported receiver accepting third-party broadcasts writes NOTHING, whatever it is sent.
        assertNull(broadcastTarget(enabled = false, hasSession = true, familyId = "f", memberId = "m"))
    }

    @Test
    fun no_session_means_nothing_is_ingested() {
        // Logged out, or the app lock armed (tokens live in memory only) — we could not
        // authenticate the flush anyway, and must not queue readings against a dead session.
        assertNull(broadcastTarget(enabled = true, hasSession = false, familyId = "f", memberId = "m"))
    }

    @Test
    fun a_blank_target_drops_the_reading_rather_than_guessing() {
        // Deliberately NO "first member" fallback: a glucose reading filed against the wrong
        // person is worse than a lost one. Whitespace counts as blank.
        assertNull(broadcastTarget(enabled = true, hasSession = true, familyId = null, memberId = "m"))
        assertNull(broadcastTarget(enabled = true, hasSession = true, familyId = "f", memberId = null))
        assertNull(broadcastTarget(enabled = true, hasSession = true, familyId = "", memberId = "m"))
        assertNull(broadcastTarget(enabled = true, hasSession = true, familyId = "f", memberId = "  "))
    }

    @Test
    fun a_complete_opted_in_target_is_accepted() {
        val t = broadcastTarget(enabled = true, hasSession = true, familyId = "f1", memberId = "m1")
        assertEquals("f1", t?.familyId)
        assertEquals("m1", t?.memberId)
    }

    // --- Sender labelling (provenance only — never a trust decision) ------------------------

    @Test
    fun labels_the_known_senders() {
        assertEquals(
            "GlucoDataHandler",
            broadcastSourceApp(mapOf("gdh.source.package" to "de.michelinside.glucodatahandler"), null),
        )
        // Second arg is getSentFromPackage() (API 34+), NOT intent.getPackage() — the latter is
        // the package an intent was addressed TO, so it would label everything "Dossiermd".
        assertEquals("Juggluco", broadcastSourceApp(emptyMap(), "tk.glucodata"))
    }

    @Test
    fun caps_an_over_long_source_app_including_the_unknown_package_fallback() {
        // THE trap: healthConnectAppLabel's unmapped branch returns `substringAfterLast('.')`, so
        // a long DOTLESS package comes back at full length. `source_app` is String(120) server-side
        // and the batch endpoint validates PER ROW, so an over-long label makes the server refuse
        // every reading this sender ever pushes.
        val long = "a".repeat(200)
        val label = broadcastSourceApp(mapOf("gdh.source.package" to long), null)
        assertNotNull(label)
        assertEquals(120, label!!.length)
    }

    @Test
    fun rejects_a_malformed_or_absurd_package() {
        // Shape-validated before it is used at all: this string is attacker-chosen and ends up in
        // a request body. Beyond Android's own 255-char package limit it is simply refused.
        assertNull(broadcastSourceApp(mapOf("gdh.source.package" to "not a package"), null))
        assertNull(broadcastSourceApp(mapOf("gdh.source.package" to "pkg/../../etc"), null))
        assertNull(broadcastSourceApp(mapOf("gdh.source.package" to "a"), null))
        assertNull(broadcastSourceApp(mapOf("gdh.source.package" to "x".repeat(300)), null))
        assertNull(broadcastSourceApp(mapOf("gdh.source.package" to 42), null))
        assertNull(broadcastSourceApp(emptyMap(), null))
    }

    // --- The flush buffer -------------------------------------------------------------------

    @Test
    fun buffer_round_trips_and_survives_corruption() {
        // Persisted because the feed is push-only: anything we drop is gone for good. A corrupt
        // pref must read as "nothing pending" rather than throwing inside the receiver.
        val readings = listOf(
            GlucoseReading(Instant.parse("2026-07-30T11:58:00Z"), 120.0, "Juggluco"),
            GlucoseReading(Instant.parse("2026-07-30T11:59:00Z"), 126.5),
        )
        assertEquals(readings, decodeBufferedReadings(encodeBufferedReadings(readings)))
        assertTrue(decodeBufferedReadings("{not json").isEmpty())
        assertTrue(decodeBufferedReadings(null).isEmpty())
        assertTrue(decodeBufferedReadings("").isEmpty())
    }

    @Test
    fun buffer_is_bounded_so_repeated_flush_failures_cannot_grow_it_forever() {
        val many = (1..200).map { GlucoseReading(Instant.ofEpochMilli(now + it * 60_000L), 100.0) }
        assertEquals(60, decodeBufferedReadings(encodeBufferedReadings(many)).size)
    }

    // --- The batching decision --------------------------------------------------------------

    @Test
    fun does_not_post_once_per_reading() {
        // The reason the buffer exists: a 1-minute feed is ~1,440 readings a day. Nine pending
        // readings received seconds ago must NOT trigger a POST.
        for (n in 1..9) {
            assertTrue(
                "$n reading(s) should still be batching",
                !shouldFlush(n, bufferedSinceMillis = now - 1_000L, nowMillis = now),
            )
        }
        // A FULL buffer whose clock was set a second ago holds too. This used to assert the
        // opposite, and that was the outage defect pinned as a test: a failed flush keeps the
        // readings and restarts this clock, so "10+ pending, clock just set" is exactly the state
        // an outage sits in — and it POSTed on every reading. See the outage case below.
        assertTrue(!shouldFlush(10, bufferedSinceMillis = now - 1_000L, nowMillis = now))
        assertTrue(!shouldFlush(BUFFER_MAX, bufferedSinceMillis = now - 1_000L, nowMillis = now))
        assertTrue(shouldFlush(10, bufferedSinceMillis = now - FLUSH_DEBOUNCE_MS, nowMillis = now))
    }

    @Test
    fun repeatedFailuresDoNotDegradeToOnePostPerReading() {
        // THE outage this buffer exists for: two hours of a 1-minute feed with the server
        // unreachable. Every flush fails, so — as the receiver does — the readings are KEPT and
        // the debounce clock RESTARTS (TokenStore.restartCgmBroadcastDebounce). The buffer
        // therefore climbs past FLUSH_COUNT and sits at BUFFER_MAX for the rest of the outage.
        // The count branch used to return before it ever read that clock, so from the tenth
        // reading on every broadcast was "due": one POST attempt per reading, for as long as the
        // outage lasted, and the restart the receiver dutifully wrote was inert.
        val minutes = 120
        var pending = emptyList<GlucoseReading>()
        var since: Long? = null
        val attempts = mutableListOf<Long>()
        for (minute in 0 until minutes) {
            val t = now + minute * 60_000L
            val state = bufferReading(pending, since, GlucoseReading(Instant.ofEpochMilli(t), 120.0), t)
            pending = state.pending
            since = state.since
            if (state.flush) {
                attempts += t
                since = t // the POST failed: keep the readings, restart the clock
            }
        }
        assertEquals("an outage keeps the readings, bounded", BUFFER_MAX, pending.size)
        assertTrue("an outage must still be retried", attempts.isNotEmpty())
        attempts.zipWithNext().forEach { (a, b) ->
            assertTrue(
                "attempts at +${(a - now) / 60_000} and +${(b - now) / 60_000} min are closer than " +
                    "the debounce — the outage has degraded to a POST per reading",
                b - a >= FLUSH_DEBOUNCE_MS,
            )
        }
        assertTrue(
            "${attempts.size} attempts in $minutes minutes — at most one per debounce window",
            attempts.size <= minutes * 60_000L / FLUSH_DEBOUNCE_MS,
        )
    }

    @Test
    fun flushes_on_age_so_a_reading_never_sits_unsent_forever() {
        // A slow or stopped feed must still deliver what it has.
        assertTrue(shouldFlush(1, bufferedSinceMillis = now - 5 * 60 * 1000L, nowMillis = now))
        assertTrue(!shouldFlush(1, bufferedSinceMillis = now - 4 * 60 * 1000L, nowMillis = now))
    }

    @Test
    fun debounce_clock_starts_at_RECEIPT_not_at_the_reading_timestamp() {
        // REGRESSION, pinned at the place the bug actually lived — seeding the clock, not the
        // comparison. The first cut used the reading's own `measuredAt`, which looked right and
        // was not: Libre 2 through GlucoDataHandler broadcasts every minute but only advances the
        // value's timestamp every ~5 minutes, so readings routinely arrive ALREADY older than the
        // debounce. Every arrival then looked "due" and the batch collapsed back into a POST per
        // reading — the exact thing the buffer exists to prevent.
        //
        // A reading stamped 30 minutes ago, received right now, opening a fresh batch:
        val stale = GlucoseReading(Instant.ofEpochMilli(now - 30 * 60 * 1000L), 126.0)
        val state = bufferReading(emptyList(), existingSince = null, reading = stale, receivedAtMillis = now)
        // `since` must be RECEIPT. If someone reintroduces `existingSince ?: reading.measuredAt`,
        // this is now - 30min, `flush` flips true, and both assertions below fail.
        assertEquals(now, state.since)
        assertTrue("a stale-stamped but freshly-received reading must keep batching", !state.flush)
    }

    @Test
    fun buffering_carries_the_existing_clock_and_a_full_batch_still_waits_for_it() {
        val r = GlucoseReading(Instant.ofEpochMilli(now), 126.0)
        // An in-progress batch keeps its original start — the clock is not restarted per reading,
        // or the age trigger could never fire.
        val opened = now - 4 * 60 * 1000L
        assertEquals(opened, bufferReading(emptyList(), opened, r, now).since)
        // The tenth reading no longer closes the batch on count alone: with a clock present it
        // waits for the clock like any other (see repeatedFailuresDoNotDegradeToOnePostPerReading
        // for why the count may not pre-empt it). A real 1-minute feed is unaffected — the
        // 5-minute clock is due at the sixth reading, long before a tenth arrives.
        val nine = (1..9).map { GlucoseReading(Instant.ofEpochMilli(now - it * 60_000L), 100.0) }
        assertTrue(!bufferReading(nine, opened, r, now).flush)
        assertTrue(bufferReading(nine, now - FLUSH_DEBOUNCE_MS, r, now).flush)
        assertTrue(!bufferReading(nine.take(8), opened, r, now).flush)
        // And the buffer stays bounded even if flushes keep failing.
        val many = (1..200).map { GlucoseReading(Instant.ofEpochMilli(now - it * 60_000L), 100.0) }
        assertEquals(60, bufferReading(many, opened, r, now).pending.size)
    }

    @Test
    fun an_empty_or_unmarked_buffer_never_flushes() {
        assertTrue(!shouldFlush(0, bufferedSinceMillis = now - 60 * 60 * 1000L, nowMillis = now))
        // No marker (a pref lost mid-batch) — hold rather than POST a single reading.
        assertTrue(!shouldFlush(1, bufferedSinceMillis = null, nowMillis = now))
        // …but a full buffer with no marker still flushes: there is no clock for it to wait on.
        assertTrue(shouldFlush(10, bufferedSinceMillis = null, nowMillis = now))
    }

    @Test
    fun aClockThatMovedBackwardsDoesNotStallTheBuffer() {
        // The phone's clock ran three hours fast when the batch opened, then network time
        // corrected it. The marker now lies three hours in the FUTURE, and nothing rewrites it:
        // appending keeps an existing marker, and only a flush clears or restarts one. The count
        // used to be the escape (the tenth reading flushed whatever the marker said); with the
        // count waiting for the clock, `now - since` stays negative until the corrected clock
        // catches up, and a 1-minute feed rolls ~2 hours of readings out of the 60-reading buffer.
        val skewed = now + 3 * 60 * 60 * 1000L
        assertTrue("a full buffer must not wait out a marker set by a clock that ran fast",
            shouldFlush(BUFFER_MAX, bufferedSinceMillis = skewed, nowMillis = now))
        assertTrue("nor may a single reading", shouldFlush(1, bufferedSinceMillis = skewed, nowMillis = now))
        val next = GlucoseReading(Instant.ofEpochMilli(now), 120.0)
        assertTrue("the next broadcast must flush", bufferReading(listOf(next), skewed, next, now).flush)
        // A step back no longer than the debounce is ordinary (a small NTP correction, or two
        // overlapping receivers writing their own `now`): it costs at most one extra window of
        // waiting, well inside the buffer, and must not turn into a POST per broadcast.
        assertTrue(!shouldFlush(BUFFER_MAX, bufferedSinceMillis = now + 60_000L, nowMillis = now))
        assertTrue(!shouldFlush(BUFFER_MAX, bufferedSinceMillis = now + FLUSH_DEBOUNCE_MS, nowMillis = now))
    }

    @Test
    fun aFlushSendsTheOldestReadingsFirstInSlicesItCanFinish() {
        // Two senders interleave, so the buffer is not in time order. The oldest readings are the
        // next to roll out of it.
        val times = (0 until BUFFER_MAX).map { now - it * 60_000L }.shuffled(java.util.Random(7))
        val buffer = times.map { GlucoseReading(Instant.ofEpochMilli(it), 100.0) }

        val slices = flushSlices(buffer)

        assertTrue("no POST carries more than a slice", slices.all { it.size <= FLUSH_COUNT })
        assertEquals("every reading is sent, once", buffer.toSet(), slices.flatten().toSet())
        assertEquals(buffer.size, slices.flatten().size)
        val sent = slices.flatten().map { it.measuredAt }
        assertEquals("oldest first, across and within slices", sent.sorted(), sent)
        assertTrue(flushSlices(emptyList()).isEmpty())
    }

    @Test
    fun aReadingAppendedDuringAFlushSurvivesItsClear() {
        // The flush sent A and B; a second sender appended C while the POST was in flight. A
        // successful flush used to drop the whole buffer, losing C for good on a push-only feed.
        val a = GlucoseReading(Instant.ofEpochMilli(now - 120_000L), 110.0)
        val b = GlucoseReading(Instant.ofEpochMilli(now - 60_000L), 112.0)
        val c = GlucoseReading(Instant.ofEpochMilli(now), 118.0)
        // The buffer is read back from its pref, so compare after the stored round trip.
        val stored = decodeBufferedReadings(encodeBufferedReadings(listOf(a, b, c)))

        assertEquals(listOf(c), remainingAfterFlush(stored, sent = listOf(a, b)))
        assertTrue(remainingAfterFlush(stored, sent = listOf(a, b, c)).isEmpty())
        // Same time, different value: another sender's reading, not the one we sent.
        val other = GlucoseReading(b.measuredAt, 140.0)
        assertEquals(listOf(other), remainingAfterFlush(listOf(b, other), sent = listOf(b)))
    }

    @Test
    fun aRepeatedReadingDoesNotPushARealOneOut() {
        // Senders repeat a reading, about five times on a Libre 2: an hour's buffer held 12 minutes.
        val full = (1..BUFFER_MAX).map { GlucoseReading(Instant.ofEpochMilli(now - it * 60_000L), 100.0) }
        val again = bufferReading(full, now, full.first(), now)
        assertEquals(full, again.pending)
        assertEquals(0, again.dropped)
        assertEquals(1, bufferReading(full, now, GlucoseReading(Instant.ofEpochMilli(now), 101.0), now).dropped)
    }

    @Test
    fun theLabelIsLeftOutOnlyWhereLibreViewFilesToTheSamePerson() {
        assertEquals("Juggluco", storedSourceApp("Juggluco", "m1", null))
        assertEquals("Juggluco", storedSourceApp("Juggluco", "m1", "m2"))
        assertNull(storedSourceApp("Juggluco", "m1", "m1"))
    }

    // --- Live-service handover (never zero pollers) -------------------------------------------

    @Test
    fun periodic_worker_stands_down_only_while_the_live_service_is_really_running() {
        // Fresh heartbeat ⇒ the service is polling, so the worker must not double-poll Abbott.
        assertTrue(liveSyncActive(now - 60_000L, intervalMin = 5, nowMillis = now))
    }

    @Test
    fun a_stale_heartbeat_hands_polling_back_to_the_worker() {
        // THE failure this guards: after process death onDestroy never runs, so a "live enabled"
        // FLAG would still read true while nothing is running — and cancelled periodic work does
        // not survive a reboot either. Keying on a heartbeat means the worker resumes instead of
        // standing down forever, so we can never reach ZERO pollers.
        assertTrue(!liveSyncActive(now - 11 * 60 * 1000L, intervalMin = 5, nowMillis = now))
        assertTrue(!liveSyncActive(null, intervalMin = 5, nowMillis = now))
        // A heartbeat from the future (clock moved backwards) is treated as stale, never fresh —
        // failing towards "poll anyway" rather than towards silence.
        assertTrue(!liveSyncActive(now + 60 * 60 * 1000L, intervalMin = 5, nowMillis = now))
    }
}
