package com.dossiermd.ui

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.design.LocalScreenBack
import java.time.Instant
import java.time.LocalDate
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The tracker template's header rule: a header holds at most one
 * row of controls, and none of these nine screens is a hub, so theirs holds none. Each was
 * carrying a button (or a mode control) in its header `below` slot; that control has moved into
 * the body, and — since the shell now draws [LocalScreenBack] on every pushed screen rather than
 * a screen drawing its own — every one of them must show exactly one "Back".
 *
 * Rendered directly (not through the real shell), with [LocalScreenBack] provided the way the
 * shell provides it around a pushed screen.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class TrackerTemplateHeaderTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"

    @Before
    fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
    }

    @After
    fun teardown() {
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
    }

    private fun assertExactlyOneBack() {
        compose.onAllNodesWithContentDescription("Back").assertCountEquals(1)
    }

    /** The moved control must not be a descendant of [ScreenHeader]'s own root any more. */
    private fun assertNotInHeader(text: String) {
        compose.onNode(hasText(text) and hasAnyAncestor(hasTestTag("screen-header"))).assertDoesNotExist()
    }

    @Test
    fun assessmentsMovesTakeQuestionnaireOutOfTheHeader() {
        val day = LocalDate.of(2026, 9, 6)
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison"}]""")
            .on("$base/questionnaire-catalog", """{"questionnaires":[],"crisis_resources":{"country":null,"lines":[],"fallback_url":"https://example.test/help","emergency_hint":"Synthetic emergency guidance."}}""")
            .on("$base/assessments", "[]")
            .on("$base/measurements", "[]")
            .on("$base/events", "[]")
        val repo = api.repository()
        compose.renderScreen {
            CompositionLocalProvider(LocalScreenBack provides {}) {
                AssessmentsScreen(repo, testSession(), todayDate = day)
            }
        }
        compose.awaitText("Take questionnaire")
        assertExactlyOneBack()
        assertNotInHeader("Take questionnaire")
        compose.onNodeWithText("Take questionnaire").assertExists()
    }

    @Test
    fun episodesMovesLogEpisodeOutOfTheHeader() {
        val day = LocalDate.of(2026, 9, 6)
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","user_id":"user-1"}]""")
            .on("$base/episodes", "[]")
            .on("$base/sleep-entries", "[]")
            .on("$base/measurements", "[]")
        val repo = api.repository()
        compose.renderScreen {
            CompositionLocalProvider(LocalScreenBack provides {}) {
                EpisodesScreen(repo, testSession(), todayDate = day)
            }
        }
        compose.awaitText("Log episode")
        assertExactlyOneBack()
        assertNotInHeader("Log episode")
        compose.onNodeWithText("Log episode").assertExists()
    }

    @Test
    fun treatmentsMovesAddTreatmentOutOfTheHeader() {
        // One current and one finished cycle: "Add treatment" must sit between them (hero →
        // primary action → history), not after the whole Current+Finished block.
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
            .on(
                "$base/treatment-cycles",
                """[
                  {"id":"c1","member_id":"mem-1","started_on":"2026-08-10","cycle_length_days":14,"cycles_planned":6,"status":"active","regimen":"Adalimumab"},
                  {"id":"c2","member_id":"mem-1","started_on":"2026-01-10","cycle_length_days":14,"cycles_planned":4,"status":"completed","regimen":"Older regimen"}
                ]""",
            )
        val repo = api.repository()
        compose.renderScreen {
            CompositionLocalProvider(LocalScreenBack provides {}) {
                TreatmentScreen(repo, testSession(), LocalDate.of(2026, 9, 6))
            }
        }
        compose.awaitText("Add treatment")
        assertExactlyOneBack()
        assertNotInHeader("Add treatment")
        compose.onNodeWithText("Add treatment").assertExists()
        compose.onNodeWithText("Finished").assertExists()
        val actionTop = compose.onNodeWithText("Add treatment").getUnclippedBoundsInRoot().top
        val finishedTop = compose.onNodeWithText("Finished").getUnclippedBoundsInRoot().top
        org.junit.Assert.assertTrue(
            "Add treatment ($actionTop) must sit above the Finished section ($finishedTop)",
            actionTop < finishedTop,
        )
    }

    /** A person with no cycles yet must still be able to add their first one: the empty state carries the action. */
    @Test
    fun treatmentsWithNoCyclesStillOfferAddTreatment() {
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
            .on("$base/treatment-cycles", "[]")
        val repo = api.repository()
        compose.renderScreen {
            CompositionLocalProvider(LocalScreenBack provides {}) {
                TreatmentScreen(repo, testSession(), LocalDate.of(2026, 9, 6))
            }
        }
        compose.awaitText("No treatments tracked")
        compose.onNodeWithText("Add treatment").assertExists().assertHasClickAction()
        assertNotInHeader("Add treatment")
    }

    @Test
    fun allEntriesMovesTheSourceControlOutOfTheHeader() {
        api = FakeApi()
            .on("$base/members", """[{"id":"m1","display_name":"Robert Ellison","user_id":"user-1"}]""")
            .on("$base/measurements", "[]")
            .on("$base/sleep-entries", "[]")
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            CompositionLocalProvider(LocalScreenBack provides {}) {
                AllEntriesScreen(vm, testSession(), {}, LocalDate.parse("2026-09-07"))
            }
        }
        compose.awaitText("Everyone, with where each entry came from")
        assertExactlyOneBack()
        assertNotInHeader("Spoken")
        compose.onNodeWithText("Spoken").assertExists()
    }

    // -----------------------------------------------------------------------------------------
    // Journal, Cycle, Pregnancy, Newborn, Growth: no header control of their own ever moved (the
    // ambient hub row was always null on these routes), but each still needs the shell's one
    // Back now that ScreenHeader no longer draws it itself.
    // -----------------------------------------------------------------------------------------

    @Test
    fun journalShowsExactlyOneBack() {
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","user_id":"user-1","journal_visibility":"private"}]""")
            .on("$base/journal-entries", "[]")
            .on("$base/sleep-entries", "[]")
            .on("$base/records", "[]")
        val repo = api.repository()
        compose.renderScreen {
            CompositionLocalProvider(LocalScreenBack provides {}) {
                JournalScreen(repo, testSession())
            }
        }
        compose.awaitText("How was your day?")
        assertExactlyOneBack()
    }

    @Test
    fun cycleShowsExactlyOneBack() {
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
            .on("$base/usage", """{"default_private":true}""")
            .on("$base/cycle-logs", "[]")
            .on("$base/events", "[]")
            .on("$base/pregnancies", "[]")
            .on(
                "$base/cycle-preference",
                """{"member_id":"mem-1","expected_cycle_length":28,"expected_period_length":5,"suppresses_ovulation":false}""",
            )
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            CompositionLocalProvider(LocalScreenBack provides {}) {
                CycleScreen(vm, testSession(), currentDay = "2026-08-30")
            }
        }
        compose.awaitText("Cycle tools")
        assertExactlyOneBack()
    }

    @Test
    fun pregnancyShowsExactlyOneBack() {
        val pregnancy = """{"id":"p1","member_id":"mem-1","due_date":"2026-12-17","last_period_date":"2026-03-12","started_on":"2026-03-12","active":true}"""
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
            .on("$base/pregnancies", "[$pregnancy]")
            .on("$base/pregnancy-logs", "[]")
        val repo = api.repository()
        compose.renderScreen {
            CompositionLocalProvider(LocalScreenBack provides {}) {
                PregnancyScreen(repo, testSession(), currentDay = "2026-08-30")
            }
        }
        compose.awaitText("Pregnancy settings")
        assertExactlyOneBack()
    }

    @Test
    fun newbornShowsExactlyOneBack() {
        val clock = Instant.parse("2026-08-30T12:00:00Z").toEpochMilli()
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
            .on("$base/newborn-logs", "[]")
        val repo = api.repository()
        compose.renderScreen {
            CompositionLocalProvider(LocalScreenBack provides {}) {
                NewbornScreen(repo, testSession(), nowMillis = { clock })
            }
        }
        compose.awaitText("Since last feed")
        assertExactlyOneBack()
    }

    @Test
    fun growthShowsExactlyOneBack() {
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
            .on("$base/measurements", "[]")
        val repo = api.repository()
        compose.renderScreen {
            CompositionLocalProvider(LocalScreenBack provides {}) {
                GrowthScreen(repo, testSession())
            }
        }
        compose.awaitText("Growth charts")
        assertExactlyOneBack()
    }
}
