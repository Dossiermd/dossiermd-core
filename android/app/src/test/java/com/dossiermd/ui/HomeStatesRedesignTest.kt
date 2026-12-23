package com.dossiermd.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.UsageOut
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.ui.design.DossierShell
import com.dossiermd.ui.theme.ThemeMode
import com.dossiermd.ui.theme.DossierMDTheme
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.Assert.assertTrue
import org.junit.Assert.assertEquals
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant
import javax.crypto.KeyGenerator
import kotlinx.coroutines.runBlocking

/**
 * Today's states (route `home`): populated in every theme, solo, genuinely pending, and offline with
 * writes waiting to send. Today replaced Home's dashboard body; the rail, the household check, the
 * offline queue and the title geometry are Home's own pieces, used from where they live.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class HomeStatesRedesignTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    private var repo: DossierMDRepository? = null
    private var previousZone: String? = null
    @Before fun setup() {
        previousZone = DateFormatPrefs.timeZone
        DateFormatPrefs.timeZone = "UTC"
        ActivePerson.memberId = null
        OfflineState.markOnline()
        api = FakeApi()
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},{"id":"mem-2","display_name":"Maya Ellison"}]""")
        api.on("families/$FAMILY_ID/measurements", "[]")
        api.onQuery("families/$FAMILY_ID/measurements", mapOf("metric_type" to "blood_pressure"), canonicalReadingsJson(BP))
        api.onQuery("families/$FAMILY_ID/measurements", mapOf("metric_type" to "steps"), canonicalReadingsJson("""[
            {"id":"st1","member_id":"mem-1","metric_type":"steps","unit":"steps","measured_at":"2026-09-06T18:00:00Z","value":8120},
            {"id":"st2","member_id":"mem-1","metric_type":"steps","unit":"steps","measured_at":"2026-09-07T09:00:00Z","value":4180}]"""))
        // The steps tile (today 4,180) and the household check's "elevated" read the summary.
        api.onSummaryPolicies(FAMILY_ID, totals = testStepsTotals(listOf(8120.0, 4180.0))) { _, metric ->
            if (metric == "blood_pressure") testGeneralBpRange() else null
        }
        api.on("families/$FAMILY_ID/sleep-entries", """[{"id":"s1","member_id":"mem-1","night_of":"2026-09-07","duration_min":408}]""")
        api.on("families/$FAMILY_ID/events", EVENTS)
        api.on("families/$FAMILY_ID/supplements", """[{"id":"med1","member_id":"mem-1","name":"Example medication","kind":"medication","active":true,"frequency":"thrice_daily","target_per_day":3,"doses_today":1}]""")
        api.on("families/$FAMILY_ID/nutrition-goal", """{"member_id":"mem-1"}""")
        api.on("families/$FAMILY_ID/cycle-preference", """{"member_id":"mem-1"}""")
    }
    // Gates a failed test never released would block the fake server's connection threads on shutdown.
    private val held = mutableListOf<ControlledResponse>()
    @After fun teardown() {
        held.forEach { it.release() }
        api.stop()
        repo?.let { compose.clearSessionStore(it.tokens) }
        ActivePerson.memberId = null
        OfflineState.markOnline()
        DateFormatPrefs.timeZone = previousZone
    }

    // Home's "Your briefing" row is gone: Me is reached from More › System, so
    // these populated variants pin the day's cards instead.
    @Test fun populatedPhoneDark() {
        populated("screen-home-phone-dark", ThemeMode.DARK)
        compose.onNodeWithText("Your briefing", substring = false).assertDoesNotExist()
    }
    @Test fun populatedPhoneHighContrast() = populated("screen-home-phone-high-contrast", contrast = true)
    @Test fun populatedPhoneDarkHighContrast() = populated("screen-home-phone-dark-high-contrast", ThemeMode.DARK, contrast = true)
    @Test fun soloUsesSelfIdentityAndProfileTab() {
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
        populated("screen-home-solo", solo = true)
        // The bar is the same for every unit: a one-person account reaches its profile
        // through Records, not through a relabelled People tab.
        compose.onNode(hasText("Records") and isSelectable()).assertExists()
        compose.onNodeWithText("My profile", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Ellison household", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Maya", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Your briefing", substring = false).assertDoesNotExist()
        // "You", never another person's name, for the signed-in person's own day.
        compose.awaitText("What you log most")
    }
    @Test fun genuinePendingRequestsHaveShapeThenResolve() = pending("screen-home-pending")
    @Test fun genuinePendingLargeText() = pending("screen-home-pending-large-text", 2f)
    @Test fun offlineHomeShowsDurableQueueAndKeepsManualReadingAvailable() {
        val key = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()
        val vault = OfflineVault(temp.newFolder(), { key })
        val session = testSession(usage = UsageOut(members_used = 2, member_seats = 5))
        val repository = api.repository(vault).also { repo = it }
        val vm = compose.loggedInTestViewModel(repository, session)
        // Seed after restore cleanup: a logged-out restore must wipe any previous queue.
        vault.setActiveScope(session.me.id, session.activeFamilyId)
        runBlocking {
            vault.queue(session.me.id).enqueue(
                OfflineQueue.PendingWrite(
                    "queued-weight-1",
                    "measurement",
                    FAMILY_ID,
                    "measurements",
                    """{"member_id":"mem-1","metric_type":"weight","value":71.2,"unit":"kg","source":"manual","measured_at":"2026-09-07T11:04:00Z"}""",
                    Instant.parse("2026-09-07T11:04:00Z").toEpochMilli(),
                ),
            )
        }
        var readingMember = ""
        var retried = false
        compose.renderScreen(widthDp = 412, heightDp = 892) {
            DossierMDTheme {
                DossierShell(tabDestinations(), Dest.Home.route, {}, {}) { padding ->
                    Box(Modifier.fillMaxSize().padding(padding)) {
                        Column {
                            OfflineBanner()
                            TodayScreen(
                                vm,
                                session,
                                java.time.LocalDate.of(2026, 9, 7),
                                onOpen = {},
                                onQuickLog = { _, _ -> },
                                onLogReading = { readingMember = it },
                                onRetryOffline = { retried = true },
                            )
                        }
                    }
                }
            }
        }
        compose.awaitText("142/88")
        compose.runOnIdle {
            OfflineState.markOffline(Instant.parse("2026-09-07T09:30:00Z").toEpochMilli())
        }
        compose.awaitText("Weight 71.2 kg")
        compose.onNodeWithText("Waiting to send", ignoreCase = true).assertExists()
        compose.onNodeWithText("Queued").assertExists()
        // Today stays on screen offline, dated, with only what a snapshot genuinely cannot
        // answer said once — never a "Nothing new to show" card over saved data.
        compose.onNodeWithText("Nothing new to show").assertDoesNotExist()
        compose.onNodeWithText("Showing your saved copy from", substring = true).assertExists()
        compose.onNodeWithText(
            "Household blood pressure checks need a connection. They'll show here when you're back online.",
        ).assertExists()
        compose.onNodeWithText("Log a reading anyway").performClick()
        assertEquals("mem-1", readingMember)
        compose.onNodeWithText("Retry").performClick()
        assertTrue(retried)
        compose.awaitText("Maya")
        compose.capture("screen-home-offline-queued")
    }
    private fun pending(name: String, scale: Float = 1f) {
        api.onQuery("families/$FAMILY_ID/measurements", mapOf("metric_type" to "blood_pressure"), canonicalReadingsJson(BP))
        // Hold the roster and the calendar until the test has looked at the pending shape and
        // releases them, not for a fixed 5 s: a timer is wall-clock, so on a slow machine it can
        // run out (or the held reads fail) before the assertions below have looked.
        val roster = ControlledResponse(holdSeconds = 120).also { held += it }
        val calendar = ControlledResponse(holdSeconds = 120).also { held += it }
        api.onMethodResponse("families/$FAMILY_ID/members", "GET") { roster.respond(MEMBERS) }
        api.onMethodResponse("families/$FAMILY_ID/events", "GET") { calendar.respond(EVENTS) }
        render(scale = scale)
        // The rail's own skeleton, and the household check saying it is still running — never a
        // figure, an all-clear or "nothing scheduled" that no read has answered yet.
        compose.waitUntil(5_000) {
            compose.onAllNodesWithContentDescription("Loading household profiles").fetchSemanticsNodes().isNotEmpty()
        }
        compose.awaitText("Checking household blood pressure…")
        compose.onNodeWithText("142/88", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Nothing scheduled", substring = true).assertDoesNotExist()
        compose.onNodeWithText("couldn't be loaded", substring = true).assertDoesNotExist()
        // Only the roster and the calendar are held back: the day's own reads are not, and the
        // capture caught the day card on one run and not the next until it waited for them.
        compose.awaitText("Example medication")
        compose.awaitText("What you log most")
        compose.awaitText("Sleep · last night")
        compose.awaitText("4,180")
        compose.capture(name)
        roster.release(); calendar.release()
        compose.waitUntilShowing(20_000) { compose.countOf("142/88") > 0 }
        compose.waitUntilShowing(20_000) { compose.countOf("Cardiology follow-up") > 0 }
        compose.onNodeWithText("Checking household blood pressure…", substring = false).assertDoesNotExist()
        compose.onNodeWithContentDescription("Loading household profiles").assertDoesNotExist()
    }
    private fun populated(
        name: String, theme: ThemeMode = ThemeMode.LIGHT, contrast: Boolean = false, solo: Boolean = false,
    ) {
        render(theme, contrast, solo)
        compose.awaitText("142/88")
        compose.awaitText("Cardiology follow-up")
        compose.onNodeWithText("Cardiology follow-up", substring = true).assertIsDisplayed()
        compose.awaitText("Example medication")
        compose.awaitText("4,180")
        compose.awaitText("Sleep · last night")
        // The household check is its own read, independent of the day's figures — wait for its
        // resolved attribution rather than relying on timing.
        compose.awaitText("Robert · 3 of 3 outside your range")
        // Independent loads can expose their semantics before the final draw frame.
        compose.mainClock.advanceTimeByFrame()
        compose.waitForIdle()
        compose.onNodeWithText("Example medication", substring = true).assertIsDisplayed()
        compose.capture(name)
    }
    private fun render(
        theme: ThemeMode = ThemeMode.LIGHT, contrast: Boolean = false, solo: Boolean = false, scale: Float = 1f,
    ) {
        val session = testSession(usage = UsageOut(members_used = if (solo) 1 else 2, member_seats = if (solo) 1 else 5))
        val repository = api.repository().also { repo = it }
        val vm = compose.loggedInTestViewModel(repository, session)
        compose.renderScreen(widthDp = 412, heightDp = 892, theme = theme, fontScale = scale) {
            DossierMDTheme(mode = theme, highContrast = contrast) {
                DossierShell(tabDestinations(), Dest.Home.route, {}, {}) { padding ->
                    Box(Modifier.fillMaxSize().padding(padding)) {
                        TodayScreen(
                            vm, session, java.time.LocalDate.of(2026, 9, 7),
                            onOpen = {}, onQuickLog = { _, _ -> }, onLogReading = {},
                        )
                    }
                }
            }
        }
    }

    private companion object {
        const val BP = """[
            {"id":"bp1","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-05T08:00:00Z","value":132,"value2":85},
            {"id":"bp2","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-06T08:00:00Z","value":138,"value2":86},
            {"id":"bp3","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-07T08:00:00Z","value":142,"value2":88}]"""
        const val MEMBERS = """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},{"id":"mem-2","display_name":"Maya Ellison"}]"""
        const val EVENTS = """[{"id":"e1","member_id":"mem-1","event_type":"appointment","scheduled_for":"2026-09-12","status":"scheduled","title":"Cardiology follow-up","location":"Dr Aline Vasquez, 10:30"}]"""
    }
}
