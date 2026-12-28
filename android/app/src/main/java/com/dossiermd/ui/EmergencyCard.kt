package com.dossiermd.ui

import com.dossiermd.data.CareProviderOut
import com.dossiermd.data.CollectedHistory
import com.dossiermd.data.MemberDto
import com.dossiermd.data.RecordOut
import com.dossiermd.data.SupplementOut
import com.dossiermd.ui.design.ReadFact
import com.dossiermd.ui.design.map

/*
 * The emergency (ICE) card's facts: the ONE model behind the person page's card and its shared text.
 *
 * TWINS: web `web/src/lib/emergencyCard.ts` (which states the rules) ↔ iOS `UI/EmergencyCard.swift`,
 * pinned with this file by `tests/fixtures/emergency_card_vectors.json`.
 */

internal const val EMERGENCY_CAVEAT = "Composed from this family's own records — verify anything critical."

/** A payload is read outside the app, by someone who may not have it, so it names the app. The
 *  on-screen wording is [com.dossiermd.ui.design.ReadFactSection]'s and is deliberately different. */
internal const val EMERGENCY_UNREADABLE = "could not be read — check the DossierMD app or ask the patient/carer"
internal const val EMERGENCY_RESOLVED = "Recorded as resolved — verify status"
internal const val EMERGENCY_MORE_CONTACTS = "More contacts may exist — check the DossierMD app"
internal const val EMERGENCY_PRIVATE_NOTE = "Includes entries marked Keep private."
internal const val EMERGENCY_INCOMPLETE = "Saved records may be incomplete — reconnect and try again"
internal const val EMERGENCY_CONTACT_NEEDS = "An emergency contact needs a person, a name and a phone number."
private const val NONE_RECORDED = "None recorded in DossierMD"
private const val EMERGENCY_CONTACT = "emergency_contact"

/** How the account writes a date and a clock time. */
internal class EmergencyFormat(val date: (String) -> String, val time: (String) -> String, val today: String)

internal data class EmergencyItem(val id: String, val line: String, val contact: EmergencyContact? = null)

/** A contact's parts, for a phone link beside the name. */
internal data class EmergencyContact(val label: String, val phone: String, val name: String, val href: String?)

internal data class EmergencyFacts(
    val items: List<EmergencyItem>,
    val resolved: List<EmergencyItem> = emptyList(),
    val note: String? = null,
)

/** [subject] names the list in "Checking …" and in the on-screen failure sentence. */
internal data class EmergencySection(
    val key: String,
    val title: String,
    val subject: String,
    val empty: String,
    val read: ReadFact<EmergencyFacts>,
)

/** The time of the oldest saved copy on the card, formatted; null when it isn't known. */
internal data class EmergencySavedCopy(val at: String?)

internal data class EmergencyCard(
    val name: String,
    val identity: String,
    val provenance: List<String>,
    val sections: List<EmergencySection>,
    val includesPrivate: Boolean,
) {
    /** As soon as ANY section landed: the shared text names the rest. */
    val shareable: Boolean get() = sections.any { it.read is ReadFact.Known }
}

/** One line of free text: control characters, line breaks and runs of spaces become one space, and
 *  the marks that reorder text on screen are dropped, so a title can't forge a line of the card. */
internal fun oneLine(value: String?): String = buildString {
    for (ch in value.orEmpty()) {
        val code = ch.code
        val reorders = code == 0x61c || code == 0x200e || code == 0x200f || code in 0x202a..0x202e || code in 0x2066..0x2069
        if (reorders) continue
        val space = code <= 0x20 || code in 0x7f..0xa0 || code == 0x2028 || code == 0x2029
        if (!space) append(ch) else if (isNotEmpty() && last() != ' ') append(' ')
    }
}.removeSuffix(" ")

/** The link that dials [phone], or null when it isn't a plain number (then it is only shown). */
internal fun dialLink(phone: String): String? {
    val trimmed = phone.trim()
    val local = if (trimmed.startsWith("+")) trimmed.replaceFirst("(0)", "") else trimmed
    val digits = local.filterNot { it in " -.()" }
    return if (Regex("\\+?[0-9]{3,}").matches(digits)) "tel:$digits" else null
}

/** Never an age. */
internal fun birthIdentityLine(birthDate: String?, birthYear: Int?, formatDate: (String) -> String): String = when {
    !birthDate.isNullOrEmpty() -> "Date of birth: ${formatDate(birthDate)}"
    birthYear != null && birthYear != 0 -> "Born in $birthYear"
    else -> "Date of birth not recorded"
}

private fun joined(vararg parts: String?): String = parts.map(::oneLine).filter { it.isNotEmpty() }.joinToString(" · ")

/** [contacts] is null when the care team is turned off: the card then says nothing about contacts. */
internal fun buildEmergencyCard(
    person: MemberDto,
    records: ReadFact<List<RecordOut>>,
    medications: ReadFact<List<SupplementOut>>,
    contacts: ReadFact<CollectedHistory<CareProviderOut>>?,
    format: EmergencyFormat,
    savedCopy: EmergencySavedCopy? = null,
    recordsIncomplete: Boolean = false,
    privateLeftOut: Boolean = false,
): EmergencyCard {
    var includesPrivate = false
    fun items(rows: List<RecordOut>, line: (RecordOut) -> String) = rows.map {
        if (it.exclude_from_processing) includesPrivate = true
        EmergencyItem(it.id, line(it))
    }
    fun allergyLine(r: RecordOut): String {
        val severity = r.details?.get("severity")
        return joined(r.title, severityLabel(severity) ?: severity, r.details?.get("reaction"), r.body)
    }
    val allergies = records.map { rows ->
        val (current, resolved) = rows
            .filter { it.member_id == person.id && it.record_type in listOf("allergy", "intolerance") }
            .sortedByDescending { allergySeverityRank(it.details?.get("severity")) }
            .partition { it.ended_on == null }
        EmergencyFacts(items(current, ::allergyLine), items(resolved, ::allergyLine))
    }
    val conditions = records.map { rows ->
        EmergencyFacts(items(rows.filter {
            it.member_id == person.id && it.record_type == "condition" && it.ended_on == null
        }) { oneLine(it.title) })
    }
    // "Current" = the product-wide stack definition: active AND not a finished course.
    val currentMedications = medications.map { rows ->
        EmergencyFacts(
            rows.filter { it.member_id == person.id && it.kind == "medication" && it.active && !it.course_complete }.map {
                if (it.exclude_from_processing) includesPrivate = true
                val dose = listOfNotNull(it.dose?.let(::trim), it.dose_unit).joinToString(" ")
                EmergencyItem(it.id, joined(it.name, dose, describeSchedule(scheduleOf(it, format.today), format.time)))
            },
        )
    }
    // With private entries missing, an empty list proves nothing.
    val none = if (privateLeftOut) PRIVATE_NONE_SHOWN else NONE_RECORDED
    val sections = buildList {
        val anyResolved = allergies is ReadFact.Known && allergies.value.resolved.isNotEmpty()
        add(EmergencySection("allergies", "Allergies", "this person's allergies",
            if (anyResolved && !privateLeftOut) "No current allergies recorded" else none, allergies))
        contacts?.let {
            add(EmergencySection("contacts", "Emergency contacts", "this person's emergency contacts",
                "No emergency contact recorded", contactFacts(person.id, it)))
        }
        add(EmergencySection("conditions", "Conditions", "this person's conditions", none, conditions))
        add(EmergencySection("medications", "Current medications", "this person's medications", none, currentMedications))
    }
    return EmergencyCard(
        name = oneLine(person.display_name),
        identity = joined(
            birthIdentityLine(person.birth_date, person.birth_year, format.date),
            person.sex?.replaceFirstChar { it.uppercaseChar() },
            "Blood type: ${oneLine(person.blood_type).ifEmpty { "not recorded" }}",
        ),
        provenance = listOfNotNull(
            savedCopy?.let { if (it.at != null) "Saved copy — ${it.at}" else "Saved copy — check for updates in DossierMD" },
            EMERGENCY_INCOMPLETE.takeIf { recordsIncomplete },
            PRIVATE_OMITTED_MESSAGE.takeIf { privateLeftOut },
        ),
        sections = sections,
        includesPrivate = includesPrivate,
    )
}

private fun contactFacts(personId: String, read: ReadFact<CollectedHistory<CareProviderOut>>): ReadFact<EmergencyFacts> {
    val history = when (read) {
        is ReadFact.Known -> read.value
        is ReadFact.Unavailable -> return read
        ReadFact.Pending -> return ReadFact.Pending
    }
    val items = history.items.filter { it.member_id == personId && it.isEmergencyContact }.map {
        val name = oneLine(it.name)
        val relationship = oneLine(it.contact_relationship)
        val phone = oneLine(it.phone)
        val label = if (relationship.isEmpty()) name else "$name ($relationship)"
        EmergencyItem(it.id, joined(label, phone), EmergencyContact(label, phone, name, dialLink(phone)))
    }
    // An unfinished list with no contact in it does not prove there is none.
    if (!history.complete && items.isEmpty()) return ReadFact.Unavailable(null)
    return ReadFact.Known(EmergencyFacts(items, note = EMERGENCY_MORE_CONTACTS.takeUnless { history.complete }))
}

/** The "Share as text" payload. A section that has not landed, pending or failed, says so in place. */
internal fun emergencyText(card: EmergencyCard): String = buildList {
    add("IN CASE OF EMERGENCY — ${card.name}")
    add(card.identity)
    addAll(card.provenance)
    add("")
    for (section in card.sections) {
        val read = section.read
        if (read !is ReadFact.Known) {
            add("${section.title} $EMERGENCY_UNREADABLE")
            continue
        }
        add("${section.title}:")
        if (read.value.items.isEmpty()) add(section.empty) else read.value.items.forEach { add("- ${it.line}") }
        read.value.note?.let(::add)
        if (read.value.resolved.isNotEmpty()) {
            add("$EMERGENCY_RESOLVED:")
            read.value.resolved.forEach { add("- ${it.line}") }
        }
    }
    add("")
    add(EMERGENCY_CAVEAT)
}.joinToString("\n")

internal val CareProviderOut.isEmergencyContact: Boolean get() = EMERGENCY_CONTACT in providerRoles

/** What the care-team dialog sends for its "Emergency contact" switch and "Relationship" field; a
 *  null member is left out of the body. Roles go only when the switch moved, with every other role
 *  kept; the relationship is left alone on an entry that never was an emergency contact. */
internal data class EmergencyContactChange(val roles: List<String>?, val relationship: String?)

internal fun emergencyContactChange(existingRoles: List<String>?, isEdit: Boolean, marked: Boolean, relationship: String): EmergencyContactChange {
    val was = existingRoles.orEmpty().contains(EMERGENCY_CONTACT)
    val others = (existingRoles ?: listOf("care_provider")) - EMERGENCY_CONTACT
    return EmergencyContactChange(
        roles = when {
            marked == was -> null
            marked -> others + EMERGENCY_CONTACT
            else -> others.ifEmpty { listOf("care_provider") }
        },
        relationship = when {
            marked -> relationship.trim().ifEmpty { if (isEdit) "" else null }
            was -> ""
            else -> null
        },
    )
}
