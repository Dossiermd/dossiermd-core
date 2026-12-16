package com.dossiermd.ui

import android.content.Context
import android.content.res.Configuration
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onRoot
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.hasScrollToIndexAction
import androidx.compose.ui.test.performScrollToKey
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.performClick
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Me
import com.dossiermd.data.Session
import com.dossiermd.data.TokenStore
import com.dossiermd.data.UnitDto
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import com.github.takahirom.roborazzi.RoborazziOptions
import com.github.takahirom.roborazzi.captureRoboImage
import java.time.LocalDate
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * The REAL screens, rendered.
 *
 * `RedesignScreenshotTest` captures the design *archetypes* against hand-written fixtures, which
 * proves the components look right when handed content. It cannot prove that a screen still
 * assembles them into the picture the drawings describe, because it imports no screen: every
 * capture there is a `Fixtures.*` composable.
 *
 * This suite closes that gap. Each test stands a `MockWebServer` up behind a real Retrofit
 * `ApiService` and a real [DossierMDRepository], hands the screen a real [Session], and captures
 * what the screen itself draws from those bytes. A field name that drifts out of the DTO, a
 * `load(...)` that never settles, a section that stopped rendering — all of them show up here as a
 * blank or wrong picture, and none of them are visible to a fixture-based capture.
 *
 * **The dispatcher is keyed on the request PATH, not on order.** A screen fires several `load(...)`
 * blocks concurrently and the completion order is not defined; a queue of canned responses would
 * hand the members list to the immunisations call about half the time. Any path with no fixture
 * answers `[]` rather than 404, so one unmapped call degrades a section instead of blanking the
 * screen.
 *
 * **Fixture dates are fixed, ages are relative.** A golden whose content is derived from
 * `LocalDate.now()` re-records itself every day. Recorded dates are literals so the pixels are
 * stable; a date of birth is expressed as an offset from today so the schedule's due/overdue
 * arithmetic lands on the same answer next year as it does now.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
// Same reason as RedesignScreenshotTest: DossierMDApp.onCreate builds the DI graph and
// WorkManager, neither of which Robolectric has initialised.
@Config(sdk = [36], application = android.app.Application::class)
class RealScreenScreenshotTest {

    @get:Rule
    val compose = createComposeRule()

    private companion object {
        val OPTIONS = RoborazziOptions(
            compareOptions = RoborazziOptions.CompareOptions(changeThreshold = 0.01f),
        )

        const val PHONE_W = 412
        const val PHONE_H = 900

        const val FID = "fam-1"
    }

    private lateinit var server: MockWebServer

    /** path (without query) -> JSON body. Set per test before the screen is composed. */
    private var routes: Map<String, String> = emptyMap()

    @Before
    fun setUp() {
        // ActivePerson is a process-wide object; a previous test's person must not leak in.
        ActivePerson.memberId = null
        server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val path = request.path.orEmpty().substringBefore('?').trimStart('/')
                val body = routes[path] ?: "[]"
                return MockResponse()
                    .setResponseCode(200)
                    .setHeader("Content-Type", "application/json")
                    .setBody(body)
            }
        }
        server.start()
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    /**
     * A real repository over a real Retrofit client pointed at the mock server.
     *
     * `Network.create` is deliberately not used: it resolves its base URL from the fixed
     * [com.dossiermd.data.ApiEnvironment] enum, which has no local entry to point at a random port.
     * The vault and CGM parameters stay defaulted — `api` is then a plain pass-through, so what the
     * screen reads is exactly what the server sent.
     */
    private fun repository(): DossierMDRepository {
        val ctx: Context = RuntimeEnvironment.getApplication()
        val api = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .addConverterFactory(GsonConverterFactory.create())
            .build()
            .create(ApiService::class.java)
        return DossierMDRepository(api, TokenStore(ctx), HealthConnectManager(ctx))
    }

    private fun session(role: String = "owner") = Session(
        me = Me(
            id = "user-1",
            email = "robert@example.com",
            display_name = "Robert Ellison",
            units = listOf(UnitDto(FID, "Ellison household", is_personal = true, role = role)),
        ),
        activeFamilyId = FID,
        selfMemberId = "mem-1",
        featureFlags = TEST_FEATURE_FLAGS,
        role = role,
        flagResolution = com.dossiermd.data.FlagResolution.RESOLVED,
    )

    /** Compose [content] in the drawings' frame. Identical to RedesignScreenshotTest's `capture`,
     *  minus the capture — a real screen needs a settle step in between. */
    private fun render(
        theme: ThemeMode = ThemeMode.LIGHT,
        widthDp: Int = PHONE_W,
        heightDp: Int = PHONE_H,
        content: @Composable () -> Unit,
    ) {
        compose.setContent {
            val base = LocalConfiguration.current
            val config = Configuration(base).apply {
                screenWidthDp = widthDp
                screenHeightDp = heightDp
            }
            val density = LocalDensity.current
            CompositionLocalProvider(
                LocalConfiguration provides config,
                LocalDensity provides Density(density.density, 1f),
            ) {
                DossierMDTheme(mode = theme) {
                    Box(
                        Modifier
                            .size(widthDp.dp, heightDp.dp)
                            .background(MaterialTheme.colorScheme.background),
                    ) { content() }
                }
            }
        }
    }

    /**
     * Wait for the screen's `load(...)` blocks to land.
     *
     * `waitForIdle` alone is not enough: the response is delivered on OkHttp's dispatcher thread and
     * resumed onto the composition's main dispatcher, so the test thread can reach an idle
     * composition strictly before the body has arrived. Waiting on a string the data — not the
     * chrome — produces is the only honest signal that the screen has content.
     */
    private fun awaitText(text: String) {
        compose.waitUntil(timeoutMillis = 20_000) { matches(text) > 0 }
    }

    private fun capture(name: String) {
        compose.onRoot().captureRoboImage("src/test/snapshots/$name.png", OPTIONS)
    }

    private fun matches(text: String) =
        compose.onAllNodesWithText(text, substring = true).fetchSemanticsNodes().size

    /** A capture is a no-op under a plain `testDebugUnitTest`, so each test also asserts the
     *  data it is depicting is in the tree — otherwise a blank golden would pass forever. */
    private fun shows(text: String) {
        assertTrue("expected \"$text\" in the tree", matches(text) > 0)
    }

    // -----------------------------------------------------------------------------------
    // Fixtures
    // -----------------------------------------------------------------------------------

    /** Six years and two months old: past every childhood dose, short of the adolescent ones. */
    private val childDob: String = LocalDate.now().minusYears(6).minusMonths(2).toString()

    private val today: String = LocalDate.now().toString()

    private val members = """
        [
          {"id":"mem-1","display_name":"Robert Ellison","relationship_label":"Self",
           "is_self":true,"user_id":"user-1","sex":"male","birth_date":"1978-04-11",
           "journal_visibility":"private"},
          {"id":"mem-2","display_name":"Theo Ellison","relationship_label":"Son",
           "is_self":false,"sex":"male","birth_date":"$childDob",
           "journal_visibility":"private"}
        ]
    """.trimIndent()

    private val immunizations = """
        [
          {"id":"im-1","member_id":"mem-2","vaccine_code":"hepb","dose_number":1,
           "given_on":"2019-05-16","provider":"Northgate Surgery"},
          {"id":"im-2","member_id":"mem-2","vaccine_code":"hepb","dose_number":2,
           "given_on":"2019-07-04","provider":"Northgate Surgery"},
          {"id":"im-3","member_id":"mem-2","vaccine_code":"hepb","dose_number":3,
           "given_on":"2019-12-02","provider":"Northgate Surgery"},
          {"id":"im-4","member_id":"mem-2","vaccine_code":"dtap","dose_number":1,
           "given_on":"2019-07-04","provider":"Northgate Surgery"},
          {"id":"im-5","member_id":"mem-2","vaccine_code":"dtap","dose_number":2,
           "given_on":"2019-09-05","provider":"Northgate Surgery"},
          {"id":"im-6","member_id":"mem-2","vaccine_code":"mmr","dose_number":1,
           "given_on":"2020-06-18","provider":"Northgate Surgery"}
        ]
    """.trimIndent()

    // -----------------------------------------------------------------------------------
    // Immunisations — the record-list archetype, with real schedule arithmetic behind it
    // -----------------------------------------------------------------------------------

    /**
     * The whole screen, drawn from the wire: the three summary tiles are counted off the catalog
     * schedule against the recorded doses, "Needs attention" is the overdue and due rows, and the
     * recorded doses are the six the server returned.
     */
    @Test
    fun `immunisations screen renders a real schedule`() {
        routes = mapOf(
            "families/$FID/members" to members,
            "families/$FID/immunizations" to immunizations,
        )
        val repo = repository()
        render { ImmunizationsScreen(repo, session(), preselectMemberId = "mem-2") }
        awaitText("Schedule details & record a dose")
        // The capture moved to RecordsScreenActionsTest, which renders through `renderScreen`
        // and so sizes the emulated DEVICE to 412x900. This harness only overrides
        // LocalConfiguration, leaving Robolectric's 320x470 window, so the golden it produced
        // was a clipped frame the design could not be judged against (recipe gotcha 11).

        shows("Immunisations")
        shows("Overdue")
        // A catalog dose the child is old enough for and has no record of.
        compose.onNode(hasScrollToIndexAction()).performScrollToNode(hasText("Polio (IPV)"))
        shows("Polio (IPV)")
        // Recorded doses, straight off the wire, reached through the real lazy list.
        compose.onNode(hasScrollToIndexAction()).performScrollToKey("recorded/header")
        shows("RECORDED DOSES")
        shows("Dose 1")
    }

    @Test
    fun `immunisations screen in dark`() {
        routes = mapOf(
            "families/$FID/members" to members,
            "families/$FID/immunizations" to immunizations,
        )
        val repo = repository()
        render(theme = ThemeMode.DARK) {
            ImmunizationsScreen(repo, session(), preselectMemberId = "mem-2")
        }
        awaitText("Schedule details & record a dose")
        capture("screen-immunisations-dark")
        shows("Overdue")
    }

    // -----------------------------------------------------------------------------------
    // Care team — a grouped list with no client-side arithmetic at all
    // -----------------------------------------------------------------------------------

    @Test
    fun `care team screen renders providers grouped by specialty`() {
        routes = mapOf(
            "families/$FID/members" to members,
            "families/$FID/care-providers" to """
                [
                  {"id":"cp-1","member_id":"mem-1","name":"Dr Amara Okafor",
                   "specialty":"General practice","phone":"01865 555 210",
                   "address":"Northgate Surgery, Oxford"},
                  {"id":"cp-2","member_id":"mem-1","name":"Dr Priya Basran",
                   "specialty":"Endocrinology","phone":"020 7946 0812",
                   "address":"St Thomas' Hospital, London"},
                  {"id":"cp-3","member_id":"mem-2","name":"Dr Elena Marchetti",
                   "specialty":"Paediatrics","phone":"01865 555 447"},
                  {"id":"cp-4","name":"Northgate Pharmacy","phone":"01865 555 990"}
                ]
            """.trimIndent(),
            "families/$FID/records" to "[]",
        )
        val repo = repository()
        render { CareTeamScreen(repo, session()) }
        awaitText("Dr Amara Okafor")
        // `screen-care-team` is captured at a real 412x900 device in RecordsScreenActionsTest.

        shows("Care team")
        shows("Dr Amara Okafor")
        // SectionLabel uppercases its title — the tree carries what the screen actually draws.
        shows("ENDOCRINOLOGY")
        // An un-specialised entry falls into "Other", last.
        shows("Northgate Pharmacy")
    }

    // -----------------------------------------------------------------------------------
    // Lab results — panels with per-analyte flags
    // -----------------------------------------------------------------------------------

    @Test
    fun `lab results screen renders panels and their analytes`() {
        routes = mapOf(
            "families/$FID/members" to members,
            "families/$FID/lab-catalog" to """
                {"analytes":[
                   {"key":"hba1c","label":"HbA1c","unit":"mmol/mol"},
                   {"key":"ldl","label":"LDL cholesterol","unit":"mmol/L"}
                 ],
                 "panels":[
                   {"key":"metabolic","label":"Metabolic panel","analytes":["hba1c"]},
                   {"key":"lipid","label":"Lipid panel","analytes":["ldl"]}
                 ]}
            """.trimIndent(),
            // The screen is one person's, so it opens on their trend section; answer its read so
            // the capture shows a settled state rather than whenever "Loading trend…" clears.
            "families/$FID/lab-results" to """
                [{"panel_id":"lp-1","collected_on":"2026-02-14","value":5.4,"unit":"mmol/L"}]
            """.trimIndent(),
            "families/$FID/lab-panels" to """
                [
                  {"id":"lp-1","member_id":"mem-1","panel_type":"lipid",
                   "panel_name":"Lipid panel","collected_on":"2026-02-14","fasting":true,
                   "source":"lab_import","lab_name":"Oxford Pathology",
                   "results":[
                     {"id":"lr-1","analyte":"Total cholesterol","value":5.4,"unit":"mmol/L",
                      "ref_low":3.0,"ref_high":5.0,"flag":"high"},
                     {"id":"lr-2","analyte":"LDL cholesterol","value":3.4,"unit":"mmol/L",
                      "ref_low":0.0,"ref_high":3.0,"flag":"high"},
                     {"id":"lr-3","analyte":"HDL cholesterol","value":1.4,"unit":"mmol/L",
                      "ref_low":1.0,"ref_high":2.5,"flag":"normal"}
                   ]},
                  {"id":"lp-2","member_id":"mem-1","panel_type":"metabolic",
                   "panel_name":"Metabolic panel","collected_on":"2026-02-14","fasting":true,
                   "source":"lab_import","lab_name":"Oxford Pathology",
                   "results":[
                     {"id":"lr-4","analyte":"HbA1c","value":41.0,"unit":"mmol/mol",
                      "ref_low":20.0,"ref_high":42.0,"flag":"normal"},
                     {"id":"lr-5","analyte":"Fasting glucose","value":5.9,"unit":"mmol/L",
                      "ref_low":3.9,"ref_high":5.5,"flag":"high"}
                   ]}
                ]
            """.trimIndent(),
        )
        val repo = repository()
        render { LabsScreen(repo, session()) }
        awaitText("Lipid panel")
        awaitText("Add another Total cholesterol result to see a trend.")
        capture("screen-labs")

        shows("Lab results")
        shows("Lipid panel")
        // Scrolled to first: the person's trend section sits above the list. And awaited on
        // detail-only text — "LDL cholesterol" is also a trend chip on the list.
        compose.onNode(hasText("Lipid panel") and hasText("Oxford Pathology", substring = true))
            .performScrollTo()
            .performClick()
        awaitText("In range")
        capture("screen-labs-panel")
        shows("LDL cholesterol")
    }

    // -----------------------------------------------------------------------------------
    // Journal — the author's own diary, which is a form screen over an encrypted list
    // -----------------------------------------------------------------------------------

    @Test
    fun `journal screen renders the author's own diary`() {
        routes = mapOf(
            "families/$FID/members" to members,
            // Today's entry is dated relative to now ON PURPOSE, and it is the only relative
            // date in the file. With no entry for today the card falls back to
            // `promptForDate`, which rotates on the day of the year — the golden would then
            // re-record itself every morning. Seeding today's entry pins the visible region to
            // the editor's SAVED state instead, which is both stable and the more interesting
            // picture: the text, the selected mood and the tags all come off the wire.
            "families/$FID/journal-entries" to """
                [
                  {"id":"je-1","member_id":"mem-1","entry_date":"$today",
                   "text":"Long walk after work, slept better than I have in weeks.",
                   "mood":4,"tags":["exercise","early night"],"record_ids":[]},
                  {"id":"je-2","member_id":"mem-1","entry_date":"2026-02-13",
                   "text":"Headache most of the afternoon. Too much screen time.",
                   "mood":2,"tags":["headache","screens"],"record_ids":[]},
                  {"id":"je-3","member_id":"mem-1","entry_date":"2026-02-12",
                   "text":"Steady day. Nothing to report.",
                   "mood":3,"tags":["work"],"record_ids":[]}
                ]
            """.trimIndent(),
            "families/$FID/sleep-entries" to "[]",
            "families/$FID/records" to "[]",
        )
        val repo = repository()
        render { JournalScreen(repo, session(), preselectMemberId = "mem-1") }
        awaitText("Long walk after work")
        capture("screen-journal")

        shows("Journal")
        shows("Private to you")
        // The editor is seeded from today's saved entry rather than showing the day's prompt.
        // Section headings are announced in natural case now (Common.kt SectionLabel a11y fix:
        // `.uppercase()` is visual-only; semantics carry the original string).
        shows("Edit today's entry")
        compose.onNodeWithText("Tags & linked conditions", substring = true).performScrollTo().performClick()
        shows("exercise, early night")
        shows("day in a row")
    }
}
