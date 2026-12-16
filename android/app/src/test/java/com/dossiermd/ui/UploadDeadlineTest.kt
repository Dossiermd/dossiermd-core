package com.dossiermd.ui

import android.net.Uri
import com.dossiermd.data.ApiService
import com.dossiermd.data.CollectionDetailOut
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.offline.OfflinePolicy
import java.io.File
import java.util.concurrent.atomic.AtomicInteger
import kotlin.time.Duration.Companion.seconds
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withTimeout
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.RequestBody
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * Document uploads on a network that never finishes answering.
 *
 * OkHttp's write timeout is a per-write INACTIVITY timer, so a slow-but-progressing upload never
 * trips it, and DNS is not covered at all: an upload used to hold the sheet — and the one upload
 * claim the whole app shares — for as long as the link stayed up. It is bounded now at
 * [OfflinePolicy.LONG_REQUEST_DEADLINE_MS], and every way out of an upload releases that claim, or
 * every later upload is refused with "An upload is already in progress." for the rest of the
 * process.
 */
@OptIn(ExperimentalCoroutinesApi::class)
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class UploadDeadlineTest {
    private lateinit var api: FakeApi
    private lateinit var vm: MainViewModel
    private lateinit var file: File
    private val session = testSession()
    /** How many upload calls, from the first, never answer. */
    private val stalls = AtomicInteger(0)
    private val stalled = CompletableDeferred<Unit>()
    /** The server's answer to the next upload, when set. */
    private var refusal: retrofit2.HttpException? = null

    private fun answer(status: Int, body: String, type: String = "application/json") =
        retrofit2.HttpException(retrofit2.Response.error<Unit>(status, body.toResponseBody(type.toMediaType())))

    @Before fun setup() {
        api = FakeApi()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun uploadDocument(
                familyId: String,
                memberId: RequestBody,
                documentType: RequestBody,
                documentDate: RequestBody?,
                password: RequestBody?,
                file: MultipartBody.Part,
                idempotencyKey: String?,
                displayName: RequestBody?,
            ): List<DocumentOut> {
                stallIfArmed()
                refusal?.let { throw it }
                return listOf(DocumentOut("doc-1", "mem-1", filename = "letter.pdf", content_type = "application/pdf", document_type = "letter"))
            }

            override suspend fun uploadCollection(
                familyId: String,
                memberId: RequestBody,
                name: RequestBody,
                documentType: RequestBody,
                collectionDate: RequestBody?,
                files: List<MultipartBody.Part>,
                idempotencyKey: String?,
            ): CollectionDetailOut {
                stallIfArmed()
                refusal?.let { throw it }
                return CollectionDetailOut("col-1", "mem-1", "Brain MRI", "imaging", document_count = 1)
            }
        })
        vm = testViewModel(repo)
        file = File.createTempFile("upload-deadline", ".pdf", RuntimeEnvironment.getApplication().cacheDir)
            .apply { writeText("fixture bytes") }
    }

    @After fun teardown() {
        file.delete()
        api.stop()
    }

    /** A request that is sent and never answered — cancellable, as a Retrofit call is. */
    private suspend fun stallIfArmed() {
        if (stalls.getAndDecrement() > 0) {
            stalled.complete(Unit)
            awaitCancellation()
        }
    }

    private suspend fun uploadDocument() =
        vm.uploadDocumentUri(session, "mem-1", "letter", "", Uri.fromFile(file))

    private suspend fun uploadCollection() =
        vm.uploadCollectionUri(session, "mem-1", "Brain MRI", "imaging", Uri.fromFile(file))

    @Test fun aStalledDocumentUploadGivesUpAtTheLongRequestDeadline() = runTest(timeout = 10.seconds) {
        stalls.set(1)

        val outcome = uploadDocument()

        // Not the "you're offline" line: the client gave up, the server may still have stored the
        // file, and an upload carries no Idempotency-Key — so a blind retry could store it twice.
        assertEquals(UploadOutcome.Failed(UNCONFIRMED_WRITE_MESSAGE), outcome)
        assertEquals("gave up before the deadline", OfflinePolicy.LONG_REQUEST_DEADLINE_MS, testScheduler.currentTime)
        assertFalse("the timed-out upload kept the upload claim", vm.uploading)
        assertEquals(UNCONFIRMED_WRITE_MESSAGE, vm.uploadMessage)
        assertEquals(UploadOutcome.Success(1), uploadDocument())
    }

    /** (TWIN: iOS UploadClaimTests / web UploadDialogs.test): a wrong
     *  ZIP password (400 `zip_password_invalid`) re-prompts like a wrong file password, and a
     *  definite refusal that stored nothing reaches the sheet as a correctable LocalWriteRefusal. */
    @Test fun aWrongZipPasswordRepromptsAndADefiniteRefusalIsCorrectable() = runTest(timeout = 10.seconds) {
        refusal = answer(400, """{"detail":{"code":"zip_password_invalid","message":"Wrong ZIP password"}}""")
        assertEquals(UploadOutcome.PasswordIncorrect, uploadDocument())

        for (status in listOf(400, 413, 415)) {
            refusal = answer(status, """{"detail":{"code":"unreadable","message":"Fictional refusal"}}""")
            val document = uploadDocument() as UploadOutcome.Failed
            assertTrue("$status: ${document.cause}", document.cause is LocalWriteRefusal)
            val study = uploadCollection() as UploadOutcome.Failed
            assertTrue("$status: ${study.cause}", study.cause is LocalWriteRefusal)
        }
        // A gateway's page proves nothing about the write: its cause stays the HTTP failure.
        refusal = answer(400, "<html>Gateway</html>", "text/html")
        val gateway = uploadDocument() as UploadOutcome.Failed
        assertTrue("${gateway.cause}", gateway.cause is retrofit2.HttpException)
        assertFalse(vm.uploading)
    }

    @Test fun aStalledStudyUploadGivesUpAtTheLongRequestDeadline() = runTest(timeout = 10.seconds) {
        stalls.set(1)

        val outcome = uploadCollection()

        assertEquals(UploadOutcome.Failed(UNCONFIRMED_WRITE_MESSAGE), outcome)
        assertEquals("gave up before the deadline", OfflinePolicy.LONG_REQUEST_DEADLINE_MS, testScheduler.currentTime)
        assertFalse("the timed-out upload kept the upload claim", vm.uploading)
        assertEquals(UploadOutcome.Success(1), uploadCollection())
    }

    /**
     * The upload sheet's Cancel (and closing the sheet at all) cancels the upload's coroutine.
     *
     * Once the request has been sent, a cancel cannot say the file was not stored: the server may
     * be committing it as the client gives up, and an upload carries no Idempotency-Key. It used to
     * publish nothing, which also meant the Documents list (re-read when this message changes) never
     * looked again — so a study that did land stayed invisible and was uploaded twice.
     */
    @Test fun aCancelledUploadReleasesTheUploadClaim() = runBlocking {
        withTimeout(10_000) {
            stalls.set(1)
            val upload = launch { uploadDocument() }
            stalled.await()
            assertTrue(vm.uploading)

            upload.cancelAndJoin()

            assertFalse("a cancelled upload kept the upload claim", vm.uploading)
            assertTrue(
                "a cancel after the request was sent must say it may still have gone through: ${vm.uploadMessage}",
                vm.uploadMessage.orEmpty().contains("may still have gone through"),
            )
            assertEquals(UploadOutcome.Success(1), uploadDocument())
        }
    }
}
