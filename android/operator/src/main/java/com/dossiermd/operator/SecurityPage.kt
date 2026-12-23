package com.dossiermd.operator

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.PrimaryScrollableTabRow
import androidx.compose.material3.Tab
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.CenteredLoader
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.SectionCard
import com.dossiermd.ui.theme.Tone
import kotlin.coroutines.cancellation.CancellationException

private const val HOURS = 24
private val TABS = listOf("Overview", "Alerts", "Activity", "Detection", "Response")

/** TWIN: admin/src/pages/SecurityPage.tsx and the tabs under admin/src/pages/security/. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun SecurityPage(page: PageScope) {
    var chosen by remember { mutableStateOf<String?>(null) }
    var alertId by remember { mutableStateOf<String?>(null) }
    var found by remember { mutableStateOf<SecopsEntityOut?>(null) }
    var asking by remember { mutableStateOf(false) }
    val filters = remember { AlertFilters() }
    // The first tab follows what is open. A failed read is no all-clear, so it opens the alerts too.
    LaunchedEffect(Unit) {
        chosen = try {
            if (page.api.alerts(state = "open", limit = 1).items.isEmpty()) "Overview" else "Alerts"
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            "Alerts"
        }
    }
    val tab = chosen ?: return CenteredLoader()

    alertId?.let {
        Detail("Back to security", { alertId = null }) { AlertDetail(page, it) }
        return
    }
    found?.let {
        Detail("Back to security", { found = null }) { FoundEntity(page, it) }
        return
    }
    val extras = LocalExtension.current.securityTabs
    val counts = extras.map { extra -> key(extra.label) { rememberLoad { extra.count?.invoke(page) ?: 0 } } }
    Column {
        PrimaryScrollableTabRow((TABS + extras.map { it.label }).indexOf(tab), edgePadding = 8.dp) {
            TABS.forEach { Tab(it == tab, { chosen = it }, text = { Text(it) }) }
            extras.forEachIndexed { index, extra ->
                val count = counts[index].data?.takeIf { it > 0 }
                Tab(extra.label == tab, { chosen = extra.label }, text = {
                    Text(if (count == null) extra.label else "${extra.label} ($count)")
                })
            }
        }
        val show = { id: String -> alertId = id }
        val lookUp = { asking = true }
        val extra = extras.indexOfFirst { it.label == tab }
        key(tab) {
            if (extra >= 0) extras[extra].content(page) { counts.forEach { it.reload() } } else PageBody {
                when (tab) {
                    "Overview" -> Overview(page, show)
                    "Alerts" -> Alerts(page, filters, show, lookUp)
                    "Activity" -> Activity(page)
                    "Detection" -> Detection(page)
                    else -> Response(page, lookUp)
                }
            }
        }
    }
    if (asking) LookUpDialog(page, { asking = false }) { asking = false; found = it }
}

/** One thing opened from a tab, in the tab's place. */
@Composable
private fun Detail(back: String, onBack: () -> Unit, content: @Composable () -> Unit) {
    BackHandler(onBack = onBack)
    PageBody {
        OutlinedButton(onClick = onBack) { Text(back) }
        content()
    }
}

@Composable
private fun Overview(page: PageScope, onOpen: (String) -> Unit) {
    val posture = rememberLoad { page.api.securityPosture() }
    Loaded(rememberLoad { page.api.securityOverview(HOURS) }, "Couldn't load the overview.") { view ->
        val counts = view.open_by_severity
        val open = counts.critical + counts.high + counts.medium + counts.low
        val off = view.sensors.isNotEmpty() && view.sensors.all { it.state == "off" }
        MutedText("As of ${stamp(view.generated_at)}")
        ListCard(
            "Needs attention",
            view.attention,
            if (off) "No live alerts open, because monitoring is off." else "No live alerts open.",
        ) { AlertRow(it, onOpen = onOpen) }
        if (open > view.attention.size) MutedText("Showing the first ${view.attention.size} of $open.")
        SectionCard("Open by severity") {
            Fact("Critical", "${counts.critical}")
            Fact("High", "${counts.high}")
            Fact("Medium", "${counts.medium}")
            Fact("Low", "${counts.low}")
            MutedText(
                "Shadow fires in the last 24 hours: at least ${view.shadow_fires_24h}. " +
                    "Shadow rules are counted here and never raised.",
            )
        }
        SectionCard("Signals per hour") {
            TrendChart("Account", view.trends) { it.account }
            TrendChart("Data", view.trends) { it.data }
            TrendChart("Operator", view.trends) { it.operator }
            TrendChart("Platform", view.trends) { it.platform }
        }
        MutedText(sensorHeadline(view.sensors, off))
        val rest = view.sensors.filterNot { off || it.state == "live" }
        if (rest.isNotEmpty()) Sensors(rest)
        MutedText("Failing posture checks: ${view.posture_failures}")
    }
    Loaded(posture, "Couldn't load the posture checks.") { answer ->
        ListCard("Posture checks", answer.checks, "No posture checks reported.") {
            Item(it.label, listOf(POSTURE_LABEL.name(it.status) to postureTone(it.status)), listOf(it.detail))
        }
    }
}

internal fun sensorHeadline(sensors: List<SecopsSensorOut>, off: Boolean) = when {
    sensors.isEmpty() -> "No sensor readings."
    off -> "Security monitoring is off here."
    else -> "${sensors.count { it.state == "live" }} of ${sensors.size} sensors live."
}

@Composable
private fun Sensors(sensors: List<SecopsSensorOut>) =
    ListCard("Sensors", sensors, "No sensor readings.") {
        Item(
            it.label,
            listOf(SENSOR_LABEL.name(it.state) to sensorTone(it.state)),
            listOf(it.since?.let { since -> "Since ${stamp(since)}" }, "Can't see: ${it.cannot_see}"),
        )
    }

/** One bar for each hour. The y axis runs from 0 to the peak. */
@Composable
private fun TrendChart(label: String, points: List<SecopsTrendPoint>, value: (SecopsTrendPoint) -> Int) {
    val values = points.map(value)
    val peak = values.maxOrNull() ?: return
    val bar = MaterialTheme.colorScheme.primary
    val axis = MaterialTheme.colorScheme.outlineVariant
    fun hour(point: SecopsTrendPoint) = stamp(point.bucket).substring(11, 16)
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(label, style = MaterialTheme.typography.titleSmall)
        MutedText("Signals, from 0 to $peak")
        Canvas(
            Modifier.fillMaxWidth().height(72.dp).semantics {
                contentDescription =
                    "$label signals per hour over the last $HOURS hours: ${values.sum()} in total, peak $peak."
            },
        ) {
            val step = size.width / values.size
            values.forEachIndexed { index, count ->
                val height = if (peak == 0) 0f else size.height * count / peak
                drawRect(bar, Offset(index * step + 1.dp.toPx(), size.height - height), Size(step - 2.dp.toPx(), height))
            }
            drawLine(axis, Offset(0f, size.height), Offset(size.width, size.height), 1.dp.toPx())
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            MutedText(hour(points.first()))
            MutedText("Hour (UTC)")
            MutedText(hour(points.last()))
        }
    }
}

private const val EVENTS = 50
private val WINDOWS = listOf(
    "1" to "Last hour",
    "6" to "Last 6 hours",
    "24" to "Last 24 hours",
    "72" to "Last 3 days",
    "168" to "Last 7 days",
)
private val ALL = "" to "All"

private fun options(words: List<String>) = listOf(ALL) + words.map { it to it }

@Composable
private fun Activity(page: PageScope) {
    var window by remember { mutableStateOf("$HOURS") }
    var kind by remember { mutableStateOf("") }
    var category by remember { mutableStateOf("") }
    var route by remember { mutableStateOf("") }
    var offset by remember { mutableIntStateOf(0) }
    val health = rememberLoad { page.api.securityHealth() }
    val counts = rememberLoad(window) { page.api.securityActivity(window.toInt()) }
    val events = rememberLoad(listOf(window, kind, category, route, offset)) {
        page.api.securityEvents(
            window.toInt(), kind.ifEmpty { null }, category.ifEmpty { null }, route.ifEmpty { null }, EVENTS, offset,
        )
    }

    Choice("Window", WINDOWS, window) { window = it; offset = 0 }
    if (health.data?.enabled == false) Text("Security monitoring is off here, so these counts are empty, not quiet.")
    Loaded(counts, "Couldn't load the activity counts.") { ActivityCounts(it) }
    Text("Events", style = MaterialTheme.typography.titleMedium)
    Choices {
        Choice("Kind", options(EVENT_KINDS), kind) { kind = it; offset = 0 }
        Choice("Category", options(listOf("account", "data", "operator", "platform")), category) { category = it; offset = 0 }
        Choice("Route", listOf(ALL) + ROUTE_LABEL.toList(), route) { route = it; offset = 0 }
    }
    Loaded(events, "Couldn't load the events.") { answer ->
        ListCard(null, answer.items, "No events match these filters.") { event ->
            Item(event.kind, details = eventDetails(event) + "Hour from ${stamp(event.bucket)}")
        }
        Pager(offset, EVENTS, answer.next_offset, "Newer", "Older") { offset = it }
    }
}

internal fun eventDetails(event: SecopsEventOut) = listOfNotNull(
    "${event.count} × ${event.category}",
    event.route_class?.let { "Route: ${ROUTE_LABEL.name(it)}" },
    event.threat_tag?.let { "Threat tag: $it" },
    event.attrs.entries.joinToString { (name, value) -> "$name=${value.asString}" }.ifEmpty { null },
    "Last seen ${stamp(event.last_seen_at)}",
)

@Composable
private fun ActivityCounts(counts: SecopsActivityOut) {
    SectionCard("Account signals") {
        Fact("Successful sign-ins", "${counts.logins_ok}")
        MutedText("Includes a person's first session after signing up.")
        Fact("Failed sign-ins", "${counts.logins_failed}")
        Fact("Sign-ins on a new device", "${counts.new_device_logins}")
        Fact("Failed passkey sign-ins", "${counts.passkey_failed}")
        Fact("Failed two-factor codes", "${counts.twofa_failed}")
        Fact("Password resets requested", "${counts.resets_requested}")
        Fact("Password resets completed", "${counts.resets_completed}")
        Fact("Session network changes", "${counts.network_changes}")
        Fact("Invalid API tokens", "${counts.pat_invalid}")
    }
    SectionCard("Data signals") {
        Fact("Refused family access", "${counts.foreign_family_refusals}")
        Fact("Shared-link probes", "${counts.link_probes}")
        Fact("Bulk downloads", "${counts.bulk_downloads}")
        Fact("API tokens refused a scope", "${counts.pat_denied}")
        Fact("API tokens rate limited", "${counts.pat_limited}")
    }
    SectionCard("Platform signals") {
        Fact("Rejected session tokens", "${counts.token_invalid}")
        Fact("Forged webhooks", "${counts.webhook_forged}")
        Fact("Tor exit connections", "${counts.tor_exit_seen}")
    }
    Breakdown("Rate limits tripped by route", counts.rate_limited_by_route, ROUTE_LABEL)
    Breakdown("Probes by class", counts.probes_by_class, PROBE_LABEL)
}

@Composable
private fun Breakdown(title: String, counts: Map<String, Int>, labels: Map<String, String>) =
    ListCard(title, counts.entries.sortedByDescending { it.value }, "None in this window.") {
        Fact(labels.name(it.key), "${it.value}")
    }

@Composable
private fun Detection(page: PageScope) {
    val rules = rememberLoad { page.api.rules() }
    val sensors = rememberLoad { page.api.sensors() }
    var muting by remember { mutableStateOf<SecopsRuleOut?>(null) }

    Loaded(rules, "Couldn't load the rules.") { answer ->
        ListCard("Rules", answer.items, "No rules reported.") { rule ->
            Rule(page, rule, onMute = { muting = rule }) { mute ->
                page.act("Couldn't end the mute.", { page.say(it); rules.reload() }) {
                    val what = "end the mute on ${rule.title}: ${muteScope(mute)}"
                    page.stepUp.confirm("security_response", mute.id, what) { page.api.endMute(mute.id, it) } ?: return@act
                    page.say("Mute ended.")
                    rules.reload()
                }
            }
        }
        MutedText("Technique ids follow MITRE ATT&CK ${answer.attack_version}.")
        if (answer.items.any { rule -> rule.mutes.any { !it.enforced } }) {
            MutedText(
                "A mute marked Not enforced silences nothing, because its signature no longer verifies. " +
                    "That usually follows a secret rotation.",
            )
        }
    }
    Loaded(sensors, "Couldn't load the threat feeds and sensors.") { answer ->
        ListCard("Threat feeds", answer.feeds, "No threat feeds reported.") { feed ->
            Item(
                FEED_LABEL.name(feed.id),
                listOf(if (feed.enabled) "On" to Tone.SAGE else "Off" to Tone.MUTED),
                listOf(
                    "Last fetched: ${feed.fetched_at?.let(::stamp) ?: "Never"}",
                    "${feed.count} entries · Licence: ${feed.licence}",
                ),
            )
        }
        Sensors(answer.items)
    }
    muting?.let { rule -> MuteDialog(page, rule, { muting = null }, rules::reload) }
}

@Composable
private fun Rule(page: PageScope, rule: SecopsRuleOut, onMute: () -> Unit, onEnd: (SecopsMuteOut) -> Unit) {
    val isSuper = page.atLeast("super_admin")
    val measure = "${rule.threshold} in ${windowLabel(rule.window_seconds)}"
    Item(
        rule.title,
        listOf(
            SEVERITY_LABEL.name(rule.severity) to severityTone(rule.severity),
            if (rule.mode == "shadow") "Shadow" to Tone.TEAL else "Live" to Tone.SAGE,
        ),
        listOf(
            "Threshold: ${if (rule.shape == "custom") "Custom: $measure" else measure}",
            "ATT&CK ${rule.attack_id} · at least ${rule.fires_30d} fires in 30 days",
            rule.last_failure_at?.let { "Last failed ${stamp(it)}" },
            "Can't be muted".takeIf { rule.unmutable },
        ),
    ) {
        if (isSuper && !rule.unmutable) {
            OutlinedButton(
                onClick = onMute,
                enabled = !page.busy,
                modifier = Modifier.semantics { contentDescription = "Mute ${rule.title}" },
            ) { Text("Mute") }
        }
    }
    rule.mutes.forEach { mute ->
        Item(
            "Muted: ${muteScope(mute)}",
            if (mute.enforced) emptyList() else listOf("Not enforced" to Tone.OCHRE),
            listOf(MUTE_REASON_LABEL.name(mute.reason), "Until ${stamp(mute.expires_at)}"),
        ) {
            if (isSuper) {
                OutlinedButton(
                    onClick = { onEnd(mute) },
                    enabled = !page.busy,
                    modifier = Modifier.semantics { contentDescription = "End mute on ${rule.title}: ${muteScope(mute)}" },
                ) { Text("End mute") }
            }
        }
    }
}

/** The short form an alert shows for what it names. TWIN: `muteScope` in admin/src/pages/security/DetectionTab.tsx. */
internal fun muteScope(mute: SecopsMuteOut): String {
    val type = mute.entity_type ?: return "Whole rule"
    val key = mute.entity_key ?: return "Whole rule"
    val label = MUTE_SCOPE_LABEL.name(type)
    if (type == "instance") return if (key == "instance") label else "Namespace $key"
    return "$label ${if (type == "network" || type == "coarse") "net-" else ""}${key.take(8)}"
}

@Composable
private fun Response(page: PageScope, onLookUp: () -> Unit) {
    val view = rememberLoad { page.api.blocks() }
    OutlinedButton(onClick = onLookUp) { Text("Look up account or network") }
    Loaded(view, "Couldn't load the active blocks.") { answer ->
        ListCard("Active blocks", answer.items, "No active blocks.") { block ->
            Item(
                block.label,
                listOf(if (block.enforced) "Enforced" to Tone.SAGE else "Not enforced" to Tone.OCHRE),
                listOf(
                    LEVEL_LABEL.name(block.level),
                    "Blocked at ${stamp(block.created_at)}",
                    "Expires ${stamp(block.expires_at)}",
                ),
            ) {
                OutlinedButton(
                    enabled = !page.busy,
                    modifier = Modifier.semantics { contentDescription = "Lift block on ${block.label}" },
                    onClick = {
                        page.act("Couldn't lift the block.", { page.say(it); view.reload() }) {
                            page.stepUp.confirm("security_response", block.id, "lift this block") {
                                page.api.liftBlock(block.id, it)
                            } ?: return@act
                            page.say("Block lifted. A tab that was already refused can take up to about 75 seconds to recover.")
                            view.reload()
                        }
                    },
                ) { Text("Lift") }
            }
        }
        if (answer.items.any { !it.enforced }) {
            MutedText(
                "A block marked Not enforced refuses nobody. Either monitoring is off here, or its signature " +
                    "no longer verifies, which usually follows a secret rotation.",
            )
        }
        MutedText(
            "On an install that can't verify client addresses, a block refuses nobody, whatever its state says " +
                "here. Check the client identity posture.",
        )
        ListCard("Response history", answer.history, "No responses recorded.") {
            Item(HISTORY_LABEL.name(it.action), details = listOf(stamp(it.at), it.reason, it.resource?.let { id -> "Record $id" }))
        }
    }
}
