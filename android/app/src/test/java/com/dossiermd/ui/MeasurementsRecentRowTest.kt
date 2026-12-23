package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.ComposeContentTestRule
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MeasurementCreate
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.QuickLogOutcome
import com.dossiermd.data.offline.OfflineVault
import com.google.gson.Gson
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant
import java.time.LocalDate
import javax.crypto.spec.SecretKeySpec

/**
 * A Recent row opens the reading (the chevron's promise); it never deletes it. Delete is a swipe,
 * and only on a reading this person entered — a device row is not theirs to flick away. A refused
 * delete keeps the row and says why, and a reading captured offline is listed from the moment it
 * is captured rather than vanishing until replay.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class MeasurementsRecentRowTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    private val day = LocalDate.of(2026, 9, 8)
    private val now = Instant.parse("2026-09-08T12:00:00Z").toEpochMilli()
    private val manual = MeasurementOut("bp-manual", "mem-1", "blood_pressure", "mmHg", "2026-09-08T08:00:00Z", 128.0, 82.0, source = "manual")
    private val device = MeasurementOut("bp-device", "mem-1", "blood_pressure", "mmHg", "2026-09-07T08:00:00Z", 131.0, 84.0, source = "device", source_label = "OMRON")

    /** Whatever stored a session must clear it: `TokenStore` caches ONE DataStore per process. */
    private var tokenHolder: com.dossiermd.data.DossierMDRepository? = null

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"; OfflineState.markOnline(); tokenHolder = null
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1"}]""")
            .on("$base/measurements", canonicalReadingsJson(gson.toJson(listOf(device, manual))))
            .on("$base/metric-ranges", "[]")
            // No personal range, so the server delivers the general blood pressure reference.
            .onSummaryPolicies(FAMILY_ID) { _, metric -> if (metric == "blood_pressure") testGeneralBpRange() else null }
            .on("$base/measurements/daily", """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[]}""")
    }
    @After fun teardown() {
        runBlocking { tokenHolder?.tokens?.clear() }
        api.stop(); ActivePerson.memberId = null; OfflineState.markOnline()
    }

    private fun render(repo: com.dossiermd.data.DossierMDRepository = api.repository()) {
        val vm = testViewModel(repo)
        compose.renderScreen {
            MeasurementsScreen(
                vm, testSession(onboarding = mapOf("measurements" to "done")),
                preselectMetric = "blood_pressure", currentDay = day, currentTimeMillis = now,
                onLogReading = { _, _, _ -> }, readClock = { now },
            )
        }
    }
    @Test fun tappingARecentRowOpensTheReadingInsteadOfAskingToDeleteIt() {
        render()
        compose.awaitText("128/82 mmHg")
        compose.onNode(hasText("128/82 mmHg", substring = true) and hasClickAction()).performClick()
        compose.awaitText("Edit reading")
        compose.onNodeWithText("Delete reading?").assertDoesNotExist()
        compose.onNodeWithContentDescription("Systolic value").assertTextContains("128")
    }

    @Test fun onlyAUserEnteredRowCarriesTheDeleteGesture() {
        render()
        compose.awaitText("128/82 mmHg")
        // The swipe is invisible to TalkBack without its custom action, so the custom action IS
        // the structural evidence that the gesture is there — or withheld.
        Assert.assertEquals(
            listOf("Delete"),
            compose.swipeRowFor("128/82 mmHg")
                .fetchSemanticsNode().config[SemanticsActions.CustomActions].map { it.label },
        )
        compose.onAllNodes(
            SemanticsMatcher.keyIsDefined(SemanticsActions.CustomActions) and
                hasAnyDescendant(hasText("131/84 mmHg", substring = true)),
        ).assertCountEquals(0)
    }

    @Test fun aRefusedDeleteKeepsTheRowAndSaysWhy() {
        api.onMethod("$base/measurements/bp-manual", "DELETE", "{}", 503)
        render()
        compose.awaitText("128/82 mmHg")
        // The all-time series probe is its own read; its nudge moves Recent down. Settle it
        // before the capture or the golden depends on which response landed first.
        compose.awaitText("readings so far")
        compose.onNodeWithText("No readings in this range").assertExists()
        compose.onNodeWithText("Measurement chart unavailable — retained readings need review.").assertDoesNotExist()
        compose.swipeDeleteRecent("128/82 mmHg")
        compose.awaitText("Delete reading?")
        compose.onNode(hasText("Delete", substring = false) and hasClickAction() and hasAnyAncestor(isDialog()))
            .performClick()
        compose.awaitText("Couldn't delete this reading.")
        compose.capture("measurements-recent-delete-failed")
        compose.onNodeWithText("Cancel", substring = false).performClick()
        compose.onNodeWithText("128/82 mmHg").assertExists()
    }

    @Test fun aReadingCapturedOfflineIsListedAsQueued() {
        val vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        val repo = api.repository(vault)
        // Let the token-less restore settle FIRST: signing out wipes the vault, and with it the
        // queue this test is about. The scope is established afterwards, then the capture.
        val vm = compose.loggedInTestViewModel(repo)
        vault.setActiveScope("user-1", FAMILY_ID)
        // Only the WRITE loses its transport; the reads still answer, which is the ordinary
        // "open the app, lose signal, log a reading" journey.
        val delegate = repo.rawApi
        repo.rebindApi(object : com.dossiermd.data.ApiService by delegate {
            override suspend fun createMeasurement(familyId: String, idempotencyKey: String?, body: okhttp3.RequestBody): com.dossiermd.data.MeasurementCreateReceipt =
                throw java.net.SocketException("transport unavailable")
        })
        compose.renderScreen {
            MeasurementsScreen(
                vm, testSession(onboarding = mapOf("measurements" to "done")),
                preselectMetric = "blood_pressure", currentDay = day, currentTimeMillis = now,
                onLogReading = { _, _, _ -> }, readClock = { now },
            )
        }
        compose.awaitText("128/82 mmHg")
        // The failed send puts the page offline: a summary or probe still on its way would then fail.
        compose.settleFakeApi()
        val outcome = runBlocking {
            repo.logMeasurement(
                FAMILY_ID,
                MeasurementCreate("mem-1", "blood_pressure", value = 142.0, value2 = 88.0, unit = "mmHg",
                    measured_at = "2026-09-08T09:30:00Z", source = "manual"),
                confirmOffline = false,
            )
        }
        Assert.assertEquals(QuickLogOutcome.CAPTURED, outcome)
        // The entry is in the record from the moment it is captured, not from the moment it syncs.
        val captured = runBlocking { repo.offlineQueue()!!.snapshot() }.single()
        Assert.assertTrue("capture must remain replayable", captured.willReplay)
        Assert.assertTrue(captured.bodyJson, captured.bodyJson.contains("142.0"))
        compose.awaitText("142/88 mmHg")
        compose.awaitText("Queued")
        compose.awaitText("readings so far")
        compose.onNodeWithText("No readings in this range").assertExists()
        compose.onNodeWithText("Measurement chart unavailable — retained readings need review.").assertDoesNotExist()
        // The failed send latches known-offline on its own time; the page shows it, so capture after it.
        compose.waitUntilShowing(20_000) { OfflineState.shortCircuit }
        compose.capture("measurements-recent-queued")

        // The 90-day fixture has no buckets. At raw resolution both saved pairs are eligible;
        // the local capture has no server canonical lane yet and must stay out of the chart.
        // Reconnect the reads after the failed sender set the offline latch; keep its queue.
        compose.runOnIdle { OfflineState.markOnline() }
        compose.onNodeWithContentDescription("Time range, 90 days. Change").performClick()
        compose.onNodeWithText("7 days", substring = false).performClick()
        compose.waitUntil(10_000) {
            compose.onAllNodesWithContentDescription("Measurement chart, 2 readings", substring = true)
                .fetchSemanticsNodes().isNotEmpty()
        }
        // Exactly this description, read back so a mismatch names what the chart announced.
        val announced = compose.onAllNodesWithContentDescription("Measurement chart, 2 readings", substring = true)
            .fetchSemanticsNodes().first().config[androidx.compose.ui.semantics.SemanticsProperties.ContentDescription].joinToString()
        Assert.assertTrue("announced: $announced",
            announced.startsWith("Measurement chart, 2 readings, systolic and diastolic, latest 128/82 mmHg"))
        compose.onNodeWithText("Measurement chart unavailable — retained readings need review.").assertDoesNotExist()
        compose.awaitText("142/88 mmHg")
        compose.awaitText("Queued")
        val pendingBody = com.google.gson.JsonParser.parseString(captured.bodyJson).asJsonObject
        Assert.assertFalse(pendingBody.has("canonical_value"))
        Assert.assertFalse(pendingBody.has("canonical_version"))
        Assert.assertTrue(runBlocking { repo.offlineQueue()!!.snapshot() }.single().willReplay)
    }

    @Test fun rawChartKeepsEligibleReadingsAndCountsOnlyExcludedSavedRows() {
        val excluded = canonicalReadingFixture(manual).copy(id = "bp-review", value = 999.0,
            unit = "cups", canonical_value = null, canonical_value2 = null,
            canonical_unit = null, canonical_status = "unconvertible")
        api.on("$base/measurements", gson.toJson(listOf(canonicalReadingFixture(device), canonicalReadingFixture(manual), excluded)))
        render()
        compose.awaitText("readings so far")
        compose.onNodeWithContentDescription("Time range, 90 days. Change").performClick()
        compose.onNodeWithText("7 days", substring = false).performClick()
        compose.waitUntil(10_000) {
            compose.onAllNodesWithContentDescription("Measurement chart, 2 readings", substring = true)
                .fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Measurement chart unavailable — retained readings need review.").assertDoesNotExist()
        compose.onAllNodesWithText("1 excluded from calculations — Unit needs review.")[0].assertExists()
    }

    @Test fun excludedOnlyBucketsKeepTheReviewState() {
        api.on("$base/measurements/daily", """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[{"member_id":"mem-1","metric_type":"blood_pressure","day":"2026-09-08","grain":"hour","hour":8,"count":0,"n_total":1,"excluded_unconvertible":1,"unavailable_reason":"no_convertible_values","unit":"mmHg"}]}""")
        render()
        compose.awaitText("Measurement chart unavailable — retained readings need review.")
        compose.onNodeWithText("No readings in this range").assertDoesNotExist()
    }

    @Test fun excludedOnlyRawReadingsKeepTheReviewState() {
        val excluded = canonicalReadingFixture(manual).copy(value = 999.0, unit = "cups",
            canonical_value = null, canonical_value2 = null, canonical_unit = null,
            canonical_status = "unconvertible")
        api.on("$base/measurements", gson.toJson(listOf(excluded)))
        render()
        compose.awaitText("reading so far")
        compose.onNodeWithContentDescription("Time range, 90 days. Change").performClick()
        compose.onNodeWithText("7 days", substring = false).performClick()
        compose.awaitText("Measurement chart unavailable — retained readings need review.")
        compose.onNodeWithText("No readings in this range").assertDoesNotExist()
    }
}

/** The swipe row wrapping a Recent reading, found by the text of the row inside it. */
internal fun ComposeContentTestRule.swipeRowFor(title: String) = onNode(
    SemanticsMatcher.keyIsDefined(SemanticsActions.CustomActions) and
        hasAnyDescendant(hasText(title, substring = true)),
)

/**
 * Reveal-and-trigger the row's Delete.
 *
 * Driven through the swipe's own accessibility custom action rather than `swipeRight()`: at phone
 * width under a paused main clock the gesture never reaches `confirmValueChange`, and the custom
 * action is the same `onTrigger` — it is also the only route a screen-reader user has.
 */
internal fun ComposeContentTestRule.swipeDeleteRecent(title: String) {
    swipeRowFor(title).fetchSemanticsNode().config[SemanticsActions.CustomActions]
        .first { it.label == "Delete" }.action()
}
