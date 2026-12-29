package com.dossiermd.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.State
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import com.dossiermd.data.FlagResolution
import com.dossiermd.data.Session
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import com.dossiermd.ui.design.SectionLoading

internal val LocalFeatureAvailabilityRetry = androidx.compose.runtime.compositionLocalOf<(() -> Unit)?> { null }

/** Foreground admission only. Exports, vault sync and cleanup retain their own authority.
 * Twins: web featureReadGate and iOS FeatureReadGate. Empty keys mean core clinical reads. */
internal class FeatureReadOwner(
    private val captured: Session,
    private val keys: List<String>,
    private val live: Boolean,
    private val current: () -> Session,
) {
    private var retired = false
    private val jobs = mutableSetOf<Job>()
    val allowed: Boolean get() = !retired && current().let {
        it.me.id == captured.me.id && it.sessionEpoch == captured.sessionEpoch &&
            it.activeFamilyId == captured.activeFamilyId && it.role == captured.role &&
            it.me.hidden_features.toSet() == captured.me.hidden_features.toSet() &&
            (if (keys.isEmpty()) it.flagResolution != FlagResolution.PENDING else it.flagResolution == FlagResolution.RESOLVED) &&
            (!live || it.featureFlagsLive) && keys.all(it::flag)
    }
    fun assertCurrent() {
        if (!allowed) throw CancellationException("Foreground read retired")
    }
    /** A keyed write's admission check. Owner retirement or a failed availability check inside
     * `runKeyed` must END the attempt as an ordinary failure (UNKNOWN, with Retry); a
     * CancellationException is rethrown by FormWriteState and would leave it SUBMITTING. */
    fun assertWritable() {
        if (!allowed || (live && keys.isNotEmpty() && current().featureFlagsError)) throw FeatureWriteRetired()
    }
    fun retire() {
        retired = true
        jobs.toList().forEach { it.cancel() }
        jobs.clear()
    }
    suspend fun <T> read(block: suspend () -> T): T {
        assertCurrent()
        if (live && keys.isNotEmpty() && current().featureFlagsError) throw CancellationException("Availability check failed")
        val job = currentCoroutineContext()[Job]
        job?.let(jobs::add)
        try {
            currentCoroutineContext().ensureActive()
            return block().also {
                currentCoroutineContext().ensureActive()
                assertCurrent()
            }
        } finally {
            job?.let(jobs::remove)
        }
    }
}

@Composable
internal fun rememberFeatureReadOwner(session: Session, keys: List<String> = emptyList(), identity: Any? = null, live: Boolean = false): FeatureReadOwner {
    val current = rememberUpdatedState(session)
    val ready = if (keys.isEmpty()) session.flagResolution != FlagResolution.PENDING else keys.all(session::flag)
    val owner = remember(session.me.id, session.sessionEpoch, session.activeFamilyId, ready,
        keys.map(session::flag), session.me.hidden_features.toSet(), session.role, if (live) session.featureFlagsLive else true, keys, identity, live) {
        FeatureReadOwner(session, keys, live) { current.value }
    }
    DisposableEffect(owner) { onDispose { owner.retire() } }
    return owner
}

@Composable
internal fun <T> featureLoad(
    session: Session,
    keys: List<String>,
    key: Any?,
    // Callers with a separate refresh counter name the record identity explicitly.
    identity: Any? = key,
    block: suspend () -> T,
): State<Result<T>?> {
    val owner = rememberFeatureReadOwner(session, keys, identity)
    val state = remember(owner) { mutableStateOf<Result<T>?>(null) }
    val latest = rememberUpdatedState(block)
    ForgetClosedList(state)
    LaunchedEffect(owner, key, OfflineState.recoveryVersion) {
        if (owner.allowed) {
            val begun = PrivateOmitted.begin(state)
            val answer = boundedRead { owner.read { latest.value() } }
            owner.assertCurrent()
            currentCoroutineContext().ensureActive()
            state.value = answer
            PrivateOmitted.answered(state, begun)
        }
    }
    return state
}

@Composable
internal fun <T> featureScopedRead(
    session: Session,
    keys: List<String>,
    identity: Any?,
    refresh: Any?,
    retainOnRefreshFailure: Boolean = false,
    read: suspend () -> T,
): ScopedReadState<T> {
    val owner = rememberFeatureReadOwner(session, keys, identity)
    if (!owner.allowed) return ScopedReadState()
    return scopedRead(listOf(owner, identity), refresh, retainOnRefreshFailure = retainOnRefreshFailure) {
        owner.read(read)
    }
}

@Composable
internal fun FeatureAvailability(session: Session, onRetry: () -> Unit) {
    ScreenColumn(if (session.flagResolution == FlagResolution.ERROR) "Page availability" else "Checking page availability") {
        if (session.flagResolution == FlagResolution.ERROR) {
            MutedText("Page availability couldn't be checked.")
            com.dossiermd.ui.design.TextButton(onClick = onRetry) {
                androidx.compose.material3.Text("Try again")
            }
        } else SectionLoading()
    }
}

@Composable
internal fun <T> featureDocumentSlice(session: Session, keys: List<String>, identity: Any?, refresh: Any?, read: suspend () -> T): DocumentSliceState<T> {
    val owner = rememberFeatureReadOwner(session, keys, identity)
    if (!owner.allowed) return DocumentSliceState()
    return documentSlice(listOf(owner, identity), refresh) { owner.read(read) }
}

/** non-destructive retry beside the mounted content. Twin: web/iOS availability notice. */
@Composable
internal fun FeatureAvailabilityNotice(session: Session) {
    val retry = LocalFeatureAvailabilityRetry.current
    if (session.featureFlagsError) {
        androidx.compose.foundation.layout.Column {
            MutedText("Couldn't check whether this page is available. Try again.")
            com.dossiermd.ui.design.TextButton(onClick = { retry?.invoke() }) {
                androidx.compose.material3.Text("Try again")
            }
        }
    }
}

/** Thrown by [FeatureReadOwner.assertWritable]: not a cancellation, so a keyed write fails visibly. */
internal class FeatureWriteRetired : IllegalStateException("Feature access changed during this save")
