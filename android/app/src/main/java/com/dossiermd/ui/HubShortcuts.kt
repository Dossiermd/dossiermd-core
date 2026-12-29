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

internal data class HubFavoriteSnapshot(val hubs: List<HubSummaryOut>, val aliases: Map<String, String>)

/** A5 redirects a customised virtual ID to its UUID. Ordinary stale IDs remain omitted.
 * Identity mappings replace older redirects after Revert; legacy pins use the first server hub. */
internal suspend fun resolveHubFavorites(
    api: ApiService, familyId: String, ids: List<String>, hubs: List<HubSummaryOut>,
): HubFavoriteSnapshot {
    val aliases = mutableMapOf<String, String>()
    for (id in ids.distinct()) {
        coroutineContext.ensureActive()
        val match = hubs.firstOrNull { it.id == id || it.record_id == id }
        if (match != null) {
            aliases[id] = match.id
        } else if (id.startsWith("r:") && isAllowedPendingRoute(hubRoute(id))) {
            try {
                val resolved = api.hub(familyId, id)
                if (resolved.id != id) aliases[id] = resolved.id
            } catch (e: HttpException) {
                // A removed condition is stale, and a private hub can't be told without the private key
                // (a device that holds it has already sent it): the star stays saved as it is.
                // Other refusals stay failures.
                if (e.code() != 404 && !(e.code() == 428 && httpDetailCode(e) == "vault_private_key_required")) throw e
            }
        }
    }
    return HubFavoriteSnapshot(hubs, aliases)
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
    private var aliasesFamilyId: String? = null
    private var writeSessionEpoch = 0L
    var busy by mutableStateOf(false)
        private set

    fun sync(session: Session): Boolean = synchronized(lock) {
        if (userId != session.me.id) { clear(); userId = session.me.id }
        if (aliasesFamilyId != session.activeFamilyId) {
            resolvedAliases = emptyMap()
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

    fun rememberAliases(aliases: Map<String, String>, session: Session, epoch: Long) = synchronized(lock) {
        if (userId != session.me.id || aliasesFamilyId != session.activeFamilyId || epoch != HubLauncherShortcuts.sessionEpoch()) return
        resolvedAliases = resolvedAliases + aliases
    }

    fun clear() = synchronized(lock) {
        generation++; readRevision++; hasReceipt = false
        userId = null; ids = emptyList(); busy = false
        resolvedAliases = emptyMap(); aliasesFamilyId = null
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
    LaunchedEffect(session, ids, RecordExplanationsRefresh.version, HubsRefresh.layout, HubShortcutsRefresh.version, OfflineState.offline) {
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
    val unresolvedLegacyPin = legacyRecordId != null && legacyRecordId in ids && mappings[legacyRecordId] == null
    var retry by remember(repo, session.me.id, session.activeFamilyId, recordId) { mutableIntStateOf(0) }
    val aliasRead by key(repo, session.me.id, session.activeFamilyId, recordId) {
        load(listOf(legacyRecordId, memberId, ids, retry, OfflineState.offline, "hub-pin-alias")) {
            if (unresolvedLegacyPin && memberId != null && legacyRecordId != null) {
                val epoch = HubLauncherShortcuts.sessionEpoch()
                val list = repo.api.memberHubs(session.activeFamilyId, memberId)
                val resolved = resolveHubFavorites(repo.api, session.activeFamilyId, listOf(legacyRecordId), list)
                coroutineContext.ensureActive()
                HubShortcutFavorites.rememberAliases(resolved.aliases, session, epoch)
            }
            true
        }
    }
    val favorite = recordId in ids || ids.any { it in aliases }
    val label = if (favorite) "Remove from shortcuts" else "Add to shortcuts"
    val write = rememberFormWrite(listOf(repo, session.me.id, session.activeFamilyId, recordId))
    val aliasFailed = aliasRead?.isFailure == true && unresolvedLegacyPin
    if (onProblem != null) LaunchedEffect(write.error, aliasFailed) {
        onProblem(write.error?.let { ShortcutProblem(it) }
            ?: if (aliasFailed) ShortcutProblem("Couldn't load this shortcut's hub.") { retry++ } else null)
    }
    Column {
        IconToggleButton(checked = favorite, enabled = !write.busy && !HubShortcutFavorites.busy && !OfflineState.offline && !unresolvedLegacyPin,
            onCheckedChange = {
                if (OfflineState.offline || unresolvedLegacyPin) return@IconToggleButton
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
        if (onProblem != null) return@Column
        write.error?.let { MutedText(it) }
        if (aliasFailed) {
            MutedText("Couldn't load this shortcut's hub.")
            TextButton(onClick = { retry++ }) { Text("Try again") }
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
            HubShortcutFavorites.rememberAliases(snapshot.first.aliases, session, epoch)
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
