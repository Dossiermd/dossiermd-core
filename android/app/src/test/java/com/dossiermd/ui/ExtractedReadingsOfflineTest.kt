package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflineVault
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import javax.crypto.spec.SecretKeySpec

/**
 * The reviewed batch from a scanned document is the LAST measurement write that did not go through
 * the offline-capable wrapper: on a dead connection it refused every row instead of capturing them,
 * and `runCatching { … }.isSuccess` threw away the server's reason for a row it really did reject.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ExtractedReadingsOfflineTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val path = "$base/documents/review-fixture"
    // The server always sends scan_status; a missing one reads as unavailable (isFileServable).
    private val document = """{"id":"review-fixture","member_id":"mem-1","filename":"Clinic readings.pdf","content_type":"application/pdf","document_type":"lab","document_date":"2026-09-01","size_bytes":4096,"linked_record_ids":[],"tags":[],"exclude_from_processing":false,"scan_status":"clean"}"""
    private val extraction = """{"member_id":"mem-1","text_preview":"Weight 71 kg.","candidates":[{"metric_type":"weight","value":71,"unit":"kg","label":"Weight","context":"Weight 71 kg","source":"regex","confidence":0.9,"measured_at":"2026-09-01T08:30:00"}]}"""
    private var tokenHolder: DossierMDRepository? = null

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"; PendingNav.route = null; PendingAdd.target = null
        OfflineState.markOnline(); tokenHolder = null
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1"}]""")
            .on("$base/notifications", "[]").on("$base/usage", "{}")
            .on("$base/documents", "[$document]").on(path, document).on("$base/records", "[]")
            .on("$base/lab-catalog", """{"analytes":[],"panels":[]}""")
            .on("$path/extract", extraction)
    }
    @After fun teardown() {
        runBlocking { tokenHolder?.tokens?.clear() }
        api.stop(); ActivePerson.memberId = null; PendingNav.route = null; PendingAdd.target = null
        OfflineState.markOnline()
    }

    private fun render(repo: DossierMDRepository) {
        val vm = testViewModel(repo)
        compose.renderScreen {
            MainShell(vm, AuthState.LoggedIn(testSession()), foregroundServices = false,
                initialDestination = "extract/review-fixture")
        }
        compose.awaitText("Import 1 reading")
    }

    @Test fun aBatchReviewedOnADeadConnectionIsCapturedRatherThanRefused() {
        val vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        val repo = api.repository(vault)
        runBlocking { repo.tokens.save(TokenPair("access", "refresh")) }
        tokenHolder = repo
        val delegate = repo.rawApi
        repo.rebindApi(object : ApiService by delegate {
            override suspend fun createMeasurement(familyId: String, idempotencyKey: String?, body: okhttp3.RequestBody): com.dossiermd.data.MeasurementCreateReceipt =
                throw java.net.SocketException("transport unavailable")
        })
        render(repo)
        compose.onNodeWithText("Import 1 reading").performClick()
        compose.awaitText("saved on this device")
        Assert.assertEquals(
            listOf("measurement"),
            runBlocking { repo.offlineQueue()!!.snapshot().map { it.kind } },
        )
        Assert.assertTrue("a local capture must not mark the document reviewed", api.requests.none {
            it.startsWith("PATCH ") || it.startsWith("PUT ")
        })
        compose.onNodeWithText("Saved 1 reading.", substring = true).assertDoesNotExist()
        // Captured means captured: the row leaves the review list rather than staying selected.
        compose.onNodeWithText("Import 1 reading").assertDoesNotExist()
    }

    @Test fun aRefusalAfterDurableCaptureKeepsTheReadingAvailableForReview() {
        api.onMethod("$base/measurements", "POST", """{"detail":"correct the unit"}""", 422)
        val vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        val repo = api.repository(vault)
        runBlocking { repo.tokens.save(TokenPair("access", "refresh")) }
        tokenHolder = repo
        render(repo)
        compose.onNodeWithText("Import 1 reading").performClick()
        compose.awaitText("correct the unit")
        val refused = runBlocking { repo.offlineQueue()!!.snapshot() }.single()
        Assert.assertEquals(422, refused.failureStatus)
        Assert.assertEquals("review-fixture", refused.sourceDocumentId)
        Assert.assertFalse("local routing metadata leaked into the API body", api.requestBodies.filter { it.first == "POST" }.any { it.third.contains("sourceDocumentId") })
        Assert.assertFalse(refused.willReplay)
        // The shell and document review refer to this same capture, so they share one Retry.
        compose.onAllNodesWithText("Retry sync", substring = false).assertCountEquals(1)
        compose.onNodeWithText("Retry sync", substring = false).assertIsEnabled()
        compose.onNodeWithText("Review reading").performScrollTo().performClick()
        compose.awaitText("Import 1 reading")
        // The review also reads the document's lab results, so the restored row can land a beat
        // after the import button: wait for the value rather than asserting it at once.
        compose.waitUntil(10_000) {
            compose.onAllNodesWithText("71", substring = false).fetchSemanticsNodes().isNotEmpty()
        }
        Assert.assertTrue("a refused capture must not mark the document reviewed", api.requests.none { it.startsWith("PATCH ") || it.startsWith("PUT ") })
    }

    @Test fun aRowTheServerRejectsKeepsItsReasonOnScreen() {
        api.onMethod("$base/measurements", "POST", """{"detail":"nope"}""", 422)
        val repo = api.repository()
        render(repo)
        compose.onNodeWithText("Import 1 reading").performClick()
        // The SERVER's reason, not merely a count — `runCatching { … }.isSuccess` discarded it. The
        // batch is one keyed attempt, so the refusal is the form's error, not a tally.
        compose.awaitText("nope")
        compose.onNodeWithText("Import 1 reading").assertExists()
    }
}
