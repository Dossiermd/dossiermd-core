package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk=[36], application=android.app.Application::class)
class TrackParityFollowupTest {
    @get:Rule val compose=createComposeRule()
    private lateinit var api:FakeApi
    @Before fun setup() { api=FakeApi();ActivePerson.memberId="mem-1" }
    @After fun close() { api.stop();ActivePerson.memberId=null }
    @Test fun switchingPersonClosesThePreviousNightAndAccountChangeClearsItsEditor() {
        val session=mutableStateOf(testSession())
        val members=listOf(MemberDto("mem-1","Robert Ellison"),MemberDto("mem-2","Maya Ellison"))
        api.on("families/$FAMILY_ID/members",com.google.gson.Gson().toJson(members))
        val first="""[{"id":"night-one","member_id":"mem-1","night_of":"2026-09-08","duration_min":448,"source":"manual","journal":"Robert private night"}]"""
        val second=first.replace("night-one","night-two").replace("mem-1","mem-2").replace("Robert private night","Maya private night")
        api.onQuery("families/$FAMILY_ID/sleep-entries",mapOf("member_id" to "mem-1"),first)
        api.onQuery("families/$FAMILY_ID/sleep-entries",mapOf("member_id" to "mem-2"),second)
        val repo=api.repository()
        compose.renderScreen(trailing={PersonChip(repo,FAMILY_ID,members)}) { SleepScreen(repo,session.value) }
        compose.awaitText("Robert private night")
        compose.onNodeWithText("Robert private night",substring=true).performScrollTo().performClick()
        compose.onNodeWithText("Edit night").assertExists()
        compose.runOnIdle { ActivePerson.memberId="mem-2" }
        compose.onNodeWithText("Edit night").assertDoesNotExist()
        compose.onNodeWithText("Robert private night",substring=true).assertDoesNotExist()
        compose.awaitText("Maya private night")
        compose.onNodeWithText("Maya private night",substring=true).performScrollTo().performClick()
        compose.onNodeWithText("Edit night").performClick()
        compose.onNode(isDialog()).assertExists()
        api.on("families/$FAMILY_ID/sleep-entries","{}",403)
        compose.runOnIdle { session.value=session.value.copy(me=session.value.me.copy(id="next-account")) }
        compose.onNode(isDialog()).assertDoesNotExist()
        compose.onNodeWithText("Maya private night",substring=true).assertDoesNotExist()
        Assert.assertTrue(api.requests.none { it.startsWith("POST ") || it.startsWith("PATCH ") || it.startsWith("DELETE ") })
    }
    @Test fun flaggedQuestionnaireAtDoubleTextWrapsScoreAndPreservesRawAnswer() {
        val def=QuestionnaireDefOut("phq9","Patient Health Questionnaire–9","PHQ-9","mental_health","Symptoms","Choose one answer.",
            disclaimer="Screening aid, not a diagnosis.",citation="PHQ-9",max_score=27,
            questions=listOf(QuestionnaireQuestionOut("q9","Thoughts of self-harm",listOf(QuestionnaireOptionOut("Not at all",0),QuestionnaireOptionOut("Nearly every day",3)))),
            item_flags=listOf(QuestionnaireItemFlagOut("q9",1,"severe","Thoughts of self-harm reported","Talk to someone today.")),
            bands=listOf(QuestionnaireBandOut(0,27,"Minimal symptoms","none")))
        var saved:AssessmentCreate?=null
        compose.renderScreen(theme=ThemeMode.DARK,fontScale=2f) {
            TakeAssessmentDialog(listOf(def),"phq9",onDismiss={},onSave={saved=it},todayDate=LocalDate.of(2026,9,8))
        }
        compose.onNodeWithText("Nearly every day").performClick().assertIsSelected()
        val option=compose.onNodeWithText("Nearly every day").getUnclippedBoundsInRoot()
        Assert.assertTrue((option.bottom-option.top).value>=48f)
        compose.onNodeWithText("Score so far: 3 / 27").assertIsDisplayed()
        compose.onNodeWithText("Needs attention").assertIsDisplayed()
        val score=compose.onNodeWithText("Score so far: 3 / 27").getUnclippedBoundsInRoot()
        val band=compose.onNodeWithText("Needs attention").getUnclippedBoundsInRoot()
        Assert.assertTrue("Enlarged score and severity occupy separate lines",band.top>=score.bottom)
        Assert.assertTrue("Severity fits dialog",band.right.value<=394f)
        compose.onNodeWithText("Thoughts of self-harm reported").performScrollTo().assertIsDisplayed()
        val warningAdvice = compose.onNodeWithText("Talk to someone today.").performScrollTo().assertIsDisplayed().getUnclippedBoundsInRoot()
        compose.onNodeWithText("Thoughts of self-harm reported").assertIsDisplayed()
        Assert.assertEquals("Score stays fixed while the warning scrolls", score.top,
            compose.onNodeWithText("Score so far: 3 / 27").assertIsDisplayed().getUnclippedBoundsInRoot().top)
        compose.onNodeWithText("Save", substring = false).assertIsDisplayed().assertIsEnabled()
        val saveButton = compose.onNode(hasText("Save", substring = false) and hasClickAction()).getUnclippedBoundsInRoot()
        val cancelButton = compose.onNode(hasText("Cancel", substring = false) and hasClickAction()).getUnclippedBoundsInRoot()
        Assert.assertEquals("Footer actions have equal widths", (cancelButton.right - cancelButton.left).value, (saveButton.right - saveButton.left).value, 1f)
        Assert.assertTrue("Footer actions fit side by side", cancelButton.right <= saveButton.left)
        Assert.assertTrue("Item warning precedes the aggregate score", warningAdvice.bottom <= score.top)
        compose.captureDialog("assessment-flagged-complete-double-text")
        compose.onNodeWithText("Save",substring=false).performClick()
        Assert.assertEquals(mapOf("q9" to 3),saved?.answers)
        Assert.assertEquals("phq9",saved?.questionnaire_key)
    }
    @Test fun cumulativeLineKeepsDailyTotalsAndHonestLabels() {
        val rows=listOf(
            MeasurementOut("one","mem-1","calories","kcal","2026-09-07T08:00:00Z",1000.0),
            MeasurementOut("two","mem-1","calories","kcal","2026-09-07T12:00:00Z",500.0),
            MeasurementOut("three","mem-1","calories","kcal","2026-09-08T12:00:00Z",2000.0))
        compose.renderScreen {
            ScreenColumn("Daily totals") { MeasurementChart(rows,showControls=false,cumulative=true,
                cumulativeBars=false,grain=Grain.DAY,target=1800.0) }
        }
        compose.awaitText("Latest daily total 2000")
        compose.onNodeWithText("n = 2 days · daily total").assertExists()
        compose.onNodeWithContentDescription("Measurement chart, 2 days — daily total",substring=true).assertExists()
        compose.capture("nutrition-daily-total-line-contract")
    }
}
