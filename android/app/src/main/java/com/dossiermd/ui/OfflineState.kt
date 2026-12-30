package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.layout.size
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.DevLog
import com.dossiermd.data.FamilyKeyChange
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.QueueOpen
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import com.dossiermd.ui.theme.toneTint
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.withContext

/** Global offline-mode state — raised by the data layer whenever a
 *  read is served from the encrypted offline vault, cleared by the next answer once the exit
 *  dwell allows ([markReachable]). Same singleton pattern as [SupportRefresh]/[DevicesRefresh];
 *  Compose snapshot state is safe to write from the OkHttp/IO threads the repository runs on. */
object OfflineState {
    /** Twins: iOS `CANNOT_REACH_SERVER` (UI/OfflineState.swift), web `CANNOT_REACH_SERVER` (components/OfflineBanner.tsx). */
    const val CANNOT_REACH_SERVER = "Can't reach your DossierMD server"

    var offline by mutableStateOf(false)
        private set

    /** The phone itself has working internet, so while [offline] it is DossierMD that does not answer: its
     *  server is down, or a VPN it sits behind is off. Set by the connectivity monitor. */
    var hasInternet by mutableStateOf(false)

    /** Invalidate mounted reads/live streams once after a genuine return online, not on
     * every successful request. Draft-owning view identity must never depend on this. */
    var recoveryVersion by mutableStateOf(0L)
        private set

    /** `synced_at` (epoch ms) of the snapshot being shown, for the "data as of" banner. */
    var snapshotAt by mutableStateOf<Long?>(null)
        private set

    /** The clock the retry window and the exit dwell are measured on. A test seam, like
     *  `scopedRead(now = …)`. */
    internal var nowMs: () -> Long = System::currentTimeMillis

    /** When [retry] was last armed, or 0. Touched from the OkHttp/IO threads that read it. */
    @Volatile private var retryArmedAt = 0L

    /**
     * A [retry] the user asked for, still waiting for an answer.
     *
     * It says ONE thing: the known-offline **short-circuit** is suspended, so **every** call it
     * gates — read or write — is attempted instead of being answered inside the app. It does
     * **not** say the app is online: [offline] stays true, so the banner, the offline route wall
     * and the recovery backoff loop all carry on exactly as they were, and the next genuine
     * success is still an ordinary [markReachable] — which, with the retry armed, ends the episode
     * at once, bumps [recoveryVersion] and sweeps every mounted read.
     *
     * **It is one global token, and that shape has two consequences worth knowing.** An unrelated
     * read that settles first consumes it (via [markOffline]/[markReachable]) before the retried call
     * is even issued, in which case the tap silently does nothing; and conversely, while it is
     * armed an unrelated in-flight read also pays a network attempt it would otherwise have skipped
     * — up to `READ_DEADLINE_MS`, or `WRITE_DEADLINE_MS` for a quick-log write, before its receipt.
     * Both are bounded and only ever follow an explicit tap.
     *
     * Cleared by the attempt's own outcome, and **expires on its own** after
     * [OfflinePolicy.READ_DEADLINE_MS] — the longest a single attempt it opened can run. The
     * expiry is the backstop that matters: several failure paths reach neither mark (a vaulted read
     * with no snapshot, a dataset never synced; a call outside the vaulted reads and the write
     * queue marks neither way; the recovery loop never marks on failure), and a token left armed
     * is exactly the stall the short-circuit exists to prevent. [nowMs] is a wall clock, so a clock stepped backwards expires
     * the token too: otherwise it would stay armed until the clock caught up — an hour, for an
     * hour's step.
     */
    val retryArmed: Boolean
        get() = retryArmedAt != 0L && (nowMs() - retryArmedAt) in 0 until OfflinePolicy.READ_DEADLINE_MS

    /**
     * The ONE question every offline short-circuit asks: may this call be answered without trying?
     *
     * Three classes of code short-circuit while known-offline and all three consult this, so the
     * retry reaches every one of them: the Retrofit wrappers
     * ([com.dossiermd.data.offline.KnownOfflineApi],
     * [com.dossiermd.data.offline.OfflineFallbackApi]) and the read blocks that test the state
     * themselves before calling `rawApi`, which those wrappers never see.
     */
    val shortCircuit: Boolean get() = offline && !retryArmed

    /**
     * The shortest an offline episode may last before AUTOMATIC evidence ([markReachable]) may end
     * it. Also where the dwell starts again after a quiet spell ([FLAP_WINDOW_MS]).
     *
     * The ladder from here to [MAX_DWELL_MS] is the recovery loop's own backoff ladder (2 → 4 → 8
     * → 16 → 30 s), so the app never leaves offline faster than recovery would have retried.
     * iOS twin: `UI/OfflineState.swift` (minDwell/maxDwell/flapWindow, pinned by
     * `OfflineStateHysteresisTests.swift`) — keep the three numbers and the rule identical.
     */
    const val MIN_DWELL_MS = OfflinePolicy.RECOVERY_RETRY_INITIAL_MS

    /** The longest the dwell grows to on a link that keeps flapping. */
    const val MAX_DWELL_MS = OfflinePolicy.RECOVERY_RETRY_MAX_MS

    /**
     * Going offline again this soon after leaving is a FLAP, and doubles the next dwell.
     *
     * Comfortably longer than the slowest way the same bad link trips offline again after an exit
     * — a vaulted read's `VAULT_ATTEMPT_DEADLINE_MS` (12 s), restarted by the recovery sweep — and
     * short enough that one blip an hour later starts again from [MIN_DWELL_MS].
     */
    const val FLAP_WINDOW_MS = 60_000L

    // Dwell bookkeeping, guarded by this object's monitor like `retryArmedAt`.
    private var offlineSinceMs = 0L
    private var lastExitAtMs = 0L
    private var dwellMs = MIN_DWELL_MS

    /**
     * Entering offline is immediate — one stalled vaulted read or one captured write is enough, and
     * `OfflineFallbackDeadlineTest` pins it. Only LEAVING is damped ([markReachable]).
     */
    @Synchronized fun markOffline(syncedAtEpochMs: Long?) {
        if (syncedAtEpochMs != null && syncedAtEpochMs > 0) snapshotAt = syncedAtEpochMs
        if (!offline) {
            // The dwell is stamped on ENTRY only. Every vault-served read re-marks offline, so a
            // stamp refreshed here would push the exit back for as long as reads kept coming.
            val now = nowMs()
            // `in 0 until`: a wall clock stepped backwards must not make the last exit look recent.
            dwellMs = if (lastExitAtMs != 0L && (now - lastExitAtMs) in 0 until FLAP_WINDOW_MS) {
                (dwellMs * 2).coerceAtMost(MAX_DWELL_MS)
            } else {
                MIN_DWELL_MS
            }
            offlineSinceMs = now
        }
        offline = true
        // Answered, by a failure: the short-circuit goes back on so the next read is served from
        // the vault immediately instead of paying a socket timeout to learn the same thing.
        retryArmedAt = 0L
    }

    /**
     * AUTHORITATIVE return online: a sign-in or unlock that just loaded the session, a sign-out
     * (whether it wiped the vault or held it — the sign-in form must start online) — and every test
     * that resets this singleton. Clears at once and forgets the
     * flap history, because what follows is a fresh start rather than the next lap of the same link.
     *
     * Automatic evidence — a background read or the recovery loop answering — goes through
     * [markReachable] instead, which may not end a young episode.
     */
    @Synchronized fun markOnline() {
        goOnline()
        lastExitAtMs = 0L
        dwellMs = MIN_DWELL_MS
    }

    /**
     * AUTOMATIC evidence that DossierMD answered: ends the offline episode only once it has lasted
     * the current dwell, or at once when the answer is to a [retry] the user asked for. Returns
     * whether the app is online afterwards.
     *
     * This is the hysteresis the first version lacked. On a slow link one heavy read ran out its vault attempt and
     * flipped the app offline; recovery's three small reads answered a second later; the flag
     * cleared, [recoveryVersion] re-ran every mounted read, the heavy one stalled again — a ~12 s
     * cycle, indefinitely, each lap tearing down Home and restarting the vault sweep. Entering
     * stays immediate; leaving waits out the dwell, and a quick re-entry doubles it up to
     * [MAX_DWELL_MS].
     *
     * A refusal changes nothing, so the caller that needs the exit must ask again later —
     * `MainViewModel`'s recovery loop waits out [dwellRemainingMs] and re-reads, so the exit is
     * backed by an answer from after the dwell rather than the one it waited out.
     */
    @Synchronized fun markReachable(): Boolean {
        if (offline && !retryArmed && dwellRemainingMs() > 0) return false
        val wasOffline = offline
        goOnline()
        if (wasOffline) lastExitAtMs = nowMs()
        return true
    }

    /**
     * How long before [markReachable] may end this episode: 0 when online, when the user's [retry]
     * is armed, or once the dwell has passed.
     *
     * [nowMs] is a wall clock, which NTP, NITZ or the user can step. A clock stepped BACKWARDS reads
     * as the dwell having passed. Clamping the answer to the dwell was not enough: the recovery loop
     * waited out the clamped 2 s, asked again, got 2 s again, and held the app offline for as long
     * as the step (an hour, for an hour). Leaving early is the safe error — the next failure
     * re-enters offline at once. A clock stepped forwards also only ends the dwell early.
     */
    @Synchronized fun dwellRemainingMs(): Long {
        if (!offline || retryArmed) return 0L
        val elapsed = nowMs() - offlineSinceMs
        return if (elapsed < 0) 0L else (dwellMs - elapsed).coerceAtLeast(0L)
    }

    /** The family's keys were opened again: every mounted read asks once more. */
    fun refreshReads() { recoveryVersion++ }

    /** The one offline→online transition: [recoveryVersion] bumps exactly once per episode. */
    private fun goOnline() {
        retryArmedAt = 0L
        if (offline) {
            PrivateOmitted.backOnline()
            offline = false
            snapshotAt = null
            recoveryVersion++
        }
    }

    /** Mounted screens read again at an unlock: they were still behind the lock, so what they show can
     *  be hours old. It stays on screen until the answer lands, and offline until the return online. */
    fun refreshAfterUnlock() { if (!offline) recoveryVersion++ }

    /**
     * The user asked again — let the reissued calls through the short-circuit.
     *
     * [com.dossiermd.data.offline.KnownOfflineApi] fails every ordinary API call while [offline] is
     * set, and [com.dossiermd.data.offline.OfflineFallbackApi] answers a vaulted read from the
     * snapshot without touching the network, so a "Try again" taken in known-offline mode never
     * reached the network at all: it could only fail exactly as it had a moment earlier, which is
     * one of the three reasons a transient error read as permanent.
     *
     * **This deliberately does not clear [offline].** Clearing it would be the app claiming
     * something it has not learned yet, and three separate mechanisms are keyed on that claim:
     * the return online ([markReachable], [markOnline]) is guarded by `if (offline)`, so the next
     * genuine success would bump nothing and every OTHER mounted read would miss the recovery
     * sweep; the recovery backoff loop stops itself at
     * `if (!OfflineState.offline) return@launch`; and the offline route wall would be dismissed
     * before anything had answered. [retryArmed] buys the one thing the retry actually needs.
     *
     * A no-op when already online — an ordinary "Try again" on a healthy network must not change
     * any global state.
     */
    @Synchronized fun retry() {
        if (offline) retryArmedAt = nowMs()
    }
}

/** The in-place receipt every quick-log editor shows for [com.dossiermd.data.QuickLogOutcome.SAVED_OFFLINE]
 * — said where the user is looking, never only as a system toast. */
const val OFFLINE_RECEIPT = "Saved on this device — it will send when you're back online."

/**
 * The in-place receipt for a queued write the SERVER REFUSED (`failureStatus != null`).
 *
 * Distinct from [OFFLINE_RECEIPT] because the promise is different: a refused entry will never
 * send on its own however long the device waits — the body was rejected (a role change, a member
 * or supplement deleted on another device, a validator that tightened), so it needs the user to
 * retry or discard it. Saying "it stays on this device until it does [send]" described a sync
 * that cannot happen.
 */
const val REFUSED_ENTRY_RECEIPT =
    "The server wouldn't accept this — it's still on this device. Retry it or discard it."

/** The offline banner's line for refused rows: [REFUSED_ENTRY_RECEIPT]'s voice, plus where the
 *  Retry / Discard controls are, since the banner itself has none (All entries draws every kind). */
internal fun refusedBannerLine(count: Int): String = if (count == 1) {
    "The server wouldn't accept 1 entry — it's still on this device. Retry it or discard it in All entries."
} else {
    "The server wouldn't accept $count entries — they're still on this device. Retry them or discard them in All entries."
}

/**
 * Reads [queue] off IO via [read], keeping [current] instead of propagating an exception when the
 * load throws — [OfflineQueue.ensureLoaded] deliberately throws on a non-authentication cipher
 * error (a transient StrongBox failure over a still-unsent v1 queue) rather than reading it as
 * empty, so an unguarded `produceState`/`LaunchedEffect` reader would crash the composition instead
 * of degrading; the next revision tick or recomposition retries naturally. [default] answers a
 * `null` [queue] (no vault wired), which is a KNOWN state and must not be confused with a failed
 * read that should fall back to [current].
 *
 * Shared by every Compose reader of the queue (root CLAUDE.md's canonical-component rule):
 * [rememberQueuedWriteCount] and [rememberQueuedWrites] below, `SupplementsScreen`'s per-regimen
 * queued counts, and `EntryFeedState.kt`'s `rememberPendingWrites`.
 */
internal suspend fun <T> readQueueOrKeep(
    queue: OfflineQueue?,
    current: T,
    default: T,
    read: suspend (OfflineQueue) -> T,
): T {
    if (queue == null) return default
    return try {
        withContext(Dispatchers.IO) { read(queue) }
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (e: Exception) {
        DevLog.w("OfflineQueue", e) { "queue read failed; keeping last known value" }
        current
    }
}

/** What the sign-out warnings know about the queue. [read] is false until the first read has
 *  answered or failed; after that a null [count] means the read THREW ("can't tell"). The two
 *  used to share one null, so a sign-out tapped before the first read landed (up to ~21 s behind a
 *  legacy StrongBox queue) warned "Some entries … may not have been sent yet" over an empty queue
 *  (code review). */
@androidx.compose.runtime.Immutable
data class QueuedWriteCount(val read: Boolean, val count: Int?, val cannotOpen: Boolean = false) {
    /** A sign-out confirms unless the queue is KNOWN empty: still reading, can't tell, or entries
     *  waiting. Tapped before the first read, the dialog opens on "checking" and fills in. A new
     *  recovery phrase nobody has saved yet is lost with the login too. */
    val needsSignOutConfirm: Boolean get() = FamilyKeyChange.pending != null || !read || cannotOpen || count == null || count > 0
}

/** How many writes are waiting in [queue], following its revision — a capture or a replay
 *  moves the number without a navigation. No vault wired reads as a known 0 (nothing to lose); a
 *  read that THREW (see [readQueueOrKeep]) keeps the last known count, or null if none was ever
 *  read. **Callers that use this to warn before a sign-out must treat an unread or null count as
 *  "can't tell yet / can't tell" and confirm anyway** ([QueuedWriteCount.needsSignOutConfirm],
 *  [SignOutQueueNote]) — reading it as 0 would hide unsent entries a sign-out is about to destroy. */
@Composable
fun rememberQueuedWriteCount(queue: OfflineQueue?): QueuedWriteCount {
    val revision by remember(queue) { queue?.revision ?: MutableStateFlow(0L) }.collectAsState()
    // `produceState` runs on the composition's dispatcher (Main); `readQueueOrKeep` hops to IO
    // itself, like every other read of the queue file.
    val initial = if (queue == null) QueuedWriteCount(read = true, count = 0) else QueuedWriteCount(read = false, count = null)
    val count by produceState(initial, queue, revision) {
        // [OfflineQueue.open] never throws: a queue that cannot be opened is its own answer. It
        // keeps the last known count (null if none), and the sign-out confirms either way.
        val opened = readQueueOrKeep<QueueOpen?>(queue, current = null, default = QueueOpen.Empty) { it.open() }
        value = when (opened) {
            // An entry this build cannot read has not been sent either, and a sign-out deletes it.
            is QueueOpen.Entries -> QueuedWriteCount(read = true, count = opened.entries.size + opened.unreadable.size)
            QueueOpen.Empty, QueueOpen.KeyDamaged -> QueuedWriteCount(read = true, count = 0)
            is QueueOpen.CannotOpen -> QueuedWriteCount(read = true, count = value.count, cannotOpen = true)
            null -> QueuedWriteCount(read = true, count = value.count)
        }
    }
    return count
}

/** The offline banner's view of the queue: rows that WILL send, and rows the server refused; for
 *  [UnreadableQueueNotice], the rows this build cannot read and what can be discarded. */
data class QueuedWrites(
    val waiting: Int = 0,
    val needsReview: Int = 0,
    val locallyParked: Int = 0,
    val cannotOpen: Boolean = false,
    val unreadable: List<com.dossiermd.data.offline.UnreadableEntry> = emptyList(),
    val damage: com.dossiermd.data.offline.QueueDamage? = null,
)

/** Split by [OfflineQueue.PendingWrite.willReplay] — the queue's own rule, never re-derived here. */
internal fun queuedWrites(entries: List<OfflineQueue.PendingWrite>): QueuedWrites {
    val waiting = entries.count { it.willReplay }
    return QueuedWrites(waiting = waiting,
        needsReview = entries.count { it.confirmedId == null && it.retryBlockedReason == null && it.failureStatus != null },
        locallyParked = entries.count { it.confirmedId == null && it.retryBlockedReason != null })
}

/**
 * [queuedWrites] over the live queue, for the offline banner only.
 *
 * Not [rememberQueuedWriteCount]: the sign-out warnings (Settings, the account sheet) must count
 * EVERY row, because signing out destroys a refused entry too. The banner is the other question —
 * what will send by itself — and a refused row never will (`OfflineQueue.peek` skips it for ever).
 */
@Composable
fun rememberQueuedWrites(queue: OfflineQueue?): QueuedWrites {
    val revision by remember(queue) { queue?.revision ?: MutableStateFlow(0L) }.collectAsState()
    // IO, like rememberQueuedWriteCount; a throw from the load keeps the last rendered split
    // rather than crashing the banner (see readQueueOrKeep).
    val writes by produceState(QueuedWrites(), queue, revision) {
        value = readQueueOrKeep(queue, current = value, default = QueuedWrites()) {
            when (val opened = it.open()) {
                is QueueOpen.Entries -> queuedWrites(opened.entries).copy(
                    unreadable = opened.unreadable,
                    damage = if (opened.unreadable.isEmpty()) null else com.dossiermd.data.offline.QueueDamage.ENTRIES,
                )
                QueueOpen.Empty -> QueuedWrites()
                QueueOpen.KeyDamaged -> QueuedWrites(damage = com.dossiermd.data.offline.QueueDamage.KEY_ONLY)
                is QueueOpen.CannotOpen -> QueuedWrites(cannotOpen = true, damage = opened.damage)
            }
        }
    }
    return writes
}

/**
 * The shell's offline banner: [OfflineBanner] over the live [queue], its rows split by
 * [rememberQueuedWrites] so a refused row is never counted as waiting to sync.
 *
 * One function so the shell (`AppRoot`'s `MainShell`) and its tests render the same wiring rather
 * than a copy of it. `ShellOfflineBannerTest` renders the real shell over a refused row.
 */
@Composable
fun ShellOfflineBanner(queue: OfflineQueue?, retrying: Boolean, onRetry: () -> Unit) {
    // Viewing the offline copy behind "Update required": its own strip REPLACES this one.
    if (com.dossiermd.data.ClientUpgradeState.viewingOffline) {
        UpdateRequiredOfflineBanner()
        return
    }
    val writes = rememberQueuedWrites(queue)
    OfflineBanner(
        queuedCount = writes.waiting,
        needsReviewCount = writes.needsReview,
        locallyParkedCount = writes.locallyParked,
        retrying = retrying,
        onRetry = onRetry,
    )
    UnreadableQueueNotice(queue, writes)
}

/** The strip shown instead of [OfflineBanner] while the offline copy is viewed behind "Update
 *  required" (ADR-0062): it says nothing is sent, and its one action goes back to the screen.
 *  Announced as a status. No Retry: there is nothing to retry until the app is updated. */
@Composable
fun UpdateRequiredOfflineBanner() {
    Surface(color = toneTint(Tone.OCHRE), modifier = Modifier.testTag("update.offline.banner")) {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 18.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text(
                com.dossiermd.data.UPDATE_REQUIRED_OFFLINE_BANNER,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurface,
                modifier = Modifier.weight(1f).semantics { liveRegion = LiveRegionMode.Polite },
            )
            TextButton(
                onClick = { com.dossiermd.data.ClientUpgradeState.leaveOffline() },
                modifier = Modifier.testTag("update.offline.back"),
            ) { Text(com.dossiermd.data.UPDATE_REQUIRED_OFFLINE_BACK) }
        }
    }
}

/** Slim banner under the top app bar while reads are served from the vault. With writes
 *  waiting it carries the count and says where they are; otherwise it dates the snapshot.
 *
 *  [queuedCount] is the rows that WILL send ([QueuedWrites.waiting]) and [needsReviewCount] the
 *  rows the server refused, named apart: a refused row never sends itself, and counting it under
 *  "waiting to sync" beside "will send themselves" was the promise [REFUSED_ENTRY_RECEIPT] exists
 *  to stop making.
 *
 *  [retrying] is the recovery loop's live state: the Retry control says "Retrying…" and stops
 *  taking taps while an attempt is in flight, so a tap on a dead network reads as something
 *  happening rather than as a dead button. Between attempts it takes taps.
 *
 *  A tap arms [OfflineState.retry] before [onRetry], the way `ListReadError`'s "Try again" does,
 *  so no call site can forget it: without it the tap only woke the recovery loop, which then sat
 *  out the exit dwell ([OfflineState.markReachable]) while every read stayed short-circuited to
 *  the snapshot. */
@Composable
fun OfflineBanner(
    queuedCount: Int = 0,
    needsReviewCount: Int = 0,
    locallyParkedCount: Int = 0,
    retrying: Boolean = false,
    onRetry: (() -> Unit)? = null,
) {
    if (!OfflineState.offline) return
    val waiting = when {
        queuedCount == 1 -> "1 entry waiting to sync"
        queuedCount > 1 -> "$queuedCount entries waiting to sync"
        else -> OfflineState.snapshotAt?.let { "saved ${fmtInstant(it)}" }
    }
    val review = if (needsReviewCount > 0) "$needsReviewCount ${if (needsReviewCount == 1) "needs" else "need"} review" else null
    val parked = if (locallyParkedCount > 0) "$locallyParkedCount awaiting history review" else null
    val problem = if (OfflineState.hasInternet) OfflineState.CANNOT_REACH_SERVER else "Offline"
    val headline = listOfNotNull(problem, waiting, review, parked).joinToString(" · ")
    Surface(color = toneTint(Tone.OCHRE)) {
        Row(
            Modifier
                .fillMaxWidth()
                .padding(horizontal = 18.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            androidx.compose.foundation.layout.Box(
                Modifier.size(8.dp).clip(CircleShape).background(toneColor(Tone.OCHRE)),
            )
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(
                    headline,
                    style = MaterialTheme.typography.titleSmall,
                    color = MaterialTheme.colorScheme.onSurface,
                )
                if (queuedCount > 0) {
                    Text(
                        "They are saved on this device and will send themselves when you are back on.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                if (needsReviewCount > 0) {
                    Text(
                        refusedBannerLine(needsReviewCount),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
            if (onRetry != null) {
                TextButton(onClick = { OfflineState.retry(); onRetry() }, enabled = !retrying) {
                    Text(if (retrying) "Retrying…" else "Retry")
                }
            }
        }
    }
}

/**
 * The wall for a route whose data or operation genuinely requires the server.
 *
 * Rendered as the shared failed-read archetype inside the destination's own scaffold:
 * the same `ListReadError` Labs, Allergies and the rest use, under the
 * screen's real title, so "you're offline on Reports" reads as Reports and not as a fourth,
 * title-less layout the user has to work out.
 */
@Composable
fun OfflineUnavailableRoute(title: String = "This screen", onRetry: () -> Unit) {
    ScreenColumn(title) {
        ListReadError(
            "You're offline",
            "This screen needs DossierMD to be online. Everything already saved on this device is still available.",
            java.io.IOException("DossierMD is offline"),
            attemptedAt = null,
            onRetry = onRetry,
        )
    }
}
