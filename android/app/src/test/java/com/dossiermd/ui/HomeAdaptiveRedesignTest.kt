package com.dossiermd.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.UsageOut
import com.dossiermd.ui.design.DossierShell
import com.dossiermd.ui.theme.ThemeMode
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.Assert.assertTrue
import org.junit.Assert.assertEquals
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Today at the foldable and phone widths: the cards keep their order in one column and each
 * keeps the destination it names. Home's dashboard set its calendar card beside the blood-pressure
 * card at 720dp; Today has no second column, so the order is the rule at every width.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class HomeAdaptiveRedesignTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private lateinit var repo: DossierMDRepository
    private val opened = mutableListOf<String>()
    private var previousZone: String? = null
    @Before fun setup() {
        previousZone = DateFormatPrefs.timeZone
        DateFormatPrefs.timeZone = "UTC"
        ActivePerson.memberId = null
        api = FakeApi()
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},{"id":"mem-2","display_name":"Maya Ellison"}]""")
        api.on("families/$FAMILY_ID/measurements", "[]")
        api.onQuery("families/$FAMILY_ID/measurements", mapOf("metric_type" to "blood_pressure"), canonicalReadingsJson("""[
            {"id":"bp1","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-05T08:00:00Z","value":132,"value2":85},
            {"id":"bp2","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-06T08:00:00Z","value":138,"value2":86},
            {"id":"bp3","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-07T08:00:00Z","value":142,"value2":88}]
        """))
        api.on("families/$FAMILY_ID/sleep-entries", """[{"id":"s1","member_id":"mem-1","night_of":"2026-09-07","duration_min":408}]""")
        api.on("families/$FAMILY_ID/events", """[{"id":"e1","member_id":"mem-1","event_type":"appointment","scheduled_for":"2026-09-12","status":"scheduled","title":"Cardiology follow-up","location":"Dr Aline Vasquez, 10:30"}]""")
        api.on("families/$FAMILY_ID/supplements", """[{"id":"med1","member_id":"mem-1","name":"Example medication","kind":"medication","active":true,"frequency":"thrice_daily","target_per_day":3,"doses_today":1}]""")
        api.on("families/$FAMILY_ID/nutrition-goal", """{"member_id":"mem-1"}""")
        api.on("families/$FAMILY_ID/cycle-preference", """{"member_id":"mem-1"}""")
        // The BP card's "target 90–120" and band are the summary's delivered policy.
        api.onSummaryPolicies(FAMILY_ID) { _, metric -> testGeneralRange(metric) }
        repo = api.repository()
    }
    @After fun teardown() {
        api.stop()
        compose.clearSessionStore(repo.tokens)
        ActivePerson.memberId = null
        DateFormatPrefs.timeZone = previousZone
    }
    @Test fun foldableLightKeepsCanonicalCardsAndTheirDestinations() {
        render("screen-home-foldable", width = 720)
        assertSingleColumnOrder()
        compose.onNodeWithText("Calendar", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("142/88").performScrollTo().performClick()
        compose.onNode(hasClickAction() and hasAnyDescendant(hasText("Sleep · last night")), useUnmergedTree = true)
            .performScrollTo().performClick()
        assertEquals(listOf("calendar/mem-1", "measurements/mem-1?metric=blood_pressure", "sleep/mem-1"), opened)
    }
    @Test fun foldableDark() = render("screen-home-foldable-dark", width = 720, theme = ThemeMode.DARK)
    @Test fun foldableLargeFallsBackToSingleColumn() {
        render("screen-home-foldable-large-text", width = 720, scale = 2f)
        assertSingleColumnOrder()
        compose.onNodeWithText("Cardiology follow-up", substring = true).performScrollTo().assertIsDisplayed()
        compose.capture("screen-home-foldable-large-text-next")
    }
    @Test fun phoneRetainsSignalMetricsThenCalendar() {
        render("screen-home-phone-adaptive", width = 412)
        assertSingleColumnOrder()
    }
    /** The card order: Worth a look, Due now, the day so far, Coming up — one column, one left edge. */
    private fun assertSingleColumnOrder() {
        val signal = compose.onNodeWithText("WORTH A LOOK").getUnclippedBoundsInRoot()
        val due = compose.onNodeWithText("Due now").getUnclippedBoundsInRoot()
        val day = compose.onNodeWithText("The day so far").getUnclippedBoundsInRoot()
        val next = compose.onNodeWithText("Coming up").getUnclippedBoundsInRoot()
        assertTrue(signal.top < due.top)
        assertTrue(due.top < day.top)
        assertTrue(day.top < next.top)
    }
    private fun render(name: String, width: Int, theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f) {
        val session = testSession(usage = UsageOut(members_used = 2, member_seats = 5))
        val vm = compose.loggedInTestViewModel(repo, session)
        compose.renderScreen(widthDp = width, heightDp = 840, theme = theme, fontScale = scale) {
            DossierShell(tabDestinations(), Dest.Home.route, {}, { opened += "add" }) { padding ->
                Box(Modifier.fillMaxSize().padding(padding)) {
                    TodayScreen(vm, session, java.time.LocalDate.of(2026, 9, 7),
                        onOpen = { opened += it }, onQuickLog = { _, _ -> }, onLogReading = {})
                }
            }
        }
        compose.awaitText("142/88")
        compose.awaitText("Robert · 3 of 3 outside your range")
        compose.awaitText("Cardiology follow-up")
        compose.awaitText("Example medication")
        compose.awaitText("Sleep · last night")
        compose.awaitText("target 90–120")
        compose.mainClock.advanceTimeByFrame()
        compose.waitForIdle()
        compose.capture(name)
    }
}
