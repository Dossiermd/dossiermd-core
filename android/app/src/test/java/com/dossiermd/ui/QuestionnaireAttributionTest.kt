package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class QuestionnaireAttributionTest {
    @get:Rule val compose = createComposeRule()

    private fun definition(key: String, attribution: String?) = QuestionnaireDefOut(
        key, key.uppercase(), key.uppercase(), "lifestyle", "Optional screener.", "Choose an answer.",
        disclaimer = "Screening aid.", citation = "Source paper.", attribution = attribution,
        max_score = 1,
        questions = listOf(QuestionnaireQuestionOut("q1", "$key question",
            listOf(QuestionnaireOptionOut("No", 0), QuestionnaireOptionOut("Yes", 1)))),
        bands = listOf(QuestionnaireBandOut(0, 1, "Low risk", "none")),
    )
    private val who = "US Department of Veterans Affairs AUDIT-C; Bush et al. (1998)."
    private val riskscreen = "Example Author; example association."
    private val mem8 = "Example rights notice. Reproduced with permission of the example rights holder."

    @Test fun takeDialogRendersTheCatalogSource() {
        val def = definition("auditc", who)
        compose.renderScreen {
            TakeAssessmentDialog(listOf(def), def.key, onDismiss = {}, onSave = {})
        }
        compose.onNodeWithText("Source: $who").assertIsDisplayed()
        compose.onNodeWithText("1. auditc question").assertExists()
    }

    @Test fun unavailableMem8CannotStartFromPickerOrDirectKey() {
        val mem8Def = definition("mem8", mem8).copy(available_for_new = false)
        val use10Def = definition("use10", "Use screen").copy(available_for_new = true)
        compose.renderScreen {
            TakeAssessmentDialog(listOf(mem8Def, use10Def), "mem8", onDismiss = {}, onSave = {})
        }
        compose.onNodeWithText("MEM8").assertDoesNotExist()
        compose.onNodeWithText("1. mem8 question").assertDoesNotExist()
        compose.onNodeWithText("Save").assertDoesNotExist()
        compose.onNodeWithText("USE10").assertExists().performClick()
        compose.onNodeWithText("1. use10 question").assertExists()
    }

    @Test fun olderCatalogDefinitionsRemainAvailable() {
        org.junit.Assert.assertTrue(canStartQuestionnaire(definition("phq9", null)))
        org.junit.Assert.assertFalse(canStartQuestionnaire(definition("mem8", mem8).copy(available_for_new = false)))
    }

    @Test fun bothIntakeScreenersRenderTheirCatalogSources() {
        val auditAnswers = mutableStateMapOf<String, Int>()
        val riskscreenAnswers = mutableStateMapOf<String, Int>()
        compose.renderScreen {
            Column {
                ScreenerCard(definition("auditc", who), auditAnswers)
                ScreenerCard(definition("riskscreen", riskscreen), riskscreenAnswers)
            }
        }
        compose.onNodeWithText("Source: $who").assertIsDisplayed()
        compose.onNodeWithText("Source: $riskscreen").assertIsDisplayed()
        compose.onNodeWithText("1. auditc question").assertExists()
        compose.onNodeWithText("1. riskscreen question").assertExists()
    }

    @Test fun expandedTrendKeepsTheRequiredMem8NoticeWithTheItemText() {
        val def = definition("mem8", mem8).copy(available_for_new = false)
        val rows = listOf("2026-10-10", "2026-10-09").mapIndexed { index, day ->
            AssessmentOut("a$index", "mem-1", def.key, day, 0, 1, "Low risk", "none", "none",
                emptyList(), mapOf("q1" to 0), created_at = "${day}T09:00:00Z")
        }
        compose.renderScreen { Column { PerQuestionTrend(def, rows) } }
        compose.onNodeWithText("Per-question trend").performClick()
        compose.onNodeWithText("Source: $mem8").assertIsDisplayed()
        compose.onNodeWithText("mem8 question").assertExists()
    }

    /** Twin: iOS QuestionnaireAttributionTests.testPerQuestionTrendEndsOnTheLastRecordedOfOneDay. */
    @Test fun perQuestionTrendEndsOnTheLastRecordedOfOneDay() {
        val def = definition("mem8", mem8)
        // Newest first, as the server lists them.
        val rows = listOf(7, 5).map { answer ->
            AssessmentOut("a$answer", "mem-1", def.key, "2026-10-10", 0, 1, "Low risk", "none", "none",
                emptyList(), mapOf("q1" to answer), created_at = "2026-10-10T0${answer}:00:00Z")
        }
        compose.renderScreen { Column { PerQuestionTrend(def, rows) } }
        compose.onNodeWithText("Per-question trend").performClick()
        compose.onNodeWithText("7").assertExists()
        compose.onNodeWithText("5").assertDoesNotExist()
    }

    @Test fun originalQuestionnairesAndBlankCreditsAddNoSourceLine() {
        compose.renderScreen {
            Column { QuestionnaireAttribution(null); QuestionnaireAttribution("  ") }
        }
        compose.onAllNodesWithText("Source:", substring = true).assertCountEquals(0)
    }
}
