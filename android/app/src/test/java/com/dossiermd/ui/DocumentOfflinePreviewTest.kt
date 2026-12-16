package com.dossiermd.ui

import androidx.compose.runtime.*
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.TokenStore
import com.dossiermd.data.offline.KnownOfflineApi
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Implements
import org.robolectric.annotation.Implementation
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DocumentOfflinePreviewTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val path = "families/$FAMILY_ID/documents/doc-1/content"
    private val document = DocumentOut("doc-1", "mem-1", filename = "Discharge summary.pdf",
        content_type = "application/pdf", document_type = "discharge_summary", scan_status = "clean")
    @Before fun setup() { api = FakeApi().on(path, "{}", statusCode = 503); OfflineState.markOffline(null) }
    @After fun close() { OfflineState.markOnline(); api.stop() }
    private fun render(mode: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f) {
        val repo = api.repository()
        compose.renderScreen(theme = mode, fontScale = scale) {
            ScreenColumn(document.filename) { DocumentPreview(repo, "account-1", FAMILY_ID, document) }
        }
        compose.onNodeWithText("Preview not available offline").assertExists()
    }
    private fun waitForConnection() {
        compose.onNodeWithText("Load when online").performScrollTo().performClick()
        compose.onNodeWithText("Cancel waiting").performScrollTo().assertIsDisplayed()
    }
    @Test fun offlineStateAndCancelledWaitDoNotFetch() {
        render()
        compose.capture("document-preview-offline")
        waitForConnection()
        Assert.assertTrue(api.requests.isEmpty())
        compose.onNodeWithText("Cancel waiting").performClick()
        compose.runOnIdle { OfflineState.markOnline() }
        compose.onNodeWithText("Load PDF preview").assertExists()
        Assert.assertTrue(api.requests.isEmpty())
    }
    @Test fun queuedForegroundReadRunsOnceWhenOnline() {
        render(); waitForConnection()
        compose.runOnIdle { OfflineState.markOnline() }
        compose.awaitText("Preview unavailable")
        Assert.assertEquals(1, api.requests.count { it == "GET $path" })
        compose.onNodeWithText("Retry preview").assertIsEnabled()
    }
    @Test fun manualRetryCanRecoverFromAnOutdatedOfflineFlag() {
        render(ThemeMode.DARK, 2f); waitForConnection()
        compose.onNodeWithText("Try now").performScrollTo().performClick()
        compose.awaitText("Couldn't load the preview yet.")
        compose.onNodeWithText("Try now").assertIsEnabled()
        compose.onNodeWithText("Cancel waiting").performScrollTo()
        compose.capture("document-preview-offline-wait-large-dark")
        Assert.assertEquals(1, api.requests.count { it == "GET $path" })
        compose.onNodeWithText("Try now").performScrollTo().performClick()
        compose.waitUntil(5000) { api.requests.count { it == "GET $path" } == 2 }
    }
    /** "Try now" is the one control this state offers while known-offline, and in the app every
     *  call goes through [KnownOfflineApi], which answers "DossierMD is offline" without trying
     *  unless a retry is armed. The FakeApi repository has no such wrapper, so the test above never
     *  saw that; this one builds the client the production way. A fetch the user asked for that
     *  answers also ends the offline episode at once — the preview reports it as
     *  `OfflineState.markReachable`, which a retry the user asked for lets through the dwell. */
    @Test
    @Config(shadows = [UnsupportedPdfRenderer::class])
    fun tryNowReachesTheNetworkPastTheKnownOfflineShortCircuit() {
        api.on(path, "%PDF-1.7\nunsupported PDF bytes")
        val context = RuntimeEnvironment.getApplication()
        val repo = DossierMDRepository(KnownOfflineApi.wrap(api.service()), TokenStore(context), HealthConnectManager(context))
        compose.renderScreen { ScreenColumn(document.filename) { DocumentPreview(repo, "account-1", FAMILY_ID, document) } }
        compose.onNodeWithText("Preview not available offline").assertExists()
        waitForConnection()
        compose.onNodeWithText("Try now").performScrollTo().performClick()
        runCatching { compose.waitUntil(5000) { api.requests.count { it == "GET $path" } == 1 } }
        Assert.assertEquals("the tap must reach the server, not the known-offline short-circuit",
            1, api.requests.count { it == "GET $path" })
        compose.waitUntil(5000) { !OfflineState.offline }
        compose.awaitText("Preview unavailable")
    }
    @Test fun changedIdentityDropsTheOldWaitingRequest() {
        val identity = mutableStateOf("account-1" to FAMILY_ID)
        val repo = api.repository()
        compose.renderScreen {
            ScreenColumn(document.filename) { DocumentPreview(repo, identity.value.first, identity.value.second, document) }
        }
        waitForConnection()
        compose.runOnIdle { identity.value = "account-2" to "other-family" }
        compose.onNodeWithText("Cancel waiting").assertDoesNotExist()
        compose.onNodeWithText("Load when online").assertExists()
        compose.runOnIdle { OfflineState.markOnline() }
        compose.onNodeWithText("Load PDF preview").assertExists()
        Assert.assertTrue(api.requests.isEmpty())
    }
    @Test fun closingPreviewCancelsWaitingAndRemovesItsPrivateFile() {
        // The preview temp file lives in the REGISTERED `previews/` cache directory, not the
        // cache root: `LocalPhi.clearAll` sweeps registered directories, and a process death
        // mid-preview otherwise orphans decrypted PDF bytes where no sweep can reach them.
        // This test's intent is unchanged — a closed preview removes its private file.
        val directory = LocalPhi.cacheDir(RuntimeEnvironment.getApplication(), LocalPhi.PREVIEWS_DIR)
        fun files() = directory.listFiles().orEmpty().filter { it.name.startsWith("preview-") }.map { it.name }.toSet()
        val before = files()
        val open = mutableStateOf(true)
        val repo = api.repository()
        compose.renderScreen {
            if (open.value) ScreenColumn(document.filename) { DocumentPreview(repo, "account-1", FAMILY_ID, document) }
        }
        waitForConnection()
        Assert.assertTrue((files() - before).isNotEmpty())
        compose.runOnIdle { open.value = false }
        compose.waitForIdle()
        Assert.assertEquals(before, files())
        compose.runOnIdle { OfflineState.markOnline() }
        Assert.assertTrue(api.requests.isEmpty())
    }
    @Test
    @Config(shadows = [UnsupportedPdfRenderer::class])
    fun completedDownloadIsNotRepeatedWhenConnectivityChanges() {
        // A successful download with an unsupported PDF tests transport caching independently
        // of the native renderer, whose real PDF page output has separate device coverage.
        // SDK 36 PdfRenderer requires a FileDescriptor method absent in the host JVM.
        api.on(path, "%PDF-1.7\nunsupported PDF bytes")
        OfflineState.markOnline()
        val repo = api.repository()
        compose.renderScreen { ScreenColumn(document.filename) { DocumentPreview(repo, "account-1", FAMILY_ID, document) } }
        compose.onNodeWithText("Load PDF preview").performClick()
        compose.awaitText("Preview unavailable")
        compose.runOnIdle { OfflineState.markOffline(null) }
        compose.onNodeWithText("Preview not available offline").assertDoesNotExist()
        compose.onNodeWithText("Retry preview").assertIsNotEnabled()
        compose.runOnIdle { OfflineState.markOnline() }
        compose.onNodeWithText("Retry preview").assertIsEnabled()
        Assert.assertEquals(1, api.requests.count { it == "GET $path" })
    }
}

/** Model the documented invalid-PDF failure without invoking unsupported host native I/O. */
@Implements(android.graphics.pdf.PdfRenderer::class)
class UnsupportedPdfRenderer {
    @Implementation
    fun __constructor__(descriptor: android.os.ParcelFileDescriptor) {
        throw java.io.IOException("Unsupported PDF")
    }
}
