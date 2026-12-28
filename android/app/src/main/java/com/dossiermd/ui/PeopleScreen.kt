package com.dossiermd.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.dossiermd.data.*
import com.dossiermd.ui.design.*
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.theme.*

/** Household directory; the graph remains available from its header. */
@Composable
fun PeopleScreen(
    vm: MainViewModel,
    session: Session,
    onOpenPerson: (String) -> Unit,
    onOpenTree: () -> Unit,
    detail: @Composable (String) -> Unit,
    onAddPerson: () -> Unit = onOpenTree,
    /** Global search. Null where the caller has nowhere to send it (a standalone render). */
    onOpenSearch: (() -> Unit)? = null,
    /** The caregiver overview — People's household view, per frame v3-58. */
    onOpenCaregiver: (() -> Unit)? = null,
) {
    // Dispose the whole directory/detail owner, including open drafts and action scopes,
    // when identity or effective capabilities change; hiding write buttons is not enough.
    key(session.me.id, session.activeFamilyId, vm.repo, session.role, canManage(session), canEdit(session)) {
        PeopleDirectory(vm, session, onOpenPerson, onOpenTree, detail, onAddPerson, onOpenSearch, onOpenCaregiver)
    }
}

@Composable
private fun PeopleDirectory(
    vm: MainViewModel,
    session: Session,
    onOpenPerson: (String) -> Unit,
    onOpenTree: () -> Unit,
    detail: @Composable (String) -> Unit,
    onAddPerson: () -> Unit,
    onOpenSearch: (() -> Unit)?,
    onOpenCaregiver: (() -> Unit)?,
) {
    val fid = session.activeFamilyId
    var refresh by remember { mutableIntStateOf(0) }
    val members by load(listOf(fid, refresh, MembersRefresh.version)) { vm.repo.api.members(fid) }
    val notifications by load(fid to refresh) { vm.repo.api.notifications(fid) }
    var selected by rememberSaveable(fid) { mutableStateOf<String?>(null) }
    val twoPane = isTwoPane()
    // Read-safe: the list shows its own read state.
    val people = members?.getOrNull().orEmpty()
    val unread = notifications?.getOrNull()?.filter { !it.read }
    val rosterResolved = members?.isSuccess == true
    val validatedSelection = selected?.takeIf { id -> rosterResolved && people.any { it.id == id } }
    // A restored ID may await its first roster response, but never render before validation.
    // Failure or confirmed omission invalidates the saved ID, not just the visible detail.
    SideEffect {
        if (members != null && selected != validatedSelection) selected = validatedSelection
    }
    val canAdd = canAddDirectoryPerson(session, people.isEmpty())
    if (!rosterResolved || people.isEmpty()) {
        PeopleDirectoryState(
            loading = members == null,
            failed = members?.isFailure == true,
            canAdd = canAdd,
            canEdit = canEdit(session),
            // Suspend the known-offline short-circuit first, or the reissued roster read is
            // failed inside the app and "Try again" can only repeat itself.
            onRetry = { OfflineState.retry(); refresh++ },
            onAddPerson = onAddPerson,
            onOpenTree = onOpenTree,
        )
        return
    }
    ListDetailLayout(
        list = {
            LazyScreenColumn(
                "People",
                intro = if (members?.isSuccess == true) {
                    peopleAttentionSummary(people.map { it.id }.toSet(), notifications)
                } else null,
                trailing = {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        // The caregiver overview is drawn under People (frame v3-58) and was
                        // reachable only from an adherence notification — the row appears once
                        // there is more than one person to summarise, which is the only case in
                        // which four numbers per person say anything.
                        if (onOpenCaregiver != null && session.flag("caregiver") && people.size > 1) {
                            TextButton(onClick = onOpenCaregiver) { Text("Overview") }
                        }
                        TextButton(onClick = onOpenTree) { Text("Family tree") }
                        if (onOpenSearch != null) ShellFindActions(onSearch = onOpenSearch)
                    }
                },
                // "Add a person" was only ever offered by the EMPTY directory and by the tree's
                // own footer, so a household that already had someone in it had no first-level
                // way to add the next one. The footer is where this
                // app puts a screen's primary action, and it carries the same words the empty
                // state and the tree use for the same thing.
                footer = if (canAdd) ({
                    Button(onClick = onAddPerson, modifier = Modifier.weight(1f)) { Text("Add a person") }
                }) else null,
                titleVariant = ScreenTitleVariant.PROMINENT,
            ) {
                items(people, key = { it.id }) { person ->
                    PeopleCard(vm.repo, session, person, unread?.count { it.member_id == person.id }, validatedSelection == person.id) {
                        if (twoPane) selected = person.id else onOpenPerson(person.id)
                    }
                }
            }
        },
        detail = {
            val id = validatedSelection
            if (id == null) CentredState { Text("Select a person", style = MaterialTheme.typography.headlineSmall) }
            else key(id) { detail(id) }
        },
    )
}

@Composable
private fun PeopleCard(repo: DossierMDRepository, session: Session, person: MemberDto, reminders: Int?, selected: Boolean, onClick: () -> Unit) {
    val fid = session.activeFamilyId
    val self = person.id == session.selfMemberId
    val today = java.time.LocalDate.now(displayZone())
    val preferred = peoplePreferredMetric(person, self, today)
    val linked = person.linked_unit_name != null
    val useSleep = self && session.flag("sleep")
    val medicationEnabled = session.flag("medications")
    val supplementEnabled = session.flag("supplements")
    // Keyed on the display-unit preferences too, so a Settings change re-reads in the new unit.
    val reading by load(listOf(fid, person.id, preferred, session.me.unit_system, session.me.country, session.me.temperature_unit)) {
        if (linked) null else readPeoplePrimary(repo, fid, person, preferred, session.me)
    }
    val secondFact by load(listOf(fid, person.id, useSleep, medicationEnabled, supplementEnabled, today)) {
        if (linked) null else kotlinx.coroutines.withTimeout(com.dossiermd.data.offline.OfflinePolicy.READ_DEADLINE_MS) {
            when {
                useSleep -> {
                    val night = repo.api.sleepEntries(fid, person.id, limit = 1).filter { it.member_id == person.id }.maxByOrNull { it.night_of }
                    PeopleSummaryFact("Sleep", night?.let(::sleepDurationText) ?: "None yet")
                }
                medicationEnabled || supplementEnabled -> {
                    // Online this stays network-first; offline the banner dates the saved regimen copy.
                    val rows = repo.api.supplements(fid, person.id)
                    PeopleSummaryFact("Doses due", peopleDosesDue(rows, person.id, medicationEnabled, supplementEnabled).toString())
                }
                else -> PeopleSummaryFact("Profile", "View")
            }
        }
    }
    val records by featureLoad(session, emptyList(), fid to person.id) {
        if (person.linked_unit_name != null) emptyList() else kotlinx.coroutines.withTimeout(com.dossiermd.data.offline.OfflinePolicy.READ_DEADLINE_MS) {
            repo.api.records(fid, person.id, limit = 1000)
        }
    }
    Card(
        onClick = onClick,
        modifier = Modifier.fillMaxWidth().semantics { this.selected = selected },
        shape = CardShape,
        border = BorderStroke(1.dp, if (selected) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.outlineVariant),
        colors = CardDefaults.cardColors(containerColor = if ((reminders ?: 0) > 0) toneTint(Tone.OCHRE) else MaterialTheme.colorScheme.surface),
    ) {
        Column(Modifier.padding(horizontal = Space.cardPaddingH, vertical = Space.cardPaddingV), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                MemberAvatar(repo, fid, person.id, person.display_name, person.has_photo, size = Space.iconTile, photoScanStatus = person.photo_scan_status)
                Column(Modifier.weight(1f)) {
                    Text(person.display_name, style = MaterialTheme.typography.titleSmall)
                    peopleCompactSubtitle(person, self, today).takeIf { it.isNotBlank() }?.let {
                        Text(it, style = MaterialTheme.typography.bodySmall)
                    }
                }
                if ((reminders ?: 0) > 0) {
                    StatusTag(if (reminders == 1) "Needs a look" else "$reminders need attention", Tone.OCHRE)
                }
            }
            if (person.linked_unit_name != null) {
                Text("Shared from ${person.linked_unit_name}", style = MaterialTheme.typography.bodySmall)
            } else {
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                val primary = reading?.getOrNull()
                val secondary = secondFact?.getOrNull()
                val count = records?.getOrNull()?.size
                val facts = listOf(
                    PeopleSummaryFact(primary?.label ?: if (preferred == "blood_pressure") "BP" else prettyMetric(preferred, null),
                        primary?.value ?: if (reading == null) "Loading…" else "Unavailable"),
                    PeopleSummaryFact(secondary?.label ?: if (useSleep) "Sleep" else if (medicationEnabled || supplementEnabled) "Doses due" else "Profile",
                        secondary?.value ?: if (secondFact == null) "Loading…" else "Unavailable"),
                    PeopleSummaryFact("Records", count?.let { if (it >= 1000) "1000+" else it.toString() }
                        ?: if (records == null) "Loading…" else "Unavailable"),
                )
                if (androidx.compose.ui.platform.LocalDensity.current.fontScale >= 1.6f) {
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        facts.forEach { PeopleFact(it.label, it.value, Modifier.fillMaxWidth()) }
                    }
                } else Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    facts.forEach { PeopleFact(it.label, it.value, Modifier.weight(1f)) }
                }
            }
        }
    }
}

@Composable
private fun PeopleFact(label: String, value: String, modifier: Modifier) {
    Column(modifier) {
        Text(label.uppercase(), style = MaterialTheme.typography.labelSmall.copy(letterSpacing = 0.63.sp), color = MaterialTheme.colorScheme.onSurfaceVariant)
        Text(value, style = MaterialTheme.typography.titleSmall.tabular())
    }
}

/** Unknown notification state must never become a reassuring zero. */
internal fun peopleAttentionSummary(rosterIds: Set<String>, notifications: Result<List<NotificationOut>>?): String {
    val attention = when {
        notifications == null -> "Loading attention…"
        notifications.isFailure -> "Attention unavailable"
        else -> "${notifications.getOrThrow().asSequence().filter { !it.read }
            .mapNotNull { it.member_id }.filter { it in rosterIds }.distinct().count()} need attention"
    }
    return "${rosterIds.size} tracked · $attention"
}
