package com.dossiermd.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session

/** Standalone fixture host. Production must supply its MainViewModel-owned holder. */
@Composable
internal fun StandaloneApiKeysScreen(
    repo: DossierMDRepository,
    session: Session? = null,
    now: () -> Long = System::currentTimeMillis,
    onBack: (() -> Unit)? = null,
) {
    val scope = rememberCoroutineScope()
    val writes = remember(repo, session?.me?.id, session?.activeFamilyId) { ApiKeyCreateWrites(scope) }
    ApiKeysScreen(repo, session, now, onBack, createWrites = writes)
}
