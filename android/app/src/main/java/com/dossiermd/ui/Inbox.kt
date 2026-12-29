package com.dossiermd.ui

import com.dossiermd.data.AppGson
import com.dossiermd.data.EventCreate
import com.dossiermd.data.InboxCountsOut
import com.dossiermd.data.InboxFileAppointment
import com.dossiermd.data.InboxFileClaim
import com.dossiermd.data.InboxFileExpense
import com.dossiermd.data.InboxFileMedication
import com.dossiermd.data.InboxFileNewAppointment
import com.dossiermd.data.InboxFilePart
import com.dossiermd.data.InboxFileRequest
import com.dossiermd.data.InboxPartOut
import com.dossiermd.data.InboxProposalOut
import com.dossiermd.data.InsuranceClaimCreate
import com.dossiermd.data.InsuranceClaimOut
import com.dossiermd.data.MedicalExpenseCreate
import com.dossiermd.data.MedicalExpenseOut
import com.dossiermd.data.RegimenDuplicateReviewDetail
import com.dossiermd.data.SupplementCreate
import com.dossiermd.data.SupplementOut
import com.google.gson.JsonArray
import com.google.gson.JsonElement
import com.google.gson.JsonNull
import com.google.gson.JsonObject
import com.google.gson.JsonPrimitive
import com.google.gson.JsonParser

// Email in — the Inbox's copy and small pure logic.
// Twins (change all three together): web/src/lib/inbox.ts ↔ this file ↔ ios/DossierMD/UI/Inbox.swift.
// Vectors pinned identically in web inbox.test.ts ↔ TwinLogicTest.kt ↔ TwinLogicTests.swift.

private const val INBOX_DAY_MS = 86_400_000L

// TWIN: web/src/lib/inbox.ts ↔ iOS UI/Inbox.swift attachmentsUnscannedNote.
const val ATTACHMENTS_UNSCANNED_NOTE =
    "This server doesn't check attachments for viruses. Only open files you were expecting."

// TWIN: web/src/lib/inbox.ts ↔ iOS UI/Inbox.swift.
const val PRIVATE_PROPOSALS_NOTE =
    "A private item doesn't add appointments to the calendar. Add one yourself if you need it."

// --- twin -----------------------------------------------------------------------------------------------

/** Whole days until an Inbox item is deleted, rounded UP; 0 once it is due or past. */
fun deletesInDays(expiresAtMs: Long, nowMs: Long): Int {
    val left = expiresAtMs - nowMs
    if (left <= 0) return 0
    return ((left + INBOX_DAY_MS - 1) / INBOX_DAY_MS).toInt()
}

fun deletesInLabel(days: Int): String = when {
    days <= 0 -> "Deletes today"
    days == 1 -> "Deletes tomorrow"
    else -> "Deletes in $days days"
}

/** Which Inbox section a status belongs to; anything not ready/held/failed reads as "processing". */
fun inboxSection(status: String): String = when (status) {
    "ready" -> "ready"
    "held" -> "held"
    "failed" -> "failed"
    "policy_paused" -> "paused"
    else -> "processing"
}

val SECTION_ORDER: List<String> = listOf("ready", "held", "failed", "paused", "processing")

/** A section's heading; an unknown key reads raw. */
fun sectionLabel(section: String): String = when (section) {
    "ready" -> "Ready to file"
    "held" -> "From an unknown sender"
    "failed" -> "Couldn't read"
    "paused" -> "Processing paused"
    "processing" -> "Reading…"
    else -> section
}

/** The "lab values found" chip; null when there is nothing to say. */
fun labHintLabel(n: Int): String? = when {
    n <= 0 -> null
    n == 1 -> "About 1 lab value found"
    else -> "About $n lab values found"
}

/** Why a part was left out; null reads "Left out", an unknown reason reads raw (twin convention). */
fun dropReasonLabel(reason: String?): String = when (reason) {
    "logo" -> "Logo or signature image"
    "tracking_pixel" -> "Tracking image"
    "signature" -> "Email signature file"
    "vcard" -> "Contact card"
    "too_many_parts" -> "Too many attachments"
    "infected" -> "Blocked by the virus check"
    "blocked_type" -> "Blocked: this file type can run code"
    "blocked_container" -> "Blocked: it may contain files that run code"
    "unscanned" -> "Couldn't be checked for viruses"
    else -> reason ?: "Left out"
}

fun proposalKindLabel(kind: String): String = when (kind) {
    "new" -> "New appointment"
    "reschedule" -> "Changed appointment"
    "cancel" -> "Cancelled appointment"
    "cancel_series" -> "Cancelled repeating appointment"
    else -> kind
}

/** TWIN: web/src/lib/inbox.ts ↔ this file ↔ ios/DossierMD/UI/Inbox.swift. */
fun proposalZoneNote(tz: String?, accountTz: String?): String? {
    if (tz.isNullOrBlank() || accountTz.isNullOrBlank() || tz == accountTz) return null
    return "${zoneCity(tz)} time"
}

private fun zoneCity(tz: String): String = tz.substringAfterLast('/').replace('_', ' ')

/** The editor's switch that gives a reminder without a zone the account's.
 *  TWIN: web/src/lib/zoneNote.ts ↔ iOS UI/Inbox.swift. */
fun adoptZoneLabel(accountTz: String): String = "Use ${zoneCity(accountTz)} time"

/** The dose schedule editor's line under that switch: it moves the whole family's reminders.
 *  TWIN: web/src/lib/zoneNote.ts ↔ iOS UI/Inbox.swift. */
fun adoptZoneHint(accountTz: String): String =
    "Everyone's reminders for this will come at these times in ${zoneCity(accountTz)}. " +
        "After you save, check which of today's doses are marked as taken."

/** The "N forwarded emails to file" line; null when nothing is waiting. */
fun homeInboxLine(n: Int): String? = when {
    n <= 0 -> null
    n == 1 -> "1 forwarded email to file"
    else -> "$n forwarded emails to file"
}

/** The note shown on a held item; null for a trusted (or unclassified) one. */
fun trustNote(trust: String?, fromAddress: String?): String? = when (trust) {
    "unknown" -> "From an unknown sender. We haven't opened it."
    "unverified" ->
        "We couldn't confirm this came from ${fromAddress?.takeIf { it.isNotBlank() } ?: "this sender"}. " +
            "Only accept it if you expected it."
    else -> null
}

/** Items that need the user: ready + held + failed (never processing). Drives the drawer badge and the
 *  Documents banner (web: the /inbox nav badge + the Home row). */
fun inboxAttentionCount(c: InboxCountsOut?): Int = if (c == null) 0 else c.ready + c.held + c.failed + c.paused

/** A count badge's text alternative (TalkBack) — "3 waiting". */
fun waitingLabel(n: Int): String = "$n waiting"

/** An item's title: its subject, else the sender, else a neutral name. */
fun inboxItemTitle(subject: String?, fromAddress: String?): String =
    subject?.takeIf { it.isNotBlank() } ?: fromAddress?.takeIf { it.isNotBlank() } ?: "Forwarded email"

/** Bell + OS notification title for the two Email-in kinds; null for any other kind. */
fun inboxNotificationTitle(kind: String): String? = when (kind) {
    "inbox" -> "A forwarded email is ready to file"
    "inbox_held" -> "An email from an unknown sender is waiting"
    else -> null
}

/** What the user may do with one appointment proposal, default first. `matched` = a match_event_id. */
fun proposalActions(kind: String, matched: Boolean): List<String> = when (kind) {
    "reschedule" -> if (matched) listOf("update", "add", "skip") else listOf("add", "skip")
    "cancel" -> if (matched) listOf("cancel", "skip") else listOf("skip")
    "cancel_series" -> if (matched) listOf("cancel_series", "cancel", "skip") else listOf("skip")
    // A new date for a series whose last visit was cancelled: a rebooked visit, or the open one moved.
    "new" -> if (matched) listOf("add", "update", "skip") else listOf("add", "skip")
    else -> listOf("add", "skip")
}

fun defaultProposalAction(kind: String, matched: Boolean): String = proposalActions(kind, matched).first()

/** An action's chip label; an unknown action reads raw. */
fun proposalActionLabel(action: String, kind: String, matched: Boolean): String = when (action) {
    "add" -> if (kind == "reschedule" && matched) "Add as new" else "Add to calendar"
    "update" -> "Update this event"
    "cancel" -> if (kind == "cancel_series") "Cancel only this visit" else "Cancel this event"
    "cancel_series" -> "Cancel the whole series"
    "skip" -> "Skip"
    else -> action
}

/** The chip beside a trusted sender in Settings → Email in. */
fun trustedSenderChip(origin: String, confirmed: Boolean): String = when {
    origin == "accepted" -> "Added from Inbox"
    confirmed -> "Confirmed"
    else -> "Pending"
}

// TWIN: web/src/lib/inbox.ts ↔ iOS UI/Inbox.swift — "Add to your records".
// Copy is verbatim on every client.
const val RECORDS_HEADING = "Add to your records"
const val RECORDS_HINT = "Anything you add is saved when you file."
const val RECORDS_ADD = "Add"
const val PRIVATE_RECORDS_NOTE = "Private items are filed as documents only."
const val LINKED_FILE_LABEL = "Linked file"
const val EMAIL_FILE_LABEL = "This email"
const val NO_FILE_LABEL = "No file"
/** Client-only sentinel for an explicit "No file" choice; the wire sends null. */
const val NO_FILE = "none"

/** A record filing may add; [wire] is its `can_add` string. */
enum class RecordKind(val wire: String) { APPOINTMENT("appointment"), CLAIM("claim"), EXPENSE("expense"), MEDICATION("medication") }

enum class RecordOp(val wire: String) { CREATE("create"), UPDATE("update") }

data class RecordMenuItem(val kind: RecordKind, val op: RecordOp, val label: String)

private val RECORD_MENU = listOf(
    RecordMenuItem(RecordKind.APPOINTMENT, RecordOp.CREATE, "New appointment"),
    RecordMenuItem(RecordKind.CLAIM, RecordOp.CREATE, "New insurance claim"),
    RecordMenuItem(RecordKind.CLAIM, RecordOp.UPDATE, "Update an insurance claim"),
    RecordMenuItem(RecordKind.EXPENSE, RecordOp.CREATE, "New expense"),
    RecordMenuItem(RecordKind.EXPENSE, RecordOp.UPDATE, "Update an expense"),
    RecordMenuItem(RecordKind.MEDICATION, RecordOp.CREATE, "New medication"),
    RecordMenuItem(RecordKind.MEDICATION, RecordOp.UPDATE, "Change a medication"),
)

/** The Add menu: what the server advertises (`can_add`) AND the client's composed flag. */
fun recordMenuItems(canAdd: List<String>, flagOn: (RecordKind) -> Boolean): List<RecordMenuItem> =
    RECORD_MENU.filter { item -> item.kind.wire in canAdd && (item.kind == RecordKind.APPOINTMENT || flagOn(item.kind)) }

fun recordDraftTitle(kind: RecordKind, op: RecordOp): String = when (kind) {
    RecordKind.APPOINTMENT -> "New appointment"
    RecordKind.CLAIM -> if (op == RecordOp.CREATE) "New insurance claim" else "Insurance claim update"
    RecordKind.EXPENSE -> if (op == RecordOp.CREATE) "New expense" else "Expense update"
    RecordKind.MEDICATION -> if (op == RecordOp.CREATE) "New medication" else "Medication change"
}

fun draftEditLabel(title: String): String = "Edit $title"

fun draftRemoveLabel(title: String): String = "Remove $title"

/** An update's picker; there is none for an appointment. */
fun pickerTitle(kind: RecordKind): String =
    if (kind == RecordKind.CLAIM) "Which claim?" else if (kind == RecordKind.EXPENSE) "Which expense?" else "Which medication?"

/** Shown on an update card whose record isn't the "File to" person's — or, for a claim or an
 *  expense, the family's. The server would refuse the whole filing (409). */
const val RECORD_OTHER_PERSON = "That record is for someone else."

/** On an update, no new file keeps the record's current link. */
const val KEEP_FILE_LABEL = "Keep current file"

/** The server's 422 for an update that sets nothing and links no file, verbatim (a
 *  client↔server twin, like "Nothing to file"): such an update card says so before File. */
const val NOTHING_TO_CHANGE = "Nothing to change"

/** The filing's own Keep private decides for everything in it, so a private medication can't be
 *  changed from the Inbox: "Which medication?" leaves those out and says so. */
const val PRIVATE_MEDICATIONS_NOTE = "Private medications aren't listed. Change them from Medications."

fun pickerNoun(kind: RecordKind): String =
    if (kind == RecordKind.CLAIM) "claims" else if (kind == RecordKind.EXPENSE) "expenses" else "medications"

fun pickerEmpty(kind: RecordKind, name: String): String = "No ${pickerNoun(kind)} for $name."

/** May an update of a record owned by [targetMemberId] be filed to [memberId]? */
fun updateTargetFits(kind: RecordKind, targetMemberId: String?, memberId: String): Boolean =
    targetMemberId == memberId || (kind != RecordKind.MEDICATION && targetMemberId == null)

/** The Linked file select's no-new-file option. */
fun noFileLabel(isUpdate: Boolean, hasCurrentFile: Boolean): String =
    if (isUpdate && hasCurrentFile) KEEP_FILE_LABEL else NO_FILE_LABEL

/** The first included attachment, else the email when kept, else no file. */
fun defaultLinkedFile(keepEmail: Boolean, includedAttachmentIds: List<String>): String? =
    includedAttachmentIds.firstOrNull() ?: if (keepEmail) "email" else null

/** The file a claim/expense draft links once the user's choice is checked against what is
 *  actually being filed — a stale choice falls back to the default, never goes on the wire. */
fun effectiveLinkedFile(choice: String?, keepEmail: Boolean, includedAttachmentIds: List<String>): String? {
    if (choice == NO_FILE) return null
    if (choice == "email" && keepEmail) return "email"
    if (choice != null && choice != "email" && choice in includedAttachmentIds) return choice
    return defaultLinkedFile(keepEmail, includedAttachmentIds)
}

/** Keys an update never sends: the server sets the person and the document, and the
 *  filing's own Keep private decides for everything in it. */
private val UNCHANGEABLE_KEYS = setOf("member_id", "document_id", "exclude_from_processing")

/** What an update sends — each field of [body] (the update editor's body as wire JSON, exactly the
 *  fields that editor manages) that differs from [record] (the picked target as fetched when it was
 *  picked). A cleared field stays an explicit JSON null, so it reaches the wire and clears; nothing
 *  the person left alone is sent back over a newer edit. */
fun changedFields(record: JsonObject, body: JsonObject): JsonObject {
    val out = JsonObject()
    for ((key, value) in body.entrySet()) {
        if (key !in UNCHANGEABLE_KEYS && !same(value, record.get(key))) out.add(key, value ?: JsonNull.INSTANCE)
    }
    return out
}

/** Equal as the server reads them: missing, null and "" alike; numbers by value (240 = 240.0);
 *  strings exactly; arrays in order; objects key by key over both sides' keys. */
private fun same(a: JsonElement?, b: JsonElement?): Boolean {
    val x = blankToNull(a)
    val y = blankToNull(b)
    if (x == null || y == null) return x == null && y == null
    return when {
        x is JsonPrimitive && y is JsonPrimitive -> when {
            x.isNumber && y.isNumber -> x.asDouble == y.asDouble
            x.isString && y.isString -> x.asString == y.asString
            x.isBoolean && y.isBoolean -> x.asBoolean == y.asBoolean
            else -> false
        }
        x is JsonArray && y is JsonArray -> x.size() == y.size() && (0 until x.size()).all { same(x[it], y[it]) }
        x is JsonObject && y is JsonObject -> (x.keySet() + y.keySet()).all { same(x.get(it), y.get(it)) }
        else -> false
    }
}

private fun blankToNull(e: JsonElement?): JsonElement? =
    e?.takeUnless { it.isJsonNull || (it is JsonPrimitive && it.isString && it.asString.isEmpty()) }

/** An update the server would refuse with [NOTHING_TO_CHANGE] — it sets no field and links no
 *  file. [linkedFile] is what the request would send in `file` for it ([effectiveLinkedFile]); a
 *  medication never links one. */
fun changesNothing(kind: RecordKind, changes: JsonObject, linkedFile: String?): Boolean =
    changes.size() == 0 && (kind == RecordKind.MEDICATION || linkedFile == null)

// --- Android-local helpers (not twins; web/iOS build the same request with their own helpers) -----------

/** Epoch millis for a server timestamp — with Z, with an offset, or zoneless (SQLite drops the
 *  zone; the server stores UTC). Null when it won't parse. */
fun isoToEpochMs(iso: String?): Long? {
    if (iso.isNullOrBlank()) return null
    return runCatching { java.time.OffsetDateTime.parse(iso).toInstant().toEpochMilli() }
        .recoverCatching {
            java.time.LocalDateTime.parse(iso).toInstant(java.time.ZoneOffset.UTC).toEpochMilli()
        }
        .getOrNull()
}

/** What the user chose for one appointment proposal, plus any edits made in the event form. */
data class ProposalChoice(
    val action: String, // add | update | cancel | cancel_series | skip
    val eventId: String? = null,
    val date: String? = null,
    val time: String? = null,
    val title: String? = null,
    val location: String? = null,
)

/** The actions that change the matched event. */
private val EVENT_ACTIONS = setOf("update", "cancel", "cancel_series")

/** What a proposal will do now: the user's choice while the proposal still offers it, else the
 *  default. The server matches again on every read, so the event is always the one on screen. Only
 *  [EVENT_ACTIONS] target it. */
fun currentChoice(p: InboxProposalOut, chosen: ProposalChoice?): ProposalChoice {
    val offered = proposalActions(p.kind, p.match_event_id != null)
    return withAction(p, chosen, chosen?.action?.takeIf { it in offered } ?: offered.first())
}

/** Switch a proposal's action, keeping any edits; only [EVENT_ACTIONS] target the matched event. */
fun withAction(p: InboxProposalOut, prev: ProposalChoice?, action: String): ProposalChoice =
    (prev ?: ProposalChoice(action)).copy(
        action = action,
        eventId = if (action in EVENT_ACTIONS) p.match_event_id else null,
    )

/** Seed for the canonical event form's draft mode: the user's edits, else the proposal. */
fun draftFor(p: InboxProposalOut, memberId: String, choice: ProposalChoice?): EventCreate = EventCreate(
    member_id = memberId,
    event_type = "appointment",
    scheduled_for = choice?.date ?: p.date,
    scheduled_time = if (choice?.date != null) choice.time else p.time,
    title = choice?.title ?: p.title ?: p.clinician.orEmpty(),
    location = if (choice?.date != null) choice.location else p.location,
)

/** Fold the event form's result back into the choice — only the four fields a filing carries. */
fun applyEventEdit(choice: ProposalChoice, body: EventCreate): ProposalChoice = choice.copy(
    date = body.scheduled_for,
    time = body.scheduled_time,
    title = body.title,
    location = body.location,
)

/** A record confirmed in its canonical editor, saved only when the email is filed.
 *  Mirrors web's `RecordDraft` union; an update keeps the record it changes as [target], which
 *  reopening its editor needs, and its `changes` — only what the person changed ([changedFields]:
 *  [claimChanges], [expenseChanges], [medicationChanges]), a cleared field as an explicit JSON null.
 *  [file] is a claim's or expense's linked-file choice (null = the default, [NO_FILE] = none),
 *  checked by [effectiveLinkedFile] when the request is built. */
sealed class RecordDraft(val kind: RecordKind, val op: RecordOp) {
    abstract val key: String
    open val file: String? get() = null

    data class NewAppointment(override val key: String, val body: InboxFileNewAppointment) :
        RecordDraft(RecordKind.APPOINTMENT, RecordOp.CREATE)

    data class NewClaim(override val key: String, val body: InsuranceClaimCreate, override val file: String? = null) :
        RecordDraft(RecordKind.CLAIM, RecordOp.CREATE)

    data class ClaimUpdate(
        override val key: String,
        val target: InsuranceClaimOut,
        val changes: JsonObject,
        override val file: String? = null,
    ) : RecordDraft(RecordKind.CLAIM, RecordOp.UPDATE)

    data class NewExpense(override val key: String, val body: MedicalExpenseCreate, override val file: String? = null) :
        RecordDraft(RecordKind.EXPENSE, RecordOp.CREATE)

    data class ExpenseUpdate(
        override val key: String,
        val target: MedicalExpenseOut,
        val changes: JsonObject,
        override val file: String? = null,
    ) : RecordDraft(RecordKind.EXPENSE, RecordOp.UPDATE)

    data class NewMedication(override val key: String, val body: SupplementCreate) :
        RecordDraft(RecordKind.MEDICATION, RecordOp.CREATE)

    data class MedicationChange(override val key: String, val target: SupplementOut, val changes: JsonObject) :
        RecordDraft(RecordKind.MEDICATION, RecordOp.UPDATE)
}

/** This claim or expense draft with [choice] as its linked file; any other draft is unchanged. */
fun RecordDraft.withFile(choice: String): RecordDraft = when (this) {
    is RecordDraft.NewClaim -> copy(file = choice)
    is RecordDraft.ClaimUpdate -> copy(file = choice)
    is RecordDraft.NewExpense -> copy(file = choice)
    is RecordDraft.ExpenseUpdate -> copy(file = choice)
    is RecordDraft.NewAppointment, is RecordDraft.NewMedication, is RecordDraft.MedicationChange -> this
}

/** May this draft be filed to [memberId]? A new record is made for whoever is picked at filing;
 *  an update must still fit its record's person ([updateTargetFits]). A declared twin, pinned
 *  on the same vectors in TwinLogicTest ↔ web inbox.test.ts ↔ iOS TwinLogicTests.swift: web
 *  `lib/inbox.ts` `draftFits` ↔ iOS `UI/Inbox.swift` `draftFits`. */
fun draftFits(d: RecordDraft, memberId: String): Boolean = when (d) {
    is RecordDraft.ClaimUpdate -> updateTargetFits(d.kind, d.target.member_id, memberId)
    is RecordDraft.ExpenseUpdate -> updateTargetFits(d.kind, d.target.member_id, memberId)
    is RecordDraft.MedicationChange -> updateTargetFits(d.kind, d.target.member_id, memberId)
    is RecordDraft.NewAppointment, is RecordDraft.NewClaim, is RecordDraft.NewExpense, is RecordDraft.NewMedication -> true
}

/** The file the request would link for this draft: a claim's or expense's [effectiveLinkedFile]
 *  against what is being filed; nothing for any other kind. */
fun linkedFileFor(d: RecordDraft, keepEmail: Boolean, includedAttachmentIds: List<String>): String? =
    if (d.kind == RecordKind.CLAIM || d.kind == RecordKind.EXPENSE) {
        effectiveLinkedFile(d.file, keepEmail, includedAttachmentIds)
    } else {
        null
    }

/** [changesNothing] for a draft: an update that sets nothing and links nothing ([linkedFile], from
 *  [linkedFileFor]). A new record always has something to file. Twin: iOS `UI/Inbox.swift`. */
fun draftChangesNothing(d: RecordDraft, linkedFile: String?): Boolean = when (d) {
    is RecordDraft.ClaimUpdate -> changesNothing(d.kind, d.changes, linkedFile)
    is RecordDraft.ExpenseUpdate -> changesNothing(d.kind, d.changes, linkedFile)
    is RecordDraft.MedicationChange -> changesNothing(d.kind, d.changes, null)
    is RecordDraft.NewAppointment, is RecordDraft.NewClaim, is RecordDraft.NewExpense, is RecordDraft.NewMedication -> false
}

/** Whether this draft can be filed as it stands: an update must still fit the "File to" person
 *  and change something, or the server refuses the whole filing. File is held until every
 *  draft can — unless the filing is private, which sends none. Twin: iOS `UI/Inbox.swift`. */
fun draftCanBeFiled(d: RecordDraft, memberId: String, linkedFile: String?): Boolean =
    draftFits(d, memberId) && !draftChangesNothing(d, linkedFile)

/** Whether the record an update changes links a file already — which "no new file" keeps.
 *  Twin: iOS `UI/Inbox.swift` `RecordDraft.hasCurrentFile`. */
val RecordDraft.hasCurrentFile: Boolean
    get() = when (this) {
        is RecordDraft.ClaimUpdate -> !target.document_id.isNullOrEmpty()
        is RecordDraft.ExpenseUpdate -> !target.document_id.isNullOrEmpty()
        else -> false
    }

/** Attachments that can be filed: kept parts that passed the virus check. */
fun fileableParts(parts: List<InboxPartOut>): List<InboxPartOut> =
    parts.filter { it.kind == "attachment" && !it.infected }

/** The POST …/file body. Every fileable part is sent: included unless excluded, typed by the
 *  user's pick, else the server's suggestion, else "letter". Every proposal is sent with the
 *  user's choice, else its default. [records] go in their four lists —
 *  none at all while the filing is private, which files documents only. */
fun buildFileRequest(
    memberId: String,
    keepEmail: Boolean,
    keepPrivate: Boolean,
    parts: List<InboxPartOut>,
    excluded: Set<String>,
    types: Map<String, String>,
    proposals: List<InboxProposalOut>,
    choices: Map<String, ProposalChoice>,
    passwords: Map<String, String> = emptyMap(),
    records: List<RecordDraft> = emptyList(),
): InboxFileRequest {
    val fileParts = fileableParts(parts).map { part ->
        InboxFilePart(
            part_id = part.part_id,
            include = part.part_id !in excluded,
            document_type = types[part.part_id] ?: part.suggested_type ?: "letter",
            password = passwords[part.part_id]?.takeIf { part.part_id !in excluded && it.isNotEmpty() },
        )
    }
    val filed = if (keepPrivate) emptyList() else records
    val included = fileParts.filter { it.include }.map { it.part_id }
    fun linked(d: RecordDraft) = linkedFileFor(d, keepEmail, included)
    return InboxFileRequest(
        member_id = memberId,
        keep_email = keepEmail,
        `private` = keepPrivate,
        parts = fileParts,
        appointments = proposals.map { p ->
            val c = if (keepPrivate) ProposalChoice("skip") else currentChoice(p, choices[p.proposal_id])
            InboxFileAppointment(
                proposal_id = p.proposal_id,
                action = c.action,
                event_id = c.eventId,
                date = c.date,
                time = c.time,
                title = c.title,
                location = c.location,
                edited = c.date != null,
            )
        },
        new_appointments = filed.mapNotNull { (it as? RecordDraft.NewAppointment)?.body },
        // The server sets a claim's or expense's person and document: neither goes, and an
        // update carrying either — even a null — is refused. Gson leaves a create's nulls out; an
        // update is its change set, which never names either ([changedFields]), and goes with its
        // explicit nulls (InboxFileEntryAdapter), so a cleared field clears.
        claims = filed.mapNotNull { d ->
            when (d) {
                is RecordDraft.NewClaim ->
                    InboxFileClaim(file = linked(d), create = d.body.copy(member_id = null, document_id = null))
                is RecordDraft.ClaimUpdate -> InboxFileClaim(claim_id = d.target.id, file = linked(d), update = d.changes)
                else -> null
            }
        },
        expenses = filed.mapNotNull { d ->
            when (d) {
                is RecordDraft.NewExpense ->
                    InboxFileExpense(file = linked(d), create = d.body.copy(member_id = null, document_id = null))
                is RecordDraft.ExpenseUpdate -> InboxFileExpense(expense_id = d.target.id, file = linked(d), update = d.changes)
                else -> null
            }
        },
        // A new medication is for whoever the email is filed to NOW: "File to" may have changed
        // since it was drafted.
        medications = filed.mapNotNull { d ->
            when (d) {
                is RecordDraft.NewMedication ->
                    InboxFileMedication(create = d.body.copy(member_id = memberId, kind = "medication"))
                is RecordDraft.MedicationChange -> InboxFileMedication(supplement_id = d.target.id, update = d.changes)
                else -> null
            }
        },
    )
}

/** Which medication of a refused filing needs its duplicate review: its position in the request. */
data class ReviewedMedication(val position: Int, val review: RegimenDuplicateReviewDetail)

/** [req] with the reviews the person answered "Add another" to, by the medication's position.
 *  TWIN: web lib/inbox.ts ↔ iOS Screens/InboxScreen.swift `confirmingMedications`. */
fun confirmingMedications(req: InboxFileRequest, reviews: Map<Int, RegimenDuplicateReviewDetail>): InboxFileRequest =
    req.copy(medications = req.medications.mapIndexed { i, m ->
        val review = reviews[i] ?: return@mapIndexed m
        m.copy(
            create = m.create?.copy(confirm_duplicate = true, review_version = review.review_version),
            update = m.update?.let { JsonParser.parseString(confirmingDuplicate(it.toString(), review)).asJsonObject },
        )
    })

/** Null for any other refusal. */
fun reviewedMedication(error: Throwable?, memberId: String): ReviewedMedication? {
    val review = duplicateReview(error, memberId, "medication") ?: return null
    val position = conflictDetail(error)?.get("medication")?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isNumber } ?: return null
    return ReviewedMedication(position.asInt, review)
}

/** Files with those reviews. When the entries one was confirmed against are gone there is nothing left
 *  to review, so it goes again without that confirmation ([sendRegimen]'s rule). */
suspend fun <R> sendFiling(
    req: InboxFileRequest, reviews: Map<Int, RegimenDuplicateReviewDetail>, send: suspend (InboxFileRequest) -> R,
): R = try {
    send(confirmingMedications(req, reviews))
} catch (error: retrofit2.HttpException) {
    val refused = reviewedMedication(error, req.member_id)
    if (refused == null || refused.review.candidates.isNotEmpty() || refused.position !in reviews) throw error
    sendFiling(req, reviews - refused.position, send)
}

/** The server answers 422 "Nothing to file" otherwise — so File is disabled instead. A record on
 *  its own is something to file. */
fun canFile(req: InboxFileRequest): Boolean =
    req.keep_email || req.parts.any { it.include } || req.appointments.any { it.action != "skip" } ||
        req.new_appointments.isNotEmpty() || req.claims.isNotEmpty() || req.expenses.isNotEmpty() ||
        req.medications.isNotEmpty()

/** The email's day in [zone] (`sent_at`, else `received_at`) — a new expense's date. Null
 *  when neither parses. */
fun inboxEmailDate(sentAt: String?, receivedAt: String?, zone: java.time.ZoneId = displayZone()): String? =
    (isoToEpochMs(sentAt) ?: isoToEpochMs(receivedAt))
        ?.let { java.time.Instant.ofEpochMilli(it).atZone(zone).toLocalDate().toString() }

// Nulls left out: a record's null fields stay out of its tree, so only what a change sets lays over it.
private val overlayGson = AppGson

/** [record] as wire JSON, as this client holds it: what an update's change set is computed against
 *  ([changedFields]). A field it holds as null is left out, which [changedFields] reads as null. */
fun recordJson(record: Any): JsonObject = overlayGson.toJsonTree(record).asJsonObject

/** [target] with [changes] laid over it, key by key — how an update draft reopens its editor
 *  (the picked record overlaid with the saved change) and what its card sums up. A key
 *  [changes] leaves out keeps the record's value; an explicit JSON null (a clear) empties it. */
fun <T : Any> overlaid(target: T, changes: JsonObject): T {
    val tree = recordJson(target)
    for ((key, value) in changes.entrySet()) tree.add(key, value)
    return overlayGson.fromJson(tree, target.javaClass)
}

/** A claim update's change set — the claim editor's body ([claimUpdateBody]: exactly the fields
 *  it manages) against the claim as it was picked. Twin: iOS `UI/Inbox.swift` `claimChanges`. */
fun claimChanges(target: InsuranceClaimOut, body: InsuranceClaimCreate): JsonObject =
    changedFields(recordJson(target), claimUpdateBody(body))

/** An expense update's change set ([expenseUpdateBody] against the picked expense). Twin: iOS. */
fun expenseChanges(target: MedicalExpenseOut, body: MedicalExpenseCreate): JsonObject =
    changedFields(recordJson(target), expenseUpdateBody(body))

/** A medication change's set — the edit dialog's PATCH tree ([supplementEditPatch]) against the
 *  medication as that dialog opens it ([supplementAsEdited]). `reminder_days_before` is not the
 *  dialog's to change (it always sends 0), so it is no part of the Inbox's body; the Medications
 *  page keeps sending it. A changed schedule also carries the body's `timing` whenever it differs
 *  from the STORED one. The dialog moves a pre-schedule time of day ("bedtime") onto dose 1 and
 *  sends no `timing` of its own, so without it a dose 1 set to "No label" leaves "bedtime" stored:
 *  every summary says "At bedtime" again, and the card reopens with it back on dose 1.
 *  Twins: iOS `UI/Inbox.swift` `medicationChanges`, web `components/inbox/RecordDrafts.tsx`. */
fun medicationChanges(target: SupplementOut, patch: JsonObject): JsonObject {
    val body = patch.deepCopy().apply { remove("reminder_days_before") }
    val changes = changedFields(supplementAsEdited(target), body)
    val timing = body.get("timing")
    if (changes.has("schedule") && !same(timing, recordJson(target).get("timing"))) {
        changes.add("timing", timing ?: JsonNull.INSTANCE)
    }
    return changes
}

/** "Which medication?" lists [memberId]'s own active medications that aren't private: a
 *  filing's Keep private decides for everything in it, so a private one can't change from here.
 *  Twin: iOS `UI/Inbox.swift` `pickableMedications`. */
fun pickableMedications(all: List<SupplementOut>, memberId: String): List<SupplementOut> =
    all.filter { theirs(it, memberId) && !it.exclude_from_processing }

/** Whether "Which medication?" left one of [memberId]'s medications out for being private — the
 *  picker then says so ([PRIVATE_MEDICATIONS_NOTE]). Twin: iOS `UI/Inbox.swift`. */
fun privateMedicationsLeftOut(all: List<SupplementOut>, memberId: String): Boolean =
    all.any { theirs(it, memberId) && it.exclude_from_processing }

private fun theirs(s: SupplementOut, memberId: String): Boolean =
    s.active && s.kind == "medication" && updateTargetFits(RecordKind.MEDICATION, s.member_id, memberId)

/** A draft card's summary line: the record's fields joined with " · ", blanks
 *  skipped. An update leads with the record it changes, then each piece its change makes read
 *  differently — the record with the change laid over it, piece by piece against the record; money
 *  as formatted WITH its currency, so a currency-only change shows (as web). */
fun recordDraftSummary(d: RecordDraft): String = when (d) {
    is RecordDraft.NewAppointment -> listOf(
        fmtDate(d.body.date),
        d.body.time?.let { t -> runCatching { fmtTime(java.time.LocalTime.parse(t)) }.getOrDefault(t) },
        d.body.title,
        d.body.location,
    )
    is RecordDraft.NewClaim -> claimFacts(d.body.provider, d.body.status, d.body.billed_amount, d.body.currency)
    is RecordDraft.ClaimUpdate -> {
        val after = overlaid(d.target, d.changes)
        listOf(claimLabel(d.target)) + changedPieces(
            claimFacts(after.provider, after.status, after.billed_amount, after.currency),
            claimFacts(d.target.provider, d.target.status, d.target.billed_amount, d.target.currency),
        )
    }
    is RecordDraft.NewExpense -> expenseFacts(d.body.paid_to, d.body.category, d.body.amount, d.body.currency)
    is RecordDraft.ExpenseUpdate -> {
        val after = overlaid(d.target, d.changes)
        listOf(expenseLabel(d.target)) + changedPieces(
            expenseFacts(after.paid_to, after.category, after.amount, after.currency),
            expenseFacts(d.target.paid_to, d.target.category, d.target.amount, d.target.currency),
        )
    }
    is RecordDraft.NewMedication -> listOf(d.body.name, doseLine(d.body.dose, d.body.dose_unit))
    is RecordDraft.MedicationChange -> {
        // A medication's fields are [name, dose]: a new name follows the old one, then a new dose.
        val after = overlaid(d.target, d.changes)
        listOf(d.target.name) + changedPieces(listOf(after.name, doseLine(after)), listOf(d.target.name, doseLine(d.target)))
    }
}.filterNot { it.isNullOrBlank() }.joinToString(" · ")

private fun claimFacts(provider: String?, status: String?, billed: Double?, currency: String?): List<String?> =
    listOf(provider, status?.let(::claimStatusLabel), billed?.let { formatMoney(it, currency) })

private fun expenseFacts(paidTo: String?, category: String?, amount: Double?, currency: String?): List<String?> =
    listOf(paidTo, category?.let(::expenseCategoryLabel), amount?.let { formatMoney(it, currency) })

/** Each piece of [after] that reads differently from the same piece of [before]; null otherwise. */
private fun changedPieces(after: List<String?>, before: List<String?>): List<String?> =
    after.mapIndexed { i, piece -> piece.takeIf { it != before[i] } }

/** Twin: iOS UI/Inbox.swift. Discard includes queued/processing mail; terminal items cannot mutate. */
fun canDiscardInboxItem(status: String?, editable: Boolean): Boolean =
    editable && status in setOf("received", "processing", "policy_paused", "ready", "held", "failed")

// TWIN: web/src/lib/inbox.ts ↔ iOS UI/Inbox.swift; pinned by ui.EmailInSettingsTest / EmailInConsentTests.
const val EMAIL_IN_CONSENT_LABEL =
    "I agree to this US processing of emails I choose to forward, including health information."
const val EMAIL_IN_SELF_HOSTED_CONSENT_LABEL =
    "I agree to the email processing described above, including health information."
const val EMAIL_IN_ENABLE_LABEL =
    "Agree and turn on Email-in"
const val EMAIL_IN_NOT_NOW =
    "Not now"
const val EMAIL_IN_PAUSED_NOTE =
    "Email-in is paused until you review the current email-processing policy. Your existing Inbox items are still available."
const val EMAIL_IN_PROCESSING_PAUSED_NOTE =
    "Email-in processing is paused. Your existing Inbox items are still available."
const val EMAIL_IN_FORWARDING_CHANGED_NOTE =
    "Your forwarding address has changed. Update any forwarding rules to use your new address."
const val EMAIL_IN_UNAVAILABLE_NOTE =
    "Email-in receiving is unavailable on this deployment. Your existing Inbox items are still available."
const val EMAIL_IN_SENDERS_NOTE = "Confirmed and accepted senders can be processed automatically when sender checks pass. Other emails wait for your approval."
const val EMAIL_IN_SETUP_OFF_NOTE =
    "Turn on Email-in to get your forwarding address, then add the address you will forward from."

fun canSubmitProcessorConsent(version: String?, fingerprint: String?, setupAvailable: Boolean, agreed: Boolean, busy: Boolean): Boolean =
    !version.isNullOrBlank() && fingerprint?.matches(Regex("[a-f0-9]{64}")) == true && setupAvailable && agreed && !busy

fun processorConsentAction(
    action: String, version: String?, fingerprint: String?, previousAddressId: String?,
    setupAvailable: Boolean, agreed: Boolean, busy: Boolean,
): com.dossiermd.data.InboundAddressAction? {
    if (action !in setOf("enable", "rotate") || !canSubmitProcessorConsent(version, fingerprint, setupAvailable, agreed, busy)) return null
    if (action == "rotate" && previousAddressId.isNullOrBlank()) return null
    return com.dossiermd.data.InboundAddressAction(
        action, com.dossiermd.data.InboundProcessorConsent(true, version!!, fingerprint!!),
        if (action == "rotate") previousAddressId else null,
    )
}

fun trustedSenderExplanation(origin: String, confirmed: Boolean, address: String): String = when {
    origin == "accepted" -> "You chose to accept this sender. Emails can be processed automatically when sender checks pass."
    confirmed -> "Emails from this confirmed address can be processed automatically when sender checks pass."
    else -> "Check $address for a confirmation email and open its link. Until confirmed, emails from this sender wait for your approval."
}
