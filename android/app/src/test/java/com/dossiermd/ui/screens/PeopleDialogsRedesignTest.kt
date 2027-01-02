package com.dossiermd.ui.screens

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.performClick
import com.dossiermd.ui.performScrollTo
import com.dossiermd.data.FamilyMemberCreate
import com.dossiermd.data.MemberDto
import com.dossiermd.data.NewMemberRelationship
import com.dossiermd.data.RelationshipCreate
import com.dossiermd.ui.*
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PeopleDialogsRedesignTest {
    @get:Rule val compose = createComposeRule()
    private val robert = MemberDto("robert", "Robert Ellison", sex = "male", birth_year = 1958)
    private val iris = MemberDto("iris", "Iris Ellison", sex = "female", birth_year = 1961)
    private val prefs get() = RuntimeEnvironment.getApplication().getSharedPreferences("dossiermd_ui", 0)
    @Before fun setup() { prefs.edit().clear().putBoolean("managed_person_ack", true).commit() }
    @After fun teardown() { prefs.edit().clear().commit() }

    private fun selectRelation(label: String) {
        // Not onNodeWithText("Relation"): the SectionCard title wrapping this field is now
        // ALSO announced as "Relation" in natural case (Common.kt SectionLabel a11y fix), so a
        // bare text match is ambiguous between the heading and the picker. The picker's own
        // overlay carries a unique content description (SearchablePicker.kt), the same
        // convention every other picker field in this suite is already targeted by.
        compose.onNodeWithContentDescription("Relation picker").performClick() // semantic click: a touch press left an indication racing the capture
        compose.onNodeWithText(label).performClick()
        // relationshipPreview: possessive copy once a relationship is chosen.
        compose.awaitText("will be added as Robert Ellison's ${label.lowercase()}")
    }
    private fun enterBirthYear(year: Int) {
        // The precision chips have their own horizontal scroll parent. Bring the date
        // field into the outer vertical viewport first, then select its adjacent chip.
        compose.onAllNodesWithText("Date of birth").onLast().performScrollTo()
        compose.onNodeWithText("Year only").performScrollTo().assertIsDisplayed().performClick()
        compose.onNodeWithText("Year of birth").performScrollTo().performTouchInput { click() }
        compose.onNode(hasScrollToIndexAction()).performScrollToIndex(LocalDate.now().year - year)
        compose.onNodeWithText(year.toString()).performClick()
    }

    @Test fun relationFirstAddPreservesHalfSiblingPayload() {
        var saved: FamilyMemberCreate? = null
        compose.renderScreen {
            AddMemberDialog(listOf(robert), robert.id, {}, { body -> saved = body })
        }
        selectRelation("Sister")
        compose.onNodeWithText("Full name").performTextReplacement("Iris Ellison")
        enterBirthYear(1961)
        compose.onAllNodes(isToggleable()).onFirst().performScrollTo().performClick()
        // Return to the relationship-led top before recording the real populated editor.
        compose.onNodeWithContentDescription("Relation picker").performScrollTo()
        compose.waitForIdle()
        compose.captureDialog("person-add-redesign")
        compose.onNodeWithText("Add Iris").assertIsEnabled().performClick()
        Assert.assertEquals("female", saved?.sex)
        Assert.assertEquals(1961, saved?.birth_year)
        Assert.assertNull(saved?.birth_date)
        // ONE POST /members carries the relationship; no second edge request.
        Assert.assertEquals(NewMemberRelationship("robert", "sibling", new_is_parent = true,
            link_shared_parents = false, half = true, biological = true), saved?.relationship)
    }

    @Test fun darkParentAddKeepsParentToChildDirection() {
        var edge: NewMemberRelationship? = null
        compose.renderScreen(theme = ThemeMode.DARK) {
            AddMemberDialog(listOf(robert), robert.id, {}, { body -> edge = body.relationship })
        }
        selectRelation("Father")
        compose.onNodeWithText("Full name").performTextReplacement("Arthur Ellison")
        enterBirthYear(1930)
        compose.onNodeWithContentDescription("Relation picker").performScrollTo()
        compose.waitForIdle()
        compose.captureDialog("person-add-redesign-dark")
        compose.onNodeWithText("Add Arthur").performClick()
        Assert.assertEquals("robert", edge?.other_member_id)
        Assert.assertEquals(true, edge?.new_is_parent)
        Assert.assertEquals("parent", edge?.relation_type)
    }

    @OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)
    @Test fun enlargedConsentCheckboxRemainsReachableAndControlsSave() {
        prefs.edit().putBoolean("managed_person_ack", false).commit()
        var saved = false
        compose.renderScreen(fontScale = 2f) {
            // The relation/year taps' framework ripples finish on a racing clock; this capture is of the
            // settled form, so ripples are off here (precedent: ReportsFinalDialogTest).
            androidx.compose.runtime.CompositionLocalProvider(androidx.compose.material3.LocalRippleConfiguration provides null) {
                AddMemberDialog(listOf(robert), robert.id, {}, { _ -> saved = true })
            }
        }
        Assert.assertTrue("The dialog window must actually render enlarged text",
            compose.onNodeWithText("Add a person").fetchSemanticsNode().boundsInRoot.height > 30f)
        selectRelation("Father")
        compose.onNodeWithText("Full name").performScrollTo().performTextReplacement("Arthur Ellison")
        enterBirthYear(1930)
        compose.onNodeWithText("Add Arthur").assertIsNotEnabled()
        val consent = compose.onAllNodes(isToggleable()).onLast()
        consent.assertIsOff().assert(SemanticsMatcher.expectValue(
            androidx.compose.ui.semantics.SemanticsProperties.Role, androidx.compose.ui.semantics.Role.Checkbox))
        consent.performScrollTo().assertIsDisplayed().performClick()
        compose.onNodeWithText("Add Arthur").assertIsEnabled()
        compose.onNodeWithText("I'm recording health information about another person.", substring = true)
            .performScrollTo().assertIsDisplayed()
        compose.waitForIdle()
        compose.captureDialog("person-add-consent-redesign-large-text")
        compose.onNodeWithContentDescription("Relation picker").performScrollTo()
        compose.waitForIdle()
        compose.captureDialog("person-add-redesign-large-text")
        compose.onNodeWithText("Add Arthur").performClick()
        Assert.assertTrue(saved)
        Assert.assertTrue(prefs.getBoolean("managed_person_ack", false))
    }

    /**
     * Removing a person is no longer a row inside the editor: it is a Manage-sheet action behind
     * a ConfirmDialog, gated on owner/admin the way the server gates it — the in-dialog row was
     * offered to any editor. The editor itself keeps the newly-deceased cause capture.
     */
    @Test fun editPreservesNewlyDeceasedCauseAndOffersNoDeleteRow() {
        var saved: FamilyMemberCreate? = null
        compose.renderScreen {
            EditMemberDialog(iris, {}, { saved = it })
        }
        compose.onAllNodes(isToggleable()).onFirst().performScrollTo().performClick()
        compose.onNodeWithText("Cause of death (optional)").performScrollTo().performTextReplacement("Recorded family history")
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals(true, saved?.is_deceased)
        Assert.assertEquals("Recorded family history", saved?.cause_of_death)
        Assert.assertEquals(true, saved?.cause_of_death_hereditary)
        compose.onNodeWithText("Delete person").assertDoesNotExist()
        compose.onNodeWithText("Tap again to delete").assertDoesNotExist()
    }

    @Test fun relationshipFormPreservesParentEdgeAndSelfDeletionIsHidden() {
        var edge: RelationshipCreate? = null
        compose.renderScreen {
            AddRelationshipDialog(robert.id, listOf(robert, iris), {}, { edge = it })
        }
        compose.captureDialog("person-relationship-redesign")
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals("iris", edge?.from_member_id)
        Assert.assertEquals("robert", edge?.to_member_id)
        Assert.assertEquals("parent", edge?.relation_type)
    }

    @Test fun selfEditExposesNoDeleteAffordance() {
        compose.renderScreen { EditMemberDialog(robert.copy(is_self = true), {}, {}) }
        compose.onNodeWithText("Delete person").assertDoesNotExist()
    }

    /** No first-option default — Save waits for a deliberate choice, and "No relationship
     *  recorded" saves the person with no edge in the same single request. */
    @Test fun relationshipStartsUnselectedAndNoEdgeIsDeliberate() {
        var saved: FamilyMemberCreate? = null
        compose.renderScreen { AddMemberDialog(listOf(robert), robert.id, {}, { body -> saved = body }) }
        compose.onNodeWithText(RELATIONSHIP_PLACEHOLDER).assertExists()
        compose.onNodeWithText("Full name").performTextReplacement("Arthur Ellison")
        enterBirthYear(1930)
        compose.onNodeWithText("Male", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Add Arthur").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Relation picker").performScrollTo()
        compose.onNodeWithContentDescription("Relation picker").performTouchInput { click() }
        compose.onNodeWithText("Search").performTextInput("No rel")
        compose.onNodeWithText("No relationship recorded").performClick()
        compose.awaitText("Arthur Ellison will be added with no relationship recorded")
        compose.onNodeWithText("Add Arthur").assertIsEnabled().performClick()
        Assert.assertEquals("Arthur Ellison", saved?.display_name)
        Assert.assertNull(saved?.relationship)
    }

    /** An unknown birth is an explicit choice that saves no date or year (web parity). */
    @Test fun unknownBirthSavesNoInventedDate() {
        var saved: FamilyMemberCreate? = null
        compose.renderScreen { AddMemberDialog(listOf(robert), robert.id, {}, { body -> saved = body }) }
        selectRelation("Mother")
        compose.onNodeWithText("Full name").performTextReplacement("Rose Ellison")
        compose.onNodeWithText("Add Rose").assertIsNotEnabled()
        compose.onAllNodesWithText("Unknown").onFirst().performScrollTo().performClick()
        compose.onNodeWithText(BIRTH_UNKNOWN_NOTE).assertExists()
        compose.onNodeWithText("Add Rose").assertIsEnabled().performClick()
        Assert.assertNull(saved?.birth_date)
        Assert.assertNull(saved?.birth_year)
        Assert.assertEquals("female", saved?.sex)
        Assert.assertEquals("parent", saved?.relationship?.relation_type)
    }

    /** Review: without a caller anchor a direct relationship is not savable until an anchor
     *  is chosen; "No relationship recorded" needs none. */
    @Test fun withoutACallerAnchorADirectRelationNeedsAChosenAnchor() {
        var saved: FamilyMemberCreate? = null
        compose.renderScreen { AddMemberDialog(listOf(iris, robert.copy(is_self = true)), null, {}, { body -> saved = body }) }
        compose.onNodeWithContentDescription("Relation picker").performTouchInput { click() }
        compose.onNodeWithText("Father").performClick()
        compose.onNodeWithText("Full name").performTextReplacement("Arthur Ellison")
        enterBirthYear(1930)
        compose.onNodeWithText("Add Arthur").assertIsNotEnabled()
        compose.onNodeWithText(RELATIONSHIP_ANCHOR_PLACEHOLDER).assertExists()
        compose.onNodeWithContentDescription("Relation picker").performScrollTo()
        compose.onNodeWithContentDescription("Of picker").performTouchInput { click() }
        compose.onNodeWithText(RELATIONSHIP_ANCHOR_QUESTION).assertExists()
        // You come first, and say so.
        val self = compose.onNode(hasText("Robert Ellison") and hasText("You"))
        Assert.assertTrue(self.getUnclippedBoundsInRoot().top < compose.onNodeWithText("Iris Ellison").getUnclippedBoundsInRoot().top)
        compose.captureDialog("person-add-of-picker")
        self.performClick()
        compose.onNodeWithText("Add Arthur").assertIsEnabled().performClick()
        Assert.assertEquals("robert", saved?.relationship?.other_member_id)
    }

    /** With one person tracked there is nobody else to choose. */
    @Test fun theOnlyPersonIsAlreadyChosenAsOf() {
        var saved: FamilyMemberCreate? = null
        val roster = androidx.compose.runtime.mutableStateListOf(robert)
        compose.renderScreen { AddMemberDialog(roster.toList(), null, {}, { body -> saved = body }) }
        selectRelation("Mother")
        roster += iris // someone else is added meanwhile: the choice shown stays
        compose.awaitText("will be added as Robert Ellison's mother")
        compose.onNodeWithText("Pre-filled from the relation.").assertExists()
        compose.onNodeWithText("Intersex").performScrollTo().performClick()
        compose.onNodeWithText("Pre-filled from the relation.").assertDoesNotExist()
        compose.onNodeWithText("Full name").performTextReplacement("Rose Ellison")
        compose.onAllNodesWithText("Unknown").onFirst().performScrollTo().performClick()
        compose.onNodeWithText("Add Rose").performClick()
        Assert.assertEquals("robert", saved?.relationship?.other_member_id)
        Assert.assertEquals("intersex", saved?.sex)
    }
}
