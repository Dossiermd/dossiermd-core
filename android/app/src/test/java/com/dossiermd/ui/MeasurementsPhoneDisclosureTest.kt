package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.text.TextLayoutResult
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant
import java.time.LocalDate

/**
 * On a phone the metric screen hides nothing behind a disclosure: the chart is the hero,
 * the window is the menu on its card, and every action is reachable by name. It used to be a compact
 * overview whose chart and actions sat behind "Details ›" — and before that, behind a bare tap on an
 * unlabelled card.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class MeasurementsPhoneDisclosureTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val day = LocalDate.of(2026, 9, 8)
    private val now = Instant.parse("2026-09-08T12:00:00Z").toEpochMilli()
    private var data = 0
    private var logged: String? = null

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"; OfflineState.markOnline(); data = 0; logged = null
        api = FakeApi().withAdaptiveMeasurementFixture()
    }
    @After fun teardown() { api.stop(); ActivePerson.memberId = null; OfflineState.markOnline() }

    private fun render(theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = theme, fontScale = scale) {
            MeasurementsScreen(
                vm, testSession(onboarding = mapOf("measurements" to "done")),
                preselectMetric = "blood_pressure", currentDay = day, currentTimeMillis = now,
                onOpenData = { data++ }, onLogReading = { _, series, _ -> logged = series },
                readClock = { now },
            )
        }
        compose.awaitText("128/82")
    }

    @Test fun genericAnalyticsRendersTheRawReadingWindow() {
        render()
        compose.awaitText("Average BP")
        compose.onNodeWithText("Average BP").performScrollTo().assertIsDisplayed()
    }

    @Test fun theChartAndTheWindowNeedNoDisclosure() {
        render()
        compose.waitUntil(10_000) {
            compose.onAllNodesWithContentDescription("Measurement chart", substring = true)
                .fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithContentDescription("Time range, 90 days. Change").assertExists()
        compose.onNodeWithText("Details ›", substring = false).assertDoesNotExist()
        compose.awaitMeasurementDetail()
        compose.capture("measurements-phone-disclosure")
    }

    @Test fun everyActionIsReachableByName() {
        render()
        compose.onNodeWithText("Target range", substring = false).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Log blood pressure", substring = false).performScrollTo().performClick()
        Assert.assertEquals("blood_pressure", logged)
        compose.onNodeWithText("Data table", substring = false).performScrollTo().performClick()
        Assert.assertEquals(1, data)
    }

    @Test fun theEnlargedHeroKeepsTheWindowAndTheActionReachable() {
        render(ThemeMode.DARK, 2f)
        // At 2× the range pill takes its own line under the headline rather than squeezing it.
        compose.onNodeWithContentDescription("Time range, 90 days. Change").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Log blood pressure", substring = false).performScrollTo().assertIsDisplayed()
    }

    /** The analytics panel is on every visit now, so its stat figures must fit at 2×: a
     *  fixed-width cell clipped "129/82" to "129/8" — and "127–134 mmHg" lost its unit even at 1×. */
    @Test fun theEnlargedStatFiguresAreNotClipped() {
        render(ThemeMode.LIGHT, 2f)
        compose.awaitText("Average BP")
        // Blood pressure's key figures are pairs: Latest, Average and the
        // insight's Average BP. The paired Range is checked below — it may take a second line.
        fun layoutsOf(figure: String): List<TextLayoutResult> {
            // "128/82 mmHg" is also a Recent row's title: every node carrying the figure must fit.
            val nodes = compose.onAllNodesWithText(figure, substring = false, useUnmergedTree = true)
            val count = nodes.fetchSemanticsNodes().size
            Assert.assertTrue("\"$figure\" is not on the screen", count > 0)
            return (0 until count).map { i ->
                val layouts = mutableListOf<TextLayoutResult>()
                nodes[i].performScrollTo().fetchSemanticsNode()
                    .config[SemanticsActions.GetTextLayoutResult].action?.invoke(layouts)
                layouts.single()
            }
        }
        listOf("130/83", "128/82 mmHg", "130/83 mmHg").forEach { figure ->
            // The figure's whole one-line width fits the width its cell gave it. (`hasVisualOverflow`
            // is no test here: a one-line text is laid out at the full row width and then sized to
            // its content, which flags a width "overflow" that clips nothing.)
            layoutsOf(figure).forEach { layout ->
                Assert.assertTrue(
                    "\"$figure\" is clipped at 2×: needs ${layout.multiParagraph.intrinsics.maxIntrinsicWidth}px, has ${layout.size.width}px",
                    kotlin.math.ceil(layout.multiParagraph.intrinsics.maxIntrinsicWidth) <= layout.size.width &&
                        !layout.didOverflowHeight,
                )
            }
        }
        // The paired Range may wrap onto its second line; it may never be cut off.
        layoutsOf("127/80–134/86 mmHg").forEach { layout ->
            Assert.assertFalse("\"127/80–134/86 mmHg\" is clipped at 2×", layout.didOverflowHeight)
        }
    }
}
