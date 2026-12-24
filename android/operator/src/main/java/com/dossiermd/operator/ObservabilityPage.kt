package com.dossiermd.operator

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Dns
import androidx.compose.material.icons.outlined.Layers
import androidx.compose.material.icons.outlined.SmartToy
import androidx.compose.material.icons.outlined.Storage
import androidx.compose.material.icons.outlined.Timer
import androidx.compose.material.icons.outlined.WarningAmber
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.SectionCard
import com.dossiermd.ui.StatCard
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.FormatStyle
import java.util.Locale

/** The worker writes its figures each minute; older than this, it may be down. */
private const val WORKER_STALE_S = 180

private fun num(value: Double) = String.format(Locale.US, "%,.0f", value)
private fun percent(share: Double, digits: Int) = String.format(Locale.US, "%.${digits}f%%", share * 100)
private fun bytes(value: Double) = formatBytes(value.toLong())

/** TWIN: `fmtAge` in admin/src/pages/ObservabilityPage.tsx. */
internal fun formatAge(seconds: Double): String = when {
    seconds < 90 -> "${num(seconds)}s"
    seconds < 5400 -> "${num(seconds / 60)}m"
    else -> String.format(Locale.US, "%.1fh", seconds / 3600)
}

/** The rise of a counter from one snapshot to the next. A restart sets it back to zero, which is no fall. */
internal fun rises(counter: List<Double>): List<Double> = counter.zipWithNext { from, to -> maxOf(0.0, to - from) }

/** TWIN: admin/src/pages/ObservabilityPage.tsx, without its poll: here the operator taps Refresh. */
@Composable
internal fun ObservabilityPage(page: PageScope) = PageBody("Live metrics, database health, and history across the API + worker.") {
    val history = rememberLoad { page.api.observabilityHistory(hours = 24) }
    val growth = rememberLoad { page.api.observabilityGrowth(days = 30) }
    val usage = rememberLoad { page.api.apiUsage(days = 30) }
    Loaded(rememberLoad { page.api.observability() }, "Couldn't load metrics.") { Live(it) }
    Loaded(history, "Couldn't load the history.") { History(it) }
    Loaded(growth, "Couldn't load the growth.") { Growth(it) }
    Loaded(usage, "Couldn't load the API usage.") { ApiUsage(it) }
}

@Composable
private fun Stat(label: String, value: String, icon: ImageVector, hint: String?, tone: Tone = Tone.TEAL) =
    StatCard(label, value, icon, hint = hint, tone = tone)

@Composable
private fun Live(live: LiveObservability) {
    val http = live.http
    val stale = live.worker_age_s != null && live.worker_age_s > WORKER_STALE_S
    Stat("API requests", num(http.requests_total), Icons.Outlined.Dns, "uptime ${formatAge(live.uptime_s)}")
    Stat(
        "5xx error rate",
        percent(if (http.requests_total > 0) http.err_5xx / http.requests_total else 0.0, 2),
        Icons.Outlined.WarningAmber,
        "${num(http.err_5xx)} total",
        if (http.err_5xx > 0) Tone.CLAY else Tone.TEAL,
    )
    Stat("Latency p95", "${num(http.p95_ms)}ms", Icons.Outlined.Timer, "p99 ${num(http.p99_ms)}ms · avg ${num(http.avg_ms)}ms")
    with(live.assistant) {
        Stat(
            "Assistant fallback rate",
            percent(fallback_rate, 0),
            Icons.Outlined.SmartToy,
            "${num(fallback_total)}/${num(chat_total)} chats degraded",
            if (fallback_rate > 0.5) Tone.CLAY else if (fallback_rate > 0) Tone.OCHRE else Tone.TEAL,
        )
    }
    RecentErrors(live.recent_errors)
    SectionCard("Connection pools") {
        Pool("API pool", live.api_pool)
        if (live.worker_pool == null) MutedText("No worker snapshot yet (the worker writes one each minute).")
        else Pool("Worker pool", live.worker_pool)
    }
    Database(live.db)
    ListCard("Largest tables", live.db.top_tables, "No data.") {
        Item(it.name, details = listOf("${num(it.rows)} rows · ${bytes(it.bytes)}"))
    }
    ListCard("Slowest routes (by p95)", http.top_routes, "No traffic recorded yet.") {
        Item(
            it.route,
            details = listOf("p95 ${num(it.p95_ms)}ms · avg ${num(it.avg_ms)}ms · max ${num(it.max_ms)}ms", "${num(it.count)} requests"),
        )
    }
    with(live.redis) {
        Stat(
            "Queue depth",
            if (reachable) num(queue_depth) else "—",
            Icons.Outlined.Layers,
            if (reachable) "pending background jobs" else "Redis unreachable. The worker can't run.",
            // Briefly deferred jobs count too, so a few are normal; many mean the worker falls behind.
            if (!reachable || queue_depth >= 500) Tone.CLAY else if (queue_depth >= 50) Tone.OCHRE else Tone.TEAL,
        )
        if (reachable) {
            SectionCard("Redis") {
                Fact("Memory", bytes(used_memory_bytes))
                Fact("Peak memory", bytes(used_memory_peak_bytes))
                Fact("Clients", num(connected_clients))
            }
        }
    }
    Stat(
        "Worker snapshot",
        live.worker_age_s?.let { "${formatAge(it)} ago" } ?: "—",
        Icons.Outlined.Storage,
        if (stale) "stale: the worker may be down" else "written each minute",
        if (stale) Tone.CLAY else Tone.TEAL,
    )
    with(live.jobs) {
        ListCard("Worker jobs: ${num(total)} runs, ${num(failed)} failed", by_name.toList(), "No jobs run yet.") { (name, runs) ->
            val failures = failed_by_name[name] ?: 0.0
            Item(
                name,
                if (failures > 0) listOf("${num(failures)} failed" to Tone.CLAY) else emptyList(),
                listOf(listOfNotNull("${num(runs)} runs", durations_ms[name]?.let { "p95 ${num(it)}ms" }).joinToString(" · ")),
            )
        }
    }
}

@Composable
private fun Pool(label: String, pool: PoolStat) {
    val share = if (pool.capacity > 0) 1f * pool.in_use / pool.capacity else 0f
    val tone = if (share >= 0.9f) Tone.CLAY else if (share >= 0.7f) Tone.OCHRE else null
    Fact(label, "${pool.in_use} / ${pool.capacity} (${percent(1.0 * share, 0)})", tone)
    // The figure above says it.
    LinearProgressIndicator(
        progress = { share.coerceAtMost(1f) },
        modifier = Modifier.fillMaxWidth().clearAndSetSemantics {},
        color = tone?.let { toneColor(it) } ?: MaterialTheme.colorScheme.primary,
    )
}

@Composable
private fun Database(db: DatabaseHealth) = SectionCard("Database health") {
    @Composable
    fun figure(label: String, value: Double?, warn: Double? = null, bad: Double? = null, text: (Double) -> String = ::num) = Fact(
        label,
        value?.let(text) ?: "—",
        when {
            value == null -> null
            bad != null && value > bad -> Tone.CLAY
            warn != null && value > warn -> Tone.OCHRE
            else -> null
        },
    )
    figure("Connections", db.connections)
    figure("Idle in txn", db.idle_in_transaction, warn = 0.0)
    figure("Waiting on locks", db.waiting_locks, bad = 0.0)
    figure("Longest txn", db.longest_xact_s, warn = 60.0, bad = 300.0) { "${num(it)}s" }
    Fact("Cache hit", db.cache_hit_ratio?.let { percent(it, 1) } ?: "—", Tone.OCHRE.takeIf { (db.cache_hit_ratio ?: 1.0) < 0.99 })
    figure("DB size", db.db_size_bytes, text = ::bytes)
    // Transaction IDs run out at about 2.1 billion.
    figure("XID age", db.xid_age, warn = 1e9, bad = 15e8)
    figure("MXID age", db.mxid_age)
    if (db.connections_by_state.isNotEmpty()) Tags(db.connections_by_state.map { (state, count) -> "$state: ${num(count)}" to Tone.MUTED })
}

@Composable
private fun History(all: List<HistoryPoint>) {
    val points = all.filter { it.role == "api" }
    if (points.size < 2) {
        SectionCard("History (last 24h)") { MutedText("Collecting snapshots. Charts appear once a few minutes of history exist.") }
        return
    }
    val times = points.map { timeOfDay(it.captured_at) }
    val queue = points.map { it.queue_depth }
    val charts = listOfNotNull(
        Triple("Requests / interval", "Requests", rises(points.map { it.requests_total })),
        Triple("5xx / interval", "5xx errors", rises(points.map { it.errors_total })),
        Triple("Latency p95", "Latency (ms)", points.map { it.req_p95_ms }),
        Triple("API pool usage", "Pool usage (%)", points.map { if (it.pool_capacity > 0) it.pool_in_use / it.pool_capacity * 100 else 0.0 }),
        Triple("DB connections", "Connections", points.map { it.connections }),
        Triple("Queue depth (backlog)", "Jobs", queue).takeIf { queue.any { it > 0 } },
    )
    charts.forEach { (title, yLabel, values) ->
        SectionCard("$title, last 24h") { LineChart(values, times.takeLast(values.size), "Time", yLabel) }
    }
}

@Composable
private fun Growth(growth: GrowthOut) = growth.series.forEach { (key, days) ->
    SectionCard("New ${key.replace('_', ' ')}: ${num(days.sumOf { it.count })} in ${growth.days} days") {
        LineChart(days.map { it.count }, days.map { it.date }, "Date", "New per day")
    }
}

@Composable
private fun ApiUsage(usage: AdminApiUsageOut) = SectionCard("Public developer API (last 30 days)") {
    if (usage.active_tokens == 0 && usage.points.isEmpty()) {
        MutedText("No API keys minted yet. Usage appears here once users create keys and their tokens make requests.")
    } else {
        Fact("Active API keys", "${usage.active_tokens}")
        Fact("Requests", num(usage.points.sumOf { 1.0 * it.requests }))
        Fact("Errors", num(usage.points.sumOf { 1.0 * it.errors }))
        LineChart(usage.points.map { 1.0 * it.requests }, usage.points.map { it.day }, "Date", "Requests per day")
    }
}

private fun timeOfDay(iso: String): String = runCatching {
    OffsetDateTime.parse(iso).atZoneSameInstant(ZoneId.systemDefault()).format(DateTimeFormatter.ofLocalizedTime(FormatStyle.SHORT))
}.getOrDefault("—")

private fun tick(value: Double) = String.format(Locale.US, if (value % 1.0 == 0.0) "%,.0f" else "%,.1f", value)

/** TWIN: admin/src/components/LineChart.tsx. [labels] name the points; the first and the last are shown. */
@Composable
internal fun LineChart(values: List<Double>, labels: List<String>, xLabel: String, yLabel: String) {
    if (values.size < 2) {
        MutedText("Not enough data yet.")
        return
    }
    val high = maxOf(values.max(), 0.0)
    val low = minOf(values.min(), 0.0)
    val line = MaterialTheme.colorScheme.primary
    val axis = MaterialTheme.colorScheme.outlineVariant
    val summary = "Line chart of $yLabel by $xLabel, from ${labels.first()} to ${labels.last()}: " +
        "highest ${tick(values.max())}, latest ${tick(values.last())}"
    Column(
        Modifier.fillMaxWidth().clearAndSetSemantics { contentDescription = summary },
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        ChartText(yLabel)
        Row(Modifier.height(120.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Column(Modifier.fillMaxHeight(), Arrangement.SpaceBetween, Alignment.End) {
                ChartText(if (high > low) tick(high) else "")
                ChartText(tick(low))
            }
            Canvas(Modifier.weight(1f).fillMaxHeight()) {
                val span = (high - low).takeIf { it > 0 } ?: 1.0
                fun at(index: Int): Offset {
                    val rise = ((values[index] - low) / span).toFloat()
                    return Offset(size.width * index / (values.size - 1), size.height * (1 - rise))
                }
                drawLine(axis, Offset.Zero, Offset(0f, size.height), 1.dp.toPx())
                drawLine(axis, Offset(0f, size.height), Offset(size.width, size.height), 1.dp.toPx())
                val path = Path()
                values.indices.forEach { i -> at(i).let { if (i == 0) path.moveTo(it.x, it.y) else path.lineTo(it.x, it.y) } }
                drawPath(path, line, style = Stroke(1.5.dp.toPx()))
                drawCircle(line, 3.dp.toPx(), at(values.lastIndex))
            }
        }
        Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween) {
            ChartText(labels.first())
            ChartText(xLabel)
            ChartText(labels.last())
        }
    }
}

@Composable
private fun ChartText(text: String) =
    Text(text, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
