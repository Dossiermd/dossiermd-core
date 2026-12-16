package com.dossiermd.ui

import com.dossiermd.data.IntakeCatalogOut
import com.dossiermd.data.IntakeConcept
import com.dossiermd.data.IntakeField
import com.dossiermd.data.IntakeGroup
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The dirty check behind the intake wizard's discard confirmation.
 *
 * The wizard is the app's longest form — conditions by body system, every medication, allergy,
 * procedure, family history, immunisation, plus scored screeners across nine steps — and it
 * submits ONE payload at the end, so there is no partial save to fall back on. It used to close
 * on a single edge-swipe (a raw `Dialog` leaves `dismissOnBackPress` true) or on a mistimed tap of
 * the ✕, losing everything with no warning, while the footer's own button labelled "Back" meant
 * "previous step".
 *
 * `hasAnyAnswer()` is what decides whether closing asks. It is an enumerated predicate over the
 * state holder's own collections, which is the shape that rotted on the regimen edit form (a
 * later-added control was simply not in the list), so it is pinned per collection here: add a
 * field to `IntakeState` and one of these cases should make you add it to `hasAnyAnswer` too.
 */
class IntakeDraftGuardTest {

    private fun catalog() = IntakeCatalogOut(
        version = 1,
        groups = listOf(
            IntakeGroup(
                key = "basics", label = "Basics", kind = "fields",
                questions = listOf(IntakeField(id = "sex", group = "basics", kind = "text", label = "Sex")),
            ),
            IntakeGroup(key = "conditions", label = "Conditions", kind = "conditions"),
            IntakeGroup(
                key = "meds", label = "Medications", kind = "list",
                entry_fields = listOf(IntakeField(id = "name", group = "meds", kind = "text", label = "Name")),
            ),
        ),
    )

    private fun state() = IntakeState(catalog(), listOf("phq9"))

    @Test fun anUntouchedWizardIsNotDirty() = assertFalse(state().hasAnyAnswer())

    @Test fun aBlankFieldValueIsStillNotDirty() {
        val s = state()
        // Focusing a field and typing nothing must not trigger "discard your answers?".
        s.fieldValues["basics::sex"] = ""
        assertFalse(s.hasAnyAnswer())
    }

    @Test fun aTypedFieldIsDirty() {
        val s = state()
        s.fieldValues["basics::sex"] = "female"
        assertTrue(s.hasAnyAnswer())
    }

    @Test fun aCheckedConditionIsDirty() {
        val s = state()
        s.conditionSel["Asthma"] = IntakeConcept(label = "Asthma")
        assertTrue(s.hasAnyAnswer())
    }

    @Test fun afreeTextConditionIsDirty() {
        val s = state()
        s.otherConditions += "Long COVID"
        assertTrue(s.hasAnyAnswer())
    }

    @Test fun aScreenerAnswerIsDirty() {
        val s = state()
        s.screenerAnswers.getValue("phq9")["q1"] = 2
        assertTrue(s.hasAnyAnswer())
    }
}
