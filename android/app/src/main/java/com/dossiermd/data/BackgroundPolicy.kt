package com.dossiermd.data

/**
 * Data & background settings: how often the periodic workers run, and when a sync or transfer
 * needs the network's blessing before it moves bytes.
 *
 * Pure, framework-free — same `widgetMode(...)`/`OfflinePolicy` precedent: a decision that
 * governs battery, data spend and background jobs must be unit-testable without a device
 * (BackgroundPolicyTest). iOS twin: `ios/DossierMD/Data/BackgroundPolicy.swift` — the SHARED
 * surface ([allowBackgroundRun], [shouldConfirmLargeTransfer], [LARGE_TRANSFER_BYTES]) is
 * byte-identical across platforms. The cadence table and [BackgroundLevel] enum below are
 * Android-only: iOS has no periodic background jobs of its own — its BGTasks registrations are
 * deliberately inert.
 */

/** The user-facing "Background activity" preference. Raw pref strings "low"/"balanced"/"high". */
enum class BackgroundLevel { LOW, BALANCED, HIGH }

/** Parse the raw preference string; anything unrecognised (including null/empty) is BALANCED. */
fun parseBackgroundLevel(raw: String?): BackgroundLevel = when (raw) {
    "low" -> BackgroundLevel.LOW
    "balanced" -> BackgroundLevel.BALANCED
    "high" -> BackgroundLevel.HIGH
    else -> BackgroundLevel.BALANCED
}

/** The periodic workers this policy governs. */
enum class BackgroundJob { REMINDER_POLL, HEALTH_SYNC, CGM_SYNC, SCREEN_TIME_SYNC }

/**
 * The `PeriodicWorkRequest` interval (minutes) for [job] at [level].
 *
 * BALANCED is today's shipped cadence per worker (`notify/Reminders.kt`). Every cell sits at or
 * above WorkManager's 15-minute periodic floor. CGM's HIGH deliberately equals BALANCED — both
 * already sit at the floor, and the paths that actually beat it (the glucodata broadcast receiver
 * and the opt-in live foreground pull) are controlled separately, not by this table.
 */
fun intervalMinutesFor(job: BackgroundJob, level: BackgroundLevel): Long = when (job) {
    BackgroundJob.REMINDER_POLL -> when (level) {
        BackgroundLevel.LOW -> 360L
        BackgroundLevel.BALANCED -> 180L
        BackgroundLevel.HIGH -> 60L
    }
    BackgroundJob.HEALTH_SYNC -> when (level) {
        BackgroundLevel.LOW -> 720L
        BackgroundLevel.BALANCED -> 360L
        BackgroundLevel.HIGH -> 180L
    }
    BackgroundJob.CGM_SYNC -> when (level) {
        BackgroundLevel.LOW -> 30L
        BackgroundLevel.BALANCED -> 15L
        BackgroundLevel.HIGH -> 15L
    }
    BackgroundJob.SCREEN_TIME_SYNC -> when (level) {
        BackgroundLevel.LOW -> 720L
        BackgroundLevel.BALANCED -> 360L
        BackgroundLevel.HIGH -> 360L
    }
}

/** Whether a periodic sync may run now, given the "Sync only on Wi-Fi" setting. */
fun allowBackgroundRun(wifiOnly: Boolean, isMetered: Boolean): Boolean = !(wifiOnly && isMetered)

/** 5 MiB — the threshold [shouldConfirmLargeTransfer] confirms above. */
const val LARGE_TRANSFER_BYTES = 5L * 1024 * 1024

/**
 * Whether a transfer of [sizeBytes] should be confirmed with the user before it runs, given
 * "Sync only on Wi-Fi" and whether the active network is metered.
 *
 * A `null` size counts as large: synchronous archive/backup downloads don't know their size ahead
 * of time, and silently spending an unknown amount of someone's mobile data is worse than asking.
 */
fun shouldConfirmLargeTransfer(sizeBytes: Long?, wifiOnly: Boolean, isMetered: Boolean): Boolean =
    wifiOnly && isMetered && (sizeBytes == null || sizeBytes >= LARGE_TRANSFER_BYTES)
