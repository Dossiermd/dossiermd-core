package com.dossiermd.ui

import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.*
import kotlinx.coroutines.CompletableDeferred
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import retrofit2.HttpException
import retrofit2.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okhttp3.MediaType.Companion.toMediaType

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = android.app.Application::class)
class ScopedReadStateTest {
    @get:Rule val compose = createComposeRule()
    @Test fun serverRefreshFailureRetainsSameScopeButSecurityFailureClearsIt() {
        var refresh by mutableStateOf(0)
        compose.renderScreen {
            val state = scopedRead("user/family/person/query", refresh, retainOnRefreshFailure = true, now = { 123L }) {
                when (refresh) {
                    0 -> "private-reading"
                    1 -> throw HttpException(Response.error<String>(503, "{}".toResponseBody("application/json".toMediaType())))
                    else -> throw HttpException(Response.error<String>(403, "{}".toResponseBody("application/json".toMediaType())))
                }
            }
            Text(state.data ?: "no data")
            if (state.error != null) Text("error")
        }
        compose.awaitText("private-reading")
        compose.runOnIdle { refresh = 1 }
        compose.awaitText("error")
        compose.onNodeWithText("private-reading").assertExists()
        compose.runOnIdle { refresh = 2 }
        compose.awaitText("no data")
        compose.onNodeWithText("private-reading").assertDoesNotExist()
    }
    @Test fun identitySwitchCancelsOldResponseAndCannotRenderItUnderNewScope() {
        var identity by mutableStateOf("old")
        val oldResponse = CompletableDeferred<String>()
        val newResponse = CompletableDeferred<String>()
        compose.renderScreen {
            val state = scopedRead(identity, 0) { if (identity == "old") oldResponse.await() else newResponse.await() }
            Text(state.data ?: "loading")
        }
        compose.onNodeWithText("loading").assertExists()
        compose.runOnIdle { identity = "new" }
        oldResponse.complete("old-secret")
        compose.waitForIdle()
        compose.onNodeWithText("old-secret").assertDoesNotExist()
        newResponse.complete("new-reading")
        compose.awaitText("new-reading")
        compose.onNodeWithText("old-secret").assertDoesNotExist()
    }
    @Test fun decodingFailureRetainsDisplayButWrappedJsonDenialDoesNot() {
        val denied = HttpException(Response.error<String>(403, "{}".toResponseBody("application/json".toMediaType())))
        for ((error, retained) in listOf(
            IllegalStateException("malformed payload") to true,
            denied to false,
            java.io.IOException("wrapped rejection", denied) to false,
            java.io.IOException("offline") to true,
        )) {
            val state = RetainedRead<List<Int>>()
            state.accept(Result.success(listOf(136)), 1792152000000L)
            state.accept(Result.failure(error), 1792152001000L)
            Assert.assertEquals(retained, state.result?.isSuccess == true)
            Assert.assertTrue(state.current!!.isFailure)
        }
    }
    @Test fun newIdentityClearsAlreadyVisibleDataBeforeItsReadAndLateRefreshCannotPublish() {
        var identity by mutableStateOf("old")
        var refresh by mutableStateOf(0)
        val late = CompletableDeferred<String>()
        val newResponse = CompletableDeferred<String>()
        compose.renderScreen {
            val owner = identity
            val read = loadRetained(owner, refresh) {
                if (owner == "old" && refresh == 0) "old-secret"
                else if (owner == "old") kotlinx.coroutines.withContext(kotlinx.coroutines.NonCancellable) { late.await() }
                else newResponse.await()
            }
            Text(read.result?.getOrNull() ?: "unknown")
        }
        compose.awaitText("old-secret")
        compose.runOnIdle { refresh++ }
        compose.runOnIdle { identity = "same-user-new-session" }
        compose.onNodeWithText("old-secret").assertDoesNotExist()
        late.complete("late-secret")
        compose.waitForIdle()
        compose.onNodeWithText("late-secret").assertDoesNotExist()
        newResponse.complete("new-reading")
        compose.awaitText("new-reading")
        compose.onNodeWithText("old-secret").assertDoesNotExist()
    }

    @Test fun lateSameIdentityCompletionCannotOverwriteNewerRead() {
        var refresh by mutableStateOf(0)
        val old = CompletableDeferred<String>()
        val fresh = CompletableDeferred<String>()
        compose.renderScreen {
            val request = refresh
            val read = loadRetained("same-session/person/window", refresh) {
                if (request == 0) "baseline"
                else if (request == 1) kotlinx.coroutines.withContext(kotlinx.coroutines.NonCancellable) { old.await() }
                else fresh.await()
            }
            Text(read.result?.getOrNull() ?: "unknown")
        }
        compose.awaitText("baseline")
        compose.runOnIdle { refresh = 1 }
        compose.waitForIdle()
        compose.runOnIdle { refresh = 2 }
        fresh.complete("newest")
        compose.awaitText("newest")
        old.complete("obsolete")
        compose.waitForIdle()
        compose.onNodeWithText("newest").assertExists()
        compose.onNodeWithText("obsolete").assertDoesNotExist()
    }

    @Test fun sectionNoticeSeparatesMessageReferenceAndRetryAndKeepsContentWhileChecking() {
        var checking by mutableStateOf(false)
        val id = "c2959ed8-d071-45dd-970b-ad3570aeeae6"
        compose.renderScreen {
            Text("136")
            com.dossiermd.ui.design.SectionReadError(
                retainedReadMessage("your readings"), onRetry = { checking = true },
                checking = checking, failure = ReadFailure(ReadFailureKind.SERVER, id), includeReason = true,
            )
        }
        compose.onNodeWithText("136").assertExists()
        compose.onNodeWithText("Reference: $id").assertExists()
        compose.onNodeWithText("Retry").performClick()
        compose.onNodeWithText("Checking…").assertIsNotEnabled()
        compose.onNodeWithText("136").assertExists()
    }

    // Twins: web feedback.test.tsx ↔ iOS PollReadErrorTests.
    @Test fun sectionNoticeShowsCurrentCopyAndDoesNotReplaceTheLiveMessageForUnchangedPolls() {
        var checking by mutableStateOf(false)
        var description by mutableStateOf("Couldn't refresh your readings.")
        var failure by mutableStateOf(ReadFailure(ReadFailureKind.SERVER))
        compose.renderScreen {
            com.dossiermd.ui.design.SectionReadError(description, onRetry = { checking = true },
                checking = checking, failure = failure, includeReason = true)
        }
        val live = SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.LiveRegion,
            androidx.compose.ui.semantics.LiveRegionMode.Polite)
        val original = compose.onNode(live).fetchSemanticsNode().id
        for (busy in listOf(true, false, true, false)) {
            compose.runOnIdle {
                checking = busy
                failure = ReadFailure(ReadFailureKind.SERVER,
                    if (busy) "c2959ed8-d071-45dd-970b-ad3570aeeae6" else "d2959ed8-d071-45dd-970b-ad3570aeeae6")
            }
            Assert.assertEquals(original, compose.onNode(live).fetchSemanticsNode().id)
        }
        compose.runOnIdle {
            description = "Couldn't load your readings."
            failure = ReadFailure(ReadFailureKind.DENIED)
        }
        compose.onNodeWithText("Couldn't load your readings.").assertExists()
        compose.onNodeWithText("You don't have access to this information.").assertExists()
        compose.onNodeWithText("Couldn't refresh your readings.").assertDoesNotExist()
        compose.onNodeWithText("DossierMD couldn't load this information. Try again.").assertDoesNotExist()
        compose.runOnIdle { failure = ReadFailure(ReadFailureKind.REMOVED) }
        compose.onNodeWithText("This information is no longer available.").assertExists()
        compose.onNodeWithText("You don't have access to this information.").assertDoesNotExist()
        compose.onNodeWithText("Retry").performClick()
        compose.onNodeWithText("Checking…").assertIsNotEnabled()
        compose.runOnIdle { failure = ReadFailure(ReadFailureKind.DENIED); checking = false }
        compose.waitForIdle()
        compose.onNodeWithText("You don't have access to this information.").assertExists()
        Assert.assertEquals(original, compose.onNode(live).fetchSemanticsNode().id)
        compose.onNodeWithText("Retry").performClick()
        compose.onNodeWithText("Checking…").assertIsNotEnabled()
        compose.runOnIdle { checking = false }
        compose.waitForIdle()
        Assert.assertNotEquals(original, compose.onNode(live).fetchSemanticsNode().id)
    }

}
