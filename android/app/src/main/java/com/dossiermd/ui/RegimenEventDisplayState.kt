package com.dossiermd.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.EventOut
import com.dossiermd.data.Session
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.offline.OfflinePolicy

// TWIN: web useRegimenEventDisplay.ts / iOS UI/RegimenEventDisplayState.swift.
// Repository identity participates in the key; no role or selected header person is authority.
// A retired read stays retired across scope round trips; only current denials reach the owner boundary.
// SupplementsRefresh advances refreshRevision (web's supplements invalidation / iOS owner subscription).
data class RegimenDisplayScope(
    val repository: Any, val userId: String, val familyId: String, val selfMemberId: String?,
    val generation: Long, val unlocked: Boolean, val countsOnly: Boolean,
    val refreshRevision: Int = 0,
) {
    val canRead: Boolean get() = unlocked && !countsOnly && !selfMemberId.isNullOrEmpty()
}

class RegimenEventDisplayState {
    // Observable: a retry or refresh re-begins under a new scope WITHOUT touching `rows`/`error` (they are already
    // empty/false), so a plain field left the rows composed against the old, empty owner and the loaded private
    // names never appeared until something else recomposed.
    private var owner by mutableStateOf<RegimenDisplayScope?>(null)
    private var request = 0
    private var rows by mutableStateOf<List<SupplementOut>>(emptyList())
    private var error by mutableStateOf(false)

    fun begin(scope: RegimenDisplayScope): Int {
        clear()
        owner = scope
        return request
    }
    fun clear() { request++; owner = null; rows = emptyList(); error = false }
    fun settle(
        scope: RegimenDisplayScope, attempt: Int, result: Result<List<SupplementOut>>,
        onAuthorizationError: (Throwable) -> Boolean,
    ) {
        if (owner != scope || request != attempt || !scope.canRead) return
        val failure = result.exceptionOrNull()
        if (failure != null && OfflinePolicy.isSessionRejected(failure)) {
            clear()
            onAuthorizationError(failure)
            return
        }
        rows = result.getOrNull()?.filter { it.member_id == scope.selfMemberId } ?: emptyList()
        error = result.isFailure
    }
    fun failed(scope: RegimenDisplayScope): Boolean = owner == scope && scope.canRead && error
    fun display(event: EventOut, scope: RegimenDisplayScope): RegimenEventDisplay {
        val item = if (owner == scope && scope.canRead) rows.firstOrNull {
            it.id == event.supplement_id && it.member_id == event.member_id
        } else null
        return regimenEventDisplay(event, item, scope.selfMemberId, scope.unlocked, scope.countsOnly)
    }
}

data class RegimenEventDisplayRead(
    val display: (EventOut) -> RegimenEventDisplay, val error: Boolean, val retry: () -> Unit,
)

/** Screen-owned read. The caller must route denials to its protected-content authorization boundary. */
@Composable
fun rememberRegimenEventDisplay(
    repo: DossierMDRepository, session: Session, unlocked: Boolean, countsOnly: Boolean,
    onAuthorizationError: (Throwable) -> Boolean,
): RegimenEventDisplayRead {
    val reject by rememberUpdatedState(onAuthorizationError)
    val generation by repo.tokens.sessionBoundary.collectAsState()
    val scope = RegimenDisplayScope(repo, session.me.id, session.activeFamilyId, session.selfMemberId,
        generation, unlocked, countsOnly, SupplementsRefresh.version)
    val state = remember(scope) { RegimenEventDisplayState() }
    var attempt by remember(scope) { mutableStateOf(0) }
    DisposableEffect(state) { onDispose { state.clear() } }
    // Keyed on the recovery sweep too: a read skipped while known offline comes back with the app.
    val recovery = OfflineState.recoveryVersion
    LaunchedEffect(state, attempt, recovery) {
        val request = state.begin(scope)
        if (scope.canRead && repo.tokens.sessionOwnerGeneration() == scope.generation) {
            // Known offline, no request is started (the offline-responsiveness rule); the titles stay
            // neutral and the read comes back with the recovery sweep. TWIN: iOS load(_:_:onAuthorizationError:).
            val result = if (OfflineState.shortCircuit) {
                Result.failure(java.io.IOException("Private reminder details are unavailable offline"))
            } else boundedRead {
                repo.rawApi.supplements(scope.familyId, scope.selfMemberId, includeInactive = true)
            }
            if (repo.tokens.sessionOwnerGeneration() == scope.generation && SupplementsRefresh.version == scope.refreshRevision)
                state.settle(scope, request, result, reject)
        }
    }
    val current = scope.copy(generation = repo.tokens.sessionOwnerGeneration(), refreshRevision = SupplementsRefresh.version)
    return RegimenEventDisplayRead(
        display = { event -> state.display(event, current.copy(generation = repo.tokens.sessionOwnerGeneration(), refreshRevision = SupplementsRefresh.version)) },
        error = state.failed(current),
        retry = { state.clear(); attempt++ },
    )
}
