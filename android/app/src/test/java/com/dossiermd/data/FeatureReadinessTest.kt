package com.dossiermd.data

import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.SessionHarnessCleanupRule
import com.dossiermd.ui.runSessionIo
import com.dossiermd.ui.testSession
import com.google.gson.Gson
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.async
import org.junit.After
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** Twin: iOS FeatureReadinessTests; real repositories and encrypted scope-bound vault files. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class FeatureReadinessTest {
    @get:Rule val cleanup = SessionHarnessCleanupRule()
    @get:Rule val tmp = TemporaryFolder()
    private val api = FakeApi().strict()
    private val gson = Gson()
    @After fun tearDown() { api.stop(); OfflineState.markOnline() }

    @Test fun pendingFlagsAreNotResolvedDenial() {
        val base = testSession(featureFlags = mapOf("genetics" to true))
        for (state in listOf(FlagResolution.PENDING, FlagResolution.ERROR)) {
            val pending = base.copy(flagResolution = state)
            assertFalse(pending.flag("genetics"))
            assertFalse(pending.operatorFlag("genetics"))
        }
        val resolved = base.copy(flagResolution = FlagResolution.RESOLVED)
        assertTrue(resolved.operatorFlag("genetics"))
        assertTrue(resolved.flag("genetics"))
        assertFalse(resolved.copy(featureFlags = emptyMap()).flag("genetics"))
        assertFalse(resolved.copy(me = resolved.me.copy(hidden_features = listOf("genetics"))).flag("genetics"))
        assertEquals(FlagResolution.PENDING, Session(base.me, base.activeFamilyId, null).flagResolution)
    }

    @Test fun absentOrdinaryFlagsDenyAfterResolvedPublication() = runSessionIo {
        val me = testSession().me
        val pending = Session(me, me.units.first().id, null)
        for (state in listOf(FlagResolution.PENDING, FlagResolution.ERROR)) {
            assertFalse(pending.copy(flagResolution = state).flag("labs"))
            assertFalse(pending.copy(flagResolution = state).flag("integration_file_import"))
        }
        api.on("me", gson.toJson(me))
            .on("families/${pending.activeFamilyId}/members", "[]")
            .on("feature-flags", "{}")
            .on("families/${pending.activeFamilyId}/usage", "{}")
        val session = api.repository().loadSession(refreshVault = false, applyPreferences = false)
        assertEquals(FlagResolution.RESOLVED, session.flagResolution)
        for (key in listOf("measurements", "sleep", "journal", "condition_hubs", "documents", "labs", "integration_file_import")) {
            assertFalse(key, session.flag(key))
            val enabled = session.copy(featureFlags = mapOf(key to true))
            assertTrue(key, enabled.flag(key))
            assertFalse(session.copy(featureFlags = mapOf(key to false)).flag(key))
            assertFalse(enabled.copy(me = me.copy(hidden_features = listOf(key))).flag(key))
            for (state in listOf(FlagResolution.PENDING, FlagResolution.ERROR)) {
                assertFalse(enabled.copy(flagResolution = state).flag(key))
            }
        }
        for (key in listOf("hub_builder", "genetics", "email_in", "public_api", "unknown")) {
            assertFalse(key, session.flag(key))
        }
        api.assertNoUnmatchedRequests()
    }

    private fun vault(flags: String? = "{\"genetics\":true}"): OfflineVault {
        val v = OfflineVault(tmp.newFolder()) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        val me = testSession().me
        val a = me.units.first()
        v.setActiveScope(me.id, "B")
        v.write(me.id, "B", VaultDatasets.ME, gson.toJson(me.copy(units = listOf(a, a.copy(id = "B", is_personal = false)))))
        v.write(me.id, "B", VaultDatasets.MEMBERS, """[{"id":"B-self","display_name":"Saved B","is_self":true}]""")
        if (flags != null) v.write(me.id, "B", VaultDatasets.FEATURE_FLAGS, flags)
        v.write(me.id, "B", VaultDatasets.RECORDS, """{"rows":[],"complete":true}""")
        v.queue(me.id).enqueueNow(OfflineQueue.PendingWrite("queued-flag-test", "measurement", "B", "measurements", "{}", 1L))
        return v
    }

    @Test fun onlinePublicationAwaitsSelectedFamilyFlags() = runSessionIo {
        val repo = api.repository()
        val raw = repo.rawApi
        val entered = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Map<String, Boolean>>()
        val me = testSession().me
        val a = me.units.first()
        val calls = mutableListOf<String>()
        repo.rebindApi(object : ApiService by raw {
            override suspend fun me(): Me = me.copy(units = listOf(a, a.copy(id = "B", is_personal = false)))
            override suspend fun members(familyId: String): List<MemberDto> { calls += "members:$familyId"; return emptyList() }
            override suspend fun featureFlags(familyId: String?): Map<String, Boolean> {
                calls += "flags:$familyId"; entered.complete(Unit); return release.await()
            }
            override suspend fun usage(familyId: String): UsageOut { calls += "usage:$familyId"; throw java.io.IOException("optional") }
        })
        val loading = async { repo.loadSession(refreshVault = false, applyPreferences = false, preferredFamilyId = "B") }
        entered.await()
        assertFalse(loading.isCompleted)
        assertEquals(listOf("members:B", "flags:B"), calls)
        release.complete(emptyMap())
        val session = loading.await()
        assertEquals(FlagResolution.RESOLVED, session.flagResolution)
        assertEquals("B", session.activeFamilyId)
        assertFalse(session.flag("genetics"))
        assertNull(session.usage)
        assertEquals(listOf("members:B", "flags:B", "usage:B"), calls)
        assertTrue(api.requests.isEmpty())
    }

    @Test fun lateFamilyAOrLoginReplyCannotPublish() = runSessionIo {
        for (change in listOf("family", "same-login", "different-login")) {
            val repo = api.repository()
            val raw = repo.rawApi
            val entered = CompletableDeferred<Unit>()
            val release = CompletableDeferred<Unit>()
            var me = testSession().me
            val a = me.units.first()
            repo.rebindApi(object : ApiService by raw {
                override suspend fun me(): Me = me.copy(units = listOf(a, a.copy(id = "B", is_personal = false)))
                override suspend fun members(familyId: String): List<MemberDto> = emptyList()
                override suspend fun featureFlags(familyId: String?): Map<String, Boolean> {
                    if (!entered.isCompleted) { entered.complete(Unit); release.await() }
                    return mapOf("genetics" to true)
                }
                override suspend fun usage(familyId: String): UsageOut = throw java.io.IOException("optional")
            })
            val old = async { runCatching { repo.loadSession(refreshVault = false, applyPreferences = false) } }
            entered.await()
            if (change != "family") {
                repo.tokens.save(TokenPair(access_token = "next-access", refresh_token = "next-refresh"))
                if (change == "different-login") me = me.copy(id = "other-user")
            }
            val current = repo.loadSession(refreshVault = false, applyPreferences = false, preferredFamilyId = "B")
            release.complete(Unit)
            assertTrue(old.await().exceptionOrNull() is CancellationException)
            assertEquals("B", current.activeFamilyId)
            assertEquals(me.id, current.me.id)
            assertEquals(FlagResolution.RESOLVED, current.flagResolution)
        }
    }

    /** Holds the first `/me` of two session reads until [release]; it answers [first], later ones [later]. */
    private fun holdFirstMe(repo: DossierMDRepository, first: Me, later: Me): Pair<CompletableDeferred<Unit>, CompletableDeferred<Unit>> {
        val entered = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        repo.rebindApi(object : ApiService by repo.rawApi {
            override suspend fun me(): Me {
                if (entered.isCompleted) return later
                entered.complete(Unit); release.await()
                return first
            }
            override suspend fun members(familyId: String): List<MemberDto> = emptyList()
            override suspend fun featureFlags(familyId: String?): Map<String, Boolean> = emptyMap()
            override suspend fun usage(familyId: String): UsageOut = throw java.io.IOException("optional")
        })
        return entered to release
    }

    // TWIN: iOS FeatureReadinessTests.testABackgroundReadAndAnAdoptedOneLeaveEachOtherAlone.
    @Test fun aBackgroundReadAndAnAdoptedOneLeaveEachOtherAlone() = runSessionIo {
        for (backgroundFirst in listOf(true, false)) {
            val repo = api.repository()
            val me = testSession().me
            val (entered, release) = holdFirstMe(repo, me, me)
            val first = async { runCatching { repo.loadSession(refreshVault = false, applyPreferences = false, background = backgroundFirst) } }
            entered.await()
            repo.loadSession(refreshVault = false, applyPreferences = false, background = !backgroundFirst)
            release.complete(Unit)
            assertEquals(FlagResolution.RESOLVED, first.await().getOrThrow().flagResolution)
        }
    }

    // TWIN: iOS FeatureReadinessTests.testAnOvertakenBackgroundReadLeavesTheVaultAndFormatAlone.
    @Test fun anOvertakenBackgroundReadLeavesTheVaultAndFormatAlone() = runSessionIo {
        val v = vault()
        val repo = api.repository(v)
        val me = testSession().me
        val a = me.units.first()
        // The held answer is from before the person joined family B.
        val (entered, release) = holdFirstMe(repo, me.copy(date_style = "mdy"),
            me.copy(units = listOf(a, a.copy(id = "B", is_personal = false)), date_style = "ymd"))
        val background = async { runCatching { repo.loadSession(background = true) } }
        entered.await()
        repo.loadSession(refreshVault = false, preferredFamilyId = "B")
        assertEquals("ymd", com.dossiermd.ui.DateFormatPrefs.context.dateStyle)
        release.complete(Unit)
        assertEquals(a.id, background.await().getOrThrow().activeFamilyId)
        assertEquals("ymd", com.dossiermd.ui.DateFormatPrefs.context.dateStyle)
        assertEquals("B", v.activeScope()?.second)
        assertNotNull("an old answer wiped the vault", v.read(me.id, "B", VaultDatasets.ME))
    }

    // TWIN: iOS FeatureReadinessTests.testTheBackgroundReadThatStartedLastDecidesTheFormat.
    @Test fun theBackgroundReadThatStartedLastDecidesTheFormat() = runSessionIo {
        val repo = api.repository()
        val me = testSession().me
        val (entered, release) = holdFirstMe(repo, me.copy(date_style = "mdy"), me.copy(date_style = "ymd"))
        val older = async { runCatching { repo.loadSession(refreshVault = false, background = true) } }
        entered.await()
        repo.loadSession(refreshVault = false, background = true)
        assertEquals("ymd", com.dossiermd.ui.DateFormatPrefs.context.dateStyle)
        release.complete(Unit)
        older.await().getOrThrow()
        assertEquals("ymd", com.dossiermd.ui.DateFormatPrefs.context.dateStyle)
    }

    @Test fun offlineUsesVaultFamilyRatherThanPersonalFirst() = runSessionIo {
        val saved = requireNotNull(api.repository(vault()).loadSessionOffline())
        assertEquals("B", saved.activeFamilyId)
        assertEquals("B-self", saved.selfMemberId)
        assertEquals(FlagResolution.RESOLVED, saved.flagResolution)
        assertTrue(saved.flag("genetics"))
        assertFalse(saved.featureFlagsLive)
        assertTrue(api.requests.isEmpty())
    }

    /** Only the server can say that a login has no person of its own: a copy that names nobody may be older. */
    @Test fun offlineSaysWhenTheOwnPersonIsNotKnown() = runSessionIo {
        val v = vault()
        assertFalse(requireNotNull(api.repository(v).loadSessionOffline()).selfUnknown)
        for (saved in listOf("null", "[]", """[{"id":"B-other","display_name":"Ana"}]""")) {
            v.write("user-1", "B", VaultDatasets.MEMBERS, saved)
            val unknown = requireNotNull(api.repository(v).loadSessionOffline())
            assertNull(unknown.selfMemberId)
            assertTrue(saved, unknown.selfUnknown)
        }
    }

    @Test fun offlineMissingFlagsIsUnavailable() = runSessionIo {
        val v = vault(null)
        val before = v.baseSnapshot()
        val saved = requireNotNull(api.repository(v).loadSessionOffline())
        assertEquals(FlagResolution.ERROR, saved.flagResolution)
        assertFalse(saved.flag("genetics"))
        assertEquals(before, v.baseSnapshot())
        assertTrue(api.requests.isEmpty())
    }

    @Test fun offlineCorruptOrUnboundFlagsIsUnavailable() = runSessionIo {
        for (flags in listOf("broken", "[]", "null", "{\"genetics\":null}", "{\"genetics\":\"true\"}")) {
            val v = vault(flags)
            // A corrupt current snapshot cannot fall back to sparse legacy enablement.
            v.write("user-1", "B", "feature_flags", "{\"genetics\":true}")
            val saved = requireNotNull(api.repository(v).loadSessionOffline())
            assertEquals(FlagResolution.ERROR, saved.flagResolution)
            assertFalse(saved.flag("genetics"))
        }
        val v = vault(null)
        v.write("user-1", testSession().activeFamilyId, VaultDatasets.FEATURE_FLAGS, "{\"genetics\":true}")
        assertEquals(FlagResolution.ERROR, requireNotNull(api.repository(v).loadSessionOffline()).flagResolution)
        v.write("user-1", "B", VaultDatasets.ME, gson.toJson(testSession().me)) // B no longer in snapshot.
        assertNull(api.repository(v).loadSessionOffline())
        assertTrue(api.requests.isEmpty())
    }

    @Test fun offlineResolvedFalseRemainsFalse() = runSessionIo {
        for (flags in listOf("{}", "{\"genetics\":false}")) {
            val saved = requireNotNull(api.repository(vault(flags)).loadSessionOffline())
            assertEquals(FlagResolution.RESOLVED, saved.flagResolution)
            assertFalse(saved.flag("genetics"))
        }
    }

    @Test fun offlineResolvedHistoryRequiresExplicitTrue() = runSessionIo {
        for ((flags, enabled) in listOf("{}" to false, """{"sleep":true,"labs":true}""" to true)) {
            val repo = api.repository(vault(flags))
            val saved = requireNotNull(repo.loadSessionOffline())
            assertEquals(FlagResolution.RESOLVED, saved.flagResolution)
            assertEquals(enabled, saved.flag("sleep"))
            assertEquals(enabled, saved.flag("labs"))
            assertFalse(saved.flag("hub_builder"))
            assertFalse(saved.featureFlagsLive)
            repo.refreshVaultSoon(saved)
            repo.refreshVaultNow(saved)
            assertTrue(api.requests.isEmpty())
        }
    }

    @Test fun offlineHistoryStartsNoSyncOrExtraction() = runSessionIo {
        val repo = api.repository(vault("{\"genetics\":true,\"lab_extraction\":true}"))
        val saved = requireNotNull(repo.loadSessionOffline())
        repo.refreshVaultSoon(saved)
        repo.refreshVaultNow(saved)
        assertTrue(saved.flag("genetics"))
        assertFalse(saved.featureFlagsLive)
        assertTrue(api.requests.isEmpty())
    }

    @Test fun live404CannotUseStaleTrue() = runSessionIo {
        val repo = api.repository(vault())
        val me = testSession().me
        api.on("me", gson.toJson(me.copy(units = me.units + me.units.first().copy(id = "B", is_personal = false))))
            .on("families/B/members", "[]")
            .on("feature-flags", "{\"detail\":\"feature not available\"}", statusCode = 404)
        val error = runCatching { repo.loadSession(refreshVault = false, applyPreferences = false, preferredFamilyId = "B") }.exceptionOrNull()
        assertEquals(404, (error as retrofit2.HttpException).code())
        api.assertNoUnmatchedRequests()
    }

    @Test fun flagFailurePreservesTokensVaultQueue() = runSessionIo {
        val v = vault()
        val repo = api.repository(v)
        repo.tokens.save(TokenPair(access_token = "saved-access", refresh_token = "saved-refresh"))
        val before = v.baseSnapshot()
        val me = testSession().me
        api.on("me", gson.toJson(me.copy(units = me.units + me.units.first().copy(id = "B", is_personal = false))))
            .on("families/B/members", "[]").on("feature-flags", "{}", statusCode = 503)
        assertTrue(runCatching { repo.loadSession(refreshVault = false, applyPreferences = false, preferredFamilyId = "B") }.isFailure)
        assertTrue(repo.hasSession())
        assertEquals(before, v.baseSnapshot())
        api.assertNoUnmatchedRequests()
    }

    // Compare ciphertext without printing clinical data or tokens on failure.
    private fun OfflineVault.baseSnapshot(): List<String> = tmp.root.walkTopDown().filter { it.isFile }
        .sortedBy { it.path }.map { file -> file.relativeTo(tmp.root).path + ":" +
            java.security.MessageDigest.getInstance("SHA-256").digest(file.readBytes()).joinToString("") { "%02x".format(it) } }
        .toList()
}
