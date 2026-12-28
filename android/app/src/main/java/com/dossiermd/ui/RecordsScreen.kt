package com.dossiermd.ui

import com.dossiermd.data.historyPage
import android.net.Uri
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MemberDto
import com.dossiermd.data.Session
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.ReadFact
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.allKnown
import com.dossiermd.ui.design.map
import com.dossiermd.ui.design.orThrow
import com.dossiermd.ui.design.readFact
import com.dossiermd.ui.theme.Space
import kotlinx.coroutines.withTimeout

/** Records — the selected person's dossier. */

/** A Records row's one line when no live summary exists. Describes the CONTENT, not the screen. */
internal fun recordsDescription(dest: Dest): String = when (dest) {
    Dest.MedicalHistory -> "Conditions, procedures and past care"
    Dest.Hubs -> "Condition trackers"
    Dest.Allergies -> "Allergies and intolerances"
    Dest.Immunizations -> "Vaccines and what's due"
    Dest.Screening -> "Checks due for this person"
    Dest.Labs -> "Results and reference ranges"
    Dest.Documents -> "Scans, uploads and reports"
    Dest.Inbox -> "Forwarded emails waiting to be filed"
    Dest.Genetics -> "Recorded variants"
    Dest.History -> "Hereditary conditions in the family"
    Dest.CareTeam -> "Doctors and clinics"
    Dest.Insurance -> "Policies and claims"
    Dest.Travel -> "Vaccines and advice for trips"
    else -> dest.label
}

@Composable
internal fun RecordsScreen(
    repo: DossierMDRepository,
    session: Session,
    memberId: String?,
    member: MemberDto?,
    solo: Boolean,
    onOpen: (String) -> Unit,
) = androidx.compose.runtime.key(repo, session.me.id, session.activeFamilyId, memberId, session.flag("email_in")) {
    val fid = session.activeFamilyId
    var retry by remember { mutableStateOf(0) }
    val records by featureLoad(session, emptyList(), listOf(fid, memberId, retry)) {
        memberId?.let { readRecordsOrSaved(repo.api, fid, it) } ?: throw java.io.IOException("No person selected")
    }
    // SupplementsRefresh (a quick-add dose, a realtime supplements change) re-reads behind the
    // strip, as the person page's Meds tab does, so "Current medicines" never lags a change.
    val medications by load(listOf(fid, memberId, retry, "medication", SupplementsRefresh.version)) {
        if (!session.flag("medications")) emptyList()
        else memberId?.let { repo.api.supplements(fid, it, includeInactive = false, kind = "medication") } ?: throw java.io.IOException("No person selected")
    }
    val labs by featureLoad(session, listOf("labs"), listOf(fid, memberId, retry, "labs")) {
        if (!session.flag("labs")) emptyList() else memberId?.let { repo.api.labPanels(fid, it, 1).historyPage().items } ?: emptyList()
    }
    // Reused, not re-derived: the same row summary More's Data group shows for
    // Documents, loaded only while the row is actually visible and bounded the way
    // MoreLiveSummaries bounds every such read. One read needs no permit pool, only the deadline.
    val documentsVisible = Dest.Documents.visible(session::flag)
    val documents by featureLoad(session, listOf("documents"), listOf(fid, retry, "documents", documentsVisible, DocumentsRefresh.version)) {
        if (!documentsVisible) "" else withTimeout(OfflinePolicy.READ_DEADLINE_MS) {
            moreRowSummary(repo, session, Dest.Documents)
        }
    }
    val inboxVisible = canEdit(session) && Dest.Inbox.visible(session::flag)
    val inboxCounts by featureLoad(session, listOf("email_in"), listOf(fid, retry, inboxVisible, InboxRefresh.version)) {
        if (inboxVisible) repo.api.inboxCounts(fid) else null
    }
    val inboxWaiting = inboxCounts?.getOrNull()?.let(::inboxAttentionCount)
    // ReadFact: a pending/failed records read must render "Loading…"/"Summary unavailable" below,
    // never fall through as an empty conditions/allergies list (ReadHonestyRatchetTest).
    // A saved copy that may lack the oldest records gives no summary and no count.
    val recordsIncomplete = records?.getOrNull()?.complete == false
    val recordsFact = if (recordsIncomplete) ReadFact.Unavailable(null) else records.readFact().map { it.rows }
    val openConditionsFact = recordsFact.map { list -> list.filter { it.record_type == "condition" && it.ended_on == null }.map { it.title } }
    val allergiesFact = recordsFact.map { list -> list.filter { it.record_type in listOf("allergy", "intolerance") && it.ended_on == null }.map { it.title } }
    val medicationsFact = medications.readFact().map { list -> list.filter { it.active && !it.course_complete }.map { it.name } }
    val documentsFact = documents.readFact()
    fun liveStatus(dest: Dest): String = when (dest) {
        Dest.MedicalHistory -> when (val f = openConditionsFact) {
            ReadFact.Pending -> "Loading summary…"
            is ReadFact.Unavailable -> "Summary unavailable · open details"
            is ReadFact.Known -> if (f.value.isEmpty()) "No open conditions recorded"
                else f.value.take(2).joinToString(", ") + if (f.value.size > 2) " +${f.value.size - 2}" else ""
        }
        Dest.Allergies -> when (val f = allergiesFact) {
            ReadFact.Pending -> "Loading summary…"
            is ReadFact.Unavailable -> "Summary unavailable · open details"
            is ReadFact.Known -> if (f.value.isEmpty()) "No allergies recorded" else f.value.joinToString(", ")
        }
        Dest.Labs -> when {
            labs == null -> "Loading summary…"
            labs?.isFailure == true -> "Summary unavailable · open details"
            else -> labs?.getOrNull()?.firstOrNull()?.let { "${it.panel_name} · ${fmtShortDate(it.collected_on)}" } ?: "No lab panels recorded"
        }
        Dest.Documents -> when (val f = documentsFact) {
            ReadFact.Pending -> "Loading summary…"
            is ReadFact.Unavailable -> "Summary unavailable · open details"
            is ReadFact.Known -> f.value
        }
        Dest.Inbox -> when {
            inboxCounts == null -> "Loading summary…"
            inboxCounts?.isFailure == true -> "Summary unavailable · open details"
            else -> homeInboxLine(inboxWaiting ?: 0) ?: "Nothing to file"
        }
        else -> recordsDescription(dest)
    }
    val entries = recordsGroups.flatMap { group ->
        group.dests.filter { it.placement == NavPlacement.PRIMARY && navItemAvailable(it, session::flag, soloMembers(session.usage), soloUsers(session.usage)) && (it != Dest.Inbox || inboxVisible) }.map { dest ->
            HubEntry(route = dest.route, label = dest.label, icon = dest.icon, group = group.title.orEmpty(), status = liveStatus(dest),
                badge = if (dest == Dest.Inbox && inboxWaiting != null && inboxWaiting > 0) {
                    if (inboxWaiting > 99) "99+" else inboxWaiting.toString()
                } else null,
                badgeDescription = if (dest == Dest.Inbox && inboxWaiting != null && inboxWaiting > 0) waitingLabel(inboxWaiting) else null,
            )
        }
    }
    val firstName = member?.display_name?.substringBefore(" ")
    IndexScreen(
        title = "Records",
        intro = if (solo) "Your health record" else "${firstName ?: "This person"}'s health record",
        entries = entries,
        groupOrder = recordsGroups.mapNotNull { it.title },
        onSelect = onOpen,
    ) {
        RecordsStrip(openConditionsFact, allergiesFact, medicationsFact, recordsIncomplete, memberId = memberId, medicationsEnabled = session.flag("medications"), onOpen = onOpen, onRetry = { retry++ })
        if (memberId != null) {
            SectionCard {
                RowItem(
                    title = "Profile & emergency info",
                    subtitle = "Details, emergency contacts and relationships",
                    onClick = { onOpen("person/$memberId") },
                    showDivider = false,
                )
            }
        }
    }
}

/**
 * The strip's headline counts — Conditions, Allergies, and Current medicines when medications
 * are switched on — reusing the shared [StatCard] tile so a tap opens the matching Records leaf
 * for the SELECTED PERSON (`medical-history/{m}`, `allergies/{m}`, `medications/{m}`).
 *
 * The facts share ONE gate ([allKnown]) rather than independent ones per cell: a strip with two
 * real numbers and a third stuck on a spinner or an error reads as broken, and a retry here
 * re-runs every read behind it anyway ([RecordsScreen]'s `retry` key). At large font scale the
 * cells stack — three cards abreast at 2x type would each be a sliver.
 *
 * [medicationsEnabled] false (the operator flag off, or the person hid the page) OMITS the
 * "Current medicines" cell rather than gating on it: `medications` then loads an empty list by
 * design (never reads `/supplements`), and showing that as "0" would state a fact nobody read —
 * the strip must never claim a count for a page the reader cannot even open.
 */
@Composable
private fun RecordsStrip(
    conditions: ReadFact<List<String>>,
    allergies: ReadFact<List<String>>,
    medications: ReadFact<List<String>>,
    recordsIncomplete: Boolean,
    memberId: String?,
    medicationsEnabled: Boolean,
    onOpen: (String) -> Unit,
    onRetry: () -> Unit,
) {
    val gate = allKnown(*listOfNotNull(conditions.takeUnless { recordsIncomplete }, allergies.takeUnless { recordsIncomplete },
        medications.takeIf { medicationsEnabled }).toTypedArray())
    when (gate) {
        ReadFact.Pending -> MutedText("Loading…")
        is ReadFact.Unavailable -> SectionReadError("Couldn't load this record.", onRetry = onRetry)
        is ReadFact.Known -> {
            val cells = buildList {
                add(Triple("Conditions", if (recordsIncomplete) "—" else conditions.orThrow().size.toString(), Dest.MedicalHistory))
                add(Triple("Allergies", if (recordsIncomplete) "—" else allergies.orThrow().size.toString(), Dest.Allergies))
                if (medicationsEnabled) add(Triple("Current medicines", medications.orThrow().size.toString(), Dest.MedsHub))
            }
            fun personRoute(dest: Dest) = memberId?.let { "${dest.route}/${Uri.encode(it)}" } ?: dest.route
            if (LocalDensity.current.fontScale > 1.3f) {
                Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(Space.rowCardGap)) {
                    cells.forEach { (label, count, dest) ->
                        StatCard(label, count, dest.icon, onClick = { onOpen(personRoute(dest)) }, onClickLabel = "Open $label")
                    }
                }
            } else {
                // One height for the row: "Current medicines" wraps to two lines, and its cell alone
                // grew taller (TodayQuickLog's tiles do the same).
                Row(Modifier.fillMaxWidth().height(IntrinsicSize.Min), horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap)) {
                    cells.forEach { (label, count, dest) ->
                        StatCard(label, count, dest.icon, Modifier.weight(1f).fillMaxHeight(), onClick = { onOpen(personRoute(dest)) }, onClickLabel = "Open $label")
                    }
                }
            }
        }
    }
}
