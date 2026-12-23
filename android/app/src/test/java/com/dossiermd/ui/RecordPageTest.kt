package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.RecordOut
import com.dossiermd.ui.design.sectionReadError
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import java.time.LocalDate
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

/**
 * The record page, its "Linked documents" panel, the "Linked records" card and the condition chips
 * on a person's Documents card, as drawn. "None" shows only after a read landed: a failed or
 * pending read never says it. TWIN: iOS RecordPageTests.swift.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RecordPageTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val recordPath = "$base/records/condition-1"
    private val linksPath = "$recordPath/document-links"
    private val opened = mutableListOf<String>()

    private fun reset() {
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
    }

    @Before fun setup() {
        reset()
        api = FakeApi()
            .on("$base/members", "[$MEMBER]")
            .on("$base/members/mem-1", MEMBER)
            .on("$base/usage", "{}")
            .on(recordPath, ASTHMA)
            .on(linksPath, LINKS)
    }

    @After fun teardown() { api.stop(); reset() }

    private fun absent(vararg texts: String) = texts.forEach { compose.onNodeWithText(it).assertDoesNotExist() }

    /** The one clickable row or button that reads [text]. */
    private fun tap(text: String) {
        compose.settleFakeApi()
        compose.onNode(hasText(text) and hasClickAction()).performScrollTo().performClick()
    }

    // --- The record page and its linked documents ----------------------------------------------

    private fun recordPage(theme: ThemeMode = ThemeMode.LIGHT, documents: Boolean = true) {
        val repo = api.repository()
        val session = testSession(featureFlags = TEST_FEATURE_FLAGS + ("documents" to documents))
        compose.renderScreen(theme = theme) {
            RecordDetailScreen(repo, session, "condition-1", onBack = {},
                onOpenDocument = { opened += "document $it" }, onOpenCollection = { opened += "collection $it" })
        }
    }

    @Test fun recordPageShowsTheRecordAndOpensItsLinkedDocuments() {
        recordPage()
        listOf("Asthma", "Robert Ellison", "Condition", "Around 2015", "Worse in winter", "Clinic letter.pdf", "Chest CT")
            .forEach { compose.awaitText(it) }
        compose.onNodeWithText("2 files").assertExists()
        // A slice of the linked study is the study's row, not one of its own.
        absent("slice-1.dcm", NO_LINKED_DOCUMENTS, LINKED_DOCUMENTS_ERROR)
        compose.onNodeWithContentDescription("Back").assertHasClickAction()
        compose.capture("record-page")
        tap("Clinic letter.pdf")
        tap("Chest CT")
        assertEquals(listOf("document letter-1", "collection study-1"), opened)
    }

    @Test fun failedLinkedDocumentsKeepTheRecordAndNeverSayNone() {
        api.on(linksPath, REFUSED, 400)
        recordPage(ThemeMode.DARK)
        compose.awaitText(LINKED_DOCUMENTS_ERROR)
        compose.awaitText("Around 2015")
        absent(NO_LINKED_DOCUMENTS)
        compose.capture("record-page-documents-failed-dark")
        api.on(linksPath, "{}")
        tap("Try again")
        compose.awaitText(NO_LINKED_DOCUMENTS)
        absent(LINKED_DOCUMENTS_ERROR, "Try again")
    }

    @Test fun pendingLinkedDocumentsSayLoadingAndNeverSayNone() {
        val held = ControlledResponse()
        api.onMethodResponse(linksPath, "GET") { held.respond("{}") }
        recordPage()
        try {
            compose.awaitText("Around 2015")
            compose.waitUntil(5_000) { held.isPending }
            compose.onNodeWithText("Loading…").assertExists()
            absent(NO_LINKED_DOCUMENTS, LINKED_DOCUMENTS_ERROR)
        } finally {
            held.release()
        }
        compose.awaitText(NO_LINKED_DOCUMENTS)
        absent("Loading…")
    }

    @Test fun failedRecordCanBeReadAgainAndAMissingOneCannot() {
        api.on(recordPath, REFUSED, 400)
        recordPage()
        compose.awaitText(RECORD_READ_ERROR)
        absent(RECORD_NOT_FOUND)
        // The panel reads on its own.
        compose.awaitText("Clinic letter.pdf")
        api.on(recordPath, REFUSED, 404)
        tap("Try again")
        compose.awaitText(RECORD_NOT_FOUND)
        absent(RECORD_READ_ERROR, "Try again")
    }

    @Test fun recordPageHasNoDocumentsPanelWhileDocumentsAreOff() {
        recordPage(documents = false)
        compose.awaitText("Around 2015")
        compose.settleFakeApi()
        absent("Linked documents")
        assertTrue(api.requests.none { it == "GET $linksPath" })
    }

    // --- The "Linked records" card ---------------------------------------------------------------

    private var records by mutableStateOf<Result<List<RecordOut>>?>(null)

    private fun linkedRecords(linked: List<String>, writer: Boolean = false, onRetry: () -> Unit = {}) = compose.renderScreen {
        Column(Modifier.verticalScroll(rememberScrollState())) {
            LinkedRecordsCard(linked, "mem-1", "Robert Ellison", records, onRetry, onOpen = { opened += it.id },
                action = if (writer) ({ TextButton(onClick = {}) { Text("Link a record") } }) else null)
        }
    }

    @Test fun linkedRecordsCardSaysNotLinkedOnlyForAnItemWithNoLinks() {
        linkedRecords(listOf("condition-1"), onRetry = { records = Result.success(listOf(record(ASTHMA), record(OTHERS_ASTHMA))) })
        compose.onNodeWithText(LINKED_RECORDS_HEADING).assertExists()
        compose.onNodeWithText("Loading…").assertExists()
        absent(NOT_LINKED_YET)

        records = Result.failure(java.io.IOException("no answer"))
        compose.awaitText(sectionReadError("linked records"))
        absent(NOT_LINKED_YET, "Loading…")
        compose.capture("linked-records-failed")

        tap("Try again")
        compose.awaitText("Asthma · Robert Ellison")
        compose.onNodeWithText("Condition").assertExists()
        absent(NOT_LINKED_YET, sectionReadError("linked records"), "Try again")
        compose.capture("linked-records")
        tap("Asthma · Robert Ellison")
        assertEquals(listOf("condition-1"), opened)
    }

    @Test fun linkedRecordsCardWithNoLinksSaysSoWhateverTheRecordsReadDid() {
        records = Result.failure(java.io.IOException("no answer"))
        linkedRecords(emptyList())
        compose.onNodeWithText(NOT_LINKED_YET).assertExists()
        absent("Try again")
    }

    @Test fun linkedRecordsCardIsLeftOutWhenNoLinkResolves() {
        records = Result.success(listOf(record(OTHERS_ASTHMA)))
        linkedRecords(listOf("condition-9"))
        absent(LINKED_RECORDS_HEADING, NOT_LINKED_YET)
    }

    @Test fun linkedRecordsCardKeepsTheWritersActionWhenNoLinkResolves() {
        records = Result.success(listOf(record(OTHERS_ASTHMA)))
        linkedRecords(listOf("condition-9"), writer = true)
        compose.onNodeWithText(LINKED_RECORDS_HEADING).assertExists()
        compose.onNodeWithText("Link a record").assertHasClickAction()
        absent(NOT_LINKED_YET)
    }

    // --- The condition chips on a person's Documents card ------------------------------------------

    @Test fun personConditionChipsFilterThatPersonsDocuments() {
        api.on("$base/records", "[$ASTHMA,$MIGRAINE,$SURGERY,$OTHERS_ASTHMA]")
            .on("$base/documents", "[$LETTER,$SCAN]")
        val vm = testViewModel(api.repository())
        compose.renderScreen { PersonScreen(vm, testSession(), "mem-1", {}, today = LocalDate.of(2026, 9, 7)) }
        compose.awaitText("Docs")
        tap("Docs")
        compose.awaitText("Clinic letter.pdf")
        compose.awaitText("Migraine")

        val chip = { label: String -> compose.onNode(hasText(label) and isSelectable()) }
        // Conditions only, and only this person's: one "Asthma" chip, none for the operation.
        chip("Asthma").assertIsNotSelected()
        chip("Appendectomy").assertDoesNotExist()
        chip("All").assertIsSelected()

        tap("Asthma")
        chip("Asthma").assertIsSelected()
        chip("All").assertIsNotSelected()
        compose.onNodeWithText("Clinic letter.pdf").assertExists()
        absent("Head scan.pdf")
        compose.capture("person-document-conditions")

        tap("Asthma")
        tap("Migraine")
        compose.onNodeWithText("No documents match the filter.").assertExists()
        absent("Clinic letter.pdf", "Head scan.pdf", "No documents yet.")

        tap("All")
        chip("Migraine").assertIsNotSelected()
        compose.onNodeWithText("Clinic letter.pdf").assertExists()
        compose.onNodeWithText("Head scan.pdf").assertExists()
    }

    private fun record(json: String) = Gson().fromJson(json, RecordOut::class.java)

    private companion object {
        const val REFUSED = """{"detail":"Not now"}"""
        const val MEMBER = """{"id":"mem-1","display_name":"Robert Ellison","is_self":true}"""
        const val ASTHMA = """{"id":"condition-1","member_id":"mem-1","record_type":"condition","title":"Asthma","body":"Worse in winter","date_precision":"year","occurred_year":2015,"occurred_on_approximate":true}"""
        const val MIGRAINE = """{"id":"condition-2","member_id":"mem-1","record_type":"condition","title":"Migraine"}"""
        const val SURGERY = """{"id":"procedure-1","member_id":"mem-1","record_type":"procedure","title":"Appendectomy"}"""
        const val OTHERS_ASTHMA = """{"id":"condition-9","member_id":"mem-2","record_type":"condition","title":"Asthma"}"""
        const val LETTER = """{"id":"letter-1","member_id":"mem-1","filename":"Clinic letter.pdf","content_type":"application/pdf","document_type":"letter","document_date":"2026-09-01","scan_status":"clean","tags":[],"linked_record_ids":["condition-1"]}"""
        const val SCAN = """{"id":"scan-1","member_id":"mem-1","filename":"Head scan.pdf","content_type":"application/pdf","document_type":"imaging","document_date":"2026-08-01","scan_status":"clean","tags":[],"linked_record_ids":[]}"""
        const val SLICE = """{"id":"slice-1","member_id":"mem-1","collection_id":"study-1","filename":"slice-1.dcm","content_type":"application/dicom","document_type":"imaging","scan_status":"clean","tags":[],"linked_record_ids":[]}"""
        const val STUDY = """{"id":"study-1","member_id":"mem-1","name":"Chest CT","document_type":"imaging","document_count":2}"""
        const val LINKS = """{"documents":[$LETTER,$SLICE],"collections":[$STUDY]}"""
    }
}
