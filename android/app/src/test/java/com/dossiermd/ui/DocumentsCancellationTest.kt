package com.dossiermd.ui

import android.os.Looper
import androidx.compose.material3.Text
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.DocumentOut
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.withContext
import org.junit.After
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowToast

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DocumentsCancellationTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val gates = mutableListOf<Gate>()

    @Before
    fun setup() {
        OfflineState.markOnline()
        ShadowToast.reset()
        api = FakeApi().strict()
    }

    @After
    fun teardown() {
        gates.forEach(Gate::open)
        OfflineState.markOnline()
        try {
            api.assertNoUnmatchedRequests()
        } finally {
            api.stop()
            ShadowToast.reset()
        }
    }

    @Test
    fun cancelledExternalOpenDoesNotEmitAStaleFailureToastAfterTheRowIsDisposed() {
        val gate = Gate().also { gates += it }
        val row = document(unsupportedCda = true)
        api.on("families/$FAMILY_ID/documents/${row.id}/content", "not a clinical document")
        val repo = api.repository()
        var mounted by mutableStateOf(true)

        compose.renderScreen {
            if (mounted) {
                DocumentRow(
                    repo = repo,
                    familyId = FAMILY_ID,
                    doc = row,
                    openExternally = { gate.hold() },
                )
            } else {
                Text(REPLACEMENT)
            }
        }
        compose.onNodeWithText(row.filename, substring = false).performClick()
        compose.awaitText("Save or share original")
        compose.onNodeWithText("Save or share original").performClick()
        await(gate)

        compose.runOnIdle { mounted = false }
        compose.awaitText(REPLACEMENT)
        gate.open()
        compose.waitUntilShowing(5_000) { gate.exited.isCompleted }
        compose.waitForIdle()
        shadowOf(Looper.getMainLooper()).idle()

        assertNull(ShadowToast.getTextOfLatestToast())
    }

    @Test
    fun cancelledReparseDoesNotEmitAStaleFailureToastAfterTheRowIsDisposed() {
        val gate = Gate().also { gates += it }
        val row = document(parseStatus = "failed")
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun reparseDocument(
                familyId: String,
                documentId: String,
            ): DocumentOut {
                gate.hold()
                return row
            }
        })
        var mounted by mutableStateOf(true)

        compose.renderScreen {
            if (mounted) {
                DocumentRow(repo = repo, familyId = FAMILY_ID, doc = row)
            } else {
                Text(REPLACEMENT)
            }
        }
        compose.onNodeWithText(row.filename, substring = false)
            .performTouchInput { longClick() }
        compose.onNodeWithText("Re-parse (extract text / OCR)", substring = false)
            .performClick()
        await(gate)

        compose.runOnIdle { mounted = false }
        compose.awaitText(REPLACEMENT)
        gate.open()
        compose.waitUntilShowing(5_000) { gate.exited.isCompleted }
        compose.waitForIdle()
        shadowOf(Looper.getMainLooper()).idle()

        assertNull(ShadowToast.getTextOfLatestToast())
    }

    @Test
    fun disposingTheRowCancelsItsOwnedOpenWithoutReportingAReadFailure() {
        val row = document(unsupportedCda = true)
        api.on("families/$FAMILY_ID/documents/${row.id}/content", "not a clinical document")
        val repo = api.repository()
        val entered = CompletableDeferred<Unit>()
        val cancelled = CompletableDeferred<Unit>()
        var reported = false
        var mounted by mutableStateOf(true)

        compose.renderScreen {
            if (mounted) {
                DocumentRow(
                    repo = repo,
                    familyId = FAMILY_ID,
                    doc = row,
                    openExternally = {
                        entered.complete(Unit)
                        try {
                            awaitCancellation()
                        } catch (error: CancellationException) {
                            cancelled.complete(Unit)
                            throw error
                        }
                    },
                    onReadFailure = { reported = true },
                )
            } else {
                Text(REPLACEMENT)
            }
        }
        compose.onNodeWithText(row.filename, substring = false).performClick()
        compose.awaitText("Save or share original")
        compose.onNodeWithText("Save or share original").performClick()
        compose.waitUntilShowing(5_000) { entered.isCompleted }

        compose.runOnIdle { mounted = false }
        compose.awaitText(REPLACEMENT)
        compose.waitUntilShowing(5_000) { cancelled.isCompleted }

        assertTrue("disposing the row must cancel its action scope", cancelled.isCompleted)
        assertTrue("cancellation must bypass the authorization callback", !reported)
    }

    private fun await(gate: Gate) {
        compose.waitUntilShowing(5_000) {
            compose.waitForIdle()
            gate.entered.isCompleted
        }
    }

    /** [unsupportedCda]: a document the CDA viewer cannot read, so its fallback hands the file to the system. */
    private fun document(parseStatus: String = "parsed", unsupportedCda: Boolean = false) = DocumentOut(
        id = "document-1",
        member_id = "member-1",
        filename = if (unsupportedCda) "Private discharge summary.cdax" else "Private discharge summary.pdf",
        content_type = if (unsupportedCda) "application/x-cdax" else "application/pdf",
        document_type = "discharge_summary", scan_status = "clean",
        parse_status = parseStatus,
        exclude_from_processing = false,
    )

    private class Gate {
        val entered = CompletableDeferred<Unit>()
        private val release = CompletableDeferred<Unit>()
        val exited = CompletableDeferred<Unit>()

        suspend fun hold() {
            entered.complete(Unit)
            try {
                withContext(NonCancellable) { release.await() }
            } finally {
                exited.complete(Unit)
            }
        }

        fun open() {
            release.complete(Unit)
        }
    }

    private companion object {
        const val FAMILY_ID = "family-1"
        const val REPLACEMENT = "Replacement content"
    }
}
