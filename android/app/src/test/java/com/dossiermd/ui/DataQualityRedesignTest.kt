package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DataQualityRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private var destination = ""
    private val people = """[{"id":"mem-1","display_name":"Robert"},{"id":"mem-2","display_name":"Maya"}]"""
    private val quality = """{"documents_failed":2,"overdue_events":1,"members":[
      {"member_id":"mem-1","missing_demographics":["birth_year"],"domains":{"documents":{"count":12,"last":"2026-08-24"}}},
      {"member_id":"mem-2","is_deceased":true,"missing_demographics":["sex","birth_year"],"domains":{}}]}"""
    @Before fun setup() {
        api = FakeApi().on("families/$FAMILY_ID/members", people)
            .on("families/$FAMILY_ID/data-quality", quality)
    }
    @After fun teardown() = api.stop()
    private fun open(theme: ThemeMode = ThemeMode.LIGHT, font: Float = 1f) {
        val repo = api.repository()
        compose.renderScreen(theme = theme, fontScale = font) {
            DataQualityScreen(repo, testSession(), { destination = it },
                { destination = "documents" }, { destination = "calendar" }, today = java.time.LocalDate.parse("2026-08-24"))
        }
    }
    @Test fun realIssuesExplainNextStepAndNavigate() {
        open()
        compose.awaitText("Robert · missing details")
        compose.onNodeWithText("Maya · missing details").assertDoesNotExist()
        compose.capture("data-quality")
        compose.onNodeWithText("2 documents could not be processed").performClick()
        Assert.assertEquals("documents", destination)
        compose.onNodeWithText("1 overdue calendar event").performClick()
        Assert.assertEquals("calendar", destination)
        compose.onNodeWithText("Robert · missing details").performClick()
        Assert.assertEquals("mem-1", destination)
    }
    @Test fun darkIssuesRemainReadable() {
        open(ThemeMode.DARK)
        compose.awaitText("Robert · missing details")
        compose.capture("data-quality-dark")
    }
    @Test fun enlargedRowsKeepActionsAndFreshnessAccessible() {
        open(font = 2f)
        compose.awaitText("Robert · missing details")
        compose.capture("data-quality-large")
        compose.onNodeWithText("Robert · missing details").performScrollTo().performClick()
        Assert.assertEquals("mem-1", destination)
        // Freshness is a standing section now, not a disclosure to open.
        // Natural-case semantics text (the uppercase-semantics fix in `SectionLabel`).
        compose.onNodeWithText("Freshness by person").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Robert").performScrollTo().assertIsDisplayed()
        compose.onAllNodesWithText("Episodes").onFirst().performScrollTo()
        compose.onNodeWithText("12 · today").assertIsDisplayed()
        compose.capture("data-quality-large-freshness")
    }
    @Test fun freshnessTagsStaleRowsAndSaysWhenAnEntryHasNoDate() {
        api.on("families/$FAMILY_ID/data-quality", """{"members":[{"member_id":"mem-1","missing_demographics":[],"domains":{
          "labs":{"count":3},"sleep":{"count":4,"last":"2026-05-24"},"documents":{"count":12,"last":"2026-08-24"}}}]}""")
        open()
        compose.awaitText("Freshness by person")
        // The tag keeps the row's own wording rather than drawing it in capitals.
        compose.onNodeWithText("3 · no date").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("4 · 3 mo ago").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("12 · today").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("never", substring = true).assertDoesNotExist()
        compose.capture("data-quality-freshness")
    }
    @Test fun clearOnlyDescribesChecksActuallyPerformed() {
        api.on("families/$FAMILY_ID/data-quality", """{"members":[{"member_id":"mem-1","missing_demographics":[],"domains":{"documents":{"count":12}}}]}""")
        open()
        compose.awaitText("Profile details")
        compose.onNodeWithText("12 documents · no processing issues reported").assertExists()
        compose.onNodeWithText("No duplicates found", substring = true).assertDoesNotExist()
        compose.capture("data-quality-clear")
    }
    @Test fun impossibleDatesAndParentLoopsOpenThePersonDeceasedOrNot() {
        api.on("families/$FAMILY_ID/data-quality", """{"members":[
          {"member_id":"mem-1","missing_demographics":[],"problems":["ancestry_loop"],"domains":{}},
          {"member_id":"mem-2","is_deceased":true,"missing_demographics":[],"problems":["impossible_dates"],"domains":{}}]}""")
        open()
        compose.awaitText("Maya · impossible dates")
        compose.onNodeWithText("Profile details").assertDoesNotExist()
        compose.onNodeWithText("Maya · impossible dates").performClick()
        Assert.assertEquals("mem-2", destination)
        compose.onNodeWithText("Robert · recorded as their own ancestor").performClick()
        Assert.assertEquals("mem-1", destination)
    }
    @Test fun failedPeopleDoesNotPresentProfileAsClearAndCanRetry() {
        api.on("families/$FAMILY_ID/members", "{}", statusCode = 503)
        open()
        compose.awaitText("Could not load people. Profile details may need attention.")
        compose.onNodeWithText("Profile details").assertDoesNotExist()
        api.on("families/$FAMILY_ID/members", people)
        compose.onNodeWithText("Retry people").performScrollTo().performClick()
        compose.awaitText("Robert · missing details")
    }
    @Test fun failedQualityHasRecoverableError() {
        api.on("families/$FAMILY_ID/data-quality", "{}", statusCode = 503)
        open()
        compose.awaitText("Could not check your records.")
        compose.onNodeWithText("No issues reported by these checks").assertDoesNotExist()
        api.on("families/$FAMILY_ID/data-quality", quality)
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("Robert · missing details")
    }
    // Singular counts must agree ("1 document…", not "1 documents…").
    @Test fun singularCountsArePluralisedCorrectly() {
        api.on(
            "families/$FAMILY_ID/data-quality",
            """{"documents_failed":1,"documents_pending":1,"documents_skipped":1,"overdue_events":1,"members":[]}""",
        )
        open()
        compose.awaitText("1 document could not be processed")
        compose.onNodeWithText("1 documents could not be processed").assertDoesNotExist()
        compose.shows("1 document awaiting processing")
        compose.onNodeWithText("1 documents awaiting processing").assertDoesNotExist()
        compose.shows("1 document without readable text")
        compose.onNodeWithText("1 documents without readable text").assertDoesNotExist()
        compose.shows("1 overdue calendar event")
        compose.onNodeWithText("1 overdue calendar events").assertDoesNotExist()
    }
}
