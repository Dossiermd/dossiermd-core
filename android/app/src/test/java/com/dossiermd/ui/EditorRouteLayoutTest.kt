package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MemberDto
import com.dossiermd.data.RecordOut
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class EditorRouteLayoutTest {
    @get:Rule val cleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val prefs get() = RuntimeEnvironment.getApplication().getSharedPreferences("dossiermd_ui", 0)
    @Before fun setup() {
        api = FakeApi()
        api.on("families/$FAMILY_ID/condition-catalog", """{"concepts":[]}""")
        prefs.edit().clear().putBoolean("managed_person_ack", true).commit()
    }
    @After fun cleanup() { prefs.edit().clear().commit(); api.stop() }

    @Test fun addPersonIsFullPageWithPinnedActions() = person(false)
    @Test fun addPersonDoubleTextKeepsFooterWhileBodyScrolls() = person(true)
    private fun person(large: Boolean) {
        var cancelled = false
        compose.renderScreen(fontScale = if (large) 2f else 1f, theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT) {
            AddMemberDialog(listOf(MemberDto("robert", "Robert Ellison")), "robert", { cancelled = true }, { _ -> fail("Incomplete form cannot save") })
        }
        val surface = compose.onNodeWithTag("editor-surface").getUnclippedBoundsInRoot()
        assertEquals(0f, surface.top.value, .1f)
        assertEquals(0f, surface.left.value, .1f)
        compose.onNodeWithText("Add person", substring = false).assertIsDisplayed().assertIsNotEnabled()
        // Back and the title share one line.
        val back = compose.onNodeWithContentDescription("Back").getUnclippedBoundsInRoot()
        val title = compose.onNodeWithText("Add a person", substring = false).getUnclippedBoundsInRoot()
        assertTrue("$title beside $back", title.left >= back.right && title.top < back.bottom && title.bottom > back.top)
        val footer = compose.onNodeWithTag("editor-footer").getUnclippedBoundsInRoot()
        compose.onNodeWithText("Deceased", substring = false).performScrollTo().assertIsDisplayed()
        assertEquals(footer.top, compose.onNodeWithTag("editor-footer").getUnclippedBoundsInRoot().top)
        assertTrue(compose.onNodeWithTag("editor-body").getUnclippedBoundsInRoot().bottom <= footer.top)
        compose.onNodeWithContentDescription("Relation picker").performScrollTo()
        compose.captureDialog(if (large) "person-editor-page-dark-large" else "person-editor-page-light")
        compose.onNodeWithText("Cancel", substring = false).assertIsDisplayed().performClick()
        assertTrue(cancelled)
    }

    @Test fun populatedRecordEditorKeepsCodingAlternativesInTheV3Hierarchy() {
        api.on(
            "families/$FAMILY_ID/condition-catalog",
            """{"concepts":[{"label":"Type 2 diabetes","icd10":"E11.9","category":"Condition"},{"label":"Type 2 diabetes with retinopathy","icd10":"E11.3","category":"Condition"}]}""",
        )
        val repo = api.repository()
        var saved: com.dossiermd.data.RecordCreate? = null
        compose.renderScreen {
            AddRecordDialog(
                "mem-1",
                repo,
                FAMILY_ID,
                {},
                { saved = it },
                preferredTaxonomy = "icd10",
                existing = RecordOut(
                    "r1",
                    "mem-1",
                    "condition",
                    occurred_on = "2019-03-14",
                    title = "Type 2 diabetes",
                    is_hereditary = true,
                    // This layout represents saved coding, never a code inferred from the title.
                    code_system = "icd10",
                    code = "E11.9",
                    code_display = "Type 2 diabetes",
                ),
                memberName = "Robert Ellison",
                onDelete = {},
                allowedTypes = listOf("condition", "medication", "allergy"),
                session = testSession(),
            )
        }

        compose.awaitText("Type 2 diabetes with retinopathy")
        compose.onNodeWithText("Edit record", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Robert · ${fmtDate("2019-03-14")}", substring = false).assertIsDisplayed()
        // An edit keeps the record's type, so no type selector is offered
        // (twin: web RecordForm); only the "Condition" title field remains.
        compose.onNodeWithText("Type", substring = false).assertDoesNotExist()
        compose.onAllNodesWithText("Condition", substring = false, useUnmergedTree = true).assertCountEquals(1)
        compose.onNodeWithText("Medication", substring = false, useUnmergedTree = true).assertDoesNotExist()
        compose.onNodeWithText("Allergy", substring = false, useUnmergedTree = true).assertDoesNotExist()
        compose.onNodeWithText("Coded as ICD10 E11.9", substring = false).assertExists()
        compose.onNodeWithText("ICD-10 E11.9", substring = false).assertDoesNotExist()
        compose.onNodeWithText("ICD-10 E11.3", substring = false).assertExists()
        compose.onNodeWithText("Save", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Delete", substring = false).assertIsDisplayed()
        compose.captureDialog("record-editor-v3-reference")
        compose.onNodeWithText("Save", substring = false).performClick()
        assertEquals("icd10", saved!!.code_system)
        assertEquals("E11.9", saved!!.code)
        assertEquals("Type 2 diabetes", saved!!.code_display)
    }

    @Test fun recordIsBottomSheetWithPinnedSave() = record(false)
    @Test fun recordDoubleTextRetainsBusyAndErrorStateInSheet() = record(true)
    private fun record(large: Boolean) {
        val busy = mutableStateOf(false)
        var saves = 0
        var cancelled = false
        val repo = api.repository()
        compose.renderScreen(fontScale = if (large) 2f else 1f, theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT) {
            AddRecordDialog("mem-1", repo, FAMILY_ID, { cancelled = true }, { saves++; busy.value = true },
                existing = RecordOut("r1", "mem-1", "condition", title = "Hypertension"), busy = busy.value,
                error = if (busy.value) null else "Previous save failed; your record is still here.",
                session = testSession(),
            )
        }
        val surface = compose.onNodeWithTag("editor-surface").getUnclippedBoundsInRoot()
        val root = compose.onNode(isDialog()).getUnclippedBoundsInRoot()
        assertTrue("Sheet leaves underlying page visible", surface.top > root.top)
        assertEquals(root.bottom, surface.bottom)
        val footer = compose.onNodeWithTag("editor-footer").getUnclippedBoundsInRoot()
        compose.onNodeWithText("Keep private", substring = false).performScrollTo().assertIsDisplayed()
        assertEquals(footer.top, compose.onNodeWithTag("editor-footer").getUnclippedBoundsInRoot().top)
        compose.onNodeWithText("Save", substring = false).assertIsDisplayed().assertIsEnabled()
        compose.captureDialog(if (large) "record-editor-sheet-dark-large" else "record-editor-sheet-light")
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.onNodeWithText("Save", substring = false).assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Cancel", substring = false).assertIsNotEnabled().tapEvenIfDisabled()
        assertEquals(1, saves)
        assertFalse(cancelled)
    }
}
