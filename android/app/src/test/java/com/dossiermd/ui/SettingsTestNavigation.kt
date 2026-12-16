package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.ComposeContentTestRule

/** Start at the real Settings index and follow its visible row, just as a user does. */
internal fun ComposeContentTestRule.openSettingsSection(id: String) {
    val section = requireNotNull(settingsSectionForArg(id)) { "Unknown Settings section: $id" }
    val row = hasText(section.label) and hasClickAction()
    waitUntil(20_000) { onAllNodes(row).fetchSemanticsNodes().size == 1 }
    // Index rows live in ScreenColumn's scrollable body; the destination heading does not.
    onNode(row).performScrollTo().assertIsDisplayed().performClick()
    val heading = hasText(section.label) and SemanticsMatcher.keyIsDefined(SemanticsProperties.Heading)
    waitUntil(20_000) { onAllNodes(heading).fetchSemanticsNodes().size == 1 }
    onNode(heading).assertIsDisplayed()
    onNodeWithContentDescription("Back to settings").assertExists()
}
