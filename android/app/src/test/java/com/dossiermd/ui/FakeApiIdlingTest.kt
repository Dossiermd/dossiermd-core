package com.dossiermd.ui

import androidx.compose.material3.Text
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * [FakeApiIdling]: a screen's read deadline runs on the test's virtual clock, the round trip on the real
 * one, so on a slow machine the deadline used to fire before an answered request was delivered (CI's
 * rotating "Queued" / "could not be loaded" / half-loaded golden reds, 2026-11). The server here answers
 * after a real 3 s while the read allows 2 s; a plain `compose.waitUntil` ticks ~4.8 virtual seconds
 * through that wait and the read reports a timeout.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class FakeApiIdlingTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi

    @Before fun setup() {
        api = FakeApi().on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert"}]""")
    }

    @After fun teardown() = api.stop()

    private fun renderBoundedRead(deadlineMs: Long) {
        val repo = api.repository()
        compose.setContent {
            var shown by remember { mutableStateOf("Loading") }
            LaunchedEffect(Unit) {
                shown = boundedRead(deadlineMs = deadlineMs) { repo.rawApi.members(FAMILY_ID) }
                    .fold({ "Answered: ${it.single().display_name}" }, { "Failed: ${it.message}" })
            }
            Text(shown)
        }
    }

    @Test fun aSlowAnswerArrivesBeforeTheVirtualDeadline() {
        api.serverLatencyMs = 3_000
        renderBoundedRead(deadlineMs = 2_000)
        compose.waitUntilShowing(20_000) { compose.countOf("Answered") + compose.countOf("Failed") > 0 }
        assertEquals("the read's deadline must not overtake a request the server is answering",
            1, compose.countOf("Answered: Robert"))
    }

    @Test fun aHeldCallStillLetsTheVirtualDeadlineFire() {
        // A deliberate hold (body delay) is exempt from the idle wait, so the virtual clock keeps
        // ticking and the screen's deadline fires — the property every timeout/offline test relies on.
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert"}]""", bodyDelayMs = 30_000)
        val started = System.nanoTime()
        renderBoundedRead(deadlineMs = 2_000)
        compose.waitUntilShowing(10_000) { compose.countOf("Answered") + compose.countOf("Failed") > 0 }
        assertEquals("a held read must still time out on the virtual clock", 1, compose.countOf("Failed"))
        assertTrue("the virtual deadline must fire well before the real hold ends",
            (System.nanoTime() - started) / 1_000_000 < 10_000)
    }
}
