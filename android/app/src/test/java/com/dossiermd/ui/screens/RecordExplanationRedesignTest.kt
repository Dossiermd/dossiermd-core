package com.dossiermd.ui.screens

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.performScrollTo
import com.dossiermd.data.*
import com.dossiermd.ui.*
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import com.google.gson.JsonParser
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The "Understand this record" reader's chrome, verified visually. The reader was
 * rebuilt from `DossierScreen`/`ScreenHeader`/`SectionCard`/`RowItem`/`StatusTag` — the same pieces
 * every other redesigned "More · Records" screen is built from — and had no golden of its own.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RecordExplanationRedesignTest {
    @get:Rule val compose = createComposeRule()
    private val gson = Gson()
    private val family = "20000000-0000-4000-8000-000000000001"
    private val record = "10000000-0000-4000-8000-000000000001"
    private val explanationId = "40000000-0000-4000-8000-000000000001"
    private val base = "families/$family/record-explanations"
    private val fixture by lazy {
        JsonParser.parseString(requireNotNull(javaClass.classLoader?.getResource("record_explanations_v1.json")).readText()).asJsonObject
    }
    private fun case(index: Int) = fixture["cases"].asJsonArray[index].asJsonObject
    private val session get() = testSession(featureFlags = com.dossiermd.ui.TEST_FEATURE_FLAGS + ("record_explanations" to true)).copy(activeFamilyId = family)
    private lateinit var api: FakeApi

    /** A populated result with every section the "About this explanation" reader renders — a
     *  summary, a defined term, a plan and a question with a saved-question chip — so the capture
     *  shows every `SectionCard` the reader composes, not just the summary. */
    private fun populatedExplanation(): ExplanationOut {
        val out = gson.fromJson(case(0)["explanation"], ExplanationOut::class.java)
        val result = out.result!!
        val block = result.sources.first().blocks.first()
        val statements = listOf(
            ExplanationStatement(listOf(block.id), ExplanationStatementSection.summary, "The record describes condition X as possible, not confirmed."),
            ExplanationStatement(listOf(block.id), ExplanationStatementSection.next_steps, "Follow up with a cardiology review in six weeks."),
            ExplanationStatement(listOf(block.id), ExplanationStatementSection.questions, "Should the current dose be reviewed at the next visit?"),
        )
        val term = ExplainedTerm(evidence_ids = listOf(block.id), reference_id = "ref-1", term = "Condition X")
        val reference = ReferenceDefinition(
            definition = "A working diagnosis pending further tests.", id = "ref-1",
            review_status = ReferenceDefinitionReviewStatus.clinical_reviewed, reviewed_on = "2026-06-01",
            source_title = "Clinical glossary", source_url = null, version = "v1",
        )
        return out.copy(result = result.copy(statements = statements, terms = listOf(term), references = listOf(reference), saved_question_indices = listOf(2)))
    }

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi()
            .on("$base/sources/record/$record", case(0)["source_preview"].toString())
            .on("$base/$explanationId", gson.toJson(populatedExplanation()))
            .on("$base/capability", """{"available":true}""")
            .on("families/$family/members", """[{"id":"30000000-0000-4000-8000-000000000001","display_name":"Robert Ellison","is_self":true}]""")
    }
    @After fun teardown() { OfflineState.markOnline(); api.stop() }

    private fun open(theme: ThemeMode = ThemeMode.LIGHT, fontScale: Float = 1f) {
        val repo = api.repository()
        compose.renderScreen(theme = theme, fontScale = fontScale) {
            RecordExplanation(repo, session, SourceRef(record, SourceKind.record)) {}
        }
        compose.awaitText("The record describes condition X as possible, not confirmed.")
        compose.awaitText("Follow up with a cardiology review in six weeks.")
        // The subject's name is its own members read; until it lands the reader says "Person in
        // this family", and the goldens caught one or the other from run to run.
        compose.awaitText("Robert Ellison")
        compose.waitForIdle()
    }

    @Test fun populatedReaderShowsEveryReaderSection() {
        open()
        compose.onNodeWithText("Possible condition X").assertIsDisplayed()
        compose.onNodeWithText("Original").assertIsDisplayed()
        compose.onNodeWithText("Saved appointment questions").assertIsDisplayed()
        // Capture the first fold (top of the reader) before scrolling
        // down to confirm the rest of the reader's sections are there too.
        compose.captureDialog("record-explanation-reader-redesign")
        compose.onNodeWithText("Using this record").performScrollTo().assertIsDisplayed()
    }

    @Test fun darkPopulatedReader() {
        open(theme = ThemeMode.DARK)
        compose.captureDialog("record-explanation-reader-redesign-dark")
    }

    @Test fun enlargedTextPopulatedReader() {
        open(fontScale = 2f)
        compose.captureDialog("record-explanation-reader-redesign-large-text")
    }
}
