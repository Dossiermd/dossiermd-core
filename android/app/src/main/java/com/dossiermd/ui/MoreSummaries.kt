package com.dossiermd.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.ScreenTitleVariant
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withTimeout

/** More's rows with a live summary. Documents, Lab results and Family history left with the Records group;
 *  the Records tab summarises them now (Documents through [moreRowSummary], so there is one read of it). */
private val summaryDestinations = setOf(Dest.Connections, Dest.Sharing, Dest.Health, Dest.Integrations)

/** Several rows each start their own read in the same frame — for subtitle lines. Opening More
 *  therefore queued every other read in the app behind it; the whole fan-out now waits on
 *  this many permits, so it can never own the host on its own. The same shape as
 *  loadHomeHouseholdSignals. The timeout stays OUTSIDE the permit, so a queued row still resolves
 *  within the same deadline it always had rather than waiting out the rows ahead of it first. The
 *  cost: time a row spends queued comes out of that deadline. */
internal const val MAX_CONCURRENT_SUMMARIES = 3
private val summaryPermits = Semaphore(MAX_CONCURRENT_SUMMARIES)

internal fun moreHeaderTitleVariant(entries: List<HubEntry>): ScreenTitleVariant {
    val renderedRoutes = entries.mapTo(mutableSetOf()) { it.route }
    // Moving a utility to Settings does not make the enabled More menu incomplete.
    // Notifications is the utility that deliberately stays in More.
    val primaryRows = morePrimaryDestinations.filter {
        it.placement != NavPlacement.UTILITY || it == Dest.Notifications
    }
    return if (primaryRows.all { it.route in renderedRoutes }) {
        ScreenTitleVariant.PROMINENT
    } else {
        ScreenTitleVariant.STANDARD
    }
}

/** Each visible row loads independently; an inaccessible dataset never becomes a zero count. */
@Composable
internal fun MoreLiveSummaries(
    repo: DossierMDRepository, session: Session, entries: List<HubEntry>, groupOrder: List<String>, onSelect: (String) -> Unit,
) = key(repo, session.me.id, session.activeFamilyId, session.selfMemberId, session.role,
    session.featureFlags, session.me.hidden_features) {
    val rows = entries.filter { entry ->
        summaryDestinations.firstOrNull { it.route == entry.route }?.visible(session::flag) != false
    }.map { entry ->
        // `offline`, NOT `shortCircuit`, deliberately: this branch picks a row's SUBTITLE, it is
        // not a read being short-circuited, and More carries no "Try again" of its own (the rows
        // are keyed `load(Unit)`). Reading the retry token here would fire this seven-way fan-out
        // from a tap on some other screen, which is the pile-up the semaphore above exists to
        // stop; when that retry succeeds, the return online (markReachable/markOnline, which
        // bumps recoveryVersion) sweeps these rows anyway.
        if (OfflineState.offline) {
            // Offline is not an error (android/CLAUDE.md, UI conventions). A row whose screen renders from
            // the vault keeps its plain description and stays tappable; only a row that really
            // needs the network is told to connect — saying it of Documents sent the user away
            // from the one Records screen that works offline.
            return@map when {
                entry.route == Dest.Settings.route ->
                    entry.copy(status = "${roleLabel(session.role)} · appearance and security")
                // An action row, not a screen with details to fetch: its own line stands, and the
                // tap itself shows the offline page if the add flow needs the network.
                offlineRouteAvailable(entry.route) || entry.route == ADD_PERSON_ACTION -> entry
                else -> entry.copy(status = "Connect to view details", badge = null)
            }
        }
        val destination = summaryDestinations.firstOrNull { it.route == entry.route }
        when {
            destination != null && destination.visible(session::flag) -> key(entry.route) {
                val summary by featureLoad(session, if (destination == Dest.Documents) listOf("documents") else emptyList(), Unit) {
                    withTimeout(OfflinePolicy.READ_DEADLINE_MS) { summaryPermits.withPermit { moreRowSummary(repo, session, destination) } }
                }
                val loaded = summary?.getOrNull()
                entry.copy(
                    status = when {
                        summary == null -> "Loading summary…"
                        summary?.isFailure == true -> "Summary unavailable · open details"
                        else -> loaded
                    },
                    badge = if (destination == Dest.Connections) pendingConnectionBadge(loaded) else null,
                )
            }
            entry.route == Dest.Settings.route -> entry.copy(status = "${roleLabel(session.role)} · appearance and security")
            else -> entry
        }
    }
    MoreScreen(rows, groupOrder, onSelect, titleVariant = moreHeaderTitleVariant(rows))
}

internal suspend fun moreRowSummary(repo: DossierMDRepository, session: Session, destination: Dest): String {
    val family = session.activeFamilyId
    return when (destination) {
        Dest.Documents -> {
            // Server default is capped at 2,000; Android's current document endpoint lacks paging.
            // Includes grouped documents, so collections must NOT be added again.
            val loaded = repo.api.documents(family)
            val docs = loaded.distinctBy { it.id }
            if (loaded.size >= 2000) "At least ${docs.size} files"
            else "${docs.size} ${if (docs.size == 1) "file" else "files"} · ${formatBytes(docs.sumOf { it.size_bytes })}"
        }
        Dest.Connections -> {
            val connections = repo.api.connections(family)
            val incoming = connections.count { it.status == "pending" && it.direction == "incoming" }
            if (incoming > 0) "$incoming waiting on you"
            else {
                val accepted = connections.count { it.status == "accepted" }
                "$accepted connected ${if (accepted == 1) "family" else "families"}"
            }
        }
        Dest.Sharing -> {
            val count = repo.api.sharesOverview(family).items.count {
                it.kind in setOf("document_link", "report_link") && it.status == "active"
            }
            "$count active ${if (count == 1) "link" else "links"}"
        }
        Dest.Health -> {
            val self = session.selfMemberId
            if (self == null) "Link your profile to sync"
            else repo.api.healthSources(family, self).firstOrNull { it.member_id == self && it.kind == "google_health" }
                ?.last_synced_at?.let { "Last synced ${fmtDateTime(it)}" } ?: "No saved sync yet"
        }
        Dest.Integrations -> {
            val count = repo.api.integrations(family).count { it.status == "active" }
            "$count active ${if (count == 1) "connection" else "connections"}"
        }
        else -> error("No live summary for ${destination.route}")
    }
}


internal fun pendingConnectionBadge(summary: String?): String? = summary
    ?.takeIf { it.endsWith(" waiting on you") }
    ?.substringBefore(" ")
    ?.takeIf { (it.toIntOrNull() ?: 0) > 0 }
