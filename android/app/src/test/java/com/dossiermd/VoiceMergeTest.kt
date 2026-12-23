package com.dossiermd

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.performClick
import com.dossiermd.ui.performScrollTo
import com.dossiermd.data.VoiceIntentOut
import com.dossiermd.ui.*
import com.google.gson.Gson
import org.junit.After
import org.junit.Rule
import org.junit.Test
import org.junit.Assert.assertTrue
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class VoiceMergeTest {
    @get:Rule val compose = createComposeRule()
    private val api = FakeApi()

    @After fun cleanup() { api.stop(); ActivePerson.memberId = null }

    @Test fun large_text_stacks_review_fields_and_locks_them_only_after_confirmation() {
        val base = "families/$FAMILY_ID"
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true},{"id":"mem-2","display_name":"Robert"}]""")
        api.on("$base/metric-ranges", "[]")
        val intent = VoiceIntentOut("measurement", .91, "blood pressure 128 over 82", "mem-2", "Robert", "Proposed entry")
            .copy(metric_type = "blood_pressure", value = 128.0, value2 = 82.0, unit = "mmHg")
        api.onMethod("$base/voice-intent", "POST", Gson().toJson(intent))
        compose.renderScreen(widthDp = 412, heightDp = 2000, fontScale = 2f) {
            VoiceAssistant(api.repository(), testSession(), {}, initialMemberId = "mem-2")
        }
        compose.awaitText("Recording for Robert")
        compose.onNodeWithText("Type instead").performClick()
        compose.onNodeWithText("Type what to log").performScrollTo().performTextInput(intent.transcript)
        compose.onNodeWithText("Parse").performClick()
        compose.awaitText("Review what I heard")
        compose.onNodeWithText("Diastolic").performScrollTo()
        val systolic = compose.onNodeWithText("Systolic").fetchSemanticsNode().boundsInRoot
        val diastolic = compose.onNodeWithText("Diastolic").fetchSemanticsNode().boundsInRoot
        assertTrue("Large text fields must stack vertically", diastolic.top >= systolic.bottom)
        compose.onNodeWithTag("voice-confirm-save").assertIsDisplayed().assertIsEnabled()
        assertTrue(api.requestBodies.none { it.second.contains("/apply") })
        api.onMethod("$base/voice-intent/apply-batch", "POST", "{}", statusCode = 503, bodyDelayMs = 2000)
        compose.onNodeWithTag("voice-confirm-save").performClick()
        compose.onNodeWithText("Systolic").assertIsNotEnabled()
        compose.onNodeWithText("Diastolic").assertIsNotEnabled()
        compose.onNode(hasText("Robert", substring = false) and hasClickAction()).assertIsNotEnabled()
    }
}
