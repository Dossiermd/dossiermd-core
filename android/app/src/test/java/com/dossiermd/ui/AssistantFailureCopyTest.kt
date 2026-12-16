package com.dossiermd.ui

import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.AssistantStreamEvent
import com.dossiermd.data.AssistantCitation
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response
import java.net.SocketTimeoutException

/**
 * The assistant used to answer every failure — offline, a genuine server error, or the AI
 * usage cap (429 from `ai_rate_limit`) — with the same "Something went wrong, try again" plus a
 * Retry button, which invites a rate-limited user to retry straight back into the same limit and
 * never tells an offline user their question is still safe on-device.
 *
 * The "Share" action used to drop every citation and the "Not medical advice" disclaimer.
 *
 * Pure-function coverage (no compose/network harness) for the mapping in `AssistantScreen.kt`;
 * the UI wiring (Retry button withheld for a capped turn) is `turn.capped` there.
 */
class AssistantFailureCopyTest {
    private fun http(code: Int) =
        HttpException(Response.error<Any>(code, "".toResponseBody("text/plain".toMediaType())))

    @Test fun `conversation JSON refusals never reject the session or change deadlines`() {
        for (status in listOf(404, 409)) {
            val error = HttpException(Response.error<Any>(status,
                "{\"detail\":\"conversation not found\"}".toResponseBody("application/json".toMediaType())))
            assertFalse(OfflinePolicy.isSessionRejected(error))
            assertFalse(OfflinePolicy.isApiRejection(error))
        }
        for (status in listOf(401, 403)) {
            val error = HttpException(Response.error<Any>(status,
                "{\"detail\":\"denied\"}".toResponseBody("application/json".toMediaType())))
            assertTrue(OfflinePolicy.isSessionRejected(error))
            assertTrue(OfflinePolicy.isApiRejection(error))
        }
        assertEquals(4_000L, OfflinePolicy.SESSION_DEADLINE_MS)
        assertEquals(20_000L, OfflinePolicy.READ_DEADLINE_MS)
    }

    @Test fun `only an explicit stream code clears conversation history`() {
        val message = "This conversation is no longer available. Start a new conversation."
        val unavailable = assistantStreamFailure(AssistantStreamEvent(type = "error", code = "conversation_unavailable", message = message))
        assertTrue(assistantConversationUnavailable(unavailable))
        assertEquals(message, assistantFailureMessage(unavailable, false))
        assertFalse(OfflinePolicy.isSessionRejected(unavailable))
        assertFalse(OfflinePolicy.isApiRejection(unavailable))
        assertFalse(assistantConversationUnavailable(assistantStreamFailure(AssistantStreamEvent(type = "error", message = message))))
        assertFalse(assistantConversationUnavailable(SocketTimeoutException()))
        assertFalse(assistantConversationUnavailable(http(429)))
    }

    // --- Failure copy ---------------------------------------------------------------

    @Test fun `a transport failure reads as offline, not a generic error`() {
        val msg = assistantFailureMessage(SocketTimeoutException(), capped = false)
        assertEquals("You're offline — your question is still here.", msg)
    }

    @Test fun `a 429 is recognised as the usage cap`() {
        assertTrue(assistantIsRateLimited(http(429)))
        assertFalse(assistantIsRateLimited(http(500)))
        assertFalse(assistantIsRateLimited(RuntimeException("stream error")))
    }

    @Test fun `the usage cap gets its own honest copy, not the generic retry invite`() {
        val msg = assistantFailureMessage(http(429), capped = true)
        assertEquals(ASSISTANT_RATE_LIMIT_MESSAGE, msg)
        assertFalse("the cap message must not read like the generic failure", msg.contains("Something went wrong"))
    }

    @Test fun `a genuine server error keeps today's generic copy`() {
        val msg = assistantFailureMessage(http(500), capped = false)
        assertEquals("Something went wrong answering that. Please try again.", msg)
    }

    // --- Shared conversation carries citations + the disclaimer ----------------------

    @Test fun `sharing a conversation includes citations and the not-medical-advice disclaimer`() {
        val turns = listOf(
            ChatTurn("user", "What was my last HbA1c?"),
            ChatTurn(
                "assistant",
                "Your last HbA1c was 6.4%.",
                citations = listOf(AssistantCitation("Lab report · 14 Aug 2026", "document", "doc-1")),
            ),
        )
        val text = assistantShareText(turns)
        assertTrue(text.contains("What was my last HbA1c?"))
        assertTrue(text.contains("Your last HbA1c was 6.4%."))
        assertTrue("citation dropped from the shared text", text.contains("Lab report · 14 Aug 2026"))
        assertTrue("disclaimer dropped from the shared text", text.contains(ASSISTANT_DISCLAIMER))
    }

    @Test fun `sharing a conversation with no citations still carries the disclaimer`() {
        val text = assistantShareText(listOf(ChatTurn("assistant", "I couldn't find that in your records.")))
        assertTrue(text.contains(ASSISTANT_DISCLAIMER))
    }
}
