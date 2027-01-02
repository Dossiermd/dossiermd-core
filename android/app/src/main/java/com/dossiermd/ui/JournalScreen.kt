package com.dossiermd.ui

import androidx.compose.foundation.background
import com.dossiermd.ui.theme.ControlShape
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.draw.alpha
import androidx.compose.material3.IconButton
import androidx.compose.material.icons.outlined.Lock
import androidx.compose.material.icons.outlined.EditNote
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.border
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Bedtime
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material.icons.outlined.Delete
import com.dossiermd.ui.design.ChoicePill
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.ReadFactSection
import com.dossiermd.ui.design.readFact
import com.dossiermd.ui.design.ScreenTitleVariant
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.design.SwipeAction
import com.dossiermd.ui.design.SwipeRow
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import com.dossiermd.data.offline.journalCaptureMatchesRead
import com.dossiermd.data.JournalEntryOut
import com.dossiermd.data.JournalEntryUpsert
import com.dossiermd.data.JournalVisibilityUpdate
import com.dossiermd.data.MemberDto
import com.dossiermd.data.RecordOut
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.design.SectionLoading
import com.dossiermd.ui.theme.moodColor
import kotlin.math.abs
import kotlin.math.roundToInt
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

// Twin of web/src/lib/journal.ts (+ iOS Screens/JournalScreen.swift). A private daily diary
// — one entry per person per day (the editor upserts today's in place); NEVER in reports/
// shares, and all analytics here are computed ON-DEVICE and never leave the app.
internal data class Mood(val value: Int, val emoji: String, val label: String)

internal val MOODS =
    listOf(
        Mood(1, "😞", "Rough"),
        Mood(2, "😕", "Low"),
        Mood(3, "😐", "Okay"),
        Mood(4, "🙂", "Good"),
        Mood(5, "😄", "Great"),
    )

private fun moodEmoji(m: Int?): String? = MOODS.firstOrNull { it.value == m }?.emoji

// Curated factor/symptom/activity suggestions — one-tap chips that keep tags canonical.
internal val FACTOR_SUGGESTIONS =
    listOf(
        "good sleep", "poor sleep", "exercise", "stress", "anxious", "low energy", "fatigue",
        "pain", "headache", "nausea", "good day", "hard day", "work", "social", "family",
        "caffeine", "alcohol", "travel", "period", "relaxed", "outdoors", "productive",
    )

// Gentle, health-aware writing prompts (the "guided journaling" feel with zero AI).
private val PROMPTS =
    listOf(
        "How did your body feel today?",
        "Any symptoms worth noting — when did they start or ease?",
        "What affected your energy today?",
        "How did you sleep, and how did it show up today?",
        "One thing that went well, and one that was hard.",
        "Has anything changed in how you're feeling since yesterday?",
        "What's on your mind about your health right now?",
        "Did anything trigger — or ease — how you felt?",
        "What did you do for yourself today?",
        "Anything you'd want to remember to tell your doctor?",
        "How's your stress, and what's driving it?",
        "What are you grateful for today?",
    )

// The same prompts when a caregiver writes for someone who has no login: same order, same length.
private fun promptsAbout(name: String) =
    listOf(
        "How did $name's body feel today?",
        "Any symptoms worth noting — when did they start or ease?",
        "What affected $name's energy today?",
        "How did $name sleep, and how did it show up today?",
        "One thing that went well, and one that was hard.",
        "Has anything changed in how $name is feeling since yesterday?",
        "What's on $name's mind about their health right now?",
        "Did anything trigger — or ease — how $name felt?",
        "What did $name enjoy today?",
        "Anything you'd want to remember to tell $name's doctor?",
        "How's $name's stress, and what's driving it?",
        "What was a good moment for $name today?",
    )

/** [about]: the person a caregiver writes for, or null in the writer's own journal. */
internal fun promptForDate(iso: String, about: String? = null): String {
    val doy = java.time.LocalDate.parse(iso).dayOfYear
    val prompts = about?.let(::promptsAbout) ?: PROMPTS
    return prompts[((doy % prompts.size) + prompts.size) % prompts.size]
}

/** What today's entry asks. TWIN: web `journalQuestion`, iOS `journalQuestion`. */
internal fun journalQuestion(about: String?): String = "How was ${about?.let { "$it's" } ?: "your"} day?"

/** The server keeps ten tags on a day. */
private const val MAX_TAGS = 10

// --- journal visibility -----------------------------------
// TWIN of web `lib/journal.ts` (isJournalAuthor / canReadJournal / canSetJournalVisibility)
// ↔ iOS `Screens/JournalScreen.swift`. These mirror the server's require_journal_access so
// the UI hides what the API would refuse; the server stays authoritative.

/** This person's journal belongs to the signed-in user (server rule 2). */
fun isJournalAuthor(member: MemberDto?, userId: String?): Boolean =
    member != null && userId != null && member.user_id == userId

/** What the journal says when a private note cannot be sealed. Never sent in plain instead. */
internal const val JOURNAL_KEY_LOCKED = com.dossiermd.security.VaultCustody.JOURNAL_KEY_LOCKED

/**
 * Whose key seals this person's journal text, or null when it is not sealed: the signed-in user's
 * own journal, also while it is shared with the family (only ui/JournalShare.kt sends its words
 * readable). ONE rule for the typed entry (below) and the dictated one
 * (`VoiceApplyRequest.sealedJournal`). TWIN: web pages/JournalPage.tsx `sealAuthorUserId`.
 */
internal fun journalSealAuthor(member: MemberDto?, userId: String): String? =
    if (isJournalAuthor(member, userId)) userId else null

/**
 * Whether the signed-in user may READ this person's journal: their own (rule 2), an
 * unclaimed person's while they can edit (rules 3/4 — never a viewer), or one its author
 * has shared with the family (rule 5).
 */
fun canReadJournal(member: MemberDto?, userId: String?, canEdit: Boolean): Boolean {
    if (member == null) return false
    if (isJournalAuthor(member, userId)) return true
    if (member.user_id == null) return canEdit
    return member.journal_visibility == "family"
}

/**
 * Whether the signed-in user may change who sees this journal — the author, or a caregiver
 * while the person is unclaimed. Never someone who merely READS a shared journal, and never
 * a unit owner/admin over another adult: that exclusion is the point of the control.
 */
fun canSetJournalVisibility(member: MemberDto?, userId: String?, canEdit: Boolean): Boolean {
    if (member == null || !canEdit) return false
    if (isJournalAuthor(member, userId)) return true
    return member.user_id == null
}

/** Consecutive days ending today (or yesterday if today isn't logged) — mirrors web streakDays. */
private fun journalStreak(logged: Set<String>, todayIso: String): Int {
    var cursor =
        if (logged.contains(todayIso)) todayIso
        else java.time.LocalDate.parse(todayIso).minusDays(1).toString()
    var run = 0
    while (logged.contains(cursor)) {
        run += 1
        cursor = java.time.LocalDate.parse(cursor).minusDays(1).toString()
    }
    return run
}

internal fun averageMood(moods: List<Int?>): Double? {
    val v = moods.filterNotNull()
    return if (v.isEmpty()) null else v.average()
}

// --- On-device "what affects your mood" (twin of web moodInsights) ---
// A factor is a tag the person typed, a condition they linked, or one DERIVED from another
// domain (a short night) — derived factors let the same correlation answer "does sleep affect
// my mood?" without asking anyone to tag it by hand. TWIN: web `FactorKind`.
internal data class FactorRef(val key: String, val label: String, val kind: String) // "tag" | "condition" | "derived"

internal data class EntryFactors(val mood: Int?, val factors: List<FactorRef>)

internal data class FactorImpact(
    val key: String,
    val label: String,
    val kind: String,
    val daysWith: Int,
    val avgWith: Double,
    val avgWithout: Double,
    val delta: Double, // avgWith − avgWithout
)

/** For each factor, mean mood on days that carry it vs days that don't; only factors with at
 *  least [minN] rated days on BOTH sides are returned, strongest effect first. Purely local. */
internal fun moodInsights(entries: List<EntryFactors>, minN: Int = 3): List<FactorImpact> {
    val rated = entries.filter { it.mood != null }
    if (rated.size < minN * 2) return emptyList()
    val meta = HashMap<String, Pair<String, String>>()
    val withMoods = HashMap<String, MutableList<Int>>()
    for (e in rated) {
        val seen = HashSet<String>()
        for (f in e.factors) {
            if (!seen.add(f.key)) continue
            meta.getOrPut(f.key) { f.label to f.kind }
            withMoods.getOrPut(f.key) { mutableListOf() }.add(e.mood!!)
        }
    }
    val impacts = ArrayList<FactorImpact>()
    for ((key, w) in withMoods) {
        val without = rated.filter { e -> e.factors.none { it.key == key } }.map { it.mood!! }
        if (w.size < minN || without.size < minN) continue
        val avgWith = w.average()
        val avgWithout = without.average()
        val (label, kind) = meta[key]!!
        impacts.add(FactorImpact(key, label, kind, w.size, avgWith, avgWithout, avgWith - avgWithout))
    }
    return impacts.sortedByDescending { abs(it.delta) }
}

/**
 * Whether "Save today's entry" may be offered. A whole-day PUT REPLACES the server's copy of that
 * day, so it may only be built on a day we actually read: a `Result.failure` is non-null, and
 * treating it as an empty day is how an offline save silently destroyed an entry written online.
 *
 * [hasOtherContent] carries the rest of the editor — a mood, a tag, a linked condition — so a
 * mood-only day stays savable.
 */
internal fun journalSaveEnabled(
    entriesState: Result<List<JournalEntryOut>>?,
    text: String,
    hasOtherContent: Boolean = false,
): Boolean =
    entriesState?.isSuccess == true &&
        (text.isNotBlank() || hasOtherContent) &&
        // An oversized entry is refused here (inline error), never sent.
        !clinicalTextTooLarge(text)

/**
 * The capture that STANDS for a day: the latest, and on a tie the LAST enqueued — which is the one
 * the FIFO replays last, so it is the body that will win. `maxByOrNull` keeps the FIRST maximum,
 * so two captures in the same millisecond re-seeded the editor from the OLDER body while the queue
 * replayed the newer one.
 */
internal fun latestJournalCapturePerDay(
    captures: List<QueuedWrite<JournalEntryUpsert>>,
): Map<String, QueuedWrite<JournalEntryUpsert>> =
    captures.groupBy { it.body.entry_date }.mapValues { (_, day) ->
        day.reduce { latest, next -> if (next.capturedAtEpochMs >= latest.capturedAtEpochMs) next else latest }
    }

/**
 * Why the editor is withholding Save, or null when it isn't.
 *
 * A read that has not ANSWERED yet is not a read that FAILED: claiming the day "can't be opened"
 * while it is still loading is a false statement rendered for up to the 20 s read deadline, so the
 * two states say different things.
 */
internal fun journalEditorNotice(
    entriesState: Result<List<JournalEntryOut>>?,
): String? = when {
    entriesState == null -> JOURNAL_DAY_LOADING
    entriesState.isSuccess -> null
    else -> JOURNAL_UNREADABLE_DAY
}

/**
 * Said while the day's read is still in flight — the editor is blank because we don't know yet.
 *
 * It names SAVE, not editing, because on Android the field stays live: this app never stops
 * someone writing while a read is slow, and the read is the thing that can take 20 s. (Web's
 * counterpart copy says "editing" because web withholds the whole editor.)
 */
internal const val JOURNAL_DAY_LOADING =
    "Save is paused until today's entry loads, so a blank page can't overwrite what you already wrote."

/**
 * Said where the Save button is withheld, so a disabled control is never unexplained.
 *
 * "Savable", not "editable": the field stays live in this state — only Save is withheld — and a
 * sentence that says otherwise while the cursor still blinks is the same false statement this
 * repair exists to remove. Same reason as [JOURNAL_DAY_LOADING].
 */
internal const val JOURNAL_UNREADABLE_DAY =
    "Today's entry can't be opened right now, so saving would replace whatever is " +
        "already written. It'll be savable again when this list loads."

/** A captured day's words, or null while its sealed text cannot be opened here. */
internal fun capturedJournalDraft(q: QueuedWrite<JournalEntryUpsert>, userId: String): JournalDraft? {
    val sealed = q.body.encrypted_text?.takeIf { it.isNotBlank() }
    val words = if (q.body.text.isNotEmpty() || sealed == null) q.body.text else {
        com.dossiermd.security.VaultCustody.decryptJournalText(userId, q.body.entry_date, sealed) ?: return null
    }
    return JournalDraft(words, q.body.mood, q.body.tags, q.body.record_ids, sealed)
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun JournalScreen(
    repo: com.dossiermd.data.DossierMDRepository,
    session: com.dossiermd.data.Session,
    preselectMemberId: String? = null,
    todayDate: java.time.LocalDate = java.time.LocalDate.now(displayZone()),
) {
    val fid = session.activeFamilyId
    val scope = rememberCoroutineScope()
    var refresh by remember { mutableStateOf(0) }

    val membersState by androidx.compose.runtime.key(fid) { load(fid to refresh) { repo.api.members(fid) } }
    // Read-safe: who is on screen; the screen shows its own error when people fail to load.
    val members = (membersState?.getOrNull()) ?: emptyList()
    val memberId =
        preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId ?: members.firstOrNull()?.id

    val activeMemberDto = members.firstOrNull { it.id == memberId }
    val mayRead = session.flag("journal") && activeMemberDto?.linked_unit_name == null &&
        canReadJournal(activeMemberDto, session.me.id, session.canEdit)
    val editable = session.flag("journal") && activeMemberDto?.linked_unit_name == null &&
        canSetJournalVisibility(activeMemberDto, session.me.id, session.canEdit)
    val mayShare = editable
    val todayIso = todayDate.toString()
    val since = todayDate.minusDays(89).toString()

    // The day in the editor: today, but words being typed keep their own day past midnight, and an
    // unsaved draft of an earlier day is offered back under that day.
    val editor = remember(session.me.id, fid, memberId) { JournalEditorState() }
    var day by remember(editor) { mutableStateOf(todayIso) }
    val captureRead = rememberPendingCaptures(repo, fid, session.me.id)
    val captures = captureRead.writes
    // A draft or a refused save can be older than the listed window; its day is then read on its own.
    val olderDays = remember(captures, fid, memberId, day, since) {
        val refused = if (memberId == null) emptyList() else queuedJournalEntries(captures.filter(::isJournalConflict), fid, memberId)
        (refused.map { it.body.entry_date } + day).filter { it < since }.distinct().sorted()
    }
    val journalRead by androidx.compose.runtime.key(fid, memberId, mayRead) { load(listOf(fid, memberId, refresh, mayRead, olderDays)) {
        if (memberId == null || !mayRead) JournalRead(emptyList())
        else {
            val answered = repo.offlineQueue()?.projectionSnapshot().orEmpty()
                .filter { it.kind == "journal_entry" && (it.confirmedId != null || isJournalConflict(it)) }.map { it.idempotencyKey }.toSet()
            val rows = repo.api.journalEntries(fid, memberId, start = since, end = todayIso) +
                olderDays.flatMap { repo.api.journalEntries(fid, memberId, start = it, end = it) }
            val entries = rows.distinctBy { it.id }.map { com.dossiermd.security.VaultCustody.decryptJournalEntry(it, fid, memberId) }
            if (OfflineState.offline) JournalRead(entries) else JournalRead(entries, answered, olderDays.toSet())
        }
    } }
    val entriesState = remember(journalRead) { journalRead?.map { it.entries } }
    // Null until a read lands: a failed one confirms no capture and leaves an older day unread, so
    // the capture stays and Save is withheld.
    val landedRead = journalRead?.getOrNull()
    val answered = if (landedRead == null) emptySet() else landedRead.answered
    fun dayRead(iso: String) = iso >= since || (landedRead != null && iso in landedRead.olderDays)
    // Read-safe: the entry list and Save both wait for a landed read.
    val syncedEntries = (entriesState?.getOrNull()) ?: emptyList()
    // A queued save IS the day's entry until it replays: the PUT is a
    // whole-day replace, so the latest capture for a day stands in for whatever the vault still
    // holds. Reopening the day offline therefore shows what was typed, tagged "Queued".
    OnCaptureConfirmed(captures, fid, setOf("journal_entry")) { refresh++ }
    val projection = remember(fid, session.me.id, memberId) { com.dossiermd.data.offline.PendingProjection<JournalEntryOut>() }
    val pending = projection.update(captures, syncedEntries.map { it.id }.toSet(), answered) {
        journalCaptureMatchesRead(it, syncedEntries, captures)
    }
    // A save refused because its day changed is not the day's entry: it waits for the person to
    // choose, in its own card (RefusedJournalCapture).
    val conflicts = remember(pending, fid, memberId) {
        if (memberId == null) emptyList()
        else pending.filter(::isJournalConflict).flatMap { write -> queuedJournalEntries(listOf(write), fid, memberId).map { write to it } }
    }
    LaunchedEffect(conflicts.map { it.first.idempotencyKey }) { if (conflicts.isNotEmpty()) refresh++ }
    val queued = remember(pending, fid, memberId) {
        if (memberId == null) emptyList() else queuedJournalEntries(pending.filterNot(::isJournalConflict), fid, memberId)
    }
    val queuedByDay = remember(queued) { latestJournalCapturePerDay(queued) }
    val entries = remember(syncedEntries, queuedByDay) {
        syncedEntries.filterNot { it.entry_date in queuedByDay } +
            queuedByDay.values.map { q ->
                JournalEntryOut(
                    id = q.id,
                    member_id = q.body.member_id,
                    entry_date = q.body.entry_date,
                    text = capturedJournalDraft(q, session.me.id)?.text.orEmpty(),
                    encrypted_text = q.body.encrypted_text,
                    author_user_id = if (!q.body.encrypted_text.isNullOrBlank()) session.me.id else null,
                    mood = q.body.mood,
                    tags = q.body.tags,
                    record_ids = q.body.record_ids,
                )
            }
    }
    // The same window of nights, so "what affects your mood" can test a SHORT NIGHT alongside
    // the tags and conditions the person entered by hand. Everything stays on-device: sleep is
    // Tier-1 and the journal's analytics never leave the app.
    val nightsState by androidx.compose.runtime.key(fid, memberId, mayRead) { load(listOf(fid, memberId, refresh, mayRead)) {
        if (memberId == null || !mayRead) emptyList() else repo.api.sleepEntries(fid, memberId, start = since, end = todayIso)
    } }
    // Read-safe: an optional input to insights, which say nothing without it.
    val nights = (nightsState?.getOrNull()) ?: emptyList()
    // The person's records — linkable conditions + name resolution for linked ids.
    var recordsRetry by remember { mutableStateOf(0) }
    val recordsState by androidx.compose.runtime.key(fid, memberId, mayRead) { featureLoad(session, emptyList(), listOf(fid, memberId, refresh, recordsRetry, mayRead)) {
        if (memberId == null || !mayRead) RecordsRead(emptyList(), complete = true) else readRecordsOrSaved(repo.api, fid, memberId)
    } }
    // Read-safe: the picker shows its own failure; saved links stay.
    val records = recordsState?.getOrNull()?.rows ?: emptyList()
    fun recordName(id: String): String = records.firstOrNull { it.id == id }?.title ?: "Linked condition"

    val logged = entries.map { it.entry_date }.toSet()
    val streak = journalStreak(logged, todayIso)

    val dayEntry = entries.firstOrNull { it.entry_date == day }
    val dayUndecrypted = dayEntry?.sealedHere == true
    val dayLocked = dayUndecrypted || dayEntry?.keyMissing == true
    val dayCaptures = queued.filter { it.body.entry_date == day }
    val dayCapture = queuedByDay[day]
    // An earlier save of this day is still on its way, so the version the next one replaces is not
    // known yet: a second save is held, as on the cycle day editor. TWIN: iOS JournalScreen.
    val sending = dayCaptures.any { it.willReplay }
    val landing = dayCaptures.any { q -> captures.any { it.idempotencyKey == q.idempotencyKey && it.confirmedId != null } }
    val dayKnown = mayRead && captureRead.ready && (entriesState?.isSuccess == true && dayRead(day) || dayCapture != null)
    val dayContent = remember(dayEntry) { dayEntry?.toDraft() ?: JournalDraft() }
    val dayRevision = if (dayCapture != null) dayCapture.body.expected_updated_at else seenRevision(dayEntry)
    val sealAuthor = journalSealAuthor(activeMemberDto, session.me.id)
    val shareContext = androidx.compose.ui.platform.LocalContext.current.applicationContext
    val shareState = remember(session.me.id, fid, memberId) { JournalShareState() }

    // The save is the canonical keyed whole-day PUT: busy, a frozen retained attempt, error and
    // Retry in place. The offline receipt is DERIVED from the queue rather than from the moment
    // of the tap, so it is still there when the day is reopened. TWIN: web JournalPage EntryEditor.
    val journalMemory = rememberCreateFormMemory(repo, fid, listOf(memberId, "journal-today"))
    val journalWrite = rememberCreateFormWrite(repo, fid, "journal-$day", memory = journalMemory)
    val locked = journalWrite.editsLocked

    // Unsaved words from an earlier visit come back first; the editor waits for that read, so
    // nothing typed can overwrite them. [unreadable]: days whose words are there but do not open.
    // Nothing writes over or removes those; only a confirmed discard does.
    var draftRound by remember(editor) { mutableStateOf(0) }
    var draftReady by remember(editor) { mutableStateOf(false) }
    var unreadable by remember(editor) { mutableStateOf<List<UnreadableJournalDraft>>(emptyList()) }
    fun draftUnopened() = unreadable.any { it.day == day }
    LaunchedEffect(editor, editable, draftRound) {
        // A refresh reads the people again, which switches [editable] off and on: words on screen stay.
        if (!editable || memberId == null || draftReady) return@LaunchedEffect
        val found = openJournalDrafts(repo.journalDrafts(session.me.id, fid, memberId), session.me.id)
        unreadable = found.unreadable
        val kept = found.newest
        if (kept != null) {
            day = kept.day
            editor.restore(kept.words, kept.base)
        } else if (day != todayIso) {
            day = todayIso
            editor.seed(JournalDraft(), null)
        }
        draftReady = true
    }
    fun forgetDraft() {
        if (memberId != null && !draftUnopened()) repo.keepJournalDraft(session.me.id, fid, memberId, day, null)
    }
    /** The words of [day] are saved, or given up: back to today, or to an older draft. */
    fun finishDay() {
        forgetDraft()
        if (day != todayIso) { editor.seed(JournalDraft(), null); draftReady = false; draftRound++ }
    }
    LaunchedEffect(todayIso) {
        if (draftReady && day != todayIso && !editor.dirty && journalWrite.snapshot == null) finishDay()
    }
    // What the day holds has landed or changed. An unresolved save pins the editor. Words that wait in
    // a refused capture are shown there, not twice.
    val waiting = remember(conflicts, day) {
        conflicts.filter { it.second.body.entry_date == day }.mapNotNull { capturedJournalDraft(it.second, session.me.id) }
    }
    val ready = draftReady && dayKnown
    val settled = ready && journalWrite.snapshot == null
    LaunchedEffect(editor, day, settled, dayContent, dayRevision, waiting) {
        if (!settled) return@LaunchedEffect
        if (waiting.any { editor.draft.sameAs(it) }) editor.seed(dayContent, dayRevision)
        else editor.follow(dayContent, dayRevision)
    }
    val flushDraft = remember(editor) { arrayOf<(() -> Unit)?>(null) }
    SideEffect {
        // While the people are read again whose journal this is, and so whether its text must be
        // sealed, is unknown: the last answer stands.
        if (!draftReady || draftUnopened() || memberId == null) flushDraft[0] = null
        else if (activeMemberDto != null) {
            flushDraft[0] = {
                if (editor.dirty) StoredJournalDraft.of(editor.draft, editor.base, sealAuthor, day, fid, memberId)
                    ?.let { repo.keepJournalDraft(session.me.id, fid, memberId, day, it) }
            }
        }
    }
    LaunchedEffect(editor, day, draftReady, draftUnopened(), editor.draft, editor.dirty, editor.base) {
        if (!draftReady) return@LaunchedEffect
        if (!editor.dirty) forgetDraft()
        else { kotlinx.coroutines.delay(500); flushDraft[0]?.invoke() }
    }
    /** Words that did not open may open now, or be lost for good. Never replaces words on screen, nor a
     *  save that is not settled: nothing would fill the form again. */
    suspend fun lookAgain() {
        if (memberId == null || !draftReady || unreadable.all { it.damaged }) return
        val now = openJournalDrafts(repo.journalDrafts(session.me.id, fid, memberId), session.me.id).unreadable
        if (unreadable.any { old -> now.none { it.day == old.day } } && !editor.dirty && journalWrite.snapshot == null) {
            editor.seed(JournalDraft(), null); draftReady = false; draftRound++
        } else {
            // A day that opens by now stays listed until it can be shown, so nothing writes over it.
            unreadable = unreadable.map { old -> now.firstOrNull { it.day == old.day && it.damaged } ?: old }
        }
    }
    // On return to the app, once the form is free, and when the queue changes: the shell's notice may
    // have discarded a dead key.
    var starts by remember { mutableStateOf(0) }
    val queue = remember(repo) { repo.offlineQueue() }
    val queueRevision by remember(queue) { queue?.revision ?: kotlinx.coroutines.flow.MutableStateFlow(0L) }.collectAsState()
    val free = !editor.dirty && journalWrite.snapshot == null
    LaunchedEffect(editor, starts, queueRevision, free) { lookAgain() }
    // Leaving the screen or the app inside that half second still keeps the last words.
    val lifecycle = androidx.lifecycle.compose.LocalLifecycleOwner.current.lifecycle
    DisposableEffect(editor, lifecycle) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_STOP) flushDraft[0]?.invoke()
            if (event == Lifecycle.Event.ON_START) starts++
        }
        lifecycle.addObserver(observer)
        onDispose { lifecycle.removeObserver(observer); flushDraft[0]?.invoke() }
    }
    var tagSheet by remember(editor) { mutableStateOf(false) }
    var conditionSheet by remember(editor) { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    // The entry the person is asked about: the version they saw, whatever a refresh brings meanwhile.
    var toDelete by remember(session.me.id, fid, memberId) { mutableStateOf<JournalEntryOut?>(null) }
    // The day changed since: [toDelete] is now the newer entry, shown inside the question.
    var deleteChanged by remember(session.me.id, fid, memberId) { mutableStateOf(false) }

    // Someone without a login: the page names them, because "you" would mean the writer.
    val about = activeMemberDto?.display_name?.takeIf { !isJournalAuthor(activeMemberDto, session.me.id) }

    ScreenColumn(
        "Journal",
        titleVariant = ScreenTitleVariant.PROMINENT,
        intro = "A private daily journal".takeIf { !mayRead },
    ) {
        if (membersState?.isSuccess != true) {
            ListState(membersState, empty = "No people available.", onRetry = { refresh++ }) { }
            return@ScreenColumn
        }
        if (memberId == null) {
            MutedText("No person selected.")
            return@ScreenColumn
        }

        // Someone else's private diary — say so plainly rather than rendering it as empty,
        // which would read as "they haven't written anything".
        if (!mayRead) {
            SectionCard("Private") {
                // Named first: a quoted fallback nested inside the template defeats the create-site lexer.
                val author = activeMemberDto?.display_name ?: "This person's"
                MutedText(
                    "$author's journal is private to them. " +
                        "Only they can choose to share it with the family."
                )
            }
            return@ScreenColumn
        }

        JournalPrivacyLine(
            when {
                activeMemberDto?.journal_visibility == "family" -> "Shared with your family."
                about == null -> "Private to you."
                else -> "Caregivers only."
            } + " Never in reports or shares.",
            onOpen = if (mayShare) ({ shareState.open = true }) else null,
        )
        if (mayShare && activeMemberDto != null) {
            JournalVisibility(
                repo, shareContext, scope, shareState, fid, activeMemberDto,
                unitName = session.me.units.firstOrNull { it.id == fid }?.name ?: "your family",
                authorUserId = session.me.id.takeIf { isJournalAuthor(activeMemberDto, it) },
                entries = syncedEntries,
                onChanged = { refresh++ },
            )
        }

        val streakText = if (streak > 0) "🔥 $streak day${if (streak == 1) "" else "s"} in a row" else null
        if (!editable && streakText != null) Text(streakText, fontWeight = FontWeight.SemiBold)

        conflicts.forEach { (write, q) ->
            androidx.compose.runtime.key(write.idempotencyKey) {
                val savedEntry = syncedEntries.firstOrNull { it.entry_date == q.body.entry_date }
                RefusedJournalCapture(
                    repo, fid, write, q.body,
                    mine = remember(q) { capturedJournalDraft(q, session.me.id) },
                    saved = savedEntry,
                    seen = write.idempotencyKey in answered && dayRead(q.body.entry_date) && !OfflineState.offline,
                    editable = editable && queued.none { it.body.entry_date == q.body.entry_date && it.willReplay },
                    sealAuthor = sealAuthor,
                    recordName = { recordName(it) },
                    onReadAgain = { refresh++ },
                    onSettled = { refresh++ },
                )
                Spacer(Modifier.height(12.dp))
            }
        }

        if (editable && draftReady) {
            unreadable.forEach { draft ->
                androidx.compose.runtime.key(draft.day) {
                    UnreadableJournalDraftNotice(draft, editing = draft.day == day) {
                        val gone = repo.discardJournalDraft(session.me.id, fid, memberId, draft.day)
                        val still = !gone && draft in openJournalDrafts(repo.journalDrafts(session.me.id, fid, memberId), session.me.id).unreadable
                        if (gone) unreadable = unreadable - draft
                        else if (!still) {
                            // They may open again: read them, unless that would replace words on screen.
                            unreadable = unreadable.map { if (it == draft) it.copy(damaged = false) else it }
                            if (!editor.dirty && journalWrite.snapshot == null) { editor.seed(JournalDraft(), null); draftReady = false; draftRound++ }
                        }
                        !still
                    }
                    Spacer(Modifier.height(12.dp))
                }
            }
        }
        if (editable && !draftReady) {
            SectionLoading()
        } else if (editable) {
            val isToday = day == todayIso
            val moved = ready && !sending && !landing && !dayLocked && editor.moved(dayRevision)
            val question = if (isToday) journalQuestion(about) else "Entry for ${fmtDate(day)}"
            SectionCard {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                // Side by side while both fit, else under each other.
                FlowRow(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, itemVerticalAlignment = Alignment.CenterVertically) {
                    SectionLabel(fmtDayHeading(day) + if (dayCapture == null && ready && dayEntry?.toDraft()?.sameAs(editor.draft) == true) " · Saved" else "")
                    streakText?.let { Text(it, style = MaterialTheme.typography.labelMedium, fontWeight = FontWeight.SemiBold) }
                }
                Text(question, style = MaterialTheme.typography.headlineSmall, modifier = Modifier.semantics { heading() })
                Spacer(Modifier.height(2.dp))
                MoodRow(editor.mood, enabled = !locked) { editor.mood = it }
                Spacer(Modifier.height(2.dp))
                OutlinedTextField(
                    enabled = !locked,
                    value = editor.text,
                    onValueChange = { editor.text = it },
                    label = { Text("Notes") },
                    placeholder = { Text(promptForDate(day, about)) },
                    minLines = 3,
                    modifier = Modifier.fillMaxWidth(),
                )
                ClinicalTextError(editor.text)
                // The editor is blank because the day is still loading or could not be read, not
                // because nothing was written — say WHICH, rather than leaving Save disabled with
                // no reason, or claiming a failure while the read is still in flight.
                val notice = if (sending) CYCLE_DAY_SENDING else if (landing || !dayRead(day)) JOURNAL_DAY_LOADING else journalEditorNotice(entriesState)
                notice?.let {
                    Spacer(Modifier.height(6.dp))
                    MutedText(it)
                }
                if (moved) {
                    Spacer(Modifier.height(6.dp))
                    JournalConflictNotice(
                        message = if (dayEntry == null) JournalConflictCopy.DELETED else JournalConflictCopy.CHANGED,
                        saved = dayEntry, recordName = { recordName(it) }, enabled = !locked,
                        onKeepMine = { editor.keepMine(dayContent, dayRevision) },
                        onUseSaved = { editor.seed(dayContent, dayRevision); finishDay() },
                    )
                } else if (editor.restored && editor.dirty) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        MutedText(JournalConflictCopy.RESTORED)
                        TextButton(enabled = !locked, onClick = {
                            if (dayKnown) editor.seed(dayContent, dayRevision) else editor.seed(JournalDraft(), null)
                            finishDay()
                        }) { Text(JournalConflictCopy.DISCARD_DRAFT) }
                    }
                }
                Spacer(Modifier.height(4.dp))
                Text("Tags", style = MaterialTheme.typography.labelMedium)
                TagPills(editor, suggestions = 4, enabled = !locked) {
                    AddPill("More tags", enabled = !locked) { tagSheet = true }
                }
                Spacer(Modifier.height(4.dp))
                Text("Linked conditions", style = MaterialTheme.typography.labelMedium)
                FlowRow(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    editor.conditions.forEach { id ->
                        ChosenPill(recordName(id), "Unlink ${recordName(id)}", enabled = !locked) { editor.conditions = editor.conditions - id }
                    }
                    AddPill("+ Link a condition", enabled = !locked) { conditionSheet = true }
                }
                FormActionMessage(journalWrite.error, onRetry = journalWrite.retryAction,
                    failureRevision = journalWrite.failureRevision, onStartNewAfterReview = journalWrite.startNewAction)
                // Said where the person is looking, for as long as the day is waiting — the word
                // carries it, the tone only reinforces it.
                dayCapture?.let { q ->
                    Spacer(Modifier.height(6.dp))
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        StatusTag(q.statusLabel, q.tone)
                        MutedText(
                            // A refused entry will NOT send on its own — the server rejected the
                            // body, so waiting changes nothing and the old "stays on this device
                            // until it does" promised a sync that can never happen.
                            if (q.failureStatus != null) REFUSED_ENTRY_RECEIPT
                            else if (captures.any { it.idempotencyKey == q.idempotencyKey && it.confirmedId != null }) "Saved"
                            else if (OfflineState.offline) OFFLINE_RECEIPT else CAPTURE_RECEIPT,
                        )
                    }
                    captures.firstOrNull { it.idempotencyKey == q.idempotencyKey }?.failureBody?.let(::serverDetail)?.let {
                        com.dossiermd.ui.design.WriteError(it)
                    }
                    // A refused entry is retained rather than deleted, so it needs a way out.
                    RefusedEntryActions(
                        queue = repo.offlineQueue(),
                        idempotencyKey = q.idempotencyKey,
                        failureStatus = q.failureStatus,
                        noun = "entry",
                        editable = session.canEdit,
                    )
                }
                if (dayUndecrypted) {
                    Spacer(Modifier.height(6.dp))
                    MutedText("This day's encrypted note is locked — sign in again before editing so it isn't overwritten.")
                }
                if (!moved) dayEntry?.takeIf { it.unreadable != null }?.let(::unreadableNote)?.let {
                    Spacer(Modifier.height(6.dp))
                    MutedText(it)
                }
                error?.let {
                    Spacer(Modifier.height(6.dp))
                    com.dossiermd.ui.design.WriteError(it)
                }
                Spacer(Modifier.height(10.dp))
                val hasOtherContent = editor.mood != null || editor.tags.isNotEmpty() || editor.conditions.isNotEmpty()
                fun save(replacesDamaged: Boolean) {
                    val rawText = editor.text.trim()
                    // Words that came sealed leave sealed, also from the journal of someone without a login.
                    val sealedText = if (rawText.isEmpty()) null else editor.draft.sealed ?: sealAuthor?.let {
                        com.dossiermd.security.VaultCustody.encryptJournalText(it, day, rawText, fid, memberId)
                    }
                    if (sealAuthor != null && rawText.isNotEmpty() && sealedText == null) {
                        error = JOURNAL_KEY_LOCKED
                        return
                    }
                    error = null
                    val sent = editor.draft.copy(text = rawText, tags = editor.tags.take(MAX_TAGS))
                    val base = editor.base
                    // Captures that will never be sent, refused or too old: this save replaces them.
                    val replaced = dayCaptures.map { it.idempotencyKey }.filter { it != journalWrite.snapshot?.key }
                    var changed = false
                    val body =
                        JournalEntryUpsert(
                            member_id = memberId,
                            entry_date = day,
                            text = if (sealedText != null) "" else rawText,
                            encrypted_text = sealedText,
                            mood = sent.mood,
                            tags = sent.tags,
                            record_ids = sent.conditions,
                            expected_updated_at = sentRevision(base),
                            replace_unreadable = replacesDamaged,
                        )
                    // SAVED_OFFLINE is a success: the day is durable, and the queued row below
                    // becomes the day's entry until it replays. Retry resends this exact PUT.
                    journalWrite.runKeyed(journalWrite.snapshotFor(repo, fid, memberId, "journal-entries", body),
                        write = { frozen ->
                            try {
                                val outcome = repo.saveJournalEntry(frozen.owner.familyId, frozen.decoded<JournalEntryUpsert>(), idempotencyKey = frozen.key, sealAuthorUserId = sealAuthor)
                                withContext(NonCancellable + Dispatchers.IO) {
                                    replaced.forEach { key -> runCatching { repo.offlineQueue()?.remove(key) } }
                                }
                                outcome
                            } catch (refused: retrofit2.HttpException) {
                                // Nothing was stored. The words wait in the refused capture, or here
                                // when this device keeps no queue; the day is read again to choose.
                                if (!isJournalConflict(refused)) throw refused
                                changed = true
                                com.dossiermd.data.QuickLogOutcome.SYNCED
                            }
                        },
                        onSuccess = {
                            val typed = editor.draft.copy(tags = editor.tags.take(MAX_TAGS))
                            // Words changed since (after a refusal that left the form open, then
                            // Retry) stay as unsaved words on top of what was just saved.
                            if (!changed && !typed.sameAs(sent)) editor.keepMine(sent, base)
                            else if (!changed) { editor.seed(sent, base); finishDay() }
                            refresh++
                        },
                    )
                }
                // Asked about the version on screen; a newer one takes the question away.
                var replacing by remember(day) { mutableStateOf<String?>(null) }
                if (replacing != null && dayEntry?.isDamaged == true && replacing == dayRevision) {
                    ReplaceDamagedDialog(onConfirm = { replacing = null; save(replacesDamaged = true) }, onDismiss = { replacing = null })
                }
                Button(
                    onClick = { if (dayEntry?.isDamaged == true) replacing = dayRevision else save(replacesDamaged = false) },
                    // The read is vault-served offline, so the save waits only for the day's own
                    // entry to be KNOWN — not for a live network read. A save is also held while an
                    // earlier one of the same day is unsent, and while a different entry is saved.
                    enabled = !locked && !dayLocked && ready && !sending && !landing && !moved &&
                        journalSaveEnabled(entriesState, editor.text, hasOtherContent),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(if (journalWrite.busy) "Saving…" else if (isToday) "Save today's entry" else "Save this entry")
                }
                }
            }
        }

        SectionCard("Recent entries") {
            // A read failure must never hide what this device captured, so anything merged in
            // renders even when the list itself couldn't be loaded.
            val listState = if (entries.isNotEmpty()) Result.success(entries) else entriesState
            ListState(listState, empty = "No entries yet. Each day you save appears here.", onRetry = { refresh++ }) { list ->
                Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    list.sortedByDescending { it.entry_date }.forEach { e ->
                        val queued = queuedByDay[e.entry_date]?.takeIf { it.id == e.id }
                        // Swipe left reveals delete. The gesture never deletes — it opens the
                        // confirm dialog below, which is what android/CLAUDE.md (UI conventions) requires of a
                        // user-entered record. A read-only viewer gets no swipe at all, and a
                        // queued day has no server row to delete yet.
                        SwipeRow(
                            end = if (!editable || queued != null || e.keyMissing) null else SwipeAction(
                                label = "Delete",
                                icon = Icons.Outlined.Delete,
                                tone = Tone.CLAY,
                            ) { deleteChanged = false; toDelete = e },
                        ) {
                            JournalEntryRow(e, editable && queued == null && !e.keyMissing, { recordName(it) }, queued, session.me.id) { deleteChanged = false; toDelete = e }
                        }
                    }
                }
            }
        }

        // On-device mood insights.
        if (entries.any { it.mood != null }) {
            // A night counts as "short" against THIS person's own 25th percentile — the same
            // dichotomisation the server-side trigger finder uses — so the comparison is against
            // their normal, not a population number. Null until there are enough nights to have one.
            val shortBelow = shortNightThreshold(nights)
            val shortNights =
                shortBelow?.let { below ->
                    nights.filter { n ->
                        val d = eligibleAsleepMinutes(n)
                        d != null && d < below
                    }.map { it.night_of }.toSet()
                } ?: emptySet()
            val annotated =
                entries.map { e ->
                    // `night_of` is the morning you woke, so it IS that journal day's date.
                    val derived =
                        if (e.entry_date in shortNights) {
                            listOf(FactorRef("sleep:short", "A short night's sleep", "derived"))
                        } else {
                            emptyList<FactorRef>()
                        }
                    EntryFactors(
                        e.mood,
                        e.tags.map { FactorRef("tag:$it", it, "tag") } +
                            e.record_ids.map { FactorRef("cond:$it", recordName(it), "condition") } +
                            derived,
                    )
                }
            val impacts = moodInsights(annotated).filter { abs(it.delta) >= 0.25 }
            MoodInsightsCard(
                avg = averageMood(entries.map { it.mood }),
                ratedDays = entries.count { it.mood != null },
                brighter = impacts.filter { it.delta > 0 }.take(4),
                harder = impacts.filter { it.delta < 0 }.take(4),
            )
        }
    }

    if (tagSheet) TagSheet(editor) { tagSheet = false }
    if (conditionSheet) {
        ConditionSheet(editor, records, recordsState, onRetry = { recordsRetry++ }) { conditionSheet = false }
    }

    toDelete?.let { entry ->
        val deleteWrite = rememberFormWrite(listOf(session.me.id, fid, memberId, entry.id))
        ConfirmDialog(
            title = "Delete entry?",
            body = "Delete your journal entry for ${fmtDate(entry.entry_date)}?",
            confirmLabel = "Delete",
            destructive = true,
            busy = deleteWrite.busy,
            error = deleteWrite.error,
            confirmEnabled = !entry.keyMissing,
            extraContent = if (deleteChanged) ({ Column { SavedEntrySummary(entry) { recordName(it) } } }) else null,
            onDismiss = {
                if (!deleteWrite.busy) {
                    toDelete = null
                    if (deleteChanged) refresh++ // the newer entry stays: show it in the list too
                }
            },
            onConfirm = {
                deleteWrite.run("Could not delete entry.",
                    write = {
                        try {
                            repo.api.deleteJournalEntry(fid, entry.id, entry.updated_at.orEmpty())
                        } catch (refused: retrofit2.HttpException) {
                            if (!isJournalConflict(refused) || memberId == null) throw refused
                            // Nothing was deleted. Show what the day holds now and ask again. When this
                            // read fails the old version stays, so another try is refused and reads again.
                            val rows = try {
                                repo.rawApi.journalEntries(fid, memberId, start = entry.entry_date, end = entry.entry_date)
                            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                                throw cancelled
                            } catch (_: Exception) {
                                throw refused
                            }
                            val now = rows.firstOrNull { it.id == entry.id }
                            if (now != null) {
                                toDelete = com.dossiermd.security.VaultCustody.decryptJournalEntry(now, fid, memberId)
                                deleteChanged = true
                                throw refused
                            }
                            // Already deleted elsewhere.
                        }
                    },
                    onSuccess = { toDelete = null; refresh++ })
            },
        )
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun MoodInsightsCard(
    avg: Double?,
    ratedDays: Int,
    brighter: List<FactorImpact>,
    harder: List<FactorImpact>,
) {
    SectionCard("Mood insights") { MoodInsightsBody(avg, ratedDays, brighter, harder) }
}

/** The insight lines without their card — the hub mood tile frames them itself. */
@Composable
internal fun MoodInsightsBody(
    avg: Double?,
    ratedDays: Int,
    brighter: List<FactorImpact>,
    harder: List<FactorImpact>,
) {
    if (avg != null) {
        Text(
            "${moodEmoji(avg.roundToInt())} ${"%.1f".format(avg)}/5 · avg over $ratedDays rated day${if (ratedDays == 1) "" else "s"}",
            fontWeight = FontWeight.SemiBold,
        )
        Spacer(Modifier.height(6.dp))
    }
    if (brighter.isEmpty() && harder.isEmpty()) {
        Text(
            "Keep logging your mood alongside tags and conditions — once a factor shows up on a few rated days, its effect appears here.",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    } else {
        if (harder.isNotEmpty()) ImpactList("Harder days", harder)
        if (brighter.isNotEmpty()) {
            Spacer(Modifier.height(6.dp))
            ImpactList("Brighter days", brighter)
        }
    }
}

@Composable
private fun ImpactList(title: String, impacts: List<FactorImpact>) {
    Text(title, style = MaterialTheme.typography.labelMedium)
    impacts.forEach { i ->
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            // A derived factor wasn't tagged by hand — mark it so it reads as something the app
            // worked out, not something the person typed.
            if (i.kind == "derived") {
                Icon(
                    Icons.Outlined.Bedtime,
                    contentDescription = null,
                    modifier = Modifier.size(14.dp),
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Spacer(Modifier.width(4.dp))
            }
            Text(
                if (i.kind == "tag") "#${i.label}" else i.label,
                style = MaterialTheme.typography.bodyMedium,
                modifier = Modifier.weight(1f),
            )
            Text(
                "${moodEmoji(i.avgWith.roundToInt())} ${"%.1f".format(i.avgWith)} · ${i.daysWith}d",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun JournalEntryRow(
    e: JournalEntryOut,
    editable: Boolean,
    recordName: (String) -> String,
    queued: QueuedWrite<JournalEntryUpsert>? = null,
    userId: String,
    onDelete: () -> Unit,
) {
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        val mood = MOODS.firstOrNull { it.value == e.mood }
        Box(
            Modifier.padding(top = 7.dp).size(34.dp).clip(RoundedCornerShape(12.dp))
                .background(moodColor(e.mood)?.copy(alpha = 0.22f) ?: MaterialTheme.colorScheme.surfaceVariant)
                .then(if (mood == null) Modifier else Modifier.clearAndSetSemantics { contentDescription = "Mood: ${mood.label}" }),
            contentAlignment = Alignment.Center,
        ) {
            if (mood != null) Text(mood.emoji)
            else Icon(Icons.Outlined.EditNote, contentDescription = null, modifier = Modifier.size(18.dp), tint = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        Column(Modifier.weight(1f)) {
        Row(Modifier.fillMaxWidth().heightIn(min = 48.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(fmtDayHeading(e.entry_date), fontWeight = FontWeight.SemiBold)
                // The word carries the state; the tone only reinforces it.
                queued?.let { StatusTag(it.statusLabel, it.tone) }
            }
            if (editable) {
                IconButton(onClick = onDelete) {
                    Icon(Icons.Outlined.Delete, contentDescription = "Delete entry for ${fmtDate(e.entry_date)}",
                        modifier = Modifier.size(20.dp), tint = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
        val note = unreadableNote(e, userId)
        if (e.text.isNotBlank()) {
            Text(e.text, style = MaterialTheme.typography.bodyMedium)
        } else if (note != null) {
            Text(
                note,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        if (e.record_ids.isNotEmpty()) {
            Spacer(Modifier.height(4.dp))
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                e.record_ids.forEach { id ->
                    Text(
                        "🩺 ${recordName(id)}",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.secondary,
                        modifier =
                            Modifier.clip(RoundedCornerShape(6.dp))
                                .background(MaterialTheme.colorScheme.secondaryContainer)
                                .padding(horizontal = 6.dp, vertical = 2.dp),
                    )
                }
            }
        }
        if (e.tags.isNotEmpty()) {
            Spacer(Modifier.height(4.dp))
            Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                e.tags.forEach { t ->
                    Text("#$t", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.primary)
                }
            }
        }
        }
    }
}

/** Who can read this journal, with the way to change it. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun JournalPrivacyLine(text: String, onOpen: (() -> Unit)?) {
    FlowRow(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, itemVerticalAlignment = Alignment.CenterVertically) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Icon(Icons.Outlined.Lock, contentDescription = null, modifier = Modifier.size(16.dp), tint = MaterialTheme.colorScheme.onSurfaceVariant)
            Text(text, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        if (onOpen != null) TextButton(onClick = onOpen) { Text("Who can see this") }
    }
}

/** The five moods in one row; tapping the chosen one clears it. At a large text size they wrap. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun MoodRow(chosen: Int?, enabled: Boolean, onChoose: (Int?) -> Unit) {
    val scheme = MaterialTheme.colorScheme
    FlowRow(
        Modifier.fillMaxWidth(),
        maxItemsInEachRow = if (LocalDensity.current.fontScale > 1.4f) 3 else MOODS.size,
        horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        MOODS.forEach { m ->
            val selected = chosen == m.value
            Column(
                Modifier.weight(1f).alpha(if (enabled) 1f else 0.38f).clip(ControlShape)
                    .background(if (selected) scheme.secondaryContainer else scheme.surfaceVariant)
                    .border(1.5.dp, if (selected) scheme.primary else Color.Transparent, ControlShape)
                    .selectable(selected = selected, enabled = enabled, role = Role.Checkbox) { onChoose(if (selected) null else m.value) }
                    .padding(vertical = 8.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text(m.emoji, style = MaterialTheme.typography.titleLarge, modifier = Modifier.clearAndSetSemantics {})
                Text(m.label, style = MaterialTheme.typography.labelMedium, maxLines = 1,
                    fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
                    color = if (selected) scheme.onSecondaryContainer else scheme.onSurfaceVariant)
            }
        }
    }
}

@Composable
private fun AddPill(text: String, enabled: Boolean = true, onClick: () -> Unit) =
    ChoicePill(text, selected = false, onClick = onClick, role = Role.Button, enabled = enabled)

/** Something chosen for the entry; a tap takes it off again. */
@Composable
private fun ChosenPill(text: String, description: String, enabled: Boolean = true, onRemove: () -> Unit) =
    ChoicePill("$text ✕", selected = true, onClick = onRemove, role = Role.Button, enabled = enabled,
        modifier = Modifier.semantics { contentDescription = description })

private fun JournalEditorState.addTags(added: List<String>) {
    tagsInput = (tags + added.filter { it !in tags }.distinct().take((MAX_TAGS - tags.size).coerceAtLeast(0))).joinToString(", ")
}

/** The day's tags, then one-tap suggestions while there is room for more, then [more]. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun TagPills(editor: JournalEditorState, suggestions: Int, enabled: Boolean = true, more: @Composable () -> Unit = {}) {
    FlowRow(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        editor.tags.forEach { tag ->
            ChosenPill(tag, "Remove tag $tag", enabled) { editor.tagsInput = (editor.tags - tag).joinToString(", ") }
        }
        if (editor.tags.size < MAX_TAGS) FACTOR_SUGGESTIONS.filter { it !in editor.tags }.take(suggestions).forEach { f ->
            AddPill("+ $f", enabled) { editor.addTags(listOf(f)) }
        }
        more()
    }
}

@Composable
private fun TagSheet(editor: JournalEditorState, onClose: () -> Unit) {
    var typed by remember { mutableStateOf("") }
    fun add() { editor.addTags(typed.split(",").map { it.trim() }.filter { it.isNotEmpty() }); typed = "" }
    // However the sheet closes, a typed tag is kept.
    val close = { add(); onClose() }
    val full = editor.tags.size >= MAX_TAGS
    FormSheet(
        asksToDiscard = false,
        onDismissRequest = close,
        title = { Text("Tags") },
        confirmButton = { Button(onClick = close) { Text("Done") } },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                OutlinedTextField(
                    value = typed,
                    onValueChange = { typed = it },
                    label = { Text("Type a tag of your own") },
                    enabled = !full,
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                    keyboardActions = KeyboardActions(onDone = { add() }),
                    supportingText = { Text("Up to $MAX_TAGS tags on a day.") },
                    trailingIcon = if (typed.isBlank()) null else ({ TextButton(onClick = { add() }) { Text("Add") } }),
                    modifier = Modifier.fillMaxWidth(),
                )
                TagPills(editor, suggestions = FACTOR_SUGGESTIONS.size)
            }
        },
    )
}

private const val CONDITION_ROWS = 50

@Composable
private fun ConditionSheet(
    editor: JournalEditorState,
    records: List<RecordOut>,
    state: Result<RecordsRead>?,
    onRetry: () -> Unit,
    onClose: () -> Unit,
) {
    var query by remember { mutableStateOf("") }
    FormSheet(
        asksToDiscard = false,
        onDismissRequest = onClose,
        title = { Text("Link a condition") },
        confirmButton = { Button(onClick = onClose) { Text("Done") } },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                if (state?.isSuccess != true) {
                    ReadFactSection(state.readFact(), "this person's conditions", onRetry = onRetry) {}
                } else if (records.isEmpty()) {
                    MutedText(if (state.getOrNull()?.complete == false) EMERGENCY_INCOMPLETE else "No conditions recorded for this person yet.")
                } else {
                    OutlinedTextField(
                        value = query,
                        onValueChange = { query = it },
                        label = { Text("Search") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    val matches = records.filter { it.title.contains(query.trim(), ignoreCase = true) }
                    // A partial copy never says that something is not there.
                    if (state.getOrNull()?.complete == false) MutedText(EMERGENCY_INCOMPLETE)
                    else if (matches.isEmpty()) MutedText("No matches.")
                    Column {
                        matches.take(CONDITION_ROWS).forEach { r ->
                            val linked = r.id in editor.conditions
                            PickerOptionRow(r.title, null, linked) {
                                editor.conditions = if (linked) editor.conditions - r.id else editor.conditions + r.id
                            }
                        }
                    }
                    if (matches.size > CONDITION_ROWS) MutedText("Type to find the other ${matches.size - CONDITION_ROWS}.")
                }
            }
        },
    )
}
