package com.dossiermd.ui

import androidx.compose.runtime.MutableState
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MemberDto
import com.dossiermd.data.Session
import java.time.LocalDate
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class TrendsScreenTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val today = LocalDate.of(2026, 9, 29)
    private val members = mapOf(
        "mem-1" to MemberDto(id = "mem-1", display_name = "Robert Ellison"),
        "mem-2" to MemberDto(id = "mem-2", display_name = "Maya Ellison"),
    )

    private val dailyBuckets = """{"coverage":{"complete":true,"rebuilding":false},"days":[
        {"member_id":"mem-1","metric_type":"blood_pressure","day":"2026-09-28","grain":"day","count":1,"mean":130,"min":126,"max":134,"first":130,"last":130,"total":130,"unit":"mmHg","value2_last":82},
        {"member_id":"mem-1","metric_type":"blood_pressure","day":"2026-09-29","grain":"day","count":1,"mean":132,"min":128,"max":136,"first":132,"last":132,"total":132,"unit":"mmHg","value2_last":84},
        {"member_id":"mem-1","metric_type":"weight","day":"2026-09-28","grain":"day","count":1,"mean":84.6,"min":84.6,"max":84.6,"first":84.6,"last":84.6,"total":84.6,"unit":"kg"},
        {"member_id":"mem-1","metric_type":"weight","day":"2026-09-29","grain":"day","count":1,"mean":84.4,"min":84.4,"max":84.4,"first":84.4,"last":84.4,"total":84.4,"unit":"kg"}
    ]}"""

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison"},{"id":"mem-2","display_name":"Maya Ellison"}]""")
            .on("$base/measurements/daily", dailyBuckets)
            // A row's range chip ("Above your range") is the summary's delivered policy.
            .onSummaryPolicies(FAMILY_ID) { _, metric -> testGeneralRange(metric) }
            .on("$base/metric-ranges", """[{"id":"r1","member_id":"mem-1","metric_type":"weight","favorite":true}]""")
            .on("$base/sleep-entries", """[{"id":"n1","member_id":"mem-1","night_of":"2026-09-29","duration_min":372}]""")
            .on("$base/cycle-logs", "[]")
            // The Cycle summary reads these too and fails its row when either is missing, which put a
            // second "Summary unavailable" beside the one a test fails on purpose.
            .on("$base/cycle-preference", """{"member_id":"mem-1"}""")
            .on("$base/pregnancies", "[]")
    }

    @After fun close() { api.stop(); OfflineState.markOnline() }

    private fun render(
        memberId: String? = "mem-1",
        memberIdState: MutableState<String?>? = null,
        session: Session = testSession(),
        onOpen: (String) -> Unit = {},
    ) {
        val repo = api.repository()
        compose.renderScreen {
            val mid = memberIdState?.value ?: memberId
            TrendsScreen(
                repo = repo,
                session = session,
                memberId = mid,
                member = members[mid],
                solo = false,
                today = today,
                nowMillis = { 1_790_000_000_000 },
                onOpen = onOpen,
                onOpenCatalog = {},
                onManageFeatures = {},
            )
        }
    }

    @Test fun pinnedMetricsLeadAndBodyFollows() {
        render(memberId = "mem-1")
        compose.awaitText("Blood pressure")
        compose.onNodeWithText("PINNED").assertExists()
        compose.onNodeWithText("Weight").assertExists()
        compose.onNodeWithText("BODY").assertExists()
        compose.onNodeWithText("All metrics").assertExists()
    }

    @Test fun anEmptyConditionalTrackerHasNoRowButAFailedOneSaysSo() {
        api.on("$base/episodes", "[]").on("$base/cycle-logs", "boom", statusCode = 500)
        render(memberId = "mem-1")
        compose.awaitText("Sleep")
        compose.onNodeWithText("Episodes").assertDoesNotExist()
        // "Cycle" alone is not a safe wait signal: the quiet row at the foot of the library
        // ("Cycle, pregnancy, treatment cycles, newborn and more") contains the word on the very first
        // frame, well before the tracker's own read has failed.
        compose.awaitText("Summary unavailable")
        // Intimacy reads the same cycle-logs endpoint, so its row can fail too; check Cycle's own row.
        compose.onNode(hasText("Cycle") and hasText("Summary unavailable")).assertExists()
    }

    /** The one core tracker this suite fails on purpose (a core tracker always has a
     *  row, and says so rather than going quiet when its read fails). */
    @Test fun aFailedCoreTrackerSaysSoInstead() {
        api.on("$base/supplements", "boom", statusCode = 500)
        render(memberId = "mem-1")
        compose.awaitText("Regimen")
        compose.awaitText("Summary unavailable")
        compose.onNodeWithText("Summary unavailable").assertExists()
    }

    /** A failed measurements read must not count every catalog metric as "more you can track". */
    @Test fun aFailedMetricsReadNeverCountsUntrackedMetrics() {
        api.on("$base/measurements/daily", "boom", statusCode = 500).on("$base/measurements", "boom", statusCode = 500)
        render(memberId = "mem-1")
        compose.awaitText("Measurements couldn't be loaded.")
        compose.onNodeWithText("Browse every metric").assertExists()
        compose.onNodeWithText("more you can track", substring = true).assertDoesNotExist()
    }

    @Test fun tappingARowOpensTheTrackerForThatPerson() {
        var opened: String? = null
        render(memberId = "mem-1", onOpen = { opened = it })
        // Wait for everything that can shift Sleep's row DOWN the page before clicking it: the
        // metrics read (which inserts the Pinned card + the Blood pressure row above Body, once it
        // lands) and Sleep's own settled figure (its status text is "Loading…" until its read
        // lands, and that swap changes the row's own height). Something resolving BELOW Sleep can't
        // move it, but either of these can, and they race independently of each other and of
        // Sleep's own read — clicking before both have landed can hit a row that has since moved.
        compose.awaitText("Blood pressure")
        compose.awaitText("6h 12m")
        compose.onNodeWithText("Sleep").performScrollTo().performClick()
        assertEquals("sleep/mem-1", opened)
    }

    @Test fun switchedOffTrackersAreCountedInTheQuietRow() {
        render(memberId = "mem-1", session = testSession().withHidden("sleep", "journal"))
        compose.awaitText("2 trackers are switched off")
    }

    // The "Start tracking something new" subtitle must not advertise a tracker this unit has
    // switched off (it used to name Cycle, pregnancy, treatment cycles, newborn unconditionally).
    @Test fun startTrackingSubtitleNamesOnlyEnabledTrackers() {
        render(memberId = "mem-1", session = testSession().withHidden("newborn", "treatments"))
        compose.awaitText("Blood pressure")
        compose.onNodeWithText("Cycle, pregnancy and more").assertExists()
    }

    @Test fun switchingPersonNeverShowsThePreviousPersonsFigures() {
        // mem-1's sleep answers slowly with 6h 12m; mem-2's answers at once with 7h 40m.
        api.onQuery("$base/sleep-entries", mapOf("member_id" to "mem-1"), NIGHTS_ROBERT)
        api.onQuery("$base/sleep-entries", mapOf("member_id" to "mem-2"), NIGHTS_MAYA)
        val member = mutableStateOf<String?>("mem-1")
        render(memberIdState = member)
        member.value = "mem-2"
        compose.awaitText("7h 40m")
        compose.waitUntil(3_000) { compose.countOf("6h 12m") == 0 }
        assertEquals(0, compose.countOf("6h 12m"))
    }

    private fun renderCatalog(onOpen: (String) -> Unit = {}) {
        val repo = api.repository()
        compose.renderScreen {
            TrendsCatalogScreen(repo = repo, session = testSession(), memberId = "mem-1", today = today, onOpen = onOpen, onManageFeatures = {})
        }
    }

    // TrendsCatalogScreen's "Metrics" list used to fall back to the FULL catalog silently while
    // the metrics read was still pending, with no caveat — only a failed read said so. Both must
    // say the check hasn't landed (ReadHonestyRatchetTest): the list itself staying the full
    // catalog is fine (it is a browse list, not a claim), but the caveat above it must be honest.
    @Test fun catalogScreenSaysItIsCheckingWhileTheMetricsReadIsPending() {
        api.on("$base/measurements/daily", dailyBuckets, bodyDelayMs = 500)
        renderCatalog()
        compose.awaitText("Checking which metrics already have data…")
        // Settles once the delayed read lands: the pending caveat is replaced, never left standing
        // beside a list that has already moved on.
        compose.waitUntil(3_000) { compose.countOf("Checking which metrics already have data…") == 0 }
    }

    @Test fun catalogScreenSaysItCouldNotCheckWhenTheMetricsReadFails() {
        api.on("$base/measurements/daily", "boom", statusCode = 500).on("$base/measurements", "boom", statusCode = 500)
        renderCatalog()
        compose.awaitText("Couldn't check which metrics already have readings.")
        // Full catalog still browsable — the caveat, not a hidden list, carries the honesty here.
        compose.onNodeWithText("Weight").assertExists()
    }

    // The catalog's Trackers section is "not in the library" — a tracker already
    // rendering a row on Trends (real cycle data here) must not also be offered as unstarted.
    @Test fun catalogListsOnlyTrackersNotAlreadyInTheLibrary() {
        api.on("$base/cycle-logs", """[{"id":"c1","member_id":"mem-1","logged_on":"2026-09-01","flow":"medium"}]""")
        renderCatalog()
        compose.awaitText("Treatment cycles") // never logged: a genuine catalog candidate
        compose.waitUntil(5_000) { compose.countOf("Cycle") == 0 }
        assertEquals(0, compose.countOf("Cycle"))
    }

    @Test fun trendsGolden() {
        render(memberId = "mem-1")
        compose.awaitText("Blood pressure")
        compose.awaitText("Sleep")
        compose.awaitNoLoader()
        // A tracker row's pending summary is a "Loading…" line, not a spinner: the capture flipped
        // between it and the landed summary from run to run.
        compose.waitUntil(20_000) { compose.countOf("Loading…") == 0 }
        compose.awaitText("Above your range")
        compose.capture("screen-trends")
    }

    /** A personal-declutter session for the visibility test (Settings → Menu features); private
     *  copy of RecordsScreenTest's helper. */
    private fun Session.withHidden(vararg keys: String) = copy(me = me.copy(hidden_features = keys.toList()))

    companion object {
        private const val NIGHTS_ROBERT = """[{"id":"n1","member_id":"mem-1","night_of":"2026-09-29","duration_min":372}]"""
        private const val NIGHTS_MAYA = """[{"id":"n2","member_id":"mem-2","night_of":"2026-09-29","duration_min":460}]"""
    }
    @Test fun customBucketRowsOpenTheirOwnStoredUnit() {
        api.on("$base/measurements/daily", """{"coverage":{"complete":true,"rebuilding":false},"days":[
            {"member_id":"mem-1","metric_type":"other","custom_metric":"hydration","day":"2026-09-28","grain":"day","count":1,"mean":500,"last":500,"total":500,"unit":"ml","mixed_units":false},
            {"member_id":"mem-1","metric_type":"other","custom_metric":"hydration","day":"2026-09-29","grain":"day","count":1,"mean":0.5,"last":0.5,"total":0.5,"unit":"l","mixed_units":false}
        ]}""")
        val opened=mutableListOf<String>()
        render(onOpen={ opened.add(it) })
        compose.waitUntil { compose.onAllNodesWithText("Hydration (ml)").fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Hydration (ml)").performScrollTo().performClick()
        compose.onNodeWithText("Hydration (l)").performScrollTo().performClick()
        assertEquals(listOf("measurements/mem-1?metric=other%3Ahydration&unit=ml", "measurements/mem-1?metric=other%3Ahydration&unit=l"),opened)
    }

}
