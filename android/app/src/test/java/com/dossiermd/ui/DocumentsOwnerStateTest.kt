package com.dossiermd.ui

import android.net.Uri
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.CareProviderOut
import com.dossiermd.data.CollectionDetailOut
import com.dossiermd.data.CollectionOut
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MemberDto
import com.dossiermd.data.RecordOut
import com.dossiermd.data.Session
import com.dossiermd.data.ShareLinkCreate
import com.dossiermd.data.ShareLinkOut
import com.dossiermd.data.offline.OfflinePolicy
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import okhttp3.MultipartBody
import okhttp3.RequestBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.File
import java.util.concurrent.atomic.AtomicInteger

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DocumentsOwnerStateTest {
    @get:Rule val compose = createComposeRule()

    private val apis = mutableListOf<FakeApi>()
    private val gates = mutableListOf<ResponseGate>()

    @Before
    fun setup() {
        OfflineState.markOnline()
    }

    @After
    fun teardown() {
        gates.forEach(ResponseGate::open)
        OfflineState.markOnline()
        try {
            apis.forEach(FakeApi::assertNoUnmatchedRequests)
        } finally {
            apis.forEach(FakeApi::stop)
        }
    }

    @Test
    fun settledUploadReceiptDisappearsSynchronouslyWhenTheDocumentsOwnerChanges() {
        val counts = ReadCounts()
        val vm = testViewModel(libraryRepository(counts = counts))
        // The tokenless cold start ends in a session boundary, which would clear the receipt.
        compose.waitForSessionCondition(20_000) { vm.auth == AuthState.LoggedOut }
        var currentSession by mutableStateOf(session(OLD_ACCOUNT, OLD_FAMILY))
        val file = uploadFile()
        lateinit var actionScope: CoroutineScope
        val outcome = CompletableDeferred<UploadOutcome>()

        try {
            compose.renderScreen {
                actionScope = rememberCoroutineScope()
                DocumentsScreen(vm, currentSession, onOpenCollection = {})
            }
            compose.awaitText(OLD_DOCUMENT_TITLE)

            compose.runOnIdle {
                actionScope.launch {
                    outcome.complete(
                        vm.uploadCollectionUri(
                            session = currentSession,
                            memberId = MEMBER_ID,
                            name = OLD_COLLECTION_NAME,
                            type = "imaging",
                            uri = Uri.fromFile(file),
                        ),
                    )
                }
            }
            compose.waitUntil(5_000) { outcome.isCompleted && !vm.uploading }
            compose.awaitText(OLD_UPLOAD_RECEIPT)

            compose.runOnIdle {
                currentSession = session(NEXT_ACCOUNT, OLD_FAMILY)
            }
            compose.waitForIdle()

            compose.onNodeWithText(OLD_UPLOAD_RECEIPT, substring = false).assertDoesNotExist()
            compose.awaitText(OLD_DOCUMENT_TITLE)
        } finally {
            file.delete()
        }
    }

    @Test
    fun lateUploadCompletionFromAIsIgnoredWithoutReloadingB() {
        val gate = ResponseGate().also { gates += it }
        val counts = ReadCounts()
        val vm = testViewModel(libraryRepository(uploadGate = gate, counts = counts))
        var currentSession by mutableStateOf(session(OLD_ACCOUNT, OLD_FAMILY))
        val file = uploadFile()
        lateinit var actionScope: CoroutineScope
        val outcome = CompletableDeferred<UploadOutcome>()

        try {
            compose.renderScreen {
                actionScope = rememberCoroutineScope()
                DocumentsScreen(vm, currentSession, onOpenCollection = {})
            }
            compose.awaitText(OLD_DOCUMENT_TITLE)

            compose.runOnIdle {
                actionScope.launch {
                    outcome.complete(
                        vm.uploadCollectionUri(
                            session = currentSession,
                            memberId = MEMBER_ID,
                            name = OLD_COLLECTION_NAME,
                            type = "imaging",
                            uri = Uri.fromFile(file),
                        ),
                    )
                }
            }
            compose.waitUntil(5_000) { gate.requestObserved.isCompleted }

            compose.runOnIdle {
                currentSession = session(OLD_ACCOUNT, NEXT_FAMILY)
            }
            compose.awaitText(NEXT_DOCUMENT_TITLE)
            val nextDocumentReads = counts.nextDocuments.get()
            val nextCollectionReads = counts.nextCollections.get()

            gate.open()
            compose.waitUntil(5_000) { gate.responseReturned.isCompleted && outcome.isCompleted }
            compose.waitForIdle()

            assertEquals(
                "A late upload receipt must not invalidate B's document list",
                nextDocumentReads,
                counts.nextDocuments.get(),
            )
            assertEquals(
                "A late upload receipt must not invalidate B's collection list",
                nextCollectionReads,
                counts.nextCollections.get(),
            )
            compose.onNodeWithText(OLD_UPLOAD_RECEIPT, substring = false).assertDoesNotExist()
        } finally {
            file.delete()
        }
    }

    @Test
    fun collidingShareRouteIdentityDropsThePreviousFilenameDraftAndOneTimeSecrets() {
        val oldRepo = shareRepository(
            filename = OLD_SHARE_FILENAME,
            created = ShareLinkOut(
                id = "old-link",
                url = OLD_LINK_URL,
                password = OLD_LINK_PASSWORD,
                password_protected = true,
                emailed = false,
                expires_at = "2026-09-18T10:00:00Z",
                created_at = "2026-09-11T10:00:00Z",
            ),
        )
        val nextRepo = shareRepository(filename = NEXT_SHARE_FILENAME)
        var currentRepo by mutableStateOf(oldRepo)
        var currentSession by mutableStateOf(session(OLD_ACCOUNT, SHARED_FAMILY))

        compose.renderScreen {
            DocumentShareScreen(currentRepo, currentSession, SHARED_DOCUMENT_ID, onBack = {})
        }
        compose.awaitText(OLD_SHARE_FILENAME)
        compose.onNodeWithText("Email to (optional)").performTextInput(OLD_RECIPIENT)
        compose.onNodeWithText("Create link", substring = false).performClick()
        compose.awaitText(OLD_LINK_PASSWORD)
        compose.onNodeWithText(OLD_LINK_URL, substring = false).assertExists()

        compose.runOnIdle {
            currentRepo = nextRepo
        }

        assertGone(OLD_SHARE_FILENAME, OLD_RECIPIENT, OLD_LINK_URL, OLD_LINK_PASSWORD)
        compose.awaitText(NEXT_SHARE_FILENAME)
    }

    @Test
    fun roleOnlyDowngradeDropsTheShareDraftAndOneTimeSecrets() {
        val repo = shareRepository(
            filename = OLD_SHARE_FILENAME,
            created = ShareLinkOut(
                id = "old-link",
                url = OLD_LINK_URL,
                password = OLD_LINK_PASSWORD,
                password_protected = true,
                emailed = false,
                expires_at = "2026-09-18T10:00:00Z",
                created_at = "2026-09-11T10:00:00Z",
            ),
        )
        var currentSession by mutableStateOf(session(OLD_ACCOUNT, SHARED_FAMILY))

        compose.renderScreen {
            DocumentShareScreen(repo, currentSession, SHARED_DOCUMENT_ID, onBack = {})
        }
        compose.awaitText(OLD_SHARE_FILENAME)
        compose.onNodeWithText("Email to (optional)").performTextInput(OLD_RECIPIENT)
        compose.onNodeWithText("Create link", substring = false).performClick()
        compose.awaitText(OLD_LINK_PASSWORD)

        compose.runOnIdle {
            currentSession = currentSession.copy(role = "viewer")
        }

        assertGone(OLD_RECIPIENT, OLD_LINK_URL, OLD_LINK_PASSWORD, "Create link")
        compose.awaitText(VIEW_ONLY_MESSAGE)
    }

    @Test
    fun sameEditabilityRoleRoundTripCannotResurrectAShareDraftOrOneTimeSecrets() {
        val repo = shareRepository(
            filename = OLD_SHARE_FILENAME,
            created = ShareLinkOut(
                id = "old-link",
                url = OLD_LINK_URL,
                password = OLD_LINK_PASSWORD,
                password_protected = true,
                emailed = false,
                expires_at = "2026-09-18T10:00:00Z",
                created_at = "2026-09-11T10:00:00Z",
            ),
        )
        var currentSession by mutableStateOf(session(OLD_ACCOUNT, SHARED_FAMILY))

        compose.renderScreen {
            DocumentShareScreen(repo, currentSession, SHARED_DOCUMENT_ID, onBack = {})
        }
        compose.awaitText(OLD_SHARE_FILENAME)
        compose.onNodeWithText("Email to (optional)").performTextInput(OLD_RECIPIENT)
        compose.onNodeWithText("Create link", substring = false).performClick()
        compose.awaitText(OLD_LINK_PASSWORD)

        compose.runOnIdle { currentSession = currentSession.copy(role = "admin") }
        compose.awaitText(OLD_SHARE_FILENAME)
        compose.onNodeWithText("Create link", substring = false).assertExists()
        assertGone(OLD_RECIPIENT, OLD_LINK_URL, OLD_LINK_PASSWORD)

        compose.runOnIdle { currentSession = currentSession.copy(role = "owner") }
        compose.awaitText(OLD_SHARE_FILENAME)
        compose.onNodeWithText("Create link", substring = false).assertExists()
        assertGone(OLD_RECIPIENT, OLD_LINK_URL, OLD_LINK_PASSWORD)
    }

    @Test
    fun removingACollectionChildDisposesItsOpenShareDialogInsteadOfMovingItToB() {
        val children = mutableStateListOf(
            document(CHILD_A_ID, CHILD_A_FILENAME),
            document(CHILD_B_ID, CHILD_B_FILENAME),
        )
        val repo = collectionRepository(children)

        compose.renderScreen {
            CollectionDetailScreen(repo, session(OLD_ACCOUNT, SHARED_FAMILY), COLLECTION_ID, onBack = {})
        }
        compose.awaitText(CHILD_A_FILENAME)
        compose.awaitText(CHILD_B_FILENAME)
        compose.onNodeWithText(CHILD_A_FILENAME, substring = false).performTouchInput { longClick() }
        compose.onNodeWithText("Share with a temporary link", substring = false).performClick()
        compose.awaitText("Share document")
        compose.onNodeWithText("Email to (optional)").performTextInput(OLD_RECIPIENT)
        compose.onNodeWithText("Create link", substring = false).performClick()
        compose.awaitText(OLD_LINK_PASSWORD)

        compose.runOnIdle {
            children.removeAt(0)
        }

        compose.onNode(isDialog()).assertDoesNotExist()
        assertGone(CHILD_A_FILENAME, OLD_RECIPIENT, OLD_LINK_PASSWORD)
        compose.onAllNodesWithText(CHILD_B_FILENAME, substring = false, useUnmergedTree = true)
            .assertCountEquals(1)
    }

    @Test
    fun documentUploadPropagatesSessionRejectionWithoutPublishingAFailureReceipt() {
        val api = newApi().onMethod(
            "families/$OLD_FAMILY/documents",
            "POST",
            "{}",
            statusCode = 401,
        )
        val vm = testViewModel(api.repository())
        val file = uploadFile()

        try {
            val failure = runCatching {
                runBlocking {
                    vm.uploadDocumentUri(
                        session = session(OLD_ACCOUNT, OLD_FAMILY),
                        memberId = MEMBER_ID,
                        type = "letter",
                        password = "",
                        uri = Uri.fromFile(file),
                    )
                }
            }.exceptionOrNull()

            assertTrue("upload rejection must reach the UI authorization owner", OfflinePolicy.isSessionRejected(failure))
            assertFalse(vm.uploading)
            assertNull(vm.uploadMessage)
        } finally {
            file.delete()
        }
    }

    @Test
    fun collectionUploadPropagatesSessionRejectionWithoutPublishingAFailureReceipt() {
        val api = newApi().onMethod(
            "families/$OLD_FAMILY/collections",
            "POST",
            "{}",
            statusCode = 403,
        )
        val vm = testViewModel(api.repository())
        val file = uploadFile()

        try {
            val failure = runCatching {
                runBlocking {
                    vm.uploadCollectionUri(
                        session = session(OLD_ACCOUNT, OLD_FAMILY),
                        memberId = MEMBER_ID,
                        name = OLD_COLLECTION_NAME,
                        type = "imaging",
                        uri = Uri.fromFile(file),
                    )
                }
            }.exceptionOrNull()

            assertTrue("collection rejection must reach the UI authorization owner", OfflinePolicy.isSessionRejected(failure))
            assertFalse(vm.uploading)
            assertNull(vm.uploadMessage)
        } finally {
            file.delete()
        }
    }

    @Test
    fun handledUploadRejectionReturnsANeutralOutcomeAfterNotifyingTheDocumentsOwner() {
        val api = newApi().onMethod(
            "families/$OLD_FAMILY/documents",
            "POST",
            "{}",
            statusCode = 401,
        )
        val vm = testViewModel(api.repository())
        val file = uploadFile()
        var reported: Throwable? = null

        try {
            val outcome = runBlocking {
                documentsOwnedUpload(onReadFailure = { reported = it }) {
                    vm.uploadDocumentUri(
                        session = session(OLD_ACCOUNT, OLD_FAMILY),
                        memberId = MEMBER_ID,
                        type = "letter",
                        password = "",
                        uri = Uri.fromFile(file),
                    )
                }
            }

            assertTrue(
                "the screen owner must receive the terminal rejection before the dialog resumes",
                OfflinePolicy.isSessionRejected(reported),
            )
            assertEquals(UploadOutcome.Failed("Upload stopped."), outcome)
            assertFalse(vm.uploading)
            assertNull(vm.uploadMessage)
        } finally {
            file.delete()
        }
    }

    @Test
    fun handledUploadCancellationStillPropagatesWithoutNotifyingTheDocumentsOwner() {
        val cancellation = CancellationException("upload owner disposed")
        var reported = false

        val failure = runCatching {
            runBlocking {
                documentsOwnedUpload(onReadFailure = { reported = true }) {
                    throw cancellation
                }
            }
        }.exceptionOrNull()

        assertSame(cancellation, failure)
        assertFalse("cancellation is not an authorization failure", reported)
    }

    private fun libraryRepository(
        uploadGate: ResponseGate? = null,
        nextDocumentsGate: ResponseGate? = null,
        counts: ReadCounts,
    ): DossierMDRepository {
        val api = newApi()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun members(familyId: String): List<MemberDto> =
                listOf(MemberDto(MEMBER_ID, if (familyId == NEXT_FAMILY) "Current patient" else "Previous patient", is_self = true))

            override suspend fun records(
                familyId: String,
                memberId: String?,
                limit: Int?,
                offset: Int?,
            ): List<RecordOut> = emptyList()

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
                if (familyId == NEXT_FAMILY) {
                    counts.nextDocuments.incrementAndGet()
                    nextDocumentsGate?.awaitControlledResponse()
                }
                return listOf(
                    document(
                        id = if (familyId == NEXT_FAMILY) "next-document" else "old-document",
                        filename = if (familyId == NEXT_FAMILY) NEXT_DOCUMENT_FILENAME else OLD_DOCUMENT_FILENAME,
                    ),
                )
            }

            override suspend fun collections(
                familyId: String,
                memberId: String?,
            ): List<CollectionOut> {
                if (familyId == NEXT_FAMILY) counts.nextCollections.incrementAndGet()
                return emptyList()
            }

            override suspend fun uploadCollection(
                familyId: String,
                memberId: RequestBody,
                name: RequestBody,
                documentType: RequestBody,
                collectionDate: RequestBody?,
                files: List<MultipartBody.Part>,
                idempotencyKey: String?,
            ): CollectionDetailOut {
                uploadGate?.awaitControlledResponse()
                return CollectionDetailOut(
                    id = "old-upload",
                    member_id = MEMBER_ID,
                    name = OLD_COLLECTION_NAME,
                    document_type = "imaging",
                    document_count = 1,
                )
            }
        })
        return repo
    }

    private fun shareRepository(
        filename: String,
        created: ShareLinkOut? = null,
    ): DossierMDRepository {
        val api = newApi()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun document(familyId: String, documentId: String): DocumentOut =
                this@DocumentsOwnerStateTest.document(documentId, filename)

            override suspend fun shareLinks(
                familyId: String,
                documentId: String,
            ): List<ShareLinkOut> = emptyList()

            override suspend fun createShareLink(
                familyId: String,
                documentId: String,
                body: ShareLinkCreate,
                stepUpToken: String?,
            ): ShareLinkOut = checkNotNull(created) { "The replacement owner must not create a link" }

            override suspend fun careProviders(
                familyId: String,
                memberId: String?,
                limit: Int,
                cursor: String?,
            ): retrofit2.Response<List<CareProviderOut>> = retrofit2.Response.success(emptyList())

            // The share intro's "Filename · Person" resolution is incidental to what
            // this test owns — an empty roster keeps the title exactly the filename, unchanged.
            override suspend fun members(familyId: String): List<MemberDto> = emptyList()
        })
        return repo
    }

    private fun collectionRepository(children: List<DocumentOut>): DossierMDRepository {
        val api = newApi()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun collection(
                familyId: String,
                collectionId: String,
            ): CollectionDetailOut = CollectionDetailOut(
                id = collectionId,
                member_id = MEMBER_ID,
                name = "Two-file study",
                document_type = "other",
                document_count = children.size,
                documents = children,
            )

            override suspend fun members(familyId: String): List<MemberDto> =
                listOf(MemberDto(MEMBER_ID, "Previous patient", is_self = true))

            override suspend fun shareLinks(
                familyId: String,
                documentId: String,
            ): List<ShareLinkOut> = emptyList()

            override suspend fun createShareLink(
                familyId: String,
                documentId: String,
                body: ShareLinkCreate,
                stepUpToken: String?,
            ): ShareLinkOut = ShareLinkOut(
                id = "child-link",
                url = OLD_LINK_URL,
                password = OLD_LINK_PASSWORD,
                password_protected = true,
                emailed = false,
                expires_at = "2026-09-18T10:00:00Z",
                created_at = "2026-09-11T10:00:00Z",
            )

            override suspend fun careProviders(
                familyId: String,
                memberId: String?,
                limit: Int,
                cursor: String?,
            ): retrofit2.Response<List<CareProviderOut>> = retrofit2.Response.success(emptyList())

            // The study detail reads its own person's records for the link card.
            override suspend fun records(
                familyId: String,
                memberId: String?,
                limit: Int?,
                offset: Int?,
            ): List<RecordOut> = emptyList()
        })
        return repo
    }

    private fun document(id: String, filename: String) = DocumentOut(
        id = id,
        member_id = MEMBER_ID,
        filename = filename,
        content_type = "application/pdf",
        size_bytes = 4096,
        document_type = "letter", scan_status = "clean",
        document_date = "2026-09-01",
        parse_status = "parsed",
    )

    private fun session(accountId: String, familyId: String): Session {
        val base = testSession().copy(activeFamilyId = familyId, selfMemberId = MEMBER_ID)
        return base.copy(me = base.me.copy(id = accountId))
    }

    private fun uploadFile(): File = File.createTempFile(
        "documents-owner",
        ".zip",
        RuntimeEnvironment.getApplication().cacheDir,
    ).apply { writeText("fixture bytes") }

    private fun assertGone(vararg values: String) {
        values.forEach { value ->
            compose.onAllNodesWithText(value, substring = true, useUnmergedTree = true)
                .assertCountEquals(0)
        }
    }

    private fun newApi() = FakeApi().strict().also { apis += it }

    private data class ReadCounts(
        val nextDocuments: AtomicInteger = AtomicInteger(),
        val nextCollections: AtomicInteger = AtomicInteger(),
    )

    private class ResponseGate {
        val requestObserved = CompletableDeferred<Unit>()
        private val release = CompletableDeferred<Unit>()
        val responseReturned = CompletableDeferred<Unit>()

        suspend fun awaitControlledResponse() {
            requestObserved.complete(Unit)
            try {
                withContext(NonCancellable) { release.await() }
            } finally {
                responseReturned.complete(Unit)
            }
        }

        fun open() {
            release.complete(Unit)
        }
    }

    private companion object {
        const val OLD_ACCOUNT = "account-a"
        const val NEXT_ACCOUNT = "account-b"
        const val OLD_FAMILY = "family-a"
        const val NEXT_FAMILY = "family-b"
        const val SHARED_FAMILY = "colliding-family"
        const val MEMBER_ID = "member-1"

        const val OLD_DOCUMENT_FILENAME = "Previous family record.pdf"
        const val OLD_DOCUMENT_TITLE = "Previous family record"
        const val NEXT_DOCUMENT_FILENAME = "Current family record.pdf"
        const val NEXT_DOCUMENT_TITLE = "Current family record"
        const val OLD_COLLECTION_NAME = "Previous private scan"
        const val OLD_UPLOAD_RECEIPT = "Uploaded \"Previous private scan\" — 1 file(s)."

        const val SHARED_DOCUMENT_ID = "colliding-document"
        const val OLD_SHARE_FILENAME = "Previous private report.pdf"
        const val NEXT_SHARE_FILENAME = "Current account report.pdf"
        const val OLD_RECIPIENT = "previous-private-recipient@example.test"
        const val OLD_LINK_URL = "https://example.test/share/previous-private-token"
        const val OLD_LINK_PASSWORD = "previous-private-password"

        const val COLLECTION_ID = "collection-1"
        const val CHILD_A_ID = "child-a"
        const val CHILD_B_ID = "child-b"
        const val CHILD_A_FILENAME = "Previous child.pdf"
        const val CHILD_B_FILENAME = "Remaining child.pdf"
    }
}

/** The view model uploads a frozen attempt; read the fixture file into one first. */
internal suspend fun MainViewModel.uploadDocumentUri(session: Session, memberId: String, type: String, password: String, uri: Uri): UploadOutcome {
    val frozen = uploadSnapshot(null, "documents", DocumentUploadFields(memberId, type, password = password.ifBlank { null }),
        listOf(readUploadPart(org.robolectric.RuntimeEnvironment.getApplication(), uri, "file")))
    return uploadDocument(session, frozen, idempotencyKey = frozen.key)
}

internal suspend fun MainViewModel.uploadCollectionUri(session: Session, memberId: String, name: String, type: String, uri: Uri): UploadOutcome {
    val frozen = uploadSnapshot(null, "collections", CollectionUploadFields(memberId, name, type),
        listOf(readUploadPart(org.robolectric.RuntimeEnvironment.getApplication(), uri, "files", "file")))
    return uploadCollection(session, frozen, idempotencyKey = frozen.key)
}
