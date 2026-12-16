package com.dossiermd.ui

import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.ComposeContentTestRule
import androidx.compose.ui.test.performClick

/**
 * Press the add editor's confirm button. Its label is the kind vocabulary's [RegimenVocabulary.add]
 * ("Add medication" / "Add supplement"), the same text as the dialog title, so the button is the
 * clickable node carrying it. Replaces the old "Save medication" label, which no longer exists.
 */
internal fun ComposeContentTestRule.clickRegimenAdd(kind: String = "medication") {
    onNode(hasText(regimenVocabulary(kind).add) and hasClickAction()).performClick()
}
