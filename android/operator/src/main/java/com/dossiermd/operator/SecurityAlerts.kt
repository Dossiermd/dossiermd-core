package com.dossiermd.operator

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.Stable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.SectionCard
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.Tone
import java.time.OffsetDateTime
import kotlin.math.abs
import kotlinx.coroutines.delay

private const val PAGE = 50
private const val UNRESOLVED = "unresolved"

/** Kept above the list, so it reads the same after a look at one alert. */
@Stable
internal class AlertFilters {
    /** Starts on what still needs someone: open and acknowledged, each in its own list. */
    var state by mutableStateOf(UNRESOLVED)
    var severity by mutableStateOf("")
    var category by mutableStateOf("")
    var assignee by mutableStateOf("")
}

@Composable
internal fun AlertRow(alert: SecopsAlertOut, assignee: String? = null, onOpen: (String) -> Unit) = Item(
    alert.title,
    alertTags(alert.severity, alert.state, alert.mode),
    listOf(
        alert.entity_label,
        listOfNotNull("Seen ${plural(alert.occurrences, "time")}", assignee).joinToString(" · "),
        "Last seen ${stamp(alert.last_seen_at)}",
    ),
    onClick = { onOpen(alert.id) },
)

private fun alertTags(severity: String, state: String, mode: String) = listOfNotNull(
    SEVERITY_LABEL.name(severity) to severityTone(severity),
    STATE_LABEL.name(state) to Tone.MUTED,
    ("Shadow" to Tone.TEAL).takeIf { mode == "shadow" },
)

@Composable
internal fun Alerts(page: PageScope, filters: AlertFilters, onOpen: (String) -> Unit, onLookUp: () -> Unit) {
    val operators = rememberLoad { page.api.assignees() }
    val names = operators.data.orEmpty()
    OutlinedButton(onClick = onLookUp) { Text("Look up account or network") }
    Choices {
        Choice("State", listOf(UNRESOLVED to "Unresolved", "" to "Any state") + STATE_LABEL.toList(), filters.state) {
            filters.state = it
        }
        Choice("Severity", listOf("" to "Any severity") + SEVERITY_LABEL.toList(), filters.severity) { filters.severity = it }
        Choice("Category", listOf("" to "Any category") + CATEGORY_LABEL.toList(), filters.category) { filters.category = it }
        Choice("Assignee", listOf("" to "Any assignee") + names.map { it.id to it.display_name }, filters.assignee) {
            filters.assignee = it
        }
    }
    if (operators.error != null) MutedText("Operator names are unavailable.")
    val states = if (filters.state == UNRESOLVED) listOf("open", "acknowledged") else listOf(filters.state)
    states.forEach { state ->
        // Other filters start the list again from its first page.
        key(state, filters.severity, filters.category, filters.assignee) { Queue(page, state, filters, names, onOpen) }
    }
}

@Composable
private fun Queue(
    page: PageScope,
    state: String,
    filters: AlertFilters,
    names: List<OperatorAssigneeOut>,
    onOpen: (String) -> Unit,
) {
    var offset by remember { mutableIntStateOf(0) }
    val noun = if (state.isEmpty()) "alerts" else "$state alerts"
    val alerts = rememberLoad(offset) {
        page.api.alerts(
            state.ifEmpty { null },
            filters.severity.ifEmpty { null },
            filters.category.ifEmpty { null },
            filters.assignee.ifEmpty { null },
            PAGE,
            offset,
        )
    }
    Loaded(alerts, "Couldn't load the $noun.") { answer ->
        val title = STATE_LABEL[state]?.let { "$it alerts" } ?: "Security alerts"
        ListCard(title, answer.items, "No $noun match these filters.") {
            AlertRow(it, assigneeName(it.assignee_admin_id, names), onOpen)
        }
        Pager(offset, PAGE, answer.next_offset, "Previous page", "Next page") { offset = it }
    }
}

private fun assigneeName(id: String?, names: List<OperatorAssigneeOut>) = when {
    id == null -> "Unassigned"
    else -> names.firstOrNull { it.id == id }?.display_name ?: "Another operator"
}

/** Types with an account or a network to show. Every read of one is audited and counted, so no other is asked for. */
private val PANEL_TYPES = setOf("account", "network", "coarse", "token")

/** The console never lists events that name one person on an alert. */
private val PERSON_TYPES = setOf("account", "subject", "token", "operator")

/** TWIN: `OFFERED` in admin/src/pages/security/TransitionDialog.tsx. */
internal val OFFERED = mapOf(
    "open" to listOf("acknowledge", "assign", "resolve"),
    "acknowledged" to listOf("assign", "resolve"),
    "suppressed" to listOf("assign", "resolve"),
    "resolved" to listOf("reopen"),
)
private val ACTION_BUTTON =
    mapOf("acknowledge" to "Acknowledge", "assign" to "Assign", "resolve" to "Close alert", "reopen" to "Reopen")
private val ACTION_TITLE = mapOf(
    "acknowledge" to "Acknowledge alert",
    "assign" to "Assign alert",
    "resolve" to "Close alert",
    "reopen" to "Reopen alert",
)

/** TWIN: admin/src/pages/security/AlertDrawer.tsx. */
@Composable
internal fun AlertDetail(page: PageScope, id: String, suggested: SuggestedAction? = null) {
    key(id, suggested?.id) {
        val suggestion = remember { suggested?.let(::Suggestion) }
        val names = rememberLoad { page.api.assignees() }
        val load = rememberLoad { page.api.alert(id) }
        Loaded(load, "Couldn't load this alert.") { AlertDetail(page, it, names.data.orEmpty(), suggestion, load::reload) }
    }
}

@Composable
private fun AlertDetail(
    page: PageScope,
    alert: SecopsAlertDetailOut,
    names: List<OperatorAssigneeOut>,
    suggested: Suggestion?,
    onChanged: () -> Unit,
) {
    var action by remember { mutableStateOf<String?>(null) }
    var deadline by remember { mutableStateOf<String?>(null) }
    val links = LocalUriHandler.current
    val erased = alert.entity_key == "cleared" || alert.entity_key.startsWith("erased:")
    val hasPanel = !erased && alert.entity_type in PANEL_TYPES
    val reachable = alert.state == "open" || alert.state == "acknowledged"

    SectionCard {
        Text(alert.title, style = MaterialTheme.typography.titleLarge)
        Tags(alertTags(alert.severity, alert.state, alert.mode))
        alert.breach_deadline_at?.let { Countdown(it) }
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OFFERED[alert.state].orEmpty().forEach {
                OutlinedButton(onClick = { action = it }, enabled = !page.busy) { Text(ACTION_BUTTON.name(it)) }
            }
        }
        Fact("Entity", alert.entity_label)
        Fact("Occurrences", "${alert.occurrences}")
        Fact("First seen", stamp(alert.first_seen_at))
        Fact("Last seen", stamp(alert.last_seen_at))
        Fact("Assignee", assigneeName(alert.assignee_admin_id, names))
        Fact("Notification", NOTIFY_COPY.name(alert.notify_state))
        alert.disposition?.let { Fact("Disposition", DISPOSITION_LABEL.name(it)) }
        alert.breach_assessment?.let { Fact("Breach assessment", BREACH_LABEL.name(it)) }
        alert.breach_aware_at?.let { Fact("First aware", stamp(it)) }
        alert.resolved_at?.let {
            Fact("Closed", stamp(it))
            Fact("Closed by", if (alert.resolved_by == "system") "Automatic closure" else "An operator")
        }
        alert.external_ref?.let { Fact("Ticket", it) }
        if (alert.checks_performed.isNotEmpty()) Fact("Checks performed", alert.checks_performed.joinToString { CHECK_LABEL.name(it) })
        if (alert.actions_taken.isNotEmpty()) Fact("Actions taken", alert.actions_taken.joinToString { ACTION_LABEL.name(it) })
    }
    val evidence = alert.evidence
    SectionCard("Evidence") {
        Text("${evidence.observed} observed against a threshold of ${evidence.threshold}, in ${windowLabel(evidence.window_seconds)}.")
    }
    ListCard(
        "Recent events",
        alert.recent_events,
        if (alert.entity_type in PERSON_TYPES) "Events naming one person are not listed on an alert." else "No recent events.",
    ) { Item(it.kind, details = eventDetails(it)) }
    SectionCard("Rule") {
        Text(alert.description.ifEmpty { "This rule is no longer in the catalog." })
        if (alert.attack_url.startsWith("https://")) {
            TextButton(onClick = { links.openUri(alert.attack_url) }) { Text("MITRE ATT&CK: ${alert.attack_id}") }
        }
    }
    if (alert.runbook.isNotEmpty()) SectionCard("Runbook") { Text(alert.runbook) }
    if (suggested != null && !(hasPanel && reachable)) {
        val why = if (reachable) {
            "This alert names nothing the console can act on, so the suggested action can't be taken here."
        } else {
            "This alert is no longer open, so the suggested action can't be taken here."
        }
        Text(suggested.outcome ?: "$why ${suggested.action.unavailable}")
    }
    when {
        !hasPanel -> MutedText("This alert has no account or network to open.")
        reachable -> {
            val entity = rememberLoad(refreshed = false) { page.api.entity(alert.entity_type, alert.entity_key, alert.id) }
            Loaded(entity, "Couldn't load this entity.") { EntityPanel(page, it, alert.id, suggested, entity::reload) }
        }
        else -> MutedText(
            "Account and network detail shows only while this alert is open or acknowledged. Otherwise, look it up with a reason.",
        )
    }

    action?.let { chosen ->
        TransitionDialog(page, alert, chosen, names, onDismiss = { action = null }, onStale = onChanged) { done ->
            action = null
            if (chosen == "resolve") deadline = done.breach_deadline_at
            onChanged()
        }
    }
    deadline?.let { ResultDialog("Alert closed", { deadline = null }) { Text("The 72-hour deadline ends at ${stamp(it)}.") } }
}

@Composable
private fun Countdown(deadline: String) {
    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
    LaunchedEffect(Unit) {
        while (true) {
            delay(60_000)
            now = System.currentTimeMillis()
        }
    }
    Text("72-hour deadline: ${countdown(OffsetDateTime.parse(deadline).toInstant().toEpochMilli() - now)}", color = MaterialTheme.colorScheme.error)
    MutedText(stamp(deadline))
}

internal fun countdown(leftMs: Long): String {
    val minutes = abs(leftMs) / 60_000
    val span = "${minutes / 60}h ${minutes % 60}m"
    return if (leftMs >= 0) "$span left" else "Overdue by $span"
}

private val TICKET = Regex("[A-Z][A-Z0-9]{1,15}-[0-9]{1,10}")

/** TWIN: admin/src/pages/security/TransitionDialog.tsx. */
@Composable
private fun TransitionDialog(
    page: PageScope,
    alert: SecopsAlertDetailOut,
    action: String,
    names: List<OperatorAssigneeOut>,
    onDismiss: () -> Unit,
    onStale: () -> Unit,
    onDone: (SecopsAlertDetailOut) -> Unit,
) {
    val closing = action == "resolve"
    val assigning = action == "assign"
    val highStakes = alert.severity == "high" || alert.severity == "critical"
    // Reopening reaches the account or network again, so it costs what a lookup costs.
    val confirmAs = when {
        closing && highStakes -> "close this alert"
        action == "reopen" && alert.entity_type in PANEL_TYPES -> "reopen this alert"
        else -> null
    }
    val breachRequired = closing && alert.severity == "critical" && alert.category in setOf("exfil", "database")

    val assignable = if (assigning) rememberLoad { page.api.assignees() } else null
    // What the operator chose. Until then, and once a choice can't be assigned any more, the alert's own.
    var chosenAssignee by remember { mutableStateOf<String?>(null) }
    val assignee = chosenAssignee?.takeIf { id -> id.isEmpty() || assignable?.data?.any { it.id == id } == true }
        ?: alert.assignee_admin_id.orEmpty()
    var disposition by remember { mutableStateOf("") }
    var chosenBreach by remember { mutableStateOf<String?>(null) }
    val breach = chosenBreach ?: alert.breach_assessment.orEmpty()
    var checks by remember { mutableStateOf(emptySet<String>()) }
    var actions by remember { mutableStateOf(emptySet<String>()) }
    var typedTicket by remember { mutableStateOf<String?>(null) }
    val ticket = typedTicket ?: alert.external_ref.orEmpty()
    var error by remember { mutableStateOf<String?>(null) }

    val badTicket = ticket.isNotEmpty() && !TICKET.matches(ticket)
    val clearedTicket = alert.external_ref != null && ticket.isEmpty()
    val blocked = badTicket || clearedTicket ||
        action !in OFFERED[alert.state].orEmpty() ||
        (closing && highStakes && disposition.isEmpty()) ||
        (breachRequired && breach.isEmpty()) ||
        (assignable != null && (assignable.data == null || assignable.error != null))

    ActionDialog(
        page, ACTION_TITLE.name(action), ACTION_BUTTON.name(action), onDismiss, enabled = !blocked, error = error,
        onConfirm = {
            error = null
            val body = if (action == "reopen") {
                SecopsAlertTransitionRequest(action)
            } else {
                SecopsAlertTransitionRequest(
                    action,
                    assignee_admin_id = assignee.ifEmpty { null }.takeIf { assigning },
                    disposition = disposition.ifEmpty { null },
                    breach_assessment = breach.ifEmpty { null }.takeIf { closing },
                    checks_performed = (alert.checks_performed + checks).distinct(),
                    actions_taken = (alert.actions_taken + actions).distinct(),
                    external_ref = ticket.ifEmpty { null },
                )
            }
            // A refusal can mean that the alert changed, so it is read again behind this form.
            page.act("Couldn't change the alert.", { error = it; onStale(); assignable?.reload() }) {
                val done = if (confirmAs == null) {
                    page.api.transitionAlert(alert.id, body, null)
                } else {
                    page.stepUp.confirm("security_response", alert.id, confirmAs) {
                        page.api.transitionAlert(alert.id, body, it)
                    } ?: return@act
                }
                onDone(done)
            }
        },
    ) {
        if (action == "reopen") Text("This alert goes back to the open queue.")
        assignable?.let { load ->
            Loaded(load, "Couldn't load who can be assigned.") { all ->
                // The console refuses to hand an operator an alert about them.
                val offered = all.filter { alert.entity_type != "operator" || it.id != alert.entity_key }
                // Someone who can't be assigned any more still holds the alert until it is reassigned.
                val holder = alert.assignee_admin_id?.takeIf { id -> offered.none { it.id == id } }
                val options = listOf("" to "Unassigned") +
                    listOfNotNull(holder?.let { id -> id to (names.firstOrNull { it.id == id }?.display_name ?: "Current assignee") }) +
                    offered.map { it.id to it.display_name }
                Choice("Assign to", options, assignee) { chosenAssignee = it }
            }
        }
        if (closing) {
            val none = "" to if (highStakes) "Choose a disposition" else "None"
            Choice("Disposition", listOf(none) + DISPOSITION_LABEL.toList(), disposition) { disposition = it }
            val noBreach = listOf("" to if (breachRequired) "Choose an assessment" else "None").takeIf { alert.breach_assessment == null }
            Choice("Breach assessment", noBreach.orEmpty() + BREACH_LABEL.toList(), breach) { chosenBreach = it }
            if (breach == "suspected" || breach == "confirmed") {
                WriteError(
                    alert.breach_deadline_at?.let { "The 72-hour deadline ends at ${stamp(it)}." }
                        ?: "Closing starts the 72-hour countdown from the first moment of awareness.",
                )
            }
        }
        if (action != "reopen") {
            CheckGroup("Checks performed", CHECK_LABEL, alert.checks_performed, checks) { checks = it }
            CheckGroup("Actions taken", ACTION_LABEL, alert.actions_taken, actions) { actions = it }
            if (alert.checks_performed.size + alert.actions_taken.size > 0) {
                MutedText("Recorded checks and actions stay on this alert.")
            }
            DossierTextField(ticket, "Ticket reference", { typedTicket = it })
            if (badTicket) WriteError("Use a ticket ID like SEC-1234.")
            if (clearedTicket) WriteError("A recorded ticket can be replaced, not removed.")
        }
    }
}

/** What was recorded before stays ticked: the console only ever adds to it. */
@Composable
private fun CheckGroup(
    title: String,
    labels: Map<String, String>,
    recorded: List<String>,
    added: Set<String>,
    onChange: (Set<String>) -> Unit,
) {
    Text(title, style = MaterialTheme.typography.titleSmall)
    labels.forEach { (key, label) ->
        CheckRow(label, key in recorded || key in added, enabled = key !in recorded) {
            onChange(if (it) added + key else added - key)
        }
    }
}
