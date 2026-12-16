package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.Assert.assertEquals
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class SharedScopePresentationTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val scope = "Report link · profile,records,measurements,labs,hereditary,future_scope"
    @Before fun setup() {
        api = FakeApi().on("families/$FAMILY_ID/shares/overview", """{"items":[{"id":"l","kind":"report_link","title":"Health report","subtitle":"$scope","status":"active","created_at":"2026-10-08"}]}""")
            .on("families/$FAMILY_ID/sharing-policy", """{"enabled":false,"max_degree":1,"only_hereditary":true,"receive_history_alerts":true}""")
    }
    @After fun close() = api.stop()
    @Test fun reportScopeIsCompactAndDetailsKeepUnknownSectionsHonest() {
        val repo = api.repository()
        compose.renderScreen { SharingScreen(repo, testSession()) }
        compose.awaitText("Health report")
        compose.onNodeWithText(scope).assertDoesNotExist()
        compose.onNodeWithText("6 sections · 1 unrecognized").assertExists()
        compose.onNodeWithText("Health report").performClick()
        compose.onNodeWithText("Profile & demographics").assertExists()
        compose.onNodeWithText("Unrecognized section: future_scope").assertExists()
    }
    @Test fun wireSubtitlePrefixIsPresentationAndDefaultScopeRemainsExplicit() {
        assertEquals(listOf("Profile & demographics", "Unrecognized section: future_scope"), shareScopeLabels("Report link · profile,future_scope"))
        assertEquals(listOf("All sections"), shareScopeLabels("Report link · all sections"))
        assertEquals("All sections", shareScopeSummary("Report link · all sections"))
    }
}
