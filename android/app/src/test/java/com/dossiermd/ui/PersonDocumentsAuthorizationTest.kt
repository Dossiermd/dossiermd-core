package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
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

/** A rejected document request from Person must hide the whole profile, not only its row. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PersonDocumentsAuthorizationTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi

    @Before
    fun setup() {
        OfflineState.markOnline()
        api = FakeApi().strict()
            .on("$BASE/members/$MEMBER_ID", MEMBER)
            .on("$BASE/members", "[$MEMBER]")
            .on("$BASE/relationships", "[]")
            .on("$BASE/records", RECORDS)
            .on("$BASE/measurements", "[]")
            .on("$BASE/metric-ranges", "[]")
            .on("$BASE/lab-panels", "[]")
            .on("$BASE/lab-catalog", "[]")
            .on("$BASE/members/$MEMBER_ID/hereditary-risk", "[]")
            .on("$BASE/supplements", "[]")
            // The person page reads today's doses (RegimenDisplayOwner / dose state).
            .on("$BASE/supplement-intakes", "[]")
            .on("$BASE/documents", "[$DOCUMENT]")
            .on("$BASE/collections", "[]")
            .on("$BASE/sleep-entries", "[]")
            .on("$BASE/cycle-logs", "[]")
            .on("$BASE/pregnancies", "[]")
            .on("$BASE/cycle-preference", "{}", statusCode = 404)
            .on("$BASE/food-entries", "[]")
            .on("$BASE/nutrition-goal", "{}", statusCode = 404)
            .on("$BASE/workout-sessions", "[]")
            .on("$BASE/workout-goal", "{}", statusCode = 404)
            .on("$BASE/usage", "{}")
            .on("$BASE/care-providers", "[]")
            .on("$BASE/documents/$DOCUMENT_ID/content", "{}", statusCode = 401)
    }

    @After
    fun teardown() {
        OfflineState.markOnline()
        try {
            api.assertNoUnmatchedRequests()
        } finally {
            api.stop()
        }
    }

    @Test
    fun documentContent401HardCutsTheWholePersonAndRetryDoesNotReplayTheOpen() {
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            PersonScreen(
                vm = vm,
                session = testSession(),
                memberId = MEMBER_ID,
                onBack = {},
                showHouseholdRail = false,
            )
        }
        compose.awaitText(PERSON_NAME)
        compose.onNodeWithText("Docs", substring = false).performClick()
        compose.awaitText(DOCUMENT_TITLE)

        compose.onNodeWithText(DOCUMENT_TITLE, substring = false)
            .performScrollTo()
            .performClick()
        compose.awaitText("Could not load this person")
        assertEquals("the open read the content once", 1, contentReads())

        compose.onNodeWithText("Could not load this person", substring = false).assertExists()
        assertGone(PERSON_NAME, DOCUMENT_TITLE, RECORD_TITLE, "Docs", "Log manually")
        compose.onAllNodes(isDialog()).assertCountEquals(0)

        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(PERSON_NAME)
        compose.onNodeWithText("Docs", substring = false).performClick()
        compose.awaitText(DOCUMENT_TITLE)
        assertEquals("retry must not reopen rejected content", 1, contentReads())
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test
    fun physicianReportLink403HardCutsTheWholePersonAndRetryDoesNotReopenTheDialog() {
        api.on(REPORT_LINKS_PATH, "{}", statusCode = 403)
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            PersonScreen(
                vm = vm,
                session = testSession(),
                memberId = MEMBER_ID,
                onBack = {},
                showHouseholdRail = false,
            )
        }
        compose.awaitText(PERSON_NAME)
        compose.onNodeWithText("Docs", substring = false).performClick()
        compose.awaitText(DOCUMENT_TITLE)
        compose.onNodeWithText("Share documents with a physician", substring = false)
            .performScrollTo()
            .performClick()
        compose.waitUntilShowing(20_000) {
            reportLinkReads() == 1 &&
                compose.onAllNodesWithText("Could not load this person", substring = false)
                    .fetchSemanticsNodes().isNotEmpty()
        }

        compose.onNodeWithText("Could not load this person", substring = false).assertExists()
        assertGone(
            PERSON_NAME,
            DOCUMENT_TITLE,
            RECORD_TITLE,
            "Docs",
            "Share documents with a physician",
            DoctorSharingCopy.ENTRY,
        )
        compose.onAllNodesWithTag("doctor.flow").assertCountEquals(0)
        compose.onAllNodes(isDialog()).assertCountEquals(0)

        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(PERSON_NAME)
        compose.onNodeWithText("Docs", substring = false).performClick()
        compose.awaitText(DOCUMENT_TITLE)
        assertEquals("retry must not reopen rejected report sharing", 1, reportLinkReads())
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test
    // The canonical flow's only POST is the review preview (the mint is
    // held), and that document-origin read still reports through onDocumentReadFailure.
    fun physicianReportReview401HardCutsTheWholePersonAndRetryDoesNotReplayTheWrite() {
        api.on(REPORT_LINKS_PATH, "[]")
            .onMethod(REPORT_PREVIEW_PATH, "POST", "{}", statusCode = 401)
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            PersonScreen(
                vm = vm,
                session = testSession(),
                memberId = MEMBER_ID,
                onBack = {},
                showHouseholdRail = false,
            )
        }
        compose.awaitText(PERSON_NAME)
        compose.onNodeWithText("Docs", substring = false).performClick()
        compose.awaitText(DOCUMENT_TITLE)
        compose.onNodeWithText("Share documents with a physician", substring = false)
            .performScrollTo()
            .performClick()
        compose.onAllNodesWithTag("doctor.flow").assertCountEquals(1)
        compose.waitUntil(5_000) { compose.onAllNodes(hasText(DoctorSharingCopy.CONTINUE, substring = false) and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(DoctorSharingCopy.CONTINUE, substring = false).performClick()
        compose.onNodeWithText(ReportReviewCopy.REVIEW_ACTION, substring = false).performClick()
        compose.waitUntilShowing(20_000) {
            reportPreviewWrites() == 1 &&
                compose.onAllNodesWithText("Could not load this person", substring = false)
                    .fetchSemanticsNodes().isNotEmpty()
        }

        compose.onNodeWithText("Could not load this person", substring = false).assertExists()
        assertGone(PERSON_NAME, DOCUMENT_TITLE, RECORD_TITLE, "Docs", ReportReviewCopy.REVIEW_ACTION)
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onAllNodesWithTag("doctor.flow").assertCountEquals(0)

        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(PERSON_NAME)
        assertEquals("retry must never resend a rejected review", 1, reportPreviewWrites())
        assertEquals("no mint", 0, reportLinkWrites())
    }

    private fun contentReads() = api.requests.count {
        it == "GET $BASE/documents/$DOCUMENT_ID/content"
    }

    private fun reportLinkReads() = api.requests.count {
        it == "GET $REPORT_LINKS_PATH"
    }

    private fun reportPreviewWrites() = api.requests.count {
        it == "POST $REPORT_PREVIEW_PATH"
    }

    private fun reportLinkWrites() = api.requests.count {
        it == "POST $REPORT_LINKS_PATH"
    }

    private fun assertGone(vararg values: String) {
        values.forEach { value ->
            compose.onAllNodesWithText(value, substring = true, useUnmergedTree = true)
                .assertCountEquals(0)
        }
    }

    private companion object {
        const val BASE = "families/$FAMILY_ID"
        const val MEMBER_ID = "mem-1"
        const val REPORT_LINKS_PATH = "$BASE/members/$MEMBER_ID/report-links"
        const val REPORT_PREVIEW_PATH = "$BASE/members/$MEMBER_ID/report-preview"
        const val DOCUMENT_ID = "person-private-document"
        const val PERSON_NAME = "Zelda Confidential"
        const val DOCUMENT_TITLE = "Person_private_discharge.pdf"
        const val RECORD_TITLE = "Person private asthma evidence"
        const val MEMBER =
            """{"id":"mem-1","display_name":"Zelda Confidential","relationship_label":"Self","is_self":true}"""
        const val RECORDS =
            """[{"id":"person-private-record","member_id":"mem-1","record_type":"condition","title":"Person private asthma evidence","date":"2026-09-03","data":{}}]"""
        const val DOCUMENT =
            """{"id":"person-private-document","member_id":"mem-1","filename":"Person_private_discharge.pdf","content_type":"application/pdf","scan_status":"clean","document_type":"discharge_summary","document_date":"2026-09-03","size_bytes":4096,"parse_status":"parsed","linked_record_ids":["person-private-record"],"tags":[],"exclude_from_processing":false}"""
    }
}
