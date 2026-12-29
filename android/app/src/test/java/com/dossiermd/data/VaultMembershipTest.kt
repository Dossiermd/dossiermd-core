package com.dossiermd.data

import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.ui.FAMILY_ID
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.runSessionIo
import com.dossiermd.ui.testSession
import com.google.gson.Gson
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/** TWIN: ios/DossierMDTests/VaultMembershipTests.swift. Only a live /me can revoke a vault. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class VaultMembershipTest {
    @get:Rule val tmp = TemporaryFolder()
    private val me = testSession().me
    private val api = FakeApi()
    private lateinit var vault: OfflineVault
    private lateinit var repo: DossierMDRepository
    private lateinit var exports: File
    private lateinit var unrelated: File

    @Before fun setup() {
        OfflineState.markOnline()
        val context = RuntimeEnvironment.getApplication()
        context.getSharedPreferences("export_cleanup", android.content.Context.MODE_PRIVATE).edit().clear().commit()
        val key = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
        vault = OfflineVault(tmp.root) { key }
        val base = api.repository()
        repo = DossierMDRepository(base.rawApi, base.tokens, base.health, vault = vault, appContext = context)
        runBlocking { repo.tokens.save(TokenPair("access", "refresh")) }
        vault.setActiveScope(me.id, FAMILY_ID)
        vault.write(me.id, FAMILY_ID, VaultDatasets.ME, Gson().toJson(me))
        vault.write(me.id, FAMILY_ID, VaultDatasets.MEMBERS, "[]")
        vault.write(me.id, FAMILY_ID, VaultDatasets.FEATURE_FLAGS, "{}")
        runBlocking {
            vault.queue(me.id).enqueue(OfflineQueue.PendingWrite(
                "pending-1", "measurement", FAMILY_ID, "measurements", "{}", 1_788_851_100_000L,
            ))
        }
        exports = File(context.cacheDir, "exports").apply { mkdirs() }
        File(exports, "archive.zip").writeText("synthetic archive")
        File(exports, "nested").mkdirs()
        File(exports, "nested/export.json").writeText("{}")
        unrelated = File(context.cacheDir, "unrelated.txt").apply { writeText("keep") }
        api.on("me", Gson().toJson(me))
            .on("families/$FAMILY_ID/members", "[]")
            .on("feature-flags", "{}")
            .on("families/$FAMILY_ID/usage", "{}")
    }

    @After fun teardown() {
        runBlocking { repo.tokens.clear() }
        api.stop()
        exports.setWritable(true, true)
        exports.deleteRecursively()
        RuntimeEnvironment.getApplication().getSharedPreferences("export_cleanup", android.content.Context.MODE_PRIVATE).edit().clear().commit()
        unrelated.delete()
        OfflineState.markOnline()
    }

    @Test fun removedFamilyIsWipedEvenWhenTheNextSessionReadFails() {
        val replacement = me.units.first().copy(id = "family-2")
        api.on("me", Gson().toJson(me.copy(units = listOf(replacement))))
            .on("families/family-2/members", "{}", statusCode = 503)

        assertTrue(runSessionIo { runCatching { repo.loadSession(refreshVault = false) }.isFailure })

        assertWiped()
    }

    @Test fun noMembershipsWipesBeforeTryingToSelectAFamily() {
        api.on("me", Gson().toJson(me.copy(units = emptyList())))

        assertTrue(runSessionIo { runCatching { repo.loadSession(refreshVault = false) }.isFailure })

        assertWiped()
    }

    @Test fun heldFamilyIsCheckedAfterTheSameUserClaimsIt() {
        runBlocking { repo.retainOfflineVault() }
        api.on("me", Gson().toJson(me.copy(units = emptyList())))

        assertTrue(runSessionIo { runCatching { repo.loadSession(refreshVault = false) }.isFailure })

        assertWiped()
        assertNull(vault.heldUser())
    }

    @Test fun failedExportDeletionRetriesAfterTheNextSuccessfulMeEvenAfterRestart() {
        val context = RuntimeEnvironment.getApplication()
        val prefs = context.getSharedPreferences("export_cleanup", android.content.Context.MODE_PRIVATE)
        api.on("me", Gson().toJson(me.copy(units = emptyList())))
        assertTrue(exports.setWritable(false, false))
        try {
            assertTrue(runSessionIo { runCatching { repo.loadSession(refreshVault = false) }.isFailure })
            assertNull(vault.activeScope())
            assertTrue(File(exports, "archive.zip").exists())
            assertTrue(prefs.getLong("pending_export_cleanup_generation", 0) > 0)
        } finally {
            assertTrue(exports.setWritable(true, true))
        }

        // The scope is already gone; the durable generation, not that scope, must trigger the retry.
        repo = DossierMDRepository(repo.rawApi, repo.tokens, repo.health, vault = vault, appContext = context)
        api.on("me", "{}", statusCode = 503)
        assertTrue(runSessionIo { runCatching { repo.loadSession(refreshVault = false) }.isFailure })
        assertTrue(File(exports, "archive.zip").exists())
        assertTrue(prefs.getLong("pending_export_cleanup_generation", 0) > 0)
        api.on("me", Gson().toJson(me))
        runSessionIo { repo.loadSession(refreshVault = false) }

        assertWiped()
        assertFalse(prefs.contains("pending_export_cleanup_generation"))
        // Retrying again is harmless after every export has been removed.
        runSessionIo { repo.loadSession(refreshVault = false) }
        assertWiped()
    }

    @Test fun anOlderCleanupCannotAcknowledgeANewerFailedRequestFromAnotherRepository() {
        val context = RuntimeEnvironment.getApplication()
        val prefs = context.getSharedPreferences("export_cleanup", android.content.Context.MODE_PRIVATE)
        val parked = CountDownLatch(1)
        val resume = CountDownLatch(1)
        val pool = Executors.newSingleThreadExecutor()
        api.on("me", Gson().toJson(me.copy(units = emptyList())))
        repo.beforeExportCleanupAcknowledged = {
            parked.countDown()
            assertTrue("older cleanup was not released", resume.await(15, TimeUnit.SECONDS))
        }
        val older = pool.submit<Boolean> {
            runBlocking { runCatching { repo.loadSession(refreshVault = false) }.isFailure }
        }
        try {
            assertTrue("older cleanup did not reach acknowledgement", parked.await(15, TimeUnit.SECONDS))
            assertTrue(exports.listFiles()!!.isEmpty())
            val checked = prefs.getLong("pending_export_cleanup_generation", 0)
            assertTrue(checked > 0)
            // A second repository publishes and wipes another vault while the old retry is paused.
            vault.setActiveScope(me.id, FAMILY_ID)
            vault.write(me.id, FAMILY_ID, VaultDatasets.ME, Gson().toJson(me))
            val remaining = File(exports, "newer-archive.zip").apply { writeText("synthetic newer archive") }
            val newer = DossierMDRepository(repo.rawApi, repo.tokens, repo.health, vault = vault, appContext = context)
            assertTrue(exports.setWritable(false, false))
            try {
                assertTrue(runSessionIo { runCatching { newer.loadSession(refreshVault = false) }.isFailure })
            } finally {
                assertTrue(exports.setWritable(true, true))
            }
            assertNull(vault.activeScope())
            assertTrue(remaining.exists())
            val latest = prefs.getLong("pending_export_cleanup_generation", 0)
            assertTrue(latest > checked)
            resume.countDown()
            assertTrue(older.get(15, TimeUnit.SECONDS))
            assertEquals(latest, prefs.getLong("pending_export_cleanup_generation", 0))

            // The old acknowledgement must leave the new request available to the next live /me.
            api.on("me", Gson().toJson(me))
            runSessionIo { newer.loadSession(refreshVault = false) }
            assertFalse("the older cleanup lost the newer retry request", remaining.exists())
            assertWiped()
            assertFalse(prefs.contains("pending_export_cleanup_generation"))
            assertEquals(latest, prefs.getLong("export_cleanup_generation", 0))
        } finally {
            resume.countDown()
            exports.setWritable(true, true)
            pool.shutdownNow()
        }
    }

    @Test fun cleanupGenerationsKeepIncreasingAfterSuccessAcrossRepositories() {
        val context = RuntimeEnvironment.getApplication()
        val prefs = context.getSharedPreferences("export_cleanup", android.content.Context.MODE_PRIVATE)
        api.on("me", Gson().toJson(me.copy(units = emptyList())))
        assertTrue(runSessionIo { runCatching { repo.loadSession(refreshVault = false) }.isFailure })
        val completed = prefs.getLong("export_cleanup_generation", 0)
        assertTrue(completed > 0)
        assertFalse(prefs.contains("pending_export_cleanup_generation"))
        vault.setActiveScope(me.id, FAMILY_ID)
        vault.write(me.id, FAMILY_ID, VaultDatasets.ME, Gson().toJson(me))
        File(exports, "archive.zip").writeText("synthetic archive")
        val newer = DossierMDRepository(repo.rawApi, repo.tokens, repo.health, vault = vault, appContext = context)
        assertTrue(exports.setWritable(false, false))
        try {
            assertTrue(runSessionIo { runCatching { newer.loadSession(refreshVault = false) }.isFailure })
            assertEquals(completed + 1, prefs.getLong("export_cleanup_generation", 0))
            assertEquals(completed + 1, prefs.getLong("pending_export_cleanup_generation", 0))
        } finally {
            assertTrue(exports.setWritable(true, true))
        }
        api.on("me", Gson().toJson(me))
        runSessionIo { newer.loadSession(refreshVault = false) }
        assertWiped()
        assertEquals(completed + 1, prefs.getLong("export_cleanup_generation", 0))
        assertFalse(prefs.contains("pending_export_cleanup_generation"))
    }

    @Test fun anExistingBooleanRequestMigratesWithoutLosingAFailedCleanup() {
        val prefs = RuntimeEnvironment.getApplication().getSharedPreferences("export_cleanup", android.content.Context.MODE_PRIVATE)
        assertTrue(prefs.edit().putBoolean("pending_export_cleanup", true).commit())
        assertTrue(exports.setWritable(false, false))
        try {
            runSessionIo { repo.loadSession(refreshVault = false) }
            assertTrue(File(exports, "archive.zip").exists())
            assertTrue(prefs.getLong("pending_export_cleanup_generation", 0) > 0)
            assertFalse(prefs.contains("pending_export_cleanup"))
        } finally {
            assertTrue(exports.setWritable(true, true))
        }
        runSessionIo { repo.loadSession(refreshVault = false) }
        assertTrue(exports.listFiles()!!.isEmpty())
        assertFalse(prefs.contains("pending_export_cleanup_generation"))
        assertEquals(me.id to FAMILY_ID, vault.activeScope())
        assertEquals(1, runBlocking { vault.queue(me.id).snapshot().size })
    }

    @Test fun anExistingMembershipKeepsTheVaultQueueAndExports() {
        runSessionIo { repo.loadSession(refreshVault = false) }

        assertPreserved()
    }

    @Test fun aMembershipOutsideThePersonalFamilyKeepsTheVault() {
        api.on("me", Gson().toJson(me.copy(units = listOf(
            me.units.first().copy(id = "family-2"),
            me.units.first().copy(is_personal = false),
        )))).on("families/family-2/members", "[]").on("families/family-2/usage", "{}")

        assertEquals("family-2", runSessionIo { repo.loadSession(refreshVault = false) }.activeFamilyId)

        assertPreserved()
    }

    @Test fun anUnreachableOrUndecodableMeNeverWipes() {
        // The right account, but no word about its families: not "in none".
        val noFamilies = Gson().toJsonTree(me).asJsonObject.apply { remove("units") }.toString()
        for ((body, status) in listOf("{}" to 503, "<html>Sign in</html>" to 403, "<html>Sign in</html>" to 200, noFamilies to 200)) {
            api.on("me", body, statusCode = status)

            assertTrue(runSessionIo { runCatching { repo.loadSession(refreshVault = false) }.isFailure })

            assertPreserved()
            assertNotNull(runSessionIo { repo.loadSessionOffline() })
            OfflineState.markOnline()
        }
    }

    @Test fun aMeDeadlineNeverWipes() {
        api.on("me", Gson().toJson(me.copy(units = emptyList())), bodyDelayMs = 2_000)

        assertTrue(runSessionIo {
            runCatching { repo.loadSession(refreshVault = false, callDeadlineMs = 100) }.isFailure
        })

        assertPreserved()
    }

    @Test fun anotherAccountsVaultIsNotWipedByAnOlderSessionRead() {
        vault.setActiveScope("new-account", "new-family")
        api.on("me", Gson().toJson(me.copy(units = emptyList())))

        assertTrue(runSessionIo { runCatching { repo.loadSession(refreshVault = false) }.isFailure })

        assertEquals("new-account" to "new-family", vault.activeScope())
        assertTrue(File(tmp.root, me.id).exists())
        assertTrue(File(exports, "archive.zip").exists())
        assertTrue(File(exports, "nested/export.json").exists())
    }

    @Test fun anAccountSwitchBetweenMembershipCheckAndWipeKeepsTheNewSnapshotAndQueue() {
        val checked = vault.scopeStamp()
        assertEquals(me.id, checked.scope?.first)
        assertFalse(com.dossiermd.data.offline.OfflinePolicy.vaultFamilyStillMember(checked.scope?.second, emptyList()))
        vault.setActiveScope("new-account", "new-family")
        vault.write("new-account", "new-family", VaultDatasets.ME, "new-account-data")
        assertEquals("new-account-data", vault.read("new-account", "new-family", VaultDatasets.ME)?.first)
        val queue = vault.queue("new-account")
        runBlocking {
            queue.enqueue(OfflineQueue.PendingWrite(
                "other-pending", "measurement", "new-family", "measurements", "{}", 1_788_851_100_000L,
            ))
            assertFalse(vault.wipeIfScope(checked,
                beforeWipe = { throw AssertionError("stale scope must not request export cleanup") },
                afterWipe = { throw AssertionError("stale scope must not delete the key") },
            ))
            assertFalse(repo.wipeOfflineVaultIfScope(checked))
        }

        assertEquals("new-account" to "new-family", vault.activeScope())
        assertEquals("new-account-data", vault.read("new-account", "new-family", VaultDatasets.ME)?.first)
        assertEquals(listOf("other-pending"), runBlocking { queue.snapshot().map { it.idempotencyKey } })
        assertTrue(File(exports, "archive.zip").exists())
        assertFalse(RuntimeEnvironment.getApplication().getSharedPreferences("export_cleanup", android.content.Context.MODE_PRIVATE)
            .contains("pending_export_cleanup_generation"))
    }

    @Test fun aStaleGenerationCannotWipeEvenAfterReturningToTheSameScope() {
        val checked = vault.scopeStamp()
        vault.setActiveScope("new-account", "new-family")
        vault.setActiveScope(me.id, FAMILY_ID)

        assertFalse(vault.wipeIfScope(checked,
            beforeWipe = { throw AssertionError("stale generation must not request export cleanup") },
            afterWipe = { throw AssertionError("stale generation must not delete the key") },
        ))
        assertFalse(runBlocking { repo.wipeOfflineVaultIfScope(checked) })

        assertPreserved()
    }

    private fun assertWiped() {
        assertNull(vault.activeScope())
        assertFalse(File(tmp.root, me.id).exists())
        assertFalse(File(tmp.root, "vault.key").exists())
        assertTrue(exports.isDirectory)
        assertTrue(exports.listFiles()!!.isEmpty())
        assertTrue(unrelated.exists())
        assertTrue(runBlocking { repo.hasSession() })
    }

    private fun assertPreserved() {
        assertEquals(me.id to FAMILY_ID, vault.activeScope())
        assertNotNull(vault.read(me.id, FAMILY_ID, VaultDatasets.ME))
        assertEquals(1, runBlocking { vault.queue(me.id).snapshot().size })
        assertTrue(File(exports, "archive.zip").exists())
        assertTrue(File(exports, "nested/export.json").exists())
    }
}
