package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.MutableRetryClock
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.offline.OfflineVault
import org.junit.After
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant
import javax.crypto.spec.SecretKeySpec

/** A reading can't be taken in the future: the form says so beside the time, before the server refuses it. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class AddMeasurementFutureTimeTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()
    private lateinit var api: FakeApi
    private val now = Instant.parse("2026-10-16T12:00:00Z")
    private val clock = MutableRetryClock(wall = now.toEpochMilli())
    private val key = SecretKeySpec(ByteArray(32) { 7 }, "AES")
    private val path = "families/$FAMILY_ID/measurements"

    @Before fun setup() {
        OfflineState.markOnline(); ActivePerson.memberId = "mem-1"
        DateFormatPrefs.timeZone = "Europe/London"
        api = FakeApi()
            .on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Alex","is_self":true,"user_id":"user-1"}]""")
            .on(path, "[]").on("families/$FAMILY_ID/metric-ranges", "[]")
    }

    @After fun teardown() {
        api.stop(); OfflineState.markOnline(); ActivePerson.memberId = null; DateFormatPrefs.timeZone = null
    }

    private fun repository() = api.repository(OfflineVault(tmp.root, { key }, retryClock = clock)
        .also { it.setActiveScope("user-1", FAMILY_ID) })

    private fun open(takenAt: Instant): com.dossiermd.data.DossierMDRepository {
        val repo = repository()
        compose.renderScreen {
            PersonReadingScreen(repo, testSession(), "mem-1", {}, initialCapturedAt = takenAt, initialMetric = "weight")
        }
        compose.awaitText("Save reading")
        compose.onNodeWithContentDescription("Weight value").performTextReplacement("72.5")
        return repo
    }

    @Test fun aFutureTimeIsRefusedBesideTheTimeAndTheValueStays() {
        open(now.plusSeconds(7_200))

        compose.onNodeWithText(MEASUREMENT_FUTURE_TIME).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Save reading").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Weight value").assertTextContains("72.5")
        // The same words are inside the dialog, where the time is put right.
        compose.onNodeWithText("Taken", substring = false).performScrollTo().performClick()
        compose.onNode(hasText(MEASUREMENT_FUTURE_TIME) and hasAnyAncestor(isDialog())).assertIsDisplayed()
        assertTrue(api.requestBodies.none { it.first == "POST" })
    }

    @Test fun aPastTimeIsAccepted() {
        open(now.minusSeconds(3_600))

        compose.onNodeWithText(MEASUREMENT_FUTURE_TIME).assertDoesNotExist()
        compose.onNodeWithText("Save reading").assertIsEnabled()
    }

    @Test fun theRefusalLiftsOnceTheTimeArrives() {
        open(now.plusSeconds(60))
        compose.onNodeWithText("Save reading").assertIsNotEnabled()

        // The phone slept through most of the minute: only the wall clock moved on.
        clock.wall += 60_000
        compose.mainClock.advanceTimeBy(2_000)

        compose.onNodeWithText(MEASUREMENT_FUTURE_TIME).assertDoesNotExist()
        compose.onNodeWithText("Save reading").assertIsEnabled()
    }

    @Test fun tomorrowCannotBePicked() {
        open(now.minusSeconds(3_600))
        compose.onNodeWithText("Taken", substring = false).performScrollTo().performClick()
        val picker = compose.onNodeWithContentDescription("Taken date picker")
        val today = picker.fetchSemanticsNode().config[androidx.compose.ui.semantics.SemanticsProperties.StateDescription]

        picker.performClick()
        compose.onNodeWithContentDescription("Switch to text input mode").performClick()
        compose.onNode(hasSetTextAction() and hasText("Date", substring = false)).performTextReplacement("10172026")
        compose.onNodeWithText("OK", substring = false).assertIsNotEnabled()
        compose.onAllNodesWithText("Cancel", substring = false).onLast().performClick()

        picker.assert(hasStateDescription(today))
        compose.onNodeWithText("Done", substring = false).performClick()
        compose.onNodeWithText("Save reading").assertIsEnabled()
    }

    /** What the queue holds after Save: [OfflineQueue.PendingWrite.takenNow]. */
    private fun savedAsTakenNow(repo: com.dossiermd.data.DossierMDRepository): Boolean {
        fun rows() = kotlinx.coroutines.runBlocking { repo.offlineQueue()!!.projectionSnapshot() }
        compose.onNodeWithText("Save reading").performClick()
        compose.waitUntil(30_000) { rows().isNotEmpty() }
        return rows().single().takenNow
    }

    @Test fun onlyATimeNobodyPickedMayBePutRight() {
        assertTrue(savedAsTakenNow(open(now)))
    }

    @Test fun aClockChangedWhileTheFormWasOpenPutsNothingRight() {
        val repo = open(now.minusSeconds(3_600))
        clock.wall -= 1_800_000
        assertFalse(savedAsTakenNow(repo))
    }

    @Test fun aPickedTimeIsNeverPutRight() {
        val repo = open(now)
        compose.onNodeWithText("Taken", substring = false).performScrollTo().performClick()
        compose.onNodeWithContentDescription("Taken date picker").performClick()
        compose.onNodeWithContentDescription("Switch to text input mode").performClick()
        compose.onNode(hasSetTextAction() and hasText("Date", substring = false)).performTextReplacement("10152026")
        compose.onNodeWithText("OK", substring = false).performClick()
        compose.onNodeWithText("Done", substring = false).performClick()

        assertFalse(savedAsTakenNow(repo))
    }

    @Test fun aFormLeftOpenPastMidnightOffersTheNewDay() {
        open(now.minusSeconds(3_600))
        clock.wall += 24 * 3_600_000L
        compose.onNodeWithText("Taken", substring = false).performScrollTo().performClick()

        compose.onNodeWithContentDescription("Taken date picker").performClick()
        compose.onNodeWithContentDescription("Switch to text input mode").performClick()
        compose.onNode(hasSetTextAction() and hasText("Date", substring = false)).performTextReplacement("10172026")
        compose.onNodeWithText("OK", substring = false).performClick()

        compose.onNodeWithContentDescription("Taken date picker").assert(hasStateDescription(fmtDate("2026-10-17")))
    }

    @Test fun anEditThatLeavesTheStoredTimeAloneCanStillBeSaved() {
        // A device whose clock runs slightly fast can store a time just ahead of this phone's.
        val stored = MeasurementOut("w-1", "mem-1", "weight", "kg", now.plusSeconds(90).toString(), 82.0, source = "manual")
        val repo = repository()
        compose.renderScreen { EditMeasurementPage(repo, FAMILY_ID, stored, onDone = {}) }
        compose.onNodeWithContentDescription("Weight value").performTextReplacement("81.5")

        compose.onNodeWithText(MEASUREMENT_FUTURE_TIME).assertDoesNotExist()
        compose.onNodeWithText("Save changes").assertIsEnabled()
    }
}
