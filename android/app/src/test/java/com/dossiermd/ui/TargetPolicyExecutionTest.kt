package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.*
import com.dossiermd.data.FoodEstimateStatusOut
import com.dossiermd.data.FoodEstimateRequest
import com.dossiermd.data.IntegrationOut
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.google.gson.Gson
import javax.crypto.spec.SecretKeySpec
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** Twins: web AddFoodDialog/IntegrationsPage/DataExportPage tests and TargetPolicyExecutionTests.swift. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class TargetPolicyExecutionTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()

    @Test fun deniedPhotoKeepsDescriptionUsableEvenWithAProvider() {
        val api = FakeApi().strict()
        try {
            val status = FoodEstimateStatusOut(photo = true)
            assertFalse(photoEstimateAvailable(false, status))
            assertFalse(photoEstimateAvailable(true, null))
            assertTrue(photoEstimateAvailable(true, status))
            val repo = api.repository()
            compose.setContent {
                EstimateTab(repo, "B", "member-B", "2026-10-20", "lunch", status,
                    photoEstimateAvailable(false, status), null, {}, {}, {})
            }
            compose.onNodeWithText("Describe your meal").assertExists()
            compose.onNodeWithText("Choose a photo").assertDoesNotExist()
            compose.onNodeWithText("Photograph the plate").assertDoesNotExist()
            assertTrue(api.requests.isEmpty())
        } finally { api.stop() }
    }

    @Test fun policyRefusalPreservesSessionVaultAndNeedsExplicitRetry() = compose.runSessionIo {
        val api = FakeApi().strict().onMethod("families/B/food-estimate", "POST",
            """{"detail":"feature not available"}""", statusCode = 404)
        try {
            val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
            vault.setActiveScope("user", "B")
            vault.write("user", "B", VaultDatasets.SLEEP_ENTRIES, "saved-history")
            val repo = api.repository(vault)
            val generation = repo.tokens.displayGeneration()
            val error = runCatching {
                repo.rawApi.foodEstimate("B", FoodEstimateRequest(member_id = "member-B", meal_photo_id = "plate-B"))
            }.exceptionOrNull()!!
            assertFalse(OfflinePolicy.isSessionRejected(error))
            assertEquals(POLICY_DENIED_MESSAGE, friendlyWriteError(error, "failed"))
            assertEquals(generation, repo.tokens.displayGeneration())
            assertEquals("saved-history", vault.read("user", "B", VaultDatasets.SLEEP_ENTRIES)!!.first)
            assertEquals(1, api.requests.size)
            api.onMethod("families/B/food-estimate", "POST", """{"items":[],"ai_disclosure":""}""", statusCode = 200)
            assertTrue(repo.rawApi.foodEstimate("B", FoodEstimateRequest(member_id = "member-B", description = "eggs")).items.isEmpty())
            assertEquals(2, api.requests.size)
            api.assertNoUnmatchedRequests()
        } finally { api.stop(); OfflineState.markOnline() }
    }

    @Test fun pausedConnectionsKeepAnExplicitRetryAndExplainTheRefusal() {
        val row = Gson().fromJson("""{"id":"i","provider":"polar","member_id":"m","status":"disabled","last_error":"policy_denied","reading_count":0}""", IntegrationOut::class.java)
        assertEquals("Paused", integrationStatus(row).label)
        assertTrue(integrationStatus(row).canSync)
        assertEquals(POLICY_DENIED_MESSAGE, integrationSyncMessage(row))
        assertEquals(POLICY_DENIED_MESSAGE, policyDeniedMessage("policy_denied"))
        assertNull(policyDeniedMessage("unrelated failure"))
        val refused = retrofit2.HttpException(retrofit2.Response.error<Any>(404,
            """{"detail":"feature not available"}""".toResponseBody("application/json".toMediaType())))
        assertEquals(POLICY_DENIED_MESSAGE, passwordWriteFailure(refused, SCHEDULE_CREATE_FAILED).message)
    }

    @Test fun voiceTextUsesTheSelectedFamilyAndPolicy404KeepsTheSession() = compose.runSessionIo {
        val api = FakeApi().strict().onMethod("families/B/voice-intent", "POST",
            """{"detail":"feature not available"}""", statusCode = 404)
        try {
            val repo = api.repository()
            val generation = repo.tokens.displayGeneration()
            val error = runCatching { repo.rawApi.voiceIntent("B", com.dossiermd.data.VoiceIntentRequest(text = "water")) }.exceptionOrNull()!!
            assertFalse(OfflinePolicy.isSessionRejected(error))
            assertEquals(POLICY_DENIED_MESSAGE, friendlyWriteError(error, "failed"))
            assertEquals(generation, repo.tokens.displayGeneration())
            assertEquals(listOf("POST families/B/voice-intent"), api.requests.toList())
            api.assertNoUnmatchedRequests()
        } finally { api.stop() }
    }

    @Test fun usageIsReadForSelectedFamilyInsteadOfPriorFamilyCache() = compose.runSessionIo {
        val api = FakeApi().strict()
        try {
            val me = testSession().me
            val a = me.units.first()
            val b = a.copy(id = "B", is_personal = false)
            api.on("me", Gson().toJson(me.copy(units = listOf(a, b))))
                .on("families/${a.id}/members", "[]").on("families/B/members", "[]")
                .on("feature-flags", "{}")
                .on("families/${a.id}/usage", """{"archive_import_enabled":true}""")
                .on("families/B/usage", """{"archive_import_enabled":false}""")
            val repo = api.repository()
            val first = repo.loadSession(refreshVault = false, applyPreferences = false, preferredFamilyId = a.id)
            val second = repo.loadSession(refreshVault = false, applyPreferences = false, preferredFamilyId = b.id)
            assertTrue(first.usage?.archive_import_enabled == true)
            assertFalse(second.usage?.archive_import_enabled == true)
            assertEquals("B", second.activeFamilyId)
            api.assertNoUnmatchedRequests()
        } finally { api.stop(); OfflineState.markOnline() }
    }
}
