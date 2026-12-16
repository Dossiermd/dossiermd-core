package com.dossiermd.ui

import com.dossiermd.data.JournalEntryOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.ServerPinConfirmationRequiredException
import com.dossiermd.data.StepUpPasskeys
import com.dossiermd.data.VAULT_UNLOCK_FAILED
import com.dossiermd.data.VaultUnlockFailedException
import com.dossiermd.data.VoiceApplyRequest
import com.dossiermd.security.VaultCustody
import com.google.gson.Gson
import com.google.gson.JsonParser
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import retrofit2.HttpException
import retrofit2.Response

/**
 * The client halves of the 2026-12 security review that live in the UI layer: a zero-knowledge
 * account's password-confirmed forms send nothing, a sign-in step whose keys were refused or could
 * not be unlocked says so, and a dictated journal note is sealed exactly as a typed one.
 * TWIN: iOS — the same rules and the same strings.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class ZeroKnowledgeClientTest {
    private val zeroKnowledgeCopy = "This isn't available in the app yet. Use the DossierMD web app to do this."
    private val userId = "00000000-0000-4000-8000-000000000011"
    private val familyId = "11111111-2222-4333-8444-555555555555"

    @After fun reset() {
        VaultCustody.clearAll()
        VaultCustody.resetPinsForTest()
    }

    // --- 3. the one re-auth helper behind the eight password-confirmed forms --------------------

    @Test fun aZeroKnowledgeAccountsPasswordConfirmedFormSendsNothing() = runBlocking {
        assertEquals(zeroKnowledgeCopy, ZERO_KNOWLEDGE_UNAVAILABLE)
        val fake = FakeApi()
        try {
            val state = ReauthPasskeyState(fake.service(), StepUpPasskeys { """{"id":"credential","type":"public-key"}""" })
            var sends = 0

            // A legacy account keeps today's behaviour: the form's call runs.
            state.send(familyId) { sends++ }
            assertEquals(1, sends)

            state.zeroKnowledge = true
            state.knownUpFront = true // even with a passkey on the account: the form still carries the password
            try {
                state.send(familyId) { sends++ }
                fail("a zero-knowledge account's password-confirmed form was sent")
            } catch (refusal: ReauthPasskeyRefusal) {
                assertEquals(zeroKnowledgeCopy, refusal.message)
                // Every form shows a refusal's own sentence.
                assertEquals(zeroKnowledgeCopy, reauthRefusalMessage(refusal))
                assertEquals(zeroKnowledgeCopy, friendlyWriteError(refusal, "fallback"))
            }
            assertEquals("the form's call ran", 1, sends)
            assertTrue("nothing may be sent, not even the passkey ceremony: ${fake.requests}", fake.requests.isEmpty())
        } finally {
            fake.stop()
        }
    }

    // --- 1 + 7. a sign-in step that could not end in an unlocked vault --------------------------

    @Test fun aRefusedOrLockedSignInStepSaysWhyAndStartsAgain() {
        val unlock = VaultUnlockFailedException()
        assertEquals(VAULT_UNLOCK_FAILED, unlock.message)
        assertNull(unlock.cause)
        // Both used to read "Invalid code. Try again." / "Could not verify that passkey."
        assertEquals(TwofaSignInFailure(VAULT_UNLOCK_FAILED, restart = true), twofaSignInFailure(unlock))
        assertEquals(TwofaSignInFailure(VAULT_UNLOCK_FAILED, restart = true), passkeyFactorFailure(unlock))
        val mismatch = VaultCustody.ServerKeyPinMismatchException()
        assertEquals(TwofaSignInFailure(VaultCustody.PIN_MISMATCH_MESSAGE, restart = true), twofaSignInFailure(mismatch))
        assertEquals(TwofaSignInFailure(VaultCustody.PIN_MISMATCH_MESSAGE, restart = true), passkeyFactorFailure(mismatch))
        val unverified = VaultCustody.ServerKeyUnverifiedException()
        assertEquals(TwofaSignInFailure(VaultCustody.PIN_UNVERIFIED_MESSAGE, restart = true), twofaSignInFailure(unverified))
        val confirm = ServerPinConfirmationRequiredException(
            VaultCustody.ServerPinCheckResult.ConfirmationRequired("https://x.test", "fingerprint", "issuer", null),
        )
        assertTrue(twofaSignInFailure(confirm).restart)
        // A wrong code is still a wrong code.
        val wrongCode = HttpException(Response.error<Any>(401, """{"detail":"invalid code"}""".toResponseBody("application/json".toMediaType())))
        assertEquals(TwofaSignInFailure("Invalid code. Try again."), twofaSignInFailure(wrongCode))
        assertNull(signInKeyFailure(wrongCode))
    }

    // --- 6. a dictated journal note is sealed exactly as a typed one ----------------------------

    private fun me(visibility: String = "private") =
        MemberDto(id = "mem-self", display_name = "Robert", is_self = true, user_id = userId, journal_visibility = visibility)

    @Test fun whoseKeySealsAJournalIsOneRule() {
        val other = MemberDto(id = "mem-child", display_name = "Maya", user_id = null)
        assertEquals(userId, journalSealAuthor(me(), userId))
        assertNull("a journal shared with the family is not sealed", journalSealAuthor(me("family"), userId))
        assertNull("someone else's journal is not sealed under my key", journalSealAuthor(other, userId))
        assertNull(journalSealAuthor(null, userId))

        val roster = listOf(me(), other)
        assertEquals(userId, voiceJournalSealAuthor("mem-self", roster, userId, "mem-self"))
        assertNull(voiceJournalSealAuthor("mem-child", roster, userId, "mem-self"))
        assertNull(voiceJournalSealAuthor("mem-self", listOf(me("family"), other), userId, "mem-self"))
        // A roster that has not resolved: my own row is treated as sealed, so it cannot go in plain.
        assertEquals(userId, voiceJournalSealAuthor("mem-self", emptyList(), userId, "mem-self"))
        assertNull(voiceJournalSealAuthor("mem-child", emptyList(), userId, "mem-self"))
    }

    @Test fun aDictatedPrivateNoteLeavesSealedOrNotAtAll() {
        val day = "2026-11-30"
        val at = "2026-11-30T12:00:00Z"
        val dictated = VoiceApplyRequest(
            kind = "journal", member_id = "mem-self", tz = "UTC", mood = 3,
            journal_tags = listOf("dizzy"), journal_text = "  felt dizzy after lunch  ",
        )

        // No journal key on this device: refused with the journal screen's own sentence.
        try {
            dictated.sealedJournal(familyId, userId, day, at)
            fail("a private note was sent without its key")
        } catch (locked: JournalKeyLockedException) {
            assertEquals("Private diary encryption key is locked — sign in again to save private notes.", locked.message)
            assertEquals(JOURNAL_KEY_LOCKED, locked.message)
        }

        VaultCustody.storeJournalKey(userId, ByteArray(32) { (it + 40).toByte() })
        val sealed = dictated.sealedJournal(familyId, userId, day, at)
        assertNull("the note was sent in plain", sealed.journal_text)
        val wire = Gson().toJson(sealed)
        assertFalse(wire.contains("dizzy after lunch"))
        assertFalse(JsonParser.parseString(wire).asJsonObject.has("journal_text"))
        // The same key and day-bound authenticated data a typed first save of that day uses.
        assertEquals(
            "felt dizzy after lunch",
            VaultCustody.decryptJournalText(userId, day, requireNotNull(sealed.encrypted_text), familyId = familyId),
        )
        assertNull(VaultCustody.decryptJournalText(userId, "2026-12-01", requireNotNull(sealed.encrypted_text), familyId = familyId))
        // The server files it under the day it was sealed for; mood and tags carry no prose.
        assertEquals(at, sealed.occurred_at)
        assertEquals(3, sealed.mood)
        assertEquals(listOf("dizzy"), sealed.journal_tags)
        // A row that carries its own time keeps it.
        assertEquals("2026-11-29T08:00:00Z", dictated.copy(occurred_at = "2026-11-29T08:00:00Z").sealedJournal(familyId, userId, "2026-11-29", at).occurred_at)

        // Not sealed: a shared or someone else's journal (no author), a row with no note, another kind.
        assertSame(dictated, dictated.sealedJournal(familyId, null, day, at))
        val moodOnly = dictated.copy(journal_text = null)
        assertSame(moodOnly, moodOnly.sealedJournal(familyId, userId, day, at))
        val water = VoiceApplyRequest(kind = "water", member_id = "mem-self", value = 250.0, unit = "ml")
        assertSame(water, water.sealedJournal(familyId, userId, day, at))
    }

    /** The server cannot append to sealed prose: a sealed request REPLACES the day's. So the
     *  dictated note leaves with everything the day already holds, or it does not leave. */
    @Test fun aDictatedNoteCarriesTheDaysWholeProseAndNeverReplacesIt() = runBlocking {
        val day = "2026-11-30"
        val at = "2026-11-30T12:00:00Z"
        val entryId = "99999999-2222-4333-8444-555555555555"
        val note = VoiceApplyRequest(kind = "journal", member_id = "mem-self", tz = "UTC", mood = 3, journal_text = " second thought ")
        val water = VoiceApplyRequest(kind = "water", member_id = "mem-self", value = 250.0, unit = "ml")
        var reads = 0

        // No journal key: refused before anything is read or sent.
        try {
            sealDictatedNotes(listOf(note), listOf(userId), listOf(day), familyId, at) { _, _ -> reads++; null }
            fail("a private note was prepared without its key")
        } catch (locked: JournalKeyLockedException) {
            assertEquals(JOURNAL_KEY_LOCKED, locked.message)
        }
        assertEquals(0, reads)

        VaultCustody.storeJournalKey(userId, ByteArray(32) { (it + 40).toByte() })
        // Nothing to seal (a shared journal, another kind): untouched, and no read in front of it.
        val plain = sealDictatedNotes(listOf(water, note), listOf(null, null), listOf(day, day), familyId, at) { _, _ -> reads++; null }
        assertSame(water, plain[0])
        assertSame(note, plain[1])
        assertEquals(0, reads)

        // A day that already holds sealed prose: the request carries all of it, bound to the entry.
        val morning = requireNotNull(VaultCustody.encryptJournalText(userId, day, "morning entry", familyId = familyId, entryId = entryId))
        val existing = JournalEntryOut(id = entryId, member_id = "mem-self", entry_date = day, text = "", encrypted_text = morning, author_user_id = userId)
        val sealed = sealDictatedNotes(
            listOf(water, note, note.copy(journal_text = "third")), listOf(null, userId, userId), listOf(day, day, day), familyId, at,
        ) { member, asked -> reads++; existing.takeIf { member == "mem-self" && asked == day } }
        assertSame(water, sealed[0])
        assertNull(sealed[1].journal_text)
        assertEquals(
            "the dictated note replaced what the day already held",
            "morning entry\n\nsecond thought",
            VaultCustody.decryptJournalText(userId, day, requireNotNull(sealed[1].encrypted_text), familyId = familyId, entryId = entryId),
        )
        // Two notes for one day build on each other (the server applies them in order), on one read.
        assertEquals(
            "morning entry\n\nsecond thought\n\nthird",
            VaultCustody.decryptJournalText(userId, day, requireNotNull(sealed[2].encrypted_text), familyId = familyId, entryId = entryId),
        )
        assertEquals(1, reads)
        assertEquals(3, sealed[1].mood)
        assertEquals(at, sealed[1].occurred_at)

        // A day this device cannot open, or could not read: refused, never replaced.
        val unopenable = existing.copy(
            encrypted_text = VaultCustody.encryptJournalText(userId, "2026-01-01", "x", familyId = familyId, entryId = "aaaaaaaa-2222-4333-8444-555555555555"),
        )
        for (read in listOf<suspend (String, String) -> JournalEntryOut?>({ _, _ -> unopenable }, { _, _ -> throw java.io.IOException("offline") })) {
            try {
                sealDictatedNotes(listOf(note), listOf(userId), listOf(day), familyId, at, dayEntry = read)
                fail("a note was prepared over a day that could not be read")
            } catch (unread: JournalDayUnreadException) {
                assertEquals(VOICE_JOURNAL_DAY_UNREAD, unread.message)
            }
        }
    }
}
