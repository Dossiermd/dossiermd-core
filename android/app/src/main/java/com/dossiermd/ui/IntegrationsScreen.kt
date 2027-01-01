package com.dossiermd.ui

import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.ProcessLifecycleOwner
import com.dossiermd.health.ScreenTimeManager
import com.dossiermd.data.IntegrationOut
import com.dossiermd.data.OAuthComplete
import com.dossiermd.data.MemberDto
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.RetainedDataBanner
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.CardShape
import com.dossiermd.ui.theme.PillShape
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.theme.Tone
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch

/**
 * Integrations — the ONGOING/automated connections: server-pulled data sources (e.g. Withings,
 * where the backend pulls your own data IN once you approve it) plus the on-device Health
 * Connect and LibreView syncs. File-based, one-off imports (CSV,
 * Apple Health, …) live on the separate Import data screen — the file-vs-connection cadence
 * split. Mirrors the web Integrations page.
 */
data class IntegrationsUiOwner(
    val repository: DossierMDRepository,
    val accountId: String,
    val familyId: String,
    val activeMemberId: String?,
    val selfMemberId: String?,
    val manageable: Boolean,
    val editable: Boolean,
)

private fun integrationsUiOwner(vm: MainViewModel, session: Session) = IntegrationsUiOwner(
    repository = vm.repo,
    accountId = session.me.id,
    familyId = session.activeFamilyId,
    activeMemberId = ActivePerson.memberId ?: session.selfMemberId,
    selfMemberId = session.selfMemberId,
    manageable = canManage(session),
    editable = canEdit(session),
)

@Composable
fun IntegrationsScreen(
    vm: MainViewModel,
    session: Session,
    onOpenImport: (() -> Unit)? = null,
    onBack: (() -> Unit)? = null,
) {
    val owner = integrationsUiOwner(vm, session)
    // Dispose reads, outgoing animation layers, setup drafts and action scopes together.
    key(owner) {
        IntegrationsAccessOwner(vm, session, owner, onOpenImport, onBack)
    }
}

@Composable
private fun IntegrationsAccessOwner(
    vm: MainViewModel,
    session: Session,
    owner: IntegrationsUiOwner,
    onOpenImport: (() -> Unit)?,
    onBack: (() -> Unit)?,
) {
    SideEffect {
        vm.reconcileIntegrationsOwner(owner)
        if (PendingOAuth.owner != null && PendingOAuth.owner != owner) PendingOAuth.clear()
    }
    var authorizationFailure by remember { mutableStateOf<Pair<Throwable, Long>?>(null) }
    var authorizationGeneration by remember { mutableStateOf(0) }
    val requestGeneration = authorizationGeneration
    val rejectIfUnauthorized: (Throwable) -> Unit = { error ->
        if (OfflinePolicy.isSessionRejected(error) && requestGeneration == authorizationGeneration) {
            authorizationFailure = error to System.currentTimeMillis()
            authorizationGeneration++
        }
    }
    val rejection = authorizationFailure
    if (rejection != null) {
        ScreenColumn("Where readings come from", eyebrow = "More · Data", onBack = onBack) {
            ListReadError(
                title = "Integration access was rejected",
                description = "Retry before showing protected source and connection details again.",
                error = rejection.first,
                attemptedAt = rejection.second,
                onRetry = { authorizationFailure = null },
            )
        }
    } else {
        key(authorizationGeneration) {
            IntegrationsContent(vm, session, owner, onOpenImport, onBack, rejectIfUnauthorized)
        }
    }
}

internal suspend fun <T> integrationsOwnedRequest(
    onAuthorizationError: (Throwable) -> Unit,
    request: suspend () -> T,
): T = try {
    request().also { currentCoroutineContext().ensureActive() }
} catch (cancelled: CancellationException) {
    throw cancelled
} catch (error: Exception) {
    // Even a non-cancellable transport completion must not publish into an obsolete owner.
    currentCoroutineContext().ensureActive()
    onAuthorizationError(error)
    throw error
}

@Composable
private fun IntegrationsContent(
    vm: MainViewModel,
    session: Session,
    owner: IntegrationsUiOwner,
    onOpenImport: (() -> Unit)?,
    onBack: (() -> Unit)?,
    onAuthorizationError: (Throwable) -> Unit,
) {
    val repo = vm.repo
    val fid = session.activeFamilyId
    // Connecting/removing/syncing a provider is family management (admin/owner — the
    // server gates sync as admin); the CSV import writes readings, so it needs edit rights.
    val manageable = canManage(session)
    val editable = canEdit(session)
    // Operator can disable/target an integration for a user cohort (admin → Integrations); off ⇒
    // hide its card. Keyed `integration_<key>` (twin: web lib/integrations.ts, backend registry).
    val libreEnabled = session.flag("integration_libreview")
    val hcEnabled = session.flag("integration_health_connect")
    val samsungEnabled = session.flag("integration_samsung_health")
    val enabledWearables = listOf(
        "withings" to "Withings",
        "oura" to "Oura",
        "fitbit" to "Fitbit",
        "dexcom" to "Dexcom",
        "strava" to "Strava",
        "polar" to "Polar",
    ).filter { session.flag("integration_${it.first}") }
    val scope = rememberCoroutineScope()
    // Integrations belong to a specific person — scope every retained slice to the repository,
    // signed-in account, family and active person so an identity change drops old PHI immediately.
    val activeMember = ActivePerson.memberId ?: session.selfMemberId
    var connectionRefresh by remember(repo, session.me.id, fid, activeMember) { mutableStateOf(0) }
    var sourceRefresh by remember(repo, session.me.id, fid, activeMember) { mutableStateOf(0) }
    var syncMessage by remember { mutableStateOf<String?>(null) }

    val connectionIdentity = listOf(repo, session.me.id, fid, activeMember, "connections")
    val sourceIdentity = listOf(repo, session.me.id, fid, activeMember, "registered-sources")
    val connectionState = scopedRead(
        identity = connectionIdentity,
        refresh = connectionRefresh,
        retainOnRefreshFailure = true,
    ) { integrationsOwnedRequest(onAuthorizationError) { repo.api.integrations(fid) } }
    val sourceState = scopedRead(
        identity = sourceIdentity,
        refresh = sourceRefresh to vm.syncMessage,
        retainOnRefreshFailure = true,
    ) {
        integrationsOwnedRequest(onAuthorizationError) {
            if (activeMember == null) emptyList() else repo.api.healthSources(fid, activeMember)
        }
    }
    val integrations = connectionState.data?.let { Result.success(it) }
        ?: connectionState.error?.let { Result.failure(it) }
    val sources = sourceState.data?.let { Result.success(it) }
        ?: sourceState.error?.let { Result.failure(it) }
    val members by load(listOf(repo, session.me.id, fid)) {
        integrationsOwnedRequest(onAuthorizationError) { repo.api.members(fid) }
    }
    // From the last SETTLED read, so the banner stays up while the next poll is in flight.
    val connectionFailure = lastSettledError(connectionState, connectionIdentity)
    val sourceFailure = lastSettledError(sourceState, sourceIdentity)
    val staleConnections = connectionState.data != null && connectionFailure != null
    val staleSources = sourceState.data != null && sourceFailure != null
    val staleAt = listOfNotNull(
        connectionState.succeededAt.takeIf { staleConnections },
        sourceState.succeededAt.takeIf { staleSources },
    ).minOrNull()
    val refreshing =
        (connectionState.data != null && connectionState.loading) ||
            (sourceState.data != null && sourceState.loading)
    var setupOpen by remember(fid, activeMember) { mutableStateOf(false) }
    var busyIntegration by remember(fid) { mutableStateOf<String?>(null) }
    val context = androidx.compose.ui.platform.LocalContext.current
    // Finish an OAuth connect once the provider redirected back to dossiermd://oauth-callback
    // (delivered into PendingOAuth by MainActivity). Exchanges the code for tokens server-side.
    LaunchedEffect(PendingOAuth.code, PendingOAuth.state, owner) {
        // The code works once, so it is sent after the unlock, and a lock never restarts a send.
        HiddenShell.awaitShown()
        val code = PendingOAuth.code
        val state = PendingOAuth.state
        val provider = PendingOAuth.provider
        val memberId = PendingOAuth.memberId
        val completeHere =
            code != null && state != null && provider != null && memberId != null &&
                PendingOAuth.owner == owner && manageable &&
                PendingOAuth.familyId == fid && memberId == activeMember
        if (code != null && state != null && !completeHere) {
            PendingOAuth.clear()
        } else if (completeHere) {
            val res = runCatching {
                integrationsOwnedRequest(onAuthorizationError) {
                    repo.api.completeOauth(
                        fid,
                        requireNotNull(provider),
                        OAuthComplete(requireNotNull(memberId), code, state),
                    )
                }
            }
            currentCoroutineContext().ensureActive()
            syncMessage = res.fold(
                onSuccess = { integrationCallbackMessage(it) },
                onFailure = { "Could not finish connecting ${requireNotNull(provider)}." },
            )
            PendingOAuth.clear()
            connectionRefresh++
            sourceRefresh++
        }
    }

    val hcSources = healthSources(vm)
    ScreenColumn(
        "Where readings come from",
        eyebrow = "More · Data",
        onBack = onBack,
        intro = (if (hcEnabled && hcSources != null) "${hcSources.size} apps at the last phone sync · " else "") +
            (sourceState.data?.let { "${it.size} registered ${if (it.size == 1) "source" else "sources"} for this person" }
                ?: "Checking sources for this person"),
        footer = if (fileImportEnabled(session) && onOpenImport != null) ({ OutlinedButton(onClick = onOpenImport, modifier = Modifier.fillMaxWidth()) { Text("Import a file instead") } }) else null,
        onRefresh = {
            if (!connectionState.loading) connectionRefresh++
            if (!sourceState.loading) sourceRefresh++
        },
        refreshing = refreshing,
        banner = staleAt?.let { succeededAt ->
            {
                RetainedDataBanner(
                    titlePrefix = "Showing integration details from",
                    description = "The refresh failed. Some source or connection details may be out of date; this check did not connect or disconnect anything.",
                    succeededAt = succeededAt,
                    // Every STALE read is already being re-read, so a tap would do nothing.
                    checking = (!staleConnections || connectionState.loading) &&
                        (!staleSources || sourceState.loading),
                    onRetry = {
                        if (staleConnections && !connectionState.loading) connectionRefresh++
                        if (staleSources && !sourceState.loading) sourceRefresh++
                    },
                )
            }
        },
    ) {
        if (hcEnabled) HealthConnectSourcesCard(vm)
        Box(Modifier.fillMaxWidth().testTag("integrations-source-frame")) {
        ListState(
            sources,
            empty = "No registered sources for this person.",
            loadingContent = {
                IntegrationsSliceSkeleton("source", "Loading registered sources", sources == null)
            },
            animateLoadingTransition = true,
            errorContent = { error ->
                ListReadError(
                    "Registered sources could not be loaded",
                    "We could not check this person's registered sources. This check did not remove any readings or sources.",
                    error,
                    sourceState.attemptedAt,
                    onRetry = { sourceRefresh++ },
                )
            },
        ) { list ->
            SectionCard("Registered sources") {
                list.forEachIndexed { index, source ->
                    // The kind chip sits on its own line (not RowItem's leading slot) so it
                    // never competes with the title for width — at 2x+ font scale a leading
                    // chip squeezes a long title onto several more wrapped lines than the
                    // loading skeleton reserves for.
                    Column(Modifier.fillMaxWidth()) {
                        StatusTag(sourceKindLabel(source.kind), Tone.STEEL)
                        Spacer(Modifier.height(4.dp))
                        RowItem(
                            source.label,
                            "${source.reading_count} readings" + (source.last_synced_at?.let { " · synced ${fmtDateTime(it)}" } ?: ""),
                            showDivider = index != list.lastIndex,
                        )
                    }
                }
            }
        }
        }
        MutedText("Source labels stay with filed readings. Manage phone app access in Health Connect; already imported readings remain in your record.")
        syncMessage?.let {
            SectionCard {
                Text(it, color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.bodyMedium)
            }
        }

        Box(Modifier.fillMaxWidth().testTag("integrations-connection-frame")) {
        ListState(
            integrations,
            empty = "No integrations connected yet.",
            loadingContent = {
                IntegrationsSliceSkeleton("connection", "Loading connections", integrations == null, manageable)
            },
            animateLoadingTransition = true,
            errorContent = { error ->
                ListReadError(
                    "Connections could not be loaded",
                    "We could not check connected apps and devices. This check did not connect or disconnect anything.",
                    error,
                    connectionState.attemptedAt,
                    onRetry = { connectionRefresh++ },
                )
            },
        ) { list ->
            val shown = if (activeMember == null) list else list.filter { it.member_id == activeMember }
            SectionCard("Connected") {
                if (shown.isEmpty()) {
                    MutedText("No integrations for this person yet.")
                }
                shown.forEachIndexed { index, it ->
                    if (index > 0) Spacer(Modifier.height(8.dp))
                    IntegrationRow(
                        integration = it,
                        onSync = if (!manageable || busyIntegration != null ||
                            !integrationStatus(it).canSync
                        ) null else {
                            {
                                busyIntegration = it.id
                                syncMessage = "Syncing ${capitalize(it.provider)}…"
                                scope.launch {
                                    val msg = runCatching {
                                        integrationsOwnedRequest(onAuthorizationError) { repo.api.syncIntegration(fid, it.id) }
                                    }.fold(
                                        onSuccess = { r -> integrationSyncMessage(r) },
                                        onFailure = { e -> friendlyWriteError(e, "Sync failed.") },
                                    )
                                    currentCoroutineContext().ensureActive()
                                    syncMessage = msg
                                    busyIntegration = null
                                    connectionRefresh++
                                    sourceRefresh++
                                }
                            }
                        },
                        onRemove = if (!manageable || busyIntegration != null) null else {
                            { onResult ->
                                busyIntegration = it.id
                                scope.launch {
                                    val result = runCatching {
                                        integrationsOwnedRequest(onAuthorizationError) { repo.api.deleteIntegration(fid, it.id) }
                                    }
                                    currentCoroutineContext().ensureActive()
                                    val failure = if (result.isSuccess) null else "Couldn't remove ${capitalize(it.provider)}. Try again."
                                    syncMessage = failure ?: "Removed ${capitalize(it.provider)} connection."
                                    if (result.isSuccess) {
                                        connectionRefresh++
                                        sourceRefresh++
                                    }
                                    busyIntegration = null
                                    onResult(failure)
                                }
                            }
                        },
                    )
                }
            }
        }
        }

        TextButton(onClick = { setupOpen = !setupOpen }) { Text(if (setupOpen) "Hide connection setup" else "Connect apps and devices") }
        if (setupOpen) {
        MutedText(
            "Sync your health data automatically. The LibreView connector runs on this phone, so " +
                "your password never leaves it; wearables connect through the provider's own " +
                "sign-in and then sync through this server.",
        )

        // LibreView: pull on THIS device so your Libre password never reaches our
        // server. Writing readings needs edit rights.
        if (editable && libreEnabled) {
            // Read-safe: people's names and the picker; a failed roster only drops names.
            CgmOnDeviceCard(vm, session, members?.getOrNull().orEmpty(), owner, onAuthorizationError)
        }

        // Pushed glucose from another app on this phone. Deliberately NOT gated on the LibreView
        // flag: this path has nothing to do with LibreView, and the people it exists for
        // (GlucoDataHandler / Juggluco users) never connect one.
        // Read-safe: people's names and the picker; a failed roster only drops names.
        if (editable) CgmBroadcastCard(vm, session, members?.getOrNull().orEmpty(), owner)

        // On-device screen time (Android UsageStats). Android-only — Apple walls Screen Time off.
        if (editable) ScreenTimeCard(vm, session, owner, onAuthorizationError)

        // There is deliberately NO server-side LibreView connector. It would store a
        // reusable medical-account password on the server and pull every user's LibreLinkUp
        // login from one server IP; the on-device card above does the same job without either
        // property.

        // Wearables are gated per-provider by the operator (enabledWearables); the section
        // shows only if at least one is enabled for this user.
        if (manageable && enabledWearables.isNotEmpty()) {
            SectionCard("Wearables & devices") {
                MutedText(
                    "Connect a wearable. You'll approve in your browser and return here " +
                        "automatically. Each is available only if the operator configured it (and " +
                        "registered the dossiermd:// redirect).",
                )
                enabledWearables.forEach { (key, label) ->
                    // enabledWearables holds only the providers the server offers.
                    val retiredNote = retiredConnectNote(key, offered = true)
                    val actionLabel =
                        // Read-safe: wording of a connect offer; the connected list shows the failure.
                        connectActionLabel(integrations?.getOrNull().orEmpty(), key, label, activeMember)
                    if (retiredNote != null) MutedText(retiredNote) else {
                        if (key in BETA_INTEGRATIONS) BetaBadge()
                        OutlinedButton(
                            onClick = {
                                if (activeMember == null) {
                                    // Not "pick a person (top-right)": the header chip appears only
                                    // once a unit holds two people, and this branch is reached when it
                                    // holds none at all, so the old copy named a control that was not
                                    // on screen.
                                    syncMessage = "Add a person to this family before connecting a device."
                                } else {
                                    scope.launch {
                                        val result = runCatching {
                                            integrationsOwnedRequest(onAuthorizationError) {
                                                repo.api.oauthAuthorize(fid, key, activeMember, native = true)
                                            }
                                        }
                                        currentCoroutineContext().ensureActive()
                                        result.onSuccess { out ->
                                            val url = safeAuthorizeUrl(out.authorize_url)
                                            if (url == null) {
                                                syncMessage = AUTHORIZE_URL_REFUSED
                                                return@onSuccess
                                            }
                                            PendingOAuth.begin(owner, fid, key, activeMember)
                                            runCatching {
                                                context.startActivity(
                                                    android.content.Intent(
                                                        android.content.Intent.ACTION_VIEW,
                                                        android.net.Uri.parse(url),
                                                    ),
                                                )
                                            }
                                        }.onFailure {
                                            syncMessage = "$label isn't configured on this server."
                                        }
                                    }
                                }
                            },
                            modifier = Modifier.fillMaxWidth(),
                        ) { Text(actionLabel) }
                        // Read-safe: wording of a connect offer; the connected list shows the failure.
                        if (integrations?.getOrNull().orEmpty().none { it.provider == key && it.member_id == activeMember }) {
                            cloudPrecedenceNote(key)?.let { MutedText(it) }
                        }
                        // Read-safe: wording of a connect offer; the connected list shows the failure.
                        if (key == "polar" && integrations?.getOrNull().orEmpty().none {
                            it.provider == key && it.member_id == activeMember
                        }) {
                            MutedText(POLAR_HISTORY_NOTE)
                        }
                        offerBetaNote(key, label, offered = true)?.let { MutedText(it) }
                    }
                }
            }
        }

        if (libreEnabled) {
            SectionCard("Need your past weeks of data?") {
                // Same predicate as every other file-import surface — a viewer, or an account
                // with file import switched off, isn't sent to a page that will just tell them
                // no on arrival.
                val openImport = onOpenImport
                val canImportFile = fileImportEnabled(session) && openImport != null
                MutedText(
                    "Live sync only captures the most recent readings LibreView shares (about the " +
                        "last few hours), then keeps them flowing going forward. To load the full " +
                        "history you've already worn, download your data from libreview.com → " +
                        "account → \"Download glucose data\"" +
                        if (canImportFile) ", then import that CSV on the Import data page." else ".",
                )
                if (canImportFile && openImport != null) {
                    OutlinedButton(onClick = openImport, modifier = Modifier.fillMaxWidth()) {
                        Text("Open Import data")
                    }
                }
            }
        }
        // Health Connect (on-device) sits right here alongside the server-pulled providers, with
        // its own Sync now + status — no need to hunt for the separate Health tab.
        if (hcEnabled) HealthConnectSyncCard(vm, session, owner, onAuthorizationError)
        // Samsung Health rides the Health Connect bridge (its data is a Health Connect source),
        // surfaced as its own connector with the one-time sharing setup + attribution.
        if (samsungEnabled) SamsungHealthCard(vm, session, owner, onAuthorizationError)
        }

    }
}

/** One remote slice, not a preview of providers or readings we have not received. */
@Composable
private fun IntegrationsSliceSkeleton(
    slice: String,
    loadingDescription: String,
    semanticsCurrent: Boolean,
    showActions: Boolean = false,
) {
    val prefix = "integrations-$slice-loading"
    val fill = MaterialTheme.colorScheme.surfaceVariant
    BoxWithConstraints(
        Modifier
            .fillMaxWidth()
            .testTag("$prefix-body")
            .semantics { if (semanticsCurrent) contentDescription = loadingDescription },
    ) {
        val density = LocalDensity.current
        val textWidth = with(density) {
            (maxWidth - (Space.cardPaddingH * 2)).roundToPx()
        }.coerceAtLeast(0)
        val measurer = rememberTextMeasurer()
        fun measuredHeight(text: String, style: TextStyle, width: Int = textWidth): androidx.compose.ui.unit.Dp =
            with(density) {
                measurer.measure(
                    text = AnnotatedString(text),
                    style = style,
                    constraints = Constraints(maxWidth = width),
                ).size.height.toDp()
            }
        val sourceSlice = slice == "source"
        // The kind chip sits on its own line above the row (never narrowing the title's
        // available width — see the call site), so it adds a fixed, single-line height plus a
        // 4dp gap, independent of the title/subtitle text.
        val chipHeight = if (sourceSlice) {
            val chipStyle = MaterialTheme.typography.bodySmall.copy(
                letterSpacing = MaterialTheme.typography.labelSmall.letterSpacing,
            )
            measuredHeight("GOOGLE HEALTH", chipStyle) + Space.pillPaddingV * 2 + 4.dp
        } else {
            0.dp
        }
        val headerHeight = measuredHeight(
            if (sourceSlice) "REGISTERED SOURCES" else "CONNECTED",
            MaterialTheme.typography.labelSmall,
        )
        val titleHeight = measuredHeight(
            if (sourceSlice) "Registered health data source" else "Wearable · Family member",
            if (sourceSlice) MaterialTheme.typography.bodyLarge else MaterialTheme.typography.titleSmall,
        )
        val subtitleHeight = measuredHeight(
            if (sourceSlice) "42 readings" else "active · 000 readings",
            MaterialTheme.typography.bodyMedium,
        )
        val precedenceHeight = if (sourceSlice) 0.dp else measuredHeight(
            // Reserve the representative active row's paragraph using its actual copy and
            // MutedText style. Measuring it exposes no provider or coverage claim while loading.
            cloudPrecedenceNote("oura", "active").orEmpty(),
            MaterialTheme.typography.bodyMedium,
        )
        val errorHeight = if (sourceSlice) 0.dp else maxOf(18.dp, measuredHeight(
            // Four public, structural words reserve the same wrapping depth as a real
            // provider diagnostic without exposing or inventing any diagnostic copy.
            // [WriteError]'s banner takes 52dp of width for its 18dp icon and 28dp of height for its edges.
            "Provider connection needs your attention",
            MaterialTheme.typography.bodySmall,
            with(density) { (maxWidth - Space.cardPaddingH * 2 - 52.dp).roundToPx() }.coerceAtLeast(0),
        )) + 28.dp
        val metadataHeight = if (sourceSlice) {
            // The skeleton stands in for exactly one row, and a single (= last) row never
            // draws a trailing divider — reserve no space for one. The chip line adds
            // on top of the row's own reserved height, never inside its hitTarget floor.
            chipHeight + maxOf(Space.hitTarget, 20.dp + titleHeight + subtitleHeight)
        } else {
            maxOf(Space.hitTarget, titleHeight + subtitleHeight + precedenceHeight + errorHeight)
        }
        val actionHeight = 48.dp

        Card(
            modifier = Modifier.fillMaxWidth().testTag("$prefix-card"),
            shape = CardShape,
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
            border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
            elevation = CardDefaults.cardElevation(defaultElevation = 0.dp),
        ) {
            Column(
                Modifier.padding(horizontal = Space.cardPaddingH, vertical = Space.cardPaddingV),
                verticalArrangement = Arrangement.spacedBy(Space.rowGap),
            ) {
                Box(Modifier.fillMaxWidth().height(headerHeight)) {
                    Box(
                        Modifier
                            .align(Alignment.CenterStart)
                            .fillMaxWidth(.38f)
                            .height(10.dp)
                            .background(fill, PillShape),
                    )
                }
                Column(Modifier.fillMaxWidth()) {
                    Box(Modifier.fillMaxWidth().height(metadataHeight).testTag("$prefix-row")) {
                        Column(
                            Modifier.align(Alignment.CenterStart).fillMaxWidth(),
                            verticalArrangement = Arrangement.spacedBy(6.dp),
                        ) {
                            Box(Modifier.fillMaxWidth(.72f).height(12.dp).background(fill, PillShape))
                            Box(Modifier.fillMaxWidth(.52f).height(9.dp).background(fill.copy(alpha = .6f), PillShape))
                            if (!sourceSlice) {
                                Box(Modifier.fillMaxWidth(.64f).height(9.dp).background(fill.copy(alpha = .6f), PillShape))
                            }
                        }
                    }
                    if (showActions) {
                        Row(
                            Modifier.fillMaxWidth().height(actionHeight).testTag("$prefix-actions"),
                            horizontalArrangement = Arrangement.spacedBy(Space.rowGap),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Box(Modifier.fillMaxWidth(.24f).height(12.dp).background(fill, PillShape))
                            Box(Modifier.fillMaxWidth(.24f).height(12.dp).background(fill, PillShape))
                        }
                    }
                }
            }
        }
    }
}

/**
 * On-device screen-time sync (Android only). Reads daily device screen time via Android's
 * "Usage access" (UsageStatsManager) on this phone; only the daily minute total is stored, as a
 * `screen_time` measurement that feeds the charts + on-device correlations. Apple walls Screen
 * Time off from third-party apps, so there's no iOS equivalent.
 */
@Composable
private fun ScreenTimeCard(
    vm: MainViewModel,
    session: Session,
    owner: IntegrationsUiOwner,
    onAuthorizationError: (Throwable) -> Unit,
) {
    val repo = vm.repo
    val context = LocalContext.current
    var refresh by remember { mutableStateOf(0) }
    val status by load(session.activeFamilyId to refresh) { repo.screenTimeStatus() }
    val self = session.selfMemberId

    SectionCard("Screen time (this device)") {
        MutedText(
            "Sync your daily device screen time from Android's usage access — a useful signal for " +
                "sleep and mental wellbeing. It's read on this phone; only the daily total (in " +
                "minutes) is stored, and it feeds your charts and the on-device correlations. " +
                "Syncs a few times a day.",
        )
        val on = status?.getOrNull()
        if (on == null) {
            Button(
                onClick = {
                    when {
                        !repo.screenTimeAccessGranted() -> {
                            runCatching { context.startActivity(ScreenTimeManager.usageAccessSettingsIntent()) }
                            vm.screenTimeMessage = "Give DossierMD usage access, then tap Turn on again."
                        }
                        self == null -> vm.screenTimeMessage = "No person selected."
                        else -> vm.enableScreenTime(session, self, owner, onAuthorizationError) {
                            refresh++
                        }
                    }
                },
                enabled = !vm.screenTimeSyncing,
                modifier = Modifier.fillMaxWidth(),
            ) { Text(if (vm.screenTimeSyncing) "Turning on…" else "Turn on") }
        } else {
            Text("On", style = MaterialTheme.typography.titleSmall)
            MutedText(buildString { on.lastSync?.let { append("Synced ${fmtDate(it)}") } })
            on.lastError?.let {
                WriteError(it)
            }
            var confirmTurnOff by remember { mutableStateOf(false) }
            var turningOff by remember { mutableStateOf(false) }
            var turnOffError by remember { mutableStateOf<String?>(null) }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(onClick = {
                    vm.syncScreenTime(session, owner, onAuthorizationError) { refresh++ }
                }, enabled = !vm.screenTimeSyncing) {
                    Text(if (vm.screenTimeSyncing) "Syncing…" else "Sync now")
                }
                OutlinedButton(onClick = { turnOffError = null; confirmTurnOff = true }) {
                    Text("Turn off", color = MaterialTheme.colorScheme.error)
                }
            }
            if (confirmTurnOff) {
                ConfirmDialog(
                    title = "Turn off screen time sync?",
                    body = "DossierMD stops reading your daily device screen time. Readings already saved stay in your record.",
                    confirmLabel = "Turn off sync",
                    destructive = true,
                    busy = turningOff,
                    error = turnOffError,
                    onConfirm = {
                        turningOff = true
                        turnOffError = null
                        vm.disableScreenTime(owner) { error ->
                            turningOff = false
                            if (error == null) {
                                confirmTurnOff = false
                                refresh++
                            } else {
                                turnOffError = error
                            }
                        }
                    },
                    onDismiss = { if (!turningOff) confirmTurnOff = false },
                )
            }
        }
        vm.screenTimeMessage?.let {
            Text(it, color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.bodyMedium)
        }
    }
}

/**
 * Opt-in to glucose PUSHED by another app on this phone (`glucodata.Minute`) — the ~1-minute CGM
 * path that beats WorkManager's 15-minute floor without any polling of our own.
 *
 * The copy is deliberately blunt about what enabling this permits: an exported receiver is an
 * unauthenticated inbound write into the user's own medical record, and they should be told that
 * in plain words rather than discovering it.
 */
@Composable
private fun CgmBroadcastCard(
    vm: MainViewModel,
    session: Session,
    members: List<MemberDto>,
    owner: IntegrationsUiOwner,
) {
    val repo = vm.repo
    val context = LocalContext.current
    var refresh by remember { mutableStateOf(0) }
    val enabled by load(refresh) { repo.tokens.cgmBroadcastEnabled() }
    val target by load(refresh) { repo.tokens.cgmBroadcastTarget() }
    val lastReading by load(refresh) { repo.tokens.cgmGlanceAt() }
    val dropped by load(refresh) { repo.tokens.cgmBroadcastDropped() }
    val on = enabled?.getOrNull() ?: false
    val storedMember = target?.getOrNull()?.second

    // The person is chosen EXPLICITLY here rather than inherited from the header switcher: this
    // choice is written once and then used headlessly for months, so silently binding it to
    // whoever happened to be selected is the misattribution risk the whole feature guards against.
    var chosen by remember(storedMember) { mutableStateOf(storedMember) }
    val picked = chosen ?: session.selfMemberId ?: members.firstOrNull()?.id.takeUnless { session.selfUnknown }
    val senders = remember { installedGlucoseSenders(context) }

    SectionCard("Fast glucose from another app") {
        MutedText(
            "If you run GlucoDataHandler or Juggluco on this phone, they can push each new " +
                "glucose reading to DossierMD the moment it arrives — about once a minute, " +
                "instead of the usual 15-minute sync.",
        )
        MutedText(
            "Turning this on lets another app on this phone write glucose readings into the " +
                "chosen person's chart. Only readings that look real (and aren't hours old) are " +
                "accepted, and you can turn it off here at any time.",
        )
        // Without this step nothing arrives at all: since Android 8 a declared receiver gets no
        // implicit broadcasts, so the sender must address us by package.
        MutedText(
            "One more step in the other app: add \"com.dossiermd\" to its list of apps to send " +
                "readings to (in GlucoDataHandler: Settings → Send to other apps). Until you do, " +
                "no readings will reach DossierMD.",
        )
        MutedText(
            if (senders.isEmpty()) {
                "Neither app is installed on this phone yet."
            } else {
                "Found on this phone: ${senders.joinToString(", ")}."
            },
        )
        if (!on && (members.size > 1 || picked == null && members.isNotEmpty())) {
            Text("Whose readings?", style = MaterialTheme.typography.bodyMedium)
            Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                members.forEach { m ->
                    FilterChip(
                        selected = picked == m.id,
                        onClick = { chosen = m.id },
                        label = { Text(m.display_name) },
                    )
                }
            }
        }
        ToggleRow("Accept pushed readings", on, enabled = picked != null) { want ->
            vm.setCgmBroadcast(session, picked, want, owner) { refresh++ }
        }
        if (picked == null) {
            MutedText(if (members.isEmpty()) "Add a person first — readings have to be filed to someone." else "Choose whose readings these are first.")
        } else if (on) {
            val name = members.firstOrNull { it.id == (storedMember ?: picked) }?.display_name
            MutedText("Readings are filed to ${name ?: "the selected person"}.")
            lastReading?.getOrNull()?.let { MutedText("Last reading received ${fmtDateTime(java.time.Instant.ofEpochMilli(it).toString())}.") }
        }
        dropped?.getOrNull()?.let {
            val at = fmtDateTime(java.time.Instant.ofEpochMilli(it.latestAtMillis).toString())
            Text(
                if (it.count == 1) "1 reading could not be saved and was dropped on $at."
                else "${it.count} readings could not be saved and were dropped, the latest on $at.",
                color = MaterialTheme.colorScheme.error,
                style = MaterialTheme.typography.bodySmall,
            )
        }
    }
}

/**
 * Which of the two broadcasting apps are actually installed, for the card's status line.
 *
 * This is what the `<queries>` entries in the manifest are for — under Android 11+ package
 * visibility a `getPackageInfo` on an unlisted package throws NameNotFoundException regardless of
 * whether it is installed.
 */
private fun installedGlucoseSenders(context: android.content.Context): List<String> =
    listOf("de.michelinside.glucodatahandler" to "GlucoDataHandler", "tk.glucodata" to "Juggluco")
        .filter { (pkg, _) ->
            runCatching { context.packageManager.getPackageInfo(pkg, 0) }.isSuccess
        }
        .map { it.second }

/**
 * On-device LibreView (CGM) connector. The pull runs on this phone
 * (its own IP); the LibreView password is sealed in the device keystore and never sent to our
 * server. Only the pulled glucose readings are POSTed (via /measurements/batch).
 */
@Composable
private fun CgmOnDeviceCard(
    vm: MainViewModel,
    session: Session,
    members: List<MemberDto>,
    owner: IntegrationsUiOwner,
    onAuthorizationError: (Throwable) -> Unit,
) {
    val repo = vm.repo
    val fid = session.activeFamilyId
    var refresh by remember { mutableStateOf(0) }
    var showConnect by remember { mutableStateOf(false) }
    val status by load(fid to refresh) { repo.cgmStatus() }

    SectionCard("LibreView on this device") {
        MutedText(
            "Pull your FreeStyle Libre glucose on this phone. Your LibreView password is sealed in " +
                "this device's secure keystore and never sent to this server — only the readings are. " +
                "Syncs about every 15 minutes while you're signed in.",
        )
        val connected = status?.getOrNull()
        if (connected == null) {
            Button(onClick = { showConnect = true }, modifier = Modifier.fillMaxWidth()) {
                Text("Connect on this device")
            }
        } else {
            val name = members.firstOrNull { it.id == connected.memberId }?.display_name
            Text(
                "Connected" + (name?.let { " · $it" } ?: ""),
                style = MaterialTheme.typography.titleSmall,
            )
            MutedText(
                buildString {
                    append("${connected.readingCount} readings")
                    connected.lastSync?.let { append(" · synced ${fmtDate(it)}") }
                },
            )
            connected.lastError?.let {
                WriteError(it)
            }
            var confirmDisconnect by remember { mutableStateOf(false) }
            var disconnecting by remember { mutableStateOf(false) }
            var disconnectError by remember { mutableStateOf<String?>(null) }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(onClick = {
                    vm.syncCgm(session, owner, onAuthorizationError) { refresh++ }
                }, enabled = !vm.cgmSyncing) {
                    Text(if (vm.cgmSyncing) "Syncing…" else "Sync now")
                }
                OutlinedButton(onClick = { disconnectError = null; confirmDisconnect = true }) {
                    Text("Disconnect", color = MaterialTheme.colorScheme.error)
                }
            }
            if (confirmDisconnect) {
                ConfirmDialog(
                    title = "Disconnect LibreView?",
                    body = "This device stops pulling your FreeStyle Libre glucose. Readings already saved stay in your record.",
                    confirmLabel = "Disconnect LibreView",
                    destructive = true,
                    busy = disconnecting,
                    error = disconnectError,
                    onConfirm = {
                        disconnecting = true
                        disconnectError = null
                        vm.disconnectCgm(owner) { error ->
                            disconnecting = false
                            if (error == null) {
                                confirmDisconnect = false
                                refresh++
                            } else {
                                disconnectError = error
                            }
                        }
                    },
                    onDismiss = { if (!disconnecting) confirmDisconnect = false },
                )
            }
            CgmLiveControls(vm, refresh, owner) { refresh++ }
        }
        vm.cgmMessage?.let {
            Text(it, color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.bodyMedium)
        }
    }

    if (showConnect) {
        ConnectLibreViewDialog(
            title = "Connect LibreView on this device",
            subtitle = "Your LibreView email and password are sealed in this phone's secure keystore " +
                "and used only here — they're never sent to this server. Only the glucose readings are.",
            members = members,
            session = session,
            onDismiss = { showConnect = false },
            onConnect = { memberId, email, password, region, onError ->
                vm.connectCgm(
                    session, memberId, email, password, region, owner, onAuthorizationError,
                ) { err ->
                    if (err == null) {
                        showConnect = false
                        refresh++
                    } else {
                        onError(err)
                    }
                }
            },
        )
    }
}

/**
 * The live-pull controls, shown only once LibreView is connected on this device.
 *
 * This is the fallback for someone with no app broadcasting to us: it beats the 15-minute floor by
 * holding a foreground service open, which costs a permanent notification and battery — so it is
 * off by default and the copy says so plainly rather than burying it.
 */
@Composable
private fun CgmLiveControls(
    vm: MainViewModel,
    refreshKey: Int,
    owner: IntegrationsUiOwner,
    onChanged: () -> Unit,
) {
    val repo = vm.repo
    val context = LocalContext.current
    val live by load(refreshKey) { repo.tokens.cgmLiveEnabled() }
    val interval by load(refreshKey) { repo.tokens.cgmLiveIntervalMin() }
    val on = live?.getOrNull() ?: false
    val minutes = interval?.getOrNull() ?: 5

    MutedText(
        "Or keep syncing continuously: DossierMD pulls on your chosen interval and shows an " +
            "ongoing notification while it does. With the screen off, a check can come later than " +
            "the interval you chose. This uses noticeably more battery, and it stops " +
            "when the phone restarts — turn it back on here after a reboot.",
    )
    ToggleRow("Keep syncing live", on) { want ->
        vm.setCgmLive(want, minutes, owner) { onChanged() }
    }
    if (on) {
        Row(
            Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            listOf(1, 5, 15).forEach { m ->
                FilterChip(
                    selected = minutes == m,
                    onClick = { vm.setCgmLive(true, m, owner) { onChanged() } },
                    label = { Text("$m min") },
                )
            }
        }
        // Android's battery optimiser will happily doze our loop; this is the only way to ask.
        TextButton(
            onClick = {
                runCatching {
                    context.startActivity(
                        android.content.Intent(
                            android.provider.Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS,
                        ),
                    )
                }
            },
        ) { Text("Battery settings") }
    }
}

@Composable
private fun IntegrationRow(
    integration: IntegrationOut,
    onSync: (() -> Unit)?,
    // Reports back via [onResult]: null on success, a user-facing error to show inline on
    // failure — lets the confirm dialog stay open, busy-disabled, until the write settles.
    onRemove: ((onResult: (String?) -> Unit) -> Unit)?,
) {
    val presentation = integrationStatus(integration)
    Column(Modifier.fillMaxWidth()) {
        Text(
            capitalize(integration.provider) +
                (integration.member_name?.let { " · $it" } ?: ""),
            style = MaterialTheme.typography.titleSmall,
        )
        if (integration.beta) BetaBadge()
        MutedText(
            buildString {
                append(presentation.label)
                append(" · ${integration.reading_count} readings")
                integration.last_synced_at?.let {
                    append(" · synced ${fmtDate(it)}")
                }
            },
        )
        cloudPrecedenceNote(integration.provider, integration.status)?.let { MutedText(it) }
        cloudPrecedenceErrorNote(integration.provider, integration.status)?.let {
            WriteError(it)
        }
        if (integration.provider == "polar") MutedText(POLAR_HISTORY_NOTE)
        integration.last_error?.let {
            if (policyDeniedMessage(it) != null) MutedText(POLICY_DENIED_MESSAGE)
            else if (integration.status == DISCONTINUED_STATUS) MutedText(it)
            else WriteError(it)
        }
        var confirmRemove by remember(integration.id) { mutableStateOf(false) }
        var removing by remember(integration.id) { mutableStateOf(false) }
        var removeError by remember(integration.id) { mutableStateOf<String?>(null) }
        Row(
            Modifier.fillMaxWidth().testTag("integrations-connection-actions"),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            if (onSync != null) {
                OutlinedButton(onClick = onSync) {
                    Text("Sync now")
                }
            }
            if (onRemove != null) {
                OutlinedButton(onClick = { removeError = null; confirmRemove = true }) {
                    Text("Remove", color = MaterialTheme.colorScheme.error)
                }
            }
        }
        // Gated on `confirmRemove` alone, never `onRemove != null`: the moment the write starts,
        // the call site flips its shared `busyIntegration` and `onRemove` becomes null on the next
        // recomposition (disabling every OTHER row's actions) — that must not also yank this row's
        // own open, busy-disabled dialog out from under an in-flight write.
        if (confirmRemove) {
            ConfirmDialog(
                title = "Remove ${capitalize(integration.provider)}?",
                body = "This device stops syncing ${capitalize(integration.provider)}. Readings already saved stay in your record.",
                confirmLabel = "Remove connection",
                destructive = true,
                busy = removing,
                error = removeError,
                onConfirm = {
                    removing = true
                    removeError = null
                    onRemove?.invoke { error ->
                        removing = false
                        if (error == null) confirmRemove = false else removeError = error
                    }
                },
                onDismiss = { if (!removing) confirmRemove = false },
            )
        }
    }
}

data class IntegrationStatusPresentation(
    val label: String,
    val canSync: Boolean,
)

// Twins: web lib/integrations.ts ↔ iOS Screens/IntegrationsScreen.swift.
// Registry membership is pinned by TwinLogicTest against integration_registry.py.
val BETA_INTEGRATIONS: Set<String> = setOf(
    "withings", "dexcom", "oura", "fitbit", "strava", "polar",
)

fun betaNote(label: String): String =
    "Beta — this connection hasn't been checked against a real $label account yet. Compare your first sync with the $label app."

// Twins: web lib/integrations.ts ↔ iOS Screens/IntegrationsScreen.swift (beside betaNote).
const val POLAR_HISTORY_NOTE = "Polar shares only exercises uploaded to Flow in the last 30 days and after connecting here. Earlier exercise history is unavailable."

// The offer card's note. Never for a retired offer (one with a retiredConnectNote: legacy Fitbit,
// whose Web API is retired on 2026-10-30, and Strava, switched off on the server) — those are
// never validated. The Google Health migration drops Fitbit's note on all three.
fun offerBetaNote(key: String, label: String, offered: Boolean): String? =
    if (key in BETA_INTEGRATIONS && retiredConnectNote(key, offered) == null) betaNote(label) else null

/** Status the server sets when the vendor retired a connection (legacy Fitbit, 2026-10-30).
 *  Twins: web `DISCONTINUED_STATUS` (lib/integrations.ts) ↔ iOS `DISCONTINUED_STATUS`. */
/** Shown when a connect answer's `authorize_url` is refused by [safeAuthorizeUrl]. */
const val AUTHORIZE_URL_REFUSED =
    "The server sent a connection link that isn't a secure web address, so it wasn't opened."

/**
 * The provider sign-in address from a connect answer, or null when it must not be opened: only
 * an `https://` address with a host and no whitespace or control characters. Anything else
 * (`intent:`, an app scheme, `tel:`) would launch another app.
 * TWIN: web lib/integrations.ts ↔ iOS Screens/IntegrationsScreen.swift `safeAuthorizeUrl`.
 */
fun safeAuthorizeUrl(raw: String): String? {
    if (!raw.regionMatches(0, "https://", 0, 8, ignoreCase = true)) return null
    if (raw.any { it.code <= 0x20 || it.code == 0x7f }) return null
    val host = raw.substring(8).takeWhile { it != '/' && it != '?' && it != '#' }
    return if (host.isEmpty()) null else raw
}

const val DISCONTINUED_STATUS = "discontinued"

/** Shown in place of the connect action for a retired connection. Twins: web
 *  `FITBIT_RETIRED_NOTE`/`retiredConnectNote` (lib/integrations.ts) ↔ iOS. Byte-identical. */
const val FITBIT_RETIRED_NOTE =
    "Fitbit's Web API, which this connection uses, is turned off on 30 October 2026, so new Fitbit connections aren't offered. Fitbit data can also reach DossierMD through Health Connect, Apple Health or a Fitbit export file."

/** Strava is switched off on the server (app-wide API limits). Same twins, byte-identical. */
const val STRAVA_RETIRED_NOTE =
    "DossierMD no longer syncs Strava, so new Strava connections aren't offered. Workouts already imported from Strava are kept, and a GPX or TCX file exported from Strava can still be imported as a workout."

/** `offered` is the server-resolved `integration_<key>` flag. Strava is retired only while the
 *  server does not offer it: an operator with their own Strava app can turn it back on
 *  (`DM_ENABLE_SWITCHED_OFF_CONNECTORS`). Twins: web lib/integrations.ts ↔ iOS. */
fun retiredConnectNote(provider: String, offered: Boolean): String? = when {
    provider == "fitbit" -> FITBIT_RETIRED_NOTE
    provider == "strava" && !offered -> STRAVA_RETIRED_NOTE
    else -> null
}

/** Twins: web lib/integrations.ts and iOS Screens/IntegrationsScreen.swift. */
fun integrationStatus(integration: IntegrationOut): IntegrationStatusPresentation {
    if (integration.status == DISCONTINUED_STATUS) {
        return IntegrationStatusPresentation("Not syncing", canSync = false)
    }
    if (integration.last_error == "policy_denied") return IntegrationStatusPresentation("Paused", canSync = true)
    return IntegrationStatusPresentation(integration.status, canSync = true)
}

fun integrationCallbackMessage(integration: IntegrationOut): String =
    "Connected ${integration.provider} — pulled ${integration.reading_count} reading(s)."

fun integrationSyncMessage(integration: IntegrationOut): String =
    if (integration.status == DISCONTINUED_STATUS) {
        integration.last_error ?: "Not syncing."
    } else if (integration.last_error == "policy_denied") {
        POLICY_DENIED_MESSAGE
    } else if (integration.status == "error") {
        "Sync failed."
    } else {
        "Synced — ${integration.reading_count} readings."
    }

fun connectActionLabel(
    integrations: List<IntegrationOut>, provider: String, name: String, memberId: String?,
): String {
    // Oura workout upgrade: only while none of this person's Oura grants could read workouts on
    // its last complete pull (IntegrationOut.unavailable). TWIN: web integrations.ts ↔ iOS IntegrationsScreen.
    val own = integrations.filter { it.provider == provider && it.member_id == memberId }
    if (provider == "oura" && memberId != null && own.isNotEmpty() &&
        own.all { it.unavailable.orEmpty().contains("workout") }
    ) return "Reconnect to add workouts"
    return if (memberId != null && integrations.any { it.provider == provider && it.member_id == memberId }) {
        "Reconnect $name"
    } else {
        "Connect $name"
    }
}

/**
 * How long a [SettledPoll] waits after a read that FAILED. Polling a known outage at the healthy
 * 2 s cadence is a read/recompose loop while offline and one request every 2 s into a 5xx.
 * Twin: iOS IntegrationsScreen.swift `POLL_FAILURE_BACKOFF` (30 s) / `settledPollDelay`; web
 * BackgroundExports.tsx `refetchInterval` 30_000 while the query is in error.
 */
const val POLL_FAILURE_BACKOFF_MS = 30_000L

/** The delay before the next poll: the interval, or at least [POLL_FAILURE_BACKOFF_MS] after a failure. */
internal fun settledPollDelayMs(failed: Boolean, intervalMs: Long): Long =
    if (failed) maxOf(intervalMs, POLL_FAILURE_BACKOFF_MS) else intervalMs

/**
 * THE poll shape for a screen whose read is a [scopedRead]: while [wanted], re-read by calling
 * [poll] (which bumps the read's refresh key) every [intervalMs] — with the delay armed only after
 * [read] has SETTLED, and never while it is `loading`. Used by background exports
 * and both break-glass cards.
 *
 * Arming the delay when a read STARTS and then re-keying that same read is the defect this
 * replaces: on a link slower than the interval the read was cancelled before it could answer, so
 * it never settled, never reached its [com.dossiermd.data.offline.OfflinePolicy.READ_DEADLINE_MS]
 * deadline and never wrote an error — `loading` stayed true for ever, which also killed every
 * Retry and pull-to-refresh gated on `!loading`.
 *
 * Keyed on Unit, not on [wanted]. A derived key is a latch: one failed poll that emptied the list
 * turned the key false, the loop exited and nothing restarted it. Here every settled read — a
 * poll, a retry, a realtime bump, a recovery sweep — re-evaluates [wanted], so a caller that
 * derives it from RETAINED data (`retainOnRefreshFailure`) keeps polling through a failure.
 *
 * Paused while the app is in the background ([ProcessLifecycleOwner], so a rotation does not
 * pause it): a poll nobody can see is battery and data for nothing. Only the POLL waits for the
 * foreground, not the clock: a poll that came due while the app was away runs the moment it is
 * back. Restarting the interval on every return hid, for another full interval, whatever changed
 * while the app was away — on the veto card, a request whose window was already running.
 */
@Composable
internal fun SettledPoll(
    read: ScopedReadState<*>,
    wanted: Boolean,
    intervalMs: Long,
    poll: () -> Unit,
) {
    val processLifecycle = remember { ProcessLifecycleOwner.get().lifecycle }
    var foreground by remember {
        mutableStateOf(processLifecycle.currentState.isAtLeast(Lifecycle.State.STARTED))
    }
    DisposableEffect(processLifecycle) {
        val observer = LifecycleEventObserver { _, event ->
            when (event) {
                Lifecycle.Event.ON_START -> foreground = true
                Lifecycle.Event.ON_STOP -> foreground = false
                else -> Unit
            }
        }
        processLifecycle.addObserver(observer)
        onDispose { processLifecycle.removeObserver(observer) }
    }
    val latestRead by rememberUpdatedState(read)
    val latestWanted by rememberUpdatedState(wanted)
    val latestPoll by rememberUpdatedState(poll)
    LaunchedEffect(Unit) {
        // collectLatest: ANY change — a read starting from any source, the rows no longer asking
        // for it — cancels a pending delay before it can fire.
        snapshotFlow { latestRead to latestWanted }
            .collectLatest { (state, pollWanted) ->
                if (state.loading || !pollWanted) return@collectLatest
                // Normally one pass: the re-read [poll] starts is a new (loading) state, which
                // cancels this block. It loops only so a re-read indistinguishable from the last
                // one can never stop the poll.
                while (true) {
                    delay(settledPollDelayMs(state.error != null, intervalMs))
                    snapshotFlow { foreground }.first { it }
                    if (!latestRead.loading) latestPoll()
                }
            }
    }
}

/**
 * The failure of the last read that SETTLED — what a polled screen's error line or stale-data
 * banner shows. A retained re-read clears [ScopedReadState.error] the moment it STARTS, so a screen
 * polling through an outage showed its failure only in the gap between polls (about 2 s of every
 * 22 on a stalled link) and, the rest of the time, retained rows with no sign the last check had
 * failed — or, with nothing retained, nothing at all. Cleared only by a read that settles
 * successfully; reset with [identity] (the read's own), so a previous person's failure never shows.
 */
@Composable
internal fun lastSettledError(read: ScopedReadState<*>, identity: Any?): Throwable? {
    // A plain holder written after each committed composition: nothing has to recompose when it
    // changes, because only a later, in-flight frame reads it.
    val settled = remember(identity) { arrayOfNulls<Throwable>(1) }
    SideEffect { if (!read.loading) settled[0] = read.error }
    return if (read.loading) settled[0] else read.error
}

/**
 * The one LibreView connect dialog (member + email + password + region). Its only caller is the
 * on-device card: what the user types here is sealed in this phone's keystore and used for a pull
 * that runs on this device. There is no server-side counterpart any more.
 */
@Composable
private fun ConnectLibreViewDialog(
    title: String,
    subtitle: String,
    members: List<MemberDto>,
    session: Session,
    onDismiss: () -> Unit,
    onConnect: (
        memberId: String,
        email: String,
        password: String,
        region: String,
        onError: (String) -> Unit,
    ) -> Unit,
) {
    val defaultMember = ActivePerson.memberId ?: session.selfMemberId ?: members.firstOrNull()?.id ?: ""
    var memberId by remember { mutableStateOf(defaultMember) }
    var email by remember { mutableStateOf("") }
    var password by rememberUntilLock { "" }
    var region by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }

    FormSheet(
        onDismissRequest = onDismiss,
        title = { Text(title) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                MutedText(subtitle)
                if (members.size > 1) {
                    Text("Whose data?", style = MaterialTheme.typography.bodyMedium)
                    Row(
                        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        val changed = com.dossiermd.ui.design.LocalFormChanged.current
                        members.forEach { m ->
                            FilterChip(
                                selected = memberId == m.id,
                                onClick = { changed(); memberId = m.id },
                                label = { Text(m.display_name) },
                            )
                        }
                    }
                }
                OutlinedTextField(
                    value = email,
                    onValueChange = { email = it },
                    label = { Text("Email") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = password,
                    onValueChange = { password = it },
                    label = { Text("Password") },
                    singleLine = true,
                    visualTransformation = PasswordVisualTransformation(),
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = region,
                    onValueChange = { region = it },
                    label = { Text("Region (optional)") },
                    placeholder = { Text("eu, us — leave blank to auto-detect") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                error?.let {
                    WriteError(it)
                }
            }
        },
        confirmButton = {
            Button(
                enabled = memberId.isNotBlank() && email.isNotBlank() && password.isNotBlank(),
                onClick = {
                    error = null
                    onConnect(memberId, email.trim(), password, region.trim()) { error = it }
                },
            ) { Text("Connect") }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text("Cancel") }
        },
    )
}

private fun capitalize(s: String): String =
    s.replace('_', ' ').replaceFirstChar { it.uppercase() }

/** Readable label for a registered source's `HealthSourceOut.kind` (backend `SourceKind`). */
private fun sourceKindLabel(kind: String): String = when (kind) {
    "google_health" -> "Google Health"
    "apple_health" -> "Apple Health"
    "device" -> "Device"
    "file_import" -> "File import"
    else -> "Other"
}

// Cloud/device precedence copy. Twins: web lib/integrations.ts, iOS Screens/IntegrationsScreen.swift
// (same names). Pinned to the backend registry by tests/test_device_precedence.py.
val CLOUD_PRECEDENCE_LABELS = mapOf(
    "withings" to "Withings",
    "dexcom" to "Dexcom",
    "oura" to "Oura",
    "fitbit" to "Fitbit",
    "strava" to "Strava",
    "polar" to "Polar",
)
val CLOUD_PRECEDENCE_KINDS = mapOf(
    "withings" to "weight, height, body composition, blood pressure, SpO₂, temperature and VO₂ max",
    "dexcom" to "glucose readings",
    "oura" to "heart rate, resting heart rate, HRV, SpO₂, breathing rate, temperature deviation, VO₂ max, sleep and workouts",
    "fitbit" to "weight, BMI, resting heart rate, HRV, SpO₂, breathing rate and VO₂ max",
    "strava" to "workouts",
    "polar" to "heart rate, SpO₂, temperature, sleep and workouts",
)
/** Deliberately per platform: web "Health Connect / Apple Health", iOS "Apple Health". */
const val PRECEDENCE_STORE = "Health Connect"

/** The card note; [status] is the connected row's (null on an offered card). A disabled or discontinued row
 *  covers nothing (the server skips it), so it gets no note. */
fun cloudPrecedenceNote(provider: String, status: String? = null): String? {
    if (status == "disabled" || status == DISCONTINUED_STATUS) return null
    val label = CLOUD_PRECEDENCE_LABELS[provider] ?: return null
    val kinds = CLOUD_PRECEDENCE_KINDS[provider] ?: return null
    return "While $label is connected here, it can supply $kinds. In $PRECEDENCE_STORE, while this connection covers these kinds and dates, the matching phone readings may be skipped. Everything else still syncs."
}

/** Only for a failing (`error`) row. Never says "reconnect": removing the connection is the way
 *  out on every provider, while a retired legacy Fitbit cannot be reconnected. */
fun cloudPrecedenceErrorNote(provider: String, status: String? = null): String? {
    if (status != "error") return null
    val label = CLOUD_PRECEDENCE_LABELS[provider] ?: return null
    val kinds = CLOUD_PRECEDENCE_KINDS[provider] ?: return null
    return "This connection is failing, so its $kinds may be missing for now. For the same $label data in $PRECEDENCE_STORE, while this connection covers these kinds and dates, the matching phone readings may be skipped. To use $PRECEDENCE_STORE instead, remove this connection. Readings skipped meanwhile can be restored with Re-import."
}
