package com.dossiermd.ui

import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.unit.dp
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RegimenRedesignScreenshotTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val day = LocalDate.of(2026,9,7)
    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        api = FakeApi()
        api.on("families/$FAMILY_ID/members", """[
          {"id":"mem-1","display_name":"Maya Ellison","is_self":true},
          {"id":"mem-2","display_name":"Robert Ellison"},
          {"id":"linked","display_name":"Linked person","linked_unit_name":"Other account"}]""")
        api.onQuery("families/$FAMILY_ID/supplements", mapOf("kind" to "medication"), """[
          {"id":"lisinopril","member_id":"mem-2","kind":"medication","active":true,"name":"Lisinopril","dose":10,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","timing":"morning","intake_timing":"with_food","reminder_times":["08:00"]},
          {"id":"metformin","member_id":"mem-1","kind":"medication","active":true,"name":"Metformin","dose":500,"dose_unit":"mg","frequency":"twice_daily","target_per_day":2,"started_on":"2026-08-01","timing":"evening","reminder_times":["08:00","18:00"]},
          {"id":"private","member_id":"mem-2","kind":"medication","active":true,"name":"Private regimen","frequency":"daily","target_per_day":1,"exclude_from_processing":true},
          {"id":"linkedmed","member_id":"linked","kind":"medication","active":true,"name":"Linked regimen","frequency":"daily","target_per_day":1},
          {"id":"stopped","member_id":"mem-1","kind":"medication","active":false,"name":"Finished antibiotic","frequency":"daily","ended_on":"2026-08-31"}]""")
        api.onQuery("families/$FAMILY_ID/supplements", mapOf("kind" to "supplement"), """[
          {"id":"vitd","member_id":"mem-1","kind":"supplement","active":true,"name":"Vitamin D3","dose":1000,"dose_unit":"IU","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","timing":"morning","intake_timing":"with_food","reminder_times":["08:30"]},
          {"id":"magnesium","member_id":"mem-1","kind":"supplement","active":true,"name":"Magnesium glycinate","dose":200,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","timing":"bedtime","reminder_times":["22:00"]},
          {"id":"prn","member_id":"mem-1","kind":"supplement","active":true,"name":"Creatine","dose":5,"dose_unit":"g","frequency":"as_needed","target_per_day":null}]""")
        val historical = (0 until 49).flatMap { n -> listOf("lisinopril","metformin","vitd").map { id ->
            """{"id":"$id-$n","supplement_id":"$id","member_id":"mem-1","taken_on":"${day.minusDays(n.toLong())}","taken_at":"${day.minusDays(n.toLong())}T08:30:00Z"}"""
        } }
        api.on("families/$FAMILY_ID/supplement-intakes", "[${historical.joinToString(",")}]")
        api.onQuery("families/$FAMILY_ID/supplement-intakes", mapOf("start" to day.toString(), "end" to day.toString()),
            "[${historical.take(3).joinToString(",")}]")
        api.on("families/$FAMILY_ID/supplements/metformin/log",
            """{"id":"new","supplement_id":"metformin","member_id":"mem-1","taken_on":"2026-09-07"}""")
    }
    @After fun teardown() { api.stop(); ActivePerson.memberId = null; PendingAdd.target = null }
    private fun render(kind: String = "medication", theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f, role: String = "owner") {
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 412, heightDp = 892, theme = theme, fontScale = scale) {
            SupplementsScreen(vm, testSession(role = role), kind, day = day, captureInstant = { "2026-09-07T12:00:00Z" })
        }
        compose.awaitText(if(kind == "medication") "Adherence · 7 weeks" else "Adherence · 30 days")
        // The independent exact-history request can finish before today's intake request.
        // Wait for confirmed daily progress before interacting with its enabled bulk action.
        compose.awaitText(if(kind == "medication") "2 of 3 taken · everyone"
            else "1 of 2 scheduled doses taken · Maya Ellison")
        // The other kind's regimens are a third independent read. Capturing before it lands drops
        // this section, moving the page by about 4% of the frame.
        compose.awaitText(if(kind == "medication") "Supplements logged today" else "Medications logged today")
    }

    @Test fun `medication everyone checklist keeps actual people and filters private linked data`() {
        render()
        compose.shows("Lisinopril 10 mg")
        compose.onAllNodesWithText("Metformin 500 mg").assertCountEquals(2)
        compose.onNodeWithText("Private regimen").assertDoesNotExist()
        compose.onNodeWithText("Linked regimen").assertDoesNotExist()
        // The pinned footer carries the screen's ONE add control, on the landing view and at
        // every font size. Hiding it behind the "All regimens" segment was the owner's
        // "the app does not let you set new medication records".
        compose.onAllNodesWithText("Add medication").assertCountEquals(1)
        compose.onNodeWithText("Add medication").assertIsDisplayed()
        val firstDose = compose.onNodeWithText("Lisinopril 10 mg").getUnclippedBoundsInRoot()
        val secondDose = compose.onAllNodesWithText("Metformin 500 mg")[0].getUnclippedBoundsInRoot()
        Assert.assertTrue("The first dose starts within the reference first fold", firstDose.top.value < 205f)
        Assert.assertTrue("Dose cards retain the reference's compact vertical rhythm",
            secondDose.top.value - firstDose.top.value <= 76f)
        compose.capture("screen-regimen-today")
    }

    @Test fun medicationAllRegimens() {
        render()
        compose.onNodeWithText("All regimens").performClick()
        compose.awaitText("Finished antibiotic")
        // The titration tracker fetches its own analysis when this view mounts and draws a loader
        // until it lands, so "Finished antibiotic" is not enough to settle the picture.
        compose.awaitNoLoader()
        compose.capture("screen-regimen-all")
    }

    @Test fun stoppedRegimenDateUpdatesWithTheMountedAccountFormat() {
        try {
            render()
            compose.onNodeWithText("All regimens").performClick()
            compose.awaitText("Finished antibiotic")
            compose.runOnIdle { DateFormatPrefs.apply(AccountFormatPreferences(country = "GB", timezone = "UTC"), DisplayRuntime("en-US", "UTC")) }
            compose.onNodeWithText("Stopped taking 31/08/2026", substring = true).assertExists()
            compose.runOnIdle { DateFormatPrefs.apply(AccountFormatPreferences(country = "US", timezone = "UTC"), DisplayRuntime("en-GB", "UTC")) }
            compose.onNodeWithText("Stopped taking 08/31/2026", substring = true).assertExists()
        } finally { DateFormatPrefs.clear() }
    }

    @Test fun `supplements match today checklist`() {
        render(kind = "supplement")
        compose.awaitText("Vitamin D3 1000 IU")
        compose.capture("screen-supplements-today")
    }

    @Test fun `supplement quick add is consumed once and opens the selected persons form`() {
        PendingAdd.target = "supplement"
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            SupplementsScreen(vm, testSession(), kind = "supplement", day = day)
        }
        compose.awaitText("Custom")
        compose.onNode(isDialog()).assertExists()
        Assert.assertNull(PendingAdd.target)
        compose.onNodeWithContentDescription("Close").performClick()
        compose.awaitText("Vitamin D3 1000 IU")
        compose.onNode(isDialog()).assertDoesNotExist()
        Assert.assertFalse(api.requests.any { it.startsWith("POST ") })
    }

    @Test fun `supplement compact header retains add and bulk confirmation actions`() {
        api.on("families/$FAMILY_ID/usage", """{"default_private":false}""")
        render(kind = "supplement")
        // Add is the pinned footer; the kebab holds only what the footer does not, so opening
        // it must not produce a second "Add supplement".
        compose.onAllNodesWithText("Add supplement").assertCountEquals(1)
        compose.onNodeWithContentDescription("Supplement actions").performClick()
        compose.onAllNodesWithText("Add supplement").assertCountEquals(1)
        compose.onNodeWithText("Mark all taken").performClick()
        compose.awaitText("Mark taken")
        compose.onNodeWithText("Cancel").performClick()
        Assert.assertFalse(api.requests.any { it.startsWith("POST ") })
        compose.onNodeWithText("Add supplement").performClick()
        compose.awaitText("Custom")
        compose.onNode(isDialog()).assertExists()
        compose.onNodeWithText("Custom").performClick()
        compose.onNodeWithText("Name").assertExists()
        compose.onNodeWithContentDescription("Close").performClick()
        compose.onNodeWithText("Vitamin D3 1000 IU").assertExists()
    }

    @Test fun `supplements dark and large text retain checklist and menu reachability`() {
        render(kind = "supplement", theme = ThemeMode.DARK, scale = 2f)
        compose.capture("screen-supplements-dark-large")
        compose.onNodeWithText("Magnesium glycinate 200 mg").performScrollTo().assertIsDisplayed()
        // The pinned footer keeps Add reachable at 2x without scrolling the checklist to its end.
        compose.onNodeWithText("Add supplement").assertIsDisplayed()
        compose.onNodeWithContentDescription("Supplement actions").performClick()
        compose.onAllNodesWithText("Add supplement").assertCountEquals(1)
        compose.onNodeWithText("Mark all taken").assertIsDisplayed()
    }

    @Test fun supplementActionsDarkLarge() {
        render(kind = "supplement", theme = ThemeMode.DARK, scale = 2f)
        compose.onNodeWithText("Magnesium glycinate 200 mg").performScrollTo().assertIsDisplayed()
        compose.onNodeWithContentDescription("Supplement actions").performClick()
        compose.onAllNodesWithText("Add supplement").assertCountEquals(1)
        compose.onNodeWithText("Mark all taken").assertIsDisplayed()
        compose.capture("screen-supplements-actions-dark-large")
    }

    @Test fun `supplement viewer has no management menu`() {
        render(kind = "supplement", theme = ThemeMode.DARK, role = "viewer")
        compose.onNodeWithContentDescription("Supplement actions").assertDoesNotExist()
        compose.capture("screen-supplements-dark-viewer")
        Assert.assertFalse(api.requests.any { it.startsWith("POST ") })
    }

    @Test fun `regimen dark keeps compact contrast`() {
        render(theme = ThemeMode.DARK)
        compose.capture("screen-regimen-dark")
    }

    @Test fun `regimen large type retains complete dose timing and management actions`() {
        render(scale = 2f)
        // Add stays in the pinned footer at 2x, and the ONE person switcher stays a chip rather
        // than becoming a second, hand-rolled list inside the actions menu.
        compose.onNodeWithText("Add medication").assertIsDisplayed()
        // The chip lives in the header, which does not scroll — one switcher, not a second
        // hand-rolled list inside the actions menu.
        compose.onNodeWithText("Everyone").assertIsDisplayed()
        compose.onNodeWithText("Lisinopril 10 mg").performScrollTo()
        val layouts = mutableListOf<androidx.compose.ui.text.TextLayoutResult>()
        compose.onNodeWithText("Lisinopril 10 mg", useUnmergedTree = true)
            .performSemanticsAction(androidx.compose.ui.semantics.SemanticsActions.GetTextLayoutResult) { it(layouts) }
        val layout = layouts.single()
        Assert.assertEquals("Lisinopril 10 mg".length, layout.getLineEnd(layout.lineCount - 1, visibleEnd = true))
        Assert.assertFalse(layout.didOverflowHeight)
        Assert.assertFalse((0 until layout.lineCount).any(layout::isLineEllipsized))
        compose.capture("screen-regimen-large")
        compose.onNodeWithContentDescription("Log dose · Metformin").performScrollTo()
        // The menu carries only what the footer does not.
        compose.onNodeWithContentDescription("Medication actions").performClick()
        compose.onAllNodesWithText("Add medication").assertCountEquals(1)
        compose.onNodeWithText("Mark all taken").assertIsDisplayed()
    }

    @Test fun earlierAndRemoveDoseHave48DpTargetsAndOpeningEarlierDoesNotWrite() {
        render(scale = 2f)
        compose.onNodeWithText("Add medication").assertWidthIsAtLeast(48.dp).assertHeightIsAtLeast(48.dp)
        // Twice daily: both of today's Metformin dose rows open the same regimen detail.
        compose.onAllNodes(hasContentDescription("Metformin 500 mg", substring = true) and hasClickAction())
            .onFirst().performScrollTo().performClick()
        compose.awaitText("Earlier…")
        compose.onNodeWithText("Earlier…").assertWidthIsAtLeast(48.dp).assertHeightIsAtLeast(48.dp)
        compose.onAllNodes(hasContentDescription("Remove dose logged", substring = true)).onFirst()
            .assertWidthIsAtLeast(48.dp).assertHeightIsAtLeast(48.dp)
        compose.onNodeWithText("Earlier…").performClick()
        compose.awaitText("Log earlier dose")
        compose.onNodeWithText("Cancel").performClick()
        compose.onNodeWithText("Log earlier dose").assertDoesNotExist()
        Assert.assertTrue(api.requests.none { it.startsWith("POST ") || it.startsWith("DELETE ") })
    }

    @Test fun regimenLargeDue() {
        render(scale = 2f)
        compose.onNodeWithContentDescription("Log dose · Metformin").performScrollTo()
        compose.capture("screen-regimen-large-due")
    }

    @Test fun `stop confirmation cancels without writes and confirms exactly one patch`() {
        api.on("families/$FAMILY_ID/supplements/metformin",
            """{"id":"metformin","member_id":"mem-1","kind":"medication","active":false,"name":"Metformin","frequency":"daily"}""")
        render()
        compose.onNodeWithText("All regimens").performClick()
        compose.awaitText("Finished antibiotic")
        compose.onNodeWithText("Metformin").performClick()
        compose.onNodeWithText("Stop taking").performScrollTo().performClick()
        compose.awaitText("Stop taking Metformin? Reminders will stop. Your dose history will be kept.")
        compose.onNodeWithText("Keep taking").performClick()
        Assert.assertFalse(api.requests.any { it.startsWith("PATCH ") })
        compose.onNodeWithText("Stop taking").performScrollTo().performClick()
        compose.onNode(hasText("Stop taking") and hasClickAction() and hasAnyAncestor(isDialog())).performClick()
        compose.waitUntil(5000) { api.requests.count { it == "PATCH families/$FAMILY_ID/supplements/metformin" } == 1 }
        val patch = api.requestBodies.single { it.first == "PATCH" }
        Assert.assertFalse(com.google.gson.JsonParser.parseString(patch.third).asJsonObject["active"].asBoolean)
        Assert.assertFalse(api.requests.any { it.startsWith("DELETE ") || it.startsWith("POST ") })
    }

    @Test fun `one checklist action makes one additive intake request`() {
        render()
        compose.onNodeWithContentDescription("Log dose · Metformin").performScrollTo().performClick()
        compose.waitUntil(5000) { api.requests.count { it == "POST families/$FAMILY_ID/supplements/metformin/log" } == 1 }
        compose.waitForIdle()
        Assert.assertEquals(1, api.requests.count { it == "POST families/$FAMILY_ID/supplements/metformin/log" })
    }

    @Test fun `bulk undo makes no dose write`() {
        render()
        // "Mark all taken" moved into the header's kebab at every text size now
        // — it no longer shares `trailing` with the chip as a text button.
        compose.onNodeWithContentDescription("Medication actions").performClick()
        compose.onNodeWithText("Mark all taken").assertIsEnabled().performClick()
        compose.awaitText("Mark taken")
        // Freeze only the undo timer; allow Android's confirmation window to render normally.
        compose.mainClock.autoAdvance = false
        compose.onNodeWithText("Mark taken").assertIsEnabled().performClick()
        compose.mainClock.advanceTimeUntil(timeoutMillis = 2000) {
            compose.onAllNodesWithText("Undo").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Undo").performClick()
        compose.mainClock.advanceTimeBy(6000)
        compose.waitForIdle()
        Assert.assertFalse(api.requests.any { it.startsWith("POST ") })
        compose.mainClock.autoAdvance = true
    }

    @Test fun `viewer cannot log or add even in empty state`() {
        api.onQuery("families/$FAMILY_ID/supplements", mapOf("kind" to "medication"), "[]")
        val vm = testViewModel(api.repository())
        compose.renderScreen { SupplementsScreen(vm, testSession(role = "viewer"), "medication", day = day) }
        // The empty state is the shared PageSetup, which degrades to a plain preview for a
        // read-only session: no primary, no Skip, and no pinned Add footer either.
        compose.awaitText("No medications yet")
        compose.onNodeWithText("Add medication").assertDoesNotExist()
        compose.onNodeWithText("Add your current medications").assertDoesNotExist()
        compose.onNodeWithText("Skip for now").assertDoesNotExist()
        Assert.assertFalse(api.requests.any { it.startsWith("POST ") })
    }

    @Test fun `recoverable non-authorization dose failure keeps visible recovery message`() {
        // A definite refusal: a 5xx is a lost answer, HELD with Retry
        // (DoseLogState.RetainedDoses), not counted into the outcome sentence.
        api.on("families/$FAMILY_ID/supplements/metformin/log", """{"detail":"Rejected"}""", statusCode = 422)
        render()
        compose.onNodeWithContentDescription("Log dose · Metformin").performScrollTo().performClick()
        compose.awaitText("0 doses saved; 1 couldn't be saved. Check the history before retrying.")
    }

    @Test fun `everyone add opens the form for a real person with the switcher in it`() {
        api.on("families/$FAMILY_ID/usage", """{"default_private":false}""")
        render()
        // Same one control on both views — no hidden segment to discover first.
        compose.onAllNodesWithText("Add medication").assertCountEquals(1)
        compose.onNodeWithText("All regimens").performClick()
        compose.awaitText("Finished antibiotic")
        compose.onAllNodesWithText("Add medication").assertCountEquals(1)
        compose.onNodeWithText("Add medication").performClick()

        // No separate "Who is this medication for?" step: the form opens for the active person
        // and carries the shared person switcher, like every other add flow.
        compose.awaitText("Custom")
        // The copy table uses the same add wording for title and action.
        compose.onNode(
            hasText("Add medication", substring = false) and
                SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Button) and
                hasAnyAncestor(isDialog()),
        ).assertExists()
        compose.onNode(
            hasText("Maya", substring = true) and hasAnyAncestor(isDialog()),
        ).assertExists()
        compose.onNodeWithText("Who is this medication for?").assertDoesNotExist()
        compose.onNodeWithContentDescription("Close").performClick()
    }
    @Test fun `explicit member scope defensively hides another persons response rows`() {
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            SupplementsScreen(vm, testSession(), "medication", preselectMemberId = "mem-1", day = day)
        }
        compose.awaitText("Adherence · 7 weeks")
        compose.settleFakeApi()
        compose.onAllNodesWithText("Metformin 500 mg").assertCountEquals(2)
        compose.onNodeWithText("Lisinopril 10 mg").assertDoesNotExist()
        compose.onNodeWithText("Private regimen").assertDoesNotExist()
    }

}
