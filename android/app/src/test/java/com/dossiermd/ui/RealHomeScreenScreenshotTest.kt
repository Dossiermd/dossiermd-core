package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.UsageOut
import com.dossiermd.ui.theme.ThemeMode
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The screens that take a `MainViewModel` — Today (route `home`) first among them.
 *
 * The first real-screen suite could not reach any of these: `MainViewModel(app)` casts the
 * Application to `DossierMDApp`, and the real one's `onCreate` schedules WorkManager, which is
 * exactly what a plain-`Application` Robolectric config exists to avoid. [realApp] resolves it
 * without touching `main/` — see its note — so Today, Measurements and the person detail are drawn
 * here by the same code the app runs, over the same fake API the other suites use.
 *
 * As in the sibling suites, every recorded date is a literal: a golden derived from the clock
 * re-records itself daily and would fail CI's `verifyRoborazziDebug` the next morning. Today is
 * handed a fixed day, so its "coming up" events are fixed too.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RealHomeScreenScreenshotTest {

    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule
    val compose = createComposeRule()

    private lateinit var api: FakeApi
    private var repo: com.dossiermd.data.DossierMDRepository? = null
    private var previousZone: String? = null

    @Before
    fun setUp() {
        previousZone = DateFormatPrefs.timeZone
        DateFormatPrefs.timeZone = "UTC"
        ActivePerson.memberId = null
        api = FakeApi()
    }

    @After
    fun tearDown() {
        api.stop()
        // Today reads the person's card preferences from the session store; leave it clean.
        repo?.let { compose.clearSessionStore(it.tokens) }
        DateFormatPrefs.timeZone = previousZone
    }

    // -----------------------------------------------------------------------------------
    // Fixtures
    // -----------------------------------------------------------------------------------

    private val members = """
        [
          {"id":"mem-1","display_name":"Robert Ellison","relationship_label":"Self",
           "is_self":true,"user_id":"user-1","sex":"male","birth_date":"1974-06-11",
           "blood_type":"O+"},
          {"id":"mem-2","display_name":"Maja Łukasiewicz","relationship_label":"Partner",
           "is_self":false,"sex":"female","birth_date":"1976-01-23",
           "linked_unit_name":"Maja's records"},
          {"id":"mem-3","display_name":"Ada Çetin-Ellison","relationship_label":"Daughter",
           "is_self":false,"sex":"female","birth_date":"2016-09-02"}
        ]
    """.trimIndent()

    /** A three-seat unit, so the household rail and the People surfaces stay visible (the solo
     *  declutter hides them for a one-person unit). */
    private val usage = UsageOut(members_used = 3, member_seats = 6, users_used = 2, user_seats = 4)

    /** Robert's last three blood-pressure readings: enough for the household check to summarise,
     *  and elevated, so Today's "Worth a look" card carries them. Served only to the blood-pressure
     *  query — the day's other reads (steps, water, glucose) get their own answers. */
    private val bpReadings = """[
          {"id":"bp1","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-05T08:00:00Z","value":132,"value2":85},
          {"id":"bp2","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-06T08:00:00Z","value":128,"value2":82},
          {"id":"bp3","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-07T08:00:00Z","value":124,"value2":79}
        ]"""

    private fun todayFixtures(bp: String = bpReadings) {
        api.on("families/$FAMILY_ID/members", members)
        api.on("families/$FAMILY_ID/measurements", "[]")
        api.onQuery("families/$FAMILY_ID/measurements", mapOf("metric_type" to "blood_pressure"), canonicalReadingsJson(bp))
        api.on("families/$FAMILY_ID/nutrition-goal", """{"member_id":"mem-1"}""")
        api.on("families/$FAMILY_ID/cycle-preference", """{"member_id":"mem-1"}""")
        // The BP card's "target 90–120" and band are the summary's delivered policy.
        api.onSummaryPolicies(FAMILY_ID) { _, metric -> testGeneralRange(metric) }
    }

    private fun renderToday(theme: ThemeMode = ThemeMode.LIGHT, heightDp: Int = 1300) {
        val session = testSession(usage = usage)
        val vm = compose.loggedInTestViewModel(api.repository().also { repo = it }, session)
        compose.renderScreen(theme = theme, heightDp = heightDp) {
            TodayScreen(
                vm, session, java.time.LocalDate.of(2026, 9, 7),
                onOpen = {}, onQuickLog = { _, _ -> }, onLogReading = {},
            )
        }
    }

    // -----------------------------------------------------------------------------------
    // Today — the tab the user lands on: household rail, the household check, the day
    // -----------------------------------------------------------------------------------

    @Test
    fun `home renders the rail, the stat grid and the day's reminders`() {
        todayFixtures()
        api.on(
            "families/$FAMILY_ID/events",
            """
            [
              {"id":"e-1","member_id":"mem-1","event_type":"measurement",
               "scheduled_for":"2026-09-08","status":"scheduled","title":"Blood pressure check"},
              {"id":"e-2","member_id":"mem-3","event_type":"appointment",
               "scheduled_for":"2026-02-15","status":"scheduled","title":"Dental check-up"},
              {"id":"e-3","member_id":"mem-2","event_type":"appointment",
               "scheduled_for":"2026-01-30","status":"completed","completed_on":"2026-01-30",
               "title":"Annual review"}
            ]
            """.trimIndent(),
        )

        renderToday()
        compose.awaitText("124/79")
        // The household check is its own read, independent of the day's cards; wait for its resolved
        // attribution rather than capturing "Checking household blood pressure…".
        compose.awaitText("Robert · 3 of 3 outside your range")
        compose.awaitText("Blood pressure check")
        compose.awaitText("target 90–120")
        compose.capture("screen-home")

        // "Today" for every unit; the date rides above it.
        compose.shows("Today")
        compose.shows(fmtDayHeading("2026-09-07"))
        compose.onNodeWithText("Ellison household", substring = false).assertDoesNotExist()
        // The household rail — everyone in the unit, with a dot for anyone with something overdue.
        compose.shows("Maja")
        compose.shows("Ada")
        // The household check's featured reading, from the raw readings.
        compose.shows("124/79")
        // Deliberately not an ASCII household. The bundled faces shipped as the latin-only cut
        // for a while and no golden noticed, because every fixture name was ASCII — so the one
        // screen where a name is drawn largest carries a Polish and a Turkish one. This
        // assertion pins the fixture; screen-home.png is what proves the glyphs actually drew
        // rather than falling back mid-word.
    }

    @Test
    fun `home phone has four populated metrics and evidence based signal`() {
        todayFixtures(
            bp = """[
              {"id":"bp1","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-05T08:00:00Z","value":132,"value2":85},
              {"id":"bp2","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-06T08:00:00Z","value":138,"value2":86},
              {"id":"bp3","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-07T08:00:00Z","value":142,"value2":88}
            ]""",
        )
        api.onQuery("families/$FAMILY_ID/measurements", mapOf("metric_type" to "steps"), canonicalReadingsJson("""[
          {"id":"st1","member_id":"mem-1","metric_type":"steps","unit":"steps","measured_at":"2026-09-06T18:00:00Z","value":8120},
          {"id":"st2","member_id":"mem-1","metric_type":"steps","unit":"steps","measured_at":"2026-09-07T09:00:00Z","value":4180}
        ]"""))
        // The steps tile (today 4,180) and the household check's "elevated" read the summary.
        api.onSummaryPolicies(FAMILY_ID, totals = testStepsTotals(listOf(8120.0, 4180.0))) { _, metric ->
            if (metric == "blood_pressure") testGeneralBpRange() else null
        }
        api.on("families/$FAMILY_ID/sleep-entries", """[
          {"id":"sleep1","member_id":"mem-1","night_of":"2026-09-05","duration_basis":"reported","duration_min":420},
          {"id":"sleep2","member_id":"mem-1","night_of":"2026-09-06","duration_basis":"reported","duration_min":396},
          {"id":"sleep3","member_id":"mem-1","night_of":"2026-09-07","duration_basis":"reported","duration_min":408}
        ]""")
        api.on("families/$FAMILY_ID/events", """[{"id":"e1","member_id":"mem-1","event_type":"appointment","scheduled_for":"2026-09-12","status":"scheduled","title":"Cardiology follow-up","location":"Dr Aline Vasquez, 10:30"}]""")
        api.on("families/$FAMILY_ID/supplements", """[{"id":"med1","member_id":"mem-1","name":"Example medication","kind":"medication","active":true,"frequency":"thrice_daily","target_per_day":3,"doses_today":1}]""")
        renderToday(heightDp = 892)
        compose.awaitText("142/88")
        // Home's weight / resting-HR / sleep-average / steps grid is gone with the dashboard; Today's
        // day so far carries last night and today's steps, and Trends carries every series.
        compose.awaitText(fmtDuration(408.0))
        compose.awaitText("4,180")
        compose.awaitText("Example medication")
        compose.awaitText("Robert · 3 of 3 outside your range")
        compose.capture("screen-home-phone-populated")
    }

    @Test
    fun `home in dark`() {
        todayFixtures()
        api.on(
            "families/$FAMILY_ID/events",
            """
            [
              {"id":"e-1","member_id":"mem-1","event_type":"measurement",
               "scheduled_for":"2026-09-08","status":"scheduled","title":"Blood pressure check"}
            ]
            """.trimIndent(),
        )

        renderToday(theme = ThemeMode.DARK)
        compose.awaitText("124/79")
        compose.awaitText("Robert · 3 of 3 outside your range")
        compose.awaitText("Blood pressure check")
        compose.awaitText("target 90–120")
        compose.capture("screen-home-dark")
        compose.shows("Today")
    }

    // -----------------------------------------------------------------------------------
    // Measurements — the chart screen: sparkline row, metric picker, reference band, readings
    // -----------------------------------------------------------------------------------

    @Test
    fun `measurements screen charts a series with its reference band`() {
        api.on("families/$FAMILY_ID/members", members)
        api.on("families/$FAMILY_ID/measurements", canonicalReadingsJson(readings))
        // No per-person override, so the band is the general reference the summary delivers.
        val rows = com.google.gson.Gson().fromJson(readings, Array<com.dossiermd.data.MeasurementOut>::class.java).toList()
        api.onSummaryPolicies(FAMILY_ID, readings = rows) { _, metric -> if (metric == "blood_pressure") testGeneralBpRange() else null }
        val vm = testViewModel(api.repository())

        compose.renderScreen(heightDp = 1500) {
            MeasurementsScreen(
                vm,
                testSession(usage = usage),
                preselectMemberId = "mem-1",
                preselectMetric = "blood_pressure",
                onLogReading = { _, _, _ -> },
                // The screen's clock is the fixture's last day. The page auto-fits its window to
                // the series' newest reading (sparse-series rules): on the real clock
                // these February readings are months old, so the window widened to a year — a new
                // query, which replaced the 90-day header this test was about to tap.
                currentDay = FIXTURE_DAY,
                currentTimeMillis = FIXTURE_NOW,
            )
        }
        // Wait on a READING, not on the metric picker: the picker offers every standard metric
        // before a single byte has landed, so "Blood pressure" is chrome, not data.
        compose.awaitText("124/79")
        // Let the series' all-time probe answer first: it is what may auto-fit the window, and a
        // fitted window is a new query that replaces the header this test taps next.
        compose.waitUntil(timeoutMillis = 20_000) {
            api.requestUrls.any { "metric_type=blood_pressure" in it && "limit=50" in it && "start=" !in it }
        }
        compose.waitForIdle()

        // The page opens on 90 days, which routes the chart to the hourly rollup. Fourteen days
        // is the reading-level grain (ui/Rollup.kt `RAW_MAX_DAYS`), and the chart anchors its
        // window on the LATEST READING rather than on today — so this draws the fixture's own
        // fortnight and keeps drawing it next year.
        compose.onNodeWithContentDescription("Time range, 90 days. Change").performScrollTo().performClick()
        compose.onNodeWithText("14 days", substring = false).performClick()
        // A range change commits a new atomic query and deliberately clears the prior snapshot.
        // Wait through that loading boundary so the capture cannot preserve the old query or catch
        // the replacement query skeleton while OkHttp is still delivering its response.
        compose.waitUntil(timeoutMillis = 20_000) { compose.countOf("124/79") == 0 }
        compose.awaitText("124/79")
        compose.awaitMeasurementDetail()
        // The hero and each of the four recent rows are judged by a summary read of their own; a row
        // whose read has not landed has no chip (it shows the open chevron instead), and a slow CI
        // runner captured exactly that. All five readings in this fixture sit above the range.
        compose.waitUntil(timeoutMillis = 20_000) { compose.countOf("Above your range") >= 5 }
        compose.capture("screen-measurements")

        // The metric is the page's title; there is no "Track" header any more.
        compose.shows("Blood pressure")
        // The resolved reference band (no per-person override here, so the built-in default).
        compose.shows("Target")
        compose.shows("Log blood pressure")
    }

    /** One person's readings across four metrics, so the sparkline row has something to draw and
     *  the metric picker has real series behind it. */
    /** The day of [readings]' newest entry — the Measurements screen's clock in its test. */
    private val FIXTURE_DAY = java.time.LocalDate.of(2026, 2, 16)
    private val FIXTURE_NOW = java.time.Instant.parse("2026-02-16T12:00:00Z").toEpochMilli()

    private val readings = """
        [
          {"id":"m-1","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg",
           "measured_at":"2026-02-04T07:40:00+00:00","value":138.0,"value2":88.0,"source":"manual"},
          {"id":"m-2","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg",
           "measured_at":"2026-02-06T07:35:00+00:00","value":136.0,"value2":87.0,"source":"manual"},
          {"id":"m-3","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg",
           "measured_at":"2026-02-08T07:52:00+00:00","value":134.0,"value2":86.0,"source":"manual"},
          {"id":"m-4","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg",
           "measured_at":"2026-02-10T07:44:00+00:00","value":133.0,"value2":85.0,"source":"manual"},
          {"id":"m-5","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg",
           "measured_at":"2026-02-12T07:38:00+00:00","value":131.0,"value2":84.0,"source":"manual"},
          {"id":"m-6","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg",
           "measured_at":"2026-02-14T07:41:00+00:00","value":129.0,"value2":83.0,"source":"manual"},
          {"id":"m-7","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg",
           "measured_at":"2026-02-16T07:36:00+00:00","value":124.0,"value2":79.0,"source":"manual"},
          {"id":"m-8","member_id":"mem-1","metric_type":"weight","unit":"kg",
           "measured_at":"2026-02-04T07:10:00+00:00","value":84.6,"source":"manual"},
          {"id":"m-9","member_id":"mem-1","metric_type":"weight","unit":"kg",
           "measured_at":"2026-02-10T07:12:00+00:00","value":84.1,"source":"manual"},
          {"id":"m-10","member_id":"mem-1","metric_type":"weight","unit":"kg",
           "measured_at":"2026-02-16T07:08:00+00:00","value":83.4,"source":"manual"},
          {"id":"m-11","member_id":"mem-1","metric_type":"resting_heart_rate","unit":"bpm",
           "measured_at":"2026-02-12T06:55:00+00:00","value":58.0,"source":"manual"},
          {"id":"m-12","member_id":"mem-1","metric_type":"resting_heart_rate","unit":"bpm",
           "measured_at":"2026-02-16T06:58:00+00:00","value":56.0,"source":"manual"}
        ]
    """.trimIndent()


    // -----------------------------------------------------------------------------------
    // Documents — the LazyScreenColumn scaffold: filter chips over a long list
    // -----------------------------------------------------------------------------------

    /** Every list field is written out explicitly: Gson ignores Kotlin default values, so an
     *  omitted `tags` arrives as null and the folder-chip `flatMap` throws. The real server always
     *  sends them.
     *
     *  The only capture on the lazy scaffold, which keeps its header fixed and scrolls the rows
     *  beneath it — a different frame from every `ScreenColumn` screen here. */
    @Test
    fun `documents screen renders collections and filed documents`() {
        api.on("families/$FAMILY_ID/members", members)
        api.on(
            "families/$FAMILY_ID/records",
            """
            [
              {"id":"r-1","member_id":"mem-1","record_type":"condition",
               "occurred_on":"2021-04-08","title":"Type 2 diabetes"}
            ]
            """.trimIndent(),
        )
        api.on(
            "families/$FAMILY_ID/collections",
            """
            [
              {"id":"c-1","member_id":"mem-1","name":"Chest CT — Feb 2026",
               "document_type":"imaging","collection_date":"2026-02-03","document_count":184,
               "size_bytes":74152448,"created_at":"2026-02-04T10:20:00","linked_record_ids":[]}
            ]
            """.trimIndent(),
        )
        api.on(
            "families/$FAMILY_ID/documents",
            """
            [
              {"id":"d-1","member_id":"mem-1","filename":"lipid-panel-feb-2026.pdf",
               "content_type":"application/pdf","size_bytes":184320,"document_type":"lab_report",
               "document_date":"2026-02-14","parse_status":"parsed","extracted_count":6,
               "created_at":"2026-02-14T18:02:00","linked_record_ids":["r-1"],
               "tags":["Bloods"]},
              {"id":"d-2","member_id":"mem-1","filename":"discharge-summary.pdf",
               "content_type":"application/pdf","size_bytes":92160,"document_type":"letter",
               "document_date":"2026-01-29","created_at":"2026-01-30T09:14:00",
               "linked_record_ids":[],"tags":["Hospital"]},
              {"id":"d-3","member_id":"mem-3","filename":"vaccination-record.jpg",
               "content_type":"image/jpeg","size_bytes":1245184,"document_type":"other",
               "document_date":"2025-11-21","created_at":"2025-11-21T16:40:00",
               "linked_record_ids":[],"tags":[]}
            ]
            """.trimIndent(),
        )
        val vm = testViewModel(api.repository())

        compose.renderScreen(heightDp = 1500) {
            DocumentsScreen(vm, testSession(usage = usage), onOpenCollection = {})
        }
        compose.awaitText("Lipid panel feb 2026")
        compose.awaitText("Chest CT — Feb 2026")
        compose.awaitText("187 files across 2 people")
        compose.awaitText("Robert")
        compose.waitForIdle()
        compose.capture("screen-documents")

        compose.shows("Documents")
        compose.shows("Chest CT — Feb 2026")
        compose.shows("Lipid panel feb 2026")
        // Advanced filters remain reachable without occupying the reference's first fold.
        compose.onNodeWithContentDescription("Document filters and actions").performClick()
        // The year filter is built from the documents that came back, not from a fixed list.
        compose.shows("2026")
    }

    // -----------------------------------------------------------------------------------
    // Person — the profile hero over one person's whole record
    // -----------------------------------------------------------------------------------

    @Test
    fun `person screen renders the profile hero and the record sections`() {
        api.on("families/$FAMILY_ID/members", members)
        api.on(
            "families/$FAMILY_ID/members/mem-1",
            """
            {"id":"mem-1","display_name":"Robert Ellison","relationship_label":"Self",
             "is_self":true,"user_id":"user-1","sex":"male","birth_date":"1974-06-11",
             "blood_type":"O+"}
            """.trimIndent(),
        )
        api.on(
            "families/$FAMILY_ID/records",
            """
            [
              {"id":"r-1","member_id":"mem-1","record_type":"condition",
               "occurred_on":"2021-04-08","title":"Type 2 diabetes",
               "body":"Diet and metformin controlled."},
              {"id":"r-2","member_id":"mem-1","record_type":"allergy",
               "occurred_on":"2009-03-19","title":"Penicillin","body":"Rash."},
              {"id":"r-3","member_id":"mem-1","record_type":"procedure",
               "occurred_on":"2018-11-02","title":"Appendicectomy"}
            ]
            """.trimIndent(),
        )
        api.on("families/$FAMILY_ID/measurements", canonicalReadingsJson(readings))
        // The tiles' range status is the summary's delivered policy (the general reference).
        api.onSummaryPolicies(FAMILY_ID) { _, metric -> testGeneralRange(metric) }
        val vm = testViewModel(api.repository())

        compose.renderScreen(heightDp = 1400) {
            PersonScreen(vm, testSession(usage = usage), memberId = "mem-1", onBack = {})
        }
        compose.awaitText("124/79  mmHg")
        // The tiles and the Measurements card rank their readings only once the summary's delivered policy
        // lands; until then they read "unavailable", which the capture must not bake in.
        compose.waitUntilShowing(20_000) {
            compose.countOf("Targets unavailable") == 0 && compose.countOf("Measurement summary unavailable") == 0 &&
                compose.countOf("Above your range ·") > 0 // the Snapshot tile reads the policy on its own read
        }
        compose.capture("screen-person")

        compose.shows("Robert Ellison")
    }
}
