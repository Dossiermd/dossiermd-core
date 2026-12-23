package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.lifecycle.viewModelScope
import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.JsonParser
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.IOException
import javax.crypto.spec.SecretKeySpec

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class NutritionInlineRetryTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    private val ownedModels = androidx.lifecycle.ViewModelStore()
    private var ownedVault: OfflineVault? = null
    private var ownedTokens: TokenStore? = null
    private lateinit var previousPreferences: AccountFormatPreferences
    private lateinit var previousRuntime: DisplayRuntime
    private lateinit var previousTemperatureUnit: String
    private lateinit var previousUnitSystem: String
    private fun own(model: MainViewModel) = model.also {
        ownedModels.put("nutrition", it)
        ownedTokens = it.repo.tokens
    }
    private fun retireFixture() {
        try {
            ownedModels.clear()
            // Capture receipts precede the repository sender. Retire its owner before
            // resetting OfflineState, as in NutritionCatalogueDeadlineTest.
            ownedVault?.wipeAll()
            ownedTokens?.let { compose.clearSessionStore(it) }
        } finally {
            DateFormatPrefs.apply(previousPreferences, previousRuntime)
            TempUnitPrefs.set(previousTemperatureUnit)
            UnitSystemPrefs.set(previousUnitSystem)
            OfflineState.markOnline()
        }
    }
    private val base = "families/$FAMILY_ID"
    private val food = """{"id":"f1","member_id":"mem-1","logged_on":"2026-08-30","meal":"breakfast","name":"Soup","quantity":1,"source":"manual","nutrients":{"calories":350}}"""
    private val preset = """{"id":"p1","name":"Usual lunch","meal":"lunch","nutrients":{"calories":450}}"""
    private val water = """{"id":"w1","member_id":"mem-1","metric_type":"other","custom_metric":"hydration","unit":"ml","value":200,"measured_at":"2026-08-30T08:00:00Z","source":"manual"}"""
    @Before fun setup() {
        val format = DateFormatPrefs.context
        previousPreferences = AccountFormatPreferences(format.country, format.dateStyle, format.timeStyle, DateFormatPrefs.timeZone)
        previousRuntime = deviceDisplayRuntime()
        previousTemperatureUnit = TempUnitPrefs.unit
        previousUnitSystem = UnitSystemPrefs.system
        ActivePerson.memberId = null
        OfflineState.markOnline()
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
        api.on("$base/nutrition-goal", """{"member_id":"mem-1","calorie_target":2000,"protein_g":0,"carbs_g":0,"fat_g":0,"water_target_ml":2000}""")
        api.on("$base/food-entries", "[$food]")
        api.on("$base/usage", """{"nutrition_units":"metric"}""")
        api.on("$base/measurements", canonicalReadingsJson("[$water]"))
        api.on("$base/meal-presets", "[$preset]")
    }
    @After fun cleanup() {
        try { retireFixture() } finally { api.stop() }
    }
    private fun open(scale: Float = 1f, repository: DossierMDRepository = api.repository(),
                     viewModel: MainViewModel = own(testViewModel(repository))) {
        compose.renderScreen(fontScale = scale, theme = if (scale > 1f) ThemeMode.DARK else ThemeMode.LIGHT) {
            NutritionScreen(viewModel, testSession(), currentDay = "2026-08-30")
        }
        compose.awaitText("10% of your daily target")
    }
    private fun waterControls() = compose.onNodeWithText("10% of your daily target").performScrollTo()
    private fun writes(method: String, endpoint: String) = api.requestBodies.filter { it.first == method && it.second == "$base/$endpoint" }
    private fun same(method: String, endpoint: String) {
        val rows = writes(method, endpoint)
        Assert.assertEquals(2, rows.size)
        Assert.assertEquals(rows[0].third, rows[1].third)
    }
    @Test fun customWaterRejectsWithoutClearingDraftAndRetriesExactCapture() {
        api.onMethod("$base/measurements", "POST", "{}", 503)
        open(2f); waterControls()
        compose.onNodeWithText("Custom", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("ml", substring = false).performScrollTo().performTextInput("275")
        compose.onNodeWithContentDescription("Add custom water").performScrollTo().performClick()
        // Water is a keyed create; a 503 may hide a committed write, so the card
        // says the outcome is unknown and keeps the frozen amount for Retry (not "couldn't log").
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("275", substring = false).assertExists()
        compose.onNodeWithText("‹ Prev").assertIsNotEnabled()
        compose.onNodeWithText(KEYED_WRITE_UNKNOWN, substring = true).performScrollTo()
        compose.capture("nutrition-water-save-failed-large")
        api.onMethod("$base/measurements", "POST", water, 200, 1200)
        compose.onNodeWithText("Retry", substring = false).performScrollTo().performClick()
        compose.awaitText("Water saved.")
        same("POST", "measurements")
        Assert.assertEquals(275.0, JsonParser.parseString(writes("POST", "measurements").last().third).asJsonObject["value"].asDouble, 0.0)
        compose.onNodeWithText("275", substring = false).assertDoesNotExist()
    }
    @Test fun undoFailureRetainsTheSameWaterIdUntilReceipt() {
        api.onMethod("$base/measurements/w1", "DELETE", "{}", 503)
        open(); waterControls()
        compose.onNodeWithText("Undo", substring = false).performScrollTo().performClick()
        compose.awaitText("Couldn't undo this water entry.")
        compose.onNodeWithText("10% of your daily target").assertExists()
        api.onMethod("$base/measurements/w1", "DELETE", "", 204)
        api.on("$base/measurements", "[]")
        compose.onNodeWithText("Retry", substring = false).performScrollTo().performClick()
        compose.awaitText("Water entry removed.")
        same("DELETE", "measurements/w1")
    }
    @Test fun transportFailureUsesActualEncryptedQueueAndTruthfulOfflineReceipt() {
        val session = testSession()
        val vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }.also { ownedVault = it }
        val repo = api.repository(vault)
        val vm = own(compose.loggedInTestViewModel(repo, session))
        // Establish the real queue scope after tokenless restore has finished its private-state wipe.
        vault.setActiveScope(session.me.id, FAMILY_ID)
        val delegate = repo.rawApi
        repo.rebindApi(object : ApiService by delegate {
            override suspend fun createMeasurement(familyId: String, idempotencyKey: String?, body: okhttp3.RequestBody): com.dossiermd.data.MeasurementCreateReceipt = throw IOException("offline")
        })
        open(repository = repo, viewModel = vm); waterControls()
        compose.onNodeWithText("250 ml", substring = false).performScrollTo().performClick()
        // One receipt sentence for every capture (OFFLINE_RECEIPT): water, a saved meal and a
        // food all confirm the same way, in place.
        compose.awaitText(CAPTURE_RECEIPT)
        compose.onNodeWithText("Retry", substring = false).assertDoesNotExist()
        val queued = runBlocking { vault.queue(session.me.id).snapshot() }
        Assert.assertEquals(1, queued.size)
        Assert.assertEquals(FAMILY_ID, queued.single().familyId)
        val body = JsonParser.parseString(queued.single().bodyJson).asJsonObject
        Assert.assertEquals("hydration", body["custom_metric"].asString)
        Assert.assertEquals("2026-08-30T12:00:00Z", body["measured_at"].asString)
        Assert.assertEquals(250.0, body["value"].asDouble, 0.0)
    }
    @Test fun retiringFixtureCancelsSessionAndRejectsLateWaterSender() {
        val formatBefore = DateFormatPrefs.context
        val temperatureBefore = TempUnitPrefs.unit
        val unitsBefore = UnitSystemPrefs.system
        val session = testSession().let { it.copy(me = it.me.copy(
            country = "US", date_style = "mdy", time_style = "h12", timezone = "America/New_York",
            temperature_unit = "f", unit_system = "imperial",
        )) }
        val vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }.also { ownedVault = it }
        val repo = api.repository(vault)
        val vm = own(compose.loggedInTestViewModel(repo, session))
        val modelJob = vm.viewModelScope.coroutineContext[kotlinx.coroutines.Job]!!
        Assert.assertTrue(modelJob.isActive)
        Assert.assertEquals("America/New_York", DateFormatPrefs.timeZone)
        vault.setActiveScope(session.me.id, FAMILY_ID)
        val started = kotlinx.coroutines.CompletableDeferred<Unit>()
        val finish = kotlinx.coroutines.CompletableDeferred<Unit>()
        repo.rebindApi(object : ApiService by repo.rawApi {
            override suspend fun createMeasurement(familyId: String, idempotencyKey: String?, body: okhttp3.RequestBody): com.dossiermd.data.MeasurementCreateReceipt {
                started.complete(Unit)
                finish.await()
                throw IOException("retired fixture lost its connection")
            }
        })
        try {
            Assert.assertEquals(QuickLogOutcome.CAPTURED, compose.runSessionIo {
                repo.logMeasurement(FAMILY_ID, MeasurementCreate("mem-1", "other", 250.0, unit = "ml",
                    measured_at = "2026-08-30T12:00:00Z", custom_metric = "hydration"), confirmOffline = false)
            })
            compose.runSessionIo { kotlinx.coroutines.withTimeout(5_000) { started.await() } }
            val queue = repo.offlineQueue()!!
            retireFixture()
            Assert.assertFalse("The fixture must release its ViewModel scope", modelJob.isActive)
            Assert.assertNull("The old sender must lose its vault owner", repo.offlineScope())
            finish.complete(Unit)
            // Same completion barrier as NutritionCatalogueDeadlineTest: the sender holds
            // this mutex until its failure path has finished, including any offline publish.
            compose.runSessionIo {
                kotlinx.coroutines.withTimeout(5_000) { queue.sendMutex.lock() }
                queue.sendMutex.unlock()
            }
            Assert.assertFalse("A retired sender must not mark the next fixture offline", OfflineState.offline)
            Assert.assertEquals(formatBefore, DateFormatPrefs.context)
            Assert.assertEquals(temperatureBefore, TempUnitPrefs.unit)
            Assert.assertEquals(unitsBefore, UnitSystemPrefs.system)
        } finally { finish.complete(Unit) }
    }
    @Test fun savedMealRetryDoesNotCompleteOnboardingBeforeReceipt() {
        api.onMethod("$base/meal-presets/p1/log", "POST", "{}", 503)
        open()
        compose.awaitText("Usual lunch")
        compose.onNodeWithText("Log", substring = false).performScrollTo().performClick()
        // The one-tap re-log is a keyed create; a 503 is an unknown outcome.
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        Assert.assertTrue(api.requestBodies.none { it.first == "PATCH" && it.second == "me" })
        compose.onNodeWithText("Log", substring = false).assertIsNotEnabled()
        api.onMethod("$base/meal-presets/p1/log", "POST", food, 200, 1200)
        compose.onNodeWithText("Retry", substring = false).performScrollTo().performClick()
        compose.awaitText("Meal logged.")
        same("POST", "meal-presets/p1/log")
        val body = JsonParser.parseString(writes("POST", "meal-presets/p1/log").last().third).asJsonObject
        Assert.assertEquals("mem-1", body["member_id"].asString)
        Assert.assertEquals("2026-08-30", body["logged_on"].asString)
    }
    /**
     * Each saved meal owns its own keyed re-log attempt (its own
     * endpoint). They used to share one write, so after a correctable refusal on one meal a tap on
     * ANOTHER meal hit the owner mismatch, cleared the first attempt and silently dropped the tap.
     */
    @Test fun eachSavedMealOwnsItsAttemptSoARefusalNeverSwallowsAnotherMealsTap() {
        val dinner = """{"id":"p2","name":"Usual dinner","meal":"dinner","nutrients":{"calories":600}}"""
        api.on("$base/meal-presets", "[$preset,$dinner]")
        api.onMethod("$base/meal-presets/p1/log", "POST", """{"detail":"Fictional refusal"}""", 422)
        api.onMethod("$base/meal-presets/p2/log", "POST", food, 200)
        open()
        compose.awaitText("Usual dinner")
        compose.onAllNodesWithText("Log", substring = false)[0].performScrollTo().performClick()
        compose.waitUntil(10_000) { writes("POST", "meal-presets/p1/log").size == 1 }
        // Once the refusal has settled (nothing in flight) both meals' Log are usable again.
        compose.waitUntil(10_000) { compose.onAllNodes(hasText("Log", substring = false) and isEnabled()).fetchSemanticsNodes().size == 2 }
        compose.onAllNodesWithText("Log", substring = false)[1].performScrollTo().assertIsEnabled().performClick()
        compose.awaitText("Meal logged.")
        Assert.assertEquals("the second meal's tap reached the server", 1, writes("POST", "meal-presets/p2/log").size)
        Assert.assertEquals("the refused meal was not re-sent", 1, writes("POST", "meal-presets/p1/log").size)
        // The refused meal still holds its own attempt and copy: its Log stays usable for a correction.
        compose.onAllNodesWithText("Log", substring = false)[0].assertIsEnabled()
    }
    @Test fun foodDeletionKeepsEnlargedConfirmationOnFailure() = delete(presetDelete = false)
    @Test fun savedMealDeletionKeepsConfirmationOnFailure() = delete(presetDelete = true)
    private fun delete(presetDelete: Boolean) {
        val endpoint = if (presetDelete) "meal-presets/p1" else "food-entries/f1"
        api.onMethod("$base/$endpoint", "DELETE", "{}", 503)
        open(if (presetDelete) 1f else 2f)
        if (presetDelete) {
            compose.awaitText("Usual lunch")
            compose.onNodeWithText("Delete", substring = false).performScrollTo().performClick()
        } else {
            // open() only waits on the water summary; the food diary is a second request, so
            // await the row itself before reaching for it (as the preset branch already does).
            compose.awaitText("Soup")
            compose.onNodeWithText("Soup", substring = false).performScrollTo().performClick()
        }
        val title = if (presetDelete) "Delete saved meal" else "Remove food"
        compose.awaitText(title)
        val button = hasText("Delete", substring = false) and hasAnyAncestor(isDialog())
        compose.onNode(button).performClick()
        compose.awaitText(if (presetDelete) "Couldn't delete this saved meal." else "Couldn't remove this food.")
        compose.onNodeWithText(title).assertExists()
        if (!presetDelete) compose.captureDialog("nutrition-food-delete-failed-large")
        api.onMethod("$base/$endpoint", "DELETE", "", 204)
        api.on("$base/${if (presetDelete) "meal-presets" else "food-entries"}", "[]")
        compose.onNode(button).performClick()
        compose.waitUntil(10_000) { compose.onAllNodesWithText(title).fetchSemanticsNodes().isEmpty() }
        same("DELETE", endpoint)
    }
}
