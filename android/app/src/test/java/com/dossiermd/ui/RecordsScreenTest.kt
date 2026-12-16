package com.dossiermd.ui

import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MemberDto
import com.dossiermd.data.Session
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RecordsScreenTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val memberId = "mem-1"
    private val member = MemberDto(id = memberId, display_name = "Robert Ellison")

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi()
            .on(
                "$base/records",
                """[
                    {"id":"rec-1","member_id":"$memberId","record_type":"condition","title":"Hypertension","ended_on":null},
                    {"id":"rec-2","member_id":"$memberId","record_type":"condition","title":"Type 2 diabetes","ended_on":null},
                    {"id":"rec-3","member_id":"$memberId","record_type":"allergy","title":"Penicillin","ended_on":null}
                ]""",
            )
            .on(
                "$base/supplements",
                """[
                    {"id":"sup-1","member_id":"$memberId","kind":"medication","name":"Metformin","active":true,"course_complete":false,"frequency":"daily"},
                    {"id":"sup-2","member_id":"$memberId","kind":"medication","name":"Lisinopril","active":true,"course_complete":false,"frequency":"daily"},
                    {"id":"sup-3","member_id":"$memberId","kind":"medication","name":"Atorvastatin","active":true,"course_complete":false,"frequency":"daily"}
                ]""",
            )
            .on(
                "$base/lab-panels",
                """[{"id":"panel-1","member_id":"$memberId","panel_type":"hba1c","panel_name":"HbA1c","collected_on":"2026-08-02","results":[]}]""",
            )
            .on("$base/documents", "[${document("doc-1")}]")
    }

    @After fun close() { api.stop(); OfflineState.markOnline() }

    private fun document(id: String) =
        """{"id":"$id","member_id":"$memberId","filename":"report.pdf","content_type":"application/pdf","size_bytes":1024,"document_type":"lab","linked_record_ids":[]}"""

    private fun render(session: Session = testSession(), onOpen: (String) -> Unit = {}) {
        compose.renderScreen {
            RecordsScreen(api.repository(), session, memberId, member, solo = false, onOpen = onOpen)
        }
    }

    @Test fun viewerNeverReadsInboxCountsOrShowsAnUnavailableInboxSummary() {
        api.on("$base/inbox/counts", "{}", statusCode = 403)
        render(session = testSession(role = "viewer", featureFlags = TEST_FEATURE_FLAGS + ("email_in" to true)))
        compose.awaitText("Conditions")
        compose.awaitText("1 file")
        assertTrue(api.requests.none { it == "GET $base/inbox/counts" })
        compose.onNodeWithText("Inbox", substring = false).assertDoesNotExist()
    }

    @Test fun theStripCountsFromOneSuccessfulReadEach() {
        render()
        compose.awaitText("Conditions")
        compose.onNode(hasText("Conditions") and hasText("2") and hasClickAction()).assertExists()
        compose.onNode(hasText("Allergies") and hasText("1") and hasClickAction()).assertExists()
        compose.onNode(hasText("Current medicines") and hasText("3") and hasClickAction()).assertExists()
        compose.onNodeWithText("Hypertension, Type 2 diabetes").assertExists()
        // Allergies moved out of the primary list; the contextual strip still reads the same
        // records once, alongside one medicines read. Neither count may start its own fetch.
        assertEquals(1, api.requests.count { it == "GET $base/records" })
        assertEquals(1, api.requests.count { it == "GET $base/supplements" })
    }

    @Test fun aFailedRecordsReadNeverShowsZero() {
        api.on("$base/records", "boom", statusCode = 500)
        render()
        compose.awaitText("Try again")
        compose.onNodeWithText("0").assertDoesNotExist()
    }

    @Test fun theProfileRowOpensThePersonPage() {
        var opened: String? = null
        render(onOpen = { opened = it })
        compose.awaitText("Profile & emergency info")
        compose.onNodeWithText("Profile & emergency info").performClick()
        assertEquals("person/mem-1", opened)
    }

    @Test fun switchedOffRecordsVanish() {
        render(session = testSession().withHidden("genetics"))
        compose.awaitText("Lab results")
        compose.onNodeWithText("Genetics").assertDoesNotExist()
    }

    @Test fun recordsGolden() {
        render()
        compose.awaitText("Conditions")
        compose.awaitNoLoader()
        compose.shows("Profile & emergency info")
        compose.capture("screen-records")
    }

    // --- Regressions ---

    @Test fun medicationsHiddenNeverShowsAFalseZero() {
        // The person HAS active medications on /supplements (default fixture, 3 active) — the
        // point is that hiding the page must never state "0" for a fact nobody read.
        render(session = testSession().withHidden("medications"))
        compose.awaitText("Conditions")
        compose.onNodeWithText("Current medicines").assertDoesNotExist()
        assertTrue(compose.countOf("Conditions") > 0)
        assertTrue(compose.countOf("Allergies") > 0)
    }

    @Test fun documentsRowShowsTheLiveFileCount() {
        api.on("$base/documents", "[${document("doc-1")},${document("doc-2")}]")
        render()
        compose.awaitText("2 files")
    }

    @Test fun documentsSummaryFailureSaysUnavailable() {
        api.on("$base/documents", "boom", statusCode = 500)
        render()
        compose.awaitText("Summary unavailable · open details")
    }

    // Allergies remains a contextual strip/person/history action. The primary Medical
    // history row must still report its failed read, never an empty-data claim.
    @Test fun medicalHistoryRowReportsFailureAndAllergiesStaysContextual() {
        api.on("$base/records", "boom", statusCode = 500)
        render()
        compose.awaitText("Try again")
        assertEquals(1, compose.countOf("Summary unavailable · open details"))
        compose.onNodeWithText("No open conditions recorded").assertDoesNotExist()
        compose.onNodeWithText("No allergies recorded").assertDoesNotExist()
        compose.onNode(hasText("Allergies") and hasClickAction()).assertDoesNotExist()
    }

    @Test fun stripCellOpensThePersonScopedRoute() {
        var opened: String? = null
        render(onOpen = { opened = it })
        // Waiting for Conditions proves the strip has resolved to its three cells.
        compose.awaitText("Conditions")
        // The contextual Allergies cell retains its person-scoped read route.
        compose.onNode(hasText("Allergies") and hasText("1")).performClick()
        assertEquals("allergies/$memberId", opened)
    }

    /**
     * The strip's three cells are one height when "Current medicines" wraps. Up to
     * 1.3× type they sit in a row, and a two-line label made its cell taller than the other two. (Past
     * 1.3× the strip stacks, full width, where no label wraps.)
     */
    @Test fun theStripCellsShareOneHeightWhenALabelWraps() {
        compose.renderScreen(widthDp = 360, fontScale = 1.3f) {
            RecordsScreen(api.repository(), testSession(), memberId, member, solo = false, onOpen = {})
        }
        compose.awaitText("Current medicines")
        fun cellHeight(label: String) = compose.onNode(
            SemanticsMatcher("click label $label") {
                it.config.getOrNull(androidx.compose.ui.semantics.SemanticsActions.OnClick)?.label == "Open $label"
            },
        ).fetchSemanticsNode().boundsInRoot.height
        val heights = listOf("Conditions", "Allergies", "Current medicines").map(::cellHeight)
        assertEquals("one height for the strip: $heights", 1, heights.distinct().size)
    }

    /** A personal-declutter session for the visibility test (Settings → Menu features). */
    private fun Session.withHidden(vararg keys: String) = copy(me = me.copy(hidden_features = keys.toList()))
}
