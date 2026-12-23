package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk=[36], application=android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class ConfirmHierarchyParityTest {
    @get:Rule val compose=createComposeRule()
    private lateinit var api: FakeApi
    private val base="families/$FAMILY_ID"
    private val gson=Gson()
    private var dismissed=false
    @Before fun setup() {
        api=FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true,"user_id":"user-1"},{"id":"mem-2","display_name":"Robert Ellison"}]""")
        api.on("$base/metric-ranges","[]")
        // The review card's range block is the summary's delivered policy for the spoken row.
        api.onSummaryPolicies(FAMILY_ID) { _, metric -> if (metric == "blood_pressure") testGeneralBpRange() else null }
        ActivePerson.memberId="mem-1"
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId=null }
    private fun proposal(kind:String)=VoiceIntentOut(kind,.91,"A spoken reading for Robert","mem-2","Robert Ellison","Proposed entry")
    private fun render(intent:VoiceIntentOut, theme:ThemeMode=ThemeMode.LIGHT, large:Boolean=false) {
        api.onMethod("$base/voice-intent","POST",gson.toJson(intent))
        val repo=api.repository()
        compose.renderScreen(widthDp=412,heightDp=892,theme=theme,fontScale=if(large) 2f else 1f) {
            VoiceAssistant(repo,testSession(),{dismissed=true},initialMemberId="mem-2")
        }
        compose.awaitText("Recording for Robert")
        compose.onNodeWithText("Type instead").performClick()
        compose.onNodeWithText("Type what to log").performScrollTo().performTextInput(intent.transcript)
        compose.onNodeWithText("Parse").performClick()
        compose.awaitText("Review what I heard")
        compose.awaitText("91% sure")
    }
    @Test fun lightHierarchyKeepsFieldsTogetherAndRangeAfterReview()=measurement(ThemeMode.LIGHT,false)
    @Test fun darkHierarchyPreservesThemeContrast()=measurement(ThemeMode.DARK,false)
    @Test fun doubleTextStacksFieldsAndKeepsSaveReachable()=measurement(ThemeMode.DARK,true)
    private fun measurement(theme:ThemeMode,large:Boolean) {
        render(proposal("measurement").copy(metric_type="blood_pressure",value=128.0,value2=82.0,unit="mmHg"),theme,large)
        // 128/82 against the delivered 90–120/60–80: the strip names the component and its verdict.
        compose.awaitText("Systolic: 128 mmHg · ${CAPTURE_LABELS.getValue("high")}")
        compose.onNode(hasText("Systolic") and hasAnyAncestor(hasTestTag("voice-review-card"))).assertDoesNotExist()
        compose.onNode(hasText("Diastolic") and hasAnyAncestor(hasTestTag("voice-review-card"))).assertDoesNotExist()
        compose.onNode(hasTestTag("voice-person-picker")).assertExists()
        compose.onNode(hasTestTag("voice-review-range") and hasAnyAncestor(hasTestTag("voice-review-card"))).assertDoesNotExist()
        compose.onNodeWithText("Confirm & log").assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText(DECIMAL_HINT).assertDoesNotExist()
        val save=compose.onNodeWithTag("voice-confirm-save").fetchSemanticsNode().boundsInRoot
        assertTrue("Primary save spans the phone content width",save.width>350)
        val suffix=if(large) "dark-large" else if(theme==ThemeMode.DARK) "dark" else "light"
        compose.captureDialog("confirm-hierarchy-$suffix")
        compose.onNodeWithTag("voice-review-range").performScrollTo()
        compose.captureDialog("confirm-hierarchy-range-$suffix")
        compose.onNodeWithText("Edit fields").performClick()
        compose.onNodeWithText("Person").assertIsDisplayed()
        if (large) {
            compose.onNode(hasText("Robert Ellison", substring = false) and hasClickAction()).assertIsDisplayed()
        }
        compose.onNodeWithText("Diastolic").performScrollTo().performTextClearance()
        compose.onNodeWithTag("voice-confirm-save").assertIsNotEnabled()
        compose.onNodeWithText("Diastolic").performTextInput("84")
        compose.onNodeWithText("Diastolic").performTextReplacement("1e3")
        compose.onAllNodesWithText(DECIMAL_HINT).assertCountEquals(1)
        compose.onNodeWithTag("voice-confirm-save").assertIsNotEnabled()
        assertFalse(api.requestBodies.any { it.second.endsWith("/apply-batch") })
        compose.onNodeWithText("Diastolic").performTextReplacement("84,5")
        compose.onNodeWithText(DECIMAL_HINT).assertDoesNotExist()
        compose.onNodeWithTag("voice-confirm-save").assertIsEnabled()
        compose.onNodeWithText("Diastolic").performTextReplacement("84")
        compose.onNodeWithText("Systolic").performScrollTo().performTextReplacement("132")
        api.onMethod("$base/voice-intent/apply-batch","POST","{}",statusCode=503,bodyDelayMs=1000)
        compose.onNodeWithTag("voice-confirm-save").performClick()
        compose.onNodeWithText("Start over").assertIsNotEnabled()
        compose.onNodeWithText("Edit fields").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Cancel").assertIsNotEnabled()
        compose.onAllNodes(hasSetTextAction() and hasAnyAncestor(hasTestTag("voice-review-card"))).assertCountEquals(0)
        compose.onNode(hasText("Robert Ellison", substring = false) and hasClickAction()).assertIsNotEnabled()
        // A 503 on the keyed apply says nothing about whether it landed, so the card says so.
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        assertFalse(dismissed)
        compose.onNodeWithText("Systolic").assertTextContains("132")
        compose.onNodeWithText("Diastolic").assertTextContains("84")
        val failedBody=api.requestBodies.single { it.second.endsWith("/apply-batch") }.third
        api.onMethod("$base/voice-intent/apply-batch","POST",gson.toJson(VoiceApplyBatchOut(listOf(VoiceApplyOut("measurement","Saved","measurements","new")))),statusCode=200,bodyDelayMs=0)
        compose.onNodeWithTag("voice-confirm-save").assertIsNotEnabled()
        compose.retryUnknownWrite()
        compose.awaitText("Saved")
        compose.onNodeWithText("Done").performClick()
        compose.waitUntil { dismissed }
        val bodies=api.requestBodies.filter { it.second.endsWith("/apply-batch") }.map { it.third }
        assertEquals(listOf(failedBody,failedBody),bodies)
        val actual=gson.fromJson(bodies.last(),VoiceApplyBatch::class.java).actions.single()
        assertEquals("mem-2",actual.member_id);assertEquals(132.0,actual.value);assertEquals(84.0,actual.value2)
    }
    @Test fun waterCorrectionUsesSameApplyContract() {
        render(proposal("water").copy(value=250.0,unit="ml"),large=true)
        compose.onNodeWithText("Amount (ml)").performScrollTo().performTextReplacement("500")
        val body=save("water");assertEquals(500.0,body.value);assertEquals("ml",body.unit)
    }
    @Test fun sleepCorrectionPreservesNightAndMinutes() {
        // Relative to the real clock: voice refuses a night more than 30 days back (whenError), so a
        // fixed date stopped saving a month after it was written. Two days back is safe in any zone.
        val night=java.time.LocalDate.now().minusDays(2).toString()
        render(proposal("sleep").copy(duration_min=420,night_of=night),large=true)
        compose.onNodeWithText("Minutes").performScrollTo().performTextReplacement("30")
        val body=save("sleep");assertEquals(450,body.duration_min);assertEquals(night,body.night_of)
    }
    @Test fun doseCorrectionPreservesKindNameAndUnit() {
        render(proposal("dose").copy(dose_kind="insulin",dose_name="Rapid insulin",dose_amount=4.0,dose_unit="units"),large=true)
        compose.onNodeWithText("Amount").performScrollTo().performTextReplacement("5")
        val body=save("dose");assertEquals("insulin",body.dose_kind);assertEquals("Rapid insulin",body.dose_name);assertEquals(5.0,body.dose_amount)
    }
    @Test fun supplementCandidatesKeepExactChosenItem() {
        render(proposal("supplement").copy(candidates=listOf(VoiceIntentCandidate("sup-a","Vitamin D"),VoiceIntentCandidate("sup-b","Vitamin D3"))), theme=ThemeMode.DARK, large=true)
        compose.onNodeWithText("Vitamin D3").performScrollTo().performClick()
        compose.onNodeWithText("Vitamin D3").assertIsDisplayed()
        compose.captureDialog("confirm-hierarchy-candidates-dark-large")
        val body=save("supplement", candidate="Vitamin D3");assertEquals("sup-b",body.supplement_id)
    }
    @Test fun newSupplementKeepsEditableNameUntilConfirmation() {
        render(proposal("supplement").copy(supplement_name="Vitamin D"))
        compose.onNodeWithText("Name").performScrollTo().performTextReplacement("Vitamin D3")
        val body=save("supplement");assertNull(body.supplement_id);assertEquals("Vitamin D3",body.supplement_name)
    }
    @Test fun unknownCannotSaveAndStartOverDoesNotWrite() {
        render(proposal("unknown"))
        compose.onNodeWithTag("voice-confirm-save").assertDoesNotExist()
        compose.onNodeWithText("Edit fields").assertIsNotEnabled()
        compose.onNodeWithText("Type").assertExists()
        compose.onNodeWithText("Start over").performClick()
        compose.awaitText("Recording for Robert")
        assertTrue(api.requestBodies.none { it.second.endsWith("/apply-batch") })
    }
    private fun save(kind:String, candidate:String?=null):VoiceApplyRequest {
        assertTrue(api.requestBodies.none { it.second.endsWith("/apply-batch") })
        api.onMethod("$base/voice-intent/apply-batch","POST",gson.toJson(VoiceApplyBatchOut(listOf(VoiceApplyOut(kind,"Saved","resource","new")))), bodyDelayMs=1500)
        compose.onNodeWithTag("voice-confirm-save").performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithTag("voice-confirm-save").assertIsNotEnabled().tapEvenIfDisabled()
        candidate?.let { compose.onNode(hasText(it, substring=false) and hasClickAction()).assertIsNotEnabled().tapEvenIfDisabled() }
        compose.onAllNodes(hasSetTextAction() and hasAnyAncestor(hasTestTag("voice-review-card"))).assertCountEquals(0)
        compose.onNodeWithText("Start over").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Cancel").assertIsNotEnabled()
        assertFalse(dismissed)
        compose.awaitText("Saved")
        compose.onNodeWithText("Done").performClick()
        compose.waitUntil(5_000) { dismissed }
        val body=gson.fromJson(api.requestBodies.single { it.second.endsWith("/apply-batch") }.third,VoiceApplyBatch::class.java).actions.single()
        assertEquals(kind,body.kind);assertEquals("mem-2",body.member_id)
        return body
    }
}
