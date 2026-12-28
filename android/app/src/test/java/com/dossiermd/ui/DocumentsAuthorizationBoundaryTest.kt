package com.dossiermd.ui

import androidx.activity.OnBackPressedDispatcher
import androidx.activity.compose.LocalOnBackPressedDispatcherOwner
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session
import java.io.File
import java.io.IOException
import java.util.concurrent.atomic.AtomicInteger
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody
import okhttp3.ResponseBody.Companion.toResponseBody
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
import retrofit2.HttpException
import retrofit2.Response

/**
 * Authorization ownership at Documents' nested read boundaries. Metadata is deliberately unique:
 * once access is rejected, none of the filename, person, linked-record, list, pane, or dialog
 * content may remain in any Compose root. Screen recovery may replay only the library reads.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DocumentsAuthorizationBoundaryTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi

    @Before
    fun setup() {
        ActivePerson.memberId = MEMBER_ID
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        api = installLibrary(FakeApi().strict())
    }

    @After
    fun teardown() {
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        try {
            api.assertNoUnmatchedRequests()
        } finally {
            api.stop()
        }
    }

    @Test
    fun compactDirectPdf401HardCutsFilenamePersonAndLinkedRecord() {
        compactPdfAuthorizationHardCut(wrapped = false)
    }

    @Test
    fun compactWrappedPdf401HardCutsFilenamePersonAndLinkedRecord() {
        compactPdfAuthorizationHardCut(wrapped = true)
    }

    @Test
    fun directEntryRetryReplacesTheRejectedDetailInsteadOfLeavingItUnderTheLibrary() {
        // Back lands on Today, so every read Today makes is fixtured (the API is strict).
        api.on("$BASE/documents/$PDF_ID", "{}", statusCode = 401)
            .on("$BASE/measurements", "[]")
            .on("$BASE/events", "[]")
            .on("$BASE/supplements", "[]")
            .on("$BASE/supplement-intakes", "[]")
            .on("$BASE/treatment-cycles", "[]")
            .on("$BASE/sleep-entries", "[]")
            .on("$BASE/metric-ranges", "[]")
            .on("$BASE/nutrition-goal", """{"member_id":"mem-1"}""")
            .on("$BASE/food-entries", "[]")
            .on("$BASE/workout-sessions", "[]")
            .on("$BASE/cycle-logs", "[]")
            .on("$BASE/pregnancies", "[]")
            .on("$BASE/cycle-preference", """{"member_id":"mem-1"}""")
            .on("$BASE/newborn-logs", "[]")
        lateinit var back: OnBackPressedDispatcher
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            back = LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            MainShell(
                vm,
                AuthState.LoggedIn(session()),
                foregroundServices = false,
                initialDestination = "document/$PDF_ID",
            )
        }
        compose.awaitText(AUTH_ERROR_TITLE)

        compose.onNodeWithText("Try again", substring = false).performClick()
        awaitLibrary()
        // The direct-entry mount's own animated enter transition composes this route's content
        // twice in Robolectric before it settles (a pre-existing NavHost/AnimatedContent artifact,
        // unrelated to Back) — so the rejected document is already read twice by this point. What
        // this test actually guards is Back specifically: it must not add a THIRD read by
        // re-entering the rejected route, so snapshot the count here rather than assume it started
        // at exactly one.
        val readsBeforeBack = api.requests.count { it == "GET $BASE/documents/$PDF_ID" }
        compose.runOnIdle { back.onBackPressed() }

        // Documents is now a clean root. Its Back policy goes to Today; the rejected detail must
        // not be underneath it and must not issue another metadata read. ("Edit Today" is Today's
        // last line, drawn whatever its cards hold.)
        compose.awaitText("Edit Today")
        compose.onNodeWithText(AUTH_ERROR_TITLE, substring = false).assertDoesNotExist()
        assertEquals(
            "Back must not re-enter the rejected direct-entry route",
            readsBeforeBack,
            api.requests.count { it == "GET $BASE/documents/$PDF_ID" },
        )
    }

    @Test
    fun wideDicomContent401HardCutsBothPanesAndRetryOnlyReloadsTheLibrary() {
        api.on(contentPath(DICOM_FIRST_ID), "{}", statusCode = 401)
        render(api.repository(), widthDp = 840)
        awaitLibrary()

        row(COLLECTION_TITLE).performClick()
        compose.awaitText(DICOM_FIRST_FILENAME)
        compose.onNodeWithText("View image series (2 slices)", substring = false).performClick()
        compose.waitUntil(20_000) {
            contentReads(DICOM_FIRST_ID) == 1 &&
                (compose.countOf(AUTH_ERROR_TITLE) > 0 || compose.countOf("Couldn't load this slice.") > 0)
        }

        compose.onNodeWithText(AUTH_ERROR_TITLE, substring = false).assertExists()
        assertGone(
            PDF_TITLE,
            COLLECTION_TITLE,
            DICOM_FIRST_FILENAME,
            LINKED_RECORD_TITLE,
            PERSON_FIRST_NAME,
            // The slice position is the header subtitle now ("n / m"), not a body line.
            "1 / 2",
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)

        val documentReadsBefore = api.requests.count { it == "GET $BASE/documents" }
        val collectionReadsBefore = api.requests.count { it == "GET $BASE/collections" }
        api.on("$BASE/documents", "[$PDF_DOCUMENT]", bodyDelayMs = RETRY_DELAY_MS)
            .on("$BASE/collections", "[$COLLECTION]", bodyDelayMs = RETRY_DELAY_MS)
        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.waitUntil(20_000) {
            api.requests.count { it == "GET $BASE/documents" } > documentReadsBefore &&
                api.requests.count { it == "GET $BASE/collections" } > collectionReadsBefore
        }
        assertGone(PDF_TITLE, COLLECTION_TITLE, PERSON_FIRST_NAME, LINKED_RECORD_TITLE)
        awaitLibrary()
        row(PDF_TITLE).assertIsNotSelected()
        row(COLLECTION_TITLE).assertIsNotSelected()
        assertEquals("authorization retry must not replay DICOM content", 1, contentReads(DICOM_FIRST_ID))
        assertOnlyGets()
    }

    @Test
    fun wideShareLinkLoad403ClosesDialogHardCutsBothPanesAndRetriesReadOnly() {
        api.on(shareLinksPath(), "{}", statusCode = 403, bodyDelayMs = 1_000)
        render(api.repository(), widthDp = 840)
        awaitLibrary()

        row(PDF_TITLE).performClick()
        compose.awaitText(LINKED_RECORD_TITLE)
        row(PDF_TITLE).performTouchInput { longClick() }
        compose.awaitText("Share with a temporary link")
        compose.onNodeWithText("Share with a temporary link", substring = false).performClick()
        compose.awaitText("Share document")
        compose.onNodeWithText("Manage active links", substring = false).performClick()
        compose.waitUntil(20_000) {
            shareLinkReads() == 1 &&
                (compose.countOf(AUTH_ERROR_TITLE) > 0 || compose.countOf("Couldn't load") > 0)
        }

        compose.onNodeWithText(AUTH_ERROR_TITLE, substring = false).assertExists()
        assertGone(
            PDF_TITLE,
            PDF_FILENAME,
            COLLECTION_TITLE,
            LINKED_RECORD_TITLE,
            PERSON_FIRST_NAME,
            "Share document",
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)

        compose.onNodeWithText("Try again", substring = false).performClick()
        awaitLibrary()
        row(PDF_TITLE).assertIsNotSelected()
        row(COLLECTION_TITLE).assertIsNotSelected()
        assertEquals("authorization retry must not reopen or reload the share dialog", 1, shareLinkReads())
        assertOnlyGets()
    }

    @Test
    fun wideShareLinkCreate403HardCutsBothPanesAndRetryDoesNotReplayTheWrite() {
        api.onMethod("${shareLinksPath()}/prepare", "POST", "{}", statusCode = 403)
        render(api.repository(), widthDp = 840)
        awaitLibrary()

        row(PDF_TITLE).performTouchInput { longClick() }
        compose.awaitText("Share with a temporary link")
        compose.onNodeWithText("Share with a temporary link", substring = false).performClick()
        compose.awaitText("Share document")
        compose.onNodeWithText("Create link", substring = false).performClick()
        compose.waitUntil(20_000) {
            api.requests.count { it == "POST ${shareLinksPath()}/prepare" } == 1 &&
                compose.countOf(AUTH_ERROR_TITLE) > 0
        }

        compose.onNodeWithText(AUTH_ERROR_TITLE, substring = false).assertExists()
        assertGone(
            PDF_TITLE,
            PDF_FILENAME,
            COLLECTION_TITLE,
            LINKED_RECORD_TITLE,
            PERSON_FIRST_NAME,
            "Share document",
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)

        compose.onNodeWithText("Try again", substring = false).performClick()
        awaitLibrary()
        assertEquals(
            "authorization retry must not recreate a share link",
            1,
            api.requests.count { it == "POST ${shareLinksPath()}/prepare" },
        )
    }

    @Test
    fun wideRecordUnlink401HardCutsBothPanesAndRetryDoesNotReplayTheWrite() {
        val unlinkPath = "$BASE/documents/$PDF_ID/links/private-record"
        api.onMethod(unlinkPath, "DELETE", "", statusCode = 401)
        render(api.repository(), widthDp = 840)
        awaitLibrary()

        row(PDF_TITLE).performTouchInput { longClick() }
        compose.awaitText("Link to a condition / record")
        compose.onNodeWithText("Link to a condition / record", substring = false).performClick()
        compose.awaitText("Linked records")
        compose.onNodeWithText("$LINKED_RECORD_TITLE · Condition", substring = false)
            .performClick()
        compose.waitUntil(20_000) {
            api.requests.count { it == "DELETE $unlinkPath" } == 1 &&
                compose.countOf(AUTH_ERROR_TITLE) > 0
        }

        compose.onNodeWithText(AUTH_ERROR_TITLE, substring = false).assertExists()
        assertGone(
            PDF_TITLE,
            PDF_FILENAME,
            COLLECTION_TITLE,
            LINKED_RECORD_TITLE,
            PERSON_FIRST_NAME,
            "Linked records",
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)

        compose.onNodeWithText("Try again", substring = false).performClick()
        awaitLibrary()
        assertEquals(
            "authorization retry must not unlink the record again",
            1,
            api.requests.count { it == "DELETE $unlinkPath" },
        )
    }

    @Test
    fun documentUpload401HardCutsTheLibraryWithoutEscapingTheDialogCoroutine() {
        val upload = File.createTempFile("dossiermd-auth-upload-", ".pdf").apply {
            writeText("private upload")
        }
        val picker = object : androidx.activity.result.ActivityResultRegistryOwner {
            override val activityResultRegistry =
                object : androidx.activity.result.ActivityResultRegistry() {
                    override fun <I, O> onLaunch(
                        requestCode: Int,
                        contract: androidx.activity.result.contract.ActivityResultContract<I, O>,
                        input: I,
                        options: androidx.core.app.ActivityOptionsCompat?,
                    ) {
                        dispatchResult(requestCode, android.net.Uri.fromFile(upload))
                    }
                }
        }
        api.onMethod("$BASE/documents", "POST", "{}", statusCode = 401)

        try {
            val vm = testViewModel(api.repository())
            compose.renderScreen {
                androidx.compose.runtime.CompositionLocalProvider(
                    androidx.activity.compose.LocalActivityResultRegistryOwner provides picker,
                ) {
                    DocumentsScreen(vm, session(), onOpenCollection = {})
                }
            }
            awaitLibrary()

            compose.onNodeWithText("Upload", substring = false).performClick()
            compose.awaitText("Add a document")
            compose.onNodeWithText("Choose file", substring = false).performClick()
            compose.awaitText("Ready to upload: Selected file")
            compose.onNode(
                hasText("Upload", substring = false) and hasAnyAncestor(isDialog()),
            ).performClick()
            compose.waitUntil(20_000) {
                api.requests.count { it == "POST $BASE/documents" } == 1 &&
                    compose.countOf(AUTH_ERROR_TITLE) > 0
            }

            compose.onNodeWithText(AUTH_ERROR_TITLE, substring = false).assertExists()
            assertGone(PDF_TITLE, COLLECTION_TITLE, PDF_FILENAME, "Add a document")
            compose.onAllNodes(isDialog()).assertCountEquals(0)

            compose.onNodeWithText("Try again", substring = false).performClick()
            awaitLibrary()
            assertEquals(
                "authorization retry must never replay the upload",
                1,
                api.requests.count { it == "POST $BASE/documents" },
            )
        } finally {
            upload.delete()
        }
    }

    private fun compactPdfAuthorizationHardCut(wrapped: Boolean) {
        val wrappedCalls = AtomicInteger(0)
        val repo = if (wrapped) {
            repositoryWrappingPdfContent401(wrappedCalls)
        } else {
            api.on(contentPath(PDF_ID), "{}", statusCode = 401)
            api.repository()
        }
        render(repo, widthDp = 839)
        awaitLibrary()

        compose.onNodeWithText(PDF_TITLE, substring = false).performClick()
        compose.awaitText(LINKED_RECORD_TITLE)
        compose.awaitText(PERSON_FIRST_NAME)
        compose.onNodeWithText("Manage document", substring = false).performScrollTo().performClick()
        compose.awaitText(PDF_FILENAME)
        compose.onNodeWithText("Load PDF preview", substring = false).performScrollTo().performClick()
        compose.waitUntil(20_000) {
            val attempts = if (wrapped) wrappedCalls.get() else contentReads(PDF_ID)
            attempts == 1 &&
                (compose.countOf(AUTH_ERROR_TITLE) > 0 || compose.countOf("Preview unavailable") > 0)
        }

        compose.onNodeWithText(AUTH_ERROR_TITLE, substring = false).assertExists()
        assertGone(
            PDF_TITLE,
            PDF_FILENAME,
            PERSON_FIRST_NAME,
            LINKED_RECORD_TITLE,
            "Load PDF preview",
            "Preview unavailable",
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertEquals(1, if (wrapped) wrappedCalls.get() else contentReads(PDF_ID))
        assertOnlyGets()
    }

    private fun repositoryWrappingPdfContent401(calls: AtomicInteger): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun documentContent(familyId: String, documentId: String): ResponseBody {
                if (familyId == FAMILY_ID && documentId == PDF_ID) {
                    calls.incrementAndGet()
                    throw IOException("wrapped PDF authorization rejection", httpRejection(401))
                }
                return raw.documentContent(familyId, documentId)
            }
        })
        return repo
    }

    private fun render(repo: DossierMDRepository, widthDp: Int) {
        val vm = testViewModel(repo)
        compose.renderScreen(widthDp = widthDp, heightDp = 900) {
            MainShell(
                vm,
                AuthState.LoggedIn(session()),
                foregroundServices = false,
                initialDestination = Dest.Documents.route,
            )
        }
    }

    private fun session(): Session {
        val base = testSession()
        return base.copy(
            featureFlags = mapOf(
                "documents" to true,
                "support" to false,
                "imaging_viewer" to true,
            ),
        )
    }

    private fun awaitLibrary() {
        compose.awaitText(PDF_TITLE)
        compose.awaitText(COLLECTION_TITLE)
    }

    private fun row(title: String) =
        compose.onNode(hasText(title, substring = false) and isSelectable())

    private fun assertGone(vararg texts: String) {
        texts.forEach { text ->
            compose.onAllNodesWithText(text, substring = true, useUnmergedTree = true)
                .assertCountEquals(0)
        }
    }

    private fun contentReads(documentId: String) =
        api.requests.count { it == "GET ${contentPath(documentId)}" }

    private fun shareLinkReads() =
        api.requests.count { it == "GET ${shareLinksPath()}" }

    private fun assertOnlyGets() {
        assertTrue(
            "authorization recovery may issue only reads: ${api.requests.joinToString()}",
            api.requests.all { it.startsWith("GET ") },
        )
    }

    private fun httpRejection(code: Int) = HttpException(
        Response.error<Any>(
            code,
            // DossierMD answers every error as JSON; without the type this reads as an appliance's
            // rejection (OfflinePolicy.isApiRejection) and never hard-cuts.
            """{"detail":"session rejected"}""".toResponseBody("application/json".toMediaType()),
        ),
    )

    private fun installLibrary(api: FakeApi): FakeApi = api
        .on("$BASE/members", MEMBERS)
        .on("$BASE/notifications", "[]")
        .on("$BASE/usage", "{}")
        // The person page's vital tiles read the measurement summary; none has a range here.
        .onSummaryPolicies(FAMILY_ID) { _, _ -> null }
        .on("$BASE/records", RECORDS)
        .on("$BASE/documents", "[$PDF_DOCUMENT]")
        .on("$BASE/collections", "[$COLLECTION]")
        .on("$BASE/documents/$PDF_ID", PDF_DOCUMENT)
        .on("$BASE/collections/$COLLECTION_ID", COLLECTION_DETAIL)
        .on(shareLinksPath(), "[]")
        .on("$BASE/care-providers", "[]")
        .on("support/tickets", "[]")

    private fun contentPath(documentId: String) = "$BASE/documents/$documentId/content"

    private fun shareLinksPath() = "$BASE/documents/$PDF_ID/share-links"

    private companion object {
        const val BASE = "families/$FAMILY_ID"
        const val MEMBER_ID = "mem-1"
        const val PDF_ID = "private-pdf"
        const val PDF_FILENAME = "Authorization-only discharge.pdf"
        const val PDF_TITLE = "Authorization only discharge"
        const val PERSON_FIRST_NAME = "Zelda"
        const val LINKED_RECORD_TITLE = "Authorization-only asthma evidence"
        const val COLLECTION_ID = "private-study"
        const val COLLECTION_TITLE = "Authorization-only imaging study"
        const val DICOM_FIRST_ID = "private-slice-one"
        const val DICOM_FIRST_FILENAME = "authorization-slice-one.dcm"
        const val AUTH_ERROR_TITLE = "Could not load documents"
        const val RETRY_DELAY_MS = 750L

        val MEMBERS = """
            [
              {"id":"mem-1","display_name":"Zelda Confidential","is_self":true}
            ]
        """.trimIndent()

        val RECORDS = """
            [
              {"id":"private-record","member_id":"mem-1","record_type":"condition","title":"Authorization-only asthma evidence","date":"2026-09-03","data":{}}
            ]
        """.trimIndent()

        val PDF_DOCUMENT = """
            {
              "id":"private-pdf",
              "member_id":"mem-1",
              "filename":"Authorization-only discharge.pdf",
              "content_type":"application/pdf","scan_status":"clean",
              "document_type":"discharge_summary",
              "document_date":"2026-09-03",
              "size_bytes":4096,
              "parse_status":"parsed",
              "linked_record_ids":["private-record"],
              "tags":[],
              "exclude_from_processing":false
            }
        """.trimIndent()

        val COLLECTION = """
            {
              "id":"private-study",
              "member_id":"mem-1",
              "name":"Authorization-only imaging study",
              "document_type":"imaging",
              "collection_date":"2026-09-04",
              "document_count":2,
              "size_bytes":12288,
              "linked_record_ids":[]
            }
        """.trimIndent()

        val COLLECTION_DETAIL = """
            {
              "id":"private-study",
              "member_id":"mem-1",
              "name":"Authorization-only imaging study",
              "document_type":"imaging",
              "collection_date":"2026-09-04",
              "document_count":2,
              "size_bytes":12288,
              "linked_record_ids":[],
              "documents":[
                {
                  "id":"private-slice-one",
                  "member_id":"mem-1",
                  "collection_id":"private-study",
                  "filename":"authorization-slice-one.dcm",
                  "content_type":"application/dicom","scan_status":"clean",
                  "document_type":"imaging",
                  "document_date":"2026-09-04",
                  "size_bytes":6144,
                  "parse_status":"parsed",
                  "linked_record_ids":[],
                  "tags":[],
                  "exclude_from_processing":false
                },
                {
                  "id":"private-slice-two",
                  "member_id":"mem-1",
                  "collection_id":"private-study",
                  "filename":"authorization-slice-two.dcm",
                  "content_type":"application/dicom","scan_status":"clean",
                  "document_type":"imaging",
                  "document_date":"2026-09-04",
                  "size_bytes":6144,
                  "parse_status":"parsed",
                  "linked_record_ids":[],
                  "tags":[],
                  "exclude_from_processing":false
                }
              ]
            }
        """.trimIndent()
    }
}
