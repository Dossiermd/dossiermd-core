package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.ComposeContentTestRule
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.google.gson.JsonParser
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** The confirm button of "Remove your range?" - not the editor's own "Remove my range" link, which has the same text. */
internal fun removeConfirmMatcher() = hasText(RangeCopy.REMOVE_RANGE) and hasAnyAncestor(
    hasContentDescription("${RangeCopy.REMOVE_CONFIRM_TITLE}. ${RangeCopy.REMOVE_CONFIRM_BODY}"),
)

internal fun ComposeContentTestRule.removeConfirmButton() = onNode(removeConfirmMatcher())

/** Open the confirmation from the editor and wait for it. */
internal fun ComposeContentTestRule.askToRemoveRange() {
    onNodeWithText(RangeCopy.REMOVE_RANGE).performClick()
    awaitText(RangeCopy.REMOVE_CONFIRM_TITLE)
    waitUntilShowing(10_000) { onAllNodes(removeConfirmMatcher()).fetchSemanticsNodes().isNotEmpty() }
}

/**
 * User-owned ranges: the editor opens on the delivered suggestion (only for a person with no bounds),
 * "Use suggested range" fills only what the person has not set, and "Remove my range" asks first and
 * keeps a favourite's star. Twin: web EditRangeDialog tests, iOS RangeEditorTests.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class RangeEditorSuggestionTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val rangesPath = "$base/metric-ranges"

    @Before fun setup() { api = FakeApi(); ActivePerson.memberId = "mem-1"; OfflineState.markOnline() }
    @After fun close() { ActivePerson.memberId = null; OfflineState.markOnline(); api.stop() }

    private fun suggestion() = ResolvedRangeOut(
        low = 90.0, high = 120.0, value2_low = 60.0, value2_high = 80.0, unit = "mmHg", label = "General reference",
        states = RangeStatesOut(low = "available", high = "available", target = "absent", value2_low = "available", value2_high = "available"),
    )

    private fun open(override: MetricRangeOut?, suggested: ResolvedRangeOut?, summaryDelivered: Boolean = false, minor: Boolean = false) {
        val repo = api.repository()
        compose.renderScreen {
            EditRangeDialog(repo, FAMILY_ID, "mem-1", "Alex", "blood_pressure", null, "mmHg", override, {}, {},
                suggested = suggested, summaryDelivered = summaryDelivered, minor = minor)
        }
        compose.awaitText("Reference range · Blood pressure")
    }

    private fun lastPut() = JsonParser.parseString(api.requestBodies.last { it.first == "PUT" && it.second == rangesPath }.third).asJsonObject

    @Test fun theEditorShowsTheSuggestionNoteAndKeepsTheBlankSidesOfAPersonWithBoundsBlank() {
        val own = MetricRangeOut(id = "r1", member_id = "mem-1", metric_type = "blood_pressure", unit = "mmHg", low = 100.0)
        open(own, suggestion(), summaryDelivered = true)
        compose.awaitText(
            "Suggested: 90–120/60–80 mmHg — General adult reference. This is general information, not medical advice. " +
                "Use the range your clinician gave you if you have one.",
        )
        compose.onNodeWithText("Use suggested range").assertIsDisplayed()
        compose.onNodeWithText("Remove my range").assertIsDisplayed()
        // The person's own side is shown; their blank sides STAY blank - Use suggested range fills them.
        compose.onNodeWithText("Systolic low (mmHg)").assertTextContains("100")
        compose.onNodeWithText("Systolic high (mmHg)").assert(!hasText("120", substring = true))
        compose.onNodeWithText("Diastolic low (mmHg)").assert(!hasText("60", substring = true))
        compose.onNodeWithText("Diastolic high (mmHg)").assert(!hasText("80", substring = true))
        compose.onNodeWithText("Leave a field blank for no limit on that side.", substring = true).assertExists()
    }

    @Test fun aPersonWithNoBoundsOpensOnTheDeliveredSuggestion() {
        open(null, suggestion(), summaryDelivered = true)
        compose.onNodeWithText("Systolic low (mmHg)").assertTextContains("90")
        compose.onNodeWithText("Systolic high (mmHg)").assertTextContains("120")
        compose.onNodeWithText("Diastolic low (mmHg)").assertTextContains("60")
        compose.onNodeWithText("Diastolic high (mmHg)").assertTextContains("80")
        compose.onNodeWithText("Use suggested range").assertIsDisplayed()
    }

    // A delivered summary with no suggestion (temperature, resting heart rate, INR …) pre-fills NOTHING.
    @Test fun aDeliveredSummaryWithoutASuggestionPrefillsNothingAndShowsNoNote() {
        open(null, null, summaryDelivered = true)
        compose.onNodeWithText("Systolic low (mmHg)").assert(!hasText("90", substring = true))
        compose.onNodeWithText("Systolic high (mmHg)").assert(!hasText("120", substring = true))
        compose.onAllNodesWithText("Suggested:", substring = true).assertCountEquals(0)
        compose.onAllNodesWithText("Use suggested range").assertCountEquals(0)
    }

    // Offline / older server: no summary at all, so the built-in band fills the empty editor and says so.
    @Test fun noSummaryFallsBackToTheBuiltInBandWithItsGeneralSourceNote() {
        open(null, null, summaryDelivered = false)
        compose.awaitText(
            "Suggested: 90–120/60–80 mmHg — General adult reference. This is general information, not medical advice. " +
                "Use the range your clinician gave you if you have one.",
        )
        compose.onNodeWithText("Systolic low (mmHg)").assertTextContains("90")
        compose.onNodeWithText("Diastolic high (mmHg)").assertTextContains("80")
    }

    // The built-in band is an adult's: a child's editor opens empty, with nothing suggested.
    @Test fun noSummaryNeverOffersAChildTheBuiltInAdultBand() {
        open(null, null, summaryDelivered = false, minor = true)
        compose.onNodeWithText("Systolic low (mmHg)").assert(!hasText("90", substring = true))
        compose.onNodeWithText("Diastolic high (mmHg)").assert(!hasText("80", substring = true))
        compose.onAllNodesWithText("Suggested:", substring = true).assertCountEquals(0)
    }

    // The note shows whenever the suggestion has at least one edge (the person already set the other side).
    @Test fun aOneSidedSuggestionStillGetsItsSourceNote() {
        val oneSided = ResolvedRangeOut(
            low = 3.9, unit = "mmol/L", label = "General reference",
            states = RangeStatesOut(low = "available", high = "absent", target = "absent", value2_low = "absent", value2_high = "absent"),
        )
        val own = MetricRangeOut(id = "r1", member_id = "mem-1", metric_type = "blood_glucose", unit = "mmol/L", high = 10.0)
        val repo = api.repository()
        compose.renderScreen {
            EditRangeDialog(repo, FAMILY_ID, "mem-1", "Alex", "blood_glucose", null, "mmol/L", own, {}, {}, suggested = oneSided,
                summaryDelivered = true)
        }
        compose.awaitText(
            "Suggested: ≥ 3.9 mmol/L — General adult reference. This is general information, not medical advice. " +
                "Use the range your clinician gave you if you have one.",
        )
        compose.onNodeWithText("Use suggested range").assertIsDisplayed()
    }

    @Test fun useSuggestedRangeFillsOnlyTheUnsetComponentsAndKeepsTheTarget() {
        api.onMethod(rangesPath, "PUT", """{"id":"r1","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg"}""", 200)
        val own = MetricRangeOut(id = "r1", member_id = "mem-1", metric_type = "blood_pressure", unit = "mmHg", low = 100.0, target = 110.0)
        open(own, suggestion(), summaryDelivered = true)
        compose.onNodeWithText("Use suggested range").performClick()
        compose.waitUntilShowing(10_000) { api.requestBodies.any { it.first == "PUT" && it.second == rangesPath } }
        val body = lastPut()
        Assert.assertEquals(100.0, body["low"].asDouble, 0.0)
        Assert.assertEquals(120.0, body["high"].asDouble, 0.0)
        Assert.assertEquals(110.0, body["target"].asDouble, 0.0)
        Assert.assertEquals(60.0, body["value2_low"].asDouble, 0.0)
        Assert.assertEquals(80.0, body["value2_high"].asDouble, 0.0)
    }

    @Test fun removeMyRangeAsksFirstAndKeepItCancelsWithoutAnyRequest() {
        val own = MetricRangeOut(id = "r1", member_id = "mem-1", metric_type = "blood_pressure", unit = "mmHg", low = 100.0, high = 130.0)
        open(own, suggestion(), summaryDelivered = true)
        compose.askToRemoveRange()
        compose.awaitText(RangeCopy.REMOVE_CONFIRM_BODY)
        compose.onNodeWithText(RangeCopy.KEEP_RANGE).performClick()
        compose.waitUntilShowing(10_000) { compose.onAllNodesWithText(RangeCopy.REMOVE_CONFIRM_TITLE).fetchSemanticsNodes().isEmpty() }
        // Back in the editor, nothing was sent.
        compose.onNodeWithText("Reference range · Blood pressure").assertIsDisplayed()
        Assert.assertTrue(api.requests.none { it.startsWith("DELETE") || it.startsWith("PUT") })
    }

    @Test fun removeMyRangeOnAFavouriteKeepsTheStarWithAllBoundsNull() {
        api.onMethod(rangesPath, "PUT", """{"id":"r1","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","favorite":true}""", 200)
        val own = MetricRangeOut(id = "r1", member_id = "mem-1", metric_type = "blood_pressure", unit = "mmHg", low = 100.0, high = 130.0, favorite = true)
        open(own, suggestion(), summaryDelivered = true)
        compose.askToRemoveRange()
        compose.removeConfirmButton().performClick()
        compose.waitUntilShowing(10_000) { api.requestBodies.any { it.first == "PUT" && it.second == rangesPath } }
        val body = lastPut()
        listOf("low", "high", "target", "value2_low", "value2_high").forEach {
            Assert.assertTrue("$it must be cleared", !body.has(it) || body[it].isJsonNull)
        }
        Assert.assertFalse(api.requests.any { it.startsWith("DELETE") })
    }

    @Test fun noRangeAndNoSuggestionOffersNeitherShortcut() {
        open(null, null)
        compose.onAllNodesWithText("Use suggested range").assertCountEquals(0)
        compose.onAllNodesWithText("Remove my range").assertCountEquals(0)
        // Offline / older server: the built-in band still pre-fills so the editor is never empty.
        compose.onNodeWithText("Systolic low (mmHg)").assertTextContains("90")
    }

    @Test fun theChooseARangeButtonHasAnAccessibleNameAndFires() {
        var clicks = 0
        compose.renderScreen { ChooseRangeButton("Heart rate", onClick = { clicks++ }) }
        compose.awaitText("Choose a range")
        compose.onNodeWithContentDescription("Choose a range for Heart rate").performClick()
        Assert.assertEquals(1, clicks)
    }

    /** The person card's caption names any available edge; "No reference range" only when there is none. */
    @Test fun personCaptionNamesAOneSidedRange() {
        Assert.assertEquals("Range ≤ 10 mmol/L · your range",
            personRangeCaption(testDelivered("mmol/L", null, 10.0, label = "Personal target"), "mmol/L", true))
        Assert.assertEquals("Range ≥ 3.9 mmol/L · your range",
            personRangeCaption(testDelivered("mmol/L", 3.9, null, label = "Personal target"), "mmol/L", true))
        Assert.assertEquals("Range 3.9–7.8 mmol/L",
            personRangeCaption(testDelivered("mmol/L", 3.9, 7.8), "mmol/L", false))
        Assert.assertNull(personRangeCaption(testDelivered("mmol/L", null, null, target = 6.0, label = "Personal target"), "mmol/L", true))
        Assert.assertNull(personRangeCaption(null, "mmol/L", false))
    }
}
