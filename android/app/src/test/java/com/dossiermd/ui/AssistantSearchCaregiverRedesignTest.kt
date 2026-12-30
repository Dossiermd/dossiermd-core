package com.dossiermd.ui

import androidx.compose.ui.test.*


import androidx.compose.ui.test.isEnabled

import androidx.compose.ui.test.hasText

import androidx.compose.ui.test.assertIsDisplayed

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.performTextInput
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.JsonParser
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class AssistantSearchCaregiverRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private var opened = ""
    private val streamPath = "families/$FAMILY_ID/assistant/chat/stream"
    private val searchPath = "families/$FAMILY_ID/search"
    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true},{"id":"mem-2","display_name":"Robert Ellison"}]""")
        api.on("families/$FAMILY_ID/assistant/threads", "[]")
        api.on("families/$FAMILY_ID/caregiver/overview", """{"generated_on":"2026-08-30","adherence_window_days":14,"members":[
          {"member_id":"mem-2","member_name":"Robert Ellison","overdue_reminders":2,"upcoming_events":3,"abnormal_labs_recent":4,"critical_labs_recent":1,"labs_recent":9,"supplements_tracked":5,"supplements_assessed":4,"supplements_unassessed":1,"supplements_behind":2,"supplement_adherence":0.65,"supplement_adherence_window_days":28,"last_lab_on":"2026-08-14","last_appointment_on":"2026-07-02"},
          {"member_id":"mem-1","member_name":"Maya Ellison","is_self":true,"overdue_reminders":0,"upcoming_events":1,"abnormal_labs_recent":0,"critical_labs_recent":0,"supplements_tracked":3,"supplements_assessed":3,"supplements_unassessed":0,"supplements_behind":0,"supplement_adherence":0.92},
          {"member_id":"mem-3","member_name":"Theo Ellison","supplements_tracked":0,"supplements_behind":0}
        ]}""")
    }
    @After fun stop() = api.stop()

    private fun answer() = api.on(streamPath, "data: {\"type\":\"token\",\"text\":\"Two results are outside their reference range. **HbA1c 6.4%** and **LDL 4.2 mmol/L** are above this panel's ranges.\"}\n\ndata: {\"type\":\"done\",\"thread_id\":\"thread-1\",\"citations\":[{\"kind\":\"document\",\"source_id\":\"doc-1\",\"source\":\"Lab report · 14 Aug 2026\"},{\"kind\":\"lab_panel\",\"source_id\":\"panel-1\",\"source\":\"Lipid panel · 14 Aug 2026\"}]}\n\n")
    private fun assistant(name: String, theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f, populated: Boolean = true, contrast: Boolean = false) {
        answer()
        compose.renderScreen(theme = theme, fontScale = scale) {
            DossierMDTheme(mode = theme, highContrast = contrast) {
                AssistantScreen(api.repository(), testSession(), onOpenDocument = { opened = it }, initialMemberId = "mem-1")
            }
        }
        compose.awaitText("Summarise my recent lab results")
        compose.awaitText("Ask about: Maya Ellison")
        if (populated) {
            compose.onNodeWithText("Summarise my recent lab results", substring = false).performScrollTo().performClick()
            compose.awaitText("Which vaccinations are on record?")
            settleAssistantChrome()
            // Pin the final suggestion after asynchronous auto-scroll. The final answer
            // can be present in semantics before the list reaches its settled viewport.
            compose.onNodeWithText("Which vaccinations are on record?", substring = false).performScrollTo()
            compose.waitForIdle()
        } else settleAssistantChrome()
        compose.capture(name)
    }
    private fun settleAssistantChrome() {
        compose.waitUntil(20_000) {
            compose.onAllNodes(hasText("New") and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        compose.waitForIdle()
        compose.onNodeWithText("Assistant", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Answers come only from your records and cite their sources. Not medical advice.", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Ask about your records…", substring = false).assertIsDisplayed()
    }
    @Test fun assistantLightAndCitation() {
        assistant("screen-assistant-redesign")
        compose.onNodeWithText("Lab report · 14 Aug 2026", substring = false).performScrollTo()
        compose.waitForIdle()
        compose.onNodeWithText("Lab report · 14 Aug 2026", substring = false).performClick()
        assertEquals("doc-1", opened)
    }
    @Test fun assistantHighContrastCitationAndComposer() {
        assistant("assistant-high-contrast", contrast = true)
        compose.onNodeWithText("Lab report · 14 Aug 2026", substring = false).performScrollTo().performClick()
        assertEquals("doc-1", opened)
        compose.onNodeWithText("Ask about your records…", substring = false).performTextInput("Explain this panel")
        compose.onNodeWithText("Explain this panel", substring = false).assertIsDisplayed()
    }
    @Test fun assistantDarkHighContrast() = assistant("assistant-dark-high-contrast", ThemeMode.DARK, contrast = true)
    @Test fun assistantLargeHighContrast() {
        assistant("assistant-large-high-contrast", scale = 2f, contrast = true)
        compose.onNode(hasScrollToNodeAction()).performScrollToNode(hasText("Summarise my recent lab results"))
        settleAssistantChrome()
        compose.capture("assistant-large-high-contrast-question")
    }
    @Test fun assistantHighContrastFailureRetry() {
        api.on(streamPath, "data: {\"type\":\"error\",\"message\":\"Unavailable\"}\n\n")
        compose.renderScreen(theme = ThemeMode.DARK) {
            DossierMDTheme(mode = ThemeMode.DARK, highContrast = true) {
                AssistantScreen(api.repository(), testSession(), initialMemberId = "mem-1")
            }
        }
        compose.awaitText("Which vaccinations are on record?")
        compose.onNodeWithText("Which vaccinations are on record?", substring = false).performClick()
        compose.awaitText("Retry")
        settleAssistantChrome()
        compose.onNodeWithText("Retry", substring = false).performScrollTo()
        compose.capture("assistant-dark-high-contrast-error")
        val first = api.requestBodies.first { it.second == streamPath }.third
        answer()
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.awaitText("Lipid panel · 14 Aug 2026")
        assertEquals(JsonParser.parseString(first), JsonParser.parseString(api.requestBodies.last { it.second == streamPath }.third))
    }
    /** An answer without a model names its sources as headings, so they aren't listed again. */
    @Test fun assistantAnswersFromRecordsWithoutAModel() {
        api.on("families/$FAMILY_ID/assistant/status", """{"configured":true,"reachable":true,"chat_provider":"extractive"}""")
        api.on(streamPath, "data: {\"type\":\"token\",\"text\":\"Here's what I found on record:\\n\\n**Diabetes review (12/10/2026)**\\n- HbA1c 52 mmol/mol (high)\\n- LDL cholesterol 2.1 mmol/L\\n\\n**Lipids (05/01/2026)**\\n- LDL cholesterol 2.9 mmol/L\"}\n\ndata: {\"type\":\"done\",\"thread_id\":\"thread-1\",\"citations\":[{\"kind\":\"lab_panel\",\"source_id\":\"p-1\",\"source\":\"Diabetes review (12/10/2026)\"},{\"kind\":\"lab_panel\",\"source_id\":\"p-2\",\"source\":\"Lipids (05/01/2026)\"}]}\n\n")
        compose.renderScreen(theme = ThemeMode.DARK) {
            AssistantScreen(api.repository(), testSession(), initialMemberId = "mem-1")
        }
        compose.awaitText(NO_AI_MODEL_NOTE)
        compose.awaitText("Ask about: Maya Ellison")
        compose.onNodeWithText("Summarise my recent lab results", substring = false).performScrollTo().performClick()
        compose.awaitText("Which vaccinations are on record?")
        settleAssistantChrome()
        compose.onNodeWithText("• Lipids (05/01/2026)", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Which vaccinations are on record?", substring = false).performScrollTo()
        compose.waitForIdle()
        compose.capture("assistant-answer-from-records")
    }
    @Test fun assistantDark() = assistant("screen-assistant-redesign-dark", ThemeMode.DARK)
    @Test fun assistantEnlarged() {
        assistant("screen-assistant-redesign-large-text", scale = 2f)
        compose.onNode(hasScrollToNodeAction()).performScrollToNode(hasText("Summarise my recent lab results"))
        settleAssistantChrome()
        compose.capture("screen-assistant-redesign-large-text-question")
    }
    @Test fun assistantEmpty() = assistant("screen-assistant-redesign-empty", populated = false)
    @Test fun assistantFailureRetryKeepsOriginalContext() {
        api.on(streamPath, "data: {\"type\":\"error\",\"message\":\"Unavailable\"}\n\n")
        compose.renderScreen { AssistantScreen(api.repository(), testSession(), initialMemberId = "mem-1") }
        compose.awaitText("Which vaccinations are on record?")
        compose.onNodeWithText("Which vaccinations are on record?", substring = false).performClick()
        compose.awaitText("Retry")
        settleAssistantChrome()
        compose.onNodeWithText("Retry", substring = false).performScrollTo().assertIsDisplayed()
        compose.waitForIdle()
        compose.capture("screen-assistant-redesign-failed")
        compose.onNodeWithText("What medications am I taking?", substring = false).assertDoesNotExist()
        val first = api.requestBodies.first { it.second == streamPath }.third
        answer()
        compose.onNodeWithText("Retry", substring = false).performScrollTo().performClick()
        compose.awaitText("Lipid panel · 14 Aug 2026")
        val requests = api.requestBodies.filter { it.second == streamPath }
        assertEquals(2, requests.size)
        assertEquals(JsonParser.parseString(first), JsonParser.parseString(requests.last().third))
        val body = JsonParser.parseString(first).asJsonObject
        assertEquals("mem-1", body["member_id"].asString)
        assertEquals(0, body["history"].asJsonArray.size())
        assertEquals(1, compose.onAllNodesWithText("Which vaccinations are on record?", substring = false).fetchSemanticsNodes().size)
    }
    @Test fun assistantHouseholdSwitchClearsTranscriptAndContext() {
        answer()
        val session = androidx.compose.runtime.mutableStateOf(testSession())
        compose.renderScreen { AssistantScreen(api.repository(), session.value) }
        compose.onNodeWithText("Summarise my recent lab results", substring = false).performClick()
        compose.awaitText("Lipid panel · 14 Aug 2026")
        compose.runOnIdle { session.value = session.value.copy(activeFamilyId = "fam-2") }
        compose.awaitText("Summarise my recent lab results")
        compose.onNodeWithText("Lipid panel · 14 Aug 2026", substring = true).assertDoesNotExist()
        val secondPath = "families/fam-2/assistant/chat/stream"
        api.on(secondPath, "data: {\"type\":\"error\",\"message\":\"Unavailable\"}\n\n")
        compose.onNodeWithText("Summarise my recent lab results", substring = false).performClick()
        compose.awaitText("Retry")
        val request = JsonParser.parseString(api.requestBodies.first { it.second == secondPath }.third).asJsonObject
        assertEquals(0, request["history"].asJsonArray.size())
        assertTrue(request["thread_id"] == null || request["thread_id"].isJsonNull)
    }
    @Test fun assistantViewerCannotSend() {
        compose.renderScreen { AssistantScreen(api.repository(), testSession(role = "viewer")) }
        compose.awaitText("you can read past conversations")
        compose.onNodeWithText("Send", substring = false).assertDoesNotExist()
        assertTrue(api.requests.none { it.startsWith("POST") })
    }

    private fun search(name: String, theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f) {
        api.on(searchPath, """{"query":"hba1c","truncated":false,"hits":[{"id":"panel-1","kind":"lab_panel","title":"HbA1c · August panel","subtitle":"Maya · 14 Aug 2026","member_id":"mem-1"},{"id":"doc-1","kind":"document","title":"Endocrinology letter","subtitle":"Robert · 12 Aug 2026"}]}""")
        compose.renderScreen(theme = theme, fontScale = scale) {
            SearchScreen(api.repository(), testSession(), "mem-1", emptyList(), { opened = it }, { opened = it.id }, { opened = it }, { _, _ -> }, onCancel = { opened = "cancel" })
        }
        compose.onNodeWithText("Search or jump to…", substring = false).performTextInput("hba1c")
        compose.awaitText("HbA1c · August panel")
        compose.capture(name)
    }
    @Test fun searchLightResultAndCancel() {
        search("screen-search-redesign")
        compose.onNodeWithText("HbA1c · August panel", substring = false).performClick()
        assertEquals("panel-1", opened)
        // Foreground private search keeps neither completed queries nor result titles.
        compose.onNodeWithText("Recent").assertDoesNotExist()
        compose.onNodeWithText("HbA1c · August panel", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Cancel", substring = false).performClick()
        assertEquals("cancel", opened)
    }
    @Test fun searchOffersNoEntryWhenNobodyCanBeAddedFor() {
        compose.renderScreen {
            SearchScreen(api.repository(), testSession(selfMemberId = null), null, emptyList(), {}, {}, {}, { _, _ -> }, peopleKnown = true)
        }
        compose.awaitText("Ask the assistant")
        compose.onNodeWithText("Log a reading", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Log a dose", substring = false).assertDoesNotExist()
    }
    @Test fun searchDark() = search("screen-search-redesign-dark", ThemeMode.DARK)
    @Test fun searchEnlarged() = search("screen-search-redesign-large-text", scale = 2f)
    @Test fun searchFailureDoesNotPretendNoMatches() {
        api.on(searchPath, "{}", statusCode = 503)
        compose.renderScreen { SearchScreen(api.repository(), testSession(), null, emptyList(), {}, {}, {}, { _, _ -> }) }
        compose.onNodeWithText("Search or jump to…", substring = false).performTextInput("hba1c")
        compose.awaitText("Search couldn't load")
        compose.onNodeWithText("No matches.", substring = false).assertDoesNotExist()
        compose.capture("screen-search-redesign-failed")
        api.on(searchPath, """{"query":"hba1c","hits":[],"truncated":false}""")
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.awaitText("No matches.")
        assertEquals(2, api.requests.count { it == "GET $searchPath" })
    }
    private fun caregiver(name: String, theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = theme, fontScale = scale) { CaregiverScreen(vm, testSession()) { opened = it } }
        compose.awaitText("Robert Ellison")
        compose.capture(name)
    }
    @Test fun caregiverLightAndPerson() {
        caregiver("screen-caregiver-redesign")
        compose.shows("4 (1 crit)")
        compose.shows("65%")
        compose.shows("2 of 5 items behind; 1 not yet assessed")
        compose.onNodeWithText("Robert Ellison", substring = false).performClick()
        assertEquals("mem-2", opened)
    }
    @Test fun caregiverDark() = caregiver("screen-caregiver-redesign-dark", ThemeMode.DARK)
    @Test fun caregiverEnlarged() = caregiver("screen-caregiver-redesign-large-text", scale = 2f)
    // Every sibling person-list screen resolves a real photo via MemberAvatar; the
    // caregiver overview alone drew plain initials because it never loaded the roster that
    // carries has_photo. Regression: the roster is fetched so a photo can be resolved.
    @Test fun caregiverLoadsRosterSoPhotosResolve() {
        val vm = testViewModel(api.repository())
        compose.renderScreen { CaregiverScreen(vm, testSession()) { opened = it } }
        compose.awaitText("Robert Ellison")
        assertTrue(api.requests.any { it == "GET families/$FAMILY_ID/members" })
    }
    @Test fun enlargedMemberScopeKeepsLongLabelAndArrowSpace() {
        val name = "Alexandria-Catherine Montgomery-Worthington"
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"$name","is_self":true},{"id":"mem-2","display_name":"Robert Ellison"}]""")
        val repo = api.repository()
        compose.renderScreen(theme = ThemeMode.DARK, fontScale = 2f) {
            AssistantScreen(repo, testSession(), initialMemberId = "mem-1")
        }
        val label = "Ask about: $name"
        compose.awaitText(label)
        val control = compose.onNode(hasText(label) and hasClickAction()).assertIsDisplayed()
        val text = compose.onNode(hasText(label) and hasClickAction().not(), useUnmergedTree = true)
            .assertIsDisplayed().getUnclippedBoundsInRoot()
        assertTrue("Long scope label reserves the trailing arrow and padding",
            text.right.value <= control.getUnclippedBoundsInRoot().right.value - 36f)
        compose.capture("assistant-scope-long-name-large-dark")
        control.performClick()
        compose.onNodeWithText("Everyone in the family", substring = false).performClick()
        compose.onNodeWithText("Ask about: Everyone in the family", substring = false).assertIsDisplayed()
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }
}
