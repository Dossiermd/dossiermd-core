package com.dossiermd.ui

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isSelectable
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.MemberDto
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
 * The redesign's tracker and record screens, rendered from the wire.
 *
 * These are the screens a `DossierMDRepository` is enough to draw — the other half of the app takes
 * a `MainViewModel` and is captured in [RealHomeScreenScreenshotTest].
 *
 * The tracker captures carry **the shell's own header chrome**: the person switcher. It is not
 * declared by any screen — `AppRoot` puts it in the composition local that `ScreenColumn` reads,
 * keyed on the route — so a capture that omitted it would be showing a header the app never
 * renders. `renderScreen` fills the same slot the same way. (None of these screens is a hub, so
 * the shell gives them no row of sub-views; the Track pill row that every one used to carry is gone.)
 *
 * **Fixture dates are literals; only an age is relative.** A golden derived from `LocalDate.now()`
 * re-records itself daily and would fail CI's `verifyRoborazziDebug` the following morning. So every
 * recorded date here is fixed and safely in the past, and the one thing that must stay true forever
 * — an adult being inside a screening programme's age band — is expressed as an offset from today.
 * Where a screen defaults to a rolling window (Sleep opens on 30 days), the test presses **All**
 * rather than dating the fixture forward.
 *
 * **Some frames are taller than a phone.** Roborazzi captures the composed frame, not a scroll,
 * and these screens are one long `verticalScroll` column — at 900dp a capture of Assessments is its
 * mood card and nothing else. The height is raised to whatever shows the screen's actual subject;
 * the width stays at the drawings' 412dp, which is what the layout decisions key on.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
// DossierMDApp.onCreate builds the DI graph and WorkManager; neither is initialised here.
@Config(sdk = [36], application = android.app.Application::class)
class RealTrackScreenScreenshotTest {

    @get:Rule
    val compose = createComposeRule()

    private lateinit var api: FakeApi

    @Before
    fun setUp() {
        // ActivePerson is a process-wide object; a previous test's person must not leak in.
        ActivePerson.memberId = null
        api = FakeApi()
    }

    @After
    fun tearDown() {
        api.stop()
    }

    // -----------------------------------------------------------------------------------
    // Fixtures
    // -----------------------------------------------------------------------------------

    /** Fifty-two: inside every adult screening programme's age band, and it stays fifty-two. */
    private val adultDob: String = java.time.LocalDate.now().minusYears(52).minusMonths(3).toString()

    /** The growth child's date of birth is a LITERAL — every point on a growth chart is plotted at
     *  an age in months, so a fixed birth date and fixed readings put the curve in the same place
     *  forever. A relative one would slide the whole series left every day. */
    private val babyDob = "2022-03-08"

    private val members = """
        [
          {"id":"mem-1","display_name":"Robert Ellison","relationship_label":"Self",
           "is_self":true,"user_id":"user-1","sex":"male","birth_date":"$adultDob"},
          {"id":"mem-2","display_name":"Maja Łukasiewicz","relationship_label":"Partner",
           "is_self":false,"sex":"female","birth_date":"$adultDob"},
          {"id":"mem-3","display_name":"Ada Ellison","relationship_label":"Daughter",
           "is_self":false,"sex":"female","birth_date":"$babyDob"}
        ]
    """.trimIndent()

    /** The same roster as Kotlin, for the person chip (which takes the list, not the API). */
    private val memberDtos = listOf(
        MemberDto(id = "mem-1", display_name = "Robert Ellison", relationship_label = "Self", is_self = true),
        MemberDto(id = "mem-2", display_name = "Maja Łukasiewicz", relationship_label = "Partner"),
        MemberDto(id = "mem-3", display_name = "Ada Ellison", relationship_label = "Daughter"),
    )

    private val sleepEntries = """
            [
              {"id":"sl-1","member_id":"mem-1","night_of":"2026-02-16","source":"device","duration_basis":"device",
               "sleep_start":"2026-02-15T23:12:00+00:00","sleep_end":"2026-02-16T07:04:00+00:00",
               "duration_min":448,"quality":4,"awakenings":1,"latency_min":14,
               "journal":"Cool room, no screens after ten.",
               "stages":[
                 {"stage":"light","start":"2026-02-15T23:12:00Z","end":"2026-02-16T00:00:00Z"},
                 {"stage":"deep","start":"2026-02-16T00:00:00Z","end":"2026-02-16T02:00:00Z"},
                 {"stage":"rem","start":"2026-02-16T02:00:00Z","end":"2026-02-16T03:00:00Z"},
                 {"stage":"awake","start":"2026-02-16T03:00:00Z","end":"2026-02-16T03:10:00Z"},
                 {"stage":"light","start":"2026-02-16T03:10:00Z","end":"2026-02-16T07:04:00Z"}
               ]},
              {"id":"sl-2","member_id":"mem-1","night_of":"2026-02-15","source":"manual","duration_basis":"reported",
               "sleep_start":"2026-02-14T23:58:00+00:00","sleep_end":"2026-02-15T06:31:00+00:00",
               "duration_min":393,"quality":3,"awakenings":2,"latency_min":26,
               "journal":"Late film. Woke twice."},
              {"id":"sl-3","member_id":"mem-1","night_of":"2026-02-14","source":"device","duration_basis":"device",
               "sleep_start":"2026-02-13T22:47:00+00:00","sleep_end":"2026-02-14T06:58:00+00:00",
               "duration_min":491,"quality":5,"awakenings":0,"latency_min":9,
               "journal":"Best night in a while."},
              {"id":"sl-4","member_id":"mem-1","night_of":"2026-02-13","source":"manual","duration_basis":"reported",
               "sleep_start":"2026-02-12T23:35:00+00:00","sleep_end":"2026-02-13T06:12:00+00:00",
               "duration_min":397,"quality":3,"awakenings":1,"latency_min":18},
              {"id":"sl-5","member_id":"mem-1","night_of":"2026-02-12","source":"device","duration_basis":"device",
               "sleep_start":"2026-02-11T23:05:00+00:00","sleep_end":"2026-02-12T07:20:00+00:00",
               "duration_min":495,"quality":4,"awakenings":1,"latency_min":11}
            ]
            """.trimIndent()

    // -----------------------------------------------------------------------------------
    // Sleep — a Trends tracker with the shell's chrome, a trend chart and a night list
    // -----------------------------------------------------------------------------------

    @Test
    fun `sleep screen renders the hub header, the summary and the nights`() {
        api.on("families/$FAMILY_ID/members", members)
        api.on("families/$FAMILY_ID/sleep-entries", sleepEntries)
        val repo = api.repository()

        compose.renderScreen(
            heightDp = 900,
            trailing = { PersonChip(repo, FAMILY_ID, memberDtos, selectedId = "mem-1") },
        ) {
            SleepScreen(repo, testSession(), preselectMemberId = "mem-1")
        }
        compose.awaitText("Best night in a while")

        // The page opens on a rolling 30 days, which no fixed fixture can sit inside forever.
        // Choosing All time is what the user would do, and it makes the summary/trend/schedule cards
        // read the same five nights the list is already showing. The window is the overview card's
        // own menu now, not a row of chips in the header.
        chooseAllTime()
        compose.awaitText("Best night in a while")
        compose.capture("screen-sleep")

        compose.shows("Sleep")
        // The shell's header chrome, which no screen declares.
        compose.onNodeWithText("Measurements", substring = false).assertDoesNotExist()
        compose.onNodeWithText("All entries", substring = false).assertDoesNotExist()
        compose.shows("Robert") // the person chip
        compose.shows("Best night in a while")
        compose.onNodeWithText("Quality", substring = false).performScrollTo().performClick()
        compose.shows("3.8/5")
        compose.onNodeWithText("Detailed trends", substring = false).performScrollTo().performClick()
        compose.shows("Trend")
        compose.shows("Summary")
    }


    // -----------------------------------------------------------------------------------
    // One night, opened — the detail sheet over the screen that owns it
    // -----------------------------------------------------------------------------------

    /** The selected night is a screen within Trends, preserving the shell and back navigation. */
    @Test
    fun `sleep night detail opens as a destination`() {
        api.on("families/$FAMILY_ID/members", members)
        api.on("families/$FAMILY_ID/sleep-entries", sleepEntries)
        val repo = api.repository()

        compose.renderScreen(heightDp = 900) {
            SleepScreen(repo, testSession(), preselectMemberId = "mem-1")
        }
        compose.awaitText("Best night in a while")

        compose.onNodeWithText("Cool room, no screens after ten.", substring = true).performScrollTo().performClick()
        compose.waitForIdle()
        compose.capture("screen-sleep-night")
        compose.shows("Stages")
        compose.shows("Overnight")

        // Everything in the sheet is the night's own — the times it recorded, not the window
        // average the schedule card shows.
        compose.shows("In bed")
        compose.shows("Sleep efficiency")
        compose.shows("Cool room, no screens after ten.")
    }

    @Test
    fun `sleep summary dark phone`() {
        sleepVariant("screen-sleep-dark", ThemeMode.DARK, 1f)
    }

    @Test
    fun `sleep summary large text phone`() {
        sleepVariant("screen-sleep-large-text", ThemeMode.LIGHT, 2f)
    }

    private fun sleepVariant(name: String, theme: ThemeMode, fontScale: Float) {
        api.on("families/$FAMILY_ID/members", members)
        api.on("families/$FAMILY_ID/sleep-entries", sleepEntries)
        val repo = api.repository()
        compose.renderScreen(heightDp = 900, theme = theme, fontScale = fontScale) {
            SleepScreen(repo, testSession(), preselectMemberId = "mem-1")
        }
        compose.awaitText("Best night in a while")
        chooseAllTime()
        // The primary action sits under the overview card now, not in the header.
        compose.onNodeWithText("Log sleep", substring = false).performScrollTo().assertIsDisplayed().assertIsEnabled()
        compose.capture("$name-log-action")
        // The window is the overview card's own menu, where the header's chips used to be.
        compose.onNodeWithContentDescription("Time range, All time. Change").performScrollTo().assertIsDisplayed()
        compose.capture(name)
    }

    /** Open the overview card's range menu and pick All time, then wait for the window to move. */
    private fun chooseAllTime() {
        compose.onNodeWithContentDescription("Time range, 30 days. Change").performScrollTo().performClick()
        compose.onNodeWithText("All time", substring = false).performClick()
        compose.waitUntil(10_000) {
            compose.onAllNodesWithContentDescription("Time range, All time. Change").fetchSemanticsNodes().isNotEmpty()
        }
    }

    // -----------------------------------------------------------------------------------
    // Growth — the percentile chart, drawn against a curated WHO/CDC subset
    // -----------------------------------------------------------------------------------

    @Test
    fun `growth screen plots a child against the percentile bands`() {
        api.on("families/$FAMILY_ID/members", members)
        api.onReadings(
            FAMILY_ID,
            """
            [
              {"id":"g-1","member_id":"mem-3","metric_type":"weight","unit":"kg",
               "measured_at":"2022-04-12T09:00:00+00:00","value":4.1,"source":"manual"},
              {"id":"g-2","member_id":"mem-3","metric_type":"weight","unit":"kg",
               "measured_at":"2022-07-08T09:00:00+00:00","value":6.4,"source":"manual"},
              {"id":"g-3","member_id":"mem-3","metric_type":"weight","unit":"kg",
               "measured_at":"2022-11-14T09:00:00+00:00","value":8.2,"source":"manual"},
              {"id":"g-4","member_id":"mem-3","metric_type":"weight","unit":"kg",
               "measured_at":"2023-03-10T09:00:00+00:00","value":9.3,"source":"manual"},
              {"id":"g-5","member_id":"mem-3","metric_type":"weight","unit":"kg",
               "measured_at":"2023-09-19T09:00:00+00:00","value":10.6,"source":"manual"},
              {"id":"g-6","member_id":"mem-3","metric_type":"weight","unit":"kg",
               "measured_at":"2024-03-11T09:00:00+00:00","value":11.8,"source":"manual"},
              {"id":"g-7","member_id":"mem-3","metric_type":"height","unit":"cm",
               "measured_at":"2022-04-12T09:00:00+00:00","value":54.0,"source":"manual"},
              {"id":"g-8","member_id":"mem-3","metric_type":"height","unit":"cm",
               "measured_at":"2022-07-08T09:00:00+00:00","value":62.5,"source":"manual"},
              {"id":"g-9","member_id":"mem-3","metric_type":"height","unit":"cm",
               "measured_at":"2022-11-14T09:00:00+00:00","value":69.8,"source":"manual"},
              {"id":"g-10","member_id":"mem-3","metric_type":"height","unit":"cm",
               "measured_at":"2023-03-10T09:00:00+00:00","value":74.1,"source":"manual"},
              {"id":"g-11","member_id":"mem-3","metric_type":"height","unit":"cm",
               "measured_at":"2023-09-19T09:00:00+00:00","value":80.2,"source":"manual"},
              {"id":"g-12","member_id":"mem-3","metric_type":"height","unit":"cm",
               "measured_at":"2024-03-11T09:00:00+00:00","value":85.6,"source":"manual"},
              {"id":"g-13","member_id":"mem-3","metric_type":"head_circumference","unit":"cm",
               "measured_at":"2022-04-12T09:00:00+00:00","value":37.2,"source":"manual"},
              {"id":"g-14","member_id":"mem-3","metric_type":"head_circumference","unit":"cm",
               "measured_at":"2022-11-14T09:00:00+00:00","value":44.1,"source":"manual"},
              {"id":"g-15","member_id":"mem-3","metric_type":"head_circumference","unit":"cm",
               "measured_at":"2023-09-19T09:00:00+00:00","value":46.8,"source":"manual"}
            ]
            """.trimIndent(),
        )
        val repo = api.repository()

        compose.renderScreen(heightDp = 1200) {
            GrowthScreen(repo, testSession(), preselectMemberId = "mem-3")
        }
        compose.awaitText("11.8 kg")
        compose.capture("screen-growth")

        compose.shows("Growth charts")
        compose.shows("Weight-for-age · WHO")
        // The latest point's percentile, computed on device against the reference table.
        compose.shows("percentile")
        // The redesign selects one metric rather than stacking every chart.
        compose.onNodeWithText("Height", substring = false).performClick()
        compose.shows("Length/height-for-age · WHO")
        compose.shows("85.6 cm")
    }

    // -----------------------------------------------------------------------------------
    // Screening — the state machine that drives the StatusTag-style tones
    // -----------------------------------------------------------------------------------

    @Test
    fun `screening screen renders a plan with done, due and overdue states`() {
        api.on("families/$FAMILY_ID/members", members)
        api.on(
            "families/$FAMILY_ID/events",
            """
            [
              {"id":"ev-1","member_id":"mem-1","event_type":"screening",
               "scheduled_for":"2021-06-14","status":"completed","completed_on":"2021-06-14",
               "title":"Bowel cancer screening (FIT)","screening_key":"bowel_screening"},
              {"id":"ev-2","member_id":"mem-1","event_type":"screening",
               "scheduled_for":"2023-09-02","status":"completed","completed_on":"2023-09-02",
               "title":"Bowel cancer screening (FIT)","screening_key":"bowel_screening"},
              {"id":"ev-3","member_id":"mem-1","event_type":"screening",
               "scheduled_for":"2024-11-19","status":"completed","completed_on":"2024-11-19",
               "title":"Abdominal aortic aneurysm scan","screening_key":"aaa_screen"}
            ]
            """.trimIndent(),
        )
        val repo = api.repository()

        compose.renderScreen(heightDp = 1200) {
            ScreeningScreen(repo, testSession(), preselectMemberId = "mem-1")
        }
        compose.awaitText("Bowel cancer screening")
        compose.capture("screen-screening")

        compose.shows("Screening")
        // The section label: drawn in capitals, announced as written.
        compose.shows("Due")
        compose.shows("Bowel cancer screening")
        // The recorded takes drive the state, and the interval drives the next date.
        compose.shows("Last")
    }


    @Test
    fun `screening stays readable and actionable in dark mode at double text`() {
        api.on("families/" + FAMILY_ID + "/members", members)
        api.on(
            "families/" + FAMILY_ID + "/events",
            """
            [
              {"id":"ev-1","member_id":"mem-1","event_type":"screening",
               "scheduled_for":"2021-06-14","status":"completed","completed_on":"2021-06-14",
               "title":"Bowel cancer screening (FIT)","screening_key":"bowel_screening"},
              {"id":"ev-2","member_id":"mem-1","event_type":"screening",
               "scheduled_for":"2023-09-02","status":"completed","completed_on":"2023-09-02",
               "title":"Bowel cancer screening (FIT)","screening_key":"bowel_screening"}
            ]
            """.trimIndent(),
        )

        compose.renderScreen(heightDp = 1200, theme = ThemeMode.DARK, fontScale = 2f) {
            ScreeningScreen(api.repository(), testSession(), preselectMemberId = "mem-1")
        }
        compose.awaitText("Bowel cancer screening")
        compose.onNodeWithText("Due", substring = false).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Bowel cancer screening", substring = false).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Last", substring = true).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Details & scheduling", substring = false).performScrollTo().assertIsDisplayed().assertIsEnabled()
        compose.capture("screen-screening-dark-large")
    }

    // -----------------------------------------------------------------------------------
    // Assessments — a bounded instrument: score chart with severity regions + status tags
    // -----------------------------------------------------------------------------------

    @Test
    fun `assessments screen renders an instrument's history and severity bands`() {
        api.on("families/$FAMILY_ID/members", members)
        api.on(
            "families/$FAMILY_ID/questionnaire-catalog",
            """
            {"questionnaires":[
               {"key":"phq9","name":"PHQ-9 (depression)","short_name":"PHQ-9","category":"Mood",
                "description":"Nine questions about mood over the last two weeks.",
                "instructions":"Over the last two weeks, how often have you been bothered by…",
                "higher_is_worse":true,"disclaimer":"A screening aid, not a diagnosis.",
                "citation":"Kroenke, Spitzer & Williams (2001)","max_score":27,
                "questions":[
                  {"id":"q1","text":"Little interest or pleasure in doing things",
                   "options":[{"label":"Not at all","value":0},{"label":"Several days","value":1},
                              {"label":"More than half the days","value":2},
                              {"label":"Nearly every day","value":3}]},
                  {"id":"q2","text":"Feeling down, depressed, or hopeless",
                   "options":[{"label":"Not at all","value":0},{"label":"Several days","value":1},
                              {"label":"More than half the days","value":2},
                              {"label":"Nearly every day","value":3}]}
                ],
                "bands":[
                  {"min":0,"max":4,"label":"Minimal","severity":"none"},
                  {"min":5,"max":9,"label":"Mild","severity":"mild"},
                  {"min":10,"max":14,"label":"Moderate","severity":"moderate"},
                  {"min":15,"max":19,"label":"Moderately severe","severity":"severe"},
                  {"min":20,"max":27,"label":"Severe","severity":"severe"}
                ]}
             ],
             "crisis_resources":{"country":"GB",
               "lines":[{"name":"Samaritans","number":"116 123","hours":"24 hours, every day"}],
               "fallback_url":"https://findahelpline.com",
               "emergency_hint":"If you are in immediate danger, call 999."}}
            """.trimIndent(),
        )
        api.on(
            "families/$FAMILY_ID/assessments",
            """
            [
              {"id":"as-4","member_id":"mem-1","questionnaire_key":"phq9","taken_on":"2026-02-14",
               "score":6,"max_score":27,"interpretation":"Mild","severity":"mild",
               "band_severity":"mild","flags":[],"answers":{"q1":1,"q2":1},
               "created_at":"2026-02-14T09:10:00"},
              {"id":"as-3","member_id":"mem-1","questionnaire_key":"phq9","taken_on":"2026-01-17",
               "score":9,"max_score":27,"interpretation":"Mild","severity":"mild",
               "band_severity":"mild","flags":[],"answers":{"q1":2,"q2":1},
               "created_at":"2026-01-17T09:02:00"},
              {"id":"as-2","member_id":"mem-1","questionnaire_key":"phq9","taken_on":"2025-12-13",
               "score":13,"max_score":27,"interpretation":"Moderate","severity":"moderate",
               "band_severity":"moderate","flags":[],"answers":{"q1":2,"q2":2},
               "created_at":"2025-12-13T08:55:00"},
              {"id":"as-1","member_id":"mem-1","questionnaire_key":"phq9","taken_on":"2025-11-08",
               "score":16,"max_score":27,"interpretation":"Moderately severe","severity":"severe",
               "band_severity":"severe","flags":[],"answers":{"q1":3,"q2":2},
               "created_at":"2025-11-08T08:40:00"}
            ]
            """.trimIndent(),
        )
        val repo = api.repository()

        compose.renderScreen(
            // The mood check-in card alone fills a phone, and the instrument — the chart, the
            // per-question trend, the severity tags — is the point of the screen.
            heightDp = 2000,
            trailing = { PersonChip(repo, FAMILY_ID, memberDtos, selectedId = "mem-1") },
        ) {
            AssessmentsScreen(repo, testSession(), preselectMemberId = "mem-1")
        }
        compose.awaitText("PHQ-9 (depression)")
        compose.onNodeWithText("Score chart & question trends", substring = true).performClick()

        // The instrument chart owns its own window and opens on 14 days anchored to the latest
        // sitting, so a quarterly instrument shows one point and says so. "All" is what a reader
        // of a four-take history would press, and it is what puts the score line and its severity
        // regions on screen.
        compose.onAllNodesWithText("All", substring = false)[0].performClick()
        compose.waitForIdle()

        // History is collapsed by default; opening it is what puts the severity tags — the
        // redesign's StatusTag, one per sitting — on screen next to the chart they came from.
        compose.onAllNodesWithText("History", substring = true)[0].performClick()
        compose.waitForIdle()
        compose.capture("screen-assessments")

        compose.shows("Assessments")
        compose.shows("PHQ-9 (depression)")
        compose.shows("Score over time")
        // The severity tag on the most recent sitting, and the band the worst one fell in.
        compose.shows("Mild")
        compose.shows("Moderately severe")
    }

    // -----------------------------------------------------------------------------------
    // More — the tab that replaced the drawer: grouped rows over the shell's own registry
    // -----------------------------------------------------------------------------------

    /**
     * These two goldens are captured **through `MainShell`**, not by composing `MoreScreen` over a
     * hand-built entry list.
     *
     * They used to be the latter, built from the unfiltered `moreGroups` — so they documented an
     * index the shell never drew: the More route filtered those same groups through a ten-row
     * whitelist, and twenty-five destinations rendered nowhere. A golden showing a list the app
     * does not produce is worse than no golden. Driving the real shell makes the picture the
     * product: live summaries, plain rows and the bottom bar included.
     */
    private fun moreShellFixtures() {
        val base = "families/$FAMILY_ID"
        api.on("$base/members", members)
        api.on("$base/notifications", "[]")
        api.on("$base/usage", "{}")
        api.on("support/tickets", "[]")
        // The four rows that carry a live summary, so the capture shows real ones rather than
        // four "Summary unavailable" lines. (Documents, Lab results and Family history carried the
        // other three; they left More with the Records group.)
        api.on(
            "units/$FAMILY_ID/connections",
            """[{"id":"in","status":"pending","direction":"incoming","other_family_id":"other","other_family_name":"Other family"}]""",
        )
        api.on(
            "$base/shares/overview",
            """{"items":[{"id":"active","kind":"document_link","title":"Document","status":"active","created_at":"2026-09-01T08:00:00Z"}]}""",
        )
        api.on(
            "$base/health-sources",
            """[{"id":"self","member_id":"mem-1","kind":"google_health","label":"My phone","last_synced_at":"2026-09-08T10:00:00Z"}]""",
        )
        api.on("$base/integrations", """[{"id":"i1","member_id":"mem-1","provider":"oura","status":"active"}]""")
    }

    private fun renderMoreThroughShell(theme: ThemeMode) {
        moreShellFixtures()
        val vm = testViewModel(api.repository())
        // Tall enough to hold the whole index: More is the filing list of every destination the
        // four tabs do not carry, and a phone-height capture would show a third of it.
        compose.renderScreen(theme = theme, heightDp = 2400) {
            MainShell(vm, AuthState.LoggedIn(testSession()), foregroundServices = false)
        }
        compose.onNode((hasText("More") or hasContentDescription("More")) and isSelectable())
            .performClick()
        compose.awaitText("HOUSEHOLD")
        compose.waitUntil(20_000) {
            compose.onAllNodesWithText("Loading summary…").fetchSemanticsNodes().isEmpty()
        }
    }

    private fun assertMoreRows() {
        val session = testSession()
        moreGroups.forEach { group ->
            val destinations = group.dests.filter {
                (it.placement != NavPlacement.UTILITY || it == Dest.Notifications) &&
                    navItemAvailable(it, session::flag, soloMembers(session.usage), soloUsers(session.usage))
            }
            if (destinations.isNotEmpty()) compose.shows(requireNotNull(group.title).uppercase())
            destinations.forEach { compose.shows(morePresentation(it).first) }
        }
        compose.shows("More features")
    }

    @Test
    fun `more screen renders every group the shell exposes`() {
        renderMoreThroughShell(ThemeMode.LIGHT)
        compose.capture("screen-more")

        compose.shows("More")
        compose.shows("Household, schedule, sharing, data and settings")
        compose.shows("1 waiting on you")
        compose.shows("0 unread")
        // The utilities have contextual homes; every remaining More row must render.
        assertMoreRows()
        // The Records group left More for a tab of its own.
        compose.onNodeWithText("Immunisations", substring = false).assertDoesNotExist()
    }

    @Test
    fun `more screen in dark`() {
        renderMoreThroughShell(ThemeMode.DARK)
        compose.capture("screen-more-dark")
        compose.shows("Household, schedule, sharing, data and settings")
        assertMoreRows()
    }
}
