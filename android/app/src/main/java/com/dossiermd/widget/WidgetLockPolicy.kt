package com.dossiermd.widget

/** Twin: ios/DossierMDWidgetsShared/WidgetLockPolicy.swift. Both clocks must allow disclosure. */
data class LockClock(val wallMs: Long, val monotonicMs: Long, val bootId: String?)

data class AppLockDeadline(
    val backgroundedAtMs: Long,
    val wallDueAtMs: Long,
    val monotonicDueAtMs: Long,
    val bootId: String?,
    val backgroundMonotonicMs: Long? = null,
) {
    fun isDue(clock: LockClock): Boolean = backgroundMonotonicMs == null ||
        clock.monotonicMs < backgroundMonotonicMs || bootId == null || clock.bootId == null || bootId != clock.bootId ||
        clock.wallMs < backgroundedAtMs || clock.wallMs >= wallDueAtMs || clock.monotonicMs >= monotonicDueAtMs
}

fun appLockDeadline(background: LockClock, timeoutMinutes: Int): AppLockDeadline {
    val delay = timeoutMinutes.coerceAtLeast(0) * 60_000L
    return AppLockDeadline(
        background.wallMs, background.wallMs + delay, background.monotonicMs + delay, background.bootId, background.monotonicMs,
    )
}

/** Every lock retires all earlier biometric/PIN attempts, including a lock while already locked. */
class UnlockLifecycle {
    var epoch: Long = 0L
        private set
    fun lock() { epoch++ }
    fun isCurrent(attempt: Long): Boolean = attempt == epoch
}
