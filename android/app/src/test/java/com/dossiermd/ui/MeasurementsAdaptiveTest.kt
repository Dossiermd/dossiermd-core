package com.dossiermd.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.padding
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.ui.design.DossierShell
import com.dossiermd.ui.design.LocalScreenBack
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate
import java.time.Instant

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk=[36],application=android.app.Application::class)
class MeasurementsAdaptiveTest {
    @get:Rule val compose=createComposeRule()
    private lateinit var api:FakeApi
    private var navigation=0
    private var data=0
    private var readingMember: String? = null
    private var readingMetric: String? = null
    @Before fun setup() {
        api=FakeApi().withAdaptiveMeasurementFixture(); ActivePerson.memberId="mem-1"; PendingAdd.target=null
    }
    // ActivePerson is a PROCESS-WIDE object and Gradle runs these classes in one JVM fork, so a
    // person left set here leaks into every class that runs after this one. It did: it flipped
    // ActualShellRedesignTest's `people-adaptive-840-person-pane` golden in a full-suite run
    // while that class passed in isolation. Reset everything this class writes.
    @After fun stop() { api.stop(); PendingAdd.target=null; ActivePerson.memberId=null }
    private fun render(width:Int=1024,theme:ThemeMode=ThemeMode.LIGHT,scale:Float=1f,role:String="owner",back:(() -> Unit)?=null) {
        val vm=testViewModel(api.repository())
        compose.renderScreen(widthDp=width,heightDp=768,theme=theme,fontScale=scale) {
            DossierShell(tabDestinations(),TRENDS_ROUTE,{navigation++},{navigation++}) { padding ->
                // The shell's Back for a pushed route, as AppRoot provides it.
                CompositionLocalProvider(LocalScreenBack provides back) {
                    Box(Modifier.padding(padding)) {
                        MeasurementsScreen(vm,testSession(role=role,onboarding=mapOf("measurements" to "done")),
                            preselectMetric="blood_pressure",onOpenData={data++},currentDay=LocalDate.of(2026,9,8),currentTimeMillis=Instant.parse("2026-09-08T12:00:00Z").toEpochMilli(),
                            onLogReading = { member, metric, _ -> readingMember = member; readingMetric = metric })
                    }
                }
            }
        }
        compose.awaitText("128/82")
        compose.awaitText("Target 110")
        compose.waitUntil(5000) { compose.onAllNodes(hasContentDescription("Measurement chart, 5 hours",substring=true)).fetchSemanticsNodes().isNotEmpty() }
        compose.awaitMeasurementDetail()
    }
    @Test fun tabletLightSelectsMetricInPlaceWithExistingChartAndWriteActions() {
        render()
        compose.onNodeWithTag("measurement-metric-blood_pressure").assertIsSelected().assertIsDisplayed()
        compose.onNodeWithTag("measurement-metric-weight").assertIsNotSelected()
        compose.capture("measurements-tablet-light")
        compose.onNodeWithTag("measurement-metric-weight").performClick()
        compose.awaitText("Log weight")
        compose.onNodeWithTag("measurement-metric-weight").assertIsSelected()
        compose.onNodeWithTag("measurement-metric-blood_pressure").assertIsNotSelected()
        // "Log weight" shows as soon as the metric is picked. Wait for the weight's own reads too:
        // one that lands between a scroll and its tap below moves the button, and the tap misses.
        compose.settleFakeApi()
        // The detail's Recent now holds weight only; the one "128/82 mmHg" left is the list pane's
        // preview of the blood-pressure row.
        compose.onAllNodesWithText("128/82 mmHg",substring=false).assertCountEquals(1)
        Assert.assertEquals(0,navigation)
        compose.onNodeWithText("Log weight",substring=false).performScrollTo().performClick()
        Assert.assertEquals("mem-1", readingMember)
        Assert.assertEquals("weight", readingMetric)
        compose.onNodeWithText("Data table",substring=false).performScrollTo().performClick()
        Assert.assertEquals(1,data)
    }
    @Test fun tabletDarkKeepsSelectedSeriesAndAxes() { render(theme=ThemeMode.DARK); compose.onNodeWithTag("measurement-metric-blood_pressure").assertIsSelected().assertIsDisplayed(); compose.capture("measurements-tablet-dark") }
    @Test fun tabletEnlargedKeepsSelectionAndFooterReachable() {
        render(theme=ThemeMode.DARK,scale=2f)
        compose.onNodeWithTag("measurement-metric-blood_pressure").assertIsSelected().assertIsDisplayed()
        compose.onNodeWithText("Log blood pressure",substring=false).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Data table",substring=false).performScrollTo().assertIsDisplayed()
        compose.capture("measurements-tablet-large")
        compose.onNodeWithTag("measurement-metric-weight").performClick()
        compose.awaitText("Log weight")
        compose.onNodeWithTag("measurement-metric-weight").assertIsSelected()
        Assert.assertEquals(0,navigation)
    }
    @Test fun belowBreakpointIsTheSingleMetricPage() {
        render(width=839)
        compose.onNodeWithTag("measurement-metric-blood_pressure").assertDoesNotExist()
        compose.onNodeWithText("Log blood pressure",substring=false).assertExists()
    }
    @Test fun atBreakpointUsesCanonicalSplit() { render(width=840); compose.onNodeWithTag("measurement-metric-blood_pressure").assertIsSelected().assertIsDisplayed() }
    @Test fun tabletViewerCannotOpenReadingEditor() {
        render(role="viewer")
        compose.onNodeWithText("Log blood pressure",substring=false).assertDoesNotExist()
        compose.onNodeWithText("Data table",substring=false).performScrollTo().assertIsDisplayed()
        compose.onNodeWithTag("measurement-metric-weight").performClick()
        // The hero's figure is the weight's own ("78.4  kg" is the value-and-unit node, which only
        // the detail pane's hero draws).
        compose.awaitText("78.4  kg")
        compose.onNodeWithText("Log weight",substring=false).assertDoesNotExist()
        Assert.assertEquals(0,navigation)
    }
    @Test fun onlyTheListPaneCarriesTheShellBack() {
        render(back={ navigation++ })
        compose.onAllNodesWithContentDescription("Back").assertCountEquals(1)
    }
    @Test fun thePhonePageKeepsTheShellBack() {
        render(width=839,back={ navigation++ })
        compose.onAllNodesWithContentDescription("Back").assertCountEquals(1)
    }
}
