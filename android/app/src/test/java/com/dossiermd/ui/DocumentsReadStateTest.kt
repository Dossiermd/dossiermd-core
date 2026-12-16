package com.dossiermd.ui

import androidx.compose.ui.semantics.ProgressBarRangeInfo
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.CollectionOut
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.ui.theme.Motion
import kotlinx.coroutines.CompletableDeferred
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Documents' two independent list reads must never fabricate rows or wipe a healthy sibling. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DocumentsReadStateTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val gates = mutableListOf<Gate>()

    @Before
    fun setup() {
        OfflineState.markOnline()
        api = FakeApi().strict()
            .on("$BASE/members", MEMBERS)
            .on("$BASE/records", "[]")
    }

    @After
    fun teardown() {
        gates.forEach(Gate::open)
        compose.mainClock.autoAdvance = true
        OfflineState.markOnline()
        try {
            api.assertNoUnmatchedRequests()
        } finally {
            api.stop()
        }
    }

    @Test
    fun firstLoadHasOneTruthfulDescriptionAndCrossfadesForExactly120ms() {
        assertEquals(120, Motion.SKELETON_MS)
        val documents = gate()
        val collections = gate()
        api.on("$BASE/documents", DOCUMENTS)
            .on("$BASE/collections", COLLECTIONS)
        val repo = repository(Controls(documents = documents, collections = collections))

        render(repo)
        await(documents, collections)

        compose.onNodeWithText("Documents", substring = false).assertExists()
        compose.onNodeWithText("All", substring = false).assertExists()
        compose.onNodeWithText("Scan document", substring = false).assertExists()
        compose.onAllNodesWithContentDescription(LOADING_DESCRIPTION).assertCountEquals(1)
        compose.onAllNodesWithText("Loading document", substring = true).assertCountEquals(0)
        compose.onAllNodes(hasProgressBarRangeInfo(ProgressBarRangeInfo.Indeterminate))
            .assertCountEquals(0)
        compose.onAllNodes(
            hasClickAction() and hasAnyAncestor(hasTestTag(LOADING_TAG)),
            useUnmergedTree = true,
        ).assertCountEquals(0)
        compose.onNodeWithText(DOCUMENT_TITLE, substring = false).assertDoesNotExist()

        // The established title contract intentionally promotes 24sp loading copy to the
        // populated 26sp title. The body overlay must not move its horizontal header anchor.
        val headerLeft = compose.onNodeWithText("Documents", substring = false)
            .getUnclippedBoundsInRoot().left
        val footer = compose.onNodeWithText("Scan document", substring = false)
            .getUnclippedBoundsInRoot()
        val overlay = compose.onNodeWithTag(LOADING_TAG, useUnmergedTree = true)
        overlay.assertExists()

        documents.open()
        compose.waitUntil(5_000) { documents.exited.isCompleted }
        compose.waitForIdle()
        overlay.assertExists()
        compose.onNodeWithText(DOCUMENT_TITLE, substring = false).assertDoesNotExist()

        compose.mainClock.autoAdvance = false
        try {
            compose.runOnIdle {
                collections.open()
            }
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()

            compose.onNodeWithText(DOCUMENT_TITLE, substring = false).assertExists()
            compose.onNodeWithContentDescription(LOADING_DESCRIPTION).assertDoesNotExist()
            overlay.assertExists()
            assertEquals(
                headerLeft,
                compose.onNodeWithText("Documents", substring = false)
                    .getUnclippedBoundsInRoot().left,
            )
            assertEquals(
                footer,
                compose.onNodeWithText("Scan document", substring = false).getUnclippedBoundsInRoot(),
            )

            // The response frame above installs the target. This frame samples the transition at
            // playtime zero, establishing the start of the exact 120 ms duration.
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()
            val transitionStartedAt = compose.mainClock.currentTime

            compose.mainClock.advanceTimeBy(
                (Motion.SKELETON_MS - 1).toLong(),
                ignoreFrameDuration = true,
            )
            compose.waitForIdle()
            assertEquals(
                transitionStartedAt + Motion.SKELETON_MS - 1,
                compose.mainClock.currentTime,
            )
            overlay.assertExists()

            compose.mainClock.advanceTimeBy(1)
            compose.waitForIdle()
            overlay.assertDoesNotExist()
            compose.onNodeWithText(DOCUMENT_TITLE, substring = false).assertExists()
        } finally {
            documents.open()
            collections.open()
            compose.mainClock.autoAdvance = true
        }

        assertEquals(1, reads("documents"))
        assertEquals(1, reads("collections"))
        assertOnlyReads()
    }

    @Test
    fun collectionRetryRetainsSuccessfulDocumentsWithoutReenteringInitialLoading() {
        api.on("$BASE/documents", DOCUMENTS)
            .on("$BASE/collections", "{}", statusCode = 503)
        val controls = Controls()
        val repo = repository(controls)
        render(repo)
        compose.awaitText(DOCUMENT_TITLE)
        compose.awaitText("1 available file across 1 person")
        compose.awaitText("Retry collections")

        // The independent roster adds the person subtitle and changes this row's height.
        compose.awaitText("Robert")

        val rowBounds = compose.onNodeWithText(DOCUMENT_TITLE, substring = false)
            .getUnclippedBoundsInRoot()
        val summaryBounds = compose.onNodeWithText("1 available file across 1 person", substring = true)
            .getUnclippedBoundsInRoot()
        val retry = gate()
        controls.collections = retry
        api.on("$BASE/collections", COLLECTIONS)

        compose.onNodeWithText("Retry collections", substring = false).performClick()
        await(retry)

        compose.onNodeWithText(DOCUMENT_TITLE, substring = false).assertExists()
        compose.onNodeWithText("1 available file across 1 person", substring = true).assertExists()
        assertEquals(
            rowBounds,
            compose.onNodeWithText(DOCUMENT_TITLE, substring = false).getUnclippedBoundsInRoot(),
        )
        assertEquals(
            summaryBounds,
            compose.onNodeWithText("1 available file across 1 person", substring = true)
                .getUnclippedBoundsInRoot(),
        )
        compose.onNodeWithText("Retrying collections…", substring = false).assertIsNotEnabled()
        compose.onNodeWithTag(LOADING_TAG, useUnmergedTree = true).assertDoesNotExist()
        assertEquals(1, reads("documents"))
        assertEquals(2, reads("collections"))

        retry.open()
        compose.awaitText(COLLECTION_TITLE)
        compose.awaitText("4 files across 1 person")
        assertOnlyReads()
    }

    @Test
    fun documentRetryRetainsSuccessfulCollectionsWithoutReenteringInitialLoading() {
        api.on("$BASE/documents", "{}", statusCode = 503)
            .on("$BASE/collections", COLLECTIONS)
        val controls = Controls()
        val repo = repository(controls)
        render(repo)
        compose.awaitText(COLLECTION_TITLE)
        compose.awaitText("3 available files across 1 person")
        compose.awaitText("Retry documents")

        val rowBounds = compose.onNodeWithText(COLLECTION_TITLE, substring = false)
            .getUnclippedBoundsInRoot()
        val summaryBounds = compose.onNodeWithText("3 available files across 1 person", substring = true)
            .getUnclippedBoundsInRoot()
        val retry = gate()
        controls.documents = retry
        api.on("$BASE/documents", DOCUMENTS)

        compose.onNodeWithText("Retry documents", substring = false).performClick()
        await(retry)

        compose.onNodeWithText(COLLECTION_TITLE, substring = false).assertExists()
        compose.onNodeWithText("3 available files across 1 person", substring = true).assertExists()
        assertEquals(
            rowBounds,
            compose.onNodeWithText(COLLECTION_TITLE, substring = false).getUnclippedBoundsInRoot(),
        )
        assertEquals(
            summaryBounds,
            compose.onNodeWithText("3 available files across 1 person", substring = true)
                .getUnclippedBoundsInRoot(),
        )
        compose.onNodeWithText("Retrying documents…", substring = false).assertIsNotEnabled()
        compose.onNodeWithTag(LOADING_TAG, useUnmergedTree = true).assertDoesNotExist()
        assertEquals(2, reads("documents"))
        assertEquals(1, reads("collections"))

        retry.open()
        compose.awaitText(DOCUMENT_TITLE)
        compose.awaitText("4 files across 1 person")
        assertOnlyReads()
    }

    private fun render(repo: DossierMDRepository) {
        val vm = testViewModel(repo)
        compose.renderScreen {
            DocumentsScreen(vm, testSession(), onOpenCollection = {})
        }
    }

    private fun repository(controls: Controls): DossierMDRepository {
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
            ): List<DocumentOut> {
                val result = raw.documents(
                    familyId,
                    memberId,
                    documentType,
                    year,
                    ungrouped,
                    sort,
                    sortBy,
                    limit,
                    offset,
                )
                controls.documents?.hold()
                return result
            }

            override suspend fun collections(
                familyId: String,
                memberId: String?,
            ): List<CollectionOut> {
                val result = raw.collections(familyId, memberId)
                controls.collections?.hold()
                return result
            }
        })
        return repo
    }

    private fun await(vararg gates: Gate) {
        compose.waitUntil(5_000) {
            compose.waitForIdle()
            gates.all { it.entered.isCompleted }
        }
    }

    private fun gate() = Gate().also { gates += it }

    private fun reads(path: String) = api.requests.count { it == "GET $BASE/$path" }

    private fun assertOnlyReads() {
        assertEquals(emptyList<String>(), api.requests.filterNot { it.startsWith("GET ") })
    }

    private class Controls(
        @Volatile var documents: Gate? = null,
        @Volatile var collections: Gate? = null,
    )

    private class Gate {
        val entered = CompletableDeferred<Unit>()
        private val release = CompletableDeferred<Unit>()
        val exited = CompletableDeferred<Unit>()

        suspend fun hold() {
            entered.complete(Unit)
            try {
                release.await()
            } finally {
                exited.complete(Unit)
            }
        }

        fun open() {
            release.complete(Unit)
        }
    }

    private companion object {
        const val BASE = "families/$FAMILY_ID"
        const val LOADING_DESCRIPTION = "Loading documents"
        const val LOADING_TAG = "documents-loading-overlay"
        const val DOCUMENT_TITLE = "Discharge summary"
        const val COLLECTION_TITLE = "Imaging study"
        const val MEMBERS = """[{"id":"mem-1","display_name":"Robert","is_self":true}]"""
        const val DOCUMENTS = """[{"id":"document-1","member_id":"mem-1","filename":"Discharge_summary.pdf","content_type":"application/pdf","scan_status":"clean","document_type":"discharge_summary","size_bytes":1024,"linked_record_ids":[],"tags":[],"exclude_from_processing":false}]"""
        const val COLLECTIONS = """[{"id":"collection-1","member_id":"mem-1","name":"Imaging study","document_type":"imaging","document_count":3,"size_bytes":4096,"linked_record_ids":[]}]"""
    }
}
