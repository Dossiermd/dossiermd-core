package com.dossiermd.operator

import android.content.Intent
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.outlined.Dns
import androidx.compose.material.icons.outlined.Description
import androidx.compose.material.icons.outlined.Flag
import androidx.compose.material.icons.outlined.History
import androidx.compose.material.icons.outlined.Link
import androidx.compose.material.icons.outlined.MedicalServices
import androidx.compose.material.icons.outlined.MonitorHeart
import androidx.compose.material.icons.outlined.People
import androidx.compose.material.icons.outlined.Person
import androidx.compose.material.icons.outlined.Science
import androidx.compose.material.icons.outlined.Share
import androidx.compose.material.icons.outlined.Shield
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.licences.OpenSourceLicencesActivity
import com.dossiermd.ui.CenteredLoader
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.SectionCard
import com.dossiermd.ui.StatCard
import com.dossiermd.ui.design.WriteError
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.FormatStyle
import java.util.Locale
import kotlin.coroutines.cancellation.CancellationException

/** What a page asked the console for: [data] once it answered, or the [error] to show. */
internal class Load<T>(val data: T? = null, val error: String? = null)

/** Asks once for each [round]; the last answer stays on screen while a newer one loads. */
@Composable
internal fun <T> rememberLoad(round: Int, request: suspend () -> T): Load<T> {
    var load by remember { mutableStateOf(Load<T>()) }
    LaunchedEffect(round) {
        load = try {
            Load(request())
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Load(load.data, errorMessage(e, "Couldn't load this."))
        }
    }
    return load
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun ConsoleScreen(open: OperatorState.Open, model: OperatorModel) {
    val context = LocalContext.current
    var unpairing by remember { mutableStateOf(false) }
    var round by remember { mutableIntStateOf(0) }
    val stats = rememberLoad(round) { open.console.api.stats() }
    val notices = rememberLoad(round) { open.console.api.securityNotices() }
    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("Dashboard", Modifier.semantics { heading() }) },
                actions = {
                    IconButton(onClick = { round++ }) { Icon(Icons.Filled.Refresh, "Refresh") }
                    IconButton(onClick = model::lock) { Icon(Icons.Filled.Lock, "Lock now") }
                },
            )
        },
    ) { inner ->
        Column(
            Modifier.padding(inner).verticalScroll(rememberScrollState()).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            MutedText("${consoleHost(open.console.origin)} · ${open.account.email}")
            WriteError(stats.error)
            stats.data?.let { Stats(it) } ?: if (stats.error == null) CenteredLoader() else Unit
            Notices(notices)
            SectionCard("This app") {
                TextButton(onClick = {
                    context.startActivity(Intent(context, OpenSourceLicencesActivity::class.java))
                }) { Text("Third-party licences") }
                TextButton(onClick = { unpairing = true }) { Text("Unpair this phone") }
            }
        }
    }
    if (unpairing) UnpairDialog(model) { unpairing = false }
}

@Composable
private fun Stats(stats: AdminStats) {
    listOf(
        Triple("Patient accounts", "${stats.active_users} / ${stats.users}", Icons.Outlined.People),
        Triple("Operators", "${stats.admins}", Icons.Outlined.Shield),
        Triple("Feature flags", "${stats.feature_flags}", Icons.Outlined.Flag),
        Triple("Tracked people", "${stats.members}", Icons.Outlined.Person),
        Triple("Medical records", "${stats.records}", Icons.Outlined.MedicalServices),
        Triple("Documents", "${stats.documents}", Icons.Outlined.Description),
        Triple("Storage used", formatBytes(stats.storage_bytes), Icons.Outlined.Dns),
        Triple("Measurements", "${stats.measurements}", Icons.Outlined.MonitorHeart),
        Triple("Lab panels", "${stats.lab_panels}", Icons.Outlined.Science),
        Triple("Connections", "${stats.connections}", Icons.Outlined.Link),
        Triple("Active shares", "${stats.shares}", Icons.Outlined.Share),
        Triple("Audit events", "${stats.audit_events}", Icons.Outlined.History),
    ).chunked(2).forEach { pair ->
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            pair.forEach { (label, value, icon) -> StatCard(label, value, icon, Modifier.weight(1f)) }
        }
    }
}

/** TWIN: admin/src/components/SecurityNotices.tsx `NOTICE_LABELS`. */
internal val NOTICE_LABELS = mapOf(
    "signin" to "New sign-in to the operator console",
    "refresh_reuse" to "A reused session was blocked and signed out",
    "factor_reset" to "Your operator passkey was reset",
    "role_change" to "Your operator role changed",
    "password_change" to "Your operator password was changed",
    "passkey_added" to "A passkey was added to your account",
    "passkey_removed" to "A passkey or phone was removed from your account",
    "phone_added" to "A phone was paired with your account",
)

@Composable
private fun Notices(notices: Load<List<AdminSecurityNoticeOut>>) = SectionCard("Your security notices") {
    WriteError(notices.error)
    if (notices.data?.isEmpty() == true) MutedText("No security notices")
    notices.data?.forEach { notice ->
        Column {
            Text(NOTICE_LABELS[notice.kind] ?: "Security notice")
            MutedText(formatDateTime(notice.created_at))
        }
    }
}

/** TWIN: admin/src/lib/format.ts `formatBytes`. */
internal fun formatBytes(bytes: Long): String {
    var value = 1.0 * bytes
    var unit = 0
    while (value >= 1024 && unit < 4) {
        value /= 1024
        unit++
    }
    return String.format(Locale.US, if (unit == 0) "%.0f %s" else "%.1f %s", value, listOf("B", "KB", "MB", "GB", "TB")[unit])
}

/** In the phone's own zone and format, as the web console uses the browser's. */
internal fun formatDateTime(iso: String): String = runCatching {
    OffsetDateTime.parse(iso).atZoneSameInstant(ZoneId.systemDefault())
        .format(DateTimeFormatter.ofLocalizedDateTime(FormatStyle.MEDIUM, FormatStyle.SHORT))
}.getOrDefault("—")
