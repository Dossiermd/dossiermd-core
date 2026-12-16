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
import androidx.compose.material3.Icon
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
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.CaregiverMemberRow
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.theme.Tone
import kotlin.math.roundToInt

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
    onOpenPerson: (String) -> Unit,
) {
    val fid = session.activeFamilyId
    val overview by load(fid) { vm.repo.api.caregiverOverview(fid) }
    // Every sibling person-list screen (Home rail, People, Me, Person) resolves a real photo via
    // MemberAvatar; CaregiverMemberRow itself carries no has_photo, so the roster is loaded
    // alongside the overview just for that flag — People/Home already pay this cost.
    val members by load(fid) { vm.repo.api.members(fid) }
    val hasPhotoById = members?.getOrNull()?.associate { it.id to it.has_photo }.orEmpty()

    ScreenColumn("Caregiver overview", eyebrow = "Care", intro = "Whoever needs attention sorts to the top.") {
        ListState(overview, empty = "No people to summarise yet.") { data ->
            if (data.members.isEmpty()) {
                MutedText("No people to summarise yet.")
            } else {
                data.members.forEach { m ->
                    CaregiverMemberCard(
                        vm.repo, fid, hasPhotoById[m.member_id] == true,
                        m, onOpenPerson, onOpenCalendar, onOpenMedications,
                    )
                }
            }
        }
    }
}

private fun needsAttention(m: CaregiverMemberRow): Boolean =
    m.critical_labs_recent > 0 || m.overdue_reminders > 0 || m.supplements_behind > 0

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun CaregiverMemberCard(
    repo: DossierMDRepository,
    fid: String,
    hasPhoto: Boolean,
    m: CaregiverMemberRow,
    onOpenPerson: (String) -> Unit,
    onOpenCalendar: ((String) -> Unit)?,
    onOpenMedications: ((String) -> Unit)?,
) {
    SectionCard(onClick = { onOpenPerson(m.member_id) }) {
        val enlarged = LocalDensity.current.fontScale > 1.3f
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            MemberAvatar(repo, fid, m.member_id, m.member_name, hasPhoto, 32.dp)
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(
                m.member_name + if (m.is_self) " (you)" else "",
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
            )
            // The verdict in words on a tinted fill, not tone-coloured type. This screen sorts
            // whoever needs attention to the top, so this string is the first thing read on it —
            // and clay as type on cream measures about 3:1.
            if (enlarged) StatusTag(if (needsAttention(m)) "Needs attention" else "On track", if (needsAttention(m)) Tone.CLAY else Tone.SAGE)
            }
            val attention = needsAttention(m)
            if (!enlarged) StatusTag(
                if (attention) "Needs attention" else "On track",
                if (attention) Tone.CLAY else Tone.SAGE,
            )
            Icon(Icons.AutoMirrored.Outlined.KeyboardArrowRight, contentDescription = null, modifier = Modifier.size(16.dp))
        }
        val adherence = m.supplement_adherence?.let { "${(it * 100).roundToInt()}%" } ?: "—"
        val labValue = when {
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
                modifier = Modifier.weight(1f), hint = "last 90 days",
                tone = when {
                    m.critical_labs_recent > 0 -> Tone.CLAY
                    m.abnormal_labs_recent > 0 -> Tone.OCHRE
                    else -> Tone.MUTED
                },
            )
            CaregiverStat(
                "Adherence", adherence, Icons.Outlined.Medication,
                modifier = Modifier.weight(1f),
                hint = if (m.supplements_tracked > 0) {
                    "${m.supplements_behind}/${m.supplements_tracked} behind"
                } else {
                    "no regimen"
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
                    .semantics { openLabel?.let { contentDescription = "$label $value $hint — open $it" } }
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
