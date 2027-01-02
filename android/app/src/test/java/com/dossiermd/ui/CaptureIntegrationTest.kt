package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.ui.design.UndoQueue
import java.time.LocalDate
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class CaptureIntegrationTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    private val base = "families/$FAMILY_ID"

    @Before fun setup() {
        OfflineState.markOnline()
        ActivePerson.memberId = null
        api = FakeApi()
        vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
        api.on("$base/usage", "{}")
    }
    @After fun teardown() { api.stop(); OfflineState.markOnline(); ActivePerson.memberId = null }

    /** Vault captures, their senders' receipts and viewModelScope work resume on Robolectric's
     *  paused main looper, which compose's waitUntil does not run. */
    private fun pumpMainLooper() = org.robolectric.Shadows.shadowOf(android.os.Looper.getMainLooper()).idle()
    private fun awaitPumped(text: String) =
        compose.waitUntil(20_000) { pumpMainLooper(); compose.onAllNodesWithText(text, substring = true).fetchSemanticsNodes().isNotEmpty() }

    @Test fun pendingWaterAppearsInTheTrendsWindowWithoutClaimingASavedAverage() {
        api.on("$base/food-entries", "[]")
        api.on("$base/nutrition-goal", """{"member_id":"mem-1","water_target_ml":2000,"nutrient_targets":{}}""")
        api.on("$base/measurements", "[]")
        val repo = api.repository(vault)
        val vm = compose.loggedInTestViewModel(repo, testSession())
        vault.setActiveScope("user-1", FAMILY_ID)
        compose.renderScreen {
            NutritionTrendsScreen(vm, testSession(), currentDay = "2026-08-30")
        }
        awaitPumped("No food logged in these 7 days")
        runBlocking {
            repo.rebindApi(object : ApiService by repo.rawApi {
                override suspend fun createMeasurement(familyId: String, idempotencyKey: String?, body: okhttp3.RequestBody): com.dossiermd.data.MeasurementCreateReceipt =
                    throw java.net.SocketException("connection lost")
            })
            repo.logMeasurement(FAMILY_ID, MeasurementCreate(member_id = "mem-1", metric_type = "other",
                custom_metric = "hydration", value = 250.0, unit = "ml", measured_at = "2026-08-30T08:00:00Z"), confirmOffline = false)
        }
        awaitPumped("250 ml pending on this device")
        compose.onNodeWithText("250 ml pending on this device").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("250 ml on average", substring = true).assertDoesNotExist()
    }

    @Test fun anAcknowledgedDoseAlreadyInTheReadIsCountedOnceInTheQuickSheet() {
        val day = LocalDate.of(2026, 8, 30)
        val regimen = SupplementOut(id = "metformin", member_id = "mem-1", name = "Metformin",
            kind = "medication", active = true, frequency = "daily", target_per_day = 1)
        val saved = SupplementIntakeOut("dose-1", "metformin", "mem-1", day.toString())
        val confirmed = com.dossiermd.data.offline.OfflineQueue.PendingWrite("capture-1", "supplement_intake",
            FAMILY_ID, "supplements/metformin/log", """{"taken_on":"2026-08-30","taken_at":"2026-08-30T08:00:00Z"}""",
            0, confirmedId = "dose-1")
        compose.renderScreen {
            val scope = androidx.compose.runtime.rememberCoroutineScope()
            val state = androidx.compose.runtime.remember { DoseLogState(UndoQueue(), scope, { _ -> QuickLogOutcome.CAPTURED }) }
            QuickDoseSheet(testSession(), "mem-1", emptyList(), state, listOf(confirmed), day,
                read = { listOf(regimen) }, readIntakes = { _, _ -> listOf(saved) },
                onDismiss = {}, onAddNew = { _, _ -> })
        }
        awaitPumped("1 of 1 today")
        compose.onNodeWithText("2 of 1 today").assertDoesNotExist()
    }

    @Test fun theQuickSheetNeverSaysNothingIsTrackedWhenPrivateMedicationsWereLeftOut() {
        PrivateOmitted.note("/$base/supplements?member_id=mem-1", true)
        try {
            compose.renderScreen {
                val scope = androidx.compose.runtime.rememberCoroutineScope()
                val state = androidx.compose.runtime.remember { DoseLogState(UndoQueue(), scope, { _ -> QuickLogOutcome.CAPTURED }) }
                QuickDoseSheet(testSession(), "mem-1", emptyList(), state, emptyList(), LocalDate.of(2026, 8, 30),
                    read = { emptyList() }, readIntakes = { _, _ -> emptyList() },
                    onDismiss = {}, onAddNew = { _, _ -> })
            }
            awaitPumped(PRIVATE_OMITTED_MESSAGE)
            compose.onNodeWithText("Nothing tracked", substring = true).assertDoesNotExist()
        } finally {
            PrivateOmitted.clear()
        }
    }

    @Test fun aQuickSheetDoseCompletesImmediatelyAndUndoRetractsItWithoutWriting() {
        val day = LocalDate.of(2026, 8, 30)
        val regimen = SupplementOut(id = "metformin", member_id = "mem-1", name = "Metformin",
            kind = "medication", active = true, frequency = "daily", target_per_day = 1)
        var writes = 0
        compose.renderScreen {
            val scope = androidx.compose.runtime.rememberCoroutineScope()
            val state = androidx.compose.runtime.remember { DoseLogState(UndoQueue(), scope, { _ -> writes++; QuickLogOutcome.CAPTURED }) }
            QuickDoseSheet(testSession(), "mem-1", emptyList(), state, emptyList(), day,
                read = { listOf(regimen) }, readIntakes = { _, _ -> emptyList() },
                onDismiss = {}, onAddNew = { _, _ -> })
        }
        awaitPumped("0 of 1 today")
        compose.onNode(hasText("Metformin") and isSelectable()).performClick()
        compose.onNodeWithText("Log dose", substring = false).performScrollTo().performClick()
        awaitPumped("1 of 1 today")
        compose.onNodeWithText("Undo", substring = false).performClick()
        awaitPumped("0 of 1 today")
        Assert.assertEquals(0, writes)
    }

    @Test fun aSleepConflictReceiptCanOpenTheExistingNightForReview() {
        val night = today()
        api.on("$base/sleep-entries", """[{"id":"existing","member_id":"mem-1","night_of":"$night","source":"manual","duration_min":480}]""")
        api.on("$base/events", "[]")
        api.on("$base/measurements", "[]")
        api.onMethod("$base/sleep-entries", "POST",
            """{"detail":{"message":"That night is already logged","entry_id":"existing"}}""", 409)
        val repo = api.signedInRepository(vault)
        compose.renderScreen { SleepScreen(repo, testSession()) }
        // A legacy total without a basis is unknown asleep time.
        awaitPumped("Asleep time not recorded")
        compose.onNodeWithText("Asleep time not recorded", substring = false).assertExists()
        compose.onNodeWithText("8h", substring = false).assertDoesNotExist()
        runBlocking {
            // Sleep now reports the live refusal after retaining the encrypted receipt.
            try {
                repo.logSleep(FAMILY_ID, SleepEntryCreate(member_id = "mem-1", night_of = night, duration_min = 450.0))
                Assert.fail("The live duplicate-night refusal must reach the caller")
            } catch (error: retrofit2.HttpException) {
                Assert.assertEquals(409, error.code())
                val detail = org.json.JSONObject(error.response()!!.errorBody()!!.string()).getJSONObject("detail")
                Assert.assertEquals("existing", detail.getString("entry_id"))
            }
            val receipt = repo.offlineQueue()!!.snapshot().single()
            Assert.assertEquals(409, receipt.failureStatus)
            Assert.assertFalse(receipt.willReplay)
            val detail = org.json.JSONObject(receipt.failureBody!!).getJSONObject("detail")
            Assert.assertEquals("existing", detail.getString("entry_id"))
        }
        awaitPumped("Review existing night")
        compose.onNodeWithText("Review existing night").performScrollTo().performClick()
        awaitPumped("That night is already logged")
        compose.onNodeWithText("Edit that night").performClick()
        awaitPumped("Edit night")
        Assert.assertEquals(1, api.requests.count { it == "POST $base/sleep-entries" })
    }
    /** Parity: the real logger's keyed create hands a live 409 off to the night already
     *  logged (TWIN: iOS SleepScreen dispatchNight, web AddSleepDialog), sending once. */
    @Test fun aLiveDuplicateNightFromTheLoggerOffersTheExistingNight() {
        val night = today()
        api.on("$base/sleep-entries", """[{"id":"existing","member_id":"mem-1","night_of":"$night","source":"manual","duration_min":480,"duration_basis":"reported"}]""")
        api.on("$base/events", "[]")
        api.on("$base/measurements", "[]")
        api.onMethod("$base/sleep-entries", "POST",
            """{"detail":{"message":"That night is already logged","entry_id":"existing","night_of":"$night"}}""", 409)
        val repo = api.signedInRepository(vault)
        compose.renderScreen { SleepScreen(repo, testSession(), "mem-1", openLogger = true) }
        awaitPumped("Just how long")
        compose.onNodeWithText("Just how long").performClick()
        compose.onNode(hasSetTextAction() and hasText("Hours", substring = true)).performTextReplacement("8")
        compose.onNodeWithText("Save", substring = false).performClick()
        awaitPumped("That night is already logged")
        compose.onNodeWithText("Edit that night").assertIsEnabled()
        Assert.assertEquals(1, api.requests.count { it == "POST $base/sleep-entries" })
    }
    @Test fun aConfirmedAdHocDoseStaysVisibleUntilItsReadCatchesUp() {
        api.on("$base/doses", "[]")
        val repo = api.repository(vault)
        val queue = repo.offlineQueue()!!
        runBlocking {
            queue.enqueue(com.dossiermd.data.offline.OfflineQueue.PendingWrite("dose-key", "dose", FAMILY_ID, "doses",
                """{"member_id":"mem-1","name":"Rescue inhaler","kind":"medication","source":"manual","taken_at":"2026-08-30T08:00:00Z"}""", 0))
        }
        compose.renderScreen { DosesSection(repo, FAMILY_ID, "mem-1", false, "Maya") }
        awaitPumped("Rescue inhaler")
        runBlocking { queue.acknowledge("dose-key", "server-dose") }
        compose.waitForIdle()
        compose.onNodeWithText("Rescue inhaler", substring = false).assertExists()
        compose.onNodeWithText("No doses logged.").assertDoesNotExist()
    }

    @Test fun aRefusedQuickSheetDoseHasPersistentReviewActionsAfterCommit() {
        val day = LocalDate.of(2026, 8, 30)
        val regimen = SupplementOut(id = "metformin", member_id = "mem-1", name = "Metformin",
            kind = "medication", active = true, frequency = "daily", target_per_day = 1)
        api.onMethod("$base/supplements/metformin/log", "POST", """{"detail":"Dose exceeds limit"}""", 422)
        val repo = api.signedInRepository(vault)
        lateinit var state: DoseLogState
        compose.renderScreen {
            val scope = androidx.compose.runtime.rememberCoroutineScope()
            // The production dose sender (MainViewModel.doseLogFor): the sheet's dose is the state's
            // own frozen attempt, so the queue key is the Undo echo's.
            state = androidx.compose.runtime.remember { DoseLogState(UndoQueue(), scope, { frozen ->
                repo.logSupplementIntake(FAMILY_ID, frozen.regimenId, frozen.decoded<SupplementIntakeCreate>(), idempotencyKey = frozen.key)
            }, ownerOf = doseWriteOwner(repo, FAMILY_ID), isCurrent = doseWriteCurrent(repo, FAMILY_ID)) }
            val captures = rememberPendingCaptures(repo, FAMILY_ID, "user-1").writes
            QuickDoseSheet(testSession(), "mem-1", emptyList(), state, captures, day,
                read = { listOf(regimen) }, readIntakes = { _, _ -> emptyList() },
                onDismiss = {}, onAddNew = { _, _ -> }, repo = repo)
        }
        awaitPumped("0 of 1 today")
        compose.onNode(hasText("Metformin") and isSelectable()).performClick()
        compose.onNodeWithText("Log dose", substring = false).performScrollTo().performClick()
        awaitPumped("1 of 1 today")
        // The commit runs on the state's own (composition) scope: its keyed send launches there.
        compose.runOnIdle { state.commitScope.launch(start = kotlinx.coroutines.CoroutineStart.UNDISPATCHED) { state.undo.flush()?.invoke() } }
        awaitPumped("Dose refused: Metformin")
        compose.onNodeWithText("Dose exceeds limit").assertExists()
        awaitPumped("Retry sync") // RefusedEntryActions reads its queue row off the main thread first.
        compose.onNodeWithText("Retry sync").assertExists()
        compose.onNodeWithText("Discard").assertExists()
        Assert.assertEquals(1, api.requests.count { it == "POST $base/supplements/metformin/log" })
    }


    @Test fun aBottleReadBeforeThePostAckCountsItsVolumeOnce() {
        api.on("$base/newborn-logs", "[]")
        val repo = api.signedInRepository(vault)
        val ack = kotlinx.coroutines.CompletableDeferred<Unit>()
        val committed = java.util.concurrent.atomic.AtomicBoolean(false)
        val readCommit = java.util.concurrent.atomic.AtomicBoolean(false)
        val stamp = java.time.Instant.parse("2026-08-30T08:00:00Z")
        val row = NewbornLogOut("bottle-row", "mem-1", "bottle", stamp.toString(), ended_at = stamp.toString(), volume_ml = 90.0)
        repo.rebindApi(object : ApiService by repo.rawApi {
            override suspend fun newbornLogs(
                familyId: String, memberId: String?, start: String?, end: String?, limit: Int, cursor: String?,
            ): retrofit2.Response<List<NewbornLogOut>> =
                retrofit2.Response.success(if (committed.get()) { readCommit.set(true); listOf(row) } else emptyList())
            override suspend fun createNewbornLog(familyId: String, idempotencyKey: String?, body: okhttp3.RequestBody): com.dossiermd.data.CreateReceipt {
                committed.set(true); ack.await(); return com.dossiermd.data.CreateReceipt(row.id)
            }
        })
        try {
            compose.renderScreen { NewbornScreen(repo, testSession(), nowMillis = { stamp.toEpochMilli() }) }
            awaitPumped("Since last feed")
            compose.onNodeWithText("Feed", substring = false).performScrollTo().performClick()
            compose.onNodeWithText("Bottle", substring = false).performScrollTo().performClick()
            compose.onNodeWithText("Volume (ml)").performTextInput("90")
            compose.onNodeWithText("Log", substring = false).performClick()
            compose.waitUntil(5_000) { pumpMainLooper(); readCommit.get() }
            Thread.sleep(150) // Let the already-returned GET publish while the POST remains held.
            compose.waitForIdle()
            compose.onNode(hasText("90 ml", substring = false) and hasAnySibling(hasText("Bottle today"))).assertExists()
            compose.onNode(hasText("180 ml", substring = false) and hasAnySibling(hasText("Bottle today"))).assertDoesNotExist()
        } finally { ack.complete(Unit) }
    }

    @Test fun anAdHocDoseReadBeforeThePostAckDisplaysOneDose() {
        api.on("$base/doses", "[]")
        val repo = api.signedInRepository(vault)
        val ack = kotlinx.coroutines.CompletableDeferred<Unit>()
        val committed = java.util.concurrent.atomic.AtomicBoolean(false)
        val readCommit = java.util.concurrent.atomic.AtomicBoolean(false)
        val row = DoseLogOut(id = "dose-row", member_id = "mem-1", name = "Rescue inhaler", kind = "medication", taken_at = "2026-08-30T08:00:00Z")
        repo.rebindApi(object : ApiService by repo.rawApi {
            override suspend fun doses(familyId: String, memberId: String?, kind: String?, start: String?, end: String?, limit: Int?): List<DoseLogOut> =
                if (committed.get()) { readCommit.set(true); listOf(row) } else emptyList()
            override suspend fun createDose(familyId: String, idempotencyKey: String?, body: okhttp3.RequestBody): com.dossiermd.data.CreateReceipt {
                committed.set(true); ack.await(); return com.dossiermd.data.CreateReceipt(row.id)
            }
        })
        try {
            compose.renderScreen { DosesSection(repo, FAMILY_ID, "mem-1", true, "Maya") }
            awaitPumped("No doses logged.")
            compose.onNodeWithText("Log dose", substring = false).performClick()
            compose.onNode(hasText("Name", substring = true) and hasSetTextAction()).performTextInput("Rescue inhaler")
            compose.onNodeWithText("Save dose", substring = false).performClick()
            compose.waitUntil(5_000) { pumpMainLooper(); readCommit.get() }
            Thread.sleep(150) // Let the already-returned GET publish while the POST remains held.
            compose.waitForIdle()
            compose.onAllNodesWithText("Rescue inhaler", substring = true).assertCountEquals(1)
        } finally { ack.complete(Unit) }
    }

    @Test fun aRefusedSleepReceiptIsVisibleEvenWhenTheSavedHistoryIsEmpty() {
        api.on("$base/sleep-entries", "[]")
        api.on("$base/events", "[]")
        api.on("$base/measurements", "[]")
        val repo = api.repository(vault)
        val queue = repo.offlineQueue()!!
        runBlocking {
            queue.enqueue(com.dossiermd.data.offline.OfflineQueue.PendingWrite("sleep-key", "sleep", FAMILY_ID, "sleep-entries",
                """{"member_id":"mem-1","night_of":"2026-08-30","duration_min":450}""", 0))
            queue.setFailure("sleep-key", 422, """{"detail":"Duration refused"}""")
        }
        compose.renderScreen { SleepScreen(repo, testSession()) }
        awaitPumped("Duration refused")
        awaitPumped("Retry sync") // RefusedEntryActions reads its queue row off the main thread first.
        compose.onNodeWithText("Retry sync").assertExists()
        compose.onNodeWithText("Discard").assertExists()
    }

}
