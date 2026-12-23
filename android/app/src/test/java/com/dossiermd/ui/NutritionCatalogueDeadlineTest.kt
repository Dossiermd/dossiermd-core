package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.FoodCatalogCreate
import com.dossiermd.data.FoodCatalogItemOut
import com.dossiermd.data.FoodEntryCreate
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.google.gson.JsonParser
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.advanceTimeBy
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.*
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.atomic.AtomicInteger
import javax.crypto.spec.SecretKeySpec

/**
 * "Save to my foods" puts a catalogue write IN FRONT of the food's quick-log, inside the one
 * [OfflinePolicy.FORM_WRITE_DEADLINE_MS] form deadline. Unbounded, a catalogue row that answered
 * late on a slow link started the quick-log with less than its own attempt left: the form deadline
 * then landed inside that attempt, `quickLog`'s cancellation arm queued the entry, and the page
 * said it could not tell whether the save went through — about an entry that was safely queued.
 *
 * The catalogue row is therefore bounded so the quick-log always keeps its whole attempt and its
 * capture ([OfflinePolicy.WRITE_DEADLINE_MS] each). Virtual time: the composition's effect
 * dispatcher is the rule's test dispatcher, so the fakes' delays are driven by `mainClock`.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class NutritionCatalogueDeadlineTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    private var ownedVault: OfflineVault? = null
    private val ownedModels = androidx.lifecycle.ViewModelStore()
    private var modelNumber = 0
    private fun own(model: MainViewModel) = model.also { ownedModels.put("model-${modelNumber++}", it) }
    private fun retireFixture() {
        ownedModels.clear()
        // Repository-owned senders intentionally outlive the screen. End this temporary
        // fixture's ownership before the next fixture resets the process-wide offline flag.
        ownedVault?.wipeAll()
    }
    private val base = "families/$FAMILY_ID"
    private val session = testSession(onboarding = mapOf("welcome" to "done", "nutrition" to "done"))
    private val members = """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]"""
    private val savedRow =
        """{"id":"f9","member_id":"mem-1","logged_on":"2026-08-30","meal":"breakfast","name":"Toast and jam","quantity":1,"serving_unit":"serving","source":"manual","nutrients":{"calories":320}}"""
    private val createFoodCalls = AtomicInteger()
    private val logFoodCalls = AtomicInteger()

    /** What remains of the form deadline once the quick-log has had its attempt and its capture. */
    private val catalogueBound = OfflinePolicy.FORM_WRITE_DEADLINE_MS - 2 * OfflinePolicy.WRITE_DEADLINE_MS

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
        api.on("$base/food-catalog", "[]")
        api.onMethod("$base/food-entries", "POST", savedRow)
    }

    @After fun cleanup() {
        compose.mainClock.autoAdvance = true
        retireFixture()
        OfflineState.markOnline()
        api.stop()
        ActivePerson.memberId = null
    }

    /** [repo]'s client, with the catalogue row answering after [createFoodAfterMs] and the food's
     *  own POST either delegated or, with [logFoodStalls], never answering. */
    private fun rebind(
        repo: DossierMDRepository,
        createFoodAfterMs: Long,
        logFoodStalls: Boolean,
        createFoodFails: Throwable? = null,
    ) {
        val delegate = repo.rawApi
        repo.rebindApi(
            object : ApiService by delegate {
                override suspend fun createFood(familyId: String, body: FoodCatalogCreate, idempotencyKey: String?): FoodCatalogItemOut {
                    createFoodCalls.incrementAndGet()
                    delay(createFoodAfterMs)
                    if (createFoodFails != null) throw createFoodFails
                    return FoodCatalogItemOut(id = "mine-1", name = body.name, is_custom = true)
                }

                override suspend fun logFood(familyId: String, idempotencyKey: String?, body: okhttp3.RequestBody): com.dossiermd.data.CreateReceipt {
                    logFoodCalls.incrementAndGet()
                    if (logFoodStalls) awaitCancellation()
                    return delegate.logFood(familyId, idempotencyKey, body)
                }
            },
        )
    }

    private fun open(repo: DossierMDRepository, viewModel: MainViewModel) {
        compose.renderScreen { NutritionScreen(viewModel, session, currentDay = "2026-08-30") }
        compose.waitUntil(20_000) {
            compose.onAllNodesWithContentDescription("Add to Breakfast").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithContentDescription("Add to Breakfast").performScrollTo().performClick()
        compose.awaitText("Log food")
        inEditor("Custom").performClick()
        // The Custom form composes after the tap: typing straight away found no "Food name" field on a
        // slow runner (CI, 2026-11-05). Wait for it, pumping the looper like awaitText does.
        compose.waitUntilShowing(20_000) {
            compose.onAllNodes(hasText("Food name", substring = false) and hasSetTextAction() and hasAnyAncestor(isDialog()))
                .fetchSemanticsNodes().isNotEmpty()
        }
        field("Food name").performTextInput("Toast and jam")
        field("Calories (kcal)").performTextInput("320")
        // Below a 412×900 window's fold — scroll it into the viewport before tapping it.
        compose.onNode(isToggleable() and hasAnyAncestor(isDialog())).performScrollTo().performClick()
    }

    private fun inEditor(label: String) = compose.onNode(
        hasText(label, substring = false) and hasClickAction() and hasAnyAncestor(isDialog()),
    )

    private fun field(label: String) = compose.onNode(
        hasText(label, substring = false) and hasSetTextAction() and hasAnyAncestor(isDialog()),
    )

    /** Tap Add with the clock held, then run it forward by [ms] of virtual time. */
    private fun addAndAdvance(ms: Long) {
        compose.mainClock.autoAdvance = false
        inEditor("Add to Breakfast").performClick()
        compose.mainClock.advanceTimeByFrame()
        compose.mainClock.advanceTimeBy(ms, ignoreFrameDuration = true)
    }

    @Test fun `a catalogue row slower than its bound keeps the draft and logs nothing`() {
        val repo = api.repository()
        rebind(repo, createFoodAfterMs = catalogueBound + 1_000, logFoodStalls = false)
        open(repo, own(testViewModel(repo)))

        // Past the bound AND past the moment the catalogue row would have answered.
        addAndAdvance(catalogueBound + 2_000)
        Assert.assertEquals(
            "a catalogue row that outran its bound must not be followed by the food's quick-log",
            0,
            logFoodCalls.get(),
        )
        compose.mainClock.autoAdvance = true
        compose.waitForIdle()

        // The row may have been written server-side after we stopped waiting (POST /food-catalog
        // is keyed, so a Retry replays it), so the page must not claim a definite "needs a
        // connection" failure: the outcome is unknown, the form is locked, and Retry is offered.
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("that needs a connection", substring = true).assertDoesNotExist()
        compose.onNodeWithText(OFFLINE_WRITE_MESSAGE).assertDoesNotExist()
        compose.onNodeWithText("Retry", substring = false).assertIsEnabled()
        compose.onNodeWithText("Log food", substring = false).assertExists()
        // The draft is kept, frozen: a locked field drops its SetText action, so match by text.
        compose.onNode(hasText("Toast and jam", substring = false) and hasAnyAncestor(isDialog())).assertIsNotEnabled()
        Assert.assertEquals(1, createFoodCalls.get())
        Assert.assertTrue(api.requestBodies.none { it.first == "POST" && it.second == "$base/food-entries" })
    }

    @Test fun `a catalogue row inside its bound leaves the quick-log its whole attempt and capture`() {
        val vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }.also { ownedVault = it }
        val repo = api.repository(vault)
        val vm = own(compose.loggedInTestViewModel(repo, session))
        vault.setActiveScope(session.me.id, FAMILY_ID)
        vault.write(session.me.id, FAMILY_ID, VaultDatasets.MEMBERS, members)
        // The latest a catalogue row may answer; the food's POST then never answers at all.
        rebind(repo, createFoodAfterMs = catalogueBound - 1_000, logFoodStalls = true)
        open(repo, vm)

        // The catalogue step still has its own bound. The subsequent local receipt must not
        // wait for the stalled quick-log sender or consume its network deadline.
        addAndAdvance(catalogueBound - 1_000 + 100)
        compose.waitUntil(10_000) { logFoodCalls.get() == 1 }
        Assert.assertEquals(1, logFoodCalls.get())
        compose.waitUntil(10_000) { runBlocking { vault.queue(session.me.id).snapshot() }.isNotEmpty() }
        compose.mainClock.autoAdvance = true

        compose.awaitText(CAPTURE_RECEIPT)
        compose.waitUntil(10_000) {
            compose.onAllNodesWithText("Log food", substring = false).fetchSemanticsNodes().isEmpty()
        }
        compose.onNodeWithText(UNCONFIRMED_WRITE_MESSAGE).assertDoesNotExist()
        compose.onNodeWithText(OFFLINE_WRITE_MESSAGE).assertDoesNotExist()
        val entry = runBlocking { vault.queue(session.me.id).snapshot() }.single()
        Assert.assertEquals("food_entry", entry.kind)
        Assert.assertEquals("Toast and jam", JsonParser.parseString(entry.bodyJson).asJsonObject["name"].asString)
        Assert.assertEquals(1, createFoodCalls.get())
    }

    @Test fun `a catalogue row a proxy answered 503 leaves the save unknown and retryable`() {
        val repo = api.repository()
        val portal = retrofit2.HttpException(
            retrofit2.Response.error<Any>(
                503,
                "<html><body>503 Service Unavailable</body></html>".toResponseBody("text/html".toMediaType()),
            ),
        )
        rebind(repo, createFoodAfterMs = 0, logFoodStalls = false, createFoodFails = portal)
        open(repo, own(testViewModel(repo)))

        inEditor("Add to Breakfast").performClick()
        // A portal's 503 says nothing about the write (the catalogue row is keyed and may have landed):
        // the attempt is frozen and unknown, with Retry, not an offer to untick "Save to my foods".
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        Assert.assertEquals("a failed catalogue row must not be followed by the quick-log", 0, logFoodCalls.get())
        compose.onNodeWithText("Retry", substring = false).assertIsEnabled()
        compose.onNodeWithText("Log food", substring = false).assertExists()
        compose.onNode(hasText("Toast and jam", substring = false) and hasAnyAncestor(isDialog())).assertIsNotEnabled()
        Assert.assertEquals(1, createFoodCalls.get())
    }

    @Test fun `a barcode lookup that never answers gives up at the read deadline`() = kotlinx.coroutines.test.runTest {
        val repo = api.repository()
        val delegate = repo.rawApi
        repo.rebindApi(
            object : ApiService by delegate {
                override suspend fun foodBarcode(familyId: String, code: String): FoodCatalogItemOut =
                    awaitCancellation()
            },
        )
        val lookup = async { lookUpBarcode(repo, FAMILY_ID, "5000112637922") }
        advanceTimeBy(OfflinePolicy.READ_DEADLINE_MS + 1)
        Assert.assertTrue("the lookup must have given up by the read deadline", lookup.isCompleted)
        val error = lookup.await().exceptionOrNull()
        Assert.assertTrue("expected InterruptedIOException, got $error", error is java.io.InterruptedIOException)
        Assert.assertTrue(OfflinePolicy.isTransportFailure(error))
    }
    @Test fun aClosedFixtureCannotMarkTheNextTestOfflineWhenItsOldSenderFails() {
        val vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }.also { ownedVault = it }
        vault.setActiveScope(session.me.id, FAMILY_ID)
        // signedInRepository runs its own runSessionIo, which pumps Main and so must be called from Main:
        // nested inside another runSessionIo it ran on the IO thread and Robolectric refused to idle there.
        val repo = api.signedInRepository(vault)
        runSessionIo { oldSenderFailsAfterTheFixtureClosed(vault, repo) }
    }

    private suspend fun oldSenderFailsAfterTheFixtureClosed(vault: OfflineVault, repo: DossierMDRepository) {
        val started = kotlinx.coroutines.CompletableDeferred<Unit>()
        val finish = kotlinx.coroutines.CompletableDeferred<Unit>()
        repo.rebindApi(object : ApiService by repo.rawApi {
            override suspend fun logFood(familyId: String, idempotencyKey: String?, body: okhttp3.RequestBody): com.dossiermd.data.CreateReceipt {
                started.complete(Unit)
                finish.await()
                throw java.net.SocketException("old fixture lost its connection")
            }
        })
        val body = com.google.gson.Gson().fromJson(savedRow, FoodEntryCreate::class.java)
        Assert.assertEquals(com.dossiermd.data.QuickLogOutcome.CAPTURED, repo.logFood(FAMILY_ID, body))
        kotlinx.coroutines.withTimeout(5_000) { started.await() }
        val queue = repo.offlineQueue()!!
        Assert.assertEquals(1, queue.snapshot().size)
        retireFixture()
        OfflineState.markOnline() // The next fixture's setup.
        finish.complete(Unit)
        // The sender holds this mutex until its catch has completed: this is a deterministic
        // completion barrier, not an increased wait for the saved-meal assertion.
        kotlinx.coroutines.withTimeout(5_000) { queue.sendMutex.lock() }
        queue.sendMutex.unlock()
        Assert.assertFalse("the previous fixture's sender changed this fixture's offline state", OfflineState.offline)
    }

}
