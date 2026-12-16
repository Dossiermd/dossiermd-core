package com.dossiermd.ui

import android.net.Uri
import androidx.activity.compose.LocalActivityResultRegistryOwner
import androidx.activity.result.ActivityResultRegistry
import androidx.activity.result.ActivityResultRegistryOwner
import androidx.activity.result.contract.ActivityResultContract
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTextReplacement
import androidx.compose.ui.test.performScrollTo
import androidx.core.app.ActivityOptionsCompat
import com.dossiermd.data.MemberDto
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.awaitCancellation
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The upload sheets' way out of an upload that is not finishing.
 *
 * Both sheets disabled every exit while busy — back, the scrim and the header button — so on a
 * one-bar link a 20 MB study held the sheet, inert, until the upload deadline. The header button is
 * the one deliberate exit now: it stays live, stops the upload (Retrofit turns the coroutine's
 * cancellation into `Call.cancel()`) and closes the sheet. Back and the scrim stay inert while
 * busy, so a stray swipe cannot throw a long upload away.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class UploadSheetCancelTest {
    @get:Rule val compose = createComposeRule()

    private val members = listOf(MemberDto("mem-1", "Robert Ellison"))
    private val started = AtomicBoolean(false)
    private val cancelled = AtomicBoolean(false)
    @Volatile private var dismissed = false

    /** Every picker answers with [result] at once. */
    private fun picker(result: Any) = object : ActivityResultRegistryOwner {
        override val activityResultRegistry = object : ActivityResultRegistry() {
            override fun <I, O> onLaunch(
                requestCode: Int,
                contract: ActivityResultContract<I, O>,
                input: I,
                options: ActivityOptionsCompat?,
            ) {
                dispatchResult(requestCode, result)
            }
        }
    }

    /** A readable fixture file: the sheet freezes its bytes before the send. */
    private fun fixture(name: String): Uri {
        val file = java.io.File(org.robolectric.RuntimeEnvironment.getApplication().cacheDir, name)
        file.writeBytes("fictional bytes".toByteArray())
        return Uri.fromFile(file)
    }

    /** An upload that was sent and is never answered. */
    private suspend fun stalledUpload(): UploadOutcome {
        started.set(true)
        try {
            awaitCancellation()
        } finally {
            cancelled.set(true)
        }
    }

    @Test fun theDocumentSheetsCancelStopsAnUploadInFlight() {
        compose.renderScreen {
            CompositionLocalProvider(
                LocalActivityResultRegistryOwner provides picker(fixture("letter.pdf")),
            ) {
                UploadDocumentDialog(
                    members, "mem-1",
                    initialRoute = DocumentUploadRoute.FILE,
                    onDismiss = { dismissed = true },
                    onUpload = { _ -> stalledUpload() },
                )
            }
        }
        compose.onNodeWithText("Choose file").performClick()
        compose.awaitText("Ready to upload: Selected file")
        compose.onNodeWithText("Upload").performClick()
        compose.waitUntil(5_000) { started.get() }
        compose.onNodeWithText("Uploading…").assertIsDisplayed()

        compose.onNodeWithText("Cancel").assertIsEnabled().performClick()

        compose.waitUntil(5_000) { cancelled.get() && dismissed }
        // A host that keeps the sheet up gets it back unstuck — and, since the stopped send may
        // have been stored, as an unknown outcome with Retry of the same key, never a fresh upload.
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Retry").assertIsEnabled()
    }

    @Test @Config(qualifiers = "en-rUS")
    fun selectedDocumentDateUpdatesItsLabelAndUploadsTheOriginalCivilDay() {
        DateFormatPrefs.apply(AccountFormatPreferences(country = "US", timezone = "UTC"))
        var uploadedDay: String? = null
        try {
            compose.renderScreen(heightDp = 1200) {
                CompositionLocalProvider(
                    LocalActivityResultRegistryOwner provides picker(fixture("letter.pdf")),
                ) {
                    UploadDocumentDialog(members, "mem-1", initialRoute = DocumentUploadRoute.FILE,
                        onDismiss = {}, onUpload = { sending -> uploadedDay = sending.decoded<DocumentUploadFields>().document_date; stalledUpload() })
                }
            }
            compose.onNodeWithText("Add document date (optional)").performScrollTo().performClick()
            compose.onNodeWithContentDescription("Date on the document picker").performScrollTo().performClick()
            compose.onNodeWithContentDescription("Switch to text input mode").performClick()
            compose.onNode(hasSetTextAction() and hasText("Date", substring = false) and hasAnyAncestor(isDialog()))
                .performTextReplacement("06222026")
            compose.onNodeWithText("OK", substring = false).performClick()
            compose.onNodeWithText("Document date: 06/22/2026").assertExists()
            compose.runOnIdle { DateFormatPrefs.apply(AccountFormatPreferences(country = "GB", timezone = "Asia/Kathmandu")) }
            compose.onNodeWithText("Document date: 22/06/2026").assertExists()
            compose.onNodeWithText("Choose file").performClick()
            compose.awaitText("Ready to upload: Selected file")
            compose.onNodeWithText("Upload").performClick()
            compose.waitUntil(5_000) { uploadedDay != null }
            org.junit.Assert.assertEquals("2026-06-22", uploadedDay)
        } finally { DateFormatPrefs.clear() }
    }

    @Test fun theStudySheetsCloseStopsAnUploadInFlight() {
        compose.renderScreen {
            CompositionLocalProvider(
                LocalActivityResultRegistryOwner provides picker(listOf(fixture("study.zip"))),
            ) {
                UploadCollectionDialog(
                    members = members,
                    defaultMemberId = "mem-1",
                    onDismiss = { dismissed = true },
                    onUpload = { _ -> stalledUpload() },
                )
            }
        }
        compose.onNodeWithText("Study name (e.g. Brain MRI 2024)").performTextInput("Brain MRI")
        compose.onNodeWithText("Choose files or a .zip").performClick()
        compose.awaitText("1 file(s) selected")
        compose.onNodeWithText("Upload 1 file(s)").performClick()
        compose.waitUntil(5_000) { started.get() }
        compose.onNodeWithText("Uploading…").assertIsDisplayed()

        compose.onNodeWithText("Close").assertIsEnabled().performClick()

        compose.waitUntil(5_000) { cancelled.get() && dismissed }
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Retry").assertIsEnabled()
    }
}
