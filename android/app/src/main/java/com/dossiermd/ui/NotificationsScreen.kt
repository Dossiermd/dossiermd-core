package com.dossiermd.ui

import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.clickable
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.MoreVert
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.IconButton
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.design.DropdownMenu
import com.dossiermd.ui.design.ScreenTitleVariant
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.theme.CardShape
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.theme.Tone
import kotlinx.coroutines.CancellationException
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.NotificationOut
import com.dossiermd.data.Session
import com.dossiermd.data.SupplementOut
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.WriteError
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

// TWIN: web components/NotificationsBell.tsx and iOS Screens/NotificationsScreen.swift.
internal const val API_TOKEN_ADDED_TITLE = "API token added"
internal const val API_TOKEN_ADDED_NOTICE = "Review your API tokens in Settings → Advanced → API keys."

/** Outlives any single [NotificationsScreen] composition. `open()` below navigates away from
 *  this screen regardless of whether marking the tapped notification read has finished,
 *  and a real NavHost disposes this composable — cancelling any `rememberCoroutineScope()` tied
 *  to it — the moment that navigation lands. Without a scope independent of the composable, that
 *  disposal silently cancelled the still-in-flight mark-read mid-request: the notification stayed
 *  unread with no retry and no error, because the coroutine that would have shown one never got to
 *  run. Routing the write through this process-lifetime scope instead lets it actually reach the
 *  server (and its `onChanged` follow-up fire) even though nothing is left on screen to show it
 *  happening. `Dispatchers.IO` rather than `Dispatchers.Main`: this scope is a module-level
 *  singleton that outlives any one test/activity, and Robolectric replaces `Looper.getMainLooper()`
 *  between tests, which would leave a `Dispatchers.Main`-based singleton posting to a defunct
 *  looper on every test after the first. */
private val notificationWriteScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

/** Notification centre — all kinds (reminders, readings-due, family-health alerts,
 *  connection/link requests, support replies). Tapping a row marks it read (if unread) and
 *  jumps to the relevant page: family-history alerts → Family history, link requests →
 *  Connections, dose reminders → Today with the due-dose sheet, sleep reminders
 *  → Sleep, support replies → the ticket thread, event/reading reminders → the person (or
 *  Calendar). */
@Composable
fun NotificationsScreen(
    repo: DossierMDRepository,
    session: Session,
    onChanged: () -> Unit,
    onNavigate: (String) -> Unit,
    /** A dose reminder was tapped: log what this person has due (ui/DueDoseSheet.kt). */
    onOpenDose: (memberId: String) -> Unit = {},
    refreshKey: Int = 0,
) {
    val fid = session.activeFamilyId
    val held = heldNotice(session.me)
    val scope = rememberCoroutineScope()
    val context = androidx.compose.ui.platform.LocalContext.current
    var refresh by remember(fid) { mutableStateOf(0) }
    // AppRoot's signed-in subtree is removed on logout, including same-user re-entry.
    val read = loadRetained(listOf(session.me.id, fid), listOf(refresh, refreshKey)) { repo.api.notifications(fid) }
    val notes = read.result
    val currentReady = !read.loading && read.failure == null && read.current?.isSuccess == true
    var markingAll by remember(fid) { mutableStateOf(false) }
    var actionError by remember(fid) { mutableStateOf<String?>(null) }
    // Not `rememberFormWrite`: its scope is tied to this composable, which `open()`'s navigate
    // disposes mid-write (see `notificationWriteScope`'s note above).
    val actionWrite = remember(session.me.id, fid) { FormWriteState(notificationWriteScope) }

    fun markRead(n: NotificationOut, onSuccess: () -> Unit = {}) {
        if (!currentReady) return
        if (!n.read) actionWrite.run("Could not mark this notification read. Try again.",
            write = { repo.api.markNotificationRead(fid, n.id) },
            onSuccess = { refresh++; onChanged(); onSuccess() })
        else onSuccess()
    }

    fun snooze(n: NotificationOut) {
        if (!currentReady) return
        actionWrite.run("Could not snooze this notification. Try again.",
            write = {
                snoozeReminder(context, repo, fid, n)
            },
            onSuccess = { refresh++; onChanged() })
    }

    // Read-safe: the list shows its own read state.
    val unread = notes?.getOrNull().orEmpty().filterNot { it.read }
    fun open(n: NotificationOut) {
        if (isDoseReminder(n) && canEdit(session)) { if (currentReady) n.member_id?.let(onOpenDose) }
        else {
            // Navigate regardless of whether marking it read succeeds: its target's data
            // is often already cached, and gating the jump on a write that fails offline/on a 5xx
            // left the notification permanently un-openable while offline. The failure still
            // surfaces as the screen's quiet inline note (line ~150) if it's still on screen.
            // A supply alert opens its item, on the alert's own person.
            bellDestinationFor(n)?.let(onNavigate)
            markRead(n)
        }
    }
    val markAllAction: @Composable () -> Unit = {
            TextButton(enabled = currentReady && unread.isNotEmpty() && !markingAll && !actionWrite.busy, onClick = {
                markingAll = true
                actionError = null
                actionWrite.clear()
                val pending = unread.toList()
                scope.launch {
                    try {
                        var failures = 0
                        pending.forEach { n ->
                            try { repo.api.markNotificationRead(fid, n.id) }
                            catch (error: CancellationException) { throw error }
                            catch (_: Exception) { failures++ }
                        }
                        if (failures > 0) actionError = "Could not mark $failures ${if (failures == 1) "notification" else "notifications"} read. Try again."
                        refresh++
                        onChanged()
                    } finally { markingAll = false }
                }
            }) { Text(if (markingAll) "Marking read…" else "Mark all read") }
    }
    ScreenColumn("Notifications",
        titleVariant = ScreenTitleVariant.PROMINENT,
        below = {
            val unreadLabel = notes?.getOrNull()?.let { "${unread.size} unread" }
            if (androidx.compose.ui.platform.LocalDensity.current.fontScale > 1.3f) {
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    unreadLabel?.let { MutedText(it) }
                    markAllAction()
                }
            } else Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically) {
                unreadLabel?.let { MutedText(it) }
                markAllAction()
            }

        },
        footer = {
            OutlinedButton(onClick = { onNavigate("settings") }, modifier = Modifier.fillMaxWidth(), shape = RoundedCornerShape(12.dp)) {
                Text("Notification settings")
            }
        },
    ) {
        NotificationsOffBanner()
        (actionWrite.error ?: actionError)?.let { WriteError(it) }
        // The shared failed-read archetype, not a bare sentence with a button beside it: it is the
        // one that says nothing was lost, and its "Try again" suspends the known-offline
        // short-circuit so the re-read reaches the network (states-04).
        read.failure?.let { failure ->
            com.dossiermd.ui.design.SectionReadError(
                if (notes?.isSuccess == true) retainedReadMessage("your notifications")
                else com.dossiermd.ui.design.sectionReadError("your notifications"),
                onRetry = { refresh++ }, checking = read.loading, failure = failure, includeReason = true, succeededAt = read.succeededAt,
            )
        }
        // The canonical notice already owns initial failure; do not render a second panel.
        if (read.failure == null || notes?.isSuccess == true) ListState(notes, empty = "No notifications yet", onRetry = { refresh++ }) { list ->
            val ordered = list.sortedByDescending { it.due_on ?: it.scheduled_for ?: "" }
            val new = ordered.filterNot { it.read }
            val earlier = ordered.filter { it.read }
            if (new.isNotEmpty()) {
                SectionLabel("Unread", tone = Tone.TEAL)
                new.forEach { n ->
                    Card(onClick = { open(n) }, modifier = Modifier.fillMaxWidth(), shape = CardShape,
                        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.secondaryContainer)) {
                        NotificationRow(n, held, actionsEnabled = currentReady, onSnooze = { snooze(n) })
                    }
                }
            }
            if (earlier.isNotEmpty()) {
                SectionLabel("Earlier")
                Card(modifier = Modifier.fillMaxWidth(), shape = CardShape,
                    border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
                    colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
                    earlier.forEachIndexed { index, n ->
                        Column(Modifier.fillMaxWidth().clickable { open(n) }) {
                            NotificationRow(n, held, actionsEnabled = currentReady, onSnooze = { snooze(n) })
                        }
                        if (index < earlier.lastIndex) HorizontalDivider(Modifier.padding(horizontal = Space.cardPaddingH))
                    }
                }
            }
        }
    }
}

/** A notification row's kind tag and its tone (a fill, never text colour). A supply alert shares the
 *  existing "Alert" tag — its title says running low / has run out — toned as web's bell tones it:
 *  `supply_low` ochre, `supply_out` clay. */
internal fun notificationTag(kind: String): Pair<String, Tone> = when {
    kind == "supply_out" -> "Alert" to Tone.CLAY
    kind == "family_history" || kind == "adherence_drop" || isSupplyAlert(kind) -> "Alert" to Tone.OCHRE
    kind in setOf("link_request", "connection_request", "connection_accepted") -> "Share" to Tone.STEEL
    kind == "share_used" || kind == "sharing_policy" -> "Share" to Tone.OCHRE
    kind == "inbox" -> "Inbox" to Tone.TEAL
    kind == "inbox_held" -> "Inbox" to Tone.OCHRE
    kind == "security" || kind == "security_api_token" -> "Security" to Tone.CLAY
    securityNoticeCopy(kind) != null -> "Security" to Tone.CLAY
    kind == "file_blocked" -> "Security" to Tone.CLAY
    kind == "support" -> "Support" to Tone.PLUM
    kind == "reminder" -> "Due" to Tone.OCHRE
    else -> kindLabel(kind) to Tone.MUTED
}

/** Compact kind-tagged row shared by unread and earlier notifications. */
@Composable
private fun NotificationRow(n: NotificationOut, held: HeldNotice?, actionsEnabled: Boolean = true, onSnooze: () -> Unit) {
    val (label, tone) = notificationTag(n.kind)
    var actionsOpen by remember(n.id) { mutableStateOf(false) }
    val large = androidx.compose.ui.platform.LocalDensity.current.fontScale > 1.3f
    Row(Modifier.heightIn(min = 62.dp).padding(horizontal = Space.cardPaddingH, vertical = Space.cardPaddingV),
        horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.CenterVertically) {
        if (!large) StatusTag(label, tone)
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(Space.titleToSubtitle)) {
            Text(notificationTitle(n, held), style = MaterialTheme.typography.titleSmall, color = MaterialTheme.colorScheme.onSurface)
            Text(notificationSubtitle(n, held),
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            if (large) StatusTag(label, tone)

        }
        if (n.kind == "reminder") Box {
            IconButton(onClick = { actionsOpen = true }) {
                Icon(Icons.Outlined.MoreVert, contentDescription = "Actions for ${notificationTitle(n, held)}")
            }
            DropdownMenu(expanded = actionsOpen, onDismissRequest = { actionsOpen = false }) {
                DropdownMenuItem(text = { Text("Snooze 1h") }, enabled = actionsEnabled, onClick = { actionsOpen = false; onSnooze() })
            }
        }
    }
}

/** The supply alert kinds. */
internal fun isSupplyAlert(kind: String?): Boolean = kind == "supply_low" || kind == "supply_out"

/** A row's subtitle. A supply alert is a standing state, never a dated event: it names the person
 *  only — its `due_on` can be the evening before the morning it surfaces (web bell: member name). */
internal fun notificationSubtitle(n: NotificationOut, held: HeldNotice? = null): String =
    if (isSupplyAlert(n.kind)) n.member_name.orEmpty()
    else if (n.kind == "security_reset_hold") resetHoldNotice(held?.kind, held?.banner).second
    else listOfNotNull(n.member_name.takeUnless { hasFixedOwnerCopy(n.kind) }, kindNotice(n.kind),
        fmtDate(n.scheduled_for ?: n.due_on).takeIf { it.isNotBlank() },
        n.scheduled_time?.takeIf { it.isNotEmpty() }?.let { fmtTime(it) }).joinToString(" · ")

/** Account and owner notices hang on a person only because a row needs one: for a co-owner with
 *  no person in the family that is someone else, so the name is never shown (web and iOS show
 *  the fixed text only). */
private fun hasFixedOwnerCopy(kind: String): Boolean =
    kind == "sharing_policy" || securityNoticeCopy(kind) != null

/** Kinds that carry their own explanatory line instead of the member/kind subtitle
 *  (mirrors the web bell copy). Null = compose the standard subtitle. */
private fun kindNotice(kind: String): String? = when (kind) {
    "support" -> "An operator replied to your support ticket."
    "security" ->
        "Your account was signed in from a device we haven't seen before. If this was you, " +
            "no action is needed — otherwise change your password and review your devices."
    "security_api_token" -> API_TOKEN_ADDED_NOTICE
    "file_blocked" -> FILE_BLOCKED_NOTIFICATION
    "share_used" -> SHARE_USED_NOTICE
    "sharing_policy" -> SHARING_POLICY_NOTICE
    // Account security notices: fixed copy, twin of web NotificationsBell.
    else -> securityNoticeCopy(kind)?.second
}

/** `/me`'s waiting hold as the `security_reset_hold` row words it: its kind and the Security
 *  banner's own sentence (`ui/RecoveryEscrow.kt` holdBanner). One bell row serves a password reset
 *  AND a 72-hour recovery, so the row cannot word itself from its kind alone.
 *  TWIN: web NotificationsBell.tsx `useHeldNotice` ↔ iOS Screens/NotificationsScreen.swift `heldNotice`. */
internal data class HeldNotice(val kind: String?, val banner: String?)

internal fun heldNotice(me: com.dossiermd.data.Me): HeldNotice {
    val release = me.reset_hold_release_at
    // An older server sends no kind; a release time alone is a reset hold (as ResetHoldBanner).
    val kind = me.reset_hold_kind ?: if (release != null) "reset" else null
    return HeldNotice(kind, holdBanner(kind, release?.let { fmtDateTime(it) })?.text)
}

internal fun notificationTitle(n: NotificationOut, held: HeldNotice? = null): String =
    if (n.kind == "security_reset_hold") resetHoldNotice(held?.kind, held?.banner).first else
    if (isSupplyAlert(n.kind)) supplyAlertTitle(n.kind, n.title) else
    if (n.kind == "file_blocked") FILE_BLOCKED_TITLE else
    if (n.kind == "security_api_token") API_TOKEN_ADDED_TITLE else
    if (n.kind == "share_used") SHARE_USED_TITLE else
    if (n.kind == "sharing_policy") SHARING_POLICY_TITLE else
    securityNoticeCopy(n.kind)?.first ?:
    inboxNotificationTitle(n.kind) ?: n.title?.takeIf { it.isNotBlank() } ?: when (n.kind) {
        "teen_handover" -> "Ready for their own login?"
        "family_history" -> "Family health update"
        "link_request" -> "Connection link request"
        "connection_request" -> "Connection request"
        "connection_accepted" -> "Connection accepted"
        "break_glass" -> "Emergency access"
        "adherence_drop" -> "Doses being missed"
        "support" -> "Support replied"
        "security" -> "New sign-in to your account"
        else -> "Reminder"
    }

private fun kindLabel(kind: String): String = when (kind) {
    "inbox", "inbox_held" -> "Inbox"
    "reminder" -> "Reminder"
    "teen_handover" -> "Login access"
    "family_history" -> "Family history"
    "link_request" -> "Link request"
    else -> kind.replace('_', ' ').replaceFirstChar { it.uppercase() }
}

/** The day a dose is filed on when its reminder's day has already ended on the schedule's own clock;
 *  null while that day lasts, when the server files it by the time taken.
 *  TWIN: web SupplementReminderDialog.tsx, iOS Screens/DueDoseSheet.swift `lateDoseDay`. */
internal fun lateDoseDay(item: SupplementOut?, dueOn: String?, now: java.time.Instant): String? {
    val zone = item?.schedule?.tz?.takeIf { it.isNotBlank() } ?: return null
    return dueOn?.takeIf { it < todayIn(zone, now) }
}

/** The instant a typed "HH:MM" names: today, or [lateDay] when today's is over an hour
 *  away (a time minutes ahead is just now). */
internal fun takenAt(time: String, lateDay: String?, now: java.time.Instant): String {
    val at = isoAtLocal(feedDay(now.toString()), time)
    return if (lateDay != null && java.time.Instant.parse(at) > now.plusSeconds(3600)) isoAtLocal(lateDay, time) else at
}

// nowClock() and isoAt() are gone: both are now account-zone helpers in ui/DateFormat.kt.
// isoAt() interpreted the typed wall-clock time as UTC, so a dose entered at 14:30 BST was
// stored as 14:30Z and read back as 15:30 — the app silently changed what the patient typed.
