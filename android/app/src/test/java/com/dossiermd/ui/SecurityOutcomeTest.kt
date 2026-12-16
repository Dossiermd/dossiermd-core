package com.dossiermd.ui

import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

/**
 * What a failed recovery-phrase reissue says.
 *
 * The server voids the old phrase and commits BEFORE it answers with the only copy of the new one,
 * so a lost answer — no network, a timeout, a 5xx, an appliance's HTML 403 — may have left the user
 * with no working phrase. "Check your password" there sent them away still trusting the old one.
 *
 * Twin of iOS `DossierMDTests/WriteSiteOutcomeTests.swift` (the reissue cases) and the web
 * `SecurityCards.tsx` RecoveryPhraseCard: same strings, same cases.
 */
class SecurityOutcomeTest {
    private fun json(code: Int, detail: String = "refused") = HttpException(
        Response.error<Any>(code, """{"detail":"$detail"}""".toResponseBody("application/json".toMediaType())),
    )

    private fun html(code: Int) = HttpException(
        Response.error<Any>(code, "<html><body>Sign in to this network</body></html>".toResponseBody("text/html".toMediaType())),
    )

    @Test fun recentAuthRefusalsAreNotSessionRejections() {
        for (status in listOf(400,428,429,503)) assertFalse(com.dossiermd.data.offline.OfflinePolicy.isApiRejection(json(status)))
        for (status in listOf(401,403)) assertTrue(com.dossiermd.data.offline.OfflinePolicy.isApiRejection(json(status)))
        assertFalse(com.dossiermd.data.offline.OfflinePolicy.isApiRejection(html(403)))
    }

    private val lost: List<Throwable> = listOf(
        java.net.SocketTimeoutException("timeout"),
        java.io.IOException("unexpected end of stream"),
        json(500),
        json(502),
        html(403),
    )

    @Test fun aLostReissueAnswerSaysTheOldPhraseMayBeDead() {
        assertTrue(REISSUE_UNCONFIRMED_NOTICE.contains("previous recovery phrase may no longer work"))
        assertTrue(REISSUE_UNCONFIRMED_NOTICE.contains("“Check your recovery phrase”"))
        assertFalse(REISSUE_UNCONFIRMED_NOTICE.contains("check your password"))
        for (e in lost) {
            assertTrue("$e must count as unknown", outcomeUnknown(e))
            assertEquals("$e", setOf("fam-1"), reissueUnconfirmed(emptySet(), "fam-1", e))
            assertNull("$e is not a refusal", reissueFailureMessage(e))
        }
    }

    /** The iOS text, verbatim — the three clients say the same thing. */
    @Test fun theNoticeIsTheIosText() {
        assertEquals(
            "We couldn't confirm the reissue. Your previous recovery phrase may no longer work — " +
                "verify it with “Check your recovery phrase” on the Security page. If it doesn't " +
                "work, reissue again to get a new one.",
            REISSUE_UNCONFIRMED_NOTICE,
        )
    }

    @Test fun aRefusedReissueStillSaysWhy() {
        val refused = json(403, "invalid password")
        assertFalse(outcomeUnknown(refused))
        assertEquals("Couldn't reissue — check your password.", reissueFailureMessage(refused))
        assertEquals("Too many attempts. Try again in 1 minute.", reissueFailureMessage(json(429)))
        assertEquals(emptySet<String>(), reissueUnconfirmed(emptySet(), "fam-1", refused))
    }

    /** A success removes the unit that landed. */
    @Test fun aSuccessRemovesTheUnit() {
        assertEquals(emptySet<String>(), reissueUnconfirmed(setOf("fam-1"), "fam-1", null))
    }

    /**
     * A retry refused with a mistyped password (or a 429) is only the RETRY being refused.
     * Replacing the notice with "check your password" had the user cancel believing nothing
     * changed, while the old phrase was already void. Twin of iOS
     * `testALostReissueStaysSaidUntilAReissueForThatUnitLands`.
     */
    @Test fun aLostReissueStaysSaidUntilAReissueForThatUnitLands() {
        var unconfirmed = reissueUnconfirmed(emptySet(), "fam-1", java.net.SocketTimeoutException("timeout"))
        unconfirmed = reissueUnconfirmed(unconfirmed, "fam-1", json(403, "invalid password"))
        assertEquals(setOf("fam-1"), unconfirmed)
        unconfirmed = reissueUnconfirmed(unconfirmed, "fam-1", json(429))
        assertEquals(setOf("fam-1"), unconfirmed)
        // Another unit's reissue landing says nothing about this unit's phrase.
        unconfirmed = reissueUnconfirmed(unconfirmed, "fam-2", null)
        assertEquals(setOf("fam-1"), unconfirmed)
        unconfirmed = reissueUnconfirmed(unconfirmed, "fam-1", null)
        assertEquals(emptySet<String>(), unconfirmed)
    }
}
