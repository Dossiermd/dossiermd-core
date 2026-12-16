package com.dossiermd.ui

import androidx.compose.runtime.snapshots.Snapshot
import java.net.SocketTimeoutException
import java.util.concurrent.CancellationException
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.*
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

// Twins: web/src/lib/readState.test.ts ↔ iOS RetainedReadTests.swift.
class RetainedReadTest {
    private val at = 1792152000000L // 2026-10-16T12:00:00Z
    private fun http(status: Int, type: String = "application/json") =
        HttpException(Response.error<String>(status, "{\"detail\":\"PRIVATE NOTE\"}".toResponseBody(type.toMediaType())))

    @Test fun aFailedRefreshRetainsDisplayButNeverLatestReadAuthority() {
        val state = RetainedRead<List<Int>>()
        state.accept(Result.success(listOf(136)), at)
        state.begin(at + 1000)
        assertNull(state.current)
        assertTrue(state.loading)
        state.accept(Result.failure(SocketTimeoutException()), at + 1000)
        assertEquals(listOf(136), state.result?.getOrNull())
        assertTrue(state.current!!.isFailure)
        assertEquals(at, state.succeededAt)
        assertEquals(ReadFailureKind.CONNECTION, state.failure?.kind)
        state.begin(at + 2000)
        assertNotNull(state.failure)
        state.accept(Result.success(emptyList()), at + 2000)
        assertEquals(emptyList<Int>(), state.result?.getOrNull())
        assertNull(state.failure)
        assertNull(state.refreshError)
        assertEquals(at + 2000, state.succeededAt)
    }

    @Test fun firstFailureCannotCreateAnEmptySuccess() {
        val state = RetainedRead<List<Int>>()
        state.accept(Result.failure(SocketTimeoutException()), at)
        assertNull(state.result?.getOrNull())
        assertNull(state.succeededAt)
        assertEquals(ReadFailureKind.CONNECTION, state.failure?.kind)
    }

    @Test fun successfulRefreshPublishesDataAndClearedFailureTogether() {
        val state = RetainedRead<List<Int>>()
        state.accept(Result.success(listOf(136)), at)
        state.accept(Result.failure(http(503)), at + 1000)
        state.begin(at + 2000)
        Snapshot.sendApplyNotifications()
        val seen = mutableListOf<Pair<List<Int>?, Throwable?>>()
        val applied = Snapshot.registerApplyObserver { _, _ ->
            seen += state.result?.getOrNull() to state.readError
        }
        // Deliver each global publication immediately, as another read observer may see it.
        val written = Snapshot.registerGlobalWriteObserver { Snapshot.sendApplyNotifications() }
        try {
            state.accept(Result.success(listOf(140)), at + 2000)
            Snapshot.sendApplyNotifications()
        } finally {
            written.dispose()
            applied.dispose()
        }
        assertTrue(seen.any { it.first == listOf(140) })
        assertTrue("Fresh data must never be published with the preceding refresh error: $seen",
            seen.none { it.first == listOf(140) && it.second != null })
        assertNull(state.readError)
        assertNull(state.failure)
        assertTrue(state.current!!.isSuccess)
    }

    @Test fun aRefreshNoticeRequiresAKnownDisplayBaseline() {
        val state = RetainedRead<List<Int>>()
        state.accept(Result.failure(http(503)), at)
        assertNotNull(state.failure)
        assertNull("An initial error is not a failed refresh of saved data", state.refreshError)
        state.begin(at + 500)
        assertNotNull("Retry keeps the settled diagnostic until it has an answer", state.readError)
        state.accept(Result.success(emptyList()), at + 1000)
        state.accept(Result.failure(http(503)), at + 2000)
        assertNotNull("A known empty list is still a saved baseline", state.refreshError)
        state.accept(Result.failure(http(403)), at + 3000)
        assertNotNull(state.failure)
        assertNull("Revoked content cannot be described as saved data", state.refreshError)
        state.accept(Result.success(listOf(136)), at + 4000)
        assertNull(state.failure)
        assertNull(state.readError)
        assertNull(state.refreshError)
    }

    @Test fun emptyAndNullableSuccessesAreKnownButCannotAuthorizeAWriteAfterFailure() {
        for (label in listOf("intakes", "events", "privacy defaults")) {
            val state = RetainedRead<List<Int>>()
            state.accept(Result.success(emptyList()), at)
            state.begin(at + 1000)
            assertNull(label, state.current)
            state.accept(Result.failure(http(500)), at + 1000)
            assertTrue(state.result!!.isSuccess)
            assertTrue(state.current!!.isFailure)
            assertNotNull(state.failure)
        }
        val nullable = RetainedRead<String?>()
        nullable.accept(Result.success(null), at)
        nullable.accept(Result.failure(IllegalStateException("decode")), at + 1000)
        assertTrue(nullable.result!!.isSuccess)
        assertNull(nullable.result!!.getOrThrow())
        assertEquals(at, nullable.succeededAt)
    }

    @Test fun onlyJsonDenialOrRemovalClearsTheBaseline() {
        for (error in listOf(http(500), http(409), http(403, "text/html"), IllegalStateException("decode"))) {
            val state = RetainedRead<List<Int>>()
            state.accept(Result.success(listOf(136)), at)
            state.accept(Result.failure(error), at + 1000)
            assertEquals(listOf(136), state.result?.getOrNull())
            assertEquals(at, state.succeededAt)
        }
        for (status in listOf(403, 404, 410)) {
            val state = RetainedRead<List<Int>>()
            state.accept(Result.success(emptyList()), at)
            state.accept(Result.failure(http(status)), at + 1000)
            assertFalse(state.result?.isSuccess == true)
            assertNull(state.succeededAt)
        }
    }

    @Test fun vaultFallbackIsSavedDataAndDoesNotReplaceANewerBaselineOrAuthorizeWrites() {
        val observation = ReadObservation().apply { record(ReadFailure(ReadFailureKind.SERVER), at - 1000) }
        val state = RetainedRead<List<Int>>()
        state.accept(Result.success(emptyList()), at, observation)
        assertTrue(state.result!!.isSuccess)
        assertNull(state.current)
        assertEquals(at - 1000, state.succeededAt)
        assertEquals(ReadFailureKind.SERVER, state.failure?.kind)
        state.accept(Result.success(listOf(136)), at + 1000)
        state.accept(Result.success(emptyList()), at + 2000, observation)
        assertEquals(listOf(136), state.result?.getOrNull())
        assertEquals(at + 1000, state.succeededAt)
        val unknownStamp = RetainedRead<String?>()
        unknownStamp.accept(Result.success(null), at, ReadObservation().apply { record(ReadFailure(ReadFailureKind.CONNECTION)) })
        assertTrue(unknownStamp.result!!.isSuccess)
        assertNull(unknownStamp.succeededAt)
    }

    @Test fun cancellationDoesNotPublishAFailure() {
        val state = RetainedRead<List<Int>>()
        state.accept(Result.success(listOf(136)), at)
        state.accept(Result.failure(CancellationException()), at + 1000)
        assertEquals(listOf(136), state.result?.getOrNull())
        assertNull(state.failure)
        assertEquals(at, state.succeededAt)
    }

    // Twins: web ReadSection.test.tsx ↔ iOS RetainedReadTests/PollDecisionTests.
    @Test fun revocationStaysLatchedThroughFailedRetriesAndVaultFallbackUntilLiveSuccess() {
        for (status in listOf(401, 403, 404, 410)) {
            val state = RetainedRead<List<Int>>()
            state.accept(Result.success(listOf(136)), at)
            state.accept(Result.failure(http(status)), at + 1000)
            for (error in listOf(http(500), SocketTimeoutException(), IllegalStateException("decode"))) {
                state.begin(at + 2000)
                assertFalse(state.result?.isSuccess == true)
                state.accept(Result.failure(error), at + 2000)
                assertFalse(state.result?.isSuccess == true)
                assertTrue(state.current!!.isFailure)
                assertNull(state.succeededAt)
                val observation = ReadObservation().apply { record(readFailure(error), at) }
                state.begin(at + 3000)
                state.accept(Result.success(listOf(136)), at + 3000, observation)
                assertFalse("$status must not admit saved rows", state.result?.isSuccess == true)
                assertNull(state.current)
                assertNull(state.succeededAt)
                assertEquals(readFailure(error).kind, state.failure?.kind)
            }
            state.accept(Result.success(listOf(140)), at + 4000)
            assertEquals(listOf(140), state.result?.getOrNull())
            assertTrue(state.current!!.isSuccess)
            assertNull(state.failure)
            assertEquals(at + 4000, state.succeededAt)
            state.accept(Result.failure(http(500)), at + 5000)
            assertEquals(listOf(140), state.result?.getOrNull())
        }
    }

    @Test fun fixedCopyNeverUsesRawDetail() {
        assertEquals("We can't tell you about your readings yet — this didn't load. Nothing has been lost.", com.dossiermd.ui.design.sectionReadError("your readings"))
        assertEquals("DossierMD couldn't load this information. Try again.", readFailureMessage(readFailure(http(500))))
        assertEquals("Couldn't refresh your readings. Showing the last information that loaded.", retainedReadMessage("your readings"))
    }
}
