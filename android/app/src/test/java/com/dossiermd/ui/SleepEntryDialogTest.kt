package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.SleepEntryOut
import com.google.gson.JsonObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

// Twin: iOS SleepSemanticsWireTests / web AddSleepDialog.test.tsx.
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class, qualifiers = "en-rUS")
class SleepEntryDialogTest {
    @get:Rule val compose = createComposeRule()

    private fun noteEdit(row: SleepEntryOut) {
        var submitted: JsonObject? = null
        compose.renderScreen {
            SleepEntryDialog("p", "Ada", row, null, false, {}, {}, { _, patch -> submitted = patch })
        }
        compose.onNodeWithText("Journal").performScrollTo().performTextReplacement("new note")
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.runOnIdle {
            assertEquals(setOf("journal"), submitted!!.keySet())
            assertEquals("new note", submitted!!["journal"].asString)
        }
    }

    @Test fun unknownUntimedNoteDoesNotSubmitTheDefault450() = noteEdit(
        SleepEntryOut("n", "p", "2026-07-02", duration_basis = "unknown"))

    @Test fun fractionalUntimedTotalIsNotRoundedOnNoteEdit() = noteEdit(
        SleepEntryOut("n", "p", "2026-07-02", duration_min = 420.5, duration_basis = "reported"))

    @Test fun secondsSurviveNoteEdit() = noteEdit(SleepEntryOut("n", "p", "2026-07-02",
        sleep_start = "2026-07-01T23:00:00Z", sleep_end = "2026-07-02T06:00:30Z", duration_min = 420.5, duration_basis = "device"))

    @Test fun londonDstSurvivesNoteEdit() = noteEdit(SleepEntryOut("n", "p", "2026-03-29",
        sleep_start = "2026-03-28T23:00:00+00:00", sleep_end = "2026-03-29T07:00:30+01:00", duration_min = 420.5, duration_basis = "device"))

    @Test fun kathmanduSurvivesNoteEdit() = noteEdit(SleepEntryOut("n", "p", "2026-07-02",
        sleep_start = "2026-07-01T23:00:00+05:45", sleep_end = "2026-07-02T06:00:30+05:45", duration_min = 420.5, duration_basis = "device"))

    private fun changeWake(zone: String, start: String, end: String, minutes: Long) {
        val oldZone = DateFormatPrefs.timeZone
        val deviceZone = java.util.TimeZone.getDefault()
        DateFormatPrefs.timeZone = zone
        java.util.TimeZone.setDefault(java.util.TimeZone.getTimeZone("Pacific/Honolulu"))
        try {
            var submitted: JsonObject? = null
            val row = SleepEntryOut("n", "p", end.take(10), sleep_start = start,
                sleep_end = end, duration_min = 420.5, duration_basis = "device")
            compose.renderScreen {
                SleepEntryDialog("p", "Ada", row, null, false, {}, {}, { _, patch -> submitted = patch })
            }
            compose.onNodeWithContentDescription("Wake time picker").performScrollTo().performClick()
            // The shared picker follows the account hour cycle (account format context); its dial
            // exposes an hour accessibility label either way.
            val twelveHour = DateFormatPrefs.context.hourCycle == "h12"
            compose.onNodeWithContentDescription(if (twelveHour) "8 o'clock" else "8 hours", useUnmergedTree = true).performClick()
            if (twelveHour) compose.onNodeWithText("AM", substring = false).performClick()
            compose.onNodeWithText("OK").performClick()
            compose.onNodeWithText("Save", substring = false).performClick()
            compose.runOnIdle {
                val patch = submitted!!
                assertEquals(setOf("sleep_end"), patch.keySet())
                assertEquals(minutes, java.time.Duration.between(java.time.OffsetDateTime.parse(start).toInstant(),
                    java.time.OffsetDateTime.parse(patch["sleep_end"].asString).toInstant()).toMinutes())
            }
        } finally { DateFormatPrefs.timeZone = oldZone; java.util.TimeZone.setDefault(deviceZone) }
    }

    @Test fun kathmanduChangedWakeIsNineHours() = changeWake("Asia/Kathmandu",
        "2026-07-01T23:00:00+05:45", "2026-07-02T07:00:00+05:45", 540)

    @Test fun londonSpringChangedWakeIsEightHours() = changeWake("Europe/London",
        "2026-03-28T23:00:00+00:00", "2026-03-29T07:00:00+01:00", 480)

    @Test fun londonAutumnChangedWakeIsTenHours() = changeWake("Europe/London",
        "2026-10-24T23:00:00+01:00", "2026-10-25T07:00:00+00:00", 600)

    @Test fun modeSelectorClearsReportedAsleepTotal() {
        var submitted: JsonObject? = null
        val row = SleepEntryOut("n", "p", "2026-07-02", duration_min = 420.0, duration_basis = "reported")
        compose.renderScreen {
            SleepEntryDialog("p", "Ada", row, null, false, {}, {}, { _, patch -> submitted = patch })
        }
        compose.onNodeWithText("Bed & wake time").performClick()
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.runOnIdle {
            assertTrue(submitted!!["duration_min"].isJsonNull)
            assertEquals("unknown", submitted!!["duration_basis"].asString)
            assertTrue(submitted!!.has("sleep_start")); assertTrue(submitted!!.has("sleep_end"))
        }
    }
}
