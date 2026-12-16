package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class AssistantHighContrastShellTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    @Before fun setup() {
        ActivePerson.memberId = "mem-1"; PendingAdd.target = null; PendingNav.route = null
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("$base/members/mem-1", """{"id":"mem-1","display_name":"Robert Ellison","is_self":true}""")
            .on("$base/usage", "{}").on("$base/notifications", "[]").on("$base/assistant/threads", "[]")
            .on("$base/assistant/chat/stream", "data: {\"type\":\"token\",\"text\":\"Your panel records HbA1c 6.4%. Review the result with your clinician.\"}\n\ndata: {\"type\":\"done\",\"thread_id\":\"thread-1\",\"citations\":[{\"kind\":\"document\",\"source_id\":\"doc-1\",\"source\":\"Metabolic panel — 14 Aug 2026.pdf\"}]}\n\n")
            .on("$base/documents/doc-1", """{"id":"doc-1","member_id":"mem-1","filename":"Metabolic panel — 14 Aug 2026.pdf","content_type":"application/pdf","scan_status":"clean","document_type":"lab_report","size_bytes":100,"linked_record_ids":[],"tags":[],"parse_status":"parsed","extracted_count":0,"exclude_from_processing":false}""")
            .on("$base/records", "[]")
    }
    @After fun teardown() { api.stop(); ActivePerson.memberId=null; PendingAdd.target=null; PendingNav.route=null }
    @Test fun actualMoreRouteUsesHighContrastConversationAndCitationNavigation() {
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            DossierMDTheme(mode=ThemeMode.LIGHT, highContrast=true) {
                MainShell(vm, AuthState.LoggedIn(testSession()), foregroundServices=false,
                    initialDestination=Dest.Assistant.route)
            }
        }
        compose.awaitText("Summarise my recent lab results")
        compose.onNodeWithText("Summarise my recent lab results", substring=false).performScrollTo().performClick()
        compose.awaitText("What should I discuss with my doctor?")
        compose.waitUntil(20_000) { compose.onAllNodes(hasText("New") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Metabolic panel — 14 Aug 2026.pdf", substring=false).performScrollTo()
        compose.waitForIdle()
        compose.onNodeWithText("Ask about your records…", substring=false).assertIsDisplayed()
        compose.onNode((hasText("More") or hasContentDescription("More")) and isSelectable()).assertIsSelected()
        compose.capture("actual-shell-assistant-high-contrast")
        compose.onNodeWithText("Metabolic panel — 14 Aug 2026.pdf", substring=false).performClick()
        compose.awaitText("Load PDF preview")
        Assert.assertTrue(api.requests.contains("GET $base/documents/doc-1"))
        Assert.assertFalse(api.requests.any { it.endsWith("/content") })
    }
}
