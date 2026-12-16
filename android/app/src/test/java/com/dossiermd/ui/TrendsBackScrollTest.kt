package com.dossiermd.ui

import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MemberDto
import java.time.LocalDate
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class TrendsBackScrollTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().on("$base/measurements/daily", """{"coverage":{"complete":true,"rebuilding":false},"days":[]}""")
            .on("$base/metric-ranges", "[]")
            .on("$base/sleep-entries", "[]").on("$base/workout-sessions", "[]").on("$base/workout-goal", "null")
            .on("$base/food-entries", "[]").on("$base/journal-entries", "[]").on("$base/assessments", "[]")
            .on("$base/episodes", "[]").on("$base/supplements", "[]").on("$base/treatment-cycles", "[]")
            .on("$base/cycle-logs", """[{"id":"c","member_id":"m","logged_on":"2026-09-01","flow":"medium"}]""")
            .on("$base/cycle-preference", """{"member_id":"m"}""").on("$base/pregnancies", "[]").on("$base/newborn-logs", "[]")
    }
    @After fun close() { api.stop(); OfflineState.markOnline() }
    @Test fun retainedHubDoesNotClampTheRestoredBottomPositionDuringDelayedReads() {
        val repo = api.repository()
        val atDetail = mutableStateOf(false)
        val member = MemberDto("m", display_name = "Robert Ellison")
        compose.renderScreen(heightDp = 650) {
            val holder = rememberSaveableStateHolder()
            val retained = remember { TrendsReadSnapshot() }
            if (atDetail.value) Text("Detail") else holder.SaveableStateProvider("trends") {
                TrendsScreen(repo, testSession(), "m", member, false, LocalDate.of(2026, 10, 8), { 0L },
                    { atDetail.value = true }, {}, {}, snapshot = retained)
            }
        }
        compose.awaitText("Cycle")
        compose.waitUntil(20_000) { compose.countOf("Loading…") == 0 }
        val row = compose.onNodeWithText("All entries")
        row.performScrollTo()
        val before = row.fetchSemanticsNode().boundsInRoot.top
        row.performClick()
        compose.onNodeWithText("Detail").assertExists()
        api.on("$base/cycle-logs", "[]", bodyDelayMs = 2000)
        compose.runOnIdle { atDetail.value = false }
        row.assertIsDisplayed()
        val pending = row.fetchSemanticsNode().boundsInRoot.top
        assertEquals("Restoration must use the retained hub extent while conditional Cycle rereads", before, pending, 1f)
    }
}
