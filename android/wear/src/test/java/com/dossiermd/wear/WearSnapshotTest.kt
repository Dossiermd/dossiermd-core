package com.dossiermd.wear

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * The watch half of the payload twin. `app/…/widget/WearSync.kt` decides what may cross; this
 * pins that the watch reads exactly that shape back — and that a payload it can't read leaves the
 * complications empty rather than showing a stale or wrong number.
 */
class WearSnapshotTest {

    @Test
    fun `reads the payload the phone builds`() {
        val snap = parseWearSnapshot(
            """
            {"v":1,
             "readiness":{"score":62,"band":"moderate"},
             "doses":{"taken":2,"target":5},
             "nextReminderTime":"09:00",
             "counts":{"events":1,"reminders":3,"measurements":4},
             "latestReading":"6.1 mmol/L"}
            """.trimIndent(),
        )
        assertEquals(62, snap.readinessScore)
        assertEquals("moderate", snap.readinessBand)
        assertEquals(2, snap.dosesTaken)
        assertEquals(5, snap.dosesTarget)
        assertEquals("09:00", snap.nextReminderTime)
        assertEquals("6.1 mmol/L", snap.latestReading)
        assertEquals(3, snap.reminders)
    }

    @Test
    fun `an omitted reading stays null rather than becoming an empty string`() {
        // The opt-in was off, so the phone left the field out entirely.
        val snap = parseWearSnapshot("""{"v":1,"readiness":{"score":40,"band":"low"}}""")
        assertNull(snap.latestReading)
        assertNull(snap.nextReminderTime)
        assertNull(snap.dosesTaken)
        assertEquals(0, snap.measurements)
    }

    // --- freshness ---

    private val dated = parseWearSnapshot(
        """
        {"v":3,
         "readiness":{"score":62,"band":"moderate"},
         "doses":{"taken":2,"target":5},
         "nextReminderTime":"09:00","nextTitle":"Cardiology review",
         "latestReading":"6.1 mmol/L","metricLabel":"Blood glucose",
         "water":{"loggedMl":1200,"targetMl":2000,"display":"1200 ml"},
         "counts":{"events":1,"reminders":3,"measurements":4},
         "until":{"readiness":5000,"doses":5000,"next":5000,"latestReading":2000,"water":5000}}
        """.trimIndent(),
    )

    @Test
    fun `every figure's deadline is read back as the phone sent it`() {
        assertEquals(5000L, dated.readinessUntil)
        assertEquals(5000L, dated.dosesUntil)
        assertEquals(5000L, dated.nextUntil)
        assertEquals(2000L, dated.latestReadingUntil)
        assertEquals(5000L, dated.waterUntil)
    }

    @Test
    fun `a figure is shown up to its deadline and not at it`() {
        assertEquals("before the deadline nothing changes", dated, dated.freshAt(1999))

        // The glucose's deadline is the FIRST stale instant; the day's figures run on.
        val atGlucoseDeadline = dated.freshAt(2000)
        assertNull(atGlucoseDeadline.latestReading)
        assertNull(atGlucoseDeadline.metricLabel)
        assertEquals(62, atGlucoseDeadline.readinessScore)
        assertEquals(2, atGlucoseDeadline.dosesTaken)
        assertEquals("09:00", atGlucoseDeadline.nextReminderTime)
        assertEquals(1200, atGlucoseDeadline.waterLoggedMl)

        // Past every deadline, every figure goes — only the undated counts remain.
        assertEquals(
            WearSnapshot(events = 1, reminders = 3, measurements = 4),
            dated.freshAt(5000),
        )
    }

    @Test
    fun `an undated figure is never shown, whatever the clock says`() {
        // A phone built before deadlines existed sends none. Its figures' age is unknown, and a
        // wrong number on a wrist is worse than an empty slot.
        val undated = parseWearSnapshot(
            """{"v":2,"readiness":{"score":62,"band":"moderate"},"doses":{"taken":2,"target":5},
            |"latestReading":"6.1 mmol/L","nextReminderTime":"09:00"}""".trimMargin(),
        )
        assertEquals(WearSnapshot(), undated.freshAt(0))
    }

    @Test
    fun `the duress payload and unreadable junk both mean nothing to show`() {
        listOf("""{"v":1}""", "not json", "", null).forEach {
            assertEquals("payload $it should show nothing", WearSnapshot(), parseWearSnapshot(it))
        }
    }
}
