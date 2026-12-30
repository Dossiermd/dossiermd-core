package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.HealthSyncResult
import com.dossiermd.ui.theme.ThemeMode
import java.time.Instant
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class HealthSyncHeroTest {
    @get:Rule val compose = createComposeRule()
    private val receipt = HealthSyncPresentation("user-1", FAMILY_ID, "mem-1", 42, true, Instant.parse("2026-09-09T10:00:00Z"))
    @Test fun successfulReceiptHasReferenceHeightAndDistinctIncrementalCount() {
        compose.renderScreen {
            HealthSyncHero("Connected", true, receipt, 18772, null, false) {}
        }
        compose.onNodeWithText("42").assertExists()
        compose.onNodeWithText("Readings filed in last sync").assertExists()
        compose.onNodeWithText("Incremental", substring = true).assertExists()
        compose.onNodeWithText("18772", substring = true).assertDoesNotExist()
        assertTrue(compose.onNodeWithTag("health-sync-hero").fetchSemanticsNode().boundsInRoot.height >= 124f)
        compose.capture("health-sync-hero-receipt-light")
    }
    @Test fun aSyncOfNightsAloneReportsTheNights() {
        compose.renderScreen { HealthSyncHero("Connected", true, receipt.copy(count = 0, nights = 3), 18772, null, false) {} }
        compose.onNodeWithText("3").assertExists()
        compose.onNodeWithText("Sleep sessions filed in last sync").assertExists()
        compose.onNodeWithText("Readings filed in last sync").assertDoesNotExist()
    }
    @Test fun enlargedFallbackExplicitlyReportsTotalAndRemainsReadable() {
        compose.renderScreen(theme = ThemeMode.DARK, fontScale = 2f) {
            HealthSyncHero("Some permissions granted", false, null, 18772, "2026-09-09T09:00:00Z", false) {}
        }
        compose.onNodeWithText("18772").assertIsDisplayed()
        compose.onNodeWithText("Total readings encrypted and filed").assertIsDisplayed()
        compose.onNodeWithText("Readings filed in last sync").assertDoesNotExist()
        compose.onNodeWithText("Last synced", substring = true).assertIsDisplayed()
        compose.capture("health-sync-hero-total-dark-large")
    }
    @Test fun receiptCannotCrossAccountFamilyOrSelfAndNeverInventsPendingCount() {
        val session = testSession()
        assertTrue(receipt.matches(session))
        assertFalse(receipt.matches(session.copy(me = session.me.copy(id = "another-user"))))
        assertFalse(receipt.matches(session.copy(activeFamilyId = "another-family")))
        assertFalse(receipt.matches(session.copy(selfMemberId = "mem-2")))
        assertFalse(receipt.matches(session.copy(selfMemberId = null)))
        compose.renderScreen { HealthSyncHero("Checking access…", false, null, null, null, true) {} }
        compose.onNodeWithText("Loading sync history…").assertExists()
        compose.onNodeWithText("0").assertDoesNotExist()
    }

    @Test fun aMessageThatRepeatsTheFigureIsKnown() {
        assertTrue(healthMessageRepeats(receipt, "Synced 42 readings."))
        assertTrue(healthMessageRepeats(receipt, "Synced 42 readings from Health Connect."))
        assertFalse(healthMessageRepeats(receipt, "Synced 42 readings (1 workout did not upload)."))
        assertFalse(healthMessageRepeats(receipt, "Sync cancelled. Everything sent so far is saved."))
    }

    @Test fun freshnessAgoCoarsensAsTheGapGrows() {
        val now = Instant.parse("2026-09-09T10:00:00Z")
        assertEquals("just now", healthFreshnessAgo(now, now))
        assertEquals("just now", healthFreshnessAgo(now.minusSeconds(59), now))
        assertEquals("1 min ago", healthFreshnessAgo(now.minusSeconds(60), now))
        assertEquals("5 min ago", healthFreshnessAgo(now.minusSeconds(5 * 60), now))
        assertEquals("1 h ago", healthFreshnessAgo(now.minusSeconds(3600), now))
        assertEquals("2 h ago", healthFreshnessAgo(now.minusSeconds(2 * 3600), now))
        assertEquals("1 d ago", healthFreshnessAgo(now.minusSeconds(86400), now))
    }

    // A sync that could not upload some sleep sessions or workouts must say so wherever the figure is
    // shown: "Synced 42 readings" over a partial import is what told users there was nothing to re-run.
    @Test fun aPartialImportNamesWhatDidNotUploadInTheFigure() {
        fun result(count: Int, sleep: Int, workouts: Int, submitted: Int = count) =
            com.dossiermd.data.HealthSyncResult(count, true, submitted, sleepFailed = sleep, workoutsFailed = workouts)
        assertEquals("42 readings (3 sleep sessions and 1 workout did not upload)", healthSyncFigure(result(42, 3, 1)))
        assertEquals("42 readings (1 sleep session did not upload)", healthSyncFigure(result(42, 1, 0)))
        assertEquals("1 reading (2 workouts did not upload)", healthSyncFigure(result(1, 0, 2)))
        assertEquals("0 readings (1 sleep session did not upload)", healthSyncFigure(result(0, 1, 0)))
        assertEquals(
            "1204 of 1310 readings (1 workout did not upload)",
            healthSyncFigure(result(1204, 0, 1, submitted = 1310)),
        )
        // Nothing missing: the figure is exactly what it was.
        assertEquals("42 readings", healthSyncFigure(result(42, 0, 0)))
    }

    // Rows a connected cloud account supplies are skipped on purpose. They must not read
    // as a partial import ("42 of 300 readings") and must not vanish either.
    @Test fun cloudSkipsAreNamedNotCountedAsMissing() {
        fun result(count: Int, submitted: Int, skipped: Int, sleep: Int = 0) =
            com.dossiermd.data.HealthSyncResult(count, true, submitted, sleepFailed = sleep, skippedCloud = skipped)
        assertEquals("42 readings (258 skipped — a cloud connection supplies them)", healthSyncFigure(result(42, 42, 258)))
        assertEquals("0 readings (1 skipped — a cloud connection supplies them)", healthSyncFigure(result(0, 0, 1)))
        assertEquals(
            "40 of 42 readings (1 sleep session did not upload; 3 skipped — a cloud connection supplies them)",
            healthSyncFigure(result(40, 42, 3, sleep = 1)),
        )
        assertTrue(healthSyncHasFigure(result(0, 0, 5)))
        assertFalse(healthSyncHasFigure(result(0, 0, 0)))
    }

    // Twin vectors: HealthSyncFigureTests.swift testStoredAndHeldReadingsAreNamed.
    @Test fun storedAndHeldReadingsAreNamedNotCountedAsMissing() {
        fun result(count: Int, stored: Int, held: Int, cloud: Int = 0) = com.dossiermd.data.HealthSyncResult(
            count, true, skippedCloud = cloud, skippedStored = stored, heldForKeys = held)
        assertEquals("42 readings (1398 already in your record, left as they are)", healthSyncFigure(result(42, 1398, 0)))
        assertEquals("42 readings (6 waiting until your encryption keys are unlocked)", healthSyncFigure(result(42, 0, 6)))
        assertEquals(
            "0 readings (3 skipped — a cloud connection supplies them; 2 already in your record, left as they are; " +
                "1 waiting until your encryption keys are unlocked)",
            healthSyncFigure(result(0, 2, 1, cloud = 3)),
        )
        // Every sync reads a few days again, so readings already in the record are no figure alone.
        assertFalse(healthSyncHasFigure(result(0, 5, 0)))
        assertTrue(healthSyncHasFigure(result(0, 0, 1)))
        // Nor "Up to date": the value on the phone may have changed.
        assertEquals("No new readings. 5 were already in your record and were left as they are.",
            healthSyncNothingNew(com.dossiermd.data.HealthSyncResult(0, false, skippedStored = 5)))
        assertEquals("No new readings. 1 was already in your record and was left as it is.",
            healthSyncNothingNew(com.dossiermd.data.HealthSyncResult(0, true, skippedStored = 1)))
        assertEquals("Up to date — no new readings since your last sync.",
            healthSyncNothingNew(com.dossiermd.data.HealthSyncResult(0, true)))
        assertEquals("No new readings.",
            healthSyncNothingNew(com.dossiermd.data.HealthSyncResult(0, true, unread = setOf("Steps"))))
        assertEquals(null, healthSyncNothingNew(com.dossiermd.data.HealthSyncResult(0, false)))
    }

    // A night is stored only as a sleep entry, so the receipt names it. Twin vectors:
    // HealthSyncFigureTests.swift testTheFigureNamesNewNights.
    @Test fun newNightsAreNamedBesideTheReadingsOrAlone() {
        fun result(count: Int, nights: Int, failed: Int = 0) =
            com.dossiermd.data.HealthSyncResult(count, true, sleepImported = nights, sleepFailed = failed)
        assertEquals("42 readings and 3 sleep sessions", healthSyncFigure(result(42, 3)))
        assertEquals("1 sleep session", healthSyncFigure(result(0, 1)))
        assertEquals("42 readings and 3 sleep sessions (1 sleep session did not upload)", healthSyncFigure(result(42, 3, failed = 1)))
        assertTrue(healthSyncHasFigure(result(0, 1)))
    }

    /** Twin: iOS HealthSyncFigureTests. */
    @Test fun aReimportThatMissedSomethingSaysSo() {
        assertEquals("Re-imported 42 readings.", healthReimportMessage(HealthSyncResult(count = 42, incremental = false)))
        assertEquals(
            "Re-imported 42 readings (1 sleep session did not upload). Re-import again to get the rest.",
            healthReimportMessage(HealthSyncResult(count = 42, incremental = false, sleepFailed = 1, complete = false)),
        )
    }
}
