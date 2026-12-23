package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Seam: the reviewed-readings import runs inside `importWrite.runKeyed`, fenced per row by
 * the document's feature owner. A failed availability check mid-batch used to throw a plain
 * CancellationException there, which FormWriteState rethrows — the attempt stayed SUBMITTING with
 * the rows locked and no Retry. It must end UNKNOWN with Retry, and Retry must skip the row that
 * already landed (TWIN: web ParseDocumentPage preview gate, iOS sendImport admission).
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ParseDocumentImportRetryTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val cleanup = SessionHarnessCleanupRule()
    private val base = "families/$FAMILY_ID"
    private val document = """{"id":"doc-1","member_id":"mem-1","filename":"Synthetic.pdf","content_type":"application/pdf","document_type":"lab","size_bytes":10,"linked_record_ids":[],"tags":[],"exclude_from_processing":false,"scan_status":"clean"}"""
    private val extraction = """{"member_id":"mem-1","text_preview":"","candidates":[
        {"metric_type":"weight","value":71,"unit":"kg","label":"Synthetic weight","context":"","measured_at":"2026-09-01T08:30:00","source":"regex","confidence":1},
        {"metric_type":"heart_rate","value":64,"unit":"bpm","label":"Synthetic pulse","context":"","measured_at":"2026-09-01T08:31:00","source":"regex","confidence":1}]}"""
    private val reading = """{"id":"reading","member_id":"mem-1","metric_type":"weight","value":71,"unit":"kg","measured_at":"2026-09-01T08:30:00"}"""
    private lateinit var api: FakeApi

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"; PendingNav.route = null; OfflineState.markOnline()
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Synthetic patient","is_self":true}]""")
            .on("$base/records", "[]").on("$base/notifications", "[]").on("$base/usage", "{}")
            .on("$base/documents", "[$document]").on("$base/documents/doc-1", document)
            .on("$base/lab-panels", "[]").on("$base/lab-catalog", """{"analytes":[],"panels":[]}""")
            .on("$base/documents/doc-1/extract", extraction)
            .on("$base/documents/doc-1/lab-extract", """{"member_id":"mem-1","candidates":[]}""")
            .onMethod("$base/measurements", "POST", reading, 200)
    }
    @After fun teardown() { api.stop(); ActivePerson.memberId = null; PendingNav.route = null; OfflineState.markOnline() }

    @Test fun anAvailabilityFailureMidImportEndsUnknownWithRetryThatSkipsTheLandedRow() {
        val session = mutableStateOf(testSession())
        val repo = api.repository()
        val firstStarted = kotlinx.coroutines.CompletableDeferred<Unit>()
        val releaseFirst = kotlinx.coroutines.CompletableDeferred<Unit>()
        var sends = 0
        val delegate = repo.rawApi
        repo.rebindApi(object : ApiService by delegate {
            override suspend fun createMeasurement(familyId: String, idempotencyKey: String?, body: okhttp3.RequestBody): com.dossiermd.data.MeasurementCreateReceipt {
                if (++sends == 1) { firstStarted.complete(Unit); releaseFirst.await() }
                return delegate.createMeasurement(familyId, idempotencyKey, body)
            }
        })
        compose.renderScreen { ParseDocumentScreen(repo, session.value, "doc-1") }
        compose.awaitText("Import 2 readings")
        // The Import action sits in the screen footer, outside the scrolling body.
        compose.onNodeWithText("Import 2 readings").performClick()
        compose.waitUntil(10_000) { firstStarted.isCompleted }
        // The availability check fails while row 1 is on the wire; row 1 still lands.
        compose.runOnIdle { session.value = session.value.copy(featureFlagsError = true) }
        // Recompose with the failure BEFORE row 1 returns; otherwise whether the import loop sees it
        // first depends on how fast the response comes back.
        compose.waitForIdle()
        releaseFirst.complete(Unit)

        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Retry").assertExists()
        Assert.assertEquals("row 2 is never sent once availability fails", 1, sends)
        Assert.assertTrue("no document update during an import", api.requests.none { it.startsWith("PATCH ") })

        compose.runOnIdle { session.value = session.value.copy(featureFlagsError = false) }
        compose.onNodeWithText("Retry").performScrollTo().performClick()
        compose.awaitText("Saved 2 readings.")
        val keys = api.requestIdempotencyKeys.filter { it.first == "$base/measurements" }.map { it.second }
        Assert.assertEquals("Retry skips the landed row and sends only row 2", 2, sends)
        Assert.assertEquals(2, keys.toSet().size)
        // Each saved reading names the document it was read from.
        Assert.assertEquals(listOf("doc-1", "doc-1"), api.requestBodies.filter { it.first == "POST" && it.second == "$base/measurements" }
            .map { com.google.gson.JsonParser.parseString(it.third).asJsonObject["document_id"].asString })
        // A confirmed import never marks the document reviewed either.
        Assert.assertTrue("an import sends no document update", api.requests.none { it.startsWith("PATCH ") })
    }
}
