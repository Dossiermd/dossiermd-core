package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.dossiermd.data.ApiService
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.DossierMDRepository
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.ResponseBody
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import kotlinx.coroutines.test.runTest
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import retrofit2.HttpException
import retrofit2.Response

/**
 * Only DossierMD ITSELF can hide the library as "access rejected".
 *
 * Hotel, hospital and airport captive portals answer an unauthenticated request with a `403`
 * carrying their own sign-in page — `text/html`, no `detail`. The Documents authorization owner cut
 * on ANY 401/403 (`OfflinePolicy.isSessionRejected`), so behind a portal the whole library went
 * behind "Your library is hidden until access is restored … Access to this library was rejected",
 * about a network the user merely had not signed in to yet. The cut and every display guard beneath
 * it now share `OfflinePolicy.isApiRejection` — the JSON test the session-destroying paths already
 * use — so such a 403 reads as the ordinary could-not-reach error with its Try again. The same
 * predicate on both sides matters: a guard that still treated the HTML 403 as rejected would
 * suppress its error while the owner no longer cut, leaving no error at all.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DocumentsApiRejectionTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().on("$base/members", "[]").on("$base/records", "[]")
            .on("$base/documents/doc-1", DOCUMENT)
    }

    @After fun cleanup() { api.stop(); OfflineState.markOnline() }

    /** A 403 as it reaches Retrofit: the header on the raw response, the type on the body. */
    private fun forbidden(contentType: String, body: String) = HttpException(
        Response.error<Any>(
            body.toResponseBody(contentType.toMediaType()),
            okhttp3.Response.Builder()
                .code(403)
                .message("Forbidden")
                .protocol(Protocol.HTTP_1_1)
                .request(Request.Builder().url("http://localhost/").build())
                .header("Content-Type", contentType)
                .build(),
        ),
    )

    private val portal get() = forbidden("text/html; charset=utf-8", "<html><body>Sign in to Hotel Wi-Fi</body></html>")
    private val dossierMd get() = forbidden("application/json", """{"detail":"Not a member of this family"}""")

    private fun repository(
        metadata: (() -> Nothing)? = null,
        content: (() -> Nothing)? = null,
    ): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun document(familyId: String, documentId: String): DocumentOut =
                metadata?.invoke() ?: raw.document(familyId, documentId)

            override suspend fun documentContent(familyId: String, documentId: String): ResponseBody =
                content?.invoke() ?: raw.documentContent(familyId, documentId)
        })
        return repo
    }

    /** The `document/{id}` route as `AppRoot` mounts it: the detail inside the authorization owner. */
    private fun render(repo: DossierMDRepository) {
        compose.renderScreen {
            DocumentsAuthorizedRoute(repo, testSession(), ownerKey = "document:doc-1", onRetryToLibrary = {}) { onReadFailure ->
                DocumentDetailScreen(repo, testSession(), "doc-1", onBack = null, onReadFailure = onReadFailure)
            }
        }
    }

    private fun present(text: String) = compose.countOf(text) > 0

    @Test fun aPortalsHtml403OnADocumentReadIsAReadErrorNotAHiddenLibrary() {
        render(repository(metadata = { throw portal }))
        compose.waitUntilShowing(10_000) { present("Could not load this document.") || present(HIDDEN) }

        assertFalse("a captive portal is not DossierMD rejecting access", present(HIDDEN))
        compose.onNodeWithText("Could not load this document. Try again.").assertExists()
        compose.onNodeWithText("Try again", substring = false).assertExists()
    }

    /** Pins the other side: DossierMD's own JSON 403 still hides the library. */
    @Test fun dossierMdsJson403OnADocumentReadStillHidesTheLibrary() {
        render(repository(metadata = { throw dossierMd }))
        compose.waitUntilShowing(10_000) { present("Could not load this document.") || present(HIDDEN) }

        compose.onNodeWithText(HIDDEN, substring = true).assertExists()
        assertFalse(present("Could not load this document."))
    }

    @Test fun aPortalsHtml403OnOpenSaysTheOpenFailed() {
        val reads = java.util.concurrent.atomic.AtomicInteger()
        render(repository(content = { reads.incrementAndGet(); throw portal }))
        compose.awaitText("Open")

        compose.onNodeWithText("Open", substring = false).performClick()
        // Open shows the PDF in the in-app preview (external hand-off is an explicit second step). A
        // portal's HTML 403 is unreachable (OfflinePolicy), so the preview is unavailable with a
        // retry - it is never read as DossierMD rejecting access.
        compose.waitUntilShowing(10_000) { present("Preview unavailable") || present(HIDDEN) }

        assertFalse("a captive portal is not DossierMD rejecting access", present(HIDDEN))
        compose.onNodeWithText("Retry preview", substring = false).assertExists()
        compose.onNodeWithText("Save or share original", substring = false).assertExists()
        assertEquals(1, reads.get())
    }

    /** An upload's rejection reaches the sheet as a value, never as an exception (the sheet's
     *  coroutine has no catch). The portal's 403 is no longer a cut, so it must not fall through to
     *  the rethrow that an unexpected failure gets. */
    @Test fun anUploadAnsweredByAPortalsHtml403IsAFailureTheSheetCanShow() = runTest {
        val seen = mutableListOf<Throwable>()
        assertEquals(
            UploadOutcome.Failed(OFFLINE_WRITE_MESSAGE),
            documentsOwnedUpload({ seen += it }) { throw portal },
        )
        assertEquals(
            UploadOutcome.Failed("Upload stopped."),
            documentsOwnedUpload({ seen += it }) { throw dossierMd },
        )
        assertEquals("both still reach the authorization owner, which decides", 2, seen.size)
    }

    private companion object {
        const val HIDDEN = "Your library is hidden"
        const val DOCUMENT =
            """{"id":"doc-1","member_id":"mem-1","filename":"Medical report.pdf","content_type":"application/pdf","scan_status":"clean",""" +
                """"size_bytes":7,"document_type":"report","parse_status":"done","exclude_from_processing":false,""" +
                """"linked_record_ids":[],"extracted_count":0}"""
    }
}
