package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.semantics.SemanticsActions
import com.dossiermd.ui.theme.DossierMDTheme
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class RecordDraftRestorationTest {
    @get:Rule val cleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() { OfflineState.markOnline(); api = FakeApi().on("families/$FAMILY_ID/usage", "{\"default_private\":false}") }
    @After fun cleanup() { api.stop(); OfflineState.markOnline() }

    @Test fun restoredPrivacyChoiceAndTextWinOverTheDefaultRead() {
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { AddRecordDialog("mem-1", repo, FAMILY_ID, {}, {}, session = testSession()) }
        }
        compose.waitUntil(5_000) { api.requests.count { it.endsWith("/usage") } == 1 }
        compose.onNodeWithText("Title", substring = false).performTextInput("Retained record draft")
        val privacy = compose.onNode(hasContentDescription("Keep private") and isToggleable())
        // This checks saved form state; invoke the real accessible Switch action independent
        // of the default Robolectric sheet viewport's clipped pointer coordinates.
        privacy.performSemanticsAction(SemanticsActions.OnClick) { it() }
            .assertIsOn()
        restoration.emulateSavedInstanceStateRestore()
        compose.waitUntil(5_000) { api.requests.count { it.endsWith("/usage") } == 2 }
        privacy.performScrollTo().assertIsOn()
        compose.onNodeWithText("Title", substring = false).performScrollTo()
        compose.onNodeWithText("Retained record draft").assertExists()
    }
    @Test fun chosenCodingSurvivesRestorationAndAFailedFollowUpRead() {
        val path = "families/$FAMILY_ID/condition-catalog"
        api.on(path, """{"concepts":[{"label":"Previous myocardial infarction","icd10":"I25.2","snomed":"","loinc":"","category":"Condition"}]}""")
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        var saved: com.dossiermd.data.RecordCreate? = null
        restoration.setContent {
            DossierMDTheme { AddRecordDialog("mem-1", repo, FAMILY_ID, {}, { saved = it }, preferredTaxonomy = "icd10", defaultTitle = "heart attack", defaultOccurredOn = "2020-04-03", session = testSession()) }
        }
        compose.awaitText("Previous myocardial infarction")
        compose.onNodeWithText("Previous myocardial infarction").performScrollTo().performClick()
        compose.awaitText("Coded as ICD10 I25.2")
        api.on(path, "{}", 503)
        restoration.emulateSavedInstanceStateRestore()
        compose.awaitText("Couldn't load coded suggestions.")
        compose.onNodeWithText("Coded as ICD10 I25.2").assertExists()
        compose.onNodeWithText("Save").performClick()
        Assert.assertEquals("I25.2", saved!!.code)
        Assert.assertEquals("2020-04-03", saved!!.occurred_on)
    }

}
