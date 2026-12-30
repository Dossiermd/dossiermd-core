package com.dossiermd.ui

import com.dossiermd.health.healthConnectAppLabel
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.ScreenTitleVariant
import com.dossiermd.ui.design.WriteError

import android.content.Context
import android.content.Intent
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Surface
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.tabular
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.width
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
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
import com.dossiermd.data.Session
import com.dossiermd.health.SAMSUNG_HEALTH_PACKAGE
import com.dossiermd.health.samsungHealthContributing
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.theme.successColor
import kotlinx.coroutines.launch

/** Short visual names only; permission identity and accessible names remain the provider labels. */
internal fun healthCoverageDisplayLabel(label: String): String = when (label.lowercase()) {
    "blood pressure" -> "Blood pressure"
    "resting heart rate" -> "Resting HR"
    "sleep session" -> "Sleep"
    "blood glucose" -> "Blood glucose"
    "oxygen saturation" -> "SpO₂"
    "vo₂max", "vo₂ max" -> "VO₂ max"
    "heart rate variability rmssd" -> "HRV"
    "exercise session" -> "Workouts"
    else -> label.lowercase().replaceFirstChar { it.uppercase() }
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
    onOpenMetric: (String) -> Unit = {},
    onOpenSleep: () -> Unit = {},
) = HealthConnectPanel(
    vm, session, true, onOpenReminders, accessReader ?: { vm.repo.health.presentationAccess() }, now, onBack = onBack,
    onOpenMetric = onOpenMetric, onOpenSleep = onOpenSleep,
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
    onOpenMetric: (String) -> Unit = {},
    onOpenSleep: () -> Unit = {},
) = key(vm.repo, session.me.id, session.activeFamilyId, session.selfMemberId,
    session.flag("measurements"), integrationsOwner) {
    HealthConnectContent(
        vm, session, fullScreen, onOpenReminders, accessReader, now,
        integrationsOwner, onAuthorizationError, onBack, onOpenMetric, onOpenSleep,
    )
}

@Composable
private fun HealthConnectContent(
    vm: MainViewModel, session: Session, fullScreen: Boolean, onOpenReminders: () -> Unit,
    accessReader: suspend () -> com.dossiermd.health.HealthConnectAccess, now: java.time.Instant?,
    integrationsOwner: IntegrationsUiOwner?, onAuthorizationError: (Throwable) -> Unit,
    onBack: (() -> Unit)?, onOpenMetric: (String) -> Unit, onOpenSleep: () -> Unit,
) {
    val repo = vm.repo
    val context = LocalContext.current
    val activityAction = remember { ExternalActivityAction() }
    val fid = session.activeFamilyId
    val self = session.selfMemberId
    var refresh by remember(fid, self) { mutableStateOf(0) }
    androidx.lifecycle.compose.LifecycleEventEffect(androidx.lifecycle.Lifecycle.Event.ON_RESUME) { refresh++ }
    var details by remember(fid, self) { mutableStateOf(false) }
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
    val connect = rememberHealthConnectStart(vm, session, activityAction, integrationsOwner, onAuthorizationError) { refresh++ }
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
                onClick = { if (vm.syncing) vm.cancelHealthSync() else connect.start() },
                enabled = self != null, modifier = Modifier.weight(1f),
                shape = RoundedCornerShape(12.dp),
            ) { Text(if (vm.syncing) "Cancel sync" else "Sync now") }
            OutlinedButton(shape = RoundedCornerShape(12.dp), onClick = { activityAction.launch { context.startActivity(Intent(repo.health.settingsAction)) }; refresh++ }) { Text("Permissions") }
        } else Button(onClick = {
            activityAction.launch { context.startActivity(healthConnectStoreIntent()) }
        }, modifier = Modifier.fillMaxWidth()) { Text(if (status.needsUpdate) "Update Health Connect" else "Get Health Connect") }
    }
    val content: @Composable () -> Unit = {
        activityAction.error?.let { WriteError(it) }
        val receipt = vm.lastHealthSync?.takeIf { it.matches(session) }
        HealthSyncHero(statusLine, status?.allPermissions == true, receipt, src?.reading_count,
            if (fullScreen) null else src?.last_synced_at, source == null, freshnessNote) {
            if (source?.isFailure == true) {
                MutedText("Source history couldn't be loaded.")
                TextButton(onClick = { refresh++ }) { Text("Retry source history") }
            }
            if (self == null) MutedText("Link your login to your own profile before syncing this phone.")
            (if (connect.nothingShared) HEALTH_CONNECT_NOTHING_SHARED else vm.syncMessage)
                ?.takeUnless { receipt != null && healthMessageRepeats(receipt, it) }?.let { MutedText(it) }
        }
        if (editable && status?.available == true && status.types.any { it.second }) HealthMissingAccess(status, connect.ask)
        if (status != null) {
            SectionLabel("What we read")
            if (showContext && (history?.isFailure == true || night?.isFailure == true)) {
                WriteError("Recent readings couldn't be loaded.")
                TextButton(onClick = { if (!historyRetrying) { historyRetrying = true; historyRefresh++ } }, enabled = !historyRetrying) { Text("Retry recent readings") }
            }
            val shared = healthCoverageDisplayOrder(status.types).filter { it.second }.map { it.first }
            when {
                !status.available || shared.isEmpty() -> Unit
                // After a failed read the error is above, or in the hero.
                !showContext || history?.isFailure == true || source?.isFailure == true ->
                    MutedText(healthTypeNames(shared).replaceFirstChar { it.uppercase() })
                history == null || source == null || (showSleep && night == null) -> MutedText("Loading recent readings…")
                src == null -> MutedText("Nothing is synced from this phone yet.")
                else -> {
                    val open = { label: String -> if (isSleepLabel(label)) onOpenSleep() else healthContextMetric(label)?.let(onOpenMetric); Unit }
                    val tiles = shared.mapNotNull { label ->
                        // Read-safe: a failed or running read never gets here (the branches above).
                        val reading = latestHealthReading(label, history?.getOrNull().orEmpty(), self, src.id)
                        val slept = if (isSleepLabel(label)) night?.getOrNull() else null
                        val unread = receipt?.unread?.contains(label) == true
                        val summary = when {
                            reading != null -> healthReadingSummary(reading, src.last_synced_at, windowEnd, unread)
                            slept != null -> "${slept.source_app ?: "Health Connect"} · ${sleepDurationText(slept)}"
                            isSleepLabel(label) && showSleep && night?.isFailure == true -> "Recent data unavailable"
                            unread -> "Couldn't be read in the last sync"
                            else -> return@mapNotNull null
                        }
                        Triple(label, summary, reading?.measured_at ?: slept?.sleep_end)
                    }
                    tiles.chunked(2).forEach { pair ->
                        Row(Modifier.fillMaxWidth().height(IntrinsicSize.Min), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            pair.forEach { (label, summary, savedAt) ->
                                HealthTile(label, summary, savedAt, isSleepLabel(label), Modifier.weight(1f).fillMaxHeight()) { open(label) }
                            }
                            if (pair.size == 1) Spacer(Modifier.weight(1f))
                        }
                    }
                    val quiet = shared - tiles.map { it.first }.toSet() - shared.filter { isSleepLabel(it) && !showSleep }.toSet()
                    if (quiet.isNotEmpty()) ExpandSection("No reading in past 7 days (${quiet.size})") {
                        Column { quiet.forEach { label -> RowItem(healthCoverageDisplayLabel(label), null, onClick = { open(label) }) } }
                    }
                }
            }
        }
        Text(if (showContext) "Latest saved values · past 7 days · encrypted storage" else "Readings encrypted in storage",
            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        if (!fullScreen) actions()
        // The same "more detail, collapsed by default" concept as AddMeasurementDialog's "More
        // measurements"/"Unit options" and TreatmentScreen's past-regimens disclosure — one
        // shared component rather than a bespoke toggle with its own accessible affordance.
        ExpandSection("Sync tools", open = details, onOpenChange = { details = it }) {
            if (status?.available == true && !status.routes) MutedText("Workout routes aren't shared. You can allow them for DossierMD in Health Connect, under Permissions.")
            MutedText("Read on this phone, sent through your secure connection and encrypted in storage. Source labels stay with the readings.")
            HealthConnectSourcesCard(vm)
            if (editable && status?.available == true) TextButton(
                onClick = { vm.resyncHealth(session, integrationsOwner, onAuthorizationError) },
                enabled = !vm.syncing && self != null,
            ) { Text("Re-import the last year (fix missing readings)") }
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
                            RowItem(prettyMetric(m.metric_type, m.custom_metric), "${m.display()} · ${fmtDate(m.measured_at)} · ${sourceLabel(m.source, m.source_label, m.source_app)}",
                                onClick = { onOpenMetric(seriesKeyOf(m)) })
                        }
                    }
                }
            }
        }
    }
    val syncIntro = src?.last_synced_at?.let { "Last synced ${fmtDateTime(it)}" }
    if (fullScreen) ScreenColumn("Health Connect", eyebrow = "More · Data", onBack = onBack, intro = syncIntro, titleVariant = ScreenTitleVariant.PROMINENT, footer = { actions() }) { content() }
    else Column(verticalArrangement = Arrangement.spacedBy(12.dp)) { content() }
}

/** The packages whose data this phone's last finished sync read. Null while they are not known. */
@Composable
internal fun healthSources(vm: MainViewModel): Set<String>? {
    val stored by load(vm.syncing) { vm.repo.tokens.healthSources() }
    return stored?.getOrNull()
}

/** Names what the person has not allowed yet, and asks for it. */
@Composable
private fun HealthMissingAccess(access: com.dossiermd.health.HealthConnectAccess, onAllow: () -> Unit) {
    val types = access.types.filterNot { it.second }.map { it.first }
    val lines = listOfNotNull(
        types.takeIf { it.isNotEmpty() }?.let { "Not shared: ${healthTypeNames(it)}." },
        "Data from more than 30 days before you connected isn't shared.".takeUnless { access.history },
        "Background sync isn't allowed, so readings sync when you open the app.".takeUnless { access.background },
    )
    if (lines.isEmpty()) return
    SectionCard("Not allowed yet") {
        lines.forEach { MutedText(it) }
        OutlinedButton(onClick = onAllow, modifier = Modifier.fillMaxWidth()) { Text("Allow access") }
        MutedText("If nothing opens, use Permissions instead.")
    }
}

/** One type with something to say. A tap opens its history. */
@Composable
private fun HealthTile(label: String, summary: String, savedAt: String?, isSleep: Boolean, modifier: Modifier, onOpen: () -> Unit) {
    Surface(onClick = onOpen, modifier = modifier, shape = RoundedCornerShape(12.dp), color = MaterialTheme.colorScheme.surface,
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant)) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
            Text(healthCoverageDisplayLabel(label), style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold,
                color = MaterialTheme.colorScheme.onSurface)
            Text(summary,
                modifier = Modifier.semantics { if (savedAt != null) contentDescription = "$summary · ${fmtDateTime(savedAt)} · saved ${if (isSleep) "night" else "reading"}" },
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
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
    val syncMsg = vm.syncMessage
    val sources = healthSources(vm).orEmpty()
    val contributing = samsungHealthContributing(sources)

    val connect = rememberHealthConnectStart(vm, session, activityAction, integrationsOwner, onAuthorizationError)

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
                onClick = { if (vm.syncing) vm.cancelHealthSync() else connect.start() },
                enabled = session.selfMemberId != null,
                modifier = Modifier.fillMaxWidth(),
            ) {
                if (vm.syncing) {
                    CircularProgressIndicator(
                        Modifier.size(18.dp),
                        color = MaterialTheme.colorScheme.onPrimary,
                        strokeWidth = 2.dp,
                    )
                    Spacer(Modifier.width(8.dp))
                    Text("Cancel sync")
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
                            context.startActivity(healthConnectStoreIntent())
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
        (if (connect.nothingShared) HEALTH_CONNECT_NOTHING_SHARED else syncMsg)?.let {
            Text(it, color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.bodyMedium)
        }
    }
}


@Composable
internal fun HealthConnectSourcesCard(vm: MainViewModel) {
    val context = LocalContext.current
    val activityAction = remember { ExternalActivityAction() }
    val apps = healthSources(vm)?.sortedBy { healthConnectAppLabel(it) }
    Column {
        activityAction.error?.let { WriteError(it) }
        if (apps != null) RecordListBody(listOf(RecordSection("Apps feeding Health Connect", if (apps.isEmpty()) {
            listOf(RecordRow("No apps in this phone's last sync", "Connect your health apps in Health Connect, then sync."))
        } else apps.map { pkg ->
            RecordRow(healthConnectAppLabel(pkg), "Contributed data at your last sync")
        })))
        TextButton(onClick = {
            activityAction.launch { context.startActivity(Intent(vm.repo.health.settingsAction)) }
        }) { Text("Manage in Health Connect") }
    }
}
