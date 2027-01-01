package com.dossiermd.ui

import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.EventOut
import com.dossiermd.data.ReportLinkOut
import com.google.gson.Gson
import java.time.Instant
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

// Twins: ios/DossierMDTests/PatientFormattingDisplayTests.swift; the source boundary gate
// rejects raw dateOf at display sinks. Exact dateOf caller matrix (ISO arithmetic stays raw):
// SupplementsScreen dose history; HealthScreen vitals; SupportScreen ticket row/opened;
// IntegrationsScreen Health Connect/Libre/device sync; NotificationsScreen due;
// Documents document date; ParseDocumentScreen candidates/queue; AssessmentsScreen history/row;
// MeasurementsScreen annotations; PregnancyScreen session fallback; Screens EventDetail resolved.
// Other boundary callers: IntakeWizard created/expires/submitted; PersonScreen report links/axis;
// ReportsScreen latest/generated; FamilyHistoryScreen occurred/shared; TodayScreen heading;
// ExerciseScreen sync; CalendarScreen agenda/detail; CalendarMonth event chips; CycleScreen reminder;
// SleepScreen schedule/reminder; AgpChart ticks/description; widget WidgetRefresh prepared strings.
// Scanner additions: NutritionTrendsScreen WaterHistoryBars day semantics; NutrientsCard day
// semantics; RecordExplanationContent creation; SupplementsScreen heatmap/busy dose change;
// ExerciseScreen day navigator/progress/weekday labels; Analytics cumulative best-day label.
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class, qualifiers = "en-rUS")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class PatientFormattingDisplayTest {
    @get:Rule val compose = createComposeRule()
    private var api: FakeApi? = null
    private val now = Instant.parse("2026-06-22T12:00:00Z").toEpochMilli()
    private val event = EventOut(id = "event-1", member_id = "mem-1", event_type = "appointment",
        scheduled_for = "2026-06-22", scheduled_time = "08:05", status = "completed",
        completed_on = "2026-06-22T23:30:00Z", title = "Follow-up")

    @Before fun setup() {
        DateFormatPrefs.apply(AccountFormatPreferences(country = "GB", timezone = "Asia/Kathmandu"),
            DisplayRuntime("en-US", "America/New_York"))
        OfflineState.nowMs = { now }
        ActivePerson.memberId = null
    }
    @After fun cleanup() {
        api?.stop(); DateFormatPrefs.clear(); OfflineState.nowMs = { System.currentTimeMillis() }
        ActivePerson.memberId = null
    }
    @androidx.compose.runtime.Composable
    private fun body(e: EventOut) {
        EventDetailBody(e, today = "2026-06-22", readOnly = true, onResolve = {}, onEdit = {},
            onDelete = {}, onReschedule = {})
    }

    @Test fun civilScheduleAndFullResolvedInstantUpdateOnTheMountedDetail() {
        compose.renderScreen { body(event) }
        compose.onNodeWithText("When: 22/06/2026 08:05").assertIsDisplayed()
        compose.onNodeWithText("Resolved: 23/06/2026").assertIsDisplayed()
        compose.runOnIdle {
            DateFormatPrefs.apply(AccountFormatPreferences(country = "US", timezone = "Asia/Kathmandu"),
                DisplayRuntime("en-GB", "Europe/London"))
        }
        compose.onNodeWithText("When: 06/22/2026 8:05 AM").assertIsDisplayed()
        compose.onNodeWithText("Resolved: 06/23/2026").assertIsDisplayed()
        compose.onNodeWithText("08:05 AM", substring = true).assertDoesNotExist()
    }

    @Test fun absentOptionalDateAndClockAreOmittedButMalformedValuesAreUnavailable() {
        var current by mutableStateOf(event.copy(scheduled_time = null, completed_on = null))
        compose.renderScreen { body(current) }
        compose.onNodeWithText("When: 22/06/2026").assertIsDisplayed()
        compose.onNodeWithText("Resolved:", substring = true).assertDoesNotExist()
        compose.onNodeWithText("unavailable", substring = true).assertDoesNotExist()
        compose.runOnIdle { current = event.copy(scheduled_time = "", completed_on = "") }
        compose.onNodeWithText("When: 22/06/2026").assertIsDisplayed()
        compose.onNodeWithText("Resolved:", substring = true).assertDoesNotExist()
        compose.runOnIdle { current = event.copy(scheduled_for = "2026-02-30", scheduled_time = "bad", completed_on = "bad") }
        compose.onNodeWithText("When: Date unavailable Time unavailable").assertIsDisplayed()
        compose.onNodeWithText("Resolved: Date unavailable").assertIsDisplayed()
    }

    @Test fun medicationWidgetPreparedClockUsesItsExplicitContextWithoutChangingWireSlots() {
        val medication = Gson().fromJson("""{"id":"med-1","member_id":"mem-1","name":"Daily","active":true,"frequency":"daily","kind":"medication","reminder_times":["08:05"],"target_per_day":1,"doses_today":0}""", com.dossiermd.data.SupplementOut::class.java)
        val us = resolveFormatContext(AccountFormatPreferences(country = "US", timezone = "UTC"), DisplayRuntime("en-GB", "UTC"))
        val rows = com.dossiermd.widget.medsSlices(listOf(medication), "2026-06-22", us)
        assertEquals("8:05 AM", rows.meds.single().time)
        assertEquals(listOf("08:05"), medication.reminder_times)
        assertEquals("08:05", fmtHhmm("08:05"))
        assertEquals("Time unavailable", fmtHhmm("bad"))
    }

    @Test fun selectedHeadingFieldsUseEnglishAndAccountDateOrder() {
        assertEquals("Monday, 22 June", fmtDayHeading("2026-06-22"))
        val us = resolveFormatContext(AccountFormatPreferences(country = "US", timezone = "UTC"), DisplayRuntime("en-GB", "UTC"))
        assertEquals("Monday, June 22", fmtDayHeading("2026-06-22", us))
        assertEquals("Tuesday, 23 June", fmtDayHeading("2026-06-22T23:30:00Z"))
        assertEquals("Date unavailable", fmtDayHeading("2026-02-30"))
        assertEquals("Monday", fmtWeekdayName(1, false))
        assertEquals("Sun", fmtWeekdayName(7))
        assertEquals("June", fmtMonthName(6, false))
    }

    @Test fun monthOverflowUsesCanonicalDateAndClockLabels() {
        val events = (1..5).map { event.copy(id = "event-$it", status = "scheduled", completed_on = null) }
        compose.renderScreen { MonthGrid(events, emptyList(), hidePast = false,
            today = java.time.LocalDate.parse("2026-06-22"), onEventClick = {}) }
        compose.onNodeWithTag("date-2026-06-22").performClick()
        compose.onNodeWithText("Monday, 22 June 2026").assertIsDisplayed()
        compose.onNodeWithText("2026-06-22").assertDoesNotExist()
        compose.onAllNodesWithText("Appointment · 08:05", substring = true).onFirst().assertExists()
        compose.runOnIdle { DateFormatPrefs.dateStyle = "mdy" }
        compose.onNodeWithText("Monday, June 22, 2026").assertIsDisplayed()
        compose.runOnIdle { DateFormatPrefs.dateStyle = "ymd" }
        compose.onNodeWithText("Monday, 2026 June 22").assertIsDisplayed()
        compose.onNodeWithText("Go back", substring = false).performClick()
        compose.runOnIdle { DateFormatPrefs.dateStyle = "ymd" }
        compose.onNodeWithText("2026 June").assertIsDisplayed()
    }

    @Test fun inspectionHeadingsIncludeTheYearWithoutShiftingCivilDates() {
        for ((order, expected) in listOf("dmy" to "Saturday, 12 September 2026",
            "mdy" to "Saturday, September 12, 2026", "ymd" to "Saturday, 2026 September 12")) {
            val context = resolveFormatContext(AccountFormatPreferences(date_style = order, timezone = "Asia/Kathmandu"),
                DisplayRuntime("en-GB", "UTC"))
            assertEquals(expected, fmtDayHeading("2026-09-12", context, includeYear = true))
        }
        assertEquals("Tuesday, 23 June 2026", fmtDayHeading("2026-06-22T23:30:00Z", includeYear = true))
        assertEquals("Date unavailable", fmtDayHeading("2026-02-30", includeYear = true))
    }

    @Test fun historyInspectionDayUsesTheSameLongHeadingAndUpdatesWhileOpen() {
        compose.renderScreen {
            DoseDayCard("2026-09-12", "2027-01-01", "Pat",
                com.dossiermd.data.SupplementOut(id = "regimen", member_id = "mem-1", name = "Example medicine"),
                Result.success(emptyList()), false, false, null, {})
        }
        compose.onNodeWithText("Saturday, 12 September 2026").assertIsDisplayed()
        compose.runOnIdle { DateFormatPrefs.dateStyle = "ymd" }
        compose.onNodeWithText("Saturday, 2026 September 12").assertIsDisplayed()
    }

    @Test fun createdAndExpiryRowsFormatTheOriginalInstants() {
        val link = Gson().fromJson("""{"id":"link-1","created_at":"2026-06-22T23:30:00Z","expires_at":"2026-06-23T23:30:00Z","access_count":0,"sections":[],"password_protected":false}""", ReportLinkOut::class.java)
        compose.renderScreen { ReportLinkRow(link, {}) }
        compose.onNodeWithText("Created 23/06/2026").assertIsDisplayed()
        compose.onNodeWithText("Expires 24/06/2026", substring = true).assertIsDisplayed()
    }

    @Test fun sleepReminderUsesAccountClockAndKeepsTheWireClockUnchanged() {
        val fake = FakeApi().on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
            .on("families/$FAMILY_ID/sleep-entries", "[]")
            .on("families/$FAMILY_ID/events", """[
                {"id":"sleep-1","member_id":"mem-1","title":"Log your sleep","event_type":"sleep","status":"scheduled","scheduled_for":"2026-06-22","scheduled_time":"08:05","recurrence_interval":1,"recurrence_unit":"day","reminder_days_before":0},
                {"id":"sleep-2","member_id":"mem-1","title":"Untimed reminder","event_type":"sleep","status":"scheduled","scheduled_for":"2026-06-22","recurrence_interval":1,"recurrence_unit":"day","reminder_days_before":0},
                {"id":"sleep-3","member_id":"mem-1","title":"Invalid reminder","event_type":"sleep","status":"scheduled","scheduled_for":"2026-06-22","scheduled_time":"bad","recurrence_interval":1,"recurrence_unit":"day","reminder_days_before":0}
            ]""")
        api = fake
        DateFormatPrefs.apply(AccountFormatPreferences(country = "US", timezone = "UTC"))
        val repo = fake.repository()
        compose.renderScreen(heightDp = 900) { SleepScreen(repo, testSession(), preselectMemberId = "mem-1") }
        compose.awaitText("No sleep logged yet")
        compose.onNodeWithText("Reminders", substring = false).performScrollTo().performClick()
        compose.awaitText("Every day at 8:05 AM")
        compose.onAllNodesWithText("Every day", substring = false).assertCountEquals(2)
        compose.onNodeWithText("Every day at Time unavailable").assertExists()
        assertEquals("08:05", fmtClock(485.0))
        assertEquals("2026-06-22", dateOf("2026-06-22T23:30:00Z"))
    }

    @Test fun waterBarsFormatBothCompactAndWideAccessibilityDates() {
        var rows by mutableStateOf(listOf("2026-06-22" to 500.0))
        compose.renderScreen { WaterHistoryBars(rows, 2000.0, imperial = false, custom = false) }
        compose.onNodeWithContentDescription("22/06/2026: 500 ml").assertExists()
        compose.runOnIdle {
            rows = (0..33).map { java.time.LocalDate.parse("2026-05-20").plusDays(it.toLong()).toString() to 500.0 }
        }
        compose.onNodeWithContentDescription("22/06/2026: 500 ml").assertExists()
        compose.onNodeWithContentDescription("2026-06-22: 500 ml").assertDoesNotExist()
    }

    /** A long window opened on its oldest day, which looked like nothing had been logged. */
    @Test fun aLongWaterWindowOpensOnTheNewestDayWithItsColoursNamed() {
        val rows = (0..89).map { java.time.LocalDate.parse("2026-03-25").plusDays(it.toLong()).toString() to 500.0 }
        compose.renderScreen { WaterHistoryBars(rows, 2000.0, imperial = false, custom = false) }
        compose.onNodeWithContentDescription("22/06/2026: 500 ml").assertIsDisplayed()
        compose.onNodeWithContentDescription("25/03/2026: 500 ml").assertIsNotDisplayed()
        compose.onNodeWithText("Target reached").assertExists()
        compose.onNodeWithText("Below target").assertExists()
    }

    @Test fun intakeHeatmapFormatsItsAccessibleDayWithoutChangingTheDayKey() {
        val medication = Gson().fromJson("""{"id":"med-1","member_id":"mem-1","name":"Daily","active":true,"frequency":"daily","kind":"medication","reminder_times":["08:05"],"target_per_day":1,"doses_today":0}""", com.dossiermd.data.SupplementOut::class.java)
        val day = java.time.LocalDate.parse("2026-06-22")
        var picked: String? = null
        compose.renderScreen { IntakeHeatmap(medication, emptyList(), day, day, onDayTap = { picked = it }) }
        compose.onNodeWithContentDescription("22/06/2026 — 0 taken", substring = true).performClick()
        assertEquals("2026-06-22", picked)
    }

    @Test fun wearableSyncAndProgressAccessibilityFormatOriginalDates() {
        val measurement = Gson().fromJson("""{"id":"reading-1","member_id":"mem-1","metric_type":"weight","unit":"kg","value":70,"measured_at":"2026-06-22T23:30:00Z","source":"health_app"}""", com.dossiermd.data.MeasurementOut::class.java)
        val exercises = listOf(com.dossiermd.data.WorkoutExerciseDto(name = "Squat", sets = listOf(com.dossiermd.data.WorkoutSetDto(weight = 50.0, reps = 5))))
        val sessions = listOf(com.dossiermd.data.WorkoutSessionOut("old", "mem-1", "2026-05-22", exercises = exercises),
            com.dossiermd.data.WorkoutSessionOut("new", "mem-1", "2026-06-22", exercises = exercises))
        compose.renderScreen(heightDp = 1400) {
            androidx.compose.foundation.layout.Column {
                WearablesCard(listOf(measurement))
                ExerciseProgressCard(sessions)
            }
        }
        compose.onNodeWithText("Synced from your connected devices · last sync 23/06/2026").assertExists()
        compose.onNode(hasContentDescription("vs 22/05/2026", substring = true)).assertExists()
    }

    @Test fun busyDoseChangeFormatsTheDateWhileKeepingTheCapturedIsoDay() {
        var submitted: String? = null
        compose.renderScreen {
            // The host's keyed attempt stays in flight, so the dialog shows its locked, captured day.
            val write = rememberFormWrite("dose-change-format")
            DoseChangeDialog("2026-06-22", {}, { _, day ->
                submitted = day
                write.runKeyed(WriteSnapshot(WriteOwner(null, "user-1", FAMILY_ID, "mem-1", "episodes"), "{}",
                    "fictional-dose-change-key", System.currentTimeMillis()),
                    write = { kotlinx.coroutines.awaitCancellation() }, onSuccess = {})
            }, createWrite = write)
        }
        compose.onNode(hasText("Medication") and hasSetTextAction()).performTextInput("Example")
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText("Date of change: 22/06/2026")
        assertEquals("2026-06-22", submitted)
    }

    @Test fun nutrientBreakdownAnnouncesTheAccountDate() {
        val fake = FakeApi()
            .on("families/$FAMILY_ID/food-entries", """[{"id":"food-1","member_id":"mem-1","logged_on":"2026-06-22","meal":"snack","name":"Example","quantity":1,"serving_unit":"serving","source":"manual","nutrients":{"protein_g":1}}]""")
            .on("families/$FAMILY_ID/supplements", "[]")
            .on("families/$FAMILY_ID/nutrition-goal", """{"member_id":"mem-1"}""")
        api = fake
        val repo = fake.repository()
        compose.renderScreen { androidx.compose.foundation.layout.Column {
            NutrientsCard(repo, FAMILY_ID, "mem-1", "GB", "2026-06-22", "metric", view = "list", editable = false)
        } }
        compose.waitUntil(5000) { compose.onAllNodesWithContentDescription("Nutrient breakdown for 22/06/2026").fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithContentDescription("Nutrient breakdown for 22/06/2026").assertExists()
    }

    @Test fun explanationAboutFormatsItsOriginalCreationInstant() {
        val fixture = com.google.gson.JsonParser.parseString(requireNotNull(javaClass.classLoader?.getResource("record_explanations_v1.json")).readText()).asJsonObject
        val initial = Gson().fromJson(fixture["cases"].asJsonArray[0].asJsonObject["explanation"], com.dossiermd.data.ExplanationOut::class.java)
        val out = initial.copy(result = initial.result!!.copy(generated_at = "2026-06-22T23:30:00Z"))
        compose.renderScreen { androidx.compose.foundation.layout.Column(androidx.compose.ui.Modifier.verticalScroll(androidx.compose.foundation.rememberScrollState())) {
            ExplanationContent(out, false, false, mutableMapOf(), { _, _, _ -> }, { _, _, _ -> })
        } }
        compose.onNodeWithText("About this explanation").performScrollTo().performClick()
        compose.onNodeWithText("Created: 23/06/2026 05:15").performScrollTo().assertIsDisplayed()
    }

    @Test fun hereditaryAndRecordRowsFormatCivilDatesAndKeepTheirStoredKeys() {
        val risk = Gson().fromJson("""{"title":"Family condition","date_precision":"day","occurred_on":"2026-06-22"}""", com.dossiermd.data.HereditaryRiskOut::class.java)
        val original = Gson().fromJson("""{"id":"record-1","member_id":"mem-1","record_type":"condition","title":"Recorded condition","date_precision":"day","occurred_on":"2026-06-22","ended_on":"2026-06-23","occurred_on_approximate":true}""", com.dossiermd.data.RecordOut::class.java)
        var record by mutableStateOf(original)
        compose.renderScreen { androidx.compose.foundation.layout.Column {
            HereditaryRiskRow(risk)
            RecordRow(record, null)
        } }
        // The risk detail line carries the onset copy after the civil day.
        compose.onNodeWithText("22/06/2026 · Onset age unknown", substring = false).assertExists()
        compose.onNodeWithText("~22/06/2026 → 23/06/2026", substring = true).assertExists()
        compose.runOnIdle {
            DateFormatPrefs.apply(AccountFormatPreferences(country = "US", timezone = "Asia/Kathmandu"), DisplayRuntime("en-GB", "UTC"))
        }
        compose.onNodeWithText("06/22/2026 · Onset age unknown", substring = false).assertExists()
        compose.onNodeWithText("~06/22/2026 → 06/23/2026", substring = true).assertExists()
        compose.runOnIdle { record = original.copy(occurred_on = "bad", ended_on = null) }
        compose.onNodeWithText("~Date unavailable", substring = true).assertExists()
        assertEquals("2026-06-22", risk.occurred_on)
    }

    @Test fun personExerciseRecentRowUpdatesItsCivilDayOnTheMountedCard() {
        val sessions = listOf(com.dossiermd.data.WorkoutSessionOut("workout-1", "mem-1", "2026-06-22", duration_min = 30.0, title = "Workout"))
        compose.renderScreen { PersonExerciseCard(sessions, null, {}) }
        compose.onNodeWithText("22/06/2026", substring = true).assertExists()
        compose.runOnIdle {
            DateFormatPrefs.apply(AccountFormatPreferences(country = "US", timezone = "Asia/Kathmandu"), DisplayRuntime("en-GB", "UTC"))
        }
        compose.onNodeWithText("06/22/2026", substring = true).assertExists()
        compose.onNodeWithText("2026-06-22", substring = true).assertDoesNotExist()
        assertEquals("2026-06-22", sessions.single().performed_on)
    }

    @Test fun chartCaptionAndAccessibleAxisKeepTheOriginalInstantsAcrossMountedFormatChanges() {
        val points = listOf(
            com.dossiermd.data.MeasurementOut("first", "mem-1", "weight", "kg", "2026-06-22T23:30:00Z", 70.0),
            com.dossiermd.data.MeasurementOut("last", "mem-1", "weight", "kg", "2026-06-22T23:45:00Z", 71.0),
        )
        var summary by mutableStateOf(false)
        compose.renderScreen { androidx.compose.foundation.layout.Column {
            MeasurementChart(points, showControls = false, showSummary = summary)
        } }
        compose.onNodeWithText("23/06/2026 – 23/06/2026", substring = true).assertExists()
        compose.onNode(hasContentDescription("Date axis 23 Jun – 23 Jun.", substring = true)).assertExists()
        compose.runOnIdle {
            DateFormatPrefs.apply(AccountFormatPreferences(country = "US", timezone = "Asia/Kathmandu"), DisplayRuntime("en-GB", "UTC"))
            summary = true
        }
        compose.onNodeWithText("06/23/2026 – 06/23/2026 · range", substring = true).assertExists()
        compose.onNode(hasContentDescription("Date axis Jun 23 – Jun 23.", substring = true)).assertExists()
        assertEquals("2026-06-22T23:30:00Z", points.first().measured_at)
        assertEquals("2026-06-22", dateOf(points.first().measured_at))
    }

    @Test fun agpTicksAndAccessiblePeakUseTheClockStyleWithoutMovingSlots() {
        val profile = (0..47).map {
            val v = if (it == 16) 8.0 else 4.0
            AgpSlot(it, it * 30, (it + 1) * 30, 5, 5, v, v, v, v, v)
        }.map { if (it.slot == 16) it.copy(fromMinute = 485) else it }
        DateFormatPrefs.apply(AccountFormatPreferences(country = "US", timezone = "UTC"))
        compose.renderScreen { AgpChart(profile, "mmol/L") }
        for (tick in listOf("6:00 AM", "12:00 PM", "6:00 PM")) compose.onNodeWithText(tick).assertIsDisplayed()
        compose.onAllNodesWithText("12:00 AM").assertCountEquals(2)
        compose.onNode(hasContentDescription("highest around 8:05 AM.", substring = true)).assertExists()
        compose.runOnIdle { DateFormatPrefs.apply(AccountFormatPreferences(country = "GB", timezone = "UTC")) }
        for (tick in listOf("06:00", "12:00", "18:00")) compose.onNodeWithText(tick).assertIsDisplayed()
        compose.onAllNodesWithText("00:00").assertCountEquals(2)
        compose.onNode(hasContentDescription("highest around 08:05.", substring = true)).assertExists()
        assertEquals(listOf(0, 485), listOf(0, 16).map { profile[it].fromMinute })
    }
}
