package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.After
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The header person chip used to retarget only where an uploaded file lands — "Connected
 * sources", "Registered sources" and "Recent imports" stayed pinned to the signed-in user's own
 * person, so switching the chip to a child silently changed the upload destination while the
 * rest of the page kept describing the signed-in user. `ImportDataScreen` now derives ONE
 * `target` (`ActivePerson.memberId ?: session.selfMemberId`) for the whole page.
 *
 * The expanded "Registered sources" content used to render in a separate card AFTER the
 * unrelated "Recent imports" card, rather than inline under its own trigger.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ImportScopingAndOrderTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"

    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
            .on("$base/members", MEMBERS)
            .onQuery("$base/health-sources", mapOf("member_id" to "mem-1"), source("mem-1", "Robert's monitor"))
            .onQuery("$base/health-sources", mapOf("member_id" to "mem-2"), source("mem-2", "Maya's monitor"))
            .onQuery("$base/import-runs", mapOf("member_id" to "mem-1"), runs("robert-export.csv"))
            .onQuery("$base/import-runs", mapOf("member_id" to "mem-2"), runs("maya-export.csv"))
    }
    @After fun teardown() {
        ActivePerson.memberId = null
        api.stop()
    }

    @Test fun switchingTheHeaderChipRetargetsEveryPersonScopedSectionTogether() {
        val vm = testViewModel(api.repository())
        compose.renderScreen(heightDp = 1_200) { ImportDataScreen(vm, testSession()) }

        compose.awaitText("Importing for Robert Ellison — bring readings in from a file you already have. The sources and history below are Robert Ellison's too.")
        compose.awaitText("1 source for Robert Ellison")
        compose.awaitText("robert-export.csv")
        compose.onNodeWithText("maya-export.csv").assertDoesNotExist()

        compose.runOnIdle { ActivePerson.memberId = "mem-2" }

        compose.awaitText("Importing for Maya Ellison — bring readings in from a file you already have. The sources and history below are Maya Ellison's too.")
        compose.awaitText("1 source for Maya Ellison")
        compose.awaitText("maya-export.csv")
        compose.onNodeWithText("robert-export.csv").assertDoesNotExist()
        compose.onNodeWithText("Robert Ellison's too.", substring = true).assertDoesNotExist()
    }

    @Test fun expandedRegisteredSourcesRendersAboveRecentImportsNotBelow() {
        val vm = testViewModel(api.repository())
        compose.renderScreen(heightDp = 1_600) { ImportDataScreen(vm, testSession()) }
        compose.awaitText("1 source for Robert Ellison")
        compose.awaitText("robert-export.csv")

        compose.onNodeWithText("Registered sources", substring = false).performClick()
        compose.awaitText("Robert's monitor")

        val sourceTop = compose.onNodeWithText("Robert's monitor", substring = false)
            .performScrollTo().fetchSemanticsNode().boundsInRoot.top
        // SectionCard renders its title through SectionLabel, which uppercases it (Common.kt).
        val historyTop = compose.onNodeWithText("Recent imports", substring = false)
            .performScrollTo().fetchSemanticsNode().boundsInRoot.top
        assertTrue(
            "the expanded registered-sources row must render above Recent imports, not after it",
            sourceTop < historyTop,
        )
    }

    private fun source(memberId: String, label: String) =
        """[{"id":"source-$memberId","member_id":"$memberId","kind":"health_connect","label":"$label","reading_count":1}]"""

    private fun runs(filename: String) =
        """{"runs":[{"id":"run-$filename","member_id":"mem-1","format":"csv","filename":"$filename","status":"completed","rows":3,"created":3,"created_at":"2026-09-01T10:00:00Z"}],"limits":{"max_import_rows":50000,"max_parse_rows":200000,"max_upload_mb":25}}"""

    private companion object {
        const val FAMILY_ID = "fam-1"
        const val MEMBERS = """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1"},{"id":"mem-2","display_name":"Maya Ellison","user_id":"user-2"}]"""
    }
}
