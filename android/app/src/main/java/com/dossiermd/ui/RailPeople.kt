package com.dossiermd.ui

import com.dossiermd.data.EventOut
import com.dossiermd.data.MemberDto
import com.dossiermd.ui.design.RailPerson
import com.dossiermd.ui.theme.Tone
import java.time.LocalDate

/**
 * The ONE builder of the household rail's people.
 *
 * The rail is the piece of the design that answers "who is this record about" before you read
 * anything, and its caption is literally "rail persists" — it is the same strip on Home, on a
 * person profile and in capture. It was being built twice: Home composed [RailPerson] with a status
 * dot and a spoken label, the person profile composed the same model with neither, so walking from
 * Home to a profile dropped the one signal the rail carries. One builder, every surface.
 *
 * [scheduled] are the unit's events; only `scheduled` ones count, and a date earlier than [today] is
 * overdue while [today] itself is due. [signals] is Home's blood-pressure sweep, which is a per
 * person measurement read and therefore only loaded where it is already being drawn — a surface that
 * does not have it passes null and gets a **gap** rather than a grey "unknown" dot, so the rail never
 * invents a status it has not looked up. A person in [urgent] is marked for that first.
 */
internal fun railPeople(
    members: List<MemberDto>,
    today: LocalDate,
    scheduled: List<EventOut> = emptyList(),
    signals: HomeHouseholdSignals? = null,
    urgent: List<UrgentPrompt> = emptyList(),
    glucoseUnit: String = "mmol/L",
): List<RailPerson> {
    val open = scheduled.filter { it.status == "scheduled" }
    val todayIso = today.toString()
    return members.filterNot { it.is_deceased }.map { m ->
        val overdue = open.any { it.member_id == m.id && it.scheduled_for < todayIso }
        val dueToday = open.any { it.member_id == m.id && it.scheduled_for == todayIso }
        val bpSignal = signals?.people?.find { it.memberId == m.id }?.signal
        val urgentCopy = urgent.firstOrNull { it.memberId == m.id }?.let { urgentReadingCopy(it.urgency.trigger, glucoseUnit) }
        RailPerson(
            m.id,
            m.display_name,
            m.display_name.substringBefore(" "),
            status = when {
                urgentCopy != null || overdue -> Tone.CLAY
                dueToday || bpSignal?.elevated == true -> Tone.OCHRE
                bpSignal != null -> Tone.SAGE
                else -> null
            },
            statusLabel = when {
                urgentCopy != null -> urgentCopy
                overdue -> "something overdue"
                dueToday -> "something due today"
                bpSignal != null -> bpSignal.headline
                else -> null
            },
            statusWord = when {
                urgentCopy != null -> "Urgent"
                overdue -> "Overdue"
                dueToday -> "Due today"
                bpSignal?.headline == HOME_BP_ABOVE_HEADLINE -> "BP above"
                bpSignal?.headline == HOME_BP_BELOW_HEADLINE -> "BP below"
                bpSignal != null -> "BP in range"
                else -> null
            },
        )
    }
}
