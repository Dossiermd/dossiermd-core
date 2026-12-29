package com.dossiermd.operator

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowDropDown
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.SnackbarDuration
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.Stable
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.SectionCard
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.DropdownMenu
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.Tone
import java.time.Instant
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.time.format.FormatStyle
import java.util.Locale
import kotlin.coroutines.cancellation.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/** One entry of the console's menu. [minRole] hides it from operators below that role. */
class ConsolePage(
    val route: String,
    val label: String,
    val icon: ImageVector,
    val minRole: String? = null,
    val content: @Composable (PageScope) -> Unit,
)

/** TWIN: admin/src/components/AdminShell.tsx `ROLE_RANK`. */
private val ROLE_RANK = mapOf("support" to 0, "admin" to 1, "super_admin" to 2)

internal fun roleAtLeast(role: String, needed: String) = (ROLE_RANK[role] ?: 0) >= ROLE_RANK.getValue(needed)

/** What a page works with: the console, who is signed in, and how to change something. */
@Stable
class PageScope(
    val console: Console,
    val account: AdminAccountOut,
    val stepUp: StepUp,
    private val snackbar: SnackbarHostState,
    private val scope: CoroutineScope,
    /** Ends the session here, with a [note] for the lock screen. */
    val lock: (note: String) -> Unit,
) {
    val api get() = console.api

    /** A change is on its way; one goes out at a time. */
    var busy by mutableStateOf(false)
        private set

    fun atLeast(role: String) = roleAtLeast(account.role, role)

    fun say(text: String) {
        scope.launch {
            snackbar.currentSnackbarData?.dismiss()
            snackbar.showSnackbar(text, withDismissAction = true, duration = SnackbarDuration.Long)
        }
    }

    /** Runs a change. It outlives the page, so its result is said even after the operator moves on.
     *  [refused] is for a form that stays open and shows what went wrong itself; [fallback] is for an answer that gives no reason. */
    fun act(fallback: String, refused: (String) -> Unit = ::say, change: suspend () -> Unit) {
        if (busy) return
        busy = true
        scope.launch {
            try {
                change()
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                refused(errorMessage(e, fallback))
            } finally {
                busy = false
            }
        }
    }
}

/** Counts the taps on Refresh, which asks again for everything on screen. */
internal val LocalRefresh = compositionLocalOf { 0 }

/** What a page asked the console for. The last [data] stays on screen while the same question is asked again. */
@Stable
class Load<T> {
    var data by mutableStateOf<T?>(null)
        internal set
    var error by mutableStateOf<String?>(null)
        internal set
    var loading by mutableStateOf(true)
        internal set
    internal var round by mutableIntStateOf(0)

    fun reload() { round++ }
}

/** Asks at once and at each [Load.reload] or Refresh. Another [key] is another question, so it starts empty.
 *  Refresh leaves out a read that is not [refreshed], because the console records each one. */
@Composable
internal fun <T> rememberLoad(key: Any? = null, refreshed: Boolean = true, request: suspend () -> T): Load<T> {
    val load = remember(key) { Load<T>() }
    val latest by rememberUpdatedState(request)
    LaunchedEffect(load, load.round, if (refreshed) LocalRefresh.current else 0) {
        load.loading = true
        try {
            load.data = latest()
            load.error = null
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            load.error = errorMessage(e, "Couldn't load this.")
        }
        load.loading = false
    }
    return load
}

@Composable
internal fun PageBody(intro: String? = null, content: @Composable ColumnScope.() -> Unit) = Column(
    Modifier.verticalScroll(rememberScrollState()).imePadding().padding(16.dp),
    verticalArrangement = Arrangement.spacedBy(12.dp),
) {
    intro?.let { MutedText(it) }
    content()
}

/** [content] once there is an answer, with a failure or the wait above it. */
@Composable
internal fun <T : Any> Loaded(load: Load<T>, failure: String, content: @Composable (T) -> Unit) {
    WriteError(load.error?.let { "$failure $it" })
    val data = load.data
    if (data != null) content(data) else if (load.loading) CenteredLoader()
}

/** One item of a list in a card: a name, its tags, details, and its actions below. */
@Composable
internal fun Item(
    title: String,
    tags: List<Pair<String, Tone>> = emptyList(),
    details: List<String?> = emptyList(),
    onClick: (() -> Unit)? = null,
    actions: (@Composable () -> Unit)? = null,
) = Column(
    Modifier.fillMaxWidth().let { if (onClick == null) it else it.clickable(onClick = onClick) }.padding(vertical = 4.dp),
    verticalArrangement = Arrangement.spacedBy(6.dp),
) {
    Text(title, style = MaterialTheme.typography.titleSmall)
    if (tags.isNotEmpty()) Tags(tags)
    details.filterNotNull().forEach { MutedText(it) }
    actions?.let { FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) { it() } }
}

/** A titled card with one [row] for each of [rows], or [empty]. */
@Composable
internal fun <T> ListCard(title: String?, rows: List<T>, empty: String, row: @Composable (T) -> Unit) = SectionCard(title) {
    if (rows.isEmpty()) MutedText(empty)
    rows.forEachIndexed { index, item ->
        if (index > 0) HorizontalDivider()
        row(item)
    }
}

@Composable
internal fun Tags(tags: List<Pair<String, Tone>>) = FlowRow(
    horizontalArrangement = Arrangement.spacedBy(6.dp),
    verticalArrangement = Arrangement.spacedBy(6.dp),
) { tags.forEach { (text, tone) -> StatusTag(text, tone) } }

/** A name with its value, on one line where both fit. A [tone] marks a value that needs attention. */
@Composable
internal fun Fact(label: String, value: String, tone: Tone? = null) = FlowRow(
    Modifier.fillMaxWidth(),
    horizontalArrangement = Arrangement.SpaceBetween,
) {
    MutedText(label)
    if (tone == null) Text(value, style = MaterialTheme.typography.bodyMedium) else StatusTag(value, tone)
}

/** One of several things that can all be true. */
@Composable
internal fun CheckRow(label: String, checked: Boolean, enabled: Boolean = true, onChange: (Boolean) -> Unit) = Row(
    Modifier.fillMaxWidth().toggleable(checked, enabled = enabled, role = Role.Checkbox, onValueChange = onChange)
        .padding(vertical = 6.dp),
    horizontalArrangement = Arrangement.spacedBy(12.dp),
    verticalAlignment = Alignment.CenterVertically,
) {
    Checkbox(checked, onCheckedChange = null, enabled = enabled)
    Text(label)
}

/** Picks one of [options], each a value with its name. */
@Composable
internal fun Choice(label: String, options: List<Pair<String, String>>, value: String, enabled: Boolean = true, onChange: (String) -> Unit) {
    var open by remember { mutableStateOf(false) }
    val chosen = options.firstOrNull { it.first == value }?.second ?: value
    Column {
        OutlinedButton(onClick = { open = true }, enabled = enabled) {
            Text("$label: $chosen", Modifier.weight(1f, fill = false))
            Icon(Icons.Filled.ArrowDropDown, null)
        }
        DropdownMenu(open, { open = false }) {
            options.forEach { (option, name) ->
                DropdownMenuItem(text = { Text(name) }, onClick = { open = false; onChange(option) })
            }
        }
    }
}

/** The filters above a list, side by side where they fit. */
@Composable
internal fun Choices(content: @Composable () -> Unit) =
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) { content() }

/** Moves through a list that the console answers in pages. [next] is null on the last one. */
@Composable
internal fun Pager(offset: Int, size: Int, next: Int?, back: String, forward: String, onMove: (Int) -> Unit) {
    if (offset == 0 && next == null) return
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
        OutlinedButton(onClick = { onMove(maxOf(0, offset - size)) }, enabled = offset > 0) { Text(back) }
        OutlinedButton(onClick = { next?.let(onMove) }, enabled = next != null) { Text(forward) }
    }
}

/** A form for one change. It stays open while the change is on its way, so its answer has a place. */
@Composable
internal fun ActionDialog(
    page: PageScope,
    title: String,
    confirm: String,
    onDismiss: () -> Unit,
    onConfirm: () -> Unit,
    enabled: Boolean = true,
    destructive: Boolean = false,
    error: String? = null,
    content: @Composable ColumnScope.() -> Unit,
) = FormDialog(
    onDismissRequest = { if (!page.busy) onDismiss() },
    title = { Text(title) },
    text = {
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            DialogColumn(Modifier.weight(1f, fill = false), content)
            // Outside the part that scrolls, so a refusal is never out of sight.
            WriteError(error)
        }
    },
    confirmButton = {
        Button(
            onClick = onConfirm,
            enabled = enabled && !page.busy,
            colors = if (destructive) dangerColors() else ButtonDefaults.buttonColors(),
        ) { Text(confirm) }
    },
    dismissButton = { OutlinedButton(onClick = onDismiss, enabled = !page.busy) { Text("Cancel") } },
)

/** What a change did, until the operator has read it. */
@Composable
internal fun ResultDialog(title: String, onDone: () -> Unit, content: @Composable ColumnScope.() -> Unit) = FormDialog(
    onDismissRequest = onDone,
    title = { Text(title) },
    text = { DialogColumn(content = content) },
    confirmButton = { Button(onClick = onDone) { Text("Done") } },
)

@Composable
private fun DialogColumn(modifier: Modifier = Modifier, content: @Composable ColumnScope.() -> Unit) = Column(
    modifier.verticalScroll(rememberScrollState()),
    verticalArrangement = Arrangement.spacedBy(12.dp),
    content = content,
)

@Composable
internal fun dangerColors() = ButtonDefaults.buttonColors(
    containerColor = MaterialTheme.colorScheme.errorContainer,
    contentColor = MaterialTheme.colorScheme.onErrorContainer,
)

/** In the phone's own zone and format, as the web console uses the browser's. */
internal fun formatDateTime(iso: String?): String = runCatching {
    OffsetDateTime.parse(iso).atZoneSameInstant(ZoneId.systemDefault())
        .format(DateTimeFormatter.ofLocalizedDateTime(FormatStyle.MEDIUM, FormatStyle.SHORT))
}.getOrDefault("—")

/** An instant for an incident: in UTC, as logs have it, and in the phone's zone. */
internal fun stamp(iso: String): String = runCatching {
    val utc = OffsetDateTime.parse(iso).atZoneSameInstant(ZoneOffset.UTC).format(DateTimeFormatter.ofPattern("uuuu-MM-dd HH:mm:ss", Locale.ROOT))
    "$utc UTC (${formatDateTime(iso)})"
}.getOrDefault("Time unavailable")

internal fun isPast(iso: String): Boolean = OffsetDateTime.parse(iso).toInstant() <= Instant.now()

@Composable
internal fun CenteredLoader() {
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) { CircularProgressIndicator() }
}
