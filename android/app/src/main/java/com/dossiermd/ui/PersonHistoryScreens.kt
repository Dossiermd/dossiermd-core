package com.dossiermd.ui

import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import com.dossiermd.data.*
import com.dossiermd.ui.design.TextButton
import java.time.LocalDate

/**
 * Split a `?metric=` SERIES key into the pair the editor needs. A custom series travels whole
 * ("other:Ketones") so the page can pre-name it — without the name, `valid` can never be satisfied
 * and Save stays dead. Twin of `seriesKeyOf` in the other direction.
 */
internal fun readingSeriesMetric(seriesKey: String): String =
    if (seriesKey.startsWith("other:")) "other" else seriesKey

internal fun readingSeriesCustom(seriesKey: String): String =
    if (seriesKey.startsWith("other:")) seriesKey.removePrefix("other:") else ""

/** Resolve the exact local person before starting any health read for a profile destination. */
@Composable
private fun LocalPersonDestination(repo: DossierMDRepository, session: Session, memberId: String,
    title: String, onBack: () -> Unit, content: @Composable (MemberDto) -> Unit) {
    key(repo, session.me.id, session.activeFamilyId, memberId) {
        var retry by remember { mutableIntStateOf(0) }
        val offline = OfflineState.offline
        val member by load(retry to offline) {
            if (offline) repo.api.members(session.activeFamilyId).firstOrNull { it.id == memberId }
            else repo.api.member(session.activeFamilyId, memberId)
        }
        val person = member?.getOrNull()
        if (person?.id == memberId && person.linked_unit_name == null) content(person)
        else ScreenColumn(title, onBack = onBack) {
            when {
                member == null -> MutedText("Loading person…")
                person?.id == memberId && person.linked_unit_name != null ->
                    MutedText("Health details are managed in ${person.linked_unit_name}. Open the local profile in that family to view its history or log readings.")
                else -> {
                    MutedText("Could not load this person. Try again.")
                    TextButton(onClick = { retry++ }) { Text("Try again") }
                }
            }
        }
    }
}

@Composable
fun PersonTimelineScreen(vm: MainViewModel, session: Session, memberId: String,
    onBack: () -> Unit, onNavigate: (String) -> Unit, today: LocalDate = LocalDate.now(displayZone())) {
    LocalPersonDestination(vm.repo, session, memberId, "Timeline", onBack) { person ->
        AllEntriesScreen(vm, session, onNavigate, today, memberId, person.display_name, onBack)
    }
}

@Composable
fun PersonReadingScreen(
    repo: DossierMDRepository,
    session: Session,
    memberId: String,
    onDone: () -> Unit,
    initialCapturedAt: java.time.Instant = java.time.Instant.now(),
    /** A SERIES key, so a custom series arrives whole: "other:Ketones", not "other". */
    initialMetric: String = "blood_pressure",
    cachedMembers: List<MemberDto> = emptyList(),
    /** Fired once a reading is stored (also when it was captured offline) — the shell marks the
     *  getting-started step done from here, since this is the only page that logs a reading. */
    onSaved: () -> Unit = {},
    /** One reading or the day sheet, and the launching chart's unit (null = remembered). */
    initialMode: MeasurementEntryMode = MeasurementEntryMode.SINGLE,
    initialUnit: String? = null,
    /** Opens another in-app route (the file importer), after the editor's own close guard. */
    onNavigate: (String) -> Unit = {},
) {
    key(repo, session.me.id, session.activeFamilyId, memberId, canEdit(session)) {
        if (!canEdit(session)) {
            ScreenColumn("Log a reading", onBack = onDone) { MutedText("This account has view-only access.") }
        } else {
            // Twin: iOS PersonSections.swift fixed-patient reading sheet identity. Restore the
            // header target with its fields, under the routed account/unit/person draft owner.
            var selectedMemberId by rememberSaveable(session.me.id, session.activeFamilyId, memberId) { mutableStateOf(memberId) }
            var retry by remember { mutableIntStateOf(0) }
            val offline = OfflineState.offline
            val cachedPerson = cachedMembers.firstOrNull { it.id == selectedMemberId }
            val members by load(
                listOf(
                    repo, session.me.id, session.activeFamilyId, selectedMemberId, retry, offline,
                    cachedMembers.map { it.id },
                ),
            ) {
                if (cachedPerson != null) cachedMembers else repo.api.members(session.activeFamilyId)
            }
            val roster = if (cachedPerson != null) cachedMembers else members?.getOrNull()
            val person = roster?.firstOrNull { it.id == selectedMemberId }
            when {
                person?.id == selectedMemberId && person.linked_unit_name == null -> {
                    AddMeasurementDialog(
                        selectedMemberId,
                        onDismiss = onDone,
                        onSave = {},
                        userId = session.me.id,
                        // An ordinary Save or Done returns; a kept-open save only notifies.
                        onCreated = onDone,
                        onReadingSaved = onSaved,
                        initialMode = initialMode,
                        initialUnit = initialUnit,
                        importRoute = if (session.flag("integration_file_import"))
                            measurementImportPath(selectedMemberId, initialMetric) else null,
                        onImport = onNavigate,
                        defaultMetric = readingSeriesMetric(initialMetric),
                        defaultCustom = readingSeriesCustom(initialMetric),
                        memberName = person.display_name,
                        memberOptions = roster.orEmpty().filter { it.linked_unit_name == null },
                        onMemberChange = { selectedMemberId = it },
                        unitName = session.me.units.find { it.id == session.activeFamilyId }?.name,
                        repo = repo,
                        familyId = session.activeFamilyId,
                        initialCapturedAt = initialCapturedAt,
                        // Blood-glucose default unit follows the account's country.
                        country = session.me.country,
                        me = session.me,
                    )
                }
                members == null -> {
                    // The form follows this read; a quick-add launch waits for it (FocusHandoff.kt).
                    HoldRoutedQuickAdd()
                    ScreenColumn("Log a reading", onBack = onDone) {
                        MutedText("Loading person…")
                    }
                }
                person?.id == selectedMemberId && person.linked_unit_name != null ->
                    ScreenColumn("Log a reading", onBack = onDone) {
                        MutedText(
                            "Health details are managed in ${person.linked_unit_name}. " +
                                "Open the local profile in that family to log readings.",
                        )
                    }
                else -> ScreenColumn("Log a reading", onBack = onDone) {
                    MutedText("Could not load this person. Try again.")
                    TextButton(onClick = { retry++ }) { Text("Try again") }
                }
            }
        }
    }
}
