package com.dossiermd.operator

import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.text.input.KeyboardType
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.SectionCard
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.Tone

private const val PAGE = 100

/** TWIN: `ACTION_FILTERS` in admin/src/pages/AuditPage.tsx. */
internal val ACTION_FILTERS = listOf(
    "" to "All actions",
    "rag_query" to "Assistant queries (rag_query)",
    "rag_index" to "RAG indexing (rag_index)",
    "key_unwrap" to "Key unwraps (key_unwrap)",
    "document_download" to "Document downloads",
    "share_link_access" to "Share-link access",
    "report_link_access" to "Report-link access",
    "instance_setting_set" to "Instance settings changed",
)

/** TWIN: `FLOORS_NOTE` in admin/src/pages/AuditPage.tsx. */
internal const val FLOORS_NOTE =
    "0 keeps rows indefinitely. A deployment may set minimum windows: routine 90 days, standard 365 days, security 730 days."

@Composable
internal fun AuditPage(page: PageScope) =
    PageBody("Every privileged action across all families plus system and operator events.") {
        var offset by remember { mutableIntStateOf(0) }
        var action by remember { mutableStateOf("") }
        val retention = rememberLoad { page.api.auditRetention() }
        val entries = rememberLoad(offset to action) { page.api.audit(PAGE, offset, action.ifEmpty { null }) }

        Loaded(retention, "Couldn't load the retention policy.") { Retention(page, it, retention::reload) }
        Choice("Filter", ACTION_FILTERS, action) { offset = 0; action = it }
        Loaded(entries, "Couldn't load the audit log.") { rows ->
            ListCard(null, rows, "No audit events on this page") { entry ->
                Item(
                    entry.action,
                    tags = listOf(entry.actor_type to if (entry.actor_type == "admin") Tone.TEAL else if (entry.actor_type == "user") Tone.MUTED else Tone.SAGE),
                    details = listOf(entry.actor_label, entry.resource?.let { "→ $it" }, stamp(entry.created_at)),
                )
            }
            Pager(offset, PAGE, (offset + PAGE).takeIf { rows.size == PAGE }, "Newer", "Older") { offset = it }
        }
    }

private fun window(days: Int) = if (days == 0) "Keep indefinitely" else "$days days"

@Composable
private fun Retention(page: PageScope, current: AuditRetentionOut, onChanged: () -> Unit) = SectionCard("Retention") {
    Fact("Routine actions", window(current.routine_days))
    Fact("Standard actions", window(current.days))
    Fact("Security actions", window(current.security_days))
    Fact("Security exemption", if (current.exempt_security) "On, keep security actions indefinitely" else "Off")
    if (!page.atLeast("super_admin")) {
        MutedText("Only a super admin can change retention or prune the log.")
        return@SectionCard
    }
    var routine by remember(current) { mutableStateOf("${current.routine_days}") }
    var days by remember(current) { mutableStateOf("${current.days}") }
    var security by remember(current) { mutableStateOf("${current.security_days}") }
    var pruning by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    val typed = listOf(routine, days, security)
    DossierTextField(routine, "Routine actions (days)", { routine = it }, keyboardType = KeyboardType.Number)
    DossierTextField(days, "Standard actions (days)", { days = it }, keyboardType = KeyboardType.Number)
    DossierTextField(security, "Security actions (days)", { security = it }, keyboardType = KeyboardType.Number)
    MutedText(FLOORS_NOTE)
    WriteError(error)
    Button(
        enabled = !page.busy && typed.all(WHOLE_NUMBER::matches) && typed != listOf(current.routine_days, current.days, current.security_days).map(Int::toString),
        onClick = {
            error = null
            val body = AuditRetentionUpdate(routine.toInt(), days.toInt(), security.toInt(), current.exempt_security)
            page.act("Update failed.", { error = it }) {
                page.stepUp.confirm("retention_change", "instance", "change audit retention") {
                    page.api.setAuditRetention(body, it)
                } ?: return@act
                page.say("Retention updated")
                onChanged()
            }
        },
    ) { Text("Save retention") }
    OutlinedButton(onClick = { pruning = true }, enabled = !page.busy) { Text("Prune now") }
    if (pruning) {
        ConfirmDialog(
            title = "Prune the audit log?",
            body = "This deletes audit rows older than the saved retention windows now.",
            confirmLabel = "Prune now",
            onDismiss = { pruning = false },
            destructive = true,
            onConfirm = {
                pruning = false
                error = null
                page.act("Prune failed.", { error = it }) {
                    val done = page.stepUp.confirm("audit_prune", "instance", "prune the audit log", page.api::pruneAudit)
                        ?: return@act
                    page.say("Pruned ${done.deleted} audit rows")
                }
            },
        )
    }
}

/** Whole days, small enough for the server's limit to be the one that refuses. */
internal val WHOLE_NUMBER = Regex("[0-9]{1,6}")
