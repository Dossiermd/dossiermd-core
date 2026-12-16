package com.dossiermd.ui

import androidx.compose.runtime.*
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.platform.ViewRootForTest
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.assertIsOn
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.ui.theme.ThemeMode
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RecordEditorRedesignTest {
    @get:Rule val cleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val path = "families/$FAMILY_ID/condition-catalog"
    private val coded = RecordOut("record-1", "mem-1", "condition", title = "Essential hypertension", code_system = "icd10", code = "I10", code_display = "Essential hypertension", occurred_on = "2020-01-01", occurred_on_approximate = true, exclude_from_processing = true, details = mapOf("imported_evidence" to "Original coded source"))
    @Before fun setup() { api = FakeApi().on("families/$FAMILY_ID/usage", """{"default_private":false}""").on(path, """{"concepts":[{"label":"Essential hypertension","icd10":"I10","snomed":"59621000","category":"Condition"}]}""") }
    @After fun close() { repairGates.forEach { it.countDown() }; if (repairRendered) compose.runOnIdle { repairVisible.value = false }; api.stop(); OfflineState.markOnline(); ActivePerson.clear() }
    @Test fun lightExistingCodeAndExtraDetailsSurviveFailedLookup() {
        api.on(path, "{}", 503)
        var saved: RecordCreate? = null
        val repo = api.repository()
        compose.renderScreen { AddRecordDialog("mem-1", repo, FAMILY_ID, {}, { saved = it }, existing = coded, preferredTaxonomy = "snomed", session = testSession()) }
        compose.awaitText("Couldn't load coded suggestions.")
        compose.captureDialog("edit-record-redesign")
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals("I10", saved!!.code)
        Assert.assertEquals("icd10", saved!!.code_system)
        Assert.assertEquals("Original coded source", saved!!.details!!["imported_evidence"])
        Assert.assertTrue(saved!!.occurred_on_approximate && saved!!.exclude_from_processing == true)
    }
    @Test fun darkTitleChangeClearsOldCodingButRetainsPrivateFields() {
        api.on(path, "{}", 503)
        var saved: RecordCreate? = null
        val repo = api.repository()
        compose.renderScreen(theme = ThemeMode.DARK) { AddRecordDialog("mem-1", repo, FAMILY_ID, {}, { saved = it }, existing = coded, session = testSession()) }
        compose.onNode(hasText("Condition") and hasSetTextAction()).performTextReplacement("New uncoded condition")
        compose.awaitText("Couldn't load coded suggestions.")
        compose.captureDialog("edit-record-redesign-dark")
        // A renamed coded record needs a deliberate choice; a failed lookup never decides it.
        compose.awaitText(RecordCopy.CODING_CHOICE_REQUIRED)
        compose.onNodeWithText("Save").assertIsNotEnabled()
        compose.onNodeWithText(RecordCopy.SAVE_FREE_TEXT).performScrollTo().performClick()
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals(RecordCoding.CLEAR.wire, saved!!.coding)
        Assert.assertNull(saved!!.code)
        Assert.assertEquals("New uncoded condition", saved!!.title)
        Assert.assertTrue(saved!!.exclude_from_processing == true)
    }
    @Test fun largeSuggestionsSelectActualCodeAndAllowFreeText() {
        val repo = api.repository(); var saved: RecordCreate? = null
        compose.renderScreen(fontScale = 2f) { AddRecordDialog("mem-1", repo, FAMILY_ID, {}, { saved = it }, preferredTaxonomy = "icd10", defaultTitle = "Hyper", defaultOccurredOn = "2026-09-08", session = testSession()) }
        compose.awaitText("ICD-10 I10")
        compose.captureDialog("edit-record-redesign-large-text")
        compose.onNodeWithText("Essential hypertension").performScrollTo().performClick()
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals("I10", saved!!.code)
    }
    // An edit keeps the record's type (twin: web RecordForm), so a condition
    // code can never be carried into another type; create still offers the allowed types.
    @Test fun editingNeverOffersATypeChange() {
        val repo = api.repository(); var saved: RecordCreate? = null
        compose.renderScreen { AddRecordDialog("mem-1", repo, FAMILY_ID, {}, { saved = it }, existing = coded, allowedTypes = listOf("condition", "medication", "allergy"), session = testSession()) }
        compose.onNodeWithText("Medication", useUnmergedTree = true).assertDoesNotExist()
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals("condition", saved!!.record_type)
        Assert.assertEquals(RecordCoding.PRESERVE.wire, saved!!.coding)
    }
    @Test fun creatingStillOffersTheAllowedTypes() {
        val repo = api.repository()
        compose.renderScreen { AddRecordDialog("mem-1", repo, FAMILY_ID, {}, {}, allowedTypes = listOf("condition", "medication", "allergy"), session = testSession()) }
        compose.onNodeWithText("Medication", useUnmergedTree = true).assertExists()
    }
    private val codedFamilyHistory = RecordOut("fh-1", "mem-1", "family_history", title = "Family history of asthma",
        code_system = "snomed", code = "160377001", code_display = "Family history of asthma", occurred_on = "2010-05-01")
    private fun body(record: RecordCreate): com.google.gson.JsonObject {
        val buffer = okio.Buffer(); record.toUpdateBody().writeTo(buffer)
        return com.google.gson.JsonParser.parseString(buffer.readUtf8()).asJsonObject
    }
    // A coded record the picker can't code keeps its code on an unrelated edit.
    @Test fun dateEditOfACodedFamilyHistoryKeepsItsCode() {
        val repo = api.repository(); var saved: RecordCreate? = null
        compose.renderScreen { AddRecordDialog("mem-1", repo, FAMILY_ID, {}, { saved = it }, existing = codedFamilyHistory, allowedTypes = listOf("family_history"), session = testSession()) }
        compose.onNode(hasText(RecordCopy.PRECISION_YEAR) and isSelectable()).performScrollTo().performClick()
        compose.onNode(hasText(RecordCopy.YEAR_FIELD) and hasSetTextAction()).performScrollTo().performTextInput("2010")
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals(RecordCoding.PRESERVE.wire, saved!!.coding)
        val wire = body(saved!!)
        listOf("code_system", "code", "code_display").forEach { Assert.assertFalse("keeps $it by omitting it", wire.has(it)) }
        Assert.assertEquals(2010, wire["occurred_year"].asInt)
        Assert.assertTrue(wire["occurred_on"].isJsonNull)
    }
    @Test fun renamingACodedFamilyHistoryOffersOnlyFreeText() {
        val repo = api.repository(); var saved: RecordCreate? = null
        compose.renderScreen { AddRecordDialog("mem-1", repo, FAMILY_ID, {}, { saved = it }, existing = codedFamilyHistory, allowedTypes = listOf("family_history"), session = testSession()) }
        compose.onNode(hasText("Title") and hasSetTextAction()).performTextReplacement("Family history of eczema")
        compose.awaitText(RecordCopy.CODING_CHOICE_REQUIRED)
        compose.onNodeWithText(RecordCopy.CHOOSE_CODE).assertDoesNotExist()
        compose.onNodeWithText("Save").assertIsNotEnabled()
        compose.onNodeWithText(RecordCopy.SAVE_FREE_TEXT).performScrollTo().performClick()
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals(RecordCoding.CLEAR.wire, saved!!.coding)
        val wire = body(saved!!)
        listOf("code_system", "code", "code_display").forEach { Assert.assertTrue(wire[it].isJsonNull) }
    }
    @Test fun saveFailureAndBusyStateRetainTypedNotesAndPreventDoubleSubmit() {
        val repo = api.repository(); var attempts = 0
        val busy = mutableStateOf(false); val error = mutableStateOf<String?>(null)
        compose.renderScreen { AddRecordDialog("mem-1", repo, FAMILY_ID, {}, { attempts++; busy.value = true }, existing = coded, busy = busy.value, error = error.value, session = testSession()) }
        compose.onNodeWithText("Notes (optional)").performScrollTo().performTextInput("Keep this clinical context")
        compose.onNodeWithText("Save").performClick()
        compose.onNodeWithText("Save").assertIsNotEnabled()
        compose.onNodeWithText("Notes (optional)").assertIsNotEnabled().assert(hasSetTextAction().not())
        compose.onNodeWithText("Notes (optional)").assertTextContains("Keep this clinical context")
        compose.runOnIdle { busy.value = false; error.value = "Could not save. Try again." }
        compose.awaitText("Could not save. Try again.")
        compose.onNodeWithText("Notes (optional)").assertTextContains("Keep this clinical context")
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals(2, attempts)
    }
    // --- Date precision + coding choice (named goldens for owner re-record) ---
    private fun newCondition(theme: ThemeMode = ThemeMode.LIGHT, fontScale: Float = 1f, onSave: (RecordCreate) -> Unit) {
        val repo = api.repository()
        compose.renderScreen(theme = theme, fontScale = fontScale) {
            AddRecordDialog("mem-1", repo, FAMILY_ID, {}, onSave, defaultTitle = "Asthma", allowedTypes = listOf("condition"), session = testSession())
        }
        // The coded-suggestion lookup is a real async read; let it land so every capture is the settled dialog.
        compose.awaitText("Essential hypertension")
    }
    @Test fun dateUnknown() {
        var saved: RecordCreate? = null
        newCondition { saved = it }
        compose.onAllNodes(hasText(RecordCopy.PRECISION_UNKNOWN) and isSelectable())[0].assertIsSelected()
        compose.captureDialog("record-date-unknown")
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals("unknown", saved!!.date_precision)
        Assert.assertNull(saved!!.occurred_on)
        Assert.assertNull(saved!!.occurred_year)
        Assert.assertFalse(saved!!.occurred_on_approximate)
    }
    @Test fun dateYear() {
        var saved: RecordCreate? = null
        newCondition { saved = it }
        compose.onNode(hasText(RecordCopy.PRECISION_YEAR) and isSelectable()).performScrollTo().performClick()
        compose.onNodeWithText(RecordCopy.INVALID_DATE).assertExists()
        compose.onNodeWithText("Save").assertIsNotEnabled()
        compose.onNode(hasText(RecordCopy.YEAR_FIELD) and hasSetTextAction()).performScrollTo().performTextInput("2015")
        compose.onNodeWithText(RecordCopy.INVALID_DATE).assertDoesNotExist()
        compose.captureDialog("record-date-year")
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals("year", saved!!.date_precision)
        Assert.assertEquals(2015, saved!!.occurred_year)
        Assert.assertNull(saved!!.occurred_on)
    }
    @Test fun dateYearApproximateDarkLarge() {
        var saved: RecordCreate? = null
        newCondition(ThemeMode.DARK, 2f) { saved = it }
        compose.onNode(hasText(RecordCopy.PRECISION_YEAR) and isSelectable()).performScrollTo().performClick()
        compose.onNode(hasText(RecordCopy.YEAR_FIELD) and hasSetTextAction()).performScrollTo().performTextInput("1999")
        compose.onNode(hasContentDescription(RecordCopy.APPROXIMATE) and isToggleable()).performScrollTo().performClick()
        // The capture must show the switch ON: settle its thumb animation first.
        compose.onNode(hasContentDescription(RecordCopy.APPROXIMATE) and isToggleable()).assertIsOn()
        compose.mainClock.advanceTimeBy(1_000)
        compose.waitForIdle()
        // Added the onset fields below; re-anchor the scroll on the switch before capturing.
        compose.onNode(hasContentDescription(RecordCopy.APPROXIMATE) and isToggleable()).performScrollTo()
        compose.waitForIdle()
        compose.captureDialog("record-date-year-approximate-dark-large")
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals(1999, saved!!.occurred_year)
        Assert.assertTrue(saved!!.occurred_on_approximate)
    }
    @Test fun invalidYearsKeepSaveOff() {
        newCondition { Assert.fail("an invalid year must not save") }
        compose.onNode(hasText(RecordCopy.PRECISION_YEAR) and isSelectable()).performScrollTo().performClick()
        for (bad in listOf("0", "10000", "20.5")) {
            compose.onNode(hasText(RecordCopy.YEAR_FIELD) and hasSetTextAction()).performScrollTo().performTextReplacement(bad)
            compose.onNodeWithText("Save").assertIsNotEnabled()
        }
    }
    @Test fun switchingPrecisionRestoresTypedValues() {
        var saved: RecordCreate? = null
        newCondition { saved = it }
        compose.onNode(hasText(RecordCopy.PRECISION_YEAR) and isSelectable()).performScrollTo().performClick()
        compose.onNode(hasText(RecordCopy.YEAR_FIELD) and hasSetTextAction()).performScrollTo().performTextInput("2015")
        compose.onAllNodes(hasText(RecordCopy.PRECISION_UNKNOWN) and isSelectable())[0].performScrollTo().performClick()
        compose.onNode(hasText(RecordCopy.PRECISION_YEAR) and isSelectable()).performScrollTo().performClick()
        compose.onNode(hasText(RecordCopy.YEAR_FIELD) and hasSetTextAction()).assertTextContains("2015")
        compose.onAllNodes(hasText(RecordCopy.PRECISION_UNKNOWN) and isSelectable())[0].performScrollTo().performClick()
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals("unknown", saved!!.date_precision)
        Assert.assertNull(saved!!.occurred_year)
    }
    @Test fun codingChoiceRequired() {
        var saved: RecordCreate? = null
        val repo = api.repository()
        compose.renderScreen { AddRecordDialog("mem-1", repo, FAMILY_ID, {}, { saved = it }, existing = coded, preferredTaxonomy = "icd10", session = testSession()) }
        compose.onNode(hasText("Condition") and hasSetTextAction()).performTextReplacement("Hypertension stage 2")
        compose.awaitText(RecordCopy.CODING_CHOICE_REQUIRED)
        compose.onNodeWithText("Save").assertIsNotEnabled()
        // Nothing is decided while the choice is due: no "Saved as free text" claim.
        compose.onNodeWithText("Saved as free text").assertDoesNotExist()
        compose.captureDialog("record-coding-choice-required")
        // Asking for a code keeps the decision open; returning to the saved name keeps the code.
        compose.onNodeWithText(RecordCopy.CHOOSE_CODE).performScrollTo().performClick()
        compose.onNodeWithText("Save").assertIsNotEnabled()
        compose.onNode(hasText("Condition") and hasSetTextAction()).performTextReplacement("essential  HYPERTENSION")
        compose.onNodeWithText(RecordCopy.CODING_CHOICE_REQUIRED).assertDoesNotExist()
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals(RecordCoding.PRESERVE.wire, saved!!.coding)
        Assert.assertEquals("day", saved!!.date_precision)
        Assert.assertEquals("2020-01-01", saved!!.occurred_on)
    }

    @Test fun updateTransportClearsOnlyCodingAndRetainsOmittedFieldSemantics() = kotlinx.coroutines.runBlocking {
        val path = "families/$FAMILY_ID/records/record-1"
        api.on(path, """{"id":"record-1","member_id":"mem-1","record_type":"condition","title":"New term"}""")
        val body = RecordCreate("mem-1", "condition", "New term").toUpdateBody()
        api.repository().api.updateRecord(FAMILY_ID, "record-1", body)
        val wire = com.google.gson.JsonParser.parseString(api.requestBodies.first { it.first == "PATCH" }.third).asJsonObject
        listOf("code", "code_system", "code_display").forEach { Assert.assertTrue(wire[it].isJsonNull) }
        Assert.assertFalse(wire.has("body"))
        Assert.assertFalse(wire.has("details"))
        val kept = RecordCreate("mem-1", "condition", coded.title, code_system = coded.code_system, code = coded.code, code_display = coded.code_display).toUpdateBody()
        val buffer = okio.Buffer(); kept.writeTo(buffer)
        Assert.assertEquals("I10", com.google.gson.JsonParser.parseString(buffer.readUtf8()).asJsonObject["code"].asString)
    }

    private val mi = """{"concepts":[{"label":"Myocardial infarction","icd10":"","snomed":"","loinc":"","category":"Condition"},{"label":"Acute myocardial infarction","icd10":"I21.9","snomed":"","loinc":"","category":"Condition"},{"label":"Previous myocardial infarction","icd10":"I25.2","snomed":"","loinc":"","category":"Condition"}]}"""
    private val previous = "Previous myocardial infarction"
    private val failure = "Couldn't load coded suggestions. Try again, or save as free text."
    private var selectedSave: RecordCreate? = null

    private fun picker(taxonomy: String = "icd10") {
        api.on(path, mi)
        val repo = api.repository()
        compose.renderScreen { AddRecordDialog("mem-1", repo, FAMILY_ID, {}, { selectedSave = it }, preferredTaxonomy = taxonomy, defaultTitle = "heart attack", defaultOccurredOn = "2020-04-03", allowedTypes = listOf("condition"), session = testSession()) }
        compose.awaitText(previous)
    }
    private fun titleField() = compose.onNode(hasSetTextAction() and hasText("Title"))
    private fun focusTitleForKeyboard() {
        // Injected keys bypass ViewRootImpl's hardware-key transition out of touch mode.
        // Switch the dialog's own window before testing real Tab traversal and activation.
        val view = (compose.onNode(isDialog()).fetchSemanticsNode().root as ViewRootForTest).view
        compose.runOnIdle {
            Assert.assertTrue(view.requestFocusFromTouch())
            Assert.assertFalse(view.isInTouchMode)
        }
        titleField().performSemanticsAction(SemanticsActions.RequestFocus) { Assert.assertTrue(it()) }
        titleField().assertIsFocused()
    }
    private fun choosePrevious(failFollowUp: Boolean = false) {
        if (failFollowUp) api.on(path, "{}", 503)
        compose.onNodeWithText(previous).performScrollTo().performClick()
        compose.awaitText("Coded as ICD10 I25.2")
        if (failFollowUp) compose.awaitText(failure)
    }
    private fun assertButton(text: String) {
        compose.onNodeWithText(text).assertHasClickAction().assertIsEnabled()
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Button))
    }
    private fun assertLive(text: String) {
        compose.onNodeWithText(text).assert(SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion, LiveRegionMode.Polite))
    }
    private fun tabTo(text: String, backwards: Boolean = false) {
        val target = compose.onNodeWithText(text)
        repeat(30) {
            val focused = target.fetchSemanticsNode().config.getOrElse(SemanticsProperties.Focused) { false }
            if (focused) { target.assertIsFocused(); return }
            compose.onNode(isDialog()).performKeyInput {
                if (backwards) keyDown(Key.ShiftLeft)
                pressKey(Key.Tab)
                if (backwards) keyUp(Key.ShiftLeft)
            }
        }
        target.assertIsFocused()
    }
    @Test fun aliasIsNotAnAutomaticChoice() {
        picker(); compose.onNodeWithText("Save").performClick()
        Assert.assertEquals("heart attack", selectedSave!!.title); Assert.assertNull(selectedSave!!.code)
    }
    @Test fun snomedGenericChoice() {
        picker("snomed"); compose.onNodeWithText("Myocardial infarction").performScrollTo().performClick()
        compose.onNodeWithText("Save").performClick(); Assert.assertNull(selectedSave!!.code)
    }
    @Test fun failureAfterChoicePreservesCoding() {
        picker(); choosePrevious(true)
        assertLive(failure); assertButton("Try again"); assertButton("Save as free text")
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals(previous, selectedSave!!.title); Assert.assertEquals("I25.2", selectedSave!!.code)
        Assert.assertEquals("2020-04-03", selectedSave!!.occurred_on)
    }
    @Test fun deliberateFreeTextAfterFailure() {
        picker(); choosePrevious(true)
        compose.onNodeWithText("Save as free text").performScrollTo().performClick()
        assertLive("Saved as free text"); compose.onNodeWithText("Save").performClick()
        Assert.assertNull(selectedSave!!.code_system); Assert.assertNull(selectedSave!!.code); Assert.assertNull(selectedSave!!.code_display)
    }
    @Test fun materialTitleChangeClearsTheChoice() {
        picker(); choosePrevious()
        titleField().performTextReplacement("Changed title")
        compose.awaitText("Saved as free text"); compose.onNodeWithText("Save").performClick()
        Assert.assertNull(selectedSave!!.code)
    }
    @Test fun keyboardSelectionAnnouncesCoding() {
        picker(); focusTitleForKeyboard()
        assertButton(previous); tabTo(previous)
        compose.onNodeWithText(previous).performKeyInput { pressKey(Key.Enter) }
        assertLive("Coded as ICD10 I25.2"); Assert.assertNull(selectedSave)
        compose.onNodeWithText("Save").performClick(); Assert.assertEquals("I25.2", selectedSave!!.code)
    }
    @Test fun keyboardRetryPreservesDraftAndAnnouncesFailure() {
        picker(); focusTitleForKeyboard(); tabTo(previous)
        api.on(path, "{}", 503)
        compose.onNodeWithText(previous).performKeyInput { pressKey(Key.Enter) }
        compose.awaitText(failure); assertLive(failure)
        tabTo("Try again"); assertButton("Try again")
        val reads = api.requestUrls.count { it.contains("condition-catalog") }
        compose.onNodeWithText("Try again").performKeyInput { pressKey(Key.Enter) }
        compose.waitUntil(5_000) { api.requestUrls.count { it.contains("condition-catalog") } == reads + 1 }
        compose.awaitText(failure); compose.onNodeWithText("Try again").assertIsFocused()
        tabTo("Save as free text"); tabTo("Try again", backwards = true)
        api.on(path, mi)
        compose.onNodeWithText("Try again").performKeyInput { pressKey(Key.Enter) }
        compose.waitUntil(5_000) { compose.onAllNodesWithText(failure).fetchSemanticsNodes().isEmpty() }
        assertLive("Coded as ICD10 I25.2"); Assert.assertNull(selectedSave)
        val last = api.requestUrls.last { it.contains("condition-catalog") }
        val url = last.toHttpUrl()
        Assert.assertEquals(previous, url.queryParameter("q")); Assert.assertEquals("Condition", url.queryParameter("category"))
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals(previous, selectedSave!!.title); Assert.assertEquals("2020-04-03", selectedSave!!.occurred_on); Assert.assertEquals("I25.2", selectedSave!!.code)
    }
    @Test fun keyboardFreeTextClearsCodingAndAnnouncesStatus() {
        picker(); focusTitleForKeyboard(); tabTo(previous)
        api.on(path, "{}", 503)
        compose.onNodeWithText(previous).performKeyInput { pressKey(Key.Spacebar) }
        compose.awaitText(failure); tabTo("Save as free text"); assertButton("Save as free text")
        compose.onNodeWithText("Save as free text").performKeyInput { pressKey(Key.Spacebar) }
        assertLive("Saved as free text"); Assert.assertNull(selectedSave)
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals(previous, selectedSave!!.title); Assert.assertEquals("2020-04-03", selectedSave!!.occurred_on)
        Assert.assertNull(selectedSave!!.code_system); Assert.assertNull(selectedSave!!.code); Assert.assertNull(selectedSave!!.code_display)
    }

    @Test fun snomedSupportedChoice() {
        api.on(path, """{"concepts":[{"label":"Type 2 diabetes mellitus","icd10":"E11","snomed":"44054006","loinc":"","category":"Condition"}]}""")
        val repo = api.repository()
        compose.renderScreen { AddRecordDialog("mem-1", repo, FAMILY_ID, {}, { selectedSave = it }, preferredTaxonomy = "snomed", defaultTitle = "diabetes", defaultOccurredOn = "2020-04-03", session = testSession()) }
        compose.awaitText("Type 2 diabetes mellitus")
        compose.onNodeWithText("Type 2 diabetes mellitus").performScrollTo().performClick()
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals("44054006", selectedSave!!.code); Assert.assertEquals("snomed", selectedSave!!.code_system)
    }
    @Test fun treeNutMilkPeanutRemainDistinct() {
        api.on(path, """{"concepts":[{"label":"Tree nut allergy","icd10":"Z91.018","snomed":"91934008","loinc":"","category":"Allergy"},{"label":"Milk allergy","icd10":"Z91.011","snomed":"","loinc":"","category":"Allergy"},{"label":"Peanut allergy","icd10":"Z91.010","snomed":"91935009","loinc":"","category":"Allergy"}]}""")
        val repo = api.repository()
        compose.renderScreen { AddRecordDialog("mem-1", repo, FAMILY_ID, {}, { selectedSave = it }, preferredTaxonomy = "icd10", defaultTitle = "allergy", defaultType = "allergy", allowedTypes = listOf("allergy"), defaultOccurredOn = "2020-04-03", session = testSession()) }
        for ((name, code) in listOf("Tree nut allergy" to "Z91.018", "Milk allergy" to "Z91.011", "Peanut allergy" to "Z91.010")) {
            titleField().performTextReplacement("allergy"); compose.awaitText(name)
            compose.onNodeWithText(name).performScrollTo().performClick()
            compose.onNodeWithText("Save").performClick()
            Assert.assertEquals(name, selectedSave!!.title); Assert.assertEquals(code, selectedSave!!.code)
        }
    }
    @Test fun noneAndUnsupportedRemainFreeText() {
        val taxonomy = mutableStateOf("none")
        api.on(path, mi); val repo = api.repository()
        compose.renderScreen { AddRecordDialog("mem-1", repo, FAMILY_ID, {}, { selectedSave = it }, preferredTaxonomy = taxonomy.value, defaultTitle = "heart attack", allowedTypes = listOf("condition"), defaultOccurredOn = "2020-04-03", session = testSession()) }
        for (system in listOf("none", "loinc", "unknown")) {
            compose.runOnIdle { taxonomy.value = system }
            titleField().performTextReplacement("heart attack"); compose.awaitText(previous)
            compose.onNodeWithText(previous).performScrollTo().performClick(); compose.onNodeWithText("Save").performClick()
            Assert.assertNull(selectedSave!!.code_system); Assert.assertNull(selectedSave!!.code); Assert.assertNull(selectedSave!!.code_display)
        }
    }
    @Test fun errorAndCodingStatusHaveAnnouncementSemantics() {
        picker(); choosePrevious(true); assertLive(failure); assertLive("Coded as ICD10 I25.2")
        api.on(path, mi)
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.waitUntil(5_000) { compose.onAllNodesWithText(failure).fetchSemanticsNodes().isEmpty() }
        assertLive("Coded as ICD10 I25.2")
        compose.onNodeWithText("Save as free text").performScrollTo().performClick(); assertLive("Saved as free text")
    }

    @Test fun exactCanonicalTitleStillOffersAChoice() {
        api.on(path, """{"concepts":[{"label":"Previous myocardial infarction","icd10":"I25.2","snomed":"","loinc":"","category":"Condition"}]}""")
        val repo = api.repository()
        compose.renderScreen { AddRecordDialog("mem-1", repo, FAMILY_ID, {}, { selectedSave = it }, preferredTaxonomy = "icd10", defaultTitle = previous, allowedTypes = listOf("condition"), defaultOccurredOn = "2020-04-03", session = testSession()) }
        compose.waitUntil(5_000) { compose.onAllNodes(hasText(previous) and hasClickAction() and hasSetTextAction().not()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(hasText(previous) and hasClickAction() and hasSetTextAction().not()).performScrollTo().performClick()
        compose.onNodeWithText("Save").performClick(); Assert.assertEquals("I25.2", selectedSave!!.code)
    }

    @Test fun uncodedExistingTitleDoesNotAcquireCodingFromLookup() {
        api.on(path, """{"concepts":[{"label":"Type 2 diabetes","icd10":"E11.9","category":"Condition"}]}""")
        val repo = api.repository()
        compose.renderScreen {
            AddRecordDialog("mem-1", repo, FAMILY_ID, {}, { selectedSave = it }, preferredTaxonomy = "icd10",
                existing = RecordOut("record-1", "mem-1", "condition", title = "Type 2 diabetes", occurred_on = "2020-04-03"),
                session = testSession(),
            )
        }
        compose.awaitText("ICD-10 E11.9")
        assertLive("Saved as free text")
        compose.onNodeWithText("Coded as ICD10 E11.9").assertDoesNotExist()
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals("Type 2 diabetes", selectedSave!!.title)
        Assert.assertEquals("2020-04-03", selectedSave!!.occurred_on)
        Assert.assertNull(selectedSave!!.code_system); Assert.assertNull(selectedSave!!.code); Assert.assertNull(selectedSave!!.code_display)
    }

    @Test fun choiceDoesNotCrossScopeAndLateReadCannotChoose() {
        val member = mutableStateOf("mem-1")
        val taxonomy = mutableStateOf("icd10")
        val started = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        val returned = java.util.concurrent.CountDownLatch(1)
        val holdOnce = java.util.concurrent.atomic.AtomicBoolean(true)
        api.onMethodResponse(path, "GET") { request ->
            if (request.requestUrl?.queryParameter("q") == previous && holdOnce.compareAndSet(true, false)) {
                started.countDown()
                release.await(5, java.util.concurrent.TimeUnit.SECONDS)
                returned.countDown()
            }
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(mi)
        }
        val repo = api.repository()
        compose.renderScreen { AddRecordDialog(member.value, repo, FAMILY_ID, {}, { selectedSave = it }, preferredTaxonomy = taxonomy.value, defaultTitle = "heart attack", defaultOccurredOn = "2020-04-03", allowedTypes = listOf("condition"), session = testSession()) }
        compose.awaitText(previous); choosePrevious()
        compose.waitUntil(5_000) { started.count == 0L }
        compose.runOnIdle { member.value = "mem-2" }
        release.countDown()
        compose.waitUntil(5_000) { returned.count == 0L }
        compose.awaitText("Saved as free text")
        compose.onNodeWithText("Coded as ICD10 I25.2").assertDoesNotExist()
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals("mem-2", selectedSave!!.member_id); Assert.assertNull(selectedSave!!.code)
    }

    @Test fun choiceDoesNotCrossTaxonomyEvenWhenBothCodesExist() {
        val taxonomy = mutableStateOf("icd10")
        api.on(path, """{"concepts":[{"label":"Type 2 diabetes mellitus","icd10":"E11","snomed":"44054006","loinc":"","category":"Condition"}]}""")
        val repo = api.repository()
        compose.renderScreen { AddRecordDialog("mem-1", repo, FAMILY_ID, {}, { selectedSave = it }, preferredTaxonomy = taxonomy.value, defaultTitle = "diabetes", defaultOccurredOn = "2020-04-03", allowedTypes = listOf("condition"), session = testSession()) }
        compose.awaitText("Type 2 diabetes mellitus")
        compose.onNodeWithText("Type 2 diabetes mellitus").performScrollTo().performClick()
        compose.awaitText("Coded as ICD10 E11")
        compose.runOnIdle { taxonomy.value = "snomed" }
        compose.awaitText("Saved as free text")
        compose.onNodeWithText("Coded as SNOMED 44054006").assertDoesNotExist()
        compose.onNodeWithText("Save").performClick(); Assert.assertNull(selectedSave!!.code)
    }

    // Real saved-record caller → canonical sheet → repository → FakeApi POST.
    private val repairRoute = "families/$FAMILY_ID/records/record-1/repair-catalog"
    private val repairLabel = "Correct catalogue code"
    private val repairFailure = "Couldn't correct the code. Try again."
    private val oldRepairRow = """{"id":"record-1","member_id":"mem-1","record_type":"allergy","title":"Tree nut allergy","occurred_on":"2020-04-03","code_system":"icd10","code":"Z91.011","code_display":"Tree nut allergy","exclude_from_processing":true,"catalog_repair_status":"available"}"""
    private val correctedRepairRow = oldRepairRow.replace("Z91.011", "Z91.018").replace("\"available\"", "null")
    private val repairGates = mutableListOf<java.util.concurrent.CountDownLatch>()
    private val repairVisible = mutableStateOf(true)
    private var repairRendered = false
    private var repairSession = mutableStateOf(testSession())
    private fun renderRepair(theme: ThemeMode = ThemeMode.LIGHT, fontScale: Float = 1f, row: String = oldRepairRow, role: String = "owner") {
        OfflineState.markOnline(); ActivePerson.memberId = "mem-1"
        repairSession.value = testSession(role = role)
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Alex","is_self":true},{"id":"mem-2","display_name":"Robin"}]""")
            .on("families/$FAMILY_ID/records", "[$row]")
            .on(path, """{"concepts":[]}""")
        val repo = api.repository()
        repairRendered = true
        compose.renderScreen(theme = theme, fontScale = fontScale) { if (repairVisible.value) AllergiesScreen(repo, repairSession.value) }
        compose.awaitText("Tree nut allergy")
        compose.onNodeWithText("Tree nut allergy", substring = false).performClick()
        if (role != "viewer") {
            compose.onNodeWithText("Edit", substring = false).performClick()
            compose.awaitText("Edit record")
        }
    }
    private fun posts() = api.requestBodies.count { it.first == "POST" && it.second == repairRoute }
    private fun successfulRepair() {
        api.onMethodResponse(repairRoute, "POST") {
            api.on("families/$FAMILY_ID/records", "[$correctedRepairRow]")
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(correctedRepairRow)
        }
    }
    private fun holdRepair(status: Int = 503): java.util.concurrent.CountDownLatch {
        val gate = java.util.concurrent.CountDownLatch(1); repairGates.add(gate)
        api.onMethodResponse(repairRoute, "POST") {
            check(gate.await(10, java.util.concurrent.TimeUnit.SECONDS))
            okhttp3.mockwebserver.MockResponse().setResponseCode(status).setHeader("Content-Type", "application/json")
                .setBody(if (status == 200) correctedRepairRow else """{"detail":{"code":"catalog_repair_ambiguous"}}""")
        }
        return gate
    }
    private fun clickRepair() { compose.onNodeWithText(repairLabel).performScrollTo().performClick() }
    private fun assertRepairClosed() {
        compose.waitUntil(5_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        Assert.assertFalse(api.requests.any { it.startsWith("PATCH") })
        compose.awaitText("Z91.018")
    }
    @Test fun keyboardRepairUsesEnterAndSpace() {
        renderRepair(); holdRepair(503); focusTitleForKeyboard(); tabTo(repairLabel)
        tabTo("Save"); tabTo(repairLabel, backwards = true)
        compose.onNodeWithText(repairLabel).assertIsFocused()
        compose.onNode(isDialog()).performKeyInput { pressKey(Key.Enter) }
        compose.waitUntil(5_000) { posts() == 1 }; repairGates.last().countDown()
        compose.awaitText(repairFailure); successfulRepair()
        compose.onNodeWithText(repairLabel).assertIsFocused()
        compose.onNode(isDialog()).performKeyInput { pressKey(Key.Spacebar) }
        assertRepairClosed(); Assert.assertEquals(2, posts())
    }
    @Test fun keyboardRepairFailureKeepsFocusAndAnnouncesError() {
        renderRepair(); val gate = holdRepair(); focusTitleForKeyboard(); tabTo(repairLabel)
        compose.onNode(isDialog()).performKeyInput { pressKey(Key.Enter) }
        compose.waitUntil(5_000) { posts() == 1 }; gate.countDown()
        compose.awaitText(repairFailure); assertLive(repairFailure)
        compose.onNodeWithText(repairLabel).assertIsEnabled().assertIsFocused()
        compose.onNodeWithText("Coded as ICD10 Z91.011").assertExists()
        successfulRepair(); compose.onNode(isDialog()).performKeyInput { pressKey(Key.Spacebar) }
        assertRepairClosed(); Assert.assertEquals(2, posts())
    }
    @Test fun keyboardRepairPendingBlocksDuplicateActivation() {
        renderRepair(); val gate = holdRepair(); focusTitleForKeyboard(); tabTo(repairLabel)
        compose.onNode(isDialog()).performKeyInput { pressKey(Key.Enter) }
        compose.waitUntil(5_000) { posts() == 1 }
        compose.awaitText("Correcting catalogue code…"); assertLive("Correcting catalogue code…")
        compose.onNodeWithText(repairLabel).assertIsNotEnabled()
        compose.onNodeWithText("Save").assertIsNotEnabled()
        compose.onNode(isDialog()).performKeyInput { pressKey(Key.Enter); pressKey(Key.Spacebar) }
        Assert.assertEquals(1, posts()); gate.countDown(); compose.awaitText(repairFailure)
    }
    @Test fun repairDoesNothingOnOpenAndDirtyDraftDisablesIt() {
        renderRepair(); Assert.assertEquals(0, posts())
        compose.onNodeWithText("Notes (optional)").performScrollTo().performTextInput("Retain this draft")
        compose.onNodeWithText(repairLabel).assertIsNotEnabled()
        compose.onNodeWithText("Save or discard your changes before correcting the code.").assertExists()
        Assert.assertEquals(0, posts())
    }
    @Test fun repairViewerHasNoControl() {
        renderRepair(role = "viewer")
        compose.onNodeWithText("Edit", substring = false).assertDoesNotExist()
        compose.onNodeWithText(repairLabel).assertDoesNotExist(); Assert.assertEquals(0, posts())
    }
    @Test fun repairOfflineHasNoEnabledControl() {
        renderRepair(); compose.runOnIdle { OfflineState.markOffline(null) }
        compose.onNodeWithText(repairLabel).assertIsNotEnabled(); Assert.assertEquals(0, posts())
    }
    @Test fun repairLegacyCacheHasNoHint() {
        renderRepair(row = oldRepairRow.replace(",\"catalog_repair_status\":\"available\"", ""))
        compose.onNodeWithText(repairLabel).assertDoesNotExist(); Assert.assertEquals(0, posts())
    }
    @Test fun repairNeedsReviewDoesNotOfferAutomaticCorrection() {
        renderRepair(row = oldRepairRow.replace("available", "needs_review"))
        compose.onNodeWithText("This code may need review").assertExists()
        compose.onNodeWithText(repairLabel).assertDoesNotExist(); Assert.assertEquals(0, posts())
    }
    @Test fun repair409RetainsUnresolvedPrivateRecord() {
        renderRepair(); val gate = holdRepair(409); clickRepair()
        compose.waitUntil(5_000) { posts() == 1 }; gate.countDown()
        compose.awaitText("This code may need review")
        compose.onNodeWithText("Coded as ICD10 Z91.011").assertExists()
        compose.onNodeWithContentDescription("Keep private").assertIsOn()
    }
    @Test fun repairPersonSwitchDiscardsLateSuccess() {
        renderRepair(); val gate = holdRepair(200); clickRepair(); compose.waitUntil(5_000) { posts() == 1 }
        compose.runOnIdle { ActivePerson.memberId = "mem-2" }; gate.countDown()
        compose.waitUntil(5_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText(repairLabel).assertDoesNotExist()
    }
    @Test fun repairRoleChangeDisposesThePendingSheet() {
        renderRepair(); val gate = holdRepair(200); clickRepair(); compose.waitUntil(5_000) { posts() == 1 }
        compose.runOnIdle { repairSession.value = testSession(role = "viewer") }; gate.countDown()
        compose.waitUntil(5_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText(repairLabel).assertDoesNotExist()
    }
    private fun repairCapture(state: String, theme: ThemeMode, scale: Float, name: String) {
        renderRepair(theme, scale)
        if (state != "available") {
            val gate = holdRepair(); clickRepair(); compose.waitUntil(5_000) { posts() == 1 }
            if (state == "error") { gate.countDown(); compose.awaitText(repairFailure) }
            else compose.awaitText("Correcting catalogue code…")
        }
        // The action and its adjacent status/error live in the same scrollable form.
        compose.onNodeWithText(repairLabel).performScrollTo()
        compose.captureDialog(name)
    }
    @Test fun repairAvailableLight() = repairCapture("available", ThemeMode.LIGHT, 1f, "record-catalog-repair-available")
    @Test fun repairAvailableDark() = repairCapture("available", ThemeMode.DARK, 1f, "record-catalog-repair-available-dark")
    @Test fun repairAvailableLargeText() = repairCapture("available", ThemeMode.LIGHT, 2f, "record-catalog-repair-available-large-text")
    @Test fun repairPendingLight() = repairCapture("pending", ThemeMode.LIGHT, 1f, "record-catalog-repair-pending")
    @Test fun repairPendingDark() = repairCapture("pending", ThemeMode.DARK, 1f, "record-catalog-repair-pending-dark")
    @Test fun repairPendingLargeText() = repairCapture("pending", ThemeMode.LIGHT, 2f, "record-catalog-repair-pending-large-text")
    @Test fun repairErrorLight() = repairCapture("error", ThemeMode.LIGHT, 1f, "record-catalog-repair-error")
    @Test fun repairErrorDark() = repairCapture("error", ThemeMode.DARK, 1f, "record-catalog-repair-error-dark")
    @Test fun repairErrorLargeText() = repairCapture("error", ThemeMode.LIGHT, 2f, "record-catalog-repair-error-large-text")

}
