package com.dossiermd.ui

import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import com.dossiermd.data.ApiService
import com.dossiermd.data.IntakeCatalogOut
import com.dossiermd.data.IntakeField
import com.dossiermd.data.IntakeGroup
import com.dossiermd.data.IntakeSubmissionOut
import com.dossiermd.data.offline.OfflinePolicy
import com.google.gson.Gson
import okhttp3.RequestBody
import kotlinx.coroutines.awaitCancellation
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The intake wizard's one-shot submit, on a network that never answers.
 *
 * The wizard is a full-screen dialog that deliberately refuses back-press dismissal, and while it
 * is saving it also disables Back, Close, Skip/Next and Submit — correct, since a second tap would
 * submit the whole history twice. But the submit itself had no deadline, so on a DNS black hole or
 * a trickling link the app's longest form sat on "Saving…" with no way out until the user
 * force-quit, losing every answer. The deadline gives the exits back and keeps the answers.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class IntakeWizardDeadlineTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val submits = java.util.concurrent.atomic.AtomicInteger()

    @Before fun setup() {
        api = FakeApi()
        val catalog = IntakeCatalogOut(
            version = 1,
            groups = listOf(
                IntakeGroup(
                    key = "demographics", label = "About you", kind = "fields",
                    questions = listOf(IntakeField(id = "sex", group = "demographics", kind = "text", label = "Sex")),
                ),
            ),
        )
        api.on("$base/intake-catalog", Gson().toJson(catalog))
        api.on("$base/usage", "{}")
    }

    @After fun stop() { api.stop() }

    @Test fun aStalledSubmitRestoresCloseAndBack() {
        var dismissed = 0
        var applied = 0
        val repo = api.repository()
        val raw = repo.rawApi
        // A submit that never answers — and, unlike a MockWebServer body delay, is not rescued by
        // the socket's own 10 s read timeout, which a DNS black hole or a trickling link never hit.
        repo.rebindApi(object : ApiService by raw {
            // The retained attempt dispatches its frozen bytes, so this is the overload that is called.
            override suspend fun submitIntake(
                familyId: String,
                memberId: String,
                body: RequestBody,
                idempotencyKey: String?,
            ): IntakeSubmissionOut {
                submits.incrementAndGet()
                awaitCancellation()
            }
        })
        compose.renderScreen {
            IntakeWizard(repo, FAMILY_ID, "mem-1", "Maya Wilson", onDismiss = { dismissed++ }, onApplied = { applied++ })
        }
        compose.awaitText("About you")
        compose.onNodeWithText("Sex").performTextInput("female")
        compose.onNodeWithText("Next").performClick()
        compose.awaitText("Review & submit")

        // Virtual time: the composition's effect dispatcher is the rule's test dispatcher.
        compose.mainClock.autoAdvance = false
        try {
            compose.onNodeWithText("Submit").performClick()
            compose.mainClock.advanceTimeByFrame()
            compose.onNodeWithText("Saving…").assertIsNotEnabled()
            compose.onNodeWithText("Back").assertIsNotEnabled()
            compose.mainClock.advanceTimeBy(OfflinePolicy.FORM_WRITE_DEADLINE_MS)
        } finally {
            compose.mainClock.autoAdvance = true
        }
        compose.waitForIdle()

        // The POST was abandoned, not refused: the server may have committed it, so the copy says
        // the outcome is unknown rather than "you're offline", which invites the retry that applies
        // it twice. The submit is a keyed write, so it is the keyed copy (a retry resends its key).
        compose.onNodeWithText(OFFLINE_WRITE_MESSAGE).assertDoesNotExist()
        compose.onNodeWithText(KEYED_WRITE_UNKNOWN).assertExists()
        // Frozen on the request that was sent: Submit and Back wait, Retry is offered in place.
        compose.onNodeWithText("Submit").assertIsNotEnabled()
        compose.onNodeWithText("Back").assertIsNotEnabled()
        compose.onNode(hasText("Retry") and hasClickAction()).assertIsEnabled()

        // Close is live again, and still asks first - about the unconfirmed save, not the answers:
        // the attempt was kept, not dropped.
        compose.onNodeWithContentDescription("Close").performClick()
        compose.awaitText("This save hasn't been confirmed. Leave this form?")
        compose.onNodeWithText("Keep editing").performClick()
        compose.awaitText("Review & submit")
        compose.onNode(hasText("Retry") and hasClickAction()).assertIsEnabled()

        assertEquals(0, applied)
        assertEquals(0, dismissed)
        assertEquals(1, submits.get())
    }
}
