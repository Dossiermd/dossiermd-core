package com.dossiermd.ui.screens

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.text.TextLayoutResult
import com.dossiermd.ui.performClick
import com.dossiermd.ui.performScrollTo
import com.dossiermd.data.ApiService
import com.dossiermd.data.CollectionOut
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.UsageOut
import com.dossiermd.ui.*
import com.dossiermd.ui.design.ScreenTitleVariant
import com.dossiermd.ui.theme.ThemeMode
import kotlinx.coroutines.CompletableDeferred
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DocumentsRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    // The server always sends scan_status; a missing one reads as unavailable (isFileServable).
    private val document = """{"id":"doc-1","member_id":"mem-1","filename":"Discharge summary.pdf","content_type":"application/pdf","document_type":"discharge_summary","document_date":"2026-09-01","size_bytes":4000000,"extracted_count":2,"parse_status":"parsed","linked_record_ids":[],"tags":[],"exclude_from_processing":false,"scan_status":"clean"}"""
    private val lab = """{"id":"doc-lab","member_id":"mem-1","filename":"HbA1c panel — Meridian.pdf","content_type":"application/pdf","document_type":"lab_report","document_date":"2026-08-24","size_bytes":1000000,"parse_status":"parsed","linked_record_ids":[],"tags":[],"exclude_from_processing":false,"scan_status":"clean"}"""
    private val letter = """{"id":"doc-letter","member_id":"mem-4","filename":"Referral letter — cardiology.pdf","content_type":"application/pdf","document_type":"letter","document_date":"2026-07-02","size_bytes":2000000,"parse_status":"parsed","linked_record_ids":[],"tags":[],"exclude_from_processing":false,"scan_status":"clean"}"""
    private val photo = """{"id":"doc-photo","member_id":"mem-3","filename":"Vaccination card.jpg","content_type":"image/jpeg","document_type":"vaccination_record","document_date":"2026-03-03","size_bytes":1000000,"parse_status":"parsed","linked_record_ids":[],"tags":[],"exclude_from_processing":false,"scan_status":"clean"}"""
    private val documents get() = listOf(document, lab, letter, photo).joinToString(",", "[", "]")
    private val collection = """{"id":"col-1","member_id":"mem-2","name":"Chest X-ray","document_type":"imaging","collection_date":"2026-06-14","document_count":27,"size_bytes":38000000,"linked_record_ids":[]}"""
    private fun librarySession(role: String = "owner") = testSession(
        role = role,
        usage = UsageOut(storage_used_bytes = 214000000),
    )
    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().on("$base/members", """[
            {"id":"mem-1","display_name":"Robert Ellison","is_self":true},
            {"id":"mem-2","display_name":"Nadia Ellison"},
            {"id":"mem-3","display_name":"Theo Ellison"},
            {"id":"mem-4","display_name":"Maya Ellison"}
        ]""")
            .on("$base/documents", documents)
            .on("$base/documents/doc-1", document)
            .on("$base/collections", "[$collection]")
            .on("$base/records", "[]")
            .on("$base/lab-catalog", "{}")
    }
    @After fun teardown() {
        OfflineState.markOnline()
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        api.stop()
    }

    // The feed, collection count and person labels arrive from independent requests.
    // Await each visible source so captures cannot record a partially loaded library.
    private fun awaitLibrary(summary: String, vararg rows: String) {
        compose.awaitText(summary)
        rows.forEach { compose.awaitText(it) }
        compose.waitForIdle()
    }

    private fun useStrictLibraryApi(
        documentsFixture: String,
        filteredDocumentsFixture: String? = null,
        documentsStatusCode: Int = 200,
        collectionsFixture: String = "[]",
        collectionsStatusCode: Int = 200,
    ) {
        api.stop()
        val strict = FakeApi().strict()
            .onMethod(
                "$base/members",
                "GET",
                """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""",
            )
            .onMethod(
                "$base/collections",
                "GET",
                collectionsFixture,
                statusCode = collectionsStatusCode,
            )
            .onMethod("$base/records", "GET", "[]")
        api = if (filteredDocumentsFixture == null) {
            strict.onMethod(
                "$base/documents",
                "GET",
                documentsFixture,
                statusCode = documentsStatusCode,
            )
        } else {
            strict
                .onQuery("$base/documents", mapOf("ungrouped" to "true"), documentsFixture)
                .onQuery(
                    "$base/documents",
                    mapOf("document_type" to "lab_report"),
                    filteredDocumentsFixture,
                )
        }
    }

    private fun documentTitleStyle() = run {
        val layouts = mutableListOf<TextLayoutResult>()
        compose.onNodeWithText("Documents", substring = false, useUnmergedTree = true)
            .fetchSemanticsNode()
            .config[SemanticsActions.GetTextLayoutResult]
            .action!!(layouts)
        layouts.single().layoutInput.style
    }

    private fun assertDocumentTitleGeometry(fontSize: Float, lineHeight: Float) {
        val style = documentTitleStyle()
        Assert.assertTrue(style.fontSize.isSp)
        Assert.assertEquals(fontSize, style.fontSize.value, 0f)
        Assert.assertTrue(style.lineHeight.isSp)
        Assert.assertEquals(lineHeight, style.lineHeight.value, 0.001f)
    }

    private fun assertStrictReadOnlyLibrary(documentsRequests: Int = 1) {
        compose.waitUntil(timeoutMillis = 20_000) {
            val reads = api.requestBodies.filter { it.first == "GET" }
            reads.count { it.second == "$base/documents" } >= documentsRequests &&
                listOf("$base/members", "$base/collections", "$base/records")
                    .all { path -> reads.any { it.second == path } }
        }
        compose.waitForIdle()
        api.assertNoUnmatchedRequests()
        Assert.assertTrue(
            "Documents title fixtures must remain read-only: ${api.requestBodies}",
            api.requestBodies.all { it.first == "GET" },
        )
    }

    @Test fun documentTitleVariantRequiresSettledCurrentLibraryState() {
        data class Case(
            val label: String,
            val loading: Boolean,
            val hasEntries: Boolean,
            val successfullyLoadedEmpty: Boolean,
            val filtersActive: Boolean,
            val expected: ScreenTitleVariant,
        )

        listOf(
            Case("loading with entries", true, true, false, false, ScreenTitleVariant.STANDARD),
            Case("settled populated", false, true, false, false, ScreenTitleVariant.PROMINENT),
            Case("settled filtered empty", false, false, true, true, ScreenTitleVariant.PROMINENT),
            Case("settled first empty", false, false, true, false, ScreenTitleVariant.STANDARD),
            Case("settled filtered dual error", false, false, false, true, ScreenTitleVariant.STANDARD),
        ).forEach { case ->
            Assert.assertEquals(
                case.label,
                case.expected,
                documentLibraryTitleVariant(
                    loading = case.loading,
                    hasEntries = case.hasEntries,
                    successfullyLoadedEmpty = case.successfullyLoadedEmpty,
                    filtersActive = case.filtersActive,
                ),
            )
        }
    }

    @Test fun loadedLibraryUsesProminentTitleGeometry() {
        useStrictLibraryApi("[$document]")
        val vm = testViewModel(api.repository())

        compose.renderScreen { DocumentsScreen(vm, librarySession(), {}) }
        awaitLibrary("1 file across 1 person · 4 MB", "Robert", "Discharge summary")

        assertDocumentTitleGeometry(fontSize = 26f, lineHeight = 28.6f)
        assertStrictReadOnlyLibrary()
    }

    @Test fun firstEmptyLibraryKeepsStandardTitleGeometry() {
        useStrictLibraryApi("[]")
        val vm = testViewModel(api.repository())

        compose.renderScreen { DocumentsScreen(vm, librarySession(), {}) }
        compose.awaitText("Nothing filed yet")

        assertDocumentTitleGeometry(fontSize = 24f, lineHeight = 26.4f)
        assertStrictReadOnlyLibrary()
    }

    @Test fun successfulFilteredEmptyLibraryKeepsProminentTitleGeometry() {
        useStrictLibraryApi(documentsFixture = "[$document]", filteredDocumentsFixture = "[]")
        val vm = testViewModel(api.repository())

        compose.renderScreen { DocumentsScreen(vm, librarySession(), {}) }
        awaitLibrary("1 file across 1 person · 4 MB", "Robert", "Discharge summary")
        compose.onNodeWithText("Labs", substring = false).performClick()
        compose.awaitText("No documents match these filters")

        assertDocumentTitleGeometry(fontSize = 26f, lineHeight = 28.6f)
        assertStrictReadOnlyLibrary(documentsRequests = 2)
    }

    @Test fun asymmetricLoadingKeepsStandardTitleUntilBothSourcesSettle() {
        useStrictLibraryApi(documentsFixture = "[$document]")
        val collectionsStarted = CompletableDeferred<Unit>()
        val collectionsRelease = CompletableDeferred<Unit>()
        val documentsCompleted = CompletableDeferred<Unit>()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun documents(
                familyId: String,
                memberId: String?,
                documentType: String?,
                year: Int?,
                ungrouped: Boolean?,
                sort: String?,
                sortBy: String?,
                limit: Int?,
                offset: Int?,
            ): List<DocumentOut> = raw.documents(
                familyId,
                memberId,
                documentType,
                year,
                ungrouped,
                sort,
                sortBy,
                limit,
                offset,
            ).also { documentsCompleted.complete(Unit) }

            override suspend fun collections(
                familyId: String,
                memberId: String?,
            ): List<CollectionOut> {
                collectionsStarted.complete(Unit)
                collectionsRelease.await()
                return raw.collections(familyId, memberId)
            }
        })
        val vm = testViewModel(repo)

        compose.renderScreen { DocumentsScreen(vm, librarySession(), {}) }
        compose.awaitText("Loading your library…")
        compose.waitUntil(timeoutMillis = 20_000) {
            collectionsStarted.isCompleted && documentsCompleted.isCompleted
        }
        Assert.assertFalse("Collections must remain pending at the interim assertion", collectionsRelease.isCompleted)
        compose.waitForIdle()
        assertDocumentTitleGeometry(fontSize = 24f, lineHeight = 26.4f)
        collectionsRelease.complete(Unit)
        awaitLibrary("1 file across 1 person · 4 MB", "Robert", "Discharge summary")
        assertDocumentTitleGeometry(fontSize = 26f, lineHeight = 28.6f)
        assertStrictReadOnlyLibrary()
    }

    @Test fun pendingFilterFromFirstEmptyStaysStandardUntilCurrentQuerySettles() {
        useStrictLibraryApi(documentsFixture = "[]")
        val vm = testViewModel(api.repository())

        compose.renderScreen { DocumentsScreen(vm, librarySession(), {}) }
        compose.awaitText("Nothing filed yet")
        api.onMethod("$base/documents", "GET", "[]", bodyDelayMs = 2_000)
        compose.onNodeWithContentDescription("Document filters and actions").performClick()
        compose.onNodeWithText("Lab report").performScrollTo().performClick()
        compose.waitUntil(timeoutMillis = 20_000) {
            api.requestBodies.count { it.first == "GET" && it.second == "$base/documents" } >= 2
        }
        compose.waitForIdle()

        assertDocumentTitleGeometry(fontSize = 24f, lineHeight = 26.4f)
        compose.awaitText("No documents match these filters")
        assertDocumentTitleGeometry(fontSize = 26f, lineHeight = 28.6f)
        assertStrictReadOnlyLibrary(documentsRequests = 2)
    }

    @Test fun dualErrorKeepsStandardTitleGeometry() {
        useStrictLibraryApi(
            documentsFixture = "{}",
            documentsStatusCode = 503,
            collectionsFixture = "{}",
            collectionsStatusCode = 503,
        )
        val vm = testViewModel(api.repository())

        compose.renderScreen { DocumentsScreen(vm, librarySession(), {}) }
        compose.awaitText("Could not load documents")

        assertDocumentTitleGeometry(fontSize = 24f, lineHeight = 26.4f)
        assertStrictReadOnlyLibrary()
    }

    @Test fun libraryLightOpensDetailsWithoutDownloadingContent() {
        var selected: String? = null
        val vm = testViewModel(api.repository())
        compose.renderScreen { DocumentsScreen(vm, librarySession(), {}, onOpenDocument = { selected = it }) }
        awaitLibrary("31 files across 4 people · 46 MB", "Robert", "Discharge summary", "Chest X-ray", "Vaccination card")
        compose.shows("Chest X-ray")
        val allTab = compose.onNodeWithText("All", substring = false).fetchSemanticsNode().boundsInRoot
        val imagingTab = compose.onNodeWithText("Imaging", substring = false).fetchSemanticsNode().boundsInRoot
        val labsTab = compose.onNodeWithText("Labs", substring = false).fetchSemanticsNode().boundsInRoot
        val lettersTab = compose.onNodeWithText("Letters", substring = false).fetchSemanticsNode().boundsInRoot
        Assert.assertTrue(allTab.left < imagingTab.left && imagingTab.left < labsTab.left && labsTab.left < lettersTab.left)
        compose.onNodeWithText("Scans", substring = false).assertDoesNotExist()
        compose.onNodeWithText("DICOM", substring = false).assertExists()
        compose.onNodeWithText("Series", substring = false).assertExists()
        compose.onNodeWithText(
            "Files are decrypted on open and handed to your system viewer. Nothing is written to shared storage.",
            substring = false,
        ).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Upload collection / study").assertDoesNotExist()
        compose.onNodeWithText("Review extracted readings").assertDoesNotExist()
        compose.onNodeWithText("Scan document").assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText("Upload").assertIsDisplayed().assertIsEnabled()
        compose.capture("documents-library-redesign")
        compose.onNodeWithText("Discharge summary").performClick()
        Assert.assertEquals("doc-1", selected)
        Assert.assertTrue(api.requests.none { it.endsWith("/content") })
        compose.onNodeWithText("Scan document").performClick()
        compose.awaitText("Add a document")
        compose.captureDialog("document-add-redesign")
    }
    @Test fun actualShellFirstFoldMatchesTheReferenceHierarchy() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        PendingNav.route = null
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            MainShell(
                vm,
                AuthState.LoggedIn(librarySession()),
                foregroundServices = false,
                initialDestination = Dest.Documents.route,
            )
        }
        awaitLibrary(
            "31 files across 4 people · 46 MB",
            "Discharge summary",
            "HbA1c panel — Meridian",
            "Referral letter — cardiology",
            "Chest X-ray",
            "Vaccination card",
        )

        compose.onNodeWithText(
            "Files are decrypted on open and handed to your system viewer. Nothing is written to shared storage.",
            substring = false,
        ).assertIsDisplayed()
        val scan = compose.onNodeWithText("Scan document", substring = false)
            .assertIsDisplayed().fetchSemanticsNode().boundsInRoot
        // Documents is a Records leaf now, so Records is the selected tab beneath it.
        val records = compose.onNode(hasText("Records") and isSelectable())
            .assertIsSelected().fetchSemanticsNode().boundsInRoot
        Assert.assertTrue("The fixed document action must remain above the selected shell tab", scan.bottom <= records.top)
        compose.onNodeWithText("Upload collection / study").assertDoesNotExist()
        compose.onNodeWithText("Review extracted readings").assertDoesNotExist()
        compose.capture("actual-shell-documents-first-fold")
    }

    @Test fun collectionOnlyLibraryDarkIsNotEmpty() {
        api.on("$base/documents", "[]")
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = ThemeMode.DARK) { DocumentsScreen(vm, librarySession(), {}) }
        awaitLibrary("27 files across 1 person · 38 MB", "Nadia", "Chest X-ray")
        compose.onNodeWithText("No documents here").assertDoesNotExist()
        compose.onNodeWithText("Scan document").assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText("Upload").assertIsDisplayed().assertIsEnabled()
        compose.capture("documents-library-redesign-dark")
    }
    @Test fun failedCollectionsKeepFilesVisibleAndRetryableAtTwoTimesText() {
        api.on("$base/collections", "{}", 503)
        val vm = testViewModel(api.repository())
        compose.renderScreen(fontScale = 2f) { DocumentsScreen(vm, librarySession(), {}) }
        awaitLibrary("4 available files across 3 people", "Robert", "Retry collections", "Discharge summary")
        compose.onNodeWithText("Scan document").assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText("Upload").assertIsDisplayed().assertIsEnabled()
        compose.capture("documents-library-redesign-large-text")
        api.on("$base/collections", "[$collection]")
        compose.onNodeWithText("Retry collections").performScrollTo().performClick()
        compose.awaitText("Chest X-ray")
    }
    @Test fun viewerKeepsReadAccessWithoutUpload() {
        val vm = testViewModel(api.repository())
        compose.renderScreen { DocumentsScreen(vm, librarySession(role = "viewer"), {}) }
        compose.awaitText("Discharge summary")
        compose.onNodeWithText("Scan document").assertDoesNotExist()
        compose.onNodeWithText("Upload").assertDoesNotExist()
    }
    @Test fun detailBackAndDirectReviewUseActualDocumentId() {
        var back = false
        var review: String? = null
        val repo = api.repository()
        compose.renderScreen { DocumentDetailScreen(repo, librarySession(), "doc-1", { back = true }, { review = it }) }
        compose.awaitText("Load PDF preview")
        compose.onNodeWithText("Discharge summary", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Discharge summary.pdf").assertDoesNotExist()
        compose.onNodeWithText("Summary", substring = false).assertIsDisplayed()
        compose.onNodeWithContentDescription("Summary").assertIsDisplayed()
        // The owner's name in the meta line is its own members read: the golden caught
        // "Robert · Sep 1" on one run and "Sep 1" on the next until it waited for it.
        compose.awaitText("Robert · ")
        compose.capture("document-detail-redesign")
        compose.onNodeWithText("Review extracted readings").performScrollTo().performClick()
        Assert.assertEquals("doc-1", review)
        compose.onNodeWithText("Manage document").performScrollTo().performClick()
        compose.onNodeWithText("Document date").performScrollTo().assertIsDisplayed()
        compose.onNodeWithContentDescription("Back").performClick()
        Assert.assertTrue(back)
        Assert.assertTrue(api.requests.none { it.endsWith("/content") })
    }
    @Test fun linkedRecordIsClickableOnlyWhenTheHostCanNavigate() {
        api.on(
            "$base/documents/doc-1",
            document.replace("\"linked_record_ids\":[]", "\"linked_record_ids\":[\"condition-1\"]"),
        )
        api.on(
            "$base/records",
            """[{"id":"condition-1","member_id":"mem-1","record_type":"condition","title":"Asthma"}]""",
        )
        val callbackEnabled = androidx.compose.runtime.mutableStateOf(false)
        var opened: com.dossiermd.data.RecordOut? = null
        compose.renderScreen {
            DocumentDetailScreen(
                api.repository(),
                librarySession(),
                "doc-1",
                onBack = {},
                onOpenLinkedRecord = if (callbackEnabled.value) ({ opened = it }) else null,
            )
        }
        compose.awaitText("Asthma")
        compose.onNodeWithText("Condition", substring = false).assertIsDisplayed()
        // The row reads "Asthma · Robert Ellison" (title and person).
        val linkedRow = hasClickAction() and
            hasAnyDescendant(hasText("Asthma", substring = true))
        compose.onNode(linkedRow, useUnmergedTree = true).assertDoesNotExist()
        compose.runOnIdle { callbackEnabled.value = true }
        compose.waitUntil(10_000) {
            compose.onAllNodes(linkedRow, useUnmergedTree = true)
                .fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNode(linkedRow, useUnmergedTree = true).assertExists().performClick()
        Assert.assertEquals("condition-1", opened?.id)
        Assert.assertEquals("condition", opened?.record_type)
        Assert.assertEquals("mem-1", opened?.member_id)
    }

    @Test fun excludedDocumentNeverRequestsExtraction() {
        api.on("$base/documents/doc-1", document.replace("\"exclude_from_processing\":false", "\"exclude_from_processing\":true"))
        val repo = api.repository()
        compose.renderScreen { ParseDocumentScreen(repo, librarySession(), "doc-1") }
        compose.awaitText("This document is excluded from processing.")
        Assert.assertTrue(api.requests.none { it.endsWith("/extract") })
    }
    @Test fun changingDirectReviewDocumentDoesNotReusePreviousProcessingPermission() {
        api.on("$base/documents/doc-1/extract", """{"member_id":"mem-1","candidates":[]}""")
        api.on("$base/documents/doc-1/lab-extract", """{"member_id":"mem-1","candidates":[]}""")
        api.on("$base/documents/private", document.replace("doc-1", "private").replace("\"exclude_from_processing\":false", "\"exclude_from_processing\":true"))
        val selected = androidx.compose.runtime.mutableStateOf("doc-1")
        val repo = api.repository()
        compose.renderScreen { ParseDocumentScreen(repo, librarySession(), selected.value) }
        compose.awaitText("No results recognised.")
        compose.runOnIdle { selected.value = "private" }
        compose.awaitText("This document is excluded from processing.")
        Assert.assertTrue(api.requests.none { it == "POST $base/documents/private/extract" })
        Assert.assertTrue(api.requests.none { it == "POST $base/documents/private/lab-extract" })
    }
    @Test fun extractionRequiresConfirmationRetainsFailureAndRemovesSuccessfulRows() {
        api.on("$base/documents/doc-1/extract", """{"member_id":"mem-1","text_preview":"Weight 71 kg","candidates":[{"metric_type":"weight","value":71,"unit":"kg","label":"Weight","context":"Weight 71 kg","source":"regex","confidence":0.7,"measured_at":"2026-09-01T08:30:00"}]}""")
        api.on("$base/measurements", "{}", 503)
        val repo = api.repository()
        compose.renderScreen { ParseDocumentScreen(repo, librarySession(), "doc-1") }
        compose.awaitText("Likely")
        compose.capture("document-review-redesign")
        Assert.assertTrue(api.requests.none { it == "POST $base/measurements" })
        compose.onNodeWithText("Import 1 reading").performClick()
        // The import is one keyed attempt, and a 5xx is an unknown outcome — kept with
        // Retry, which resends the same key and bytes.
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        api.on("$base/measurements", """{"id":"reading-1","member_id":"mem-1","metric_type":"weight","value":71,"unit":"kg","measured_at":"2026-09-01T08:30:00"}""")
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.awaitText("Saved 1 reading.")
        compose.onNodeWithText("Import 1 reading").assertDoesNotExist()
        val writes = api.requestBodies.filter { it.first == "POST" && it.second == "$base/measurements" }
        Assert.assertEquals(2, writes.size)
        Assert.assertTrue(writes.all { it.third.contains("2026-09-01T08:30:00") && it.third.contains("lab_import") })
        Assert.assertEquals("Retry resends the frozen bytes", writes[0].third, writes[1].third)
    }
    @Test fun addFormRouteSelectionIsRealAtTwoTimesText() {
        compose.renderScreen(fontScale = 2f, theme = ThemeMode.DARK) {
            UploadDocumentDialog(listOf(MemberDto("mem-1", "Robert Ellison")), "mem-1", onDismiss = {}, onUpload = { _ -> UploadOutcome.Success(1) })
        }
        compose.awaitText("Add a document")
        compose.onNodeWithText("Choose a file").performScrollTo().performClick()
        compose.onAllNodes(isSelected() and SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.Role, androidx.compose.ui.semantics.Role.RadioButton)).assertCountEquals(1)
        Assert.assertTrue(compose.onNodeWithText("Add a document").fetchSemanticsNode().boundsInRoot.height > 30f)
        compose.onNodeWithText("Scan a document").performScrollTo()
        compose.captureDialog("document-add-redesign-large-text-dark")
    }
    /** A readable picked file: the sheet freezes its bytes before the send. */
    private fun fixtureUri(name: String): android.net.Uri {
        val file = java.io.File(org.robolectric.RuntimeEnvironment.getApplication().cacheDir, name)
        file.writeBytes("fictional bytes".toByteArray())
        return android.net.Uri.fromFile(file)
    }

    @Test fun pickedFilePreservesPasswordAndMetadataAcrossFailedUploadAndUnlockRetry() {
        val selectedUri = fixtureUri("document.pdf")
        val owner = object : androidx.activity.result.ActivityResultRegistryOwner {
            override val activityResultRegistry = object : androidx.activity.result.ActivityResultRegistry() {
                override fun <I, O> onLaunch(requestCode: Int,
                    contract: androidx.activity.result.contract.ActivityResultContract<I, O>, input: I,
                    options: androidx.core.app.ActivityOptionsCompat?) { dispatchResult(requestCode, selectedUri) }
            }
        }
        // (type, password, key, filename) of each frozen attempt the sheet sent.
        val attempts = mutableListOf<List<String>>()
        var dismissed = false
        compose.renderScreen {
            androidx.compose.runtime.CompositionLocalProvider(androidx.activity.compose.LocalActivityResultRegistryOwner provides owner) {
                UploadDocumentDialog(listOf(MemberDto("mem-1", "Robert Ellison")), "mem-1",
                    initialRoute = DocumentUploadRoute.FILE, onDismiss = { dismissed = true },
                    onUpload = { sending ->
                        val fields = sending.decoded<DocumentUploadFields>()
                        attempts.add(listOf(fields.document_type, fields.password.orEmpty(), sending.key,
                            requireNotNull(sending.upload).parts.single().filename))
                        when (attempts.size) { 1 -> UploadOutcome.Failed("Upload unavailable. Try again."); 2 -> UploadOutcome.PasswordIncorrect; else -> UploadOutcome.Success(1) }
                    })
            }
        }
        compose.onNodeWithText("Type").performScrollTo().performTouchInput { click() }
        compose.onNodeWithText("Lab report").performClick()
        compose.onNodeWithText("Password").performScrollTo().performTextInput("initial-secret")
        compose.onNodeWithText("Choose file").performClick()
        compose.awaitText("Ready to upload: Selected file")
        compose.onNodeWithText("Upload").performClick()
        compose.awaitText("Upload unavailable. Try again.")
        Assert.assertFalse(dismissed)
        Assert.assertEquals("initial-secret", attempts.single()[1])
        // A definite refusal stored nothing: the same attempt (key) is sent again.
        compose.onNodeWithText("Upload").performClick()
        compose.awaitText("Incorrect password — please try again.")
        compose.onNodeWithText("Password").performScrollTo().performTextReplacement("correct-secret")
        compose.onNodeWithText("Unlock & upload").performClick()
        compose.waitUntil { dismissed }
        Assert.assertEquals(3, attempts.size)
        Assert.assertTrue(attempts.all { it[0] == "lab_report" && it[2] == attempts[0][2] && it[3] == "document.pdf" })
        Assert.assertEquals("correct-secret", attempts.last()[1])
    }

    @Test fun collectionUploadFailureRetainsFilesAndMetadataForExactRetry() {
        val selectedUri = fixtureUri("study.zip")
        val owner = object : androidx.activity.result.ActivityResultRegistryOwner {
            override val activityResultRegistry = object : androidx.activity.result.ActivityResultRegistry() {
                override fun <I, O> onLaunch(
                    requestCode: Int,
                    contract: androidx.activity.result.contract.ActivityResultContract<I, O>,
                    input: I,
                    options: androidx.core.app.ActivityOptionsCompat?,
                ) {
                    dispatchResult(requestCode, listOf(selectedUri))
                }
            }
        }
        data class Attempt(
            val fields: CollectionUploadFields,
            val key: String,
            val files: List<String>,
        )
        val attempts = mutableListOf<Attempt>()
        var dismissed = false
        compose.renderScreen {
            androidx.compose.runtime.CompositionLocalProvider(
                androidx.activity.compose.LocalActivityResultRegistryOwner provides owner,
            ) {
                UploadCollectionDialog(
                    members = listOf(MemberDto("mem-1", "Robert Ellison")),
                    defaultMemberId = "mem-1",
                    onDismiss = { dismissed = true },
                    onUpload = { sending ->
                        attempts += Attempt(sending.decoded<CollectionUploadFields>(), sending.key,
                            requireNotNull(sending.upload).parts.map { it.filename })
                        // The form locks before the refusal, so the name field always gives up its focus ring.
                        kotlinx.coroutines.delay(100)
                        if (attempts.size == 1) UploadOutcome.Failed("Upload unavailable. Nothing was lost — try again.")
                        else UploadOutcome.Success(1)
                    },
                )
            }
        }
        compose.onNodeWithText("Study name (e.g. Brain MRI 2024)").performTextInput("Brain MRI")
        compose.onNodeWithText("Choose files or a .zip").performClick()
        compose.awaitText("1 file(s) selected")
        compose.onNodeWithText("Upload 1 file(s)").performClick()
        compose.awaitText("Upload unavailable. Nothing was lost — try again.")
        compose.captureDialog("document-collection-upload-failed")
        Assert.assertFalse(dismissed)
        compose.onNodeWithText("Brain MRI").assertIsDisplayed()
        compose.onNodeWithText("1 file(s) selected").assertIsDisplayed()

        compose.onNodeWithText("Upload 1 file(s)").performClick()
        compose.waitUntil { dismissed }
        Assert.assertEquals(2, attempts.size)
        Assert.assertEquals(attempts[0], attempts[1])
        Assert.assertEquals(listOf("study.zip"), attempts[1].files)
    }

    @Test fun closedPreviewCannotRecreateItsPrivateFileFromALateResponse() = kotlinx.coroutines.runBlocking {
        val cache = DocumentPreviewFile(org.robolectric.RuntimeEnvironment.getApplication().cacheDir)
        cache.close()
        try {
            cache.write("late response".byteInputStream())
            Assert.fail("Disposed preview must reject a late response")
        } catch (_: kotlinx.coroutines.CancellationException) {
            Assert.assertFalse(cache.file.exists())
        }
    }

    @Test fun mixedFeedHasStableTiesAndUndatedLastInBothDirections() {
        val c = CollectionOut("c", "mem-1", "Collection", "imaging", collection_date = "2026-09-01")
        val d = DocumentOut("d", "mem-1", filename = "File", content_type = "application/pdf", document_type = "letter", document_date = "2026-09-01")
        val absent = d.copy(id = "absent", document_date = null)
        listOf("oldest", "newest").forEach { direction ->
            val feed = documentFeed(listOf(c), listOf(absent, d), "document_date", direction)
            Assert.assertEquals(DocFeedItem.Col(c), feed.first())
            Assert.assertEquals(DocFeedItem.Doc(absent), feed.last())
        }
    }
}
