package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.ExportJobOut
import com.dossiermd.data.TokenPair
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.google.gson.Gson
import java.util.concurrent.atomic.AtomicInteger
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.awaitCancellation
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.SocketPolicy
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** Twins: iOS IntakeExportPolicyTests and web BackgroundExports/IntakeWizard tests. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class IntakeExportPolicyTest {
    @get:Rule val cleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()
    private val base = "families/$FAMILY_ID/exports"
    private val path = "$base/job-1"
    private val key = SecretKeySpec(ByteArray(32) { 7 }, "AES")
    private val job = ExportJobOut("job-1", "archive", "ready", created_at = "2026-10-21T12:00:00Z", expires_at = "2099-01-01T00:00:00Z")

    // No loadSession/MainViewModel is started: no sweep or replay owns this seeded fixture.
    private fun seed(vault: OfflineVault) = compose.runSessionIo {
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.SLEEP_ENTRIES, "saved-history")
        vault.queue("user-1").enqueue(OfflineQueue.PendingWrite(
            "unrelated-log-key", "measurement", FAMILY_ID, "measurements",
            """{"member_id":"mem-1","metric_type":"weight","value":70}""", System.currentTimeMillis(),
            failureStatus = 422, failureBody = "Keep this correction", serverFailures = 2,
        ))
    }

    private fun disk(): Map<String, String> = tmp.root.walkTopDown().filter { it.isFile }.associate {
        it.relativeTo(tmp.root).path to java.util.Base64.getEncoder().encodeToString(it.readBytes())
    }

    @Test fun exportDelete503KeepsQueueSessionAndVault() {
        val api = FakeApi().strict().on(base, Gson().toJson(listOf(job)))
        val vault = OfflineVault(tmp.root) { key }
        val repo = api.authenticatedRepository(vault)
        seed(vault)
        compose.runSessionIo { repo.tokens.save(TokenPair("valid-access", "valid-refresh")) }
        val endings = AtomicInteger()
        repo.tokens.onSessionEnding = { endings.incrementAndGet() }
        val generation = repo.tokens.displayGeneration()
        val scope = vault.scopeStamp()
        val before = disk()
        val queue = compose.runSessionIo { vault.queue("user-1").snapshot() }
        fun unchanged() = compose.runSessionIo {
            assertEquals(queue, vault.queue("user-1").snapshot())
            val reopened = OfflineVault(tmp.root) { key }
            assertEquals(queue, reopened.queue("user-1").snapshot())
            assertEquals("saved-history", reopened.read("user-1", FAMILY_ID, VaultDatasets.SLEEP_ENTRIES)?.first)
            assertEquals("user-1" to FAMILY_ID, reopened.activeScope())
            assertNull(reopened.heldUser())
            assertEquals(scope, vault.scopeStamp())
            assertEquals(before, disk())
            assertEquals("valid-access", repo.tokens.accessToken())
            assertEquals("valid-refresh", repo.tokens.refreshToken())
            assertEquals(generation, repo.tokens.displayGeneration())
            assertEquals(0, endings.get())
        }
        api.onMethodResponse(path, "DELETE") {
            api.on(base, Gson().toJson(listOf(job.copy(expires_at = "2020-01-01T00:00:00Z"))))
            MockResponse().setResponseCode(503).setHeader("Content-Type", "application/json")
                .setBody("""{"detail":"artifact_cleanup_deferred"}""")
        }
        try {
            compose.renderScreen { BackgroundExports(repo, FAMILY_ID, "user-1", true, {}) }
            compose.awaitUiWithFrames { runCatching { compose.onNodeWithContentDescription("Delete export").assertExists() }.isSuccess }
            compose.onNodeWithContentDescription("Delete export").performClick()
            compose.onNodeWithText("Delete").performClick()
            compose.awaitText("We couldn't delete this export yet; please try again shortly.")
            compose.onNodeWithText("artifact_cleanup_deferred", substring = true).assertDoesNotExist()
            compose.onNodeWithContentDescription("Delete export").assertIsEnabled()
            compose.awaitText("This export has expired — prepare a new one.")
            compose.onNodeWithContentDescription("Download export").assertDoesNotExist()
            unchanged()
            assertEquals(listOf("DELETE $path"), api.requests.filter { it.startsWith("DELETE") })
            // Cron can expire the artifact between attempts; Delete remains an explicit retry.
            api.on(base, Gson().toJson(listOf(job.copy(status = "expired"))))
            compose.runOnIdle { ExportsRefresh.bump() }
            compose.awaitText("This export has expired — prepare a new one.")
            compose.onNodeWithContentDescription("Delete export").assertIsEnabled()
            api.onMethodResponse(path, "DELETE") {
                api.on(base, "[]")
                MockResponse().setResponseCode(204)
            }
            compose.onNodeWithContentDescription("Delete export").performClick()
            compose.onNodeWithText("Delete").performClick()
            compose.awaitUiWithFrames { runCatching { compose.onNodeWithContentDescription("Delete export").assertDoesNotExist() }.isSuccess }
            assertEquals(listOf("DELETE $path", "DELETE $path"), api.requests.filter { it.startsWith("DELETE") })
            assertFalse(api.requests.any { it.startsWith("POST") || it.startsWith("PUT") || it.contains("auth/refresh") })
            unchanged()
            api.assertNoUnmatchedRequests()
        } finally { repo.tokens.onSessionEnding = null; api.stop(); OfflineState.markOnline() }
    }

    @Test fun transportFailureNeverQueuesExportDelete() = failedDelete("transport")
    @Test fun deadlineNeverQueuesExportDelete() = failedDelete("deadline")
    @Test fun knownOfflineNeverQueuesExportDelete() = failedDelete("offline")

    private fun failedDelete(mode: String) {
        val api = FakeApi().strict().on(base, Gson().toJson(listOf(job)))
        val vault = OfflineVault(tmp.root) { key }
        val repo = api.repository(vault, OkHttpClient.Builder().retryOnConnectionFailure(false).build())
        seed(vault)
        val before = disk()
        try {
            if (mode == "transport") api.onMethodResponse(path, "DELETE") {
                MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
            }
            if (mode == "deadline") {
                val raw = repo.rawApi
                repo.rebindApi(object : ApiService by raw {
                    override suspend fun deleteExport(familyId: String, jobId: String) { awaitCancellation() }
                })
            }
            compose.renderScreen { BackgroundExports(repo, FAMILY_ID, "user-1", true, {}) }
            compose.awaitUiWithFrames { runCatching { compose.onNodeWithContentDescription("Delete export").assertExists() }.isSuccess }
            compose.onNodeWithContentDescription("Delete export").performClick()
            compose.awaitText("Delete")
            if (mode == "offline") OfflineState.markOffline(null)
            if (mode == "deadline") compose.mainClock.autoAdvance = false
            compose.onNodeWithText("Delete").performClick()
            if (mode == "deadline") {
                compose.mainClock.advanceTimeByFrame()
                compose.mainClock.advanceTimeBy(OfflinePolicy.FORM_WRITE_DEADLINE_MS)
                compose.mainClock.autoAdvance = true
            }
            compose.awaitText(OFFLINE_WRITE_MESSAGE)
            compose.onNodeWithContentDescription("Delete export").assertIsEnabled()
            compose.onNodeWithText("Saved offline", substring = true).assertDoesNotExist()
            compose.runSessionIo {
                val reopened = OfflineVault(tmp.root) { key }
                assertEquals(1, reopened.queue("user-1").snapshot().size)
                assertEquals("POST", reopened.queue("user-1").snapshot().single().method)
                assertEquals(before, disk())
            }
            assertFalse(api.requests.any { it.startsWith("POST") || it.startsWith("PUT") })
            if (mode == "offline") assertFalse(api.requests.any { it.startsWith("DELETE") })
        } finally { compose.mainClock.autoAdvance = true; OfflineState.markOnline(); api.stop() }
    }

    @Test fun currentViewerCannotReadOrRetainIntakeReview() {
        val api = FakeApi().strict().on("families/$FAMILY_ID/intake-submissions",
            """[{"id":"sub-1","member_id":"mem-1","status":"pending","source":"link","created_at":"2026-10-21T12:00:00Z","summary":{}}]""")
        val session = mutableStateOf(testSession(role = "viewer"))
        try {
            val repo = api.repository()
            compose.renderScreen { IntakePendingReviewSection(repo, session.value, FAMILY_ID, "mem-1", onReviewed = {}) }
            compose.waitForIdle()
            assertTrue(api.requests.isEmpty())
            compose.onNodeWithText("Intake to review", substring = true).assertDoesNotExist()
            compose.runOnIdle { session.value = testSession() }
            compose.awaitText("Intake to review (1)")
            compose.runOnIdle { session.value = testSession(role = "viewer") }
            compose.onNodeWithText("Intake to review", substring = true).assertDoesNotExist()
            assertEquals(1, api.requests.size)
        } finally { api.stop() }
    }

    @Test fun staleIntake404IsAnOrdinaryRefusal() {
        val api = FakeApi().strict().on("families/$FAMILY_ID/intake-submissions", """{"detail":"feature not available"}""", 404)
        val vault = OfflineVault(tmp.root) { key }
        val repo = api.authenticatedRepository(vault)
        seed(vault)
        compose.runSessionIo { repo.tokens.save(TokenPair("valid-access", "valid-refresh")) }
        val before = disk()
        val generation = repo.tokens.displayGeneration()
        try {
            compose.renderScreen { IntakePendingReviewSection(repo, testSession(), FAMILY_ID, "mem-1", onReviewed = {}) }
            compose.awaitText("This submission is no longer available.")
            assertEquals(generation, repo.tokens.displayGeneration())
            assertEquals(before, disk())
            compose.runSessionIo {
                assertEquals("valid-access", repo.tokens.accessToken())
                assertEquals("valid-refresh", repo.tokens.refreshToken())
            }
            assertFalse(api.requests.any { it.contains("auth/refresh") })
        } finally { api.stop() }
    }

    @Test fun currentDownload409DistinguishesAuthorityFromTtlWithoutEndingSession() = compose.runSessionIo {
        val api = FakeApi().strict()
        val vault = OfflineVault(tmp.root) { key }
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.SLEEP_ENTRIES, "saved-history")
        val before = disk()
        val repo = api.authenticatedRepository(vault)
        repo.tokens.save(TokenPair("valid-access", "valid-refresh"))
        val generation = repo.tokens.displayGeneration()
        try {
            for ((detail, copy) in listOf("export_authority_changed" to "Prepare a new archive.", "export expired" to "This export has expired — prepare a new one.")) {
                api.on("$path/download", """{"detail":"$detail"}""", 409)
                val response = repo.api.downloadExportJob(FAMILY_ID, "job-1", "existing-step-up")
                val error = retrofit2.HttpException(response)
                assertFalse(OfflinePolicy.isSessionRejected(error))
                assertEquals(copy, exportDownloadFailure(error))
                assertEquals(generation, repo.tokens.displayGeneration())
            }
            assertEquals(before, disk())
            assertEquals("valid-access", repo.tokens.accessToken())
            assertEquals("valid-refresh", repo.tokens.refreshToken())
            assertFalse(api.requests.any { it.contains("auth/refresh") })
        } finally { api.stop() }
    }

    @Test fun importCleanupTtlKeepsCountsAndClaimWhileExpiredArchiveKeepsDelete() {
        val imported = job.copy(kind = "import", expires_at = "2020-01-01T00:00:00Z", result = mapOf("members" to 2, "duplicate_reminders_off" to 1), suggested_self_member_id = "mem-1")
        assertFalse(exportJobExpired(imported, System.currentTimeMillis()))
        assertTrue(exportJobExpired(job.copy(expires_at = "2020-01-01T00:00:00Z"), System.currentTimeMillis()))
        assertFalse(exportJobExpired(job.copy(expires_at = null), System.currentTimeMillis()))
        val api = FakeApi().strict().on(base, Gson().toJson(listOf(imported)))
        try {
            val repo = api.repository()
            compose.renderScreen { BackgroundExports(repo, FAMILY_ID, "user-1", true, {}) }
            compose.awaitText("Imported 2 items. Reminders are off for 1 copied medication or supplement, because this family already gets the same ones.")
            compose.onNodeWithText("Is this you?").assertIsEnabled()
            compose.onNodeWithContentDescription("Delete export").assertIsEnabled()
            compose.onNodeWithText("This export has expired — prepare a new one.").assertDoesNotExist()
        } finally { api.stop() }
    }

    @Test fun expiryUsesInstantsAtLondonDstAndKathmanduBoundaries() {
        for (expiry in listOf("2026-10-25T01:30:00+01:00", "2026-10-25T01:30:00Z", "2026-10-25T06:15:00+05:45")) {
            val at = java.time.OffsetDateTime.parse(expiry).toInstant().toEpochMilli()
            val row = job.copy(expires_at = expiry)
            assertFalse(exportJobExpired(row, at - 1))
            assertTrue(exportJobExpired(row, at))
            assertFalse(exportJobExpired(row.copy(kind = "import"), at))
        }
    }
}
