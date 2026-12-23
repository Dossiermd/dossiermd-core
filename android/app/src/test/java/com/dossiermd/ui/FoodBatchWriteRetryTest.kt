package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.google.gson.JsonParser
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.SocketPolicy
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.atomic.AtomicBoolean

/**
 * The food-estimate confirmation is ONE keyed batch
 * create (`POST food-entries/batch`). When its answer is lost after the server committed, the
 * proposal stays on screen with its edits locked and Retry offered; the live day and meal may move
 * on before Retry, yet Retry resends the SAME key and bytes — one batch, both rows, the one photo
 * association, the captured Oct 16 breakfast — and the server's marker (not the submitted rows) is
 * what acknowledges it. TWIN: iOS DossierMDTests/FoodBatchWriteRetryTests.swift.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class FoodBatchWriteRetryTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val estimate = """{"items":[
        {"name":"Fictional porridge","serving_unit":"g","quantity":1,"nutrients":{"calories":320},"source":"text_estimate","confidence":0.8},
        {"name":"Fictional berries","serving_unit":"g","quantity":1,"nutrients":{"calories":60},"source":"text_estimate","confidence":0.7}
        ],"ai_disclosure":"Check these fictional estimates."}"""

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi()
        api.onMethod("$base/food-estimate", "POST", estimate)
    }
    @After fun cleanup() { api.stop(); OfflineState.markOnline() }

    private data class Sent(val key: String, val body: String)

    /** The retained attempt's sender runs on viewModelScope (CreateFormMemory), which resumes on
     *  Robolectric's paused main looper; compose's waitUntil does not run it, so polls pump it. */
    private fun pumpMainLooper() = org.robolectric.Shadows.shadowOf(android.os.Looper.getMainLooper()).idle()

    @Test fun aLostBatchAnswerKeepsTheProposalAndRetryResendsTheSameBatch() {
        val sent = CopyOnWriteArrayList<Sent>()
        val committed = mutableSetOf<String>()
        val lose = AtomicBoolean(true)
        api.onMethodResponse("$base/food-entries/batch", "POST") { request ->
            val wire = Sent(request.getHeader("Idempotency-Key").orEmpty(), request.body.readUtf8())
            sent.add(wire)
            synchronized(committed) { committed.add(wire.key) }
            if (lose.getAndSet(false)) MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
            // The server's batch acknowledgement is a marker, never the submitted rows.
            else MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json")
                .setBody("""{"id":"mem-1","idempotent_replay":true}""")
        }
        val repo = api.repository(client = okhttp3.OkHttpClient.Builder().retryOnConnectionFailure(false).build())
        val day = mutableStateOf("2026-10-16")
        val meal = mutableStateOf("breakfast")
        var saved = 0
        compose.renderScreen(heightDp = 1200) {
            EstimateTab(repo, FAMILY_ID, "mem-1", day.value, meal.value, null, false, "photo-1", {}, {}, { saved++ })
        }
        compose.onNode(hasText("Describe your meal", substring = false) and hasSetTextAction()).performTextReplacement("Fictional porridge and berries")
        compose.onNodeWithText("Estimate", substring = false).performClick()
        compose.awaitText("Save 2 item(s)")
        compose.onNodeWithText("Save 2 item(s)").performClick()
        compose.waitUntil(20_000) { sent.size == 1 }
        compose.awaitText(KEYED_WRITE_UNKNOWN)

        // The proposal is kept and locked: nothing can be edited, started over or re-saved.
        compose.onNodeWithText("Fictional porridge", substring = true).assertExists()
        compose.onNodeWithText("Fictional berries", substring = true).assertExists()
        compose.onNodeWithText("Start over").assertIsNotEnabled()
        compose.onNodeWithText("Save 2 item(s)").assertIsNotEnabled()
        Assert.assertEquals(0, saved)

        // The live defaults move on before Retry.
        compose.runOnIdle { day.value = "2026-10-17"; meal.value = "dinner" }
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.waitUntil(20_000) { pumpMainLooper(); sent.size == 2 }
        compose.waitUntil(20_000) { pumpMainLooper(); saved == 1 }
        compose.onAllNodesWithText(KEYED_WRITE_UNKNOWN, substring = true).assertCountEquals(0)

        Assert.assertEquals("Retry is the same key and bytes", sent[0], sent[1])
        Assert.assertTrue(Regex("^[A-Za-z0-9_-]{8,64}$").matches(sent[0].key))
        Assert.assertEquals("one batch on the server", 1, committed.size)
        val body = JsonParser.parseString(sent[1].body).asJsonObject
        Assert.assertEquals("2026-10-16", body["logged_on"].asString)
        Assert.assertEquals("breakfast", body["meal"].asString)
        Assert.assertEquals("photo-1", body["meal_photo_id"].asString)
        Assert.assertEquals("mem-1", body["member_id"].asString)
        Assert.assertEquals(listOf("Fictional porridge", "Fictional berries"),
            body["entries"].asJsonArray.map { it.asJsonObject["name"].asString })
    }

    /** A definite refusal is not an unknown outcome: the proposal stays editable and nothing was filed twice. */
    @Test fun aRefusedBatchStaysCorrectableWithTheSameKey() {
        val sent = CopyOnWriteArrayList<Sent>()
        val refuse = AtomicBoolean(true)
        api.onMethodResponse("$base/food-entries/batch", "POST") { request ->
            sent.add(Sent(request.getHeader("Idempotency-Key").orEmpty(), request.body.readUtf8()))
            if (refuse.getAndSet(false)) MockResponse().setResponseCode(422).setHeader("Content-Type", "application/json")
                .setBody("""{"detail":"Check the fictional rows"}""")
            else MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json")
                .setBody("""{"id":"mem-1","idempotent_replay":true}""")
        }
        val repo = api.repository()
        var saved = 0
        compose.renderScreen(heightDp = 1200) {
            EstimateTab(repo, FAMILY_ID, "mem-1", "2026-10-16", "breakfast", null, false, null, {}, {}, { saved++ })
        }
        compose.onNode(hasText("Describe your meal", substring = false) and hasSetTextAction()).performTextReplacement("Fictional porridge and berries")
        compose.onNodeWithText("Estimate", substring = false).performClick()
        compose.awaitText("Save 2 item(s)")
        compose.onNodeWithText("Save 2 item(s)").performClick()
        compose.waitUntil(20_000) { sent.size == 1 }
        compose.waitUntil(20_000) { compose.onAllNodes(hasText("Save 2 item(s)") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(KEYED_WRITE_UNKNOWN, substring = true).assertDoesNotExist()
        compose.onNodeWithText("Save 2 item(s)").performClick()
        compose.waitUntil(20_000) { pumpMainLooper(); saved == 1 }
        Assert.assertEquals(2, sent.size)
        Assert.assertEquals("a correction after a refusal keeps the attempt's key", sent[0].key, sent[1].key)
    }
}
