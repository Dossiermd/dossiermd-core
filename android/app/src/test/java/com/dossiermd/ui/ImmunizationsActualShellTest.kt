package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Reproduce the real NavHost routes, including a person without a recorded birthday. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk=[36],application=android.app.Application::class)
class ImmunizationsActualShellTest {
    @get:Rule val compose=createComposeRule()
    private lateinit var api:FakeApi
    private val base="families/$FAMILY_ID"
    @Before fun setup(){
        ActivePerson.memberId="mem-1";PendingAdd.target=null;PendingNav.route=null
        api=FakeApi().on("$base/members","""[{"id":"mem-1","display_name":"Robert","is_self":true}]""")
            .on("$base/notifications","[]").on("$base/usage","{}")
            .on("$base/immunizations","[]")
    }
    @After fun teardown(){api.stop();ActivePerson.memberId=null;PendingAdd.target=null;PendingNav.route=null}
    private fun render(route:String, theme:ThemeMode=ThemeMode.LIGHT, scale:Float=1f,
        onboarding:Map<String,String> =mapOf("welcome" to "done","immunizations" to "done")){
        val vm=testViewModel(api.repository())
        compose.renderScreen(theme=theme,fontScale=scale) { MainShell(vm,AuthState.LoggedIn(testSession(onboarding=onboarding)),foregroundServices=false,initialDestination=route) }
    }
    // Immunisations is a Records leaf now: the Records group left More for its own tab.
    private fun assertHeaderAndTab(){
        compose.onNodeWithText("Immunisations",substring=false).assertIsDisplayed()
        compose.onNode((hasText("Records") or hasContentDescription("Records")) and isSelectable()).assertIsSelected()
    }
    @Test fun globalRouteWithoutBirthdayStillRendersHeaderAndSchedule(){
        render("immunizations")
        compose.awaitText("Schedule details & record a dose")
        assertHeaderAndTab()
        compose.onNodeWithText("Add this person's date of birth",substring=true).assertExists()
        compose.capture("actual-shell-immunizations-no-birthday")
    }
    @Test fun aFirstVisitOffersTheSetupCard(){
        render("immunizations/mem-1",onboarding=mapOf("welcome" to "done"))
        compose.awaitText("Skip for now")
        assertHeaderAndTab()
    }
    @Test fun selectedPersonRouteWithoutBirthdayStillRenders(){
        render("immunizations/mem-1")
        compose.awaitText("Schedule details & record a dose")
        assertHeaderAndTab()
        Assert.assertTrue(api.requestUrls.any{it.contains("immunizations?member_id=mem-1")})
    }
    @Test fun enabledSelectedPersonRouteRemainsCompleteAtDarkLargeText(){
        api.on("$base/members","""[{"id":"mem-1","display_name":"Robert","is_self":true,"sex":"male","birth_date":"1974-06-01"}]""")
        api.on("$base/immunizations","""[
          {"id":"dose-1","member_id":"mem-1","vaccine_code":"covid","dose_number":1,"given_on":"2025-10-01","provider":"Northgate Surgery"},
          {"id":"dose-2","member_id":"mem-1","vaccine_code":"influenza","dose_number":1,"given_on":"2025-11-02","provider":"Northgate Surgery"}
        ]""")
        render("immunizations/mem-1", theme=ThemeMode.DARK, scale=2f)
        compose.awaitText("Schedule details & record a dose")
        assertHeaderAndTab()
        compose.onNode(hasScrollToIndexAction()).performScrollToKey("recorded/row/0")
        compose.onNodeWithText("Recorded doses", substring=false).assertIsDisplayed()
        compose.onNodeWithText("COVID-19", substring=true).assertExists()
        compose.capture("actual-shell-immunizations-enabled-dark-large")
    }

    @Test fun failedReadRendersHeaderAndRetryInsideNavHost(){
        api.on("$base/immunizations","{}",503)
        render("immunizations")
        compose.awaitText("Could not load immunisations")
        assertHeaderAndTab()
        // No golden: the failed-read card prints the attempt's wall-clock time ("HTTP 503 · 2:04 AM", from
        // System.currentTimeMillis in the read state), which a test cannot pin, so a capture would change on
        // every run. Tracked as an issue: capture once the read card takes an injectable clock.
        api.on("$base/immunizations","[]")
        compose.onNodeWithText("Try again").performScrollTo().assertIsDisplayed().performClick()
        compose.awaitText("Schedule details & record a dose")
        assertHeaderAndTab()
    }

    @Test fun largeRecordSetKeepsShellResponsiveAndOnlyComposesVisibleRows(){
        val records = (0 until 5000).joinToString(prefix="[", postfix="]") { index ->
            """{"id":"synthetic-$index","member_id":"mem-1","vaccine_code":"synthetic-vaccine-$index","dose_number":1,"given_on":"2026-09-01"}"""
        }
        api.on("$base/immunizations", records, bodyDelayMs = 1200)
        render("immunizations")
        assertHeaderAndTab()
        compose.onNodeWithContentDescription("Loading immunisations").assertExists()
        compose.awaitText("Schedule details & record a dose")
        assertHeaderAndTab()
        compose.onNodeWithText("Schedule details & record a dose").assertIsDisplayed()
        compose.onNodeWithText("synthetic-vaccine-4999").assertDoesNotExist()
        compose.onNode(hasScrollToIndexAction()).performScrollToKey("recorded/row/4999")
        compose.onNodeWithText("synthetic-vaccine-4999").assertIsDisplayed()
        compose.onNodeWithText("synthetic-vaccine-0").assertDoesNotExist()
        // The editor remains reachable even after scrolling to the end of a large record set.
        compose.onNodeWithText("Schedule details & record a dose").performClick()
        compose.onNode(hasScrollToIndexAction()).performScrollToKey("record-form")
        compose.onNodeWithText("Provider (optional)").performScrollTo().performTextInput("Synthetic clinic")
        compose.onNode(hasScrollToIndexAction()).performScrollToKey("recorded-detail/4999")
        // Focused fields may remain composed outside the lazy viewport.
        compose.onNodeWithText("Synthetic clinic").assertIsNotDisplayed()
        compose.onNode(hasScrollToIndexAction()).performScrollToKey("record-form")
        compose.onNodeWithText("Synthetic clinic").performScrollTo().assertIsDisplayed()
    }

    // Calendar left Track for More › Schedule: it is not a tracker, and it carries no
    // row of trackers above it.
    @Test fun calendarBelongsToMoreWithoutGenericTrackerTabs(){
        api.on("$base/events","[]")
        render("calendar")
        compose.awaitText("Add an event")
        compose.onNodeWithText("Calendar",substring=false).assertIsDisplayed()
        compose.onNode(hasText("More") and isSelectable()).assertIsSelected()
        compose.onNodeWithText("Measurements",substring=false).assertDoesNotExist()
        compose.onNodeWithText("All entries",substring=false).assertDoesNotExist()
    }
}
