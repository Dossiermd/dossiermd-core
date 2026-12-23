package com.dossiermd.operator

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Description
import androidx.compose.material.icons.outlined.Dns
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
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.StatCard
import java.util.Locale

@Composable
internal fun Dashboard(page: PageScope) = PageBody("${consoleHost(page.console.origin)} · ${page.account.email}") {
    Loaded(rememberLoad { page.api.stats() }, "Couldn't load the figures.") { Stats(it) }
    Notices(rememberLoad { page.api.securityNotices() })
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
private fun Notices(notices: Load<List<AdminSecurityNoticeOut>>) = Loaded(notices, "Couldn't load your security notices.") { list ->
    ListCard("Your security notices", list, "No security notices") { notice ->
        Item(NOTICE_LABELS[notice.kind] ?: "Security notice", details = listOf(formatDateTime(notice.created_at)))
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
