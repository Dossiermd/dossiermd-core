package com.dossiermd.ui

import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isSelectable
import androidx.compose.ui.test.junit4.ComposeContentTestRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo

/**
 * Press the add editor's confirm button. Its label is the kind vocabulary's [RegimenVocabulary.add]
 * ("Add medication" / "Add supplement"), the same text as the dialog title, so the button is the
 * clickable node carrying it. Replaces the old "Save medication" label, which no longer exists.
 */
internal fun ComposeContentTestRule.clickRegimenAdd(kind: String = "medication") {
    onNode(hasText(regimenVocabulary(kind).add) and hasClickAction()).performClick()
}

/** Answer the dose with "Dose not known" (or take that back): a new item can't be added without one. */
internal fun ComposeContentTestRule.toggleDoseNotKnown() {
    onNodeWithContentDescription(DOSE_NOT_KNOWN).performScrollTo().performClick()
}

internal fun ComposeContentTestRule.pickDoseUnit(unit: String) {
    onNode(hasText(unit, substring = false) and isSelectable()).performScrollTo().performClick()
}
