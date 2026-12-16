package com.dossiermd.data

import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.runSessionIo
import com.dossiermd.ui.testSession
import com.dossiermd.ui.OfflineState
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.google.gson.Gson
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.async
import org.junit.Assert.*
import org.junit.Test
import org.junit.Rule
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** Twin: TargetFamilyFlagsTests.swift and web UnitProvider.test.tsx. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class TargetFamilyFlagsTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()

    @Test fun allFlagsRequireExplicitTrueAndResolvedSessions() {
        for (key in listOf("measurements", "labs", "lab_extraction", "integration_file_import", "hub_builder", "genetics", "email_in", "public_api", "unknown")) {
            assertFalse(key, operatorFlagValue(emptyMap(), key))
            assertFalse(key, operatorFlagValue(mapOf(key to false), key))
            assertTrue(key, operatorFlagValue(mapOf(key to true), key))
            assertFalse(testSession(featureFlags = emptyMap()).flag(key))
            val enabled = testSession(featureFlags = mapOf(key to true))
            assertTrue(enabled.flag(key))
            for (state in listOf(FlagResolution.PENDING, FlagResolution.ERROR)) {
                assertFalse(enabled.copy(flagResolution = state).operatorFlag(key))
            }
        }
    }

    @Test fun selectsFamilyBeforeFetchingFlags() = compose.runSessionIo {
        val api = FakeApi().strict()
        try {
            val me = testSession().me
            val b = me.units.first().copy(id = "B", is_personal = false)
            api.on("me", Gson().toJson(me.copy(units = me.units + b)))
                .on("families/B/members", "[]")
                .onQuery("feature-flags", mapOf("family_id" to "B"), """{"public_api":false}""")
                .on("families/B/usage", "{}")
            val session = api.repository().loadSession(
                refreshVault = false, applyPreferences = false, preferredFamilyId = "B",
            )
            assertEquals("B", session.activeFamilyId)
            assertFalse(session.flag("public_api"))
            api.assertNoUnmatchedRequests()
        } finally { api.stop() }
    }
    @Test fun lateFamilyAResponseCannotReplaceB() = compose.runSessionIo {
        val api = FakeApi()
        try {
            val repo = api.repository()
            val raw = repo.rawApi
            val entered = kotlinx.coroutines.CompletableDeferred<Unit>()
            val release = kotlinx.coroutines.CompletableDeferred<Unit>()
            val me = testSession().me
            val a = me.units.first()
            val b = a.copy(id = "B", is_personal = false)
            repo.rebindApi(object : ApiService by raw {
                override suspend fun me(): Me = me.copy(units = listOf(a, b))
                override suspend fun members(familyId: String): List<MemberDto> = emptyList()
                override suspend fun featureFlags(familyId: String?): Map<String, Boolean> {
                    if (familyId == a.id) { entered.complete(Unit); release.await() }
                    return mapOf("public_api" to (familyId == a.id))
                }
            })
            val old = async { runCatching {
                repo.loadSession(refreshVault = false, applyPreferences = false, preferredFamilyId = a.id)
            } }
            entered.await()
            val current = repo.loadSession(refreshVault = false, applyPreferences = false, preferredFamilyId = b.id)
            release.complete(Unit)
            assertEquals("B", current.activeFamilyId)
            assertFalse(current.flag("public_api"))
            assertTrue(old.await().exceptionOrNull() is kotlinx.coroutines.CancellationException)
        } finally { api.stop() }
    }

    @Test fun disabledPolicyKeepsOwnTokenListAndRevokeAvailable() = runBlocking {
        val api = FakeApi().strict()
            .on("feature-flags", """{"public_api":false}""")
            .on("me/api-tokens", "[]")
            .onMethod("me/api-tokens/key-1", "DELETE", "", statusCode = 204)
        try {
            val repo = api.repository()
            assertFalse(operatorFlagValue(repo.rawApi.featureFlags("B"), "public_api"))
            assertTrue(repo.rawApi.apiTokens().isEmpty())
            repo.rawApi.revokeApiToken("key-1")
            assertFalse(api.requests.any { it.startsWith("POST") })
            api.assertNoUnmatchedRequests()
        } finally { api.stop() }
    }

    @Test fun savedFlagsAreDisplayOnly() {
        val saved = testSession().copy(featureFlags = mapOf("public_api" to true), featureFlagsLive = false)
        assertTrue(saved.flag("public_api"))
        assertFalse(saved.canCreateApiKey)
    }

    /** Real legacy AAD/dataset, not a Session fixture. Twin: TargetFamilyFlagsTests.swift.
     * runSessionIo pumps Main for loadSessionOffline's display-preference publication. */
    @Test fun legacyVaultKeepsHistoricalScreensWithoutAdmittingLiveWork() = compose.runSessionIo {
        val api = FakeApi().strict()
        try {
            val me = testSession().me.copy(hidden_features = listOf("journal"))
            val fid = me.units.first().id
            val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
            vault.setActiveScope(me.id, fid)
            vault.write(me.id, fid, VaultDatasets.ME, Gson().toJson(me))
            vault.write(me.id, fid, VaultDatasets.MEMBERS, "[]")
            val legacy = """{"cycle":false,"public_api":true}"""
            vault.write(me.id, fid, "feature_flags", legacy)
            vault.write(me.id, fid, VaultDatasets.SLEEP_ENTRIES,
                """[{"id":"saved-night","member_id":"mem-1","night_of":"2026-10-19","duration_min":480}]""")
            val repo = api.repository(vault)
            val saved = requireNotNull(repo.loadSessionOffline())
            assertTrue(saved.flag("sleep"))
            assertTrue(saved.flag("exercise"))
            assertFalse(saved.flag("cycle"))
            assertFalse(saved.flag("journal"))
            assertFalse(saved.flag("hub_builder"))
            assertFalse(saved.flag("unknown"))
            assertFalse(saved.featureFlagsLive)
            assertFalse(saved.canCreateApiKey)
            assertEquals("saved-night", repo.api.sleepEntries(fid).single().id)
            repo.refreshVaultSoon(saved)
            repo.refreshVaultNow(saved)
            assertTrue(api.requests.isEmpty())
            assertEquals(legacy, vault.read(me.id, fid, "feature_flags")!!.first)
            assertNull(vault.read(me.id, fid, VaultDatasets.FEATURE_FLAGS))

            // Explicit current denials take precedence over legacy display defaults.
            vault.write(me.id, fid, VaultDatasets.FEATURE_FLAGS, """{"sleep":false,"exercise":false}""")
            val current = requireNotNull(repo.loadSessionOffline())
            assertFalse(current.flag("sleep"))
            assertFalse(current.flag("exercise"))
            assertFalse(current.flag("public_api"))
            assertTrue(api.requests.isEmpty())
        } finally { api.stop(); OfflineState.markOnline() }
    }

    @Test fun absentFlagSnapshotsDoNotInventHistoricalAvailability() = compose.runSessionIo {
        val api = FakeApi().strict()
        try {
            val me = testSession().me
            val fid = me.units.first().id
            val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
            vault.setActiveScope(me.id, fid)
            vault.write(me.id, fid, VaultDatasets.ME, Gson().toJson(me))
            val saved = requireNotNull(api.repository(vault).loadSessionOffline())
            assertFalse(saved.flag("sleep"))
            assertFalse(saved.flag("exercise"))
            assertFalse(saved.canCreateApiKey)
            assertTrue(api.requests.isEmpty())
        } finally { api.stop(); OfflineState.markOnline() }
    }
}
