package com.dossiermd.ui

import android.content.res.Configuration
import androidx.activity.OnBackPressedDispatcher
import androidx.activity.compose.BackHandler
import androidx.activity.compose.LocalOnBackPressedDispatcherOwner
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.graphics.toPixelMap
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session
import com.dossiermd.ui.theme.DossierMDTheme
import com.google.gson.Gson
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import retrofit2.HttpException
import retrofit2.Response

/**
 * Documents' adaptive destination contract. The document and collection fixtures deliberately
 * share one id: a saved bare string could silently reopen the wrong kind after the permitted list
 * changes, while the required typed stable selection cannot.
 *
 * [com.dossiermd.ui.screens.DocumentsRedesignTest] remains the owner of the upload forms, share
 * writes, and presentation hierarchy. [com.dossiermd.ui.screens.DocumentLifecycleRedesignTest]
 * owns exact delete/retry and collection-membership mutation behavior. [DocumentOfflinePreviewTest],
 * [DocumentDetailOfflineStateTest], and [ImagingRedesignTest] own the exhaustive PDF-cache and
 * image-viewer matrices. This suite pins only their adaptive embedding boundary.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DocumentsAdaptiveTest {
    @get:Rule val compose = createComposeRule()

    private val apis = mutableListOf<FakeApi>()
    private val gates = mutableListOf<Gate>()
    private val gson = Gson()

    @Before
    fun setup() {
        ActivePerson.memberId = FIRST_MEMBER_ID
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
    }

    @After
    fun teardown() {
        gates.forEach(Gate::open)
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        OfflineState.markOnline()
        try {
            apis.forEach(FakeApi::assertNoUnmatchedRequests)
        } finally {
            apis.forEach(FakeApi::stop)
        }
    }

    @Test
    fun at839PushesDocumentAndCollectionRoutesAndBackRestoresTheLibrary() {
        lateinit var back: OnBackPressedDispatcher
        var inside by mutableStateOf(true)
        val api = installFullLibrary(newApi())
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            back = LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            BackHandler(inside) { inside = false }
            if (inside) {
                MainShell(
                    vm,
                    AuthState.LoggedIn(session()),
                    foregroundServices = false,
                    initialDestination = Dest.Documents.route,
                )
            } else {
                androidx.compose.material3.Text(OUTSIDE)
            }
        }
        awaitLibrary()

        row(DOCUMENT_TITLE).assertDoesNotExist()
        compose.onNodeWithText(DOCUMENT_TITLE, substring = false).performClick()
        compose.awaitText("Load PDF preview")
        compose.awaitText(LINKED_DOCUMENT_RECORD)
        compose.onNodeWithText(COLLECTION_TITLE, substring = false).assertDoesNotExist()
        assertEquals(0, contentReads(api, SHARED_ID))

        compose.runOnIdle { back.onBackPressed() }
        compose.awaitText(COLLECTION_TITLE)
        compose.onNodeWithText(DOCUMENT_TITLE, substring = false).assertExists()
        compose.onNodeWithText(COLLECTION_TITLE, substring = false).performClick()
        compose.awaitText(COLLECTION_CHILD)
        compose.onNodeWithText(DOCUMENT_TITLE, substring = false).assertDoesNotExist()
        compose.onNodeWithContentDescription("Back").assertExists()

        compose.runOnIdle { back.onBackPressed() }
        awaitLibrary()
        assertOnlyGets()
    }

    @Test
    fun at840UsesTypedSelectionRetainsRealDetailsAndPreservesTheShareChildRoute() {
        lateinit var back: OnBackPressedDispatcher
        var inside by mutableStateOf(true)
        val api = installFullLibrary(newApi())
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            back = LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            BackHandler(inside) { inside = false }
            if (inside) {
                MainShell(
                    vm,
                    AuthState.LoggedIn(session()),
                    foregroundServices = false,
                    initialDestination = Dest.Documents.route,
                )
            } else {
                androidx.compose.material3.Text(OUTSIDE)
            }
        }
        awaitLibrary()

        val documentBefore = row(DOCUMENT_TITLE).captureToImage().toPixelMap()
        row(DOCUMENT_TITLE).performClick()
        row(DOCUMENT_TITLE).assertIsSelected()
        val documentSelected = row(DOCUMENT_TITLE).captureToImage().toPixelMap()
        assertNotEquals(
            "Selected document row must have a visible treatment",
            documentBefore[documentBefore.width / 2, 4],
            documentSelected[documentSelected.width / 2, 4],
        )
        row(COLLECTION_TITLE).assertIsNotSelected()
        compose.onNodeWithText(COLLECTION_TITLE, substring = false).assertExists()
        compose.awaitText("Load PDF preview")
        // Preview metadata and linked records are independent reads; await both contracts.
        compose.awaitText(LINKED_DOCUMENT_RECORD)
        assertDetailIsRightOfList(LINKED_DOCUMENT_RECORD, COLLECTION_TITLE)
        assertEquals(0, contentReads(api, SHARED_ID))
        compose.onNodeWithContentDescription("Review extracted readings").assertExists()
        compose.onNodeWithText("Review extracted readings", substring = false).assertExists()
        // The create action waits for the family's linked-panel read to land.
        compose.awaitText("Add lab results by hand")
        compose.onNodeWithText("Add lab results by hand", substring = false).assertExists()
        compose.capture("documents-adaptive-840-document-pane")

        compose.onNodeWithText("Share", substring = false).performClick()
        compose.awaitText("Create link")
        compose.onNodeWithText("Share this document", substring = false).assertExists()
        compose.onNodeWithText(COLLECTION_TITLE, substring = false).assertDoesNotExist()
        compose.runOnIdle { back.onBackPressed() }
        compose.awaitText(LINKED_DOCUMENT_RECORD)
        row(DOCUMENT_TITLE).assertIsSelected()
        row(COLLECTION_TITLE).assertIsNotSelected()

        val collectionBefore = row(COLLECTION_TITLE).captureToImage().toPixelMap()
        row(COLLECTION_TITLE).performClick()
        row(DOCUMENT_TITLE).assertIsNotSelected()
        row(COLLECTION_TITLE).assertIsSelected()
        val collectionSelected = row(COLLECTION_TITLE).captureToImage().toPixelMap()
        assertNotEquals(
            "Selected collection row must have a visible treatment",
            collectionBefore[collectionBefore.width / 2, 4],
            collectionSelected[collectionSelected.width / 2, 4],
        )
        compose.awaitText(COLLECTION_CHILD)
        compose.onNodeWithText(DOCUMENT_TITLE, substring = false).assertExists()
        compose.onNodeWithText(LINKED_DOCUMENT_RECORD, substring = false).assertDoesNotExist()
        compose.onNodeWithText("Load PDF preview", substring = false).assertDoesNotExist()
        compose.onNodeWithContentDescription("Back").assertDoesNotExist()
        assertDetailIsRightOfList(COLLECTION_CHILD, DOCUMENT_TITLE)

        assertOnlyGets()
    }

    @Test
    fun at1024CapturesTheSelectedCollectionPane() {
        val api = installFullLibrary(newApi())
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 1024, heightDp = 768) {
            MainShell(
                vm,
                AuthState.LoggedIn(session()),
                foregroundServices = false,
                initialDestination = Dest.Documents.route,
            )
        }
        awaitLibrary()

        row(COLLECTION_TITLE).performClick()
        row(COLLECTION_TITLE).assertIsSelected()
        row(DOCUMENT_TITLE).assertIsNotSelected()
        compose.awaitText(COLLECTION_CHILD)
        // "Link a record" waits on the owner's records, a separate read; capture only once it lands.
        compose.awaitText("Link a record")
        compose.onNodeWithText(DOCUMENT_TITLE, substring = false).assertExists()
        assertDetailIsRightOfList(COLLECTION_CHILD, DOCUMENT_TITLE)
        compose.capture("documents-adaptive-1024-collection-pane")
        assertOnlyGets()
    }

    @Test
    fun at840RestoresTheTypedCollectionSelectionWhenItsIdAlsoNamesADocument() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val api = installFullLibrary(newApi())
        val vm = testViewModel(api.repository())
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme {
                MainShell(
                    vm,
                    AuthState.LoggedIn(session()),
                    foregroundServices = false,
                    initialDestination = Dest.Documents.route,
                )
            }
        }
        awaitLibrary()

        row(COLLECTION_TITLE).performClick()
        compose.awaitText(COLLECTION_CHILD)
        val listReadsBefore = collectionListReads(api)
        val detailReadsBefore = collectionDetailReads(api, SHARED_ID)
        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            collectionListReads(api) > listReadsBefore &&
                collectionDetailReads(api, SHARED_ID) > detailReadsBefore &&
                compose.onAllNodes(hasText(COLLECTION_TITLE, substring = false) and isSelectable())
                    .fetchSemanticsNodes().size == 1 &&
                compose.onAllNodes(hasText(DOCUMENT_TITLE, substring = false) and isSelectable())
                    .fetchSemanticsNodes().size == 1 &&
                compose.countOf(COLLECTION_CHILD) > 0
        }
        row(COLLECTION_TITLE).assertIsSelected()
        row(DOCUMENT_TITLE).assertIsNotSelected()
        compose.onNodeWithText(COLLECTION_CHILD, substring = false).assertExists()
        compose.onNodeWithText("Load PDF preview", substring = false).assertDoesNotExist()
        assertOnlyGets()
    }

    @Test
    fun restorationRejectsAMissingCollectionWithoutFallingThroughToTheSameIdDocument() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val api = installFullLibrary(newApi())
        val vm = testViewModel(api.repository())
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme {
                MainShell(
                    vm,
                    AuthState.LoggedIn(session()),
                    foregroundServices = false,
                    initialDestination = Dest.Documents.route,
                )
            }
        }
        awaitLibrary()

        row(COLLECTION_TITLE).performClick()
        compose.awaitText(COLLECTION_CHILD)
        val listReadsBefore = collectionListReads(api)
        val detailReadsBefore = collectionDetailReads(api, SHARED_ID)
        val wrongKindReadsBefore = documentDetailReads(api, SHARED_ID)
        api.on(collectionsPath(), "[]")
        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            collectionListReads(api) > listReadsBefore &&
                compose.onAllNodes(hasText(DOCUMENT_TITLE, substring = false) and isSelectable())
                    .fetchSemanticsNodes().size == 1 &&
                compose.countOf("Select a document or collection") > 0
        }
        compose.onNodeWithText(COLLECTION_TITLE, substring = false).assertDoesNotExist()
        row(DOCUMENT_TITLE).assertIsNotSelected()
        compose.onNodeWithText(COLLECTION_CHILD, substring = false).assertDoesNotExist()
        compose.onNodeWithText(LINKED_DOCUMENT_RECORD, substring = false).assertDoesNotExist()
        compose.onNodeWithText("Load PDF preview", substring = false).assertDoesNotExist()
        assertEquals(
            "a missing typed selection must be resolved before any detail read",
            detailReadsBefore,
            collectionDetailReads(api, SHARED_ID),
        )
        assertEquals(
            "a missing collection selection must never fall through to the same-ID document",
            wrongKindReadsBefore,
            documentDetailReads(api, SHARED_ID),
        )
        assertOnlyGets()
    }

    @Test
    fun typeFilterImmediatelyDisposesASelectedDocumentBeforeTheFilteredReadSettles() {
        val api = installFullLibrary(newApi())
        val gate = Gate().also { gates += it }
        val repo = repositoryHoldingLabFilter(api, gate)
        val vm = testViewModel(repo)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            MainShell(
                vm,
                AuthState.LoggedIn(session()),
                foregroundServices = false,
                initialDestination = Dest.Documents.route,
            )
        }
        awaitLibrary()

        row(DOCUMENT_TITLE).performClick()
        compose.awaitText(LINKED_DOCUMENT_RECORD)
        compose.onNodeWithText("Labs", substring = false).performClick()
        await(gate)

        compose.onNodeWithText(LINKED_DOCUMENT_RECORD, substring = false).assertDoesNotExist()
        compose.onNodeWithText(DOCUMENT_TITLE, substring = false).assertDoesNotExist()
        compose.onNodeWithText("Load PDF preview", substring = false).assertDoesNotExist()
        gate.open()
        compose.waitUntil(20_000) {
            gate.exited.isCompleted && compose.countOf(LAB_DOCUMENT_TITLE) > 0
        }

        row(LAB_DOCUMENT_TITLE).assertIsNotSelected()
        compose.onNodeWithText(LINKED_LAB_RECORD, substring = false).assertDoesNotExist()
        compose.onNodeWithText("Load PDF preview", substring = false).assertDoesNotExist()
        assertOnlyGets()
    }

    @Test
    fun repositoryAccountFamilyAndRoleChangesHardCutSelectionBeforeDelayedReplacement() {
        val firstApi = installFullLibrary(newApi())
        val replacementApi = installBoundaryLibrary(
            newApi(),
            familyId = FAMILY_ID,
            id = REPOSITORY_ID,
            title = REPOSITORY_TITLE,
            delayMs = OWNER_DELAY_MS,
        )
        var vm by mutableStateOf(testViewModel(firstApi.repository()))
        var activeSession by mutableStateOf(session())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            MainShell(
                vm,
                AuthState.LoggedIn(activeSession),
                foregroundServices = false,
                initialDestination = Dest.Documents.route,
            )
        }
        awaitLibrary()
        selectDocument(DOCUMENT_TITLE)

        compose.runOnIdle { vm = testViewModel(replacementApi.repository()) }
        assertGone(DOCUMENT_TITLE, COLLECTION_TITLE, LINKED_DOCUMENT_RECORD, "Load PDF preview")
        awaitUnselected(REPOSITORY_TITLE)
        selectDocument(REPOSITORY_TITLE)

        installBoundaryLibrary(
            replacementApi,
            familyId = FAMILY_ID,
            id = ACCOUNT_ID,
            title = ACCOUNT_TITLE,
            delayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle {
            activeSession = activeSession.copy(me = activeSession.me.copy(id = "account-2"))
        }
        assertGone(REPOSITORY_TITLE, "Load PDF preview")
        awaitUnselected(ACCOUNT_TITLE)
        selectDocument(ACCOUNT_TITLE)

        installBoundaryLibrary(
            replacementApi,
            familyId = SECOND_FAMILY_ID,
            id = FAMILY_DOCUMENT_ID,
            title = FAMILY_DOCUMENT_TITLE,
            delayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle {
            activeSession = activeSession.copy(activeFamilyId = SECOND_FAMILY_ID)
        }
        assertGone(ACCOUNT_TITLE, "Load PDF preview")
        awaitUnselected(FAMILY_DOCUMENT_TITLE)
        selectDocument(FAMILY_DOCUMENT_TITLE)

        installBoundaryLibrary(
            replacementApi,
            familyId = SECOND_FAMILY_ID,
            id = ROLE_ID,
            title = ROLE_TITLE,
            delayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle { activeSession = activeSession.copy(role = "viewer") }
        assertGone(FAMILY_DOCUMENT_TITLE, "Load PDF preview")
        awaitUnselected(ROLE_TITLE)
        compose.onNodeWithText("Scan document", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Upload", substring = false).assertDoesNotExist()
        assertOnlyGets()
    }

    @Test
    fun wrappedMetadata403HardCutsBothPanesAndRetryDoesNotRestoreSelection() {
        val api = installFullLibrary(newApi())
        val detailCalls = AtomicInteger(0)
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun document(familyId: String, documentId: String): DocumentOut {
                if (documentId == SHARED_ID) {
                    detailCalls.incrementAndGet()
                    throw IllegalStateException(
                        "wrapped document rejection",
                        httpRejection(403),
                    )
                }
                return raw.document(familyId, documentId)
            }
        })
        val vm = testViewModel(repo)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            MainShell(
                vm,
                AuthState.LoggedIn(session()),
                foregroundServices = false,
                initialDestination = Dest.Documents.route,
            )
        }
        awaitLibrary()

        row(DOCUMENT_TITLE).performClick()
        compose.awaitText(AUTH_ERROR_TITLE)
        assertGone(
            DOCUMENT_TITLE,
            LAB_DOCUMENT_TITLE,
            COLLECTION_TITLE,
            LINKED_DOCUMENT_RECORD,
            "Load PDF preview",
        )
        compose.onNodeWithText(AUTH_ERROR_TITLE, substring = false).assertExists()
        assertEquals(1, detailCalls.get())

        compose.onNodeWithText("Try again", substring = false).performClick()
        awaitLibrary()
        row(DOCUMENT_TITLE).assertIsNotSelected()
        row(COLLECTION_TITLE).assertIsNotSelected()
        compose.onNodeWithText(LINKED_DOCUMENT_RECORD, substring = false).assertDoesNotExist()
        assertEquals("screen retry must not replay rejected metadata", 1, detailCalls.get())
        assertOnlyGets()
    }

    @Test
    fun directPreview401HardCutsBothPanesAndRetryNeverReplaysTheContentRead() {
        val api = installFullLibrary(newApi())
            .on(contentPath(SHARED_ID), "{}", statusCode = 401)
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            MainShell(
                vm,
                AuthState.LoggedIn(session()),
                foregroundServices = false,
                initialDestination = Dest.Documents.route,
            )
        }
        awaitLibrary()

        row(DOCUMENT_TITLE).performClick()
        compose.awaitText("Load PDF preview")
        compose.onNodeWithText("Load PDF preview", substring = false).performClick()
        compose.waitUntil(20_000) {
            contentReads(api, SHARED_ID) == 1 && compose.countOf(AUTH_ERROR_TITLE) > 0
        }
        assertGone(
            DOCUMENT_TITLE,
            LAB_DOCUMENT_TITLE,
            COLLECTION_TITLE,
            LINKED_DOCUMENT_RECORD,
            "Preview unavailable",
        )

        compose.onNodeWithText("Try again", substring = false).performClick()
        awaitLibrary()
        row(DOCUMENT_TITLE).assertIsNotSelected()
        row(COLLECTION_TITLE).assertIsNotSelected()
        compose.onNodeWithText("Load PDF preview", substring = false).assertDoesNotExist()
        assertEquals("screen retry must not replay rejected content", 1, contentReads(api, SHARED_ID))
        assertOnlyGets()
    }

    @Test
    fun selectedDocument404ClearsTheWideDetailWithoutLeavingASelectedDeadRow() {
        val api = installFullLibrary(newApi())
            .on(documentPath(SHARED_ID), "{}", statusCode = 404)
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            MainShell(
                vm,
                AuthState.LoggedIn(session()),
                foregroundServices = false,
                initialDestination = Dest.Documents.route,
            )
        }
        awaitLibrary()

        row(DOCUMENT_TITLE).performClick()
        compose.waitUntil(20_000) {
            api.requests.count { it == "GET ${documentPath(SHARED_ID)}" } == 1 &&
                compose.countOf("Select a document or collection") > 0
        }

        row(DOCUMENT_TITLE).assertIsNotSelected()
        compose.onNodeWithText("This document couldn't be found.", substring = false)
            .assertDoesNotExist()
        assertOnlyGets()
    }

    @Test
    fun selectedCollection404ClearsTheWideDetailWithoutLeavingASelectedDeadRow() {
        val api = installFullLibrary(newApi())
            .on(collectionPath(SHARED_ID), "{}", statusCode = 404)
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            MainShell(
                vm,
                AuthState.LoggedIn(session()),
                foregroundServices = false,
                initialDestination = Dest.Documents.route,
            )
        }
        awaitLibrary()

        row(COLLECTION_TITLE).performClick()
        compose.waitUntil(20_000) {
            api.requests.count { it == "GET ${collectionPath(SHARED_ID)}" } == 1 &&
                compose.countOf("Select a document or collection") > 0
        }

        row(COLLECTION_TITLE).assertIsNotSelected()
        compose.onNodeWithText("This collection could not be found.", substring = false)
            .assertDoesNotExist()
        assertOnlyGets()
    }

    @Test
    fun lateNonCancellableMetadataFromAIsRejectedAfterSelectingB() {
        val api = installFullLibrary(newApi())
        val gate = Gate().also { gates += it }
        val metadataCalls = AtomicInteger(0)
        val repo = api.repository()
        val raw = repo.rawApi
        val stale = gson.fromJson(STALE_DOCUMENT, DocumentOut::class.java)
        repo.rebindApi(object : ApiService by raw {
            override suspend fun document(familyId: String, documentId: String): DocumentOut {
                if (documentId == SHARED_ID) {
                    metadataCalls.incrementAndGet()
                    gate.hold()
                    return stale
                }
                return raw.document(familyId, documentId)
            }
        })
        val vm = testViewModel(repo)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            MainShell(
                vm,
                AuthState.LoggedIn(session()),
                foregroundServices = false,
                initialDestination = Dest.Documents.route,
            )
        }
        awaitLibrary()

        row(DOCUMENT_TITLE).performClick()
        await(gate)
        row(LAB_DOCUMENT_TITLE).performClick()
        compose.awaitText(LINKED_LAB_RECORD)
        row(LAB_DOCUMENT_TITLE).assertIsSelected()
        row(DOCUMENT_TITLE).assertIsNotSelected()

        gate.open()
        compose.waitUntil(5_000) { gate.exited.isCompleted }
        compose.waitForIdle()

        row(LAB_DOCUMENT_TITLE).assertIsSelected()
        assertTrue("the linked record stays shown", compose.countOf(LINKED_LAB_RECORD) > 0)
        compose.onNodeWithText(STALE_DOCUMENT_TITLE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(STALE_LINKED_RECORD, substring = false).assertDoesNotExist()
        assertEquals(1, metadataCalls.get())
        assertOnlyGets()
    }

    @Test
    fun lateNonCancellable404FromACannotClearTheReplacementSelection() {
        val api = installFullLibrary(newApi())
        val gate = Gate().also { gates += it }
        val metadataCalls = AtomicInteger(0)
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun document(familyId: String, documentId: String): DocumentOut {
                if (documentId == SHARED_ID) {
                    metadataCalls.incrementAndGet()
                    gate.hold()
                    throw httpRejection(404)
                }
                return raw.document(familyId, documentId)
            }
        })
        val vm = testViewModel(repo)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            MainShell(
                vm,
                AuthState.LoggedIn(session()),
                foregroundServices = false,
                initialDestination = Dest.Documents.route,
            )
        }
        awaitLibrary()

        row(DOCUMENT_TITLE).performClick()
        await(gate)
        row(LAB_DOCUMENT_TITLE).performClick()
        compose.awaitText(LINKED_LAB_RECORD)
        row(LAB_DOCUMENT_TITLE).assertIsSelected()

        gate.open()
        compose.waitUntil(5_000) { gate.exited.isCompleted }
        compose.waitForIdle()

        row(LAB_DOCUMENT_TITLE).assertIsSelected()
        row(DOCUMENT_TITLE).assertIsNotSelected()
        assertTrue("the linked record stays shown", compose.countOf(LINKED_LAB_RECORD) > 0)
        compose.onNodeWithText("Select a document or collection", substring = false)
            .assertDoesNotExist()
        assertEquals(1, metadataCalls.get())
        assertOnlyGets()
    }

    @Test
    fun offlineUnavailablePreviewAndDisabledImagingStayInsideTheWidePane() {
        val api = installFullLibrary(newApi())
        val vm = testViewModel(api.repository())
        compose.waitUntil(5_000) {
            org.robolectric.shadows.ShadowLooper.idleMainLooper()
            vm.auth == AuthState.LoggedOut
        }
        OfflineState.markOffline(null)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            MainShell(
                vm,
                AuthState.LoggedIn(session(imagingViewer = false)),
                foregroundServices = false,
                initialDestination = Dest.Documents.route,
            )
        }
        awaitLibrary()

        row(DOCUMENT_TITLE).performClick()
        compose.awaitText("Not available on this device")
        row(DOCUMENT_TITLE).assertIsSelected()
        compose.onNodeWithText(COLLECTION_TITLE, substring = false).assertExists()
        assertEquals(0, contentReads(api, SHARED_ID))

        row(COLLECTION_TITLE).performClick()
        compose.awaitText(COLLECTION_CHILD)
        row(COLLECTION_TITLE).assertIsSelected()
        row(DOCUMENT_TITLE).assertIsNotSelected()
        compose.onNodeWithText(
            "The in-app imaging viewer isn't included in your plan — download the images to view them.",
            substring = false,
        ).assertExists()
        compose.onNodeWithText("View image series (2 slices)", substring = false).assertDoesNotExist()
        assertEquals(0, contentReads(api, SHARED_ID))
        assertOnlyGets()
    }

    @Test
    fun widthChangeDoesNotRestartAHeldPreviewAndItsLateBytesCannotResurrectAfterReplacement() {
        var adaptiveWidth by mutableStateOf(840)
        val api = installFullLibrary(newApi())
        val gate = Gate().also { gates += it }
        val contentCalls = AtomicInteger(0)
        val targets = CopyOnWriteArrayList<Pair<String, String>>()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun documentContent(
                familyId: String,
                documentId: String,
            ): ResponseBody {
                targets += familyId to documentId
                if (contentCalls.incrementAndGet() == 1) gate.hold()
                return "%PDF-not-renderable".toResponseBody()
            }
        })
        val vm = testViewModel(repo)
        compose.renderScreen(widthDp = 1024, heightDp = 900) {
            val base = LocalConfiguration.current
            val resized = remember(base, adaptiveWidth) {
                Configuration(base).apply { screenWidthDp = adaptiveWidth }
            }
            CompositionLocalProvider(LocalConfiguration provides resized) {
                MainShell(
                    vm,
                    AuthState.LoggedIn(session()),
                    foregroundServices = false,
                    initialDestination = Dest.Documents.route,
                )
            }
        }
        awaitLibrary()

        row(DOCUMENT_TITLE).performClick()
        compose.awaitText("Load PDF preview")
        compose.onNodeWithText("Load PDF preview", substring = false).performClick()
        await(gate)
        compose.onNodeWithText("Loading PDF preview…", substring = false).assertExists()

        compose.runOnIdle { adaptiveWidth = 1024 }
        row(COLLECTION_TITLE).performClick()
        compose.awaitText(COLLECTION_CHILD)
        assertEquals("a width-only recomposition must keep one content transfer", 1, contentCalls.get())
        assertEquals(listOf(FAMILY_ID to SHARED_ID), targets.toList())

        gate.open()
        compose.waitUntil(5_000) { gate.exited.isCompleted }
        compose.waitForIdle()

        row(COLLECTION_TITLE).assertIsSelected()
        row(DOCUMENT_TITLE).assertIsNotSelected()
        compose.onNodeWithText(COLLECTION_CHILD, substring = false).assertExists()
        compose.onNodeWithText("Loading PDF preview…", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Preview unavailable", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Document page 1", substring = true).assertDoesNotExist()
        assertEquals(1, contentCalls.get())
        assertOnlyGets()
    }

    private fun newApi(): FakeApi = FakeApi().strict().also { apis += it }

    private fun installFullLibrary(
        api: FakeApi,
        familyId: String = FAMILY_ID,
    ): FakeApi {
        val base = "families/$familyId"
        return api
            .on("$base/members", MEMBERS)
            .on("$base/notifications", "[]")
            .on("$base/usage", "{}")
            .on("$base/records", RECORDS)
            .on("$base/lab-panels", "[]")
            .on("$base/documents", DOCUMENTS)
            .on("$base/collections", COLLECTIONS)
            .on("$base/documents/$SHARED_ID", DOCUMENT)
            .on("$base/documents/$LAB_DOCUMENT_ID", LAB_DOCUMENT)
            .on("$base/collections/$SHARED_ID", COLLECTION_DETAIL)
            .on("$base/documents/$SHARED_ID/share-links", "[]")
            .on("$base/care-providers", "[]")
            .on("support/tickets", "[]")
    }

    private fun installBoundaryLibrary(
        api: FakeApi,
        familyId: String,
        id: String,
        title: String,
        delayMs: Long,
    ): FakeApi {
        val base = "families/$familyId"
        val document = boundaryDocument(id, title)
        return api
            .on("$base/members", MEMBERS)
            .on("$base/notifications", "[]")
            .on("$base/usage", "{}")
            .on("$base/records", "[]")
            .on("$base/lab-panels", "[]")
            .on("$base/documents", "[$document]", bodyDelayMs = delayMs)
            .on("$base/collections", "[]", bodyDelayMs = delayMs)
            .on("$base/documents/$id", document)
            .on("$base/care-providers", "[]")
            .on("support/tickets", "[]")
    }

    private fun boundaryDocument(id: String, title: String) =
        """{"id":"$id","member_id":"$FIRST_MEMBER_ID","filename":"$title.pdf","content_type":"application/pdf","scan_status":"clean","document_type":"letter","document_date":"2026-09-04","size_bytes":4096,"parse_status":"parsed","linked_record_ids":[],"tags":[],"exclude_from_processing":false}"""

    private fun session(
        role: String = "owner",
        accountId: String = "user-1",
        familyId: String = FAMILY_ID,
        imagingViewer: Boolean = true,
    ): Session {
        val base = testSession(role = role).copy(
            activeFamilyId = familyId,
            featureFlags = mapOf(
                "documents" to true,
                "lab_extraction" to true,
                "labs" to true,
                "support" to false,
                "imaging_viewer" to imagingViewer,
            ),
        )
        return base.copy(me = base.me.copy(id = accountId))
    }

    private fun repositoryHoldingLabFilter(api: FakeApi, gate: Gate): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        val filtered = listOf(gson.fromJson(LAB_DOCUMENT, DocumentOut::class.java))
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
                if (documentType == "lab_report") {
                    gate.hold()
                    return filtered
                }
                return raw.documents(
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
            }
        })
        return repo
    }

    private fun awaitLibrary() {
        compose.awaitText(DOCUMENT_TITLE)
        compose.awaitText(LAB_DOCUMENT_TITLE)
        compose.awaitText(COLLECTION_TITLE)
    }

    private fun selectDocument(title: String) {
        row(title).performClick()
        compose.awaitText("Load PDF preview")
        row(title).assertIsSelected()
    }

    private fun awaitUnselected(title: String) {
        compose.awaitText(title)
        row(title).assertIsNotSelected()
        compose.onNodeWithText("Load PDF preview", substring = false).assertDoesNotExist()
    }

    private fun row(title: String) =
        compose.onNode(hasText(title, substring = false) and isSelectable())

    private fun assertDetailIsRightOfList(detailText: String, retainedRow: String) {
        val listLeft = row(retainedRow).fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onAllNodesWithText(detailText, substring = true).onFirst()
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("embedded detail must be right of the retained library", detailLeft > listLeft)
    }

    private fun assertGone(vararg texts: String) {
        texts.forEach { text ->
            compose.onAllNodesWithText(text, substring = true).assertCountEquals(0)
        }
    }

    private fun await(gate: Gate) {
        compose.waitUntil(5_000) { gate.entered.isCompleted }
    }

    private fun documentsPath(familyId: String = FAMILY_ID) =
        "families/$familyId/documents"

    private fun collectionsPath(familyId: String = FAMILY_ID) =
        "families/$familyId/collections"

    private fun documentPath(id: String, familyId: String = FAMILY_ID) =
        "${documentsPath(familyId)}/$id"

    private fun collectionPath(id: String, familyId: String = FAMILY_ID) =
        "${collectionsPath(familyId)}/$id"

    private fun contentPath(id: String, familyId: String = FAMILY_ID) =
        "${documentPath(id, familyId)}/content"

    private fun collectionListReads(api: FakeApi, familyId: String = FAMILY_ID) =
        api.requests.count { it == "GET ${collectionsPath(familyId)}" }

    private fun collectionDetailReads(
        api: FakeApi,
        id: String,
        familyId: String = FAMILY_ID,
    ) = api.requests.count { it == "GET ${collectionPath(id, familyId)}" }

    private fun documentDetailReads(
        api: FakeApi,
        id: String,
        familyId: String = FAMILY_ID,
    ) = api.requests.count { it == "GET ${documentPath(id, familyId)}" }

    private fun contentReads(
        api: FakeApi,
        id: String,
        familyId: String = FAMILY_ID,
    ) = api.requests.count { it == "GET ${contentPath(id, familyId)}" }

    private fun assertOnlyGets() {
        val requests = apis.flatMap { it.requests }
        assertTrue("selection-only paths must remain reads: ${requests.joinToString()}", requests.all {
            it.startsWith("GET ")
        })
    }

    private fun httpRejection(code: Int) = HttpException(
        Response.error<Any>(
            code,
            // DossierMD answers every error as JSON; without the type this reads as an appliance's
            // rejection (OfflinePolicy.isApiRejection) and never hard-cuts.
            """{"detail":"session rejected"}""".toResponseBody("application/json".toMediaType()),
        ),
    )

    private class Gate {
        val entered = CompletableDeferred<Unit>()
        private val release = CompletableDeferred<Unit>()
        val exited = CompletableDeferred<Unit>()

        suspend fun hold() {
            entered.complete(Unit)
            try {
                withContext(NonCancellable) { release.await() }
            } finally {
                exited.complete(Unit)
            }
        }

        fun open() {
            release.complete(Unit)
        }
    }

    private companion object {
        const val FIRST_MEMBER_ID = "mem-1"
        const val SHARED_ID = "shared-id"
        const val DOCUMENT_TITLE = "Alpha discharge"
        const val LAB_DOCUMENT_ID = "lab-doc"
        const val LAB_DOCUMENT_TITLE = "Beta glucose panel"
        const val COLLECTION_TITLE = "Shared imaging study"
        const val COLLECTION_CHILD = "slice-one.dcm"
        const val LINKED_DOCUMENT_RECORD = "Alpha-only asthma evidence"
        const val LINKED_LAB_RECORD = "Beta-only glucose plan"
        const val STALE_DOCUMENT_TITLE = "Stale private letter"
        const val STALE_LINKED_RECORD = "Stale-only hidden record"
        const val AUTH_ERROR_TITLE = "Could not load documents"
        const val OUTSIDE = "Outside documents"
        const val SECOND_FAMILY_ID = "fam-2"
        const val OWNER_DELAY_MS = 750L

        const val REPOSITORY_ID = "repo-document"
        const val REPOSITORY_TITLE = "Repository replacement"
        const val ACCOUNT_ID = "account-document"
        const val ACCOUNT_TITLE = "Account replacement"
        const val FAMILY_DOCUMENT_ID = "family-document"
        const val FAMILY_DOCUMENT_TITLE = "Family replacement"
        const val ROLE_ID = "role-document"
        const val ROLE_TITLE = "Viewer replacement"

        val MEMBERS = """
            [
              {"id":"mem-1","display_name":"Robert Ellison","is_self":true},
              {"id":"mem-2","display_name":"Maya Ellison","is_self":false}
            ]
        """.trimIndent()

        val DOCUMENT = """
            {
              "id":"shared-id",
              "member_id":"mem-1",
              "filename":"Alpha discharge.pdf",
              "content_type":"application/pdf","scan_status":"clean",
              "document_type":"letter",
              "document_date":"2026-09-03",
              "size_bytes":4096,
              "parse_status":"parsed",
              "linked_record_ids":["alpha-record"],
              "tags":["discharge"],
              "exclude_from_processing":false
            }
        """.trimIndent()

        val LAB_DOCUMENT = """
            {
              "id":"lab-doc",
              "member_id":"mem-2",
              "filename":"Beta glucose panel.pdf",
              "content_type":"application/pdf","scan_status":"clean",
              "document_type":"lab_report",
              "document_date":"2026-09-02",
              "size_bytes":8192,
              "parse_status":"parsed",
              "linked_record_ids":["beta-record"],
              "tags":["labs"],
              "exclude_from_processing":false
            }
        """.trimIndent()

        val STALE_DOCUMENT = """
            {
              "id":"shared-id",
              "member_id":"mem-1",
              "filename":"Stale private letter.pdf",
              "content_type":"application/pdf","scan_status":"clean",
              "document_type":"letter",
              "document_date":"2024-01-01",
              "size_bytes":9999,
              "parse_status":"parsed",
              "linked_record_ids":["stale-record"],
              "tags":[],
              "exclude_from_processing":false
            }
        """.trimIndent()

        val DOCUMENTS = "[$DOCUMENT,$LAB_DOCUMENT]"

        val RECORDS = """
            [
              {"id":"alpha-record","member_id":"mem-1","record_type":"condition","title":"Alpha-only asthma evidence","date":"2026-09-03","data":{}},
              {"id":"beta-record","member_id":"mem-2","record_type":"condition","title":"Beta-only glucose plan","date":"2026-09-02","data":{}},
              {"id":"stale-record","member_id":"mem-1","record_type":"condition","title":"Stale-only hidden record","date":"2024-01-01","data":{}}
            ]
        """.trimIndent()

        val COLLECTIONS = """
            [
              {
                "id":"shared-id",
                "member_id":"mem-1",
                "name":"Shared imaging study",
                "document_type":"imaging",
                "collection_date":"2026-09-04",
                "document_count":2,
                "size_bytes":12288,
                "linked_record_ids":[]
              }
            ]
        """.trimIndent()

        val COLLECTION_DETAIL = """
            {
              "id":"shared-id",
              "member_id":"mem-1",
              "name":"Shared imaging study",
              "document_type":"imaging",
              "collection_date":"2026-09-04",
              "document_count":2,
              "size_bytes":12288,
              "linked_record_ids":[],
              "documents":[
                {
                  "id":"slice-one",
                  "member_id":"mem-1",
                  "collection_id":"shared-id",
                  "filename":"slice-one.dcm",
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
                  "id":"slice-two",
                  "member_id":"mem-1",
                  "collection_id":"shared-id",
                  "filename":"slice-two.dcm",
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
