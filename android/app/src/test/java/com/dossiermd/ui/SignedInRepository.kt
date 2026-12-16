package com.dossiermd.ui

import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.TokenPair
import com.dossiermd.data.offline.OfflineVault
import okhttp3.OkHttpClient

/** Standalone capture screens have a signed-in owner, even without a MainViewModel.
 * Keep FakeApi.repository tokenless for cold-start/restore tests. The caller owns a
 * SessionHarnessCleanupRule so these durable credentials and senders cannot leak. */
fun FakeApi.signedInRepository(vault: OfflineVault? = null, client: OkHttpClient? = null): DossierMDRepository =
    repository(vault, client).also { repo ->
        runSessionIo { repo.tokens.save(TokenPair("access", "refresh")) }
    }
