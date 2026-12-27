package com.dossiermd

import com.dossiermd.widget.LockClock
import com.dossiermd.widget.UnlockLifecycle
import com.dossiermd.widget.WidgetMode
import com.dossiermd.widget.appLockDeadline
import com.dossiermd.widget.canWriteFromWidget
import com.dossiermd.widget.widgetMode
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Twin: ios/DossierMDTests/WidgetLockPolicyTests.swift. */
class WidgetLockPolicyTest {
    private val background = LockClock(1_000_000, 10_000, "boot-1")
    private val deadline = appLockDeadline(background, 1)

    @Test fun bothClocksMustPermitDisclosure() {
        val inside = LockClock(1_059_999, 69_999, "boot-1")
        assertFalse(deadline.isDue(inside))
        assertEquals(WidgetMode.FULL, widgetMode(true, true, true, true, lockDeadline = deadline, clock = inside))
        assertTrue(canWriteFromWidget(true, true, lockDeadline = deadline, clock = inside))
        for (clock in listOf(
            inside.copy(wallMs = 999_999), // wall clock rolled back
            inside.copy(wallMs = 1_010_000, monotonicMs = 70_000),
            inside.copy(wallMs = 1_060_000),
            inside.copy(bootId = "boot-2", monotonicMs = 0),
            inside.copy(bootId = null),
        )) {
            assertTrue(deadline.isDue(clock))
            assertEquals(WidgetMode.LOCKED, widgetMode(true, true, true, true, lockDeadline = deadline, clock = clock))
            assertEquals(WidgetMode.FULL, widgetMode(true, true, false, true, lockDeadline = deadline, clock = clock, pinLock = false))
            assertFalse(canWriteFromWidget(true, true, lockDeadline = deadline, clock = clock))
        }
        assertTrue(appLockDeadline(background.copy(bootId = null), 1).isDue(inside))
    }

    @Test fun changingTimeoutWhileBackgroundedUsesTheOriginalMoment() {
        assertFalse(appLockDeadline(background, 5).isDue(background))
        assertTrue(appLockDeadline(background, 0).isDue(background))
    }

    @Test fun everyLockRetiresOlderUnlockAttempts() {
        val lifecycle = UnlockLifecycle()
        val attempt = lifecycle.epoch
        lifecycle.lock()
        assertFalse(lifecycle.isCurrent(attempt))
        val whileLocked = lifecycle.epoch
        lifecycle.lock()
        assertFalse(lifecycle.isCurrent(whileLocked))
        assertTrue(lifecycle.isCurrent(lifecycle.epoch))
    }
    @Test fun monotonicGoingBackwardsMustFailClosed() {
        val clock = LockClock(1_010_000, 9_999, "boot-1")
        assertTrue(deadline.isDue(clock))
        assertEquals(WidgetMode.LOCKED, widgetMode(true, true, true, true, lockDeadline = deadline, clock = clock))
        assertFalse(canWriteFromWidget(true, true, lockDeadline = deadline, clock = clock))
    }

}
