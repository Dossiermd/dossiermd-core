package com.dossiermd.ui

import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.google.gson.Gson
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.*
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class ReplayPublicationTest {
    @get:Rule val tmp = TemporaryFolder()
    private fun race(switchFamily: Boolean) = runBlocking {
        val store = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32), "AES") }
        store.setActiveScope("user-1", FAMILY_ID)
        val queue = store.queue("user-1")
        val api = FakeApi().strict().on("me", Gson().toJson(testSession().me), bodyDelayMs = 500)
        try {
            val work = launch { api.repository(store).refreshVaultNow(testSession(), queueOwner = queue) }
            withTimeout(5_000) { while (api.requests.isEmpty()) delay(10) }
            if (switchFamily) store.setActiveScope("user-1", "new-family") else store.wipeAll()
            work.join()
            assertNull(store.read("user-1", FAMILY_ID, VaultDatasets.ME))
            assertEquals(if (switchFamily) "user-1" to "new-family" else null, store.activeScope())
            assertEquals(listOf("GET me"), api.requests.toList())
            api.assertNoUnmatchedRequests()
        } finally { api.stop() }
    }
    @Test fun delayedReplaySnapshotCannotRecreateWipedVault() = race(false)
    @Test fun delayedReplaySnapshotCannotPublishIntoFormerFamily() = race(true)
}
