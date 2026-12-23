package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Surface
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedButton
import androidx.compose.ui.Alignment
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowRight
import com.dossiermd.ui.theme.toneTint
import com.dossiermd.ui.theme.tabular
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Biotech
import androidx.compose.material.icons.outlined.CalendarMonth
import androidx.compose.material.icons.outlined.Event
import androidx.compose.material.icons.outlined.Medication
import androidx.compose.material.icons.outlined.Warning
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.CaregiverMemberRow
import com.dossiermd.data.CaregiverOverviewOut
import com.dossiermd.data.Session
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.theme.Tone

/**
 * Caregiver overview — a per-member health pulse (overdue appointments, upcoming appointments,
 * recent abnormal/critical labs, supplement adherence). Reads the server-side aggregation and
 * surfaces the people who need attention first. TWIN: web `CaregiverPage.tsx`.
 */
@Composable
fun CaregiverScreen(
    vm: MainViewModel,
    session: Session,
    /** Opens that person's calendar — the two appointment tiles. Null leaves them plain. */
    onOpenCalendar: ((String) -> Unit)? = null,
    /** Opens that person's medications — the adherence tile. Null leaves it plain. */
    onOpenMedications: ((String) -> Unit)? = null,
    /** Opens the add-person flow. Null offers none. */
    onAddPerson: (() -> Unit)? = null,
    onOpenPerson: (String) -> Unit,
) {
    val fid = session.activeFamilyId
    // Keyed so a switch of family starts over: the old family's names never stay up meanwhile.
    key(fid) {
        var retry by remember { mutableStateOf(0) }
        val overview by load(retry) { vm.repo.api.caregiverOverview(fid) }
        // Every sibling person-list screen (Home rail, People, Me, Person) resolves a real photo via
        // MemberAvatar; CaregiverMemberRow itself carries no has_photo, so the roster is loaded
        // alongside the overview just for that flag — People/Home already pay this cost.
        val members by load(Unit) { vm.repo.api.members(fid) }
        val hasPhotoById = members?.getOrNull()?.associate { it.id to it.has_photo }.orEmpty()

        ScreenColumn("Caregiver overview", eyebrow = "Care", intro = "Whoever needs attention sorts to the top.") {
            CaregiverOverviewBody(
                overview,
                canAddPerson = caregiverCanAddPerson(session.usage, canEdit(session)) &&
                    !session.me.is_demo && !OfflineState.offline,
                onRetry = { retry++ },
                onOpenPerson = onOpenPerson,
                onOpenCalendar = onOpenCalendar,
                onOpenMedications = onOpenMedications,
                onAddPerson = onAddPerson,
                avatar = { MemberAvatar(vm.repo, fid, it.member_id, it.member_name, hasPhotoById[it.member_id] == true, 32.dp) },
            )
        }
    }
}

/** The overview itself. TWIN: web `CaregiverPage.tsx` ↔ iOS `CaregiverOverviewBody`. */
@Composable
internal fun CaregiverOverviewBody(
    overview: Result<CaregiverOverviewOut>?,
    canAddPerson: Boolean,
    onRetry: () -> Unit,
    onOpenPerson: (String) -> Unit,
    onOpenCalendar: ((String) -> Unit)?,
    onOpenMedications: ((String) -> Unit)?,
    onAddPerson: (() -> Unit)?,
    avatar: @Composable (CaregiverMemberRow) -> Unit,
) {
    ListState(overview, empty = caregiverSoloNote, onRetry = onRetry) { data ->
        val solo = caregiverIsSolo(data.members)
        if (solo) {
            SectionCard {
                MutedText(caregiverSoloNote)
                data.members.firstOrNull()?.let { self ->
                    OutlinedButton(onClick = { onOpenPerson(self.member_id) }) { Text("View my health") }
                }
                if (canAddPerson && onAddPerson != null) Button(onClick = onAddPerson) { Text("Add a person") }
            }
        }
        // Two groups, each in the server's order. Someone on their own still gets their row: the
        // missed-dose notification opens this page.
        val (untracked, tracked) = data.members.partition { caregiverStatus(it) == "untracked" }
        tracked.forEach { m ->
            CaregiverMemberCard(m, data.adherence_window_days, avatar, onOpenPerson, onOpenCalendar, onOpenMedications)
        }
        // Names only, never a grid of zeros that reads as "all fine".
        if (!solo && untracked.isNotEmpty()) {
            SectionCard(caregiverUntrackedTitle) {
                MutedText(caregiverUntrackedNote)
                untracked.forEachIndexed { index, m ->
                    RowItem(
                        caregiverName(m), lastRecorded(m),
                        onClick = { onOpenPerson(m.member_id) },
                        leading = { avatar(m) },
                        showDivider = index < untracked.lastIndex,
                    )
                }
            }
        }
    }
}

private fun caregiverName(m: CaregiverMemberRow): String = m.member_name + if (m.is_self) " (you)" else ""

private fun lastRecorded(m: CaregiverMemberRow): String? =
    caregiverLastRecorded(m.last_lab_on?.let { fmtDate(it) }, m.last_appointment_on?.let { fmtDate(it) })

private fun caregiverStatusTone(status: String): Tone = when (status) {
    "attention" -> Tone.CLAY
    "review", "coverage" -> Tone.OCHRE
    "clear" -> Tone.SAGE
    else -> Tone.MUTED
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun CaregiverMemberCard(
    m: CaregiverMemberRow,
    windowDays: Int?,
    avatar: @Composable (CaregiverMemberRow) -> Unit,
    onOpenPerson: (String) -> Unit,
    onOpenCalendar: ((String) -> Unit)?,
    onOpenMedications: ((String) -> Unit)?,
) {
    SectionCard(onClick = { onOpenPerson(m.member_id) }) {
        val status = caregiverStatus(m)
        val enlarged = LocalDensity.current.fontScale > 1.3f
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            avatar(m)
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(
                caregiverName(m),
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
            )
            // The verdict in words on a tinted fill, not tone-coloured type. This screen sorts
            // whoever needs attention to the top, so this string is the first thing read on it —
            // and clay as type on cream measures about 3:1.
            if (enlarged) StatusTag(caregiverStatusLabel(status), caregiverStatusTone(status))
            }
            if (!enlarged) StatusTag(caregiverStatusLabel(status), caregiverStatusTone(status))
            Icon(Icons.AutoMirrored.Outlined.KeyboardArrowRight, contentDescription = null, modifier = Modifier.size(16.dp))
        }
        lastRecorded(m)?.let { MutedText(it) }
        val labValue = when {
            // None in the window is "—", not 0: zero abnormal out of nothing checked says nothing.
            m.labs_recent == 0 && m.abnormal_labs_recent == 0 -> "—"
            m.critical_labs_recent > 0 -> "${m.abnormal_labs_recent} (${m.critical_labs_recent} crit)"
            else -> m.abnormal_labs_recent.toString()
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            // A number that names a screen opens it. "2 overdue appointments" was a dead tile —
            // the whole card opened the profile and the caregiver then had to find the calendar
            // from there. Web's StatCards have carried these links all
            // along.
            CaregiverStat(
                "Overdue", m.overdue_reminders.toString(), Icons.Outlined.CalendarMonth,
                modifier = Modifier.weight(1f), hint = "appointments",
                tone = if (m.overdue_reminders > 0) Tone.CLAY else Tone.MUTED,
                onClick = onOpenCalendar?.let { open -> { open(m.member_id) } },
                openLabel = "overdue appointments for ${m.member_name}",
            )
            CaregiverStat(
                "Upcoming", m.upcoming_events.toString(), Icons.Outlined.Event,
                modifier = Modifier.weight(1f), hint = "next 14 days", tone = Tone.STEEL,
                onClick = onOpenCalendar?.let { open -> { open(m.member_id) } },
                openLabel = "upcoming appointments for ${m.member_name}",
            )
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            CaregiverStat(
                "Abnormal labs", labValue,
                if (m.critical_labs_recent > 0) Icons.Outlined.Warning else Icons.Outlined.Biotech,
                modifier = Modifier.weight(1f), hint = if (m.labs_recent == 0 && m.abnormal_labs_recent == 0) "none in last 90 days" else "last 90 days",
                tone = when {
                    m.critical_labs_recent > 0 -> Tone.CLAY
                    m.abnormal_labs_recent > 0 -> Tone.OCHRE
                    else -> Tone.MUTED
                },
            )
            CaregiverStat(
                "Adherence", caregiverAdherenceValue(m.supplement_adherence), Icons.Outlined.Medication,
                modifier = Modifier.weight(1f),
                hint = if (m.supplements_tracked > 0) {
                    listOfNotNull(
                        caregiverPercentCaption,
                        (m.supplement_adherence_window_days ?: windowDays)?.let(::caregiverWindowLabel),
                    ).joinToString("\n")
                } else {
                    "no scheduled regimen"
                },
                tone = when {
                    m.supplement_adherence == null -> Tone.MUTED
                    m.supplement_adherence >= 0.8 -> Tone.SAGE
                    m.supplement_adherence >= 0.5 -> Tone.OCHRE
                    else -> Tone.CLAY
                },
                onClick = onOpenMedications?.let { open -> { open(m.member_id) } },
                openLabel = "medications for ${m.member_name}",
            )
        }
        MutedText(caregiverCoverageLine(m))
    }
}

@Composable
private fun CaregiverStat(
    label: String,
    value: String,
    icon: ImageVector,
    modifier: Modifier,
    hint: String,
    tone: Tone,
    onClick: (() -> Unit)? = null,
    /** What the tile opens, said in full — "Overdue / 2 / appointments" is three fragments to a
     *  screen reader and names no destination. Only used when the tile is tappable. */
    openLabel: String? = null,
) {
    val tile = modifier
        .let { base ->
            if (onClick == null) {
                base
            } else {
                base
                    .clickable(onClick = onClick)
                    .semantics { openLabel?.let { contentDescription = "$label $value ${hint.replace("\n", ", ")} — open $it" } }
            }
        }
    Surface(modifier = tile, shape = RoundedCornerShape(12.dp), color = MaterialTheme.colorScheme.surface, border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant)) {
        Column(Modifier.padding(horizontal = 10.dp, vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                Icon(icon, contentDescription = null, modifier = Modifier.size(14.dp), tint = MaterialTheme.colorScheme.onSurfaceVariant)
                Text(label, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Surface(shape = RoundedCornerShape(6.dp), color = toneTint(tone)) {
                Text(value, modifier = Modifier.padding(horizontal = 4.dp, vertical = 2.dp), style = MaterialTheme.typography.titleMedium.tabular(), color = MaterialTheme.colorScheme.onSurface)
            }
            Text(hint, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}
