package com.dossiermd.ui

import android.content.ContentProvider
import android.content.ContentValues
import android.content.Context
import android.content.res.AssetFileDescriptor
import android.database.Cursor
import android.net.Uri
import android.os.Bundle
import android.os.CancellationSignal
import android.os.ParcelFileDescriptor
import androidx.activity.compose.LocalActivityResultRegistryOwner
import androidx.activity.result.ActivityResultRegistry
import androidx.activity.result.ActivityResultRegistryOwner
import androidx.activity.result.contract.ActivityResultContract
import androidx.compose.foundation.layout.Column
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.core.app.ActivityOptionsCompat
import com.dossiermd.data.MemberDto
import java.io.File
import java.io.FileInputStream
import java.io.IOException
import java.io.RandomAccessFile
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.SocketPolicy
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** A cloud provider's file that never arrives: `open/…` blocks the open, `read/…` the read. */
class StalledFileProvider : ContentProvider() {
    val opening = CountDownLatch(1)
    val signalled = CountDownLatch(1)
    val closed = CountDownLatch(1)
    private val gaveUp = CountDownLatch(1)

    /** A pipe that holds its first bytes and then nothing more, however long the reader waits. */
    @Volatile private var pipe: RandomAccessFile? = null

    /** The reader took the first bytes, so it is now blocked waiting for the rest. */
    fun reading() = pipe?.let { FileInputStream(it.fd).available() == 0 } ?: false

    /** Lets every blocked thread go, as a provider that finally gives up would. */
    fun release() {
        gaveUp.countDown()
        pipe?.use { it.write(1) }
    }

    // The overload a DocumentsProvider answers: the one that is handed the signal.
    override fun openTypedAssetFile(uri: Uri, mimeTypeFilter: String, opts: Bundle?, signal: CancellationSignal?): AssetFileDescriptor {
        signal?.setOnCancelListener { signalled.countDown() }
        opening.countDown()
        // Blocks through a cancel, as a provider that ignores the signal does.
        if (uri.pathSegments.first() == "open") {
            gaveUp.await()
            throw IOException("Fictional provider gave up")
        }
        val fifo = File(requireNotNull(context).cacheDir, "stalled-${System.nanoTime()}")
        check(ProcessBuilder("mkfifo", fifo.path).start().waitFor() == 0)
        val writer = RandomAccessFile(fifo, "rw").apply { write("%PDF".toByteArray()) }
        // Read-write only so that opening the pipe does not itself wait for a writer.
        val descriptor = object : ParcelFileDescriptor(open(fifo, MODE_READ_WRITE)) {
            override fun close() {
                closed.countDown()
                super.close()
            }
        }
        pipe = writer
        return AssetFileDescriptor(descriptor, 0, AssetFileDescriptor.UNKNOWN_LENGTH)
    }

    override fun onCreate() = true
    override fun getType(uri: Uri) = "application/pdf"
    override fun query(uri: Uri, projection: Array<String>?, selection: String?, args: Array<String>?, sort: String?): Cursor? = null
    override fun insert(uri: Uri, values: ContentValues?): Uri? = null
    override fun delete(uri: Uri, selection: String?, args: Array<String>?) = 0
    override fun update(uri: Uri, values: ContentValues?, selection: String?, args: Array<String>?) = 0
}

/** An upload can be stopped while its file is still being read, not only once it is being sent. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class UploadReadCancelTest {
    @get:Rule(order = 0) val cleanup = SessionHarnessCleanupRule()
    @get:Rule(order = 1) val compose = createComposeRule()

    private val context: Context get() = RuntimeEnvironment.getApplication()
    private val members = listOf(MemberDto("mem-1", "Robert Ellison"))
    private lateinit var provider: StalledFileProvider
    private var api: FakeApi? = null

    @Before fun setUp() {
        OfflineState.markOnline()
        provider = Robolectric.buildContentProvider(StalledFileProvider::class.java).create(AUTHORITY).get()
    }

    @After fun tearDown() {
        provider.release()
        api?.stop()
    }

    private fun stalled(where: String) = Uri.parse("content://$AUTHORITY/$where/letter.pdf")

    private fun CountDownLatch.reached() = count == 0L

    @Composable
    private fun Picking(uri: Uri, content: @Composable () -> Unit) {
        val owner = object : ActivityResultRegistryOwner {
            override val activityResultRegistry = object : ActivityResultRegistry() {
                override fun <I, O> onLaunch(requestCode: Int, contract: ActivityResultContract<I, O>, input: I, options: ActivityOptionsCompat?) {
                    dispatchResult(requestCode, uri)
                }
            }
        }
        CompositionLocalProvider(LocalActivityResultRegistryOwner provides owner, content = content)
    }

    private fun stopsPromptly(where: String, blocked: () -> Boolean) = runBlocking {
        val read = async(Dispatchers.Default) { readUploadPart(context, stalled(where), "file") }
        withTimeout(5_000) { while (!blocked()) delay(10) }
        // The provider's call is still blocked: only the tearDown releases it.
        withTimeout(5_000) { read.cancelAndJoin() }
    }

    @Test fun cancellingWhileTheProviderOpensTheFileStopsTheReadAndTellsTheProvider() {
        stopsPromptly("open") { provider.opening.reached() }
        assertTrue(provider.signalled.await(5, TimeUnit.SECONDS))
    }

    @Test fun cancellingWhileTheBytesArriveStopsTheReadAndClosesTheStream() {
        stopsPromptly("read") { provider.reading() }
        assertTrue(provider.closed.await(5, TimeUnit.SECONDS))
    }

    @Test fun aReadThatNeverEndsFailsAtTheDeadline() = runBlocking {
        val failure = withTimeout(5_000) {
            runCatching { readUploadPart(context, stalled("read"), "file", deadlineMs = 200) }.exceptionOrNull()
        }
        // An ordinary failed read, not a cancellation: every form turns it into "We couldn't read that file".
        assertTrue("$failure", failure is IOException)
        assertTrue(provider.closed.await(5, TimeUnit.SECONDS))
    }

    @Test fun theDocumentSheetsCancelStopsAReadInFlight() {
        val sent = AtomicInteger()
        var dismissed = false
        compose.renderScreen {
            Picking(stalled("read")) {
                UploadDocumentDialog(members, "mem-1", initialRoute = DocumentUploadRoute.FILE, onDismiss = { dismissed = true },
                    onUpload = { sent.incrementAndGet(); UploadOutcome.Success(1) })
            }
        }
        compose.onNodeWithText("Choose file").performClick()
        compose.awaitText("Ready to upload: Selected file")
        compose.onNodeWithText("Upload").performClick()
        compose.waitUntil(5_000) { provider.reading() }

        compose.onNodeWithText("Cancel").assertIsEnabled().performClick()

        compose.waitUntil(5_000) { dismissed && provider.closed.reached() }
        // The stopped read left nothing unresolved, so a host that keeps the sheet can upload again.
        compose.awaitText("Upload")
        compose.onNodeWithText("Upload").assertIsEnabled()
        assertEquals(0, sent.get())
    }

    private var saved = false
    private lateinit var vm: MainViewModel

    private fun saveFromOnboarding(fake: FakeApi, uri: Uri) {
        api = fake
        vm = compose.loggedInTestViewModel(fake.repository())
        compose.renderScreen {
            Picking(uri) {
                Column { OnboardDocumentForm(vm, testSession(), "mem-1", OnboardDocumentDraft(), onRecap = {}, onSaved = { saved = true }) }
            }
        }
        compose.onNodeWithText("Cancel").assertDoesNotExist()
        compose.onNodeWithText("Choose a file").performClick()
        compose.awaitText("File selected")
        compose.onNodeWithText("Save").assertIsEnabled().performClick()
    }

    @Test fun theOnboardingUploadCanBeCancelledWhileReading() {
        val fake = FakeApi()
        saveFromOnboarding(fake, stalled("read"))
        compose.waitUntil(5_000) { provider.reading() }
        compose.onNodeWithText("Save").assertIsNotEnabled()

        compose.onNodeWithText("Cancel").assertIsDisplayed().performClick()

        compose.waitUntil(5_000) { provider.closed.reached() }
        compose.onNodeWithText("Cancel").assertDoesNotExist()
        compose.onNodeWithText("File selected").assertIsEnabled()
        compose.onNodeWithText("Save").assertIsEnabled()
        assertFalse(fake.requests.contains("POST $UPLOADS"))
    }

    @Test fun theOnboardingUploadCanBeCancelledWhileUploading() {
        val file = File(context.cacheDir, "letter.pdf").apply { writeText("fictional bytes") }
        val sends = AtomicInteger()
        val fake = FakeApi().onMethodResponse(UPLOADS, "POST") {
            if (sends.incrementAndGet() == 1) MockResponse().setSocketPolicy(SocketPolicy.NO_RESPONSE)
            else MockResponse().setHeader("Content-Type", "application/json").setBody(
                """[{"id":"doc-1","member_id":"mem-1","filename":"letter.pdf","content_type":"application/pdf","document_type":"other","size_bytes":15,"linked_record_ids":[],"tags":[]}]""")
        }
        saveFromOnboarding(fake, Uri.fromFile(file))
        compose.waitUntil(5_000) { sends.get() == 1 && vm.uploading }

        compose.onNodeWithText("Cancel").assertIsDisplayed().performClick()

        // The send itself is stopped (its upload claim is released), not only hidden.
        compose.waitForSessionCondition { !vm.uploading }
        // It may have been stored, so the form offers the same upload again, never a fresh one.
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Cancel").assertDoesNotExist()
        assertFalse(saved)
        compose.onNodeWithText("Retry").assertIsEnabled().performClick()
        compose.waitForSessionCondition { saved }
        val keys = fake.requestIdempotencyKeys.filter { it.first == UPLOADS }.map { it.second }
        assertEquals(2, keys.size)
        assertEquals(keys[0], keys[1])
    }

    private companion object {
        const val AUTHORITY = "com.dossiermd.test.stalled"
        const val UPLOADS = "families/$FAMILY_ID/documents"
    }
}
