package com.dossiermd.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.text.TextLayoutResult
import com.dossiermd.ui.design.DossierShell
import com.google.gson.JsonParser
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk=[36], application=android.app.Application::class)
class MedicationAdaptiveIntegrationTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val day = LocalDate.of(2026,9,7)
    private var opened = ""
    @Before fun setup() {
        api = FakeApi().withMedicationIntegrationFixture(day)
        ActivePerson.memberId = "mem-1"; PendingNav.route = null; PendingAdd.target = null
        api.on("families/$FAMILY_ID/members/mem-1", """{"id":"mem-1","display_name":"Maya Ellison","is_self":true}""")
        api.on("families/$FAMILY_ID/usage", "{}")
    }
    @After fun close() { api.stop(); ActivePerson.memberId=null; PendingNav.route=null; PendingAdd.target=null }

    @Test fun landscapeUsesRailWithReachableDoseRows() {
        render(width=900,height=412)
        val today = compose.onNode(hasText("Today") and isSelectable()).getUnclippedBoundsInRoot()
        val trends = compose.onNode(hasText("Track") and isSelectable()).getUnclippedBoundsInRoot()
        Assert.assertTrue(today.bottom < trends.top)
        // The scope is named ONCE in this header: the chip is the control that states it, and
        // the summary beside it counts the day rather than repeating the word.
        compose.onNodeWithText("2 of 3 today", substring = false).assertIsDisplayed()
        compose.onAllNodesWithText("Everyone", substring = false).assertCountEquals(1)
        // Compact landscape has no pinned footer, so its one add is the header control — and it
        // is labelled for what it does, not hidden inside a menu button reading "Log a dose".
        compose.onNodeWithContentDescription("Add medication").assertIsDisplayed()
        val firstRow = compose.onNode(
            hasContentDescription("Lisinopril 10 mg", substring = true) and isSelectable(),
        ).getUnclippedBoundsInRoot()
        val secondRow = compose.onAllNodes(
            hasContentDescription("Metformin 500 mg", substring = true) and isSelectable(),
        )[0].getUnclippedBoundsInRoot()
        compose.onNodeWithText("Select a regimen", substring = false).assertDoesNotExist()
        Assert.assertTrue(
            "Compact landscape keeps both dose cards on the same row: first=$firstRow second=$secondRow",
            kotlin.math.abs(firstRow.top.value - secondRow.top.value) <= 1f,
        )
        Assert.assertTrue(
            "Compact landscape gives each dose card its own column: first=$firstRow second=$secondRow",
            firstRow.right <= secondRow.left,
        )
        compose.captureExact("medications-shell-landscape")
        compose.onNodeWithContentDescription("Log dose · Metformin").performScrollTo().assertIsDisplayed()
        exposeDueStatus(412f)
        compose.captureExact("medications-shell-landscape-due")
        compose.onNodeWithText("Log a dose").assertIsDisplayed().performClick()
        compose.onNodeWithText("Log Metformin 500 mg").assertIsDisplayed()
        // One person switcher per screen, and in compact landscape it lives in the pinned header
        // beside the actions menu — so it is reachable without scrolling the checklist at all.
        // (It used to sit in the scrolling body, which is why this line once scrolled to it.)
        compose.onNodeWithText("Everyone", substring = false).assertIsDisplayed().performClick()
        val selectedRow = compose.onNode(
            hasContentDescription("Lisinopril 10 mg", substring = true) and isSelectable(),
        )
        selectedRow.performScrollTo().performClick()
        selectedRow.assertIsSelected()
        compose.awaitText("Regimen details")
        val selectedBounds = selectedRow.getUnclippedBoundsInRoot()
        val detailBounds = compose.onNode(hasText("Regimen details", substring = false)
            and SemanticsMatcher.keyIsDefined(SemanticsProperties.Heading))
            .assertIsDisplayed().getUnclippedBoundsInRoot()
        Assert.assertTrue(
            "A selected compact-landscape dose opens its detail to the right: row=$selectedBounds detail=$detailBounds",
            selectedBounds.right <= detailBounds.left,
        )
        compose.onAllNodesWithText("Metformin 500 mg", substring = false).assertCountEquals(2)
        compose.onNodeWithContentDescription("Add something").performClick()
        Assert.assertEquals("add", opened)
    }
    @Test fun intermediateScaleKeepsActualMedicationTiming() {
        render(scale=1.3f)
        compose.onNodeWithText("Lisinopril 10 mg").assertExists()
        compose.capture("medications-shell-130")
    }

    private fun textLayout(text: String): TextLayoutResult {
        val layouts = mutableListOf<TextLayoutResult>()
        compose.onNodeWithText(text, substring = false, useUnmergedTree = true)
            .fetchSemanticsNode().config[SemanticsActions.GetTextLayoutResult].action?.invoke(layouts)
        return layouts.single()
    }

    /** The eyebrow's whole one-line width fits the width its cell gave it, the way
     *  `MeasurementsPhoneDisclosureTest.theEnlargedStatFiguresAreNotClipped` checks — `ScreenHeader`
     *  gives it `maxLines = 1` + `TextOverflow.Ellipsis` unconditionally, so any shortfall here IS
     *  the "TRENDS · R…" truncation the review measured. */
    private fun assertEyebrowNotClipped(text: String) {
        val layout = textLayout(text)
        Assert.assertTrue(
            "\"$text\" is ellipsized: needs ${layout.multiParagraph.intrinsics.maxIntrinsicWidth}px, has ${layout.size.width}px",
            kotlin.math.ceil(layout.multiParagraph.intrinsics.maxIntrinsicWidth) <= layout.size.width,
        )
    }

    /** The title is DESIGNED to wrap onto two lines (`ScreenHeader`'s own comment: "wrap to two
     *  lines and then ellipsis — never one clipped line"), so a one-line-width check would fail on
     *  a legitimate wrap. What must never happen is a THIRD line or an ellipsis — `didOverflowHeight`
     *  is false only when every line it actually needed fit inside its two-line box. */
    private fun assertTitleNotClipped(text: String) {
        val layout = textLayout(text)
        Assert.assertFalse("\"$text\" overflows its two-line title box", layout.didOverflowHeight)
    }

    /** The chip used to share `trailing` with a "Mark all taken" text
     *  button, which crowded the serif title down to ~44dp at 412dp/1.3× — the exact render the
     *  review measured (`medications-shell-130`): the eyebrow cut to "TRENDS · R…" and the
     *  PROMINENT title wrapping. The bulk action now lives in the same compact kebab Supplements
     *  already uses, at every text size — trailing is the chip + one icon. */
    @Test fun theHeaderTitleAndEyebrowAreNotClippedAt13x() {
        render(scale = 1.3f)
        assertTitleNotClipped("Doses today")
        assertEyebrowNotClipped("TRACK · REGIMEN")
        compose.onNodeWithContentDescription("Medication actions").performClick()
        compose.onNodeWithText("Mark all taken", substring = false).assertIsDisplayed()
    }

    /** The same crowding, worse: the ≥840dp two-pane list pane is a fixed 340dp column regardless
     *  of the device's own width (SupplementsScreen.kt's own comment already warned "a third
     *  control there pushes the screen title into an ellipsis"). */
    @Test fun theHeaderTitleAndEyebrowAreNotClippedInThe340dpListPane() {
        render(width = 840, height = 900)
        assertTitleNotClipped("Doses today")
        assertEyebrowNotClipped("TRACK · REGIMEN")
        compose.onNodeWithContentDescription("Medication actions").performClick()
        compose.onNodeWithText("Mark all taken", substring = false).assertIsDisplayed()
    }
    @Test fun enlargedBarAndSingleDosePreserveWriteTarget() {
        render(scale=2f)
        compose.capture("medications-shell-200")
        compose.onNode(hasContentDescription("Track") and isSelectable()).assertIsSelected()
        compose.onNodeWithContentDescription("Log dose · Metformin").performScrollTo().assertIsDisplayed()
        exposeDueStatus(818f)
        compose.capture("medications-shell-200-due")
        compose.onNodeWithContentDescription("Log dose · Metformin").performClick()
        compose.waitUntil(20_000) { api.requestBodies.any { it.first=="POST" && it.second.endsWith("/metformin/log") } }
        val writes = api.requestBodies.filter { it.first=="POST" && it.second.endsWith("/metformin/log") }
        Assert.assertEquals(1, writes.size)
        val body = JsonParser.parseString(writes.single().third).asJsonObject
        Assert.assertFalse("Server derives the local day from the captured instant", body.has("taken_on"))
        Assert.assertEquals("2026-09-07T12:00:00Z", body["taken_at"].asString)
    }
    @Test fun longRegimenNameGivesWayToTheCompleteTrailingFigure() {
        val longName = "Hydrochlorothiazide / lisinopril 12.5 mg / 20 mg combination tablet"
        api.onQuery("families/$FAMILY_ID/supplements", mapOf("kind" to "medication"), """[
          {"id":"long","member_id":"mem-1","kind":"medication","active":true,"name":"$longName","dose":12.5,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","timing":"morning","intake_timing":"with_food","reminder_times":["08:00"],"adherence_30d":0.83}
        ]""")

        render(readyText = "0 of 1 taken · everyone")
        compose.onNodeWithText("All regimens", substring = false).performClick()
        compose.awaitText(longName)

        val title = compose.onNodeWithText(longName, substring = false, useUnmergedTree = true)
            .assertIsDisplayed().getUnclippedBoundsInRoot()
        val trail = compose.onNodeWithText("83% (30d)", substring = false, useUnmergedTree = true)
            .assertIsDisplayed().getUnclippedBoundsInRoot()
        Assert.assertTrue("The long title is limited to two standard lines: $title", (title.bottom - title.top).value <= 50f)
        Assert.assertTrue("The complete trailing figure remains to the right: title=$title trail=$trail", title.right <= trail.left)
        Assert.assertTrue("The trailing figure stays inside the viewport: $trail", trail.right.value <= 412f)
        // The All-regimens view now carries the titration tracker on the default scope, and its
        // analysis is a second request. Settle it before the capture: a spinner drawn at whatever
        // angle it happened to reach makes this golden differ on every re-record.
        compose.awaitNoLoader()
        // The tracker introduces itself once, around its one button — it used to carry three
        // near-identical sentences, which the default scope made visible on the default scope.
        compose.onAllNodesWithText("dose change", substring = true).assertCountEquals(1)
        compose.capture("actual-regimen-long-row")
    }

    @Test fun actualMainShellRoutesToMedicationRosterWithoutClockInjection() {
        PendingNav.route = "medications"
        val vm = testViewModel(api.repository())
        lateinit var back: androidx.activity.OnBackPressedDispatcher
        compose.renderScreen {
            back = androidx.activity.compose.LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            MainShell(vm, AuthState.LoggedIn(testSession()), foregroundServices=false, initialDestination=TRENDS_ROUTE)
        }
        compose.awaitText("Doses today")
        compose.onNode(hasText("Medications") and isSelectable()).assertIsSelected()
        compose.onNode(hasText("Supplements") and isSelectable()).assertExists()
        // The hub keeps its one row of sub-views and nothing above it: the Track group row is gone,
        // and the way to Journal, Assessments and the rest is Back to the Trends library.
        compose.onNode(hasText("Regimen") and isSelectable()).assertDoesNotExist()
        compose.onNode(hasText("Journal") and isSelectable()).assertDoesNotExist()
        compose.onNodeWithContentDescription("Back").assertIsDisplayed()
        // Exactly ONE person switcher: the regimen screen places its own (its scope carries
        // "Everyone"), so the shell stays out of this header rather than drawing a second chip
        // beside it.
        compose.onAllNodes(hasContentDescription("Switch person", substring = true)).assertCountEquals(1)
        compose.onNodeWithContentDescription("Showing Everyone. Switch person").assertExists()
        // The Today/All control is now the first body element, so it composes
        // only once the regimen list itself has loaded — wait for a due dose before scrolling to it.
        compose.awaitText("Lisinopril 10 mg")
        compose.onNodeWithText("All regimens",substring=false).performScrollTo().performClick()
        compose.awaitText("Lisinopril")
        compose.awaitText("Metformin")
        compose.onNode(hasText("Track") and isSelectable()).assertIsSelected()
        Assert.assertTrue(api.requestUrls.any { it.contains("/supplements?") && it.contains("kind=medication") })
        compose.runOnIdle { back.onBackPressed() }
        compose.awaitText("Everything tracked for")
        compose.onNode(hasText("Track") and isSelectable()).assertIsSelected()
        compose.onNodeWithText("Doses today").assertDoesNotExist()
    }
    /** Opened through a pushed route the shell supplies a Back ([com.dossiermd.ui.design.LocalScreenBack]).
     *  The regimen detail page draws its own (back to the list), so its header must not draw the
     *  shell's as well — two identical "Back" buttons that go to different places. */
    @Test fun aRegimenDetailOnAPushedRouteHasExactlyOneBack() {
        PendingNav.route = "medications"
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            MainShell(vm, AuthState.LoggedIn(testSession()), foregroundServices=false, initialDestination=TRENDS_ROUTE)
        }
        compose.awaitText("Doses today")
        compose.awaitText("Lisinopril 10 mg")
        compose.onAllNodesWithContentDescription("Back").assertCountEquals(1)
        compose.onAllNodes(hasContentDescription("Lisinopril 10 mg", substring = true) and hasClickAction())[0].performClick()
        compose.awaitText("Regimen details")
        compose.onAllNodesWithContentDescription("Back").assertCountEquals(1)
        // The one Back is the page's own: it returns to the list, not off the medications route.
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("Doses today")
        Assert.assertEquals(0, compose.countOf("Regimen details"))
    }
    private fun exposeDueStatus(viewportBottom: Float) {
        compose.onNode(SemanticsMatcher.keyIsDefined(SemanticsProperties.VerticalScrollAxisRange)).performSemanticsAction(SemanticsActions.ScrollBy) { it(0f, 300f) }
        compose.waitForIdle()
        compose.onNodeWithText("1 of 2 doses due", substring=false).assertIsDisplayed()
        val status = compose.onNodeWithText("1 of 2 doses due", substring=false).getUnclippedBoundsInRoot()
        Assert.assertTrue("Entire due status is above the bottom viewport edge", status.bottom.value <= viewportBottom)
    }
    private fun render(width:Int=412,height:Int=892,scale:Float=1f,readyText:String="2 of 3 taken · everyone") {
        val vm=testViewModel(api.repository())
        compose.renderScreen(widthDp=width,heightDp=height,fontScale=scale) {
            DossierShell(tabDestinations(),TRENDS_ROUTE,{opened=it.route},{opened="add"}) { padding ->
                Box(Modifier.fillMaxSize().padding(padding)) {
                    SupplementsScreen(vm,testSession(),kind="medication",day=day,captureInstant={"2026-09-07T12:00:00Z"})
                }
            }
        }
        if (width > height) {
            // The compact landscape reference omits adherence and the intro so both dose columns
            // fit above the fold; loaded rows are the truthful readiness signal in that layout.
            compose.awaitText("Lisinopril 10 mg")
            // Two taken medication doses, plus the fixture's Vitamin D under "Supplements logged today".
            compose.waitUntil(20_000) {
                compose.onAllNodesWithText("Taken", substring = true).fetchSemanticsNodes().size == 3 &&
                    compose.onAllNodesWithContentDescription("Log dose · Metformin").fetchSemanticsNodes().size == 1
            }
            compose.onNodeWithText("Adherence · 7 weeks").assertDoesNotExist()
        } else {
            compose.awaitText("Adherence · 7 weeks")
            compose.awaitText(readyText)
        }
        compose.waitForIdle()
    }
}
