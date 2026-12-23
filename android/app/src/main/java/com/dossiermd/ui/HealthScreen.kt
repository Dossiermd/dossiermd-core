package com.dossiermd.ui

import com.dossiermd.health.healthConnectAppLabel
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.ScreenTitleVariant
import com.dossiermd.ui.design.WriteError

import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Surface
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.tabular
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.key
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.health.connect.client.PermissionController
import com.dossiermd.data.Session
import com.dossiermd.health.SAMSUNG_HEALTH_PACKAGE
import com.dossiermd.health.samsungHealthContributing
import com.dossiermd.ui.theme.successColor
import kotlinx.coroutines.launch

/** Short visual names only; permission identity and accessible names remain the provider labels. */
internal fun healthCoverageDisplayLabel(label: String): String = when (label.lowercase()) {
    "blood pressure" -> "Blood pressure"
    "resting heart rate" -> "Resting HR"
    "sleep session" -> "Sleep"
    "blood glucose" -> "Blood glucose"
    "oxygen saturation" -> "SpO₂"
    "body temperature" -> "Body temperature"
    else -> label
}

/** Coarse "how long ago" for the hero's combined freshness verdict — minute granularity near
 *  now, coarsening as the gap grows, since a "Connected" sync is expected to be recent. */
internal fun healthFreshnessAgo(at: java.time.Instant, now: java.time.Instant): String {
    val seconds = java.time.Duration.between(at, now).seconds.coerceAtLeast(0)
    return when {
        seconds < 60 -> "just now"
        seconds < 3600 -> "${seconds / 60} min ago"
        seconds < 86400 -> "${seconds / 3600} h ago"
        else -> "${seconds / 86400} d ago"
    }
}

/** Display-only priority from v3-21; retain original labels, grants and every extra type. */
internal fun healthCoverageDisplayOrder(types: List<Pair<String, Boolean>>): List<Pair<String, Boolean>> {
    val primary = listOf("blood pressure", "heart rate", "weight", "steps", "resting heart rate", "sleep session",
        "blood glucose", "oxygen saturation", "body temperature")
    return types.sortedBy { (label, _) ->
        val normalized = label.lowercase(java.util.Locale.ROOT).let { if (it == "sleep") "sleep session" else it }
        primary.indexOf(normalized).takeIf { it >= 0 } ?: Int.MAX_VALUE
    }
}

// --- Health (flagship: Health Connect sync) -------------------------------

@Composable
fun VitalsScreen(
    vm: MainViewModel, session: Session, onOpenReminders: () -> Unit,
    accessReader: (suspend () -> com.dossiermd.health.HealthConnectAccess)? = null,
    now: java.time.Instant? = null,
    onBack: (() -> Unit)? = null,
) = HealthConnectPanel(
    vm, session, true, onOpenReminders, accessReader ?: { vm.repo.health.presentationAccess() }, now, onBack = onBack,
)

/** Canonical sync surface, reused by the full Health screen and the Integrations disclosure. */
@Composable
fun HealthConnectSyncCard(
    vm: MainViewModel,
    session: Session,
    integrationsOwner: IntegrationsUiOwner? = null,
    onAuthorizationError: (Throwable) -> Unit = {},
) = HealthConnectPanel(
    vm,
    session,
    false,
    {},
    { vm.repo.health.presentationAccess() },
    integrationsOwner = integrationsOwner,
    onAuthorizationError = onAuthorizationError,
)

@Composable
private fun HealthConnectPanel(
    vm: MainViewModel, session: Session, fullScreen: Boolean, onOpenReminders: () -> Unit,
    accessReader: suspend () -> com.dossiermd.health.HealthConnectAccess,
    now: java.time.Instant? = null,
    integrationsOwner: IntegrationsUiOwner? = null,
    onAuthorizationError: (Throwable) -> Unit = {},
    onBack: (() -> Unit)? = null,
) = key(vm.repo, session.me.id, session.activeFamilyId, session.selfMemberId,
    session.flag("measurements"), integrationsOwner) {
    HealthConnectContent(
        vm, session, fullScreen, onOpenReminders, accessReader, now,
        integrationsOwner, onAuthorizationError, onBack,
    )
}

@Composable
private fun HealthConnectContent(
    vm: MainViewModel, session: Session, fullScreen: Boolean, onOpenReminders: () -> Unit,
    accessReader: suspend () -> com.dossiermd.health.HealthConnectAccess, now: java.time.Instant?,
    integrationsOwner: IntegrationsUiOwner?, onAuthorizationError: (Throwable) -> Unit,
    onBack: (() -> Unit)? = null,
) {
    val repo = vm.repo
    val context = LocalContext.current
    val activityAction = remember { ExternalActivityAction() }
    val fid = session.activeFamilyId
    val self = session.selfMemberId
    var refresh by remember(fid, self) { mutableStateOf(0) }
    androidx.lifecycle.compose.LifecycleEventEffect(androidx.lifecycle.Lifecycle.Event.ON_RESUME) { refresh++ }
    var details by remember(fid, self) { mutableStateOf(false) }
    var allTypes by remember(fid, self) { mutableStateOf(false) }
    val access by load(listOf(fid, self, vm.syncMessage, refresh)) { accessReader() }
    val source by load(listOf(fid, self, vm.syncMessage, refresh)) {
        if (self == null) null else integrationsOwnedRequest(onAuthorizationError) {
            repo.api.healthSources(fid, self).firstOrNull {
                it.kind == "google_health" && it.member_id == self
            }
        }
    }
    var historyRefresh by remember { mutableStateOf(0) }
    var historyRetrying by remember { mutableStateOf(false) }
    val windowEnd = remember(refresh, historyRefresh, vm.syncMessage, now) { now ?: java.time.Instant.now() }
    val showContext = fullScreen && self != null && session.flag("measurements")
    val history by key(historyRefresh, refresh, vm.syncMessage) {
        load(listOf(fid, self, historyRefresh, refresh, vm.syncMessage)) {
            try {
                if (showContext) readHealthContext(repo.api, fid, requireNotNull(self), windowEnd) else emptyList()
            } finally { historyRetrying = false }
        }
    }
    // Sleep is stored as nights, not readings, so its tile reads the newest synced night.
    val showSleep = showContext && session.flag("sleep")
    val night by key(historyRefresh, refresh, vm.syncMessage) {
        load(listOf(fid, self, showSleep, historyRefresh, refresh, vm.syncMessage)) {
            if (showSleep) readLatestHealthNight(repo.api, fid, requireNotNull(self), windowEnd) else null
        }
    }
    val permissionLauncher = rememberLauncherForActivityResult(
        contract = PermissionController.createRequestPermissionResultContract(),
    ) { vm.syncHealth(session, integrationsOwner, onAuthorizationError); refresh++ }
    val status = access?.getOrNull()
    val src = source?.getOrNull()
    val editable = canEdit(session)
    val statusLine = when {
        access == null -> "Checking access…"
        access?.isFailure == true -> "Couldn't check access"
        status?.needsUpdate == true && !status.available -> "Update needed"
        status?.available != true -> "Not installed"
        vm.syncing -> "Syncing…"
        status.allPermissions -> "Connected"
        status.types.any { it.second } -> "Some permissions granted"
        else -> "Access needed"
    }
    // Connected says only the connection is live; each type card below states its own 7-day
    // staleness independently. Both are correctly computed, but apart they read as
    // contradictory — tie them to one verdict from the same reading data the grid already reads.
    val freshnessNote: String? = if (status?.allPermissions == true && showContext) {
        when (val loaded = history?.getOrNull()) {
            null -> null // still loading, or the read failed — no verdict rather than a guess
            else -> if (night?.isSuccess != true) null else {
                val latest = loaded.asSequence()
                    .filter { it.member_id == self && it.source_id == src?.id }
                    .mapNotNull { row -> runCatching { java.time.Instant.parse(row.measured_at) }.getOrNull() }
                    .plus(listOfNotNull(night?.getOrNull()?.let(::nightEnd)))
                    .maxOrNull()
                if (latest != null) "last new reading ${healthFreshnessAgo(latest, windowEnd)}" else "nothing filed in 7 days"
            }
        }
    } else null
    val actions: @Composable () -> Unit = {
        if (!editable) MutedText("$VIEW_ONLY_MESSAGE — syncing is off.")
        else if (status == null) TextButton(onClick = { refresh++ }) { Text("Retry access") }
        else if (status.available) Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(
                onClick = {
                    vm.startSync(session, integrationsOwner, onAuthorizationError) {
                        permissionLauncher.launch(repo.health.permissions)
                    }
                },
                enabled = !vm.syncing && self != null, modifier = Modifier.weight(1f),
                shape = RoundedCornerShape(12.dp),
            ) { Text(if (vm.syncing) "Syncing…" else "Sync now") }
            OutlinedButton(shape = RoundedCornerShape(12.dp), onClick = { activityAction.launch { context.startActivity(Intent(repo.health.settingsAction)) }; refresh++ }) { Text("Permissions") }
        } else Button(onClick = {
            activityAction.launch { context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse("market://details?id=com.google.android.apps.healthdata"))) }
        }, modifier = Modifier.fillMaxWidth()) { Text(if (status.needsUpdate) "Update Health Connect" else "Get Health Connect") }
    }
    val content: @Composable () -> Unit = {
        activityAction.error?.let { WriteError(it) }
        HealthSyncHero(statusLine, status?.allPermissions == true,
            vm.lastHealthSync?.takeIf { it.matches(session) }, src?.reading_count,
            if (fullScreen) null else src?.last_synced_at, source == null, freshnessNote) {
            if (source?.isFailure == true) {
                MutedText("Source history couldn't be loaded.")
                TextButton(onClick = { refresh++ }) { Text("Retry source history") }
            }
            if (self == null) MutedText("Link your login to your own profile before syncing this phone.")
            vm.syncMessage?.let { MutedText(it) }
        }
        if (status != null) {
            SectionLabel("What we read")
            if (showContext && (history?.isFailure == true || night?.isFailure == true)) {
                Text("Recent readings couldn't be loaded.", color = MaterialTheme.colorScheme.error)
                TextButton(onClick = { if (!historyRetrying) { historyRetrying = true; historyRefresh++ } }, enabled = !historyRetrying) { Text("Retry recent readings") }
            }
            val ordered = healthCoverageDisplayOrder(status.types)
            val visible = if (allTypes) ordered else ordered.take(8)
            visible.chunked(2).forEach { pair ->
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    pair.forEach { (label, granted) ->
                        Surface(modifier = Modifier.weight(1f), shape = RoundedCornerShape(12.dp), color = MaterialTheme.colorScheme.surface,
                            border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant)) {
                            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                                Text(healthCoverageDisplayLabel(label), modifier = Modifier.semantics { contentDescription = label },
                                    style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold, color = MaterialTheme.colorScheme.onSurface)
                                // Read-safe: the row says "Recent data unavailable" on a failed read.
                                val reading = if (showContext && granted) latestHealthReading(label, history?.getOrNull().orEmpty(), self, src?.id) else null
                                val isSleep = isSleepLabel(label)
                                val read = if (isSleep) night else history
                                val sleptNight = if (isSleep && granted) night?.getOrNull() else null
                                val savedAt = reading?.measured_at ?: sleptNight?.sleep_end
                                val summary = when {
                                    !status.available -> "Requires Health Connect"
                                    !granted -> "Not granted"
                                    !(if (isSleep) showSleep else showContext && healthContextMetric(label) != null) -> "Access granted"
                                    read == null || source == null -> "Loading recent readings…"
                                    read.isFailure || source?.isFailure == true -> "Recent data unavailable"
                                    src == null -> "No linked source"
                                    reading != null -> "${reading.source_app ?: src?.label ?: "Health Connect"} · ${reading.display()}"
                                    sleptNight != null -> "${sleptNight.source_app ?: "Health Connect"} · ${sleepDurationText(sleptNight)}"
                                    else -> "No reading in past 7 days"
                                }
                                Text(summary,
                                    modifier = Modifier.semantics { if (savedAt != null) contentDescription = "$summary · ${fmtDateTime(savedAt)} · saved ${if (isSleep) "night" else "reading"}" },
                                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                        }
                    }
                }
            }
            if (status.types.size > 8) TextButton(onClick = { allTypes = !allTypes }) { Text(if (allTypes) "Show fewer types" else "Show ${status.types.size - 8} more ${if (status.types.size - 8 == 1) "type" else "types"}") }
        }
        Text(if (showContext) "Latest saved values · past 7 days · encrypted storage" else "Readings encrypted in storage",
            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        if (!fullScreen) actions()
        // The same "more detail, collapsed by default" concept as AddMeasurementDialog's "More
        // measurements"/"Unit options" and TreatmentScreen's past-regimens disclosure — one
        // shared component rather than a bespoke toggle with its own accessible affordance.
        ExpandSection("Sync tools", open = details, onOpenChange = { details = it }) {
            if (status?.available == true && !status.allPermissions) MutedText("Only permitted types are synced. Automatic sync works with partial access. Background sync also needs background access; otherwise readings sync when you open the app.")
            MutedText("Read on this phone, sent through your secure connection and encrypted in storage. Source labels stay with the readings.")
            HealthConnectSourcesCard(vm)
            if (editable && status?.available == true) TextButton(
                onClick = { vm.resyncHealth(session, integrationsOwner, onAuthorizationError) },
                enabled = !vm.syncing && self != null,
            ) { Text("Re-import (fix duplicated / missing readings)") }
            if (fullScreen) {
                if (editable) ImportFromFileCard(vm, session)
                OutlinedButton(onClick = onOpenReminders, modifier = Modifier.fillMaxWidth()) { Text("Measurement reminders") }
                SectionCard("Recent readings · past 7 days") {
                    // The SAME guarded bump as "Retry recent readings" above, so the two controls
                    // cannot double-fire a read. This card sits behind `details` (default false),
                    // so it only appears once the user opens Sync tools — it is genuinely
                    // retry-less there, which is why it is fixed, but it is not a visible
                    // duplicate of the error above.
                    ListState(
                        history,
                        empty = "No readings in the past 7 days.",
                        onRetry = {
                            if (!historyRetrying) {
                                historyRetrying = true
                                historyRefresh++
                            }
                        },
                    ) { list ->
                        list.filter { it.member_id == self && it.source_id == src?.id && src != null }.sortedByDescending { it.measured_at }.take(30).forEach { m ->
                            RowItem(prettyMetric(m.metric_type, m.custom_metric), "${m.display()} · ${fmtDate(m.measured_at)} · ${sourceLabel(m.source, m.source_label, m.source_app)}")
                        }
                    }
                }
            }
        }
    }
    val syncIntro = src?.last_synced_at?.let { "Last synced ${fmtDateTime(it)}" } ?: statusLine
    if (fullScreen) ScreenColumn("Health Connect", eyebrow = "More · Data", onBack = onBack, intro = syncIntro, titleVariant = ScreenTitleVariant.PROMINENT, footer = { actions() }) { content() }
    else Column(verticalArrangement = Arrangement.spacedBy(12.dp)) { content() }
}

private fun samsungHealthInstalled(context: Context): Boolean =
    // getPackageInfo throws if the package isn't installed, but (unlike getLaunchIntentForPackage)
    // still resolves a package that's installed-but-DISABLED — Samsung Health commonly ships
    // preloaded-but-not-yet-activated, so this avoids falsely telling the user to install it.
    runCatching { context.packageManager.getPackageInfo(SAMSUNG_HEALTH_PACKAGE, 0); true }
        .getOrDefault(false)

private fun launchPackage(context: Context, pkg: String) {
    val intent = context.packageManager.getLaunchIntentForPackage(pkg)
        ?: throw android.content.ActivityNotFoundException("No enabled launch activity")
    context.startActivity(intent)
}

/**
 * Samsung Health integration. Samsung Health shares its data THROUGH Health Connect (it's a
 * Health Connect writer), so this is that supported on-device bridge — detect Samsung Health,
 * walk the user through the one-time "Samsung Health → Health Connect" sharing toggle, confirm
 * it's contributing (from the last sync's origin packages), and sync. Readings pulled this way
 * are attributed to Samsung Health (source_app). Gated by flag integration_samsung_health.
 */
@Composable
fun SamsungHealthCard(
    vm: MainViewModel,
    session: Session,
    integrationsOwner: IntegrationsUiOwner? = null,
    onAuthorizationError: (Throwable) -> Unit = {},
) {
    val repo = vm.repo
    val context = LocalContext.current
    val activityAction = remember { ExternalActivityAction() }
    val installed = remember { samsungHealthInstalled(context) }
    val hcAvailable = remember { runCatching { repo.health.isAvailable() }.getOrDefault(false) }
    // Reading vm.syncMessage registers a snapshot read → recompose after a sync, when we re-read
    // lastSources (which app origins contributed) below.
    val syncMsg = vm.syncMessage
    val sources = repo.health.lastSources
    val contributing = samsungHealthContributing(sources)

    val permissionLauncher = rememberLauncherForActivityResult(
        contract = PermissionController.createRequestPermissionResultContract(),
    ) { vm.syncHealth(session, integrationsOwner, onAuthorizationError) }

    SectionCard("Samsung Health") {
        activityAction.error?.let { WriteError(it) }
        if (!canEdit(session)) {
            MutedText(VIEW_ONLY_MESSAGE + " — syncing is off.")
            return@SectionCard
        }
        MutedText(
            "Samsung Health shares your data through Health Connect. Turn on sharing once in " +
                "Samsung Health, then sync — readings are labelled Samsung Health.",
        )

        val syncButton: @Composable () -> Unit = {
            Button(
                onClick = {
                    vm.startSync(session, integrationsOwner, onAuthorizationError) {
                        permissionLauncher.launch(repo.health.permissions)
                    }
                },
                enabled = !vm.syncing && session.selfMemberId != null,
                modifier = Modifier.fillMaxWidth(),
            ) {
                if (vm.syncing) {
                    CircularProgressIndicator(
                        Modifier.size(18.dp),
                        color = MaterialTheme.colorScheme.onPrimary,
                        strokeWidth = 2.dp,
                    )
                } else {
                    Text("Sync now")
                }
            }
        }
        val setupButtons: @Composable () -> Unit = {
            OutlinedButton(
                onClick = { activityAction.launch { launchPackage(context, SAMSUNG_HEALTH_PACKAGE) } },
                modifier = Modifier.fillMaxWidth(),
            ) { Text("Open Samsung Health") }
            OutlinedButton(
                onClick = { activityAction.launch { context.startActivity(Intent(repo.health.settingsAction)) } },
                modifier = Modifier.fillMaxWidth(),
            ) { Text("Open Health Connect settings") }
        }

        when {
            !installed -> {
                MutedText("Samsung Health isn't installed on this phone.")
                Button(
                    onClick = {
                        activityAction.launch {
                            context.startActivity(
                                Intent(Intent.ACTION_VIEW).setData(
                                    android.net.Uri.parse("market://details?id=$SAMSUNG_HEALTH_PACKAGE"),
                                ),
                            )
                        }
                    },
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("Get Samsung Health") }
            }
            !hcAvailable -> {
                // Self-contained (don't depend on the HC card being shown — the operator can
                // enable Samsung Health while disabling Health Connect).
                MutedText(
                    "Samsung Health shares through Health Connect, which isn't set up on this " +
                        "phone yet. Install it, then turn on Samsung Health → Health Connect sharing.",
                )
                Button(
                    onClick = {
                        activityAction.launch {
                            context.startActivity(
                                Intent(Intent.ACTION_VIEW).setData(
                                    android.net.Uri.parse(
                                        "market://details?id=com.google.android.apps.healthdata",
                                    ),
                                ),
                            )
                        }
                    },
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("Get Health Connect") }
            }
            contributing -> {
                // shealth was among the last sync's contributors — accurate as "data received",
                // NOT a definitive "sharing is on" (that we can't reliably read).
                Text(
                    "✓ Samsung Health data received in the last sync.",
                    style = MaterialTheme.typography.titleSmall,
                    color = successColor,
                )
                syncButton()
            }
            else -> {
                // We can't reliably tell "sharing off" from "no recent data in the sync window"
                // (readSamples filters by record time over a short incremental window), so the copy
                // is neutral guidance — never a "you broke the setup" scolding.
                MutedText(
                    "If you've turned on Samsung Health → Health Connect sharing, your readings sync " +
                        "automatically and appear here as Samsung Health. Not seeing them? In Samsung " +
                        "Health, open Settings → Health Connect and turn on the data you want to share.",
                )
                setupButtons()
                syncButton()
            }
        }
        syncMsg?.let {
            Text(it, color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.bodyMedium)
        }
    }
}


@Composable
internal fun HealthConnectSourcesCard(vm: MainViewModel) {
    val context = LocalContext.current
    val activityAction = remember { ExternalActivityAction() }
    val apps = vm.repo.health.lastSources.sortedBy { healthConnectAppLabel(it) }
    Column {
        activityAction.error?.let { WriteError(it) }
        RecordListBody(listOf(RecordSection("Apps feeding Health Connect", if (apps.isEmpty()) {
            listOf(RecordRow("No apps synced yet", "Connect your health apps in Health Connect, then sync."))
        } else apps.map { pkg ->
            RecordRow(healthConnectAppLabel(pkg), "Contributed data at your last sync")
        })))
        TextButton(onClick = {
            activityAction.launch { context.startActivity(Intent(vm.repo.health.settingsAction)) }
        }) { Text("Manage in Health Connect") }
    }
}
