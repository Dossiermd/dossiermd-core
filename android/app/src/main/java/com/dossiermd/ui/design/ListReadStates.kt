package com.dossiermd.ui.design

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.CloudOff
import androidx.compose.material.icons.outlined.Inbox
import androidx.compose.ui.graphics.vector.ImageVector
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.displayZone
import com.dossiermd.ui.fmtTime
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneTint
import androidx.compose.runtime.*
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import com.dossiermd.ui.ReadFailure
import com.dossiermd.ui.readFailure
import com.dossiermd.ui.readFailureMessage
import com.dossiermd.ui.sanitizeRequestId
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.testTag
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import java.time.Instant
import retrofit2.HttpException

/** Real pending list geometry; decorative shapes never announce fake clinical data. */
internal data class ListReadSkeletonSection(
    val rows: Int = 3,
    val leading: Boolean = true,
    val trailing: Boolean = false,
)

/** On every skeleton: a screenshot waits until none is left. */
internal const val READ_LOADING_TAG = "read.loading"

@Composable
internal fun ListReadLoading(
    label: String,
    sections: List<ListReadSkeletonSection> = List(2) { ListReadSkeletonSection() },
) {
    Column(Modifier.fillMaxWidth().clearAndSetSemantics { contentDescription = label; testTag = READ_LOADING_TAG }, verticalArrangement = Arrangement.spacedBy(18.dp)) {
        sections.forEach { section ->
            Box(Modifier.width(120.dp).height(12.dp).background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(6.dp)))
            Card(Modifier.fillMaxWidth(), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(20.dp)) {
                    repeat(section.rows) {
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(16.dp), verticalAlignment = Alignment.CenterVertically) {
                            if (section.leading) {
                                Box(Modifier.size(34.dp).background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(10.dp)))
                            }
                            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                Box(Modifier.fillMaxWidth(.8f).height(14.dp).background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(6.dp)))
                                Box(Modifier.fillMaxWidth(.55f).height(10.dp).background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(6.dp)))
                            }
                            if (section.trailing) {
                                Box(Modifier.width(56.dp).height(20.dp).background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(10.dp)))
                            }
                        }
                    }
                }
            }
        }
    }
}

/** One section, or a page of one list, that is still being read. */
@Composable
internal fun SectionLoading(label: String = "Loading") =
    ListReadLoading(label, sections = listOf(ListReadSkeletonSection(rows = 3, leading = false)))

/**
 * The one empty-read archetype: a muted 52dp tile, a serif title, an optional sentence, and up to
 * two full-width actions.
 *
 * It exists because "nothing here yet" was three different components — this archetype hand-rolled
 * in Measurements and Documents, `Common.kt`'s smaller primary-tinted [com.dossiermd.ui.EmptyState],
 * and a bare muted sentence — so the same moment looked like a different product depending on which
 * screen you reached it from. This is the drawn one, and it is built on [CentredState] so it centres
 * in whatever height its screen gives it and packs to its content inside a card.
 *
 * [primary] is the one thing to do next; [secondary] is the alternative, never a third action.
 */
@Composable
internal fun ListReadEmpty(
    title: String,
    body: String? = null,
    primary: Pair<String, () -> Unit>? = null,
    secondary: Pair<String, () -> Unit>? = null,
    icon: ImageVector = Icons.Outlined.Inbox,
    modifier: Modifier = Modifier,
) {
    CentredState(modifier) {
        Box(Modifier.size(52.dp).background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(16.dp)), contentAlignment = Alignment.Center) {
            Icon(icon, contentDescription = null, tint = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.size(26.dp))
        }
        Spacer(Modifier.height(16.dp))
        Text(title, style = MaterialTheme.typography.headlineSmall, textAlign = TextAlign.Center)
        if (body != null) {
            Spacer(Modifier.height(8.dp))
            Text(body, color = MaterialTheme.colorScheme.onSurfaceVariant, textAlign = TextAlign.Center)
        }
        if (primary != null) {
            Spacer(Modifier.height(18.dp))
            Button(onClick = primary.second, modifier = Modifier.fillMaxWidth().heightIn(min = 44.dp)) { Text(primary.first) }
        }
        if (secondary != null) {
            Spacer(Modifier.height(8.dp))
            OutlinedButton(onClick = secondary.second, modifier = Modifier.fillMaxWidth().heightIn(min = 44.dp)) { Text(secondary.first) }
        }
    }
}

/**
 * Whole-screen read failure: what failed, that nothing was lost, one "Try again", and the demoted
 * diagnostic.
 *
 * [onRetry] is nullable only so the shared [com.dossiermd.ui.ListState] default can still say what
 * happened on a screen that has not yet threaded a retry through. Pass one wherever you can — an
 * error a person cannot act on is a dead end, and a button that does nothing is worse than none.
 *
 * "Try again" calls [OfflineState.retry] first so the re-read actually reaches the network: while
 * the app is known-offline, `KnownOfflineApi` fails every call before it leaves the app and
 * `OfflineFallbackApi` answers from the snapshot, so the retry could only ever reproduce the error
 * the user is looking at. It suspends that short-circuit for one round; it does NOT claim the app
 * is back online, so the banner, the offline wall and the recovery loop are untouched.
 */
@Composable
internal fun ListReadError(title: String, description: String, error: Throwable, attemptedAt: Long?, modifier: Modifier = Modifier, onRetry: (() -> Unit)? = null) {
    Column(modifier.fillMaxWidth().heightIn(min = 360.dp).padding(horizontal = 16.dp, vertical = 24.dp), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
        Box(Modifier.size(52.dp).background(toneTint(Tone.CLAY), RoundedCornerShape(16.dp)), contentAlignment = Alignment.Center) {
            Icon(Icons.Outlined.CloudOff, contentDescription = null, tint = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.size(26.dp))
        }
        Spacer(Modifier.height(16.dp))
        Text(title, style = MaterialTheme.typography.headlineSmall, textAlign = TextAlign.Center)
        Spacer(Modifier.height(8.dp))
        val diagnostic = listOfNotNull(
            (error as? HttpException)?.let { "HTTP ${it.code()}" },
            attemptedAt?.let { fmtTime(Instant.ofEpochMilli(it).atZone(displayZone()).toLocalTime()) },
        ).joinToString(" · ")
        SectionReadError(description, onRetry, failure = readFailure(error), retryLabel = "Try again",
            layout = ReadErrorLayout.PANEL, diagnostic = diagnostic)
    }
}

internal enum class ReadErrorLayout { SECTION, PANEL, BANNER }

/**
 * Inline read failure for ONE section of an otherwise honest page — the counterpart to
 * [ListReadError], which takes over a whole screen.
 *
 * A section whose read failed says so and offers the retry; it must NEVER fall through to its
 * empty copy, because "you have not recorded any" and "we could not read what you recorded" are
 * different answers and only one of them is safe to act on. Every screen re-reads while
 * known-offline now (a capture marks the app offline, so the next read fails), which is what
 * turned this from a theoretical distinction into a live one.
 *
 * **When the claim comes from more than one read, reach for [ReadFact] (`ReadFact.kt`) rather
 * than calling this directly.** This component renders a failure you have already identified; a
 * claim derived from two reads or six needs the failure to survive the derivation, which is what
 * `zipKnown`/`allKnown` are for. They render their failure branch through THIS component, so it
 * stays one vocabulary.
 */
@Composable
internal fun SectionReadError(
    description: String,
    onRetry: (() -> Unit)?,
    modifier: Modifier = Modifier,
    checking: Boolean = false,
    failure: ReadFailure? = null,
    succeededAt: Long? = null,
    includeReason: Boolean = false,
    retryLabel: String = if (includeReason && failure != null) "Retry" else "Try again",
    layout: ReadErrorLayout = ReadErrorLayout.SECTION,
    heading: String? = null,
    diagnostic: String? = null,
) {
    // Twins: web LoadError ↔ iOS PollReadError. Current copy is independent of repeat announcements.
    var explicit by remember { mutableStateOf(false) }
    var wasChecking by remember { mutableStateOf(false) }
    var revision by remember { mutableIntStateOf(0) }
    // A designed sentence already explains the failure; generic adapters opt into a reason.
    val reason = failure?.takeIf { includeReason }?.let(::readFailureMessage)
    val text = listOfNotNull(heading, description, reason).joinToString(" ")
    var previousText by remember { mutableStateOf(text) }
    LaunchedEffect(checking, text) {
        if (checking) wasChecking = true
        else if (wasChecking) {
            wasChecking = false
            if (explicit) {
                explicit = false
                if (previousText == text) revision++
            }
        }
        previousText = text
    }
    val message: @Composable () -> Unit = {
        key(revision) {
            Column(Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                verticalArrangement = Arrangement.spacedBy(if (layout == ReadErrorLayout.BANNER) 2.dp else 0.dp)) {
                heading?.let { Text(it, style = MaterialTheme.typography.titleSmall) }
                Text(description,
                    style = when (layout) {
                        ReadErrorLayout.PANEL -> LocalTextStyle.current
                        ReadErrorLayout.BANNER -> MaterialTheme.typography.bodySmall
                        ReadErrorLayout.SECTION -> MaterialTheme.typography.bodyMedium
                    },
                    textAlign = if (layout == ReadErrorLayout.PANEL) TextAlign.Center else TextAlign.Start,
                    color = if (layout == ReadErrorLayout.BANNER) MaterialTheme.colorScheme.onSurface.copy(alpha = .8f)
                        else MaterialTheme.colorScheme.onSurfaceVariant)
                reason?.let { Text(it, style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant) }
            }
        }
        succeededAt?.let { stamp ->
            Text("Last loaded ${com.dossiermd.ui.fmtDateTime(Instant.ofEpochMilli(stamp).toString())}",
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
    val reference: @Composable () -> Unit = {
        sanitizeRequestId(failure?.requestId)?.let { reference ->
            SelectionContainer {
                Text("Reference: $reference", style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
    val retry: @Composable () -> Unit = {
        if (onRetry != null) {
            val action = { explicit = true; OfflineState.retry(); onRetry() }
            val target = Modifier.heightIn(min = 48.dp).semantics { contentDescription = "Retry. $description" }
            if (layout == ReadErrorLayout.PANEL) {
                Button(onClick = action, enabled = !checking, modifier = target.fillMaxWidth()) {
                    Text(if (checking) "Checking…" else retryLabel)
                }
            } else TextButton(onClick = action, enabled = !checking, modifier = target) {
                Text(if (checking) "Checking…" else retryLabel)
            }
        }
    }
    if (layout == ReadErrorLayout.BANNER) {
        Row(modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) { message(); reference() }
            retry()
        }
    } else Column(modifier.fillMaxWidth(),
        horizontalAlignment = if (layout == ReadErrorLayout.PANEL) Alignment.CenterHorizontally else Alignment.Start,
        verticalArrangement = Arrangement.spacedBy(if (layout == ReadErrorLayout.PANEL) 0.dp else 2.dp)) {
        message()
        if (layout == ReadErrorLayout.PANEL && onRetry != null) Spacer(Modifier.height(18.dp))
        retry()
        if (!diagnostic.isNullOrEmpty()) {
            Spacer(Modifier.height(12.dp))
            Text(diagnostic, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        reference()
    }
}

/** Existing framing delegates its notice content to the canonical presenter. */
@Composable
internal fun RetainedDataBanner(
    titlePrefix: String,
    description: String,
    succeededAt: Long,
    checking: Boolean = false,
    failure: ReadFailure? = null,
    onRetry: () -> Unit,
) {
    val time = fmtTime(Instant.ofEpochMilli(succeededAt).atZone(displayZone()).toLocalTime())
    ScreenBanner(background = toneTint(Tone.OCHRE)) {
        SectionReadError(description, onRetry, checking = checking, failure = failure, retryLabel = "Retry",
            layout = ReadErrorLayout.BANNER, heading = "$titlePrefix $time")
    }
}
