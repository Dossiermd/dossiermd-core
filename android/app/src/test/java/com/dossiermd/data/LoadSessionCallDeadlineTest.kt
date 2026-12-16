package com.dossiermd.data

import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.FAMILY_ID
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.runSessionIo
import com.dossiermd.ui.testSession
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.withTimeoutOrNull
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * `loadSession(callDeadlineMs = …)`: each of its three session reads on a bound of its own.
 *
 * The recovery loop re-reads the session to decide whether DossierMD is back. On a link where each
 * round trip takes 5–10 s, one budget around the whole of `loadSession` covered three sequential
 * reads and so could never be met, while any single one of them answered. The per-call bound gives
 * each read the full budget and turns a stall into an `InterruptedIOException` — a transport failure
 * by type, so the caller reads it as "not reachable yet" rather than as its own cancellation.
 *
 * In REAL time: the stall is a coroutine suspended in `awaitCancellation()`, and the deadlines are
 * short enough that a missing bound shows as the backstop firing, not as a hung test.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class LoadSessionCallDeadlineTest {
    private val api = FakeApi()
    private lateinit var repo: DossierMDRepository
    private lateinit var raw: ApiService

    @Before fun setUp() {
        repo = api.repository()
        raw = repo.rawApi
    }

    @After fun tearDown() = api.stop()

    /** The three session reads, answering at once except [stalled], which never answers. */
    private fun sessionReads(stalled: String?) = object : ApiService by raw {
        override suspend fun me(): Me = if (stalled == "me") awaitCancellation() else testSession().me
        override suspend fun members(familyId: String): List<MemberDto> =
            if (stalled == "members") awaitCancellation() else listOf(MemberDto("mem-1", "Robert Ellison", is_self = true))
        override suspend fun featureFlags(familyId: String?): Map<String, Boolean> =
            if (stalled == "featureFlags") awaitCancellation() else mapOf("cycle" to true)
    }

    /** What `loadSession` did within a backstop far above its per-call deadline; null = it never came back. */
    private fun loadWithin(backstopMs: Long, callDeadlineMs: Long?): Any? = runSessionIo {
        withTimeoutOrNull(backstopMs) {
            try {
                repo.loadSession(refreshVault = false, applyPreferences = false, callDeadlineMs = callDeadlineMs)
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (e: Exception) {
                e
            }
        }
    }

    @Test fun eachSessionReadGivesUpAtItsOwnDeadlineAsATransportFailure() {
        for (read in listOf("me", "members", "featureFlags")) {
            repo.rebindApi(sessionReads(stalled = read))

            val outcome = loadWithin(backstopMs = 5_000, callDeadlineMs = 200)

            assertNotNull("$read: loadSession ignored its per-call deadline", outcome)
            assertTrue(
                "$read: a stalled read must surface as 'could not reach DossierMD', got $outcome",
                outcome is Exception && OfflinePolicy.isUnreachable(outcome),
            )
        }
    }

    @Test fun aSessionThatAnswersLoadsExactlyAsWithoutADeadline() {
        repo.rebindApi(sessionReads(stalled = null))

        val session = loadWithin(backstopMs = 5_000, callDeadlineMs = 1_000) as Session

        assertEquals(FAMILY_ID, session.activeFamilyId)
        assertEquals("mem-1", session.selfMemberId)
        assertEquals(mapOf("cycle" to true), session.featureFlags)
    }
}
