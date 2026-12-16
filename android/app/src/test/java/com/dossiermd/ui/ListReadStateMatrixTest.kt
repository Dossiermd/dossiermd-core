package com.dossiermd.ui

import androidx.compose.ui.semantics.ProgressBarRangeInfo
import androidx.compose.ui.test.*
import androidx.compose.ui.unit.dp
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.design.ListReadEmpty
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import retrofit2.HttpException
import retrofit2.Response

/**
 * The three read states every list falls through to, pinned at the ONE place 57 lists resolve
 * through.
 *
 * The audit's finding was coverage, not components: the loading / error / empty archetypes were
 * built and then used on about ten screens, while everywhere else [ListState] answered a pending
 * read with a 20dp spinner, a failed read with `"Couldn't load — pull again later."` — no retry,
 * no diagnostic, no statement that the data is safe — and an empty read with a smaller, differently
 * coloured tile than the one the drawings use. These tests fail against those defaults, which is
 * the point of keeping them: the defaults ARE the design here.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ListReadStateMatrixTest {
    @get:Rule val compose = createComposeRule()

    @Test fun designedPanelKeepsOneSentenceAPrimaryRetryAndItsDiagnostic() {
        var retries = 0
        val reference = "c2959ed8-d071-45dd-970b-ad3570aeeae6"
        val description = "The record could not be read. Try again to see the doses recorded for this person."
        compose.renderScreen {
            com.dossiermd.ui.design.ListReadError("Could not load immunisations", description,
                http(503, reference), 1792152000000L, onRetry = { retries++ })
        }
        compose.onAllNodesWithText(description, substring = false).assertCountEquals(1)
        compose.onNodeWithText("DossierMD couldn't load this information. Try again.").assertDoesNotExist()
        compose.onNodeWithText("HTTP 503", substring = true).assertExists()
        compose.onNodeWithText("Reference: $reference").assertExists()
        compose.onNodeWithText("PRIVATE NOTE", substring = true).assertDoesNotExist()
        val retry = compose.onNodeWithText("Try again", substring = false)
        retry.assertWidthIsAtLeast(300.dp).assertHeightIsAtLeast(48.dp).performClick()
        assertEquals(1, retries)
    }

    @Test fun retainedBannerKeepsItsSeparateTimeHeadingAndRetry() {
        compose.renderScreen {
            com.dossiermd.ui.design.RetainedDataBanner("Showing readings from", "The refresh failed.",
                1792152000000L, onRetry = {})
        }
        compose.onNodeWithText("The refresh failed.", substring = false).assertExists()
        compose.onNodeWithText("Showing readings from", substring = true).assertExists()
        compose.onAllNodesWithText("Retry", substring = false).assertCountEquals(1)
    }

    @Test fun aPendingReadDrawsTheNamedSkeletonRatherThanASpinner() {
        compose.renderScreen {
            ListState<List<String>>(null, empty = "No readings yet", loadingLabel = "Loading readings") { }
        }

        // A column of grey bars is decorative; only this name reaches TalkBack.
        compose.onNodeWithContentDescription("Loading readings").assertExists()
        compose.onAllNodes(hasProgressBarRangeInfo(ProgressBarRangeInfo.Indeterminate))
            .assertCountEquals(0)
        compose.onAllNodesWithText("Loading", substring = true).assertCountEquals(0)
    }

    @Test fun aFailedReadSaysWhatHappenedAndItsRetryReReads() {
        var retries = 0
        compose.renderScreen {
            ListState<List<String>>(
                Result.failure(http(503)),
                empty = "No readings yet",
                onRetry = { retries++ },
            ) { }
        }

        compose.onNodeWithText("Couldn't load this list", substring = false).assertExists()
        compose.onNodeWithText("Nothing has been lost", substring = true).assertExists()
        // The diagnostic is demoted, not hidden — it is what a support conversation needs.
        compose.onNodeWithText("HTTP 503", substring = true).assertExists()
        compose.onAllNodesWithText("pull again later", substring = true).assertCountEquals(0)

        compose.onNodeWithText("Try again", substring = false).assertIsEnabled().performClick()
        assertEquals("Try again must re-read, not merely redraw", 1, retries)
    }

    @Test fun aReadThatCannotBeRetriedStillSaysWhatFailed() {
        compose.renderScreen {
            ListState<List<String>>(Result.failure(http(500)), empty = "No readings yet") { }
        }

        compose.onNodeWithText("Couldn't load this list", substring = false).assertExists()
        compose.onNodeWithText("HTTP 500", substring = true).assertExists()
        // A button that cannot re-read is worse than no button, so there is none until a caller
        // threads a retry through.
        compose.onAllNodesWithText("Try again", substring = false).assertCountEquals(0)
    }

    @Test fun anEmptyReadDrawsTheSharedArchetypeTitle() {
        compose.renderScreen {
            ListState(Result.success(emptyList<String>()), empty = "No readings yet") { }
        }

        compose.onNodeWithText("No readings yet", substring = false).assertIsDisplayed()
    }

    @Test fun theEmptyArchetypeOffersOneDecisionAndOneAlternative() {
        var added = 0
        var solo = 0
        compose.renderScreen {
            ListReadEmpty(
                title = "Just you so far",
                body = "Add the people whose health you keep track of.",
                primary = "Add a person" to { added += 1 },
                secondary = "Use the app just for myself" to { solo += 1 },
            )
        }

        compose.onNodeWithText("Just you so far", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Add the people whose health you keep track of.", substring = false)
            .assertIsDisplayed()
        compose.onNodeWithText("Add a person", substring = false).performClick()
        compose.onNodeWithText("Use the app just for myself", substring = false).performClick()
        assertEquals(1, added)
        assertEquals(1, solo)
    }

    private fun http(code: Int, reference: String? = null): HttpException {
        val raw = okhttp3.Response.Builder()
            .request(okhttp3.Request.Builder().url("https://example.test/").build())
            .protocol(okhttp3.Protocol.HTTP_1_1).code(code).message("Unavailable")
            .header("Content-Type", "application/json")
            .apply { if (reference != null) header("X-Request-ID", reference) }.build()
        return HttpException(Response.error<Any>(
            "{\"detail\":\"PRIVATE NOTE\"}".toResponseBody("application/json".toMediaType()), raw))
    }
}
