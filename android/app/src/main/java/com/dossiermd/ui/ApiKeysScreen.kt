package com.dossiermd.ui

import android.net.Uri
import androidx.activity.compose.BackHandler
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Key
import com.dossiermd.ui.design.CentredState
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.ListDetailLayout
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.ListReadLoading
import com.dossiermd.ui.design.ListReadSkeletonSection
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RetainedDataBanner
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.design.isTwoPane
import com.dossiermd.ui.theme.Tone
import kotlinx.coroutines.CancellationException
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.key
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import kotlinx.coroutines.delay
import kotlinx.coroutines.Job
import kotlinx.coroutines.isActive
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.autofill.ContentType
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.SecureFlagPolicy
import androidx.compose.ui.unit.dp
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import com.dossiermd.data.ApiEnvironment
import com.dossiermd.data.Session
import com.dossiermd.data.ApiTokenOut
import com.dossiermd.data.ApiTokenCreate
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.errorDetailCode
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.FormDialog
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch
import java.time.Instant

// TWIN: web lib/apiUsage.ts ↔ iOS Screens/ApiKeysScreen.swift.
internal const val API_USAGE_REFRESH_MS = 30_000L
internal const val API_USAGE_NOTE = "Refreshes every 30 seconds while open. Last-used times are rounded to the latest recorded use and can lag activity by up to a minute."
internal fun apiUsageSummary(requests: Int, errors: Int): String {
    if (requests == 0) return "No requests yet"
    return "$requests ${if (requests == 1) "request" else "requests"} in the last 30 days" +
        if (errors > 0) " · $errors ${if (errors == 1) "error" else "errors"}" else ""
}

/**
 * API keys — the Android arm of the public developer API:
 * create + list + revoke + usage. Creating a key re-checks the current password and
 * any enrolled second factor. Deliberately subdued: reached from a card at the bottom of Settings, not
 * the nav — most users never need this, and the copy says so. Twin: web
 * `pages/DeveloperPage.tsx` ↔ iOS `Screens/ApiKeysScreen.swift`.
 */
@Composable
fun ApiKeysScreen(
    repo: DossierMDRepository,
    session: Session? = null,
    now: () -> Long = System::currentTimeMillis,
    onBack: (() -> Unit)? = null,
    createWrites: ApiKeyCreateWrites,
) {
    val accountId = session?.me?.id
    val familyId = session?.activeFamilyId
    key(repo, accountId, familyId, session?.role, session?.canEdit) {
        ApiKeysContent(repo, accountId, familyId, now, onBack, createWrites, session?.canCreateApiKey == true, session?.me)
    }
}

private suspend fun <T> apiKeysOwnedRequest(
    onAuthorizationError: (Throwable) -> Boolean,
    request: suspend () -> T,
): T = try {
    request()
} catch (cancelled: CancellationException) {
    throw cancelled
} catch (error: Exception) {
    onAuthorizationError(error)
    throw error
}

@Composable
private fun ApiKeysContent(
    repo: DossierMDRepository,
    accountId: String?,
    familyId: String?,
    now: () -> Long,
    onBack: (() -> Unit)?,
    createWrites: ApiKeyCreateWrites,
    createAllowed: Boolean,
    me: com.dossiermd.data.Me?,
) {
    var authorizationFailure by remember { mutableStateOf<Pair<Throwable, Long>?>(null) }
    var authorizationGeneration by remember { mutableStateOf(0) }
    val requestGeneration = authorizationGeneration
    val rejectIfUnauthorized: (Throwable) -> Boolean = { error ->
        val rejected = OfflinePolicy.isSessionRejected(error)
        if (rejected && requestGeneration == authorizationGeneration) {
            authorizationFailure = error to System.currentTimeMillis()
            authorizationGeneration++
        }
        rejected
    }
    val rejection = authorizationFailure
    if (rejection != null) {
        ScreenColumn(
            "API keys",
            eyebrow = "More · System",
            intro = "Keys for scripts and integrations you run yourself.",
            onBack = onBack,
        ) {
            ListReadError(
                title = "Could not load API keys",
                description = "Access to API keys was rejected. Retry before showing protected key data again.",
                error = rejection.first,
                attemptedAt = rejection.second,
                onRetry = { authorizationFailure = null },
            )
        }
    } else {
        key(authorizationGeneration) {
            ApiKeysProtectedContent(repo, accountId, familyId, now, onBack, rejectIfUnauthorized, createWrites, createAllowed, me)
        }
    }
}

@Composable
private fun ApiKeysProtectedContent(
    repo: DossierMDRepository,
    accountId: String?,
    familyId: String?,
    now: () -> Long,
    onBack: (() -> Unit)?,
    onAuthorizationError: (Throwable) -> Boolean,
    createWrites: ApiKeyCreateWrites,
    createAllowed: Boolean,
    me: com.dossiermd.data.Me?,
) {
    var refresh by remember { mutableStateOf(0) }
    var openUsageIds by remember { mutableStateOf(emptySet<String>()) }
    var reading by remember { mutableStateOf(0) }
    // TWIN: web DeveloperPage ↔ iOS ApiKeysUsageReads. Opening a row starts its own
    // scoped usage read; createWrites.refresh invalidates the list even during a read.
    // Set synchronously so focus/manual triggers in one turn coalesce before recomposition.
    var refreshQueued by remember { mutableStateOf(false) }
    val requestRefresh: () -> Unit = {
        if (!refreshQueued && reading == 0) { refreshQueued = true; refresh++ }
    }
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    var visible by remember { mutableStateOf(lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) }
    val pollScope = rememberCoroutineScope()
    var pollJob by remember { mutableStateOf<Job?>(null) }
    fun stopPolling() { pollJob?.cancel(); pollJob = null }
    fun startPolling() {
        stopPolling()
        if (visible && openUsageIds.isNotEmpty()) pollJob = pollScope.launch {
            while (isActive) {
                delay(API_USAGE_REFRESH_MS)
                if (!visible || openUsageIds.isEmpty()) break
                // Reads start on a composition frame. Keep the pending publication
                // cancellable until that frame too: cancelling a delay cannot undo
                // a refresh++ already queued just before the row collapses.
                launch {
                    withFrameNanos {
                        if (isActive && visible && openUsageIds.isNotEmpty()) requestRefresh()
                    }
                }
            }
        }
    }
    DisposableEffect(lifecycle) {
        val observer = LifecycleEventObserver { _, _ ->
            val next = lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)
            val resumed = next && !visible
            visible = next
            // Cancel at the event, before Compose can conflate a hide/resume into one frame.
            if (!next) stopPolling()
            else if (resumed) { requestRefresh(); startPolling() }
        }
        lifecycle.addObserver(observer)
        onDispose { stopPolling(); lifecycle.removeObserver(observer) }
    }
    val onUsageOpenChange: (String, Boolean) -> Unit = { id, open ->
        val wasPolling = openUsageIds.isNotEmpty()
        openUsageIds = if (open) openUsageIds + id else openUsageIds - id
        if (openUsageIds.isEmpty()) stopPolling()
        else if (!wasPolling) startPolling()
    }
    val onReadingChange: (Boolean) -> Unit = { busy -> reading += if (busy) 1 else -1 }
    val tokenState = scopedRead(
        identity = listOf(repo, accountId, familyId, "api-tokens"),
        refresh = refresh + createWrites.refresh,
        retainOnRefreshFailure = true,
        now = now,
    ) {
        reading++
        refreshQueued = false
        try { apiKeysOwnedRequest(onAuthorizationError) { repo.api.apiTokens() } }
        finally { reading-- }
    }
    val tokens = when {
        tokenState.data != null -> Result.success(tokenState.data)
        tokenState.error != null -> Result.failure(tokenState.error)
        else -> null
    }
    var revokedOpen by remember { mutableStateOf(false) }
    var selectedId by rememberSaveable(repo, accountId, familyId) {
        mutableStateOf<String?>(null)
    }
    var status by remember { mutableStateOf<String?>(null) }
    // A successful DELETE receipt outranks an older list response during refresh.
    // Do not invent a server revoked_at timestamp or retain this across identities.
    var acknowledgedRevokes by remember { mutableStateOf(emptySet<String>()) }
    val selectedToken = tokenState.data?.find { it.id == selectedId }
    val selectedTokenRevoked = selectedToken?.let {
        it.revoked_at != null || it.id in acknowledgedRevokes
    } == true
    LaunchedEffect(
        tokenState.data,
        tokenState.error,
        selectedId,
        revokedOpen,
        acknowledgedRevokes,
    ) {
        if (tokenState.data == null && tokenState.error != null) {
            revokedOpen = false
            selectedId = null
            status = null
            acknowledgedRevokes = emptySet()
        } else if (
            selectedId != null &&
            tokenState.data?.none { it.id == selectedId } == true
        ) {
            selectedId = null
        } else if (selectedTokenRevoked && !revokedOpen) {
            selectedId = null
        }
    }
    val current = selectedToken?.takeUnless { selectedTokenRevoked && !revokedOpen }
    val twoPane = isTwoPane()
    val list: @Composable () -> Unit = {
        ScreenColumn(
            "API keys",
            eyebrow = "More · System",
            intro = "Keys for scripts and integrations you run yourself.",
            onBack = onBack,
        ) {
        status?.let {
            SectionCard("Key revoked", tone = Tone.SAGE) {
                Text(it, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
            }
        }
        if (tokenState.data != null && tokenState.error != null && tokenState.succeededAt != null) {
            ApiKeysRetainedBanner(tokenState.succeededAt) { refresh++ }
        }
        if (createAllowed) Button(onClick = { createWrites.open() }) { Text("Create API key") }
        TextButton(onClick = requestRefresh) { Text("Refresh usage") }
        ListState(
            tokens,
            empty = "You have no API keys.",
            emptyContent = {
                Column(verticalArrangement = Arrangement.spacedBy(Space.cardGap)) {
                    EmptyState(
                        Icons.Outlined.Key,
                        "You have no API keys.",
                        "Create one only if a script or app asks for one.",
                    )
                    ApiKeysAbout()
                }
            },
            loadingContent = {
                ListReadLoading(
                    "Loading API keys",
                    listOf(
                        ListReadSkeletonSection(rows = 3, leading = false, trailing = true),
                        ListReadSkeletonSection(rows = 2, leading = false),
                    ),
                )
            },
            errorContent = { error ->
                ListReadError(
                    title = "Could not load API keys",
                    description = "The API key list is unavailable right now. No keys were created or revoked.",
                    error = error,
                    attemptedAt = tokenState.attemptedAt,
                    onRetry = { refresh++ },
                )
            },
            animateLoadingTransition = true,
        ) { list ->
            Column(verticalArrangement = Arrangement.spacedBy(Space.cardGap)) {
                val active = list.filter { it.revoked_at == null && it.id !in acknowledgedRevokes }
                val revoked = list.filter { it.revoked_at != null || it.id in acknowledgedRevokes }
                fun row(t: ApiTokenOut) = RecordRow(
                    t.name,
                    "${accessSummary(t)} · created ${fmtDate(t.created_at)}",
                    when {
                        t.revoked_at != null || t.id in acknowledgedRevokes -> RowTrail.Plain("Revoked")
                        isApiTokenExpired(t) -> RowTrail.Tag("Expired", Tone.OCHRE)
                        t.last_used_at == null -> RowTrail.Tag("Unused", Tone.OCHRE)
                        else -> RowTrail.Plain("Used ${fmtDate(t.last_used_at)}")
                    },
                    onClick = {
                        if (selectedId != t.id) selectedId?.let { onUsageOpenChange(it, false) }
                        selectedId = t.id
                    },
                    selected = if (twoPane) selectedId == t.id else null,
                )
                RecordListBody(listOf(RecordSection("Your API keys", active.map(::row).ifEmpty {
                    listOf(RecordRow("No active keys", "Create one only if a script or app asks for one."))
                })))
                if (revoked.isNotEmpty()) {
                    TextButton(onClick = { revokedOpen = !revokedOpen }) {
                        Text(if (revokedOpen) "Hide revoked keys" else "Revoked keys (${revoked.size})")
                    }
                    if (revokedOpen) RecordListBody(listOf(RecordSection("Revoked keys", revoked.map(::row))))
                }
                ApiKeysAbout()
            }
        }
        }
    }
    val detail: @Composable () -> Unit = {
        val selectedToken = current
        if (selectedToken == null) {
            CentredState {
                Text("Select an API key", style = MaterialTheme.typography.headlineSmall)
            }
        } else {
            key(selectedToken.id) {
                ApiKeyDetail(
                    repo = repo,
                    token = selectedToken,
                    embedded = twoPane,
                    retainedAt = tokenState.succeededAt
                        ?.takeIf { tokenState.error != null },
                    acknowledgedRevoked = selectedToken.id in acknowledgedRevokes,
                    refreshVersion = refresh + createWrites.refresh,
                    onUsageOpenChange = onUsageOpenChange,
                    onReadingChange = onReadingChange,
                    onRefresh = requestRefresh,
                    onRetry = { refresh++ },
                    onBack = {
                        onUsageOpenChange(selectedToken.id, false)
                        selectedId = null
                    },
                    onAuthorizationError = onAuthorizationError,
                    onChanged = {
                        onUsageOpenChange(selectedToken.id, false)
                        acknowledgedRevokes = acknowledgedRevokes + selectedToken.id
                        status = "“${selectedToken.name}” has been revoked. Its access has ended."
                        selectedId = null
                        refresh++
                    },
                )
            }
        }
    }
    when {
        twoPane -> ListDetailLayout(list = list, detail = detail)
        current != null -> detail()
        else -> list()
    }
    if (createAllowed && createWrites.isOpen) {
        CreateApiKeyDialog(repo, familyId, createWrites, onAuthorizationError, me = me)
    }
}

@Composable
private fun ApiKeyDetail(
    repo: DossierMDRepository,
    token: ApiTokenOut,
    embedded: Boolean,
    retainedAt: Long?,
    refreshVersion: Int,
    onUsageOpenChange: (String, Boolean) -> Unit,
    onReadingChange: (Boolean) -> Unit,
    onRefresh: () -> Unit,
    acknowledgedRevoked: Boolean,
    onRetry: () -> Unit,
    onBack: () -> Unit,
    onAuthorizationError: (Throwable) -> Boolean,
    onChanged: () -> Unit,
) {
    if (!embedded) BackHandler(onBack = onBack)
    ScreenColumn(
        token.name,
        eyebrow = "More · System · API keys",
        onBack = if (embedded) null else onBack,
    ) {
        if (!embedded && retainedAt != null) {
            ApiKeysRetainedBanner(retainedAt, onRetry)
        }
        if (!embedded) TextButton(onClick = onRefresh) { Text("Refresh usage") }
        SectionCard("Key details") {
            ApiKeyRow(
                repo,
                token,
                refreshVersion = refreshVersion,
                onUsageOpenChange = onUsageOpenChange,
                onReadingChange = onReadingChange,
                onRefresh = onRefresh,
                acknowledgedRevoked = acknowledgedRevoked,
                onAuthorizationError = onAuthorizationError,
                onChanged = onChanged,
            )
        }
    }
}

@Composable
private fun ApiKeysRetainedBanner(succeededAt: Long, onRetry: () -> Unit) {
    RetainedDataBanner(
        titlePrefix = "API keys last updated",
        description = "The latest key status could not be loaded. Showing your last successful list.",
        succeededAt = succeededAt,
        onRetry = onRetry,
    )
}

@Composable
private fun ApiKeysAbout() {
    RecordListBody(listOf(RecordSection("About keys", listOf(
        RecordRow("Create and configure keys", "Re-check your password before creating a key"),
        RecordRow("Review or revoke access", "Open a key above to see its usage"),
    ))))
}

/** Step-up copy twins: web DeveloperPage.tsx ↔ iOS ApiKeysScreen.swift. */
private fun apiKeyCreateFailureMessage(error: Throwable, detail: String?): String {
    authRetryMessage(error)?.let { return it }
    if (passwordWriteOutcomeUnknown(error)) return UNCONFIRMED_WRITE_MESSAGE
    val http = error as? retrofit2.HttpException
    if (http != null && !OfflinePolicy.isApiRejection(http, setOf(http.code()))) return "Could not create the API key."
    if (OfflinePolicy.isApiRejection(http, setOf(422))) {
        return "Check the name and options, then try again."
    }
    if (http?.code() == 400) {
        when (detail?.lowercase()) {
            "current password is incorrect", "current password incorrect" -> return "That password didn't match."
            "two-factor code is required", "two-factor code required" -> return "Enter the 6-digit code from your app or a recovery code."
            "invalid two-factor code" -> return "Invalid code. Try again."
        }
    }
    if (http != null) return detail ?: "Could not create the API key."
    return friendlyWriteError(error, "Could not create the API key.")
}

/** Password/code belong to the current composition only; never saved or vaulted. */
internal class ApiKeyCreateCredentials {
    var password by mutableStateOf("")
    var code by mutableStateOf("")
    fun clear() { password = ""; code = "" }
}

/** Shown-once key and bounded write survive navigation/recreation in MainViewModel memory.
 *  TWIN: iOS ApiKeysScreen.swift ApiKeyCreateState; dialog proof must not own completion. */
class ApiKeyCreateWrites internal constructor(
    private val scope: CoroutineScope,
    internal val retryClock: () -> Double = { System.currentTimeMillis() / 1_000.0 },
) {
    val retries = AuthRetryState(retryClock)
    internal var form by mutableStateOf(FormWriteState(scope))
        private set
    var isOpen by mutableStateOf(false)
        private set
    var token by mutableStateOf<String?>(null)
        private set
    var refresh by mutableStateOf(0)
        private set
    var factorRequired by mutableStateOf(false)
        private set
    var statusRefresh by mutableStateOf(0)
        private set
    private var epoch = 0
    private var retired = false
    val dismissBlocked get() = form.busy || token != null

    fun open() {
        if (retired || dismissBlocked) return
        form = FormWriteState(scope)
        factorRequired = false
        isOpen = true
    }
    fun dismiss() { if (!dismissBlocked) { retries.clear(); isOpen = false } }
    fun done() { if (!form.busy) { retries.clear(); token = null; isOpen = false } }
    fun retryStatus() { statusRefresh++ }
    fun clear() {
        retries.clear()
        retired = true
        epoch++
        token = null
        isOpen = false
        factorRequired = false
        form = FormWriteState(scope)
    }
    internal fun create(repo: DossierMDRepository, request: ApiTokenCreate, credentials: ApiKeyCreateCredentials,
        owner: SigninCodeState? = null, reauth: ReauthPasskeyState? = null, onAuthorizationError: (Throwable) -> Boolean) {
        if (retired) { credentials.clear(); return }
        if (form.busy || owner?.busy == true || (owner?.ready != true && !retries.canRetry("create"))) return
        val generation = epoch
        val sessionGeneration = repo.tokens.sessionOwnerGeneration()
        fun current() = !retired && generation == epoch && sessionGeneration == repo.tokens.sessionOwnerGeneration()
        // Snapshot one-use authority before launching. Composition teardown may clear its
        // entry state, but this ViewModel-owned write still owes the user its result.
        val proof = owner?.takeProof()
        val body = if (owner == null) request else request.copy(preauth_nonce = proof?.nonce, attempt_grant = proof?.grant)
        form.run("Could not create the API key.", {
            var retainCredentials = false
            if (!current()) { credentials.clear(); return@run }
            try {
                // A passkey-only account sends its passkey with the password.
                val result = apiKeysOwnedRequest(onAuthorizationError) {
                    if (reauth == null) repo.api.createApiToken(body)
                    else reauth.send(body.family_id) { passkey ->
                        repo.api.createApiToken(body.copy(passkey_handle = passkey?.handle, passkey_assertion = passkey?.assertion))
                    }
                }
                if (!current()) throw CancellationException("API key create retired")
                val minted = result.token?.takeIf { it.isNotBlank() }
                    ?: throw IllegalStateException("The server did not return the new API key.")
                owner?.clear()
                credentials.clear()
                retries.clear("create")
                token = minted
            } catch (failure: Exception) {
                if (!current()) throw CancellationException("API key create retired")
                if (failure is kotlinx.coroutines.TimeoutCancellationException) {
                    if (generation == epoch) refresh++
                    throw failure
                }
                if (failure is CancellationException) throw failure
                // Nothing was sent, or the server asked for the passkey: keep what was typed.
                val passkeyCopy = if (failure is ReauthPasskeyRefusal) failure.message
                    else (failure as? retrofit2.HttpException)?.takeIf { errorDetailCode(it) in setOf("passkey_required", "reauth_failed") }?.let(::reauthFactorMessage)
                if (passkeyCopy != null) {
                    retainCredentials = !retired && generation == epoch
                    throw IllegalStateException(passkeyCopy, failure)
                }
                if (generation == epoch) retries.record("create", failure)
                val admission = authRetryMessage(failure)
                if (admission != null) {
                    retainCredentials = !retired && generation == epoch
                    throw IllegalStateException(admission, failure)
                }
                val http = failure as? retrofit2.HttpException
                // ResponseBody is one-shot: parse it once for both the field gate and copy.
                val detail = http?.response()?.errorBody()?.string()?.let(::serverDetail)
                if (generation == epoch) {
                    if (OfflinePolicy.isApiRejection(http, setOf(400)) && detail?.lowercase() in setOf("two-factor code is required", "two-factor code required", "invalid two-factor code")) {
                        factorRequired = true
                        statusRefresh++
                    }
                    if (passwordWriteOutcomeUnknown(failure)) refresh++
                }
                throw IllegalStateException(apiKeyCreateFailureMessage(failure, detail), failure)
            } finally { if (!retainCredentials) credentials.clear() }
        }, { if (current()) refresh++ }, reauth?.writeDeadlineMs)
    }
}

@Composable
internal fun CreateApiKeyDialog(
    repo: DossierMDRepository,
    familyId: String?,
    writes: ApiKeyCreateWrites,
    onAuthorizationError: (Throwable) -> Boolean,
    credentials: ApiKeyCreateCredentials = remember(LocalAppLocked.current) { ApiKeyCreateCredentials() },
    me: com.dossiermd.data.Me? = null,
) {
    val owner = rememberSigninCodeState(repo, familyId)
    val retryNow = authRetryNow(writes.retryClock)
    val context = LocalContext.current
    val write = writes.form
    var name by remember { mutableStateOf("") }
    var access by remember { mutableStateOf("read") }
    var customScopes by remember { mutableStateOf(emptySet<String>()) }
    var expiresIn by remember { mutableStateOf("90d") }
    var copied by remember(writes.token) { mutableStateOf(false) }
    var scopesRefresh by remember { mutableStateOf(0) }
    val minted = writes.token
    val status by load(listOf(repo, writes.statusRefresh)) { apiKeysOwnedRequest(onAuthorizationError) { repo.api.twofaStatus() } }
    val reauth = rememberReauthPasskey(repo.api, me = me, twoFactorEnabled = status?.getOrNull()?.enabled)
    val scopes by load(listOf(repo, scopesRefresh)) { apiKeysOwnedRequest(onAuthorizationError) { repo.api.apiScopes() } }
    val requiresCode = writes.factorRequired || status?.getOrNull()?.enabled == true
    val valid = name.isNotBlank() && credentials.password.isNotEmpty() && status?.isSuccess == true &&
        (!requiresCode || credentials.code.trim().length in 4..64) &&
        (access != "custom" || customScopes.isNotEmpty())

    FormDialog(
        title = { Text(if (minted == null) "Create an API key" else "Your new API key") },
        onDismissRequest = { if (!writes.dismissBlocked) { owner.clear(); writes.dismiss() } },
        properties = DialogProperties(
            dismissOnBackPress = !writes.dismissBlocked,
            dismissOnClickOutside = !writes.dismissBlocked,
            securePolicy = SecureFlagPolicy.SecureOn,
        ),
        confirmButton = {
            if (minted != null) {
                Button(onClick = { owner.clear(); writes.done() }) { Text("Done — I've saved it") }
            } else {
                Button(enabled = valid && !write.busy && !owner.busy && (owner.ready || writes.retries.canRetry("create", retryNow)), onClick = {
                    writes.create(repo, ApiTokenCreate(
                        name = name.trim(),
                        current_password = credentials.password,
                        family_id = familyId,
                        scopes = if (access == "custom") customScopes.toList() else listOf(access),
                        read_only = access == "read",
                        expires_in = expiresIn.takeUnless { it == "never" },
                        totp_code = if (requiresCode) credentials.code.trim() else null,
                    ), credentials, owner = owner, onAuthorizationError = onAuthorizationError, reauth = reauth)
                }) {
                    if (write.busy) CircularProgressIndicator(Modifier.size(16.dp))
                    Text(writes.retries.label("create", "Create key", retryNow))
                }
            }
        },
        dismissButton = {
            if (minted == null) TextButton(enabled = !write.busy, onClick = { owner.clear(); writes.dismiss() }) { Text("Cancel") }
        },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                val token = minted
                if (token != null) {
                    Text("Your new API key. Copy it now — for your security it is never shown again. Treat it like a password.")
                    Text(token, fontFamily = FontFamily.Monospace)
                    TextButton(onClick = { copyShareText(context, "API key", token, sensitive = true); copied = true }) { Text("Copy API key") }
                    if (copied) MutedText("API key copied")
                } else {
                    MutedText("A key lets a script or another app access this family's data. Start read-only unless the tool needs to add data.")
                    DossierTextField(name, "Name", { name = it.take(120) }, enabled = !write.busy)
                    MutedText("What will use this key — e.g. “Weight-tracking script”.")
                    Text("Access")
                    ChipRow(listOf("read" to "Read only", "write" to "Read & write", "custom" to "Custom…"), access, enabled = !write.busy) { access = it }
                    if (access == "read") MutedText("Can look at data, can never change it. Recommended.")
                    if (access == "write") MutedText("Can also log readings, doses and events.")
                    if (access == "custom") {
                        MutedText("Pick exactly which permissions the key gets.")
                        if (customScopes.isEmpty()) MutedText("Pick at least one permission, or choose Read only.")
                        when {
                            scopes == null -> CircularProgressIndicator(Modifier.size(16.dp))
                            scopes?.isFailure == true -> {
                                MutedText("Couldn't load permissions.")
                                TextButton(onClick = { scopesRefresh++ }, enabled = !write.busy) { Text("Retry permissions") }
                            }
                            else -> MultiChipRow(scopes!!.getOrThrow().map { it.key to "${it.key} — ${it.description}" }, customScopes, enabled = !write.busy) { selected ->
                                customScopes = if (selected in customScopes) customScopes - selected else customScopes + selected
                            }
                        }
                    }
                    ExpandSection("Advanced options") {
                        Column(Modifier.selectableGroup().semantics { contentDescription = "Expires" }) {
                            Text("Expires")
                            ChipRow(listOf("30d" to "After 30 days", "90d" to "After 90 days (recommended)", "365d" to "After a year", "never" to "Never"), expiresIn, enabled = !write.busy) { expiresIn = it }
                        }
                        MutedText("Expired keys stop working automatically — a safety net for keys you forget about.")
                    }
                    DossierTextField(credentials.password, "Current password", { credentials.password = it }, enabled = !write.busy,
                        password = true, keyboardType = KeyboardType.Password, contentType = ContentType.Password)
                    if (requiresCode) {
                        DossierTextField(credentials.code, "Authenticator code or two-factor recovery code", { credentials.code = it.take(64) }, enabled = !write.busy,
                            keyboardType = KeyboardType.Password, contentType = ContentType.SmsOtpCode)
                    }
                    if (status?.isFailure == true) {
                        MutedText("Two-factor status couldn't be checked. Connect to the internet and try again.")
                        TextButton(onClick = writes::retryStatus, enabled = !write.busy) { Text("Retry") }
                    }
                    ReauthPasskeyNote(reauth)
                    SigninCodeEntry(repo, owner, enabled = !write.busy, showFactor = false)
                    write.error?.let { Text(writes.retries.errorMessage(it, retryNow, "create"), color = MaterialTheme.colorScheme.error, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite }) }
                }
            }
        },
    )
}

/** "Read only" / "Read & write" / "Custom (n)" — one summary rule for list rows.
 *  Twin: web `pages/DeveloperPage.tsx` `accessSummary` — keep the rule identical. */
private fun accessSummary(t: ApiTokenOut): String {
    val writes = t.scopes.count { it.endsWith(":write") }
    if (t.read_only || writes == 0) return "Read only"
    val reads = t.scopes.count { it.endsWith(":read") }
    return if (reads + writes >= 8) "Read & write" else "Custom (${t.scopes.size} permissions)"
}

/** Connected hostname shared with PlanUsageScreen's "manage your plan" copy. */
internal fun apiHost(): String = Uri.parse(ApiEnvironment.baseUrl).host ?: "the website"

/** Shared by key badges and DevicesScreen's live-key note; twins: web/iOS isApiTokenExpired. */
internal fun isApiTokenExpired(t: ApiTokenOut): Boolean =
    t.expires_at?.let { iso ->
        runCatching { !Instant.parse(iso).isAfter(Instant.now()) }
            .recoverCatching { !java.time.OffsetDateTime.parse(iso).toInstant().isAfter(Instant.now()) }
            .getOrDefault(false)
    } ?: false

/** One key: name + "dmk_…1234 · access · dates" subtitle; tap to load its 30-day usage,
 *  trailing Revoke with a confirm (revoked rows render dimmed with status, but no action). */
@Composable
internal fun ApiKeyRow(
    repo: DossierMDRepository,
    token: ApiTokenOut,
    acknowledgedRevoked: Boolean = false,
    refreshVersion: Int,
    onUsageOpenChange: (String, Boolean) -> Unit,
    onReadingChange: (Boolean) -> Unit,
    onRefresh: () -> Unit,
    onAuthorizationError: (Throwable) -> Boolean,
    onChanged: () -> Unit,
    retryClock: () -> Double = { System.currentTimeMillis() / 1_000.0 },
) {
    val scope = rememberCoroutineScope()
    val retries = remember(repo, token.id) { AuthRetryState(retryClock) }
    val retryNow = authRetryNow(retryClock)
    val revoked = token.revoked_at != null || acknowledgedRevoked
    var confirmRevoke by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var usageOpen by remember { mutableStateOf(false) }
    DisposableEffect(token.id, revoked) {
        onUsageOpenChange(token.id, usageOpen && !revoked)
        onDispose { onUsageOpenChange(token.id, false) }
    }
    var revokeError by remember { mutableStateOf(false) }

    val subtitle = listOfNotNull(
        "dmk_…${token.last_four}",
        accessSummary(token),
        if (!revoked && isApiTokenExpired(token)) "Expired" else null,
        "Created ${fmtDate(token.created_at)}",
        token.last_used_at?.let { "Last used ${fmtDateTime(it)}" } ?: "Never used",
        token.expires_at?.let { "Expires ${fmtDate(it)}" },
    ).joinToString(" · ")

    // Dim a revoked key the way the web row does (opacity, no actions).
    Column(if (revoked) Modifier.alpha(0.6f) else Modifier) {
        RowItem(
            title = token.name,
            subtitle = subtitle,
            onClick = if (revoked) null else ({
                usageOpen = !usageOpen
                onUsageOpenChange(token.id, usageOpen)
            }),
            trailing = if (revoked) {
                { Text("Revoked") }
            } else {
                {
                    TextButton(enabled = !busy, onClick = { confirmRevoke = true }) {
                        Text("Revoke", color = MaterialTheme.colorScheme.error)
                    }
                }
            },
        )
        if (usageOpen && !revoked) {
            val usage = scopedRead(
                identity = listOf(repo, token.id),
                refresh = refreshVersion,
                retainOnRefreshFailure = true,
            ) {
                onReadingChange(true)
                try { apiKeysOwnedRequest(onAuthorizationError) { repo.api.apiTokenUsage(token.id) } }
                finally { onReadingChange(false) }
            }
            if (usage.data == null && usage.loading) CircularProgressIndicator(Modifier.padding(vertical = 4.dp).size(16.dp))
            usage.error?.let {
                MutedText(if (usage.data == null) "Couldn't load usage." else "Couldn't refresh usage. Showing the last successful usage.")
                TextButton(onClick = onRefresh) { Text("Retry usage") }
            }
            usage.data?.let { u ->
                MutedText(apiUsageSummary(u.points.sumOf { it.requests }, u.points.sumOf { it.errors }))
            }
            MutedText(API_USAGE_NOTE)
        }
    }
    if (confirmRevoke) {
        ConfirmDialog(
            title = "Revoke “${token.name}”?",
            body = "Anything using this key stops working immediately. This can't be " +
                "undone — create a new key if you need access again.",
            confirmLabel = retries.label("revoke", "Revoke key", retryNow),
            confirmEnabled = retries.canRetry("revoke", retryNow),
            destructive = true,
            busy = busy,
            extraContent = {
                if (revokeError) AuthRetryNotice(retries, "revoke", "Could not revoke the key. Try again.", retryNow)
            },
            onDismiss = { if (!busy) { confirmRevoke = false } },
            onConfirm = {
                if (!busy && retries.canRetry("revoke")) {
                    busy = true
                    scope.launch {
                        revokeError = false
                        val r = runCatching {
                            apiKeysOwnedRequest(onAuthorizationError) {
                                repo.api.revokeApiToken(token.id)
                            }
                        }
                        busy = false
                        val error = r.exceptionOrNull()
                        error?.let { if (it is CancellationException) throw it }
                        if (r.isSuccess) {
                            retries.clear("revoke")
                            confirmRevoke = false
                            onChanged()
                        } else if (!OfflinePolicy.isSessionRejected(error)) {
                            error?.let { retries.record("revoke", it) }
                            revokeError = true
                        }
                    }
                }
            },
        )
    }
}
