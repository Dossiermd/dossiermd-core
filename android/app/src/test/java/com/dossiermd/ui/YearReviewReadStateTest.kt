package com.dossiermd.ui

import com.dossiermd.ui.design.ReadFact
import com.dossiermd.ui.design.readFact
import java.io.IOException
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * "Year in review shows six zeros and says there isn't enough data, while Data quality says I
 * have 735 measurements".
 *
 * The loading gate was `workouts == null || episodes == null || events == null || sleep == null`.
 * A Result.failure is NON-null, so a failed read walked straight past it into six
 * `.getOrNull().orEmpty()` derivations and was typeset as 0. The gate did not cover assessments
 * or supplements at all, so those two could still be pending while the page was drawn.
 *
 * A year summarised as nothing is the single most demoralising thing this app can say, and it
 * must never be said on a guess.
 *
 * The gate takes [ReadFact]s rather than the raw `Result<T>?`s the screen holds, because
 * `vararg states: Result<*>?` does not compile — `Result` is a value class and that is a
 * "Prohibited vararg parameter type" (see `allKnown` in `ui/design/ReadFact.kt`).
 */
class YearReviewReadStateTest {

    private val ok: ReadFact<List<String>> = Result.success(emptyList<String>()).readFact()

    @Test fun `a failed read is never summarised as a year of zeros`() {
        val failed = Result.failure<List<String>>(IOException("offline")).readFact()
        assertTrue(yearReviewReadState(ok, ok, ok, ok, ok, failed) is ReadFact.Unavailable)
    }

    @Test fun `every one of the six reads is part of the gate`() {
        // assessments and supplements were outside the old gate entirely.
        for (i in 0 until 6) {
            val states = Array<ReadFact<*>>(6) { ok }.also { it[i] = ReadFact.Pending }
            assertTrue("read #$i was not gated", yearReviewReadState(*states) is ReadFact.Pending)
        }
    }

    @Test fun `a genuinely empty year is still allowed to say so`() {
        assertTrue(yearReviewReadState(ok, ok, ok, ok, ok, ok) is ReadFact.Known)
    }
}
