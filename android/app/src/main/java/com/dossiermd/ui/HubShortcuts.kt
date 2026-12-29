package com.dossiermd.ui

import com.dossiermd.data.HubSummaryOut
import android.content.Context
import android.content.Intent
import androidx.compose.foundation.layout.Column
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Star
import androidx.compose.material.icons.outlined.StarBorder
import androidx.compose.material3.Icon
import androidx.compose.material3.IconToggleButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.core.content.pm.ShortcutInfoCompat
import androidx.core.content.pm.ShortcutManagerCompat
import androidx.core.graphics.drawable.IconCompat
import com.dossiermd.MainActivity
import com.dossiermd.R
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.ApiService
import com.dossiermd.data.Me
import com.dossiermd.data.ProfileUpdate
import com.dossiermd.data.RecordOut
import com.dossiermd.data.Session
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.AlertDialog
import com.dossiermd.ui.design.TextButton
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withTimeout
import java.util.concurrent.atomic.AtomicLong
import retrofit2.HttpException
import kotlin.coroutines.coroutineContext

// Twin: ios/DossierMD/UI/HubShortcuts.swift. IDs are opaque; never parse them as hub keys.
internal fun toggledFavoriteHubs(ids: List<String>, id: String, aliases: List<String> = emptyList()): List<String> =
    (if (id in ids || ids.any { it in aliases }) ids.filter { it != id && it !in aliases } else ids + id).distinct().take(50)

// Server hubs replace client diagnosis matching. Accept legacy record pins until the server
// migrates them; newly starred entries always write the hub ID.
internal fun pinnedHubs(ids: List<String>, hubs: List<HubSummaryOut>, aliases: Map<String, String> = emptyMap()): List<HubSummaryOut> =
    ids.distinct().mapNotNull { id -> hubs.firstOrNull { it.id == (aliases[id] ?: id) || (aliases[id] == null && it.record_id == id) } }
        .filterNot { it.hidden }.distinctBy { it.id }

/** Launcher labels leave the app: a linked record's privacy must be KNOWN before publishing. */
internal fun launcherHubs(
    ids: List<String>, hubs: List<HubSummaryOut>, records: List<RecordOut>, limit: Int,
    aliases: Map<String, String> = emptyMap(),
): List<HubSummaryOut> = pinnedHubs(ids, hubs, aliases).filter { hub ->
    !hub.inherited_private && (hub.record_id == null || records.firstOrNull { it.id == hub.record_id }?.exclude_from_processing == false)
}.take(limit.coerceIn(0, 4))

/** [needKey]: stars whose hub this device can't tell, because it has no private key. [removed]: stars whose hub is gone. */
internal data class HubFavoriteSnapshot(val hubs: List<HubSummaryOut>, val aliases: Map<String, String>,
    val needKey: Set<String> = emptySet(), val removed: Set<String> = emptySet())

/** TWIN: web lib/useHubs.ts and iOS UI/HubShortcuts.swift HUB_STAR_NEEDS_KEY. */
internal const val HUB_STAR_NEEDS_KEY =
    "This shortcut can't be changed here, because this device doesn't have the key for private entries."

private const val HUB_STAR_NOT_LOADED = "Couldn't load this shortcut's hub."

/** The stars that may stand for any hub of this condition: until one is told, its hub is unknown. */
internal fun starsOfCondition(ids: Collection<String>, recordId: String?): List<String> =
    if (recordId == null) emptyList() else ids.filter { it == recordId || it.startsWith("r:$recordId:") }

/** A5 redirects a customised virtual ID to its UUID. Ordinary stale IDs remain omitted.
 * Identity mappings replace older redirects after Revert; legacy pins use the first server hub.
 * [condition]: the list may leave out this condition's hub, so its own pin is asked for too. */
internal suspend fun resolveHubFavorites(
    api: ApiService, familyId: String, ids: List<String>, hubs: List<HubSummaryOut>, condition: String? = null,
): HubFavoriteSnapshot {
    val aliases = mutableMapOf<String, String>()
    val needKey = mutableSetOf<String>()
    val removed = mutableSetOf<String>()
    for (id in ids.distinct()) {
        coroutineContext.ensureActive()
        val match = hubs.firstOrNull { it.id == id || it.record_id == id }
        if (match != null) {
            aliases[id] = match.id
        } else if ((id.startsWith("r:") || id == condition) && isAllowedPendingRoute(hubRoute(id))) {
            try {
                aliases[id] = api.hub(familyId, id).id
            } catch (e: HttpException) {
                // A removed condition is stale, and a private hub can't be told without the private key
                // (a device that holds it has already sent it): the star stays saved as it is.
                // Other refusals stay failures.
                if (e.code() == 428 && httpDetailCode(e) == "vault_private_key_required") needKey += id
                else if (e.code() == 404) removed += id
                else throw e
            }
        }
    }
    return HubFavoriteSnapshot(hubs, aliases, needKey, removed)
}

internal suspend fun readFamilyHubs(repo: DossierMDRepository, familyId: String): List<HubSummaryOut> =
    repo.api.members(familyId).filter { it.linked_unit_name == null }.flatMap { repo.api.memberHubs(familyId, it.id) }

// MainActivity supplies the activity's existing ViewModel; a nav entry must not create its own.
internal val LocalHubProfileUpdated = staticCompositionLocalOf<(Me) -> Unit> { {} }

// Twin: iOS HubShortcutFavorites. Whole-list writes share a guard and a confirmed receipt.
internal object HubShortcutFavorites {
    private val lock = Any()
    private var userId: String? = null
    private var generation = 0L
    private var readRevision = 0L
    private var hasReceipt = false
    private var ids by mutableStateOf(emptyList<String>())
    private var resolvedAliases by mutableStateOf(emptyMap<String, String>())
    private var pinsNeedingKey by mutableStateOf(emptySet<String>())
    private var aliasesFamilyId: String? = null
    private var writeSessionEpoch = 0L
    var busy by mutableStateOf(false)
        private set

    fun sync(session: Session): Boolean = synchronized(lock) {
        if (userId != session.me.id) { clear(); userId = session.me.id }
        if (aliasesFamilyId != session.activeFamilyId) {
            resolvedAliases = emptyMap()
            pinsNeedingKey = emptySet()
            aliasesFamilyId = session.activeFamilyId
        }
        // A recovery may have read /me before our PATCH. Keep the receipt until a read
        // STARTED after the stale publication confirms the current list (iOS twin).
        if (hasReceipt && session.me.favorite_hubs != ids) return true
        if (!busy) ids = session.me.favorite_hubs
        false
    }

    fun favorites(session: Session): List<String> = synchronized(lock) {
        if (userId == session.me.id) ids else session.me.favorite_hubs
    }

    fun aliases(session: Session): Map<String, String> = synchronized(lock) {
        if (userId == session.me.id && aliasesFamilyId == session.activeFamilyId) resolvedAliases else emptyMap()
    }

    /** Saved stars whose hub this device can't tell without the private key. */
    fun needKey(session: Session): Set<String> = synchronized(lock) {
        if (userId == session.me.id && aliasesFamilyId == session.activeFamilyId) pinsNeedingKey.intersect(ids.toSet()) else emptySet()
    }

    /** A star needs the key until the server answers for it: a read that didn't ask changes nothing. */
    fun rememberAliases(aliases: Map<String, String>, session: Session, epoch: Long,
        needKey: Set<String> = emptySet(), removed: Set<String> = emptySet()) = synchronized(lock) {
        if (userId != session.me.id || aliasesFamilyId != session.activeFamilyId || epoch != HubLauncherShortcuts.sessionEpoch()) return
        resolvedAliases = resolvedAliases - needKey + aliases
        pinsNeedingKey = pinsNeedingKey - aliases.keys - removed + needKey
    }

    fun clear() = synchronized(lock) {
        generation++; readRevision++; hasReceipt = false
        userId = null; ids = emptyList(); busy = false
        resolvedAliases = emptyMap(); pinsNeedingKey = emptySet(); aliasesFamilyId = null
    }

    fun begin(session: Session): Long? = synchronized(lock) {
        if (userId != session.me.id) sync(session)
        if (busy) null else {
            generation++; busy = true; writeSessionEpoch = HubLauncherShortcuts.sessionEpoch(); generation
        }
    }

    fun confirm(ticket: Long, me: Me): Boolean = synchronized(lock) {
        if (ticket != generation || userId != me.id || writeSessionEpoch != HubLauncherShortcuts.sessionEpoch()) return false
        ids = me.favorite_hubs; hasReceipt = true; readRevision++
        true
    }

    fun finish(ticket: Long) = synchronized(lock) { if (ticket == generation) busy = false }

    suspend fun refresh(repo: DossierMDRepository, session: Session) {
        if (OfflineState.offline) return
        val ticket = synchronized(lock) { if (busy) return; ++readRevision }
        val epoch = HubLauncherShortcuts.sessionEpoch()
        val me = try {
            withTimeout(OfflinePolicy.READ_DEADLINE_MS) { repo.rawApi.me() }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            return
        }
        coroutineContext.ensureActive()
        synchronized(lock) {
            if (ticket == readRevision && !busy && userId == session.me.id && me.id == userId &&
                epoch == HubLauncherShortcuts.sessionEpoch()) ids = me.favorite_hubs
        }
    }
}

// Re-check launcher labels on foreground too: the realtime connection can pause in background.
internal object HubShortcutsRefresh { var version by mutableIntStateOf(0); fun bump() { version++ } }

@Composable
internal fun HubShortcutSync(repo: DossierMDRepository, session: Session?) {
    val context = LocalContext.current.applicationContext
    val ids = session?.let { HubShortcutFavorites.favorites(it) }
    LaunchedEffect(session, ids, RecordExplanationsRefresh.version, HubsRefresh.layout, HubShortcutsRefresh.version, OfflineState.offline,
        OfflineState.recoveryVersion) {
        if (session != null) {
            if (HubShortcutFavorites.sync(session)) {
                HubLauncherShortcuts.removeLabels(context)
                HubShortcutFavorites.refresh(repo, session)
            }
            HubLauncherShortcuts.rebuild(context, repo,
                session.copy(me = session.me.copy(favorite_hubs = HubShortcutFavorites.favorites(session))))
        }
    }
}

/** Why the star didn't work, and how to try again where only a retry helps. */
internal data class ShortcutProblem(val message: String, val retry: (() -> Unit)? = null)

/** [onProblem] takes the message out of the button, for a page whose header has no room for a sentence. */
@Composable
internal fun FavoriteHubButton(
    repo: DossierMDRepository,
    session: Session,
    recordId: String,
    legacyRecordId: String? = null,
    memberId: String? = null,
    onProfileUpdated: (Me) -> Unit = LocalHubProfileUpdated.current,
    onProblem: ((ShortcutProblem?) -> Unit)? = null,
) {
    val ids = HubShortcutFavorites.favorites(session)
    LaunchedEffect(session.me.id, session.activeFamilyId, session.me.favorite_hubs) { HubShortcutFavorites.sync(session) }
    val mappings = HubShortcutFavorites.aliases(session)
    val aliases = mappings.filterValues { it == recordId }.keys.toList()
    val needKey = HubShortcutFavorites.needKey(session)
    val unresolved = starsOfCondition(ids, legacyRecordId).filter { it != recordId && mappings[it] == null && it !in needKey }
    var retry by remember(repo, session.me.id, session.activeFamilyId, recordId) { mutableIntStateOf(0) }
    val aliasRead by key(repo, session.me.id, session.activeFamilyId, recordId) {
        load(listOf(legacyRecordId, memberId, ids, unresolved, retry, OfflineState.offline, "hub-pin-alias")) {
            // A tap asks again for the stars that needed the key: it may have arrived since.
            val asked = if (retry == 0) unresolved else unresolved + starsOfCondition(needKey, legacyRecordId)
            if (asked.isEmpty() || memberId == null) emptyList() else {
                val epoch = HubLauncherShortcuts.sessionEpoch()
                val list = repo.api.memberHubs(session.activeFamilyId, memberId)
                val resolved = resolveHubFavorites(repo.api, session.activeFamilyId, asked, list, condition = legacyRecordId)
                coroutineContext.ensureActive()
                HubShortcutFavorites.rememberAliases(resolved.aliases, session, epoch, resolved.needKey, resolved.removed)
                asked - resolved.needKey
            }
        }
    }
    val favorite = recordId in ids || ids.any { it in aliases }
    // Unstarring removes only the ids known to be this hub, so it never needs the key.
    val needsKey = !favorite && starsOfCondition(needKey, legacyRecordId).isNotEmpty()
    // A star that was asked for and is still unresolved was removed: it holds nothing back.
    // Read-safe: a failed read leaves the button waiting, and it says that the hub could not be loaded.
    val waiting = !aliasRead?.getOrNull().orEmpty().containsAll(unresolved)
    val failed = waiting && aliasRead?.isFailure == true
    var told by remember(repo, session.me.id, session.activeFamilyId, recordId) { mutableStateOf<String?>(null) }
    val label = if (failed) "Try again to load shortcuts" else if (needsKey) HUB_STAR_NEEDS_KEY else if (favorite) "Remove from shortcuts" else "Add to shortcuts"
    val write = rememberFormWrite(listOf(repo, session.me.id, session.activeFamilyId, recordId))
    if (onProblem != null) LaunchedEffect(write.error, failed) {
        onProblem(write.error?.let { ShortcutProblem(it) }
            ?: if (failed) ShortcutProblem(HUB_STAR_NOT_LOADED) { retry++ } else null)
    }
    Column {
        IconToggleButton(checked = favorite, enabled = !write.busy && !HubShortcutFavorites.busy && !OfflineState.offline && (!waiting || failed),
            onCheckedChange = {
                if (OfflineState.offline || waiting) {
                    if (failed && onProblem != null) retry++ // The page already says so.
                    else if (failed) told = HUB_STAR_NOT_LOADED
                    return@IconToggleButton
                }
                if (needsKey) {
                    told = HUB_STAR_NEEDS_KEY
                    retry++
                    return@IconToggleButton
                }
                write.run("Could not update shortcuts.", write = toggle@ {
                    val ticket = HubShortcutFavorites.begin(session) ?: return@toggle
                    try {
                        val next = toggledFavoriteHubs(HubShortcutFavorites.favorites(session), recordId, aliases)
                        val me = repo.api.updateProfile(ProfileUpdate(favorite_hubs = next))
                        if (HubShortcutFavorites.confirm(ticket, me)) onProfileUpdated(me)
                    } finally { HubShortcutFavorites.finish(ticket) }
                }, onSuccess = {})
            }, modifier = Modifier.semantics { contentDescription = label; selected = favorite },
        ) {
            Icon(if (favorite) Icons.Filled.Star else Icons.Outlined.StarBorder, contentDescription = null)
        }
        if (onProblem == null) write.error?.let { MutedText(it) }
        // A dialog: in a hub's row there is no room beside the title.
        told?.let { message ->
            AlertDialog(onDismissRequest = { told = null },
                confirmButton = {
                    if (message == HUB_STAR_NOT_LOADED) TextButton(onClick = { told = null; retry++ }) { Text("Try again") }
                    else TextButton(onClick = { told = null }) { Text("Close") }
                },
                dismissButton = if (message == HUB_STAR_NOT_LOADED) ({ TextButton(onClick = { told = null }) { Text("Close") } }) else null,
                text = { Text(message) })
        }
    }
}

/** One publication fence with teardown: a records read finishing after sign-out cannot restore PHI. */
internal object HubLauncherShortcuts {
    private val lock = Any()
    private var revision = 0L
    // Separate from rebuild revisions: replacing launcher labels is not session teardown.
    private val teardownRevision = AtomicLong(0L)

    fun sessionEpoch(): Long = teardownRevision.get()

    fun clear(context: Context) = synchronized(lock) {
        teardownRevision.incrementAndGet()
        removeLabels(context)
    }

    fun removeLabels(context: Context): Long = synchronized(lock) {
        revision++
        runCatching { ShortcutManagerCompat.removeAllDynamicShortcuts(context) }
        redactPinned(context, emptySet())
        revision
    }

    private fun redactPinned(context: Context, allowedIds: Set<String>) {
        val pinned = runCatching {
            ShortcutManagerCompat.getShortcuts(context, ShortcutManagerCompat.FLAG_MATCH_PINNED)
        }.getOrDefault(emptyList()).filter { it.id.startsWith("hub-") && it.id !in allowedIds }
        if (pinned.isEmpty()) return
        val disabledMessage = "Open DossierMD to use your shortcuts"
        runCatching {
            ShortcutManagerCompat.updateShortcuts(context, pinned.map {
                ShortcutInfoCompat.Builder(context, it.id)
                    .setShortLabel("DossierMD")
                    .setLongLabel("DossierMD")
                    .setDisabledMessage(disabledMessage)
                    .setIntent(Intent(context, MainActivity::class.java).setAction(Intent.ACTION_MAIN))
                    .build()
            })
        }
        runCatching { ShortcutManagerCompat.disableShortcuts(context, pinned.map { it.id }, disabledMessage) }
    }

    suspend fun rebuild(context: Context, repo: DossierMDRepository, session: Session) {
        val ticket = removeLabels(context)
        val epoch = sessionEpoch()
        if (!session.flag("condition_hubs") || session.me.favorite_hubs.isEmpty()) return
        val snapshot = try {
            withTimeout(OfflinePolicy.READ_DEADLINE_MS) {
                val hubs = readFamilyHubs(repo, session.activeFamilyId)
                val resolved = resolveHubFavorites(repo.api, session.activeFamilyId, session.me.favorite_hubs, hubs)
                val records = if (OfflineState.offline) repo.api.records(session.activeFamilyId)
                    else readFamilyRecords(repo, session.activeFamilyId)
                resolved to records
            }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            return
        }
        coroutineContext.ensureActive()
        synchronized(lock) {
            if (ticket != revision) return
            HubShortcutFavorites.rememberAliases(snapshot.first.aliases, session, epoch, snapshot.first.needKey, snapshot.first.removed)
            val pins = launcherHubs(session.me.favorite_hubs, snapshot.first.hubs, snapshot.second,
                runCatching { ShortcutManagerCompat.getMaxShortcutCountPerActivity(context) }.getOrDefault(0), snapshot.first.aliases)
            val shortcuts = pins.map { hub ->
                ShortcutInfoCompat.Builder(context, "hub-${hub.id}")
                    .setShortLabel(hub.title)
                    .setIcon(IconCompat.createWithResource(context, R.mipmap.ic_launcher))
                    .setIntent(Intent(context, MainActivity::class.java).setAction(Intent.ACTION_VIEW)
                        .putExtra(MainActivity.EXTRA_NAV_ROUTE, hubRoute(hub.id)))
                    .build()
            }
            redactPinned(context, shortcuts.map { it.id }.toSet())
            runCatching { ShortcutManagerCompat.enableShortcuts(context, shortcuts) }
            runCatching { ShortcutManagerCompat.setDynamicShortcuts(context, shortcuts) }
        }
    }
}
