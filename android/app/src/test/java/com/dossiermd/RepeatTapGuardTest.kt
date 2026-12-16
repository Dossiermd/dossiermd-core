package com.dossiermd

import com.dossiermd.widget.RepeatTapGuard
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The ONE repeat-tap guard behind both headless dose paths — the widget's `WidgetDoseGuard`
 * (supplement id) and the notification action's `TakenActionGuard` (notification id). Each test
 * uses a fresh instance, so no state leaks between cases or into the two process-wide guards.
 */
class RepeatTapGuardTest {

    @Test
    fun a_tap_in_flight_refuses_a_second_until_it_finishes() {
        val guard = RepeatTapGuard<String>()
        assertTrue(guard.begin("a", nowMs = 0))
        assertFalse("a second tap while the first is in flight must be dropped", guard.begin("a", nowMs = 1))
        guard.finish("a", served = false, nowMs = 2)
        assertTrue("a tap that logged nothing releases at once", guard.begin("a", nowMs = 3))
    }

    @Test
    fun a_served_key_refuses_taps_until_the_window_expires() {
        val guard = RepeatTapGuard<Int>()
        assertTrue(guard.begin(1, nowMs = 1_000))
        guard.finish(1, served = true, nowMs = 1_000)
        assertFalse(guard.begin(1, nowMs = 1_000 + guard.REPEAT_WINDOW_MS - 1))
        assertTrue(guard.begin(1, nowMs = 1_000 + guard.REPEAT_WINDOW_MS))
    }

    @Test
    fun the_oldest_memory_is_evicted_at_the_bound() {
        val guard = RepeatTapGuard<Int>()
        for (n in 0..guard.MAX_REMEMBERED) {
            guard.begin(n, nowMs = 0)
            guard.finish(n, served = true, nowMs = 0)
        }
        assertTrue("the oldest served key falls off past MAX_REMEMBERED", guard.begin(0, nowMs = 1))
        assertFalse("a newer served key is still remembered", guard.begin(1, nowMs = 1))
    }

    @Test
    fun re_serving_a_key_refreshes_its_place_in_the_eviction_order() {
        val guard = RepeatTapGuard<Int>()
        for (n in 0 until guard.MAX_REMEMBERED) {
            guard.begin(n, nowMs = 0)
            guard.finish(n, served = true, nowMs = 0)
        }
        // Key 0's window has expired; it is served again, so it is now the NEWEST memory.
        val later = guard.REPEAT_WINDOW_MS
        assertTrue(guard.begin(0, nowMs = later))
        guard.finish(0, served = true, nowMs = later)
        // One more served key overflows the bound: the oldest is key 1, not the refreshed key 0.
        guard.begin(100, nowMs = later)
        guard.finish(100, served = true, nowMs = later)
        assertFalse("the refreshed key must not be evicted first", guard.begin(0, nowMs = later + 1))
    }
}
