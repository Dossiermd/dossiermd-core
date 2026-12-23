package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.EpisodeOut
import com.google.gson.Gson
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
 * The "Patterns (experimental)" disclosure must not repeat its own label as the
 * revealed card's title, and a genuinely inconclusive read (sleep + factor readings both loaded,
 * nothing clears the correlation threshold) must say so rather than rendering nothing at all.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class EpisodesPatternsTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val gson = Gson()
    private val base = "families/$FAMILY_ID"

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison"}]""")
        api.on("$base/episodes", gson.toJson(listOf(
            EpisodeOut("e1", "mem-1", "2026-09-06T08:00:00Z", kind = "migraine", severity = 6),
        )))
        // Both reads succeed but carry nothing to correlate against.
        api.on("$base/sleep-entries", "[]")
        api.on("$base/measurements", "[]")
    }

    @After fun teardown() { api.stop(); ActivePerson.memberId = null }

    @Test fun inconclusivePatternsSayNoClearPatternAndNeverDuplicateTheDisclosureTitle() {
        val repo = api.repository()
        compose.renderScreen { EpisodesScreen(repo, testSession()) }
        compose.awaitText("End now")
        compose.onNodeWithText("Patterns (experimental)", substring = true).performScrollTo().performClick()
        compose.awaitText("No clear pattern found yet.")
        // Only the ExpandSection toggle carries the label — the revealed content never repeats it.
        assertTrue(
            "the disclosure label must not also head the revealed card",
            compose.onAllNodesWithText("Patterns (experimental)").fetchSemanticsNodes().size <= 1,
        )
    }
}
