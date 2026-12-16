package com.dossiermd.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.sp
import androidx.compose.ui.text.TextStyle
import com.dossiermd.ui.design.DossierScreen
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.ValueUnit
import com.dossiermd.ui.theme.CardShape
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowRight
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import kotlinx.coroutines.launch
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.RecordOut
import com.dossiermd.ui.theme.Tone
import com.dossiermd.data.Session
import com.dossiermd.data.SupplementOut

// Mirrors web FREQUENCY_LABELS (web/src/lib/supplements.ts) for the compact "taking" lists.
private val FREQUENCY_LABELS = mapOf(
    "daily" to "Daily",
    "twice_daily" to "Twice daily",
    "thrice_daily" to "Three times daily",
    "weekly" to "Weekly",
    "as_needed" to "As needed",
)

private fun doseText(dose: Double?, unit: String?): String? {
    if (dose == null) return null
    val d = if (dose % 1.0 == 0.0) dose.toInt().toString() else dose.toString()
    return d + (unit?.takeIf { it.isNotBlank() }?.let { " $it" } ?: "")
}

/** A "taking" row's today line, shared by both of this screen's lists. A day the schedule skips
 *  (decided on the schedule's own day — [isDueToday], never the server's `due_today`) has nothing
 *  due: "Not due today", never "0/1". */
private fun takingStatus(s: SupplementOut, todayIso: String): String = when {
    s.target_per_day != null && !isDueToday(s, todayIso) -> "Not due today"
    s.target_per_day != null -> "${s.doses_today}/${s.target_per_day} today"
    else -> FREQUENCY_LABELS[s.frequency] ?: s.frequency
}

private fun ageYears(birthDate: String?, today: java.time.LocalDate): Int? {
    if (birthDate.isNullOrBlank()) return null
    return runCatching {
        val b = java.time.LocalDate.parse(birthDate)
        val t = today
        var a = t.year - b.year
        if (t.monthValue < b.monthValue || (t.monthValue == b.monthValue && t.dayOfMonth < b.dayOfMonth)) a -= 1
        a
    }.getOrNull()
}

private fun greeting(h: Int): String {
    return if (h < 12) "Good morning" else if (h < 18) "Good afternoon" else "Good evening"
}

/**
 * Personal at-a-glance health snapshot for the logged-in user's own "self" member — the home
 * landing. Mirrors web `MePage`. Distinct from the household `TodayScreen` (the Today tab; Me is
 * indexed under More › System and lights Today). Reuses MemberAvatar, StatCard,
 * MeasurementSparklines and the shared cards rather than rebuilding.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun MeScreen(
    vm: MainViewModel, session: Session,
    onOpenPerson: (String) -> Unit,
    onOpenMedications: (String) -> Unit,
    onOpenSupplements: (String) -> Unit,
    onOpenAllergies: (String) -> Unit,
    onOpenCalendar: (String) -> Unit,
    onOpenMeasurements: (String) -> Unit,
    onOpenHistory: (String) -> Unit,
    onOpenDocuments: (String) -> Unit,
    onOpenImmunizations: (String) -> Unit,
    onOpenDashboard: () -> Unit,
    onOpenSleep: (String) -> Unit = onOpenMeasurements,
    today: java.time.LocalDate = java.time.LocalDate.now(displayZone()),
    hour: Int = java.time.LocalTime.now(displayZone()).hour,
    onOpenMemberSection: ((String, String) -> Unit)? = null,
) {
    RegimenDisplayOwner(vm.repo, session, !vm.locked) {
        MeScreenContent(vm, session, onOpenPerson, onOpenMedications, onOpenSupplements, onOpenAllergies, onOpenCalendar, onOpenMeasurements, onOpenHistory, onOpenDocuments, onOpenImmunizations, onOpenDashboard, onOpenSleep, today, hour, onOpenMemberSection)
    }
}

@Composable
private fun MeScreenContent(
    vm: MainViewModel, session: Session,
    onOpenPerson: (String) -> Unit,
    onOpenMedications: (String) -> Unit,
    onOpenSupplements: (String) -> Unit,
    onOpenAllergies: (String) -> Unit,
    onOpenCalendar: (String) -> Unit,
    onOpenMeasurements: (String) -> Unit,
    onOpenHistory: (String) -> Unit,
    onOpenDocuments: (String) -> Unit,
    onOpenImmunizations: (String) -> Unit,
    onOpenDashboard: () -> Unit,
    onOpenSleep: (String) -> Unit = onOpenMeasurements,
    today: java.time.LocalDate = java.time.LocalDate.now(displayZone()),
    hour: Int = java.time.LocalTime.now(displayZone()).hour,
    onOpenMemberSection: ((String, String) -> Unit)? = null,
) {
    val repo = vm.repo
    val fid = session.activeFamilyId
    val membersState by load(fid) { repo.api.members(fid) }
    if (membersState == null) {
        DossierScreen { repeat(3) { Card(Modifier.fillMaxWidth().height(if(it == 0) 84.dp else 104.dp)) {} }; MutedText("Loading your profile…") }
        return
    }
    val me = meProfile(membersState?.getOrNull().orEmpty(), session.me.id)
    if (me == null) {
        DossierScreen {
            MutedText(if(membersState?.isFailure == true) "Couldn't load your profile." else "No personal profile is linked to this account.")
            OutlinedButton(onClick = onOpenDashboard) { Text("Open household") }
        }
        return
    }
    if (me.linked_unit_name != null) {
        DossierScreen {
            MutedText("Your health details are managed in ${me.linked_unit_name}.")
            OutlinedButton(onClick = { onOpenPerson(me.id) }) { Text("Open profile") }
        }
        return
    }
    val meId = me.id
    // These cards describe this signed-in profile, independently of the household selector.
    fun memberAction(section: String, fallback: (String) -> Unit): () -> Unit = {
        if (onOpenMemberSection != null) onOpenMemberSection(meId, section) else fallback(meId)
    }
    val openMedications = memberAction("medications", onOpenMedications)
    val openSupplements = memberAction("supplements", onOpenSupplements)
    val openAllergies = memberAction("allergies", onOpenAllergies)
    val openHistory = memberAction("medical-history", onOpenHistory)
    val openImmunizations = memberAction("immunizations", onOpenImmunizations)
    val medsEnabled = session.flag("medications")
    val suppsEnabled = session.flag("supplements")
    val sleepEnabled = session.flag("sleep")
    // Bumped by the "Try again" on any card whose read failed — the four reads below are the
    // ones whose emptiness would otherwise be reported as a fact about the person.
    var readRefresh by remember(meId) { mutableStateOf(0) }
    // SupplementsRefresh: a dose logged from the quick-add sheet (or a realtime change) updates
    // "n/target today" here too — web invalidates ["supplements"] the same way.
    val suppRefresh = SupplementsRefresh.version
    val meds by load(listOf(fid, meId, medsEnabled, readRefresh, suppRefresh)) { if(medsEnabled) repo.api.supplements(fid, meId, kind = "medication") else emptyList() }
    val supps by load(listOf(fid, meId, suppsEnabled, readRefresh, suppRefresh)) { if(suppsEnabled) repo.api.supplements(fid, meId, kind = "supplement") else emptyList() }
    val records by featureLoad(session, emptyList(), Triple(fid, meId, readRefresh)) { repo.api.records(fid, meId) }
    val events by load(Triple(fid, meId, readRefresh)) { repo.api.events(fid, meId) }
    val summaryReadings by load(listOf(fid, meId, today, displayZone().id)) { loadMeSummaryReadings(repo, fid, meId, today) }
    val sleepEntries by load(Triple(meId, today, sleepEnabled)) {
        if (sleepEnabled) repo.api.sleepEntries(fid, memberId = meId,
            start = today.minusDays(BASELINE_WINDOW_DAYS.toLong()).toString(), end = today.toString()) else emptyList()
    }
    val checkins by load(meId to today) { if(session.flag("assessments")) repo.api.assessments(fid, memberId = meId, questionnaireKey = "readiness_checkin", limit = 10) else emptyList() }
    var expanded by remember(meId) { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    var favRefresh by remember { mutableStateOf(0) }
    val ranges by load(meId to favRefresh) { repo.api.metricRanges(fid, meId) }
    val activeMeds = meds?.getOrNull().orEmpty().filter { it.active && !it.course_complete && aggregateRegimenVisible(it, session.selfMemberId, !vm.locked, false) }
    val activeSupps = supps?.getOrNull().orEmpty().filter { it.active && !it.course_complete && aggregateRegimenVisible(it, session.selfMemberId, !vm.locked, false) }
    val allergyRecords = records?.getOrNull().orEmpty().filter { it.record_type in listOf("allergy", "intolerance") && it.ended_on == null }
    val upcoming = events?.getOrNull().orEmpty().filter { it.status == "scheduled" && it.scheduled_for >= today.toString() }.sortedBy { it.scheduled_for }
    val nextAppt = upcoming.firstOrNull { it.event_type in listOf("appointment", "test") }
    val vitals = meVitals(summaryReadings?.getOrNull().orEmpty(), sleepEntries?.getOrNull().orEmpty(), today, session.me)
    DossierScreen(contentSpacing = 11.dp) {
        measurementExclusionNote(summaryReadings?.getOrNull().orEmpty())?.let { MutedText(it) }
        SectionCard(onClick = { onOpenPerson(meId) }) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(14.dp), verticalAlignment = Alignment.CenterVertically) {
                MemberAvatar(repo, fid, me.id, me.display_name, me.has_photo, size = 52.dp, photoScanStatus = me.photo_scan_status)
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    SectionLabel(greeting(hour), tone = Tone.TEAL)
                    Text(me.display_name, style = MaterialTheme.typography.headlineMedium)
                    MutedText(listOfNotNull(ageYears(me.birth_date, today)?.toString(), me.sex?.takeIf { it != "unknown" }?.replaceFirstChar { it.uppercase() },
                        me.birth_date?.takeIf { it.length >= 4 }?.let { "b. ${it.take(4)}" }).joinToString(" · ").ifBlank { "Your health at a glance" })
                }
                Icon(Icons.AutoMirrored.Outlined.KeyboardArrowRight, contentDescription = "Full profile", tint = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
        ReadinessCard(summaryReadings?.getOrDefault(emptyList()), sleepEntries?.getOrDefault(emptyList()), checkins?.getOrNull(), compact = true, on = today.toString())
        val tiles = buildList {
            if (medsEnabled) add(MeCount("Medications", if(meds?.isSuccess == true) activeMeds.size.toString() else "—", "active", openMedications))
            if (suppsEnabled) add(MeCount("Supplements", if(supps?.isSuccess == true) activeSupps.size.toString() else "—", "active", openSupplements))
            add(MeCount("Allergies", if(records?.isSuccess == true) allergyRecords.size.toString() else "—", "", openAllergies))
            add(MeCount("Next appt.", nextAppt?.let { fmtShortDate(it.scheduled_for) } ?: "—", "") { onOpenCalendar(meId) })
        }
        tiles.chunked(if(LocalDensity.current.fontScale >= 1.6f) 1 else 2).forEach { row ->
            Row(Modifier.fillMaxWidth().height(IntrinsicSize.Max), horizontalArrangement = Arrangement.spacedBy(9.dp)) {
                row.forEach { tile -> MeCountTile(tile, Modifier.weight(1f).fillMaxHeight()) }
            }
        }
        SectionCard("Latest vitals", action = { TextButton(onClick = { onOpenMeasurements(meId) }) { Text("View all") } }) {
            vitals.filter { it.key != "sleep" || sleepEnabled }.forEach { vital ->
                MeVitalRow(vital, onOpen = { if(vital.key == "sleep") onOpenSleep(meId) else onOpenMeasurements(meId) })
            }
            if(summaryReadings?.isFailure == true || sleepEntries?.isFailure == true) MutedText("Some vitals couldn't be loaded. Open the full view to retry.")
        }
        if(medsEnabled || suppsEnabled) SectionCard("Taking") {
            val taking = activeMeds.map { it to "Medication" } + activeSupps.map { it to "Supplement" }
            when {
                (medsEnabled && meds == null) || (suppsEnabled && supps == null) -> MutedText("Loading your regimen…")
                meds?.isFailure == true || supps?.isFailure == true -> MutedText("Your regimen couldn't be loaded. Open Medications or Supplements to retry.")
                taking.isEmpty() -> MutedText("No active medications or supplements.")
                else -> taking.forEach { (item, kind) ->
                    RowItem(item.name + (doseText(item.dose, item.dose_unit)?.let { " · $it" } ?: ""), listOfNotNull(kind, if (item.exclude_from_processing) "Kept private" else null).joinToString(" · "),
                        onClick = if(kind == "Medication") openMedications else openSupplements,
                        trailing = { Text(takingStatus(item, today.toString()),
                            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) })
                }
            }
        }
        TextButton(onClick = { expanded = !expanded }, modifier = Modifier.fillMaxWidth()) { Text(if(expanded) "Less on Me" else "More about your health") }
        if(expanded) {
            val measurements by load(listOf(Triple(meId, "all-metrics", readRefresh), displayZone().id)) { repo.measurements(fid, meId) }
            SectionCard("Pinned & recent metrics") {
                ListState(measurements, empty = "No readings yet.", onRetry = { readRefresh++ }) { readings -> MeasurementSparklines(readings,
                    me = session.me, repo = repo, familyId = fid,
                    onPick = { onOpenMeasurements(meId) }, overrides = ranges?.getOrNull().orEmpty(),
                    onToggleFavorite = if(canEdit(session)) { mt, cm, fav -> scope.launch {
                        runCatching { repo.api.setMetricFavorite(fid, com.dossiermd.data.MetricRangeFavorite(meId, mt, cm, fav)) }; favRefresh++
                    } } else null)
                }
            }
            if(medsEnabled) TakingCard("Medications", activeMeds, "No active medications.", openMedications,
                readFailed = meds?.isFailure == true, onRetry = { readRefresh++ }, todayIso = today.toString())
            if(suppsEnabled) TakingCard("Supplements", activeSupps, "No active supplements.", openSupplements,
                readFailed = supps?.isFailure == true, onRetry = { readRefresh++ }, todayIso = today.toString())
            SectionCard("Upcoming", action = { TextButton(onClick = { onOpenCalendar(meId) }) { Text("Calendar") } }) {
                RegimenDisplayFeedback(upcoming.take(5).any { it.supplement_id != null })
                if(upcoming.isEmpty()) {
                    if(events?.isFailure == true) SectionReadError("Your calendar could not be loaded, so nothing is listed here.", onRetry = { readRefresh++ })
                    else MutedText("Nothing scheduled.")
                }
                upcoming.take(5).forEach { event -> RowItem(LocalRegimenEventDisplay.current(event).title.ifBlank { event.event_type }, listOfNotNull(fmtDate(event.scheduled_for), if (LocalRegimenEventDisplay.current(event).keptPrivate) "Kept private" else null).joinToString(" · "), onClick = { onOpenCalendar(meId) }) }
            }
            SectionCard("Allergies & intolerances", action = { TextButton(onClick = openAllergies) { Text("Manage") } }) {
                // "None recorded." about an allergy is the one empty state that can get someone
                // hurt if it is really a failed read, so it is said only after a successful one.
                if(allergyRecords.isEmpty()) {
                    if(records?.isFailure == true) SectionReadError("Your allergies could not be loaded — this is not a record that you have none.", onRetry = { readRefresh++ })
                    else MutedText("None recorded.")
                }
                allergyRecords.sortedByDescending { allergySeverityRank(it.details?.get("severity")) }.forEach { AllergyRow(it) }
            }
            SectionCard("Explore") {
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(onClick = openHistory) { Text("Medical history") }
                    OutlinedButton(onClick = { onOpenMeasurements(meId) }) { Text("Measurements") }
                    if(session.flag("documents")) OutlinedButton(onClick = { onOpenDocuments(meId) }) { Text("Documents") }
                    if(session.flag("immunizations")) OutlinedButton(onClick = openImmunizations) { Text("Immunisations") }
                    OutlinedButton(onClick = onOpenDashboard) { Text("Family dashboard") }
                }
            }
        }
    }
}

private data class MeCount(val label: String, val value: String, val hint: String, val onOpen: () -> Unit)

@Composable
private fun MeCountTile(tile: MeCount, modifier: Modifier) {
    Card(modifier.clickable(onClick = tile.onOpen), shape = CardShape, border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
        Column(Modifier.padding(horizontal = 16.dp, vertical = 12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                Text(tile.label, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                Text(tile.hint, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Text(tile.value, fontSize = 22.sp, fontWeight = FontWeight.SemiBold)
        }
    }
}

@Composable
private fun MeVitalRow(vital: MeVital, onOpen: () -> Unit) {
    val valueStyle = TextStyle(fontSize = 16.sp)
    val unitStyle = TextStyle(fontSize = 10.5.sp)
    if(LocalDensity.current.fontScale >= 1.6f) Column(Modifier.fillMaxWidth().clickable(onClick = onOpen), verticalArrangement = Arrangement.spacedBy(5.dp)) {
        Text(vital.label, style = MaterialTheme.typography.bodySmall)
        ValueUnit(vital.value, vital.unit, valueStyle, unitStyle = unitStyle)
        HomeSparkline(vital.points, vital.tone)
    } else Row(Modifier.fillMaxWidth().clickable(onClick = onOpen), horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(0.4f)) {
            Text(vital.label, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            ValueUnit(vital.value, vital.unit, valueStyle, unitStyle = unitStyle)
        }
        HomeSparkline(vital.points, vital.tone, Modifier.weight(0.6f))
    }
}

@Composable
private fun TakingCard(
    title: String,
    items: List<SupplementOut>,
    empty: String,
    onManage: () -> Unit,
    readFailed: Boolean,
    onRetry: () -> Unit,
    todayIso: String,
) {
    SectionCard {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
            Text(title, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
            TextButton(onClick = onManage) { Text("Manage") }
        }
        if (items.isEmpty()) {
            if (readFailed) {
                SectionReadError("$title could not be loaded, so none are listed here.", onRetry)
            } else {
                MutedText(empty)
            }
        } else {
            items.forEach { s ->
                Row(
                    Modifier.fillMaxWidth().padding(vertical = 3.dp),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        buildString {
                            append(s.name)
                            doseText(s.dose, s.dose_unit)?.let { append(" · $it") }
                        },
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.weight(1f),
                    )
                    if (s.exclude_from_processing) MutedText("Kept private")
                    MutedText(takingStatus(s, todayIso))
                }
            }
        }
    }
}

@Composable
private fun AllergyRow(r: RecordOut) {
    val sev = r.details?.get("severity")
    RowItem(
        title = r.title,
        subtitle = listOfNotNull(
            if (r.record_type == "allergy") "Allergy" else "Intolerance",
            sev?.replaceFirstChar { it.uppercase() },
            r.details?.get("reaction"),
        ).joinToString(" · "),
    )
}
/** Existing member-scoped destinations used by personal-summary actions. */
internal fun meMemberSectionRoute(memberId: String, section: String): String {
    require(section in setOf("medications", "supplements", "allergies", "medical-history", "immunizations"))
    return "$section/${android.net.Uri.encode(memberId)}"
}
