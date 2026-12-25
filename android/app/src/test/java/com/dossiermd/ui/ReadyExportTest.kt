package com.dossiermd.ui

import android.net.Uri
import androidx.activity.compose.LocalActivityResultRegistryOwner
import androidx.activity.result.ActivityResultRegistry
import androidx.activity.result.ActivityResultRegistryOwner
import androidx.activity.result.contract.ActivityResultContract
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.core.app.ActivityOptionsCompat
import java.io.File
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ReadyExportTest {
    @get:Rule val compose = createComposeRule()
    private val context get() = RuntimeEnvironment.getApplication()
    private val saved by lazy { File.createTempFile("saved", ".zip") }
    private val cached by lazy { File(LocalPhi.cacheDir(context, "exports"), "ready.enc") }
    private var api: FakeApi? = null

    @After fun teardown() { api?.stop(); saved.delete(); cached.delete() }

    private class Picker(var next: Uri?) : ActivityResultRegistryOwner {
        override val activityResultRegistry = object : ActivityResultRegistry() {
            override fun <I, O> onLaunch(requestCode: Int, contract: ActivityResultContract<I, O>, input: I, options: ActivityOptionsCompat?) {
                dispatchResult(requestCode, next)
            }
        }
    }

    private fun show(picker: Picker) = compose.renderScreen {
        CompositionLocalProvider(LocalActivityResultRegistryOwner provides picker) {
            ReadyExportActions(ReadyExport(cached, GeneratedFileFormat.ENC, DataPortabilityCopy.archiveReady(true)), "Share archive")
        }
    }

    @Test fun aClosedPickerLosesNothingAndTheNextOneSavesTheSameFile() {
        cached.writeText("archive bytes")
        val picker = Picker(null)
        show(picker)
        compose.onNodeWithText("Save to this phone").performClick()
        compose.onNodeWithText(DataPortabilityCopy.archiveReady(true)).assertExists()
        assertTrue(cached.exists())

        picker.next = Uri.fromFile(saved)
        compose.onNodeWithText("Save to this phone").performClick()
        compose.awaitText("Saved. ${DataPortabilityCopy.unlockReminder}")
        assertEquals("archive bytes", saved.readText())
        compose.onNodeWithText("Share").assertIsEnabled()
    }

    @Test fun aRotationKeepsTheFinishedDownload() {
        cached.writeText("archive bytes")
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            CompositionLocalProvider(LocalActivityResultRegistryOwner provides Picker(Uri.fromFile(saved))) {
                var ready by rememberReadyExport("job")
                TextButton(onClick = { ready = ReadyExport(cached, GeneratedFileFormat.ZIP, "Ready") }) { Text("Finish") }
                ready?.let { ReadyExportActions(it, "Share archive") }
            }
        }
        compose.onNodeWithText("Save to this phone").assertDoesNotExist()
        compose.onNodeWithText("Finish").performClick()
        compose.onNodeWithText("Ready").assertExists()
        restoration.emulateSavedInstanceStateRestore()
        compose.onNodeWithText("Save to this phone").performClick()
        compose.awaitText("Saved.")
        assertEquals("archive bytes", saved.readText())
    }

    @Test fun aSaveStoppedByARotationSaysSo() {
        cached.writeText("archive bytes")
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            CompositionLocalProvider(LocalActivityResultRegistryOwner provides Picker(null)) {
                var ready by rememberReadyExport("job")
                TextButton(onClick = { ready = ReadyExport(cached, GeneratedFileFormat.ZIP, "Ready").apply { saving = true } }) { Text("Finish") }
                ready?.let { ReadyExportActions(it, "Share archive") }
            }
        }
        compose.onNodeWithText("Finish").performClick()
        compose.onNodeWithText("Save to this phone").assertIsNotEnabled()
        restoration.emulateSavedInstanceStateRestore()
        compose.onNodeWithText("The save was interrupted. Save the file again.").assertExists()
        compose.onNodeWithText("Save to this phone").assertIsEnabled()
    }

    @Test fun aReadableArchiveIsNotOfferedWhileProtectionIsOn() {
        val readable = ReadyExport(cached, GeneratedFileFormat.ZIP, "")
        assertTrue(readable.offered(protect = false))
        assertFalse(readable.offered(protect = true))
        assertTrue(ReadyExport(cached, GeneratedFileFormat.ENC, "").offered(protect = false))
        assertTrue(ReadyExport(cached, GeneratedFileFormat.ENC, "").offered(protect = true))
    }

    @Test fun sharingCountsTheHourFromTheShare() {
        cached.writeText("archive bytes")
        cached.setLastModified(1_000)
        show(Picker(null))
        // The test app has no file provider, so the share itself ends here.
        runCatching { compose.onNodeWithText("Share").performClick(); compose.waitForIdle() }
        assertTrue(cached.lastModified() > 1_000)
    }

    @Test fun aFileThatIsGoneSaysSo() {
        show(Picker(Uri.fromFile(saved)))
        compose.onNodeWithText("Save to this phone").performClick()
        compose.awaitText("This download is no longer on your phone. Download it again.")
    }

    @Test fun protectionNeverTurnsIntoAReadableDownload() {
        val server = FakeApi().on("families/$FAMILY_ID/exports", "[]").also { api = it }
        val vm = testViewModel(server.repository())
        compose.renderScreen { DataExportScreen(vm, testSession(role = "owner")) }
        val protect = compose.onNodeWithContentDescription("Protect with a passphrase")
        protect.performScrollTo().performClick()
        compose.onNode(hasText(DataPortabilityCopy.protectedAck) and isToggleable()).performScrollTo().performClick().assertIsOn()
        // Protection is on and nothing is typed yet.
        compose.onNodeWithText("Download my archive").assertIsNotEnabled()
        compose.onNodeWithText("Archive passphrase").performScrollTo().performTextInput("archive-secret")
        compose.onNodeWithText("Download my archive").assertIsEnabled()

        protect.performScrollTo().performClick()
        compose.onNode(hasText(DataPortabilityCopy.plainAck) and isToggleable()).assertIsOff()
        compose.onNodeWithText("Download my archive").assertIsNotEnabled()
        // Agreeing to a readable file covers a protected one.
        compose.onNode(hasText(DataPortabilityCopy.plainAck) and isToggleable()).performScrollTo().performClick()
        protect.performScrollTo().performClick()
        compose.onNode(hasText(DataPortabilityCopy.protectedAck) and isToggleable()).assertIsOn()
        compose.onNodeWithText("Archive passphrase").assert(hasText("archive-secret").not())
    }
}
