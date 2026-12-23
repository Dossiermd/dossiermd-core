package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.google.gson.JsonParser
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import javax.crypto.spec.SecretKeySpec

/**
 * Logging a food is a quick-log: it must survive being rejected and it must survive being
 * offline. Before this suite the three save paths in `AddFoodDialog` were
 * `runCatching { repo.api.logFood(…) }` followed by an unconditional dismiss, so every failure —
 * a 422, a flat battery of a connection — closed the editor as if the meal had been saved and
 * dropped it.
 *
 * What is pinned here: the wire body of a catalogue pick (unchanged by the rework), the editor
 * staying open with its draft on a rejection, an offline capture landing in the encrypted queue
 * as kind `food_entry` with nothing on the wire and the captured meal appearing in its own meal
 * card with the `Queued` tag, the "save to my foods" tick never silently logging a food whose
 * catalogue row failed, and the saved-meal one-tap queueing as `meal_preset_log`.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class NutritionFoodLoggingTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    private val ownedModels = androidx.lifecycle.ViewModelStore()
    private val ownedVaults = mutableListOf<OfflineVault>()
    private var modelNumber = 0
    private fun own(model: MainViewModel) = model.also { ownedModels.put("model-${modelNumber++}", it) }
    private val base = "families/$FAMILY_ID"
    private val session = testSession(onboarding = mapOf("welcome" to "done", "nutrition" to "done"))
    private val members = """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]"""
    private val catalogItem =
        """{"id":"c1","name":"Porridge","brand":"Oatly","serving_qty":40,"serving_unit":"g","calories":150,"protein_g":5,"carbs_g":27,"fat_g":3}"""
    private val savedRow =
        """{"id":"f9","member_id":"mem-1","logged_on":"2026-08-30","meal":"breakfast","name":"Porridge","quantity":1,"serving_unit":"serving","source":"catalog","nutrients":{"calories":150}}"""

    @Before fun setup() {
        ActivePerson.memberId = null
        OfflineState.markOnline()
        api = FakeApi()
        api.on("$base/members", members)
        api.on("$base/nutrition-goal", """{"member_id":"mem-1","calorie_target":2000,"water_target_ml":2000,"nutrient_targets":{}}""")
        api.on("$base/food-entries", "[]")
        api.on("$base/usage", """{"nutrition_units":"metric"}""")
        api.on("$base/measurements", "[]")
        api.on("$base/meal-presets", "[]")
        api.on("$base/food-catalog", "[$catalogItem]")
        api.onMethod("$base/food-entries", "POST", savedRow)
    }

    @After fun cleanup() {
        ownedModels.clear()
        ownedVaults.forEach { it.wipeAll() }
        OfflineState.markOnline()
        api.stop()
        ActivePerson.memberId = null
    }

    private fun open(
        repository: DossierMDRepository = api.repository(),
        viewModel: MainViewModel = own(testViewModel(repository)),
    ) {
        compose.renderScreen { NutritionScreen(viewModel, session, currentDay = "2026-08-30") }
        // The meal card's own title is an uppercased eyebrow ("BREAKFAST · 0 KCAL"); its "Add"
        // affordance carries the readable name, and it is what the editor is opened from.
        awaitAdd()
    }

    private fun awaitAdd(meal: String = "Breakfast") = compose.waitUntil(20_000) {
        compose.onAllNodesWithContentDescription("Add to $meal").fetchSemanticsNodes().isNotEmpty()
    }

    /** The vault-backed repository every offline case needs, with its queue scope established. */
    private fun offlineRepo(): Pair<OfflineVault, DossierMDRepository> {
        val vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }.also(ownedVaults::add)
        return vault to api.repository(vault)
    }

    private fun scoped(vault: OfflineVault) {
        vault.setActiveScope(session.me.id, FAMILY_ID)
        vault.write(session.me.id, FAMILY_ID, VaultDatasets.MEMBERS, members)
    }

    private fun queued(vault: OfflineVault) = runBlocking { vault.queue(session.me.id).snapshot() }

    private fun openEditor(meal: String = "Breakfast") {
        compose.onNodeWithContentDescription("Add to $meal").performScrollTo().performClick()
        compose.awaitText("Log food")
    }

    private fun inEditor(label: String) = compose.onNode(
        hasText(label, substring = false) and hasClickAction() and hasAnyAncestor(isDialog()),
    )

    private fun field(label: String) = compose.onNode(
        hasText(label, substring = false) and hasSetTextAction() and hasAnyAncestor(isDialog()),
    )

    private fun pickPorridge() {
        field("Search foods").performTextInput("porridge")
        compose.awaitText("Oatly")
        compose.onNode(hasText("Porridge", substring = false) and hasClickAction()).performClick()
        compose.awaitText("kcal total")
    }

    private fun posts() = api.requestBodies.filter { it.first == "POST" && it.second == "$base/food-entries" }

    private fun awaitEditorClosed() = compose.waitUntil(10_000) {
        compose.onAllNodesWithText("Log food", substring = false).fetchSemanticsNodes().isEmpty()
    }

    @Test fun `a catalogue pick still posts the diary body it always posted`() {
        open()
        openEditor()
        // The logger is the app's full-page entry chrome, not a Material dialog with nested scrolls.
        compose.onNodeWithTag("entry-page").assertExists()
        compose.onNodeWithContentDescription("Close").assertExists()
        // The food diary can answer before the roster that names the entry's person.
        compose.awaitText("Maya")
        compose.onNodeWithText("Maya", substring = true).assertExists()
        pickPorridge()
        compose.captureDialog("nutrition-log-food-page")
        inEditor("Add to Breakfast").performClick()
        awaitEditorClosed()

        Assert.assertEquals(1, posts().size)
        val body = JsonParser.parseString(posts().single().third).asJsonObject
        Assert.assertEquals("mem-1", body["member_id"].asString)
        Assert.assertEquals("2026-08-30", body["logged_on"].asString)
        Assert.assertEquals("breakfast", body["meal"].asString)
        Assert.assertEquals("Porridge", body["name"].asString)
        Assert.assertEquals("Oatly", body["brand"].asString)
        Assert.assertEquals(1.0, body["quantity"].asDouble, 0.0)
        Assert.assertEquals("serving", body["serving_unit"].asString)
        Assert.assertEquals("catalog", body["source"].asString)
        Assert.assertEquals(150.0, body["nutrients"].asJsonObject["calories"].asDouble, 0.0)
    }

    @Test fun `a rejected food keeps the editor open with its draft and sends nothing twice`() {
        api.onMethod("$base/food-entries", "POST", """{"detail":"quantity must be positive"}""", 422)
        open()
        openEditor()
        pickPorridge()
        field("Amount").performTextReplacement("2")
        field("Amount").assertIsFocused()
        inEditor("Add to Breakfast").performClick()

        compose.awaitText("quantity must be positive")
        compose.onNodeWithText("Log food", substring = false).assertExists()
        // The canonical decimal border is neutral even while focused; rejection must keep focus.
        field("Amount").assert(hasText("2")).assertIsFocused()
        compose.captureDialog("nutrition-log-food-rejected")
        Assert.assertEquals(1, posts().size)
    }

    @Test fun `an offline custom food is queued, confirmed in place and listed in its meal`() {
        val (vault, repo) = offlineRepo()
        val vm = own(compose.loggedInTestViewModel(repo, session))
        scoped(vault)
        OfflineState.markOffline(1_788_851_100_000L)
        open(repo, vm)
        openEditor()
        inEditor("Custom").performClick()
        field("Food name").performTextInput("Toast and jam")
        field("Calories (kcal)").performTextInput("320")
        inEditor("Add to Breakfast").performClick()

        compose.awaitText(OFFLINE_RECEIPT)
        awaitEditorClosed()
        val entry = queued(vault).single()
        Assert.assertEquals("food_entry", entry.kind)
        Assert.assertEquals("food-entries", entry.pathSuffix)
        Assert.assertEquals("POST", entry.method)
        Assert.assertEquals(FAMILY_ID, entry.familyId)
        val body = JsonParser.parseString(entry.bodyJson).asJsonObject
        Assert.assertEquals("Toast and jam", body["name"].asString)
        Assert.assertEquals("breakfast", body["meal"].asString)
        Assert.assertEquals("2026-08-30", body["logged_on"].asString)
        Assert.assertEquals(320.0, body["nutrients"].asJsonObject["calories"].asDouble, 0.0)
        Assert.assertTrue("a known-offline capture reached the network: ${api.requests}", api.requests.isEmpty())

        // The captured meal is in the diary where it was logged, tagged, not in a tray.
        compose.onNodeWithText("Toast and jam", substring = false).performScrollTo().assertExists()
        compose.onNodeWithText("Queued", substring = false).assertExists()
        compose.onNodeWithText("Showing food saved for", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Showing water saved for", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Using your last saved targets.").assertDoesNotExist()
        compose.capture("nutrition-food-queued-offline")
    }

    private fun seedDiary(vault: OfflineVault, start: String = "2026-08-01", end: String = "2026-08-30", day: String = "2026-08-30") =
        vault.write(session.me.id, FAMILY_ID, VaultDatasets.FOOD_ENTRIES,
            """{"rows":[{"id":"f1","member_id":"mem-1","logged_on":"$day","meal":"lunch","name":"Lentil soup","quantity":1,"serving_unit":"bowl","nutrients":{"calories":410}}],"start":"$start","end":"$end","fetched_at":1000}""")

    private fun capture(vault: OfflineVault, key: String, kind: String, body: String, parked: String? = null) = runBlocking {
        vault.queue(session.me.id).enqueue(com.dossiermd.data.offline.OfflineQueue.PendingWrite(
            idempotencyKey = key, kind = kind, familyId = FAMILY_ID, pathSuffix = "food-entries", bodyJson = body,
            capturedAtEpochMs = System.currentTimeMillis(), retryBlockedReason = parked))
    }

    @Test fun `offline the saved diary and waiting food make one total`() {
        val (vault, repo) = offlineRepo()
        val vm = own(compose.loggedInTestViewModel(repo, session))
        scoped(vault)
        seedDiary(vault)
        capture(vault, "waiting-toast-1", "food_entry",
            """{"member_id":"mem-1","logged_on":"2026-08-30","meal":"breakfast","name":"Toast and jam","quantity":1,"serving_unit":"slice","nutrients":{"calories":320},"source":"manual"}""")
        capture(vault, "waiting-meal-1", "meal_preset_log", """{"member_id":"mem-1","logged_on":"2026-08-30"}""")
        OfflineState.markOffline(1_788_851_100_000L)
        open(repo, vm)

        compose.awaitText("Lentil soup")
        compose.awaitText("Toast and jam")
        compose.awaitText("730")
        compose.awaitText(SAVED_MEAL_WAITING)
        compose.capture("nutrition-saved-diary-offline")
    }

    /** The refresh after an estimate is saved can end at the saved copy: the food is in it. */
    @Test fun `food confirmed just before the connection drops joins the diary on screen`() {
        val (vault, repo) = offlineRepo()
        val vm = own(compose.loggedInTestViewModel(repo, session))
        scoped(vault)
        seedDiary(vault)
        // It will not be sent by itself, so it is not called syncing.
        capture(vault, "parked-meal-1", "meal_preset_log", """{"member_id":"mem-1","logged_on":"2026-08-30"}""", parked = "clock")
        api.on("$base/food-entries", "[$savedRow]")
        open(repo, vm)
        compose.awaitText("Porridge")

        api.on("$base/food-entries", "down", statusCode = 503)
        val logged = com.google.gson.Gson().fromJson(savedRow.replace("f9", "f10").replace("Porridge", "Rice bowl"), com.dossiermd.data.FoodEntryOut::class.java)
        vault.editFood(session.me.id, FAMILY_ID, com.dossiermd.data.offline.FoodEdit(System.currentTimeMillis(), added = listOf(logged)))
        compose.runOnIdle { OfflineState.markOffline(null); OfflineState.markOnline() }
        compose.awaitText("Rice bowl")
        compose.awaitText("Porridge")
        // The older copy's own rows do not come back over the live answer.
        Assert.assertEquals(0, compose.countOf("Lentil soup"))
        Assert.assertEquals(0, compose.countOf(SAVED_MEAL_WAITING))

        // A copy read after the live answer replaces it, though the refresh itself failed.
        vault.write(session.me.id, FAMILY_ID, VaultDatasets.FOOD_ENTRIES,
            """{"rows":[$savedRow,${savedRow.replace("f9", "f11").replace("Porridge", "Apple")}],"start":"2026-08-01","end":"2026-08-30","fetched_at":${System.currentTimeMillis()}}""")
        compose.runOnIdle { OfflineState.markOffline(null); OfflineState.markOnline() }
        compose.awaitText("Apple")
        compose.awaitText("Porridge")
    }

    @Test fun `offline the Trends row says its figures leave out waiting food`() = runBlocking {
        val (vault, repo) = offlineRepo()
        scoped(vault)
        seedDiary(vault)
        OfflineState.markOffline(1_788_851_100_000L)
        val today = java.time.LocalDate.parse("2026-08-30")
        suspend fun row() = loadTrackerSummary(TrendTracker.NUTRITION, repo, session, "mem-1", null, today, 0L)
        Assert.assertFalse(row().status.contains("waiting"))
        capture(vault, "waiting-meal-1", "meal_preset_log", """{"member_id":"mem-1","logged_on":"2026-08-30"}""")
        Assert.assertTrue(row().status.endsWith("food waiting to sync"))
        // Days before the saved copy are unknown, so the 30-day row is a failed read.
        seedDiary(vault, start = "2026-08-10")
        Assert.assertTrue(runCatching { row() }.isFailure)
    }

    @Test fun `offline the hub's carbohydrate panel says it leaves out waiting food`() {
        val (vault, repo) = offlineRepo()
        scoped(vault)
        val day = todayDate()
        seedDiary(vault, start = day.minusDays(30).toString(), end = day.toString(), day = day.toString())
        capture(vault, "waiting-meal-1", "meal_preset_log", """{"member_id":"mem-1","logged_on":"$day"}""")
        OfflineState.markOffline(1_788_851_100_000L)
        compose.renderScreen { CarbsPanel(repo, FAMILY_ID, "mem-1") }
        compose.awaitText("Daily carbs (g)")
        compose.awaitText(FOOD_WAITING)
    }

    @Test fun `offline a day the saved diary does not hold is not an empty day`() {
        val (vault, repo) = offlineRepo()
        val vm = own(compose.loggedInTestViewModel(repo, session))
        scoped(vault)
        seedDiary(vault, end = "2026-08-29")
        OfflineState.markOffline(1_788_851_100_000L)
        open(repo, vm)

        compose.awaitText("Couldn't load")
        Assert.assertEquals(0, compose.countOf("Nothing logged"))
        Assert.assertEquals(0, compose.countOf("0 kcal"))
        Assert.assertEquals(0, compose.countOf("Lentil soup"))
    }

    @Test fun `saving to my foods offline keeps the draft instead of logging an uncatalogued food`() {
        val (vault, repo) = offlineRepo()
        val vm = own(compose.loggedInTestViewModel(repo, session))
        scoped(vault)
        OfflineState.markOffline(1_788_851_100_000L)
        open(repo, vm)
        openEditor()
        inEditor("Custom").performClick()
        field("Food name").performTextInput("Toast and jam")
        field("Calories (kcal)").performTextInput("320")
        // The tick sits below a 412×900 window's fold — a tap at coordinates the window does not
        // contain is delivered nowhere, so scroll it into the viewport first.
        compose.onNode(isToggleable() and hasAnyAncestor(isDialog())).performScrollTo().performClick()
        inEditor("Add to Breakfast").performClick()

        compose.awaitText("needs a connection")
        compose.onNodeWithText("Log food", substring = false).assertExists()
        field("Food name").assert(hasText("Toast and jam"))
        Assert.assertTrue("nothing may be logged when its catalogue row failed", queued(vault).isEmpty())
    }

    @Test fun `re-logging a recent food carries its original provenance`() {
        api.on(
            "$base/food-entries",
            """[{"id":"f1","member_id":"mem-1","logged_on":"2026-08-29","meal":"lunch","name":"Chicken salad","quantity":1,"serving_unit":"plate","source":"estimate","confidence":0.62,"nutrients":{"calories":420}}]""",
        )
        open()
        openEditor()
        inEditor("Recents").performClick()
        // The Recents list is the food-entries read, which can land after the tab itself does —
        // clicking the row the frame the tab appears finds no node at all.
        val recent = hasText("Chicken salad", substring = false) and hasClickAction() and hasAnyAncestor(isDialog())
        compose.waitUntil(10_000) { compose.onAllNodes(recent).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(recent).performClick()
        awaitEditorClosed()

        val body = JsonParser.parseString(posts().single().third).asJsonObject
        Assert.assertEquals("Chicken salad", body["name"].asString)
        Assert.assertEquals("breakfast", body["meal"].asString)
        Assert.assertEquals("2026-08-30", body["logged_on"].asString)
        Assert.assertEquals("estimate", body["source"].asString)
        Assert.assertEquals(0.62, body["confidence"].asDouble, 1e-9)
    }

    @Test fun `a saved meal tapped with no connection is queued as a meal preset log`() {
        api.on("$base/meal-presets", """[{"id":"p1","name":"Usual lunch","meal":"lunch","nutrients":{"calories":450}}]""")
        val (vault, repo) = offlineRepo()
        val vm = own(compose.loggedInTestViewModel(repo, session))
        scoped(vault)
        val delegate = repo.rawApi
        repo.rebindApi(
            object : ApiService by delegate {
                override suspend fun logMealPreset(familyId: String, presetId: String, idempotencyKey: String?, body: okhttp3.RequestBody): com.dossiermd.data.CreateReceipt =
                    throw java.net.SocketException("connection lost")
            },
        )
        open(repo, vm)
        try { compose.awaitText("Usual lunch") } catch (e: Throwable) {
            throw AssertionError("Saved-meal read: offline=${OfflineState.offline}, scope=${repo.offlineScope()}, " +
                "requests=${api.requests}, tree=" + compose.onRoot().printToString(), e)
        }
        compose.onNodeWithText("Log", substring = false).performScrollTo().performClick()

        try { compose.awaitText(CAPTURE_RECEIPT) } catch (e: Throwable) {
            throw AssertionError("Saved-meal capture: queue=${queued(vault)}, offline=${OfflineState.offline}, " +
                "requests=${api.requests}, tree=" + compose.onRoot().printToString(), e)
        }
        val entry = queued(vault).single()
        Assert.assertEquals("meal_preset_log", entry.kind)
        Assert.assertEquals("meal-presets/p1/log", entry.pathSuffix)
        val body = JsonParser.parseString(entry.bodyJson).asJsonObject
        Assert.assertEquals("mem-1", body["member_id"].asString)
        Assert.assertEquals("2026-08-30", body["logged_on"].asString)
    }
}
