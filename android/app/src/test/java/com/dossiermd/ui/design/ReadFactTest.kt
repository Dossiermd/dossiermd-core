package com.dossiermd.ui.design

import java.io.IOException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The rule, as a test:
 *
 *   A negative clinical claim may only be rendered from a SUCCESSFUL read with sufficient data.
 *   A failed or gated read says "we can't tell you yet", never "there is nothing."
 *
 * `load()` (`ui/Screens.kt:227`) already carries the distinction (`Result<T>?`: null = pending,
 * failure = failed). 203 call sites throw it away with `getOrNull().orEmpty()` or one of its five
 * other spellings (`ReadHonestyRatchetTest`), and the result is the Emergency card telling a
 * paramedic that a child on two inhalers takes nothing. This type exists so a derivation
 * cannot ARRIVE at "none" from a read that never answered.
 */
class ReadFactTest {

    @Test fun `a pending read is not a known absence`() {
        val fact: ReadFact<List<String>> = (null as Result<List<String>>?).readFact()
        assertTrue(fact is ReadFact.Pending)
    }

    @Test fun `a failed read is not a known absence`() {
        val fact = Result.failure<List<String>>(IOException("offline")).readFact()
        assertTrue(fact is ReadFact.Unavailable)
        assertTrue((fact as ReadFact.Unavailable).error is IOException)
    }

    @Test fun `only a successful read yields a value, empty or not`() {
        assertEquals(ReadFact.Known(emptyList<String>()), Result.success(emptyList<String>()).readFact())
        assertEquals(ReadFact.Known(listOf("a")), Result.success(listOf("a")).readFact())
    }

    @Test fun `map cannot manufacture a known value out of an unknown one`() {
        // The shape every derivation takes: "is this list empty?" must stay unanswerable.
        val failed = Result.failure<List<String>>(IOException("boom")).readFact().map { it.isEmpty() }
        assertTrue(failed is ReadFact.Unavailable)
        val pending = (null as Result<List<String>>?).readFact().map { it.isEmpty() }
        assertTrue(pending is ReadFact.Pending)
    }

    @Test fun `a fact derived from several reads is only known when every one of them is`() {
        val ok = Result.success(listOf("a")).readFact()
        val pending = (null as Result<List<String>>?).readFact()
        val failed = Result.failure<List<String>>(IOException("boom")).readFact()
        assertTrue(allKnown(ok, ok) is ReadFact.Known)
        assertTrue(allKnown(ok, pending) is ReadFact.Pending)
        assertTrue(allKnown(ok, failed) is ReadFact.Unavailable)
    }

    @Test fun `a failure outranks a pending read`() {
        // One read failed and another has not answered: the combination can never become Known,
        // so saying "still loading" would be a promise we cannot keep.
        val combined = allKnown(ReadFact.Pending, Result.failure<List<String>>(IOException("boom")).readFact())
        assertTrue(combined is ReadFact.Unavailable)
    }

    @Test fun `a successful empty read beside a failed one is still unknown`() {
        // The literal empty-card shape, spelled out because it is the scenario this type exists
        // for: the records read lands and genuinely holds no allergies, while the medications read
        // fails. Algebraically this is the case above; it is here so the situation is findable by
        // name. What these combinators say is that a claim needing BOTH reads is not known.
        // NOTE: the ICE card itself no longer combines them — each of its sections carries its own
        // ReadFact (`ui/PersonScreen.kt` EmergencySummary), so "no allergies" is still stated and
        // only "no medications" is withheld. Combining is right for ONE claim over two reads; it
        // is wrong for a card that renders the two lists separately.
        val noAllergies = Result.success(emptyList<String>()).readFact()
        val medsFailed = Result.failure<List<String>>(IOException("offline")).readFact()
        assertTrue(allKnown(noAllergies, medsFailed) is ReadFact.Unavailable)
        assertTrue(zipKnown(noAllergies, medsFailed) { a, m -> a + m } is ReadFact.Unavailable)
    }

    @Test fun `the failure that is reported is the one that happened`() {
        // A pending read standing BEFORE the failed one must not swallow its error: the section's
        // diagnostic line ("HTTP 503") is the only thing that tells a reader what went wrong.
        val boom = IOException("boom")
        val combined = allKnown(
            Result.success(listOf("a")).readFact(),
            ReadFact.Pending,
            Result.failure<List<String>>(boom).readFact(),
        )
        assertEquals(boom, (combined as ReadFact.Unavailable).error)
    }

    @Test fun `no reads at all is a known nothing, not an unknown`() {
        // `allKnown()` over an empty argument list is vacuously true, so a caller that gates on a
        // conditionally-empty set of reads gets "go ahead" and never a section stuck on "Checking".
        assertEquals(ReadFact.Known(Unit), allKnown())
    }

    // --- zipKnown: the two-read derivation, with the values handed over ---------------------

    @Test fun `zipKnown derives from two landed reads and never runs otherwise`() {
        val ok = Result.success(listOf("a")).readFact()
        val failed = Result.failure<List<String>>(IOException("boom")).readFact()
        assertEquals(ReadFact.Known(listOf("a", "a")), zipKnown(ok, ok) { x, y -> x + y })

        // The transform must not run at all when an input is missing: it is the code that would
        // produce the false claim, so it may not execute on a guess.
        var ran = false
        assertTrue(zipKnown(ok, failed) { _, _ -> ran = true; "derived" } is ReadFact.Unavailable)
        assertTrue(zipKnown(ReadFact.Pending, ok) { _, _ -> ran = true; "derived" } is ReadFact.Pending)
        assertFalse("the derivation ran over a read that never landed", ran)
    }

    @Test fun `zipKnown obeys the same failure-outranks-pending rule as allKnown`() {
        val boom = IOException("boom")
        val failed = Result.failure<List<String>>(boom).readFact()
        assertEquals(boom, (zipKnown(ReadFact.Pending, failed) { _, _ -> "x" } as ReadFact.Unavailable).error)
        assertEquals(boom, (zipKnown(failed, ReadFact.Pending) { _, _ -> "x" } as ReadFact.Unavailable).error)
    }

    // --- orThrow: the gated unwrap, which must be loud rather than empty ---------------------

    @Test fun `orThrow returns a landed value and refuses an ungated one`() {
        assertEquals(listOf("a"), Result.success(listOf("a")).readFact().orThrow())

        // The whole point: unwrapping a read that never landed must CRASH, never yield empty.
        // A crash is caught in development; a false "none recorded" is read by a paramedic.
        val pending = assertThrows(IllegalStateException::class.java) { ReadFact.Pending.orThrow() }
        assertTrue(pending.message!!.contains("allKnown"))

        val boom = IOException("offline")
        val failed = assertThrows(IllegalStateException::class.java) {
            Result.failure<List<String>>(boom).readFact().orThrow()
        }
        // The original cause is carried, so a crash report names the read that actually failed.
        assertEquals(boom, failed.cause)
    }
}
