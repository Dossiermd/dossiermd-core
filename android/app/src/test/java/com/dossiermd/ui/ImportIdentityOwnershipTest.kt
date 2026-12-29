package com.dossiermd.ui

import android.net.Uri
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.HealthSourceOut
import com.dossiermd.data.ImportPreviewOut
import com.dossiermd.data.Session
import com.dossiermd.data.offline.OfflinePolicy
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import okhttp3.MultipartBody
import okhttp3.RequestBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.atomic.AtomicReference

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ImportIdentityOwnershipTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val gates = mutableListOf<ResponseGate>()

    @Before fun setup() {
        api = FakeApi().strict()
        // The page now derives its target the same way ImportFromFileCard already did:
        // ActivePerson.memberId, falling back to session.selfMemberId. It's a process-wide
        // singleton (AppRoot.kt), so pin it to "unset" regardless of what an earlier test in this
        // JVM fork left behind — every scenario here exercises the selfMemberId fallback only.
        ActivePerson.memberId = null
    }

    @After fun teardown() {
        gates.forEach { it.open() }
        ActivePerson.memberId = null
        try {
            api.assertNoUnmatchedRequests()
        } finally {
            api.stop()
        }
    }

    @Test fun accountChangeHardCutsImportProgressAndReadPhi() =
        identityHardCut(Boundary.ACCOUNT, Presentation.PROGRESS)

    @Test fun accountChangeHardCutsImportPreviewAndReadPhi() =
        identityHardCut(Boundary.ACCOUNT, Presentation.STAGED)

    @Test fun familyChangeHardCutsImportProgressAndReadPhi() =
        identityHardCut(Boundary.FAMILY, Presentation.PROGRESS)

    @Test fun familyChangeHardCutsImportPreviewAndReadPhi() =
        identityHardCut(Boundary.FAMILY, Presentation.STAGED)

    @Test fun selfMemberChangeHardCutsImportProgressAndReadPhi() =
        identityHardCut(Boundary.SELF_MEMBER, Presentation.PROGRESS)

    @Test fun selfMemberChangeHardCutsImportPreviewAndReadPhi() =
        identityHardCut(Boundary.SELF_MEMBER, Presentation.STAGED)

    @Test fun permissionLossHardCutsImportProgressAndReadPhi() =
        identityHardCut(Boundary.PERMISSION, Presentation.PROGRESS)

    @Test fun permissionLossHardCutsImportPreviewAndReadPhi() =
        identityHardCut(Boundary.PERMISSION, Presentation.STAGED)

    @Test fun rejectedImportDoesNotPublishAProtectedPreview() {
        val scope = Scope(testSession(), FAMILY_ID, SELF, OLD_NAME, OLD_SOURCE)
        installScope(scope)
        api.onMethod(importPath(FAMILY_ID), "POST", "{}", statusCode = 401)
        val vm = compose.loggedInTestViewModel(controlledRepository(AtomicReference(), AtomicReference()), scope.session)
        var rejection: Throwable? = null
        val file = java.io.File.createTempFile(
            "import-rejected",
            ".csv",
            org.robolectric.RuntimeEnvironment.getApplication().cacheDir,
        ).apply { writeText("date,weight\n2026-09-01,71\n") }

        try {
            compose.renderScreen(heightDp = 1_200) { ImportDataScreen(vm, scope.session) }
            compose.awaitText("1 source for $OLD_NAME")
            compose.runOnIdle {
                vm.previewImport(scope.session, scope.memberId, "csv", Uri.fromFile(file)) {
                    rejection = it
                }
            }
            compose.waitUntil(5_000) {
                compose.waitForIdle()
                !vm.importing && api.requests.count { it == "POST ${importPath(FAMILY_ID)}" } == 1
            }
            assertEquals("A rejected session must not become protected import copy", null, vm.importMessage)
            assertEquals("Nor a staged run it could offer to commit", null, vm.importPreview)
            assertTrue(OfflinePolicy.isSessionRejected(rejection))
        } finally {
            file.delete()
        }
    }

    @Test fun choosingAnotherPersonReadsTheSameFileAgainForThem() {
        val scope = Scope(testSession(), FAMILY_ID, SELF, OLD_NAME, OLD_SOURCE)
        installScope(scope)
        api.on("families/$FAMILY_ID/members", """[
            {"id":"$SELF","display_name":"$OLD_NAME","is_self":true,"user_id":"${scope.session.me.id}"},
            {"id":"$NEXT_SELF","display_name":"Alex"},
            {"id":"mem-3","display_name":"Elsewhere","linked_unit_name":"Other family"}
        ]""").onMethod(importPath(FAMILY_ID), "POST", IMPORT_RESULT)
        val vm = compose.loggedInTestViewModel(controlledRepository(AtomicReference(), AtomicReference()), scope.session)
        val file = java.io.File.createTempFile("import-person", ".csv",
            org.robolectric.RuntimeEnvironment.getApplication().cacheDir).apply { writeText("date,weight\n2026-09-01,71\n") }
        fun posts() = api.requestBodies.filter { it.first == "POST" && it.second == importPath(FAMILY_ID) }
        fun settled(count: Int) = compose.waitUntil(5_000) { compose.waitForIdle(); !vm.importing && posts().size == count }
        try {
            compose.renderScreen(heightDp = 1_200) { ImportDataScreen(vm, scope.session) }
            compose.awaitText("1 source for $OLD_NAME")
            compose.runOnIdle { vm.previewImport(scope.session, SELF, "csv", Uri.fromFile(file)) }
            compose.awaitText("Importing into $OLD_NAME")
            settled(1)
            // The picked file is gone by then: the second read uses what was already read.
            file.delete()
            compose.onNodeWithText("Change person").performScrollTo().performClick()
            compose.awaitText(IMPORT_CHANGE_PERSON_HINT)
            compose.onAllNodesWithText("Elsewhere").assertCountEquals(0)

            // A refused re-read keeps the first person's preview, and says why.
            api.onMethod(importPath(FAMILY_ID), "POST", """{"detail":"Not this file."}""", statusCode = 422)
            compose.onNode(hasText("Alex") and hasAnyAncestor(isDialog())).performScrollTo().performClick()
            settled(2)
            compose.onNode(hasText("Not this file.") and hasAnyAncestor(isDialog())).assertExists()
            compose.onNodeWithText("Importing into $OLD_NAME").assertExists()

            api.onMethod(importPath(FAMILY_ID), "POST", IMPORT_RESULT.replace("run-1", "run-2").replace("mem-1", NEXT_SELF), statusCode = 200)
            compose.onNode(hasText("Alex") and hasAnyAncestor(isDialog())).performScrollTo().performClick()
            settled(3)
            compose.awaitText("Importing into Alex")
            assertEquals("run-2", vm.importPreview?.run_id)
            val again = posts().last().third
            assertTrue(again.contains("\r\n\r\n$NEXT_SELF\r\n"))
            assertTrue(again.contains("date,weight\n2026-09-01,71\n"))
        } finally {
            file.delete()
        }
    }

    private fun identityHardCut(boundary: Boundary, presentation: Presentation) {
        val initial = Scope(
            session = testSession(),
            familyId = FAMILY_ID,
            memberId = SELF,
            memberName = OLD_NAME,
            sourceLabel = OLD_SOURCE,
        )
        val next = nextScope(initial, boundary)
        installScope(initial)
        api.onMethod(importPath(initial.familyId), "POST", IMPORT_RESULT)

        val readGate = AtomicReference<ResponseGate?>()
        val writeGate = AtomicReference<ResponseGate?>()
        val repo = controlledRepository(readGate, writeGate)
        val vm = compose.loggedInTestViewModel(repo, initial.session)
        var session by mutableStateOf(initial.session)
        val file = java.io.File.createTempFile(
            "import-identity",
            ".csv",
            org.robolectric.RuntimeEnvironment.getApplication().cacheDir,
        ).apply { writeText("date,weight\n2026-09-01,71\n") }

        try {
            compose.renderScreen(heightDp = 1_200) { ImportDataScreen(vm, session) }
            compose.awaitText("1 source for $OLD_NAME")
            compose.onNodeWithText("Registered sources", substring = false).performClick()
            compose.awaitText(OLD_SOURCE)

            val pendingWrite = if (presentation == Presentation.PROGRESS) gate().also(writeGate::set) else null
            compose.runOnIdle {
                vm.previewImport(session, initial.memberId, "csv", Uri.fromFile(file))
            }
            if (pendingWrite != null) {
                awaitRequest(pendingWrite)
                compose.awaitText(IMPORTING)
            } else {
                compose.waitUntil(5_000) {
                    compose.waitForIdle()
                    !vm.importing && vm.importPreview != null
                }
                compose.awaitText(IMPORT_HEADLINE)
                assertImportTarget(initial.familyId, initial.memberId)
            }

            installScope(next)
            val pendingRead = gate()
            readGate.set(pendingRead)
            compose.runOnIdle { session = next.session }
            awaitRequest(pendingRead)

            assertGone(OLD_NAME, "1 source for $OLD_NAME", OLD_SOURCE, IMPORTING, IMPORT_HEADLINE)
            compose.onNodeWithContentDescription(LOADING_DESCRIPTION).assertExists()

            if (pendingWrite != null) {
                pendingWrite.open()
                compose.waitUntil(5_000) {
                    compose.waitForIdle()
                    !vm.importing && api.requests.count { it == "POST ${importPath(initial.familyId)}" } == 1
                }
                compose.onNodeWithText(IMPORT_HEADLINE, substring = false).assertDoesNotExist()
                assertImportTarget(initial.familyId, initial.memberId)
            }

            pendingRead.open()
            compose.awaitText("1 source for ${next.memberName}")
            compose.onNodeWithText("Registered sources", substring = false).performClick()
            compose.awaitText(next.sourceLabel)
            assertGone(OLD_NAME, OLD_SOURCE, IMPORTING, IMPORT_HEADLINE)
        } finally {
            file.delete()
        }
    }

    private fun nextScope(initial: Scope, boundary: Boundary): Scope {
        val label = boundary.name.lowercase().replace('_', ' ')
        val session = when (boundary) {
            Boundary.ACCOUNT -> initial.session.copy(me = initial.session.me.copy(id = "user-2"))
            Boundary.FAMILY -> initial.session.copy(activeFamilyId = NEXT_FAMILY)
            Boundary.SELF_MEMBER -> initial.session.copy(selfMemberId = NEXT_SELF)
            Boundary.PERMISSION -> initial.session.copy(role = "viewer")
        }
        return Scope(
            session = session,
            familyId = if (boundary == Boundary.FAMILY) NEXT_FAMILY else initial.familyId,
            memberId = if (boundary == Boundary.SELF_MEMBER) NEXT_SELF else initial.memberId,
            memberName = "Current $label patient",
            sourceLabel = "Current $label source",
        )
    }

    private fun installScope(scope: Scope) {
        // Import data now carries the persisted history card, which reads this on every identity.
        api.on("families/${scope.familyId}/import-runs", EMPTY_RUNS)
        api.on(
            "families/${scope.familyId}/members",
            """[{"id":"${scope.memberId}","display_name":"${scope.memberName}","is_self":true,"user_id":"${scope.session.me.id}"}]""",
        ).onQuery(
            healthPath(scope.familyId),
            mapOf("member_id" to scope.memberId),
            source(scope.memberId, scope.sourceLabel),
        )
    }

    private fun controlledRepository(
        readGate: AtomicReference<ResponseGate?>,
        writeGate: AtomicReference<ResponseGate?>,
    ): com.dossiermd.data.DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun healthSources(familyId: String, memberId: String?): List<HealthSourceOut> {
                readGate.getAndSet(null)?.awaitControlledResponse()
                return raw.healthSources(familyId, memberId)
            }

            override suspend fun previewMeasurementImport(
                familyId: String,
                memberId: RequestBody,
                format: RequestBody?,
                file: MultipartBody.Part,
            ): ImportPreviewOut {
                val gate = writeGate.getAndSet(null)
                return if (gate == null) {
                    raw.previewMeasurementImport(familyId, memberId, format, file)
                } else {
                    // Complete the transport after the owner changes even if a future caller
                    // ties this job to composition cancellation. The VM generation guard, not
                    // cooperative cancellation, must prevent the old preview from publishing.
                    withContext(NonCancellable) {
                        gate.awaitControlledResponse()
                        raw.previewMeasurementImport(familyId, memberId, format, file)
                    }
                }
            }
        })
        return repo
    }

    private fun assertImportTarget(familyId: String, memberId: String) {
        val writes = api.requestBodies.filter { it.first == "POST" && it.second == importPath(familyId) }
        assertEquals(1, writes.size)
        val body = writes.single().third
        assertTrue(body.contains("form-data; name=\"member_id\""))
        assertTrue(body.contains("\r\n\r\n$memberId\r\n"))
        assertTrue(body.contains("form-data; name=\"format\""))
        assertTrue(body.contains("\r\n\r\ncsv\r\n"))
        assertTrue(body.contains("form-data; name=\"file\"; filename="))
        assertTrue(body.contains("date,weight\n2026-09-01,71\n"))
        if (memberId != NEXT_SELF) assertFalse(body.contains("\r\n\r\n$NEXT_SELF\r\n"))
        if (familyId != NEXT_FAMILY) assertFalse(api.requests.contains("POST ${importPath(NEXT_FAMILY)}"))
    }

    private fun awaitRequest(gate: ResponseGate) {
        compose.waitUntil(5_000) {
            compose.waitForIdle()
            gate.requestObserved.isCompleted
        }
    }

    private fun assertGone(vararg values: String) {
        values.forEach { value ->
            compose.onAllNodesWithText(value, substring = true, useUnmergedTree = true)
                .assertCountEquals(0)
        }
    }

    private fun gate() = ResponseGate().also { gates += it }

    private class ResponseGate {
        val requestObserved = CompletableDeferred<Unit>()
        private val release = CompletableDeferred<Unit>()

        suspend fun awaitControlledResponse() {
            requestObserved.complete(Unit)
            withContext(NonCancellable) { release.await() }
        }

        fun open() {
            release.complete(Unit)
        }
    }

    private data class Scope(
        val session: Session,
        val familyId: String,
        val memberId: String,
        val memberName: String,
        val sourceLabel: String,
    )

    private enum class Boundary { ACCOUNT, FAMILY, SELF_MEMBER, PERMISSION }
    private enum class Presentation { PROGRESS, STAGED }

    private fun source(memberId: String, label: String) =
        """[{"id":"source-$memberId","member_id":"$memberId","kind":"health_connect","label":"$label","reading_count":17}]"""

    private fun healthPath(familyId: String) = "families/$familyId/health-sources"
    private fun importPath(familyId: String) =
        "families/$familyId/measurements/import/preview"

    private companion object {
        const val FAMILY_ID = "fam-1"
        const val NEXT_FAMILY = "fam-2"
        const val SELF = "mem-1"
        const val NEXT_SELF = "mem-2"
        const val OLD_NAME = "Previous patient"
        const val OLD_SOURCE = "Previous private source"
        const val IMPORTING = "Reading the file…"
        const val IMPORT_HEADLINE = "7 new reading(s) ready to import"
        const val IMPORT_RESULT = """{"run_id":"run-1","member_id":"mem-1","format":"csv","detection":"explicit","filename":"import.csv","rows":7,"staged":7,"duplicates":0,"skipped":0,"truncated":0,"rejected":[],"normalised_units":{},"series":[],"warnings":[],"errors":[],"limits":{"max_import_rows":50000,"max_parse_rows":200000,"max_upload_mb":25},"expires_at":"2026-09-19T00:00:00Z"}"""
        const val LOADING_DESCRIPTION = "Loading registered sources"
        const val EMPTY_RUNS =
            """{"runs":[],"limits":{"max_import_rows":50000,"max_parse_rows":200000,"max_upload_mb":25}}"""
    }
}
