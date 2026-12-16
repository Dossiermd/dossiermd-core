package com.dossiermd.ui

import android.content.Intent
import android.net.Uri
import androidx.activity.compose.LocalActivityResultRegistryOwner
import androidx.activity.result.ActivityResultRegistry
import androidx.activity.result.ActivityResultRegistryOwner
import androidx.activity.result.contract.ActivityResultContract
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.core.app.ActivityOptionsCompat
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.File

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class DocumentDownloadTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private var launched: Intent? = null
    private var destination: Uri? = null
    private var completePicker = true
    private var pickerRequest = 0
    private val session = mutableStateOf(testSession(role = "viewer"))
    private val rejections = mutableListOf<Throwable>()
    private val picker = object : ActivityResultRegistryOwner {
        override val activityResultRegistry = object : ActivityResultRegistry() {
            override fun <I, O> onLaunch(requestCode: Int, contract: ActivityResultContract<I, O>, input: I, options: ActivityOptionsCompat?) {
                launched = contract.createIntent(RuntimeEnvironment.getApplication(), input)
                pickerRequest = requestCode
                if (completePicker) dispatchResult(requestCode, destination)
            }
        }
    }
    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().on("$base/members", "[]").on("$base/records", "[]")
            .on("$base/documents/00000000-0000-0000-0000-000000000024", """{"id":"00000000-0000-0000-0000-000000000024","member_id":"mem-1","filename":"Medical report.pdf","content_type":"application/pdf","scan_status":"clean","size_bytes":18,"document_type":"report","parse_status":"done","exclude_from_processing":false,"linked_record_ids":[],"extracted_count":0}""")
            .on("$base/documents/00000000-0000-0000-0000-000000000024/content", "%PDF-1.7\nsynthetic")
    }
    @After fun cleanup() { api.stop(); OfflineState.markOnline() }
    private fun render() {
        val repo = api.repository()
        compose.renderScreen {
            CompositionLocalProvider(LocalActivityResultRegistryOwner provides picker) {
                DocumentDetailScreen(repo, session.value, "00000000-0000-0000-0000-000000000024", onBack = null, onReadFailure = { rejections += it })
            }
        }
        compose.awaitText("Open")
    }
    @Test fun readerStagesBeforePickerAndCancellationDoesNotWrite() {
        render()
        compose.onNodeWithText("Download", substring = false).assertIsEnabled().performClick()
        compose.waitUntil(5_000) { launched != null }
        assertEquals(Intent.ACTION_CREATE_DOCUMENT, launched?.action)
        assertEquals("00000000-0000-0000-0000-000000000024.pdf", launched?.getStringExtra(Intent.EXTRA_TITLE))
        assertEquals("application/pdf", launched?.type)
        assertEquals(1, api.requests.count { it.endsWith("/content") })
        compose.onNodeWithText("Open", substring = false).assertIsEnabled()
    }
    @Test fun downloadCopiesOriginalBytesToSelectedFile() {
        val output = File.createTempFile("document-download-", ".pdf")
        try {
            destination = Uri.fromFile(output)
            render()
            compose.onNodeWithText("Download", substring = false).performClick()
            compose.awaitText("Downloaded Medical report.pdf")
            assertEquals("%PDF-1.7\nsynthetic", output.readText())
            assertEquals(1, api.requests.count { it == "GET $base/documents/00000000-0000-0000-0000-000000000024/content" })
        } finally { output.delete() }
    }

    @Test fun customNameAppearsInTheDownloadMessageWhileThePickerUsesOpaqueFilename() {
        api.on("$base/documents/00000000-0000-0000-0000-000000000024", """{"id":"00000000-0000-0000-0000-000000000024","member_id":"mem-1","filename":"Medical report.pdf","display_name":"Sleep test results","content_type":"application/pdf","document_type":"report","scan_status":"clean","size_bytes":18,"parse_status":"skipped","exclude_from_processing":false,"linked_record_ids":[],"tags":[],"extracted_count":0}""")
        val output = File.createTempFile("document-custom-name-", ".pdf")
        try {
            destination = Uri.fromFile(output)
            render()
            compose.onNodeWithText("Download", substring = false).performClick()
            compose.awaitText("Downloaded Sleep test results")
            assertEquals("00000000-0000-0000-0000-000000000024.pdf", launched?.getStringExtra(Intent.EXTRA_TITLE))
            assertEquals("%PDF-1.7\nsynthetic", output.readText())
        } finally { output.delete() }
    }

    @Test fun failedDownloadRetainsRetryAndDoesNotClaimSuccess() {
        api.on("$base/documents/00000000-0000-0000-0000-000000000024/content", "{}", 503)
        val output = File.createTempFile("document-download-failure-", ".pdf")
        try {
            destination = Uri.fromFile(output)
            render()
            compose.onNodeWithText("Download", substring = false).performClick()
            // A 5xx is unreachable (OfflinePolicy), so it reads as the offline sentence.
            compose.awaitText(EXPLANATION_UNREACHABLE)
            compose.onNodeWithText("Download", substring = false).assertIsEnabled()
            assertEquals(0L, output.length())
            compose.onNodeWithText("Downloaded Medical report.pdf").assertDoesNotExist()
        } finally { output.delete() }
    }

    @Test fun unauthorizedDownloadReachesTheDocumentAuthorizationOwner() {
        api.on("$base/documents/00000000-0000-0000-0000-000000000024/content", "{}", 403)
        val output = File.createTempFile("document-download-rejected-", ".pdf")
        try {
            destination = Uri.fromFile(output)
            render()
            compose.onNodeWithText("Download", substring = false).performClick()
            compose.waitUntil(5_000) { rejections.isNotEmpty() }
            assertEquals(403, (rejections.single() as retrofit2.HttpException).code())
            assertEquals(0L, output.length())
        } finally { output.delete() }
    }

    @Test fun oldPickerResultCannotDownloadForTheNewAccount() {
        completePicker = false
        render()
        compose.onNodeWithText("Download", substring = false).performClick()
        compose.waitUntil(5_000) { launched != null }
        val oldRequest = pickerRequest
        compose.runOnIdle { session.value = session.value.copy(me = session.value.me.copy(id = "another-account")) }
        compose.awaitText("Open")
        val output = File.createTempFile("document-download-stale-", ".pdf")
        try {
            compose.runOnIdle { picker.activityResultRegistry.dispatchResult(oldRequest, Uri.fromFile(output)) }
            compose.waitForIdle()
            assertEquals(1, api.requests.count { it.endsWith("/content") })
            assertEquals(0L, output.length())
        } finally { output.delete() }
    }
    @Test fun hostileOriginalSuggestsOpaqueBinAndCopiesSameBytes() {
        val id = "00000000-0000-0000-0000-000000000024"
        val hostile = "<svg onload=\"alert('FS_EXEC')\"></svg>"
        api.on("$base/documents/$id", """{"id":"$id","member_id":"mem-1","filename":"result.svg","content_type":"image/png","scan_status":"clean","size_bytes":42,"document_type":"other","parse_status":"skipped","linked_record_ids":[],"extracted_count":0}""")
        api.on("$base/documents/$id/content", hostile)
        val output = File.createTempFile("safe-save-", ".bin")
        try {
            destination = Uri.fromFile(output)
            render()
            compose.onNodeWithText("Download", substring = false).performClick()
            compose.awaitText("Downloaded result.svg")
            assertEquals(Intent.ACTION_CREATE_DOCUMENT, launched?.action)
            assertEquals("$id.bin", launched?.getStringExtra(Intent.EXTRA_TITLE))
            assertEquals("application/octet-stream", launched?.type)
            assertArrayEquals(hostile.toByteArray(), output.readBytes())
            assertEquals(1, api.requests.count { it == "GET $base/documents/$id/content" })
        } finally { output.delete() }
    }

}
