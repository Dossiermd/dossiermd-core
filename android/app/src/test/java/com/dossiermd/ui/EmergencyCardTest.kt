package com.dossiermd.ui

import com.dossiermd.data.RecordOut
import com.dossiermd.data.SupplementOut
import com.dossiermd.ui.design.ReadFact
import java.io.IOException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The Emergency (ICE) card is the one surface in this app designed to be read by someone who
 * cannot ask the patient. A persona's 8-year-old, on two inhalers and an adrenaline
 * auto-injector, had it say "Current medications: None recorded" -- on screen and in the text a
 * parent hands a paramedic.
 *
 * Two rules, and they pull in opposite directions, which is why they are both pinned here:
 *   1. "We could not read this" and "there is none of this" must never render the same way.
 *   2. A section that WAS read is still shown. Gating the whole card on one read trades a false
 *      assertion for a withheld fact, and on this card the withheld fact can be the auto-injector.
 */
class EmergencyCardTest {

    private fun record(type: String, title: String, body: String? = null, ended: String? = null) =
        RecordOut(
            id = "r-$title",
            member_id = "m1",
            record_type = type,
            title = title,
            body = body,
            ended_on = ended,
        )

    private fun med(name: String, active: Boolean = true, complete: Boolean = false) =
        SupplementOut(
            id = "s-$name",
            member_id = "m1",
            name = name,
            active = active,
            course_complete = complete,
            frequency = "daily",
        )

    /** The body of one section of the shared payload, so an assertion cannot drift onto another. */
    private fun section(text: String, title: String) =
        text.substringAfter("$title:\n")
            .lineSequence()
            .takeWhile { it.startsWith("  ") }
            .joinToString("\n")

    @Test fun `a failed medications read is never reported as no medications`() {
        val summary = emergencySummary(
            records = Result.success(listOf(record("allergy", "Peanuts"))),
            medications = Result.failure(IOException("offline")),
        )
        assertTrue(
            "a failed read may not become a Known list",
            summary.medications is ReadFact.Unavailable,
        )
    }

    @Test fun `a read that DID land is still shown when its sibling failed`() {
        // The whole point of per-section state: the allergy that was read is the one that matters.
        val summary = emergencySummary(
            records = Result.success(listOf(record("allergy", "Peanuts"))),
            medications = Result.failure(IOException("offline")),
        )
        assertEquals(listOf("Peanuts"), (summary.allergies as ReadFact.Known).value)
        assertTrue("a partial card is still worth sharing", summary.anyKnown)
    }

    @Test fun `a pending read is never reported as no medications`() {
        val summary = emergencySummary(records = null, medications = null)
        assertTrue(summary.allergies is ReadFact.Pending)
        assertTrue(summary.conditions is ReadFact.Pending)
        assertTrue(summary.medications is ReadFact.Pending)
        assertFalse("nothing has landed, so there is nothing to share", summary.anyKnown)
    }

    @Test fun `a successful empty read is still allowed to say none recorded`() {
        // The fix is a distinction, not a deletion.
        val summary = emergencySummary(Result.success(emptyList()), Result.success(emptyList()))
        assertEquals(
            EmergencySummary(
                ReadFact.Known(emptyList()),
                ReadFact.Known(emptyList()),
                ReadFact.Known(emptyList()),
            ),
            summary,
        )
    }

    @Test fun `the shared text says when private entries were left out`() {
        val summary = emergencySummary(Result.success(emptyList()), Result.success(emptyList()))
        assertFalse(emergencyShareText("Leo Whitaker", 2018, null, summary).contains(PRIVATE_OMITTED_MESSAGE))
        assertTrue(emergencyShareText("Leo Whitaker", 2018, null, summary, privateLeftOut = true).contains(PRIVATE_OMITTED_MESSAGE))
    }

    @Test fun `the shared text refuses to assert an absence it could not verify`() {
        val text = emergencyShareText(
            memberName = "Leo Whitaker",
            birthYear = 2018,
            bloodType = null,
            summary = emergencySummary(
                Result.success(emptyList()),
                Result.failure(IOException("offline")),
            ),
        )
        val meds = section(text, "Current medications")
        assertFalse(
            "the paramedic payload must not say 'none recorded' on a guess",
            meds.lowercase().contains("none recorded"),
        )
        assertTrue(meds.contains(EMERGENCY_UNREADABLE))
        // ...while the section that DID land still states its verified absence.
        assertTrue(section(text, "Allergies").contains("none recorded in DossierMD"))
        assertTrue("it must still identify the patient", text.contains("Leo Whitaker"))
    }

    @Test fun `the shared text carries the provenance caveat web has had all along`() {
        val text = emergencyShareText(
            "Leo Whitaker",
            2018,
            "O+",
            emergencySummary(Result.success(emptyList()), Result.success(emptyList())),
        )
        assertTrue(text.contains("verify anything critical"))
    }

    @Test fun `active conditions reach the card, as they do on web`() {
        val summary = emergencySummary(
            Result.success(
                listOf(
                    record("condition", "Asthma"),
                    record("condition", "Glue ear", ended = "2024-01-01"),
                ),
            ),
            Result.success(emptyList()),
        )
        assertEquals(listOf("Asthma"), (summary.conditions as ReadFact.Known).value)
    }

    @Test fun `an allergy's treatment text is named, not dropped`() {
        val summary = emergencySummary(
            Result.success(
                listOf(record("allergy", "Peanuts", body = "Carries adrenaline auto-injector.")),
            ),
            Result.success(emptyList()),
        )
        assertTrue(
            (summary.allergies as ReadFact.Known).value.single()
                .contains("adrenaline auto-injector"),
        )
    }

    @Test fun `a finished course is not a current medication`() {
        val summary = emergencySummary(
            Result.success(emptyList()),
            Result.success(listOf(med("Amoxicillin", complete = true), med("Salbutamol"))),
        )
        val meds = (summary.medications as ReadFact.Known).value
        assertEquals(1, meds.size)
        assertTrue(meds.single().startsWith("Salbutamol"))
    }
}
