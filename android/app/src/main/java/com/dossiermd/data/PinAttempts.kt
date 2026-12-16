package com.dossiermd.data

import android.content.Context

/**
 * Wrong-PIN back-off for the PIN app-lock. PIN verification is trial decryption on the device,
 * so nothing else limits guessing through the lock screen: after [PIN_FREE_ATTEMPTS] wrong PINs
 * in a row each further try waits, starting at [PIN_LOCKOUT_FIRST_SECONDS] and doubling up to
 * [PIN_LOCKOUT_MAX_SECONDS]. A six-digit PIN then takes years to sweep. The real or the duress
 * PIN resets the count, so the count says nothing about which one was typed.
 *
 * Twin: iOS Data/PinAttempts.swift (same constants, schedule and copy).
 */
const val PIN_FREE_ATTEMPTS = 5
const val PIN_LOCKOUT_FIRST_SECONDS = 30L
const val PIN_LOCKOUT_MAX_SECONDS = 3600L

/** Seconds to wait after [failures] consecutive wrong PINs. */
fun pinLockoutSeconds(failures: Int): Long {
    if (failures < PIN_FREE_ATTEMPTS) return 0
    val doublings = (failures - PIN_FREE_ATTEMPTS).coerceAtMost(20)
    return (PIN_LOCKOUT_FIRST_SECONDS shl doublings).coerceAtMost(PIN_LOCKOUT_MAX_SECONDS)
}

/** The lock screen's message while a wait runs; minutes round up. */
fun pinWaitMessage(seconds: Long): String {
    if (seconds < 60) return "Too many incorrect PINs. Try again in $seconds seconds."
    val minutes = (seconds + 59) / 60
    return "Too many incorrect PINs. Try again in $minutes minute${if (minutes == 1L) "" else "s"}."
}

/** The count and the wait's end, kept in app-private preferences (never backed up). */
class PinAttemptStore(context: Context) {
    private val prefs = context.getSharedPreferences("dm_pin_attempts", Context.MODE_PRIVATE)

    /** Seconds still to wait at [nowMs], 0 when a PIN may be tried. */
    fun waitSeconds(nowMs: Long): Long {
        val until = prefs.getLong(UNTIL, 0)
        return if (until > nowMs) (until - nowMs + 999) / 1000 else 0
    }

    /** Record one wrong PIN at [nowMs]; returns the wait it starts (0 while attempts are free). */
    fun recordFailure(nowMs: Long): Long {
        val failures = prefs.getInt(FAILURES, 0) + 1
        val wait = pinLockoutSeconds(failures)
        prefs.edit().putInt(FAILURES, failures).putLong(UNTIL, nowMs + wait * 1000).commit()
        return wait
    }

    fun reset() {
        prefs.edit().clear().commit()
    }

    private companion object {
        const val FAILURES = "failures"
        const val UNTIL = "until_ms"
    }
}
