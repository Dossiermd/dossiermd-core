package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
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
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.JournalEntryOut
import com.dossiermd.data.JournalEntryUpsert
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.security.TnoCrypto
import com.dossiermd.security.VaultCustody
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

// Unsaved journal words, and the choice when the day holds another entry.
// TWIN: web/src/lib/journal.ts (`draftWorthRestoring`, `JOURNAL_CONFLICT_COPY`) and
// pages/JournalPage.tsx EntryEditor ↔ iOS UI/JournalDraft.swift. A save names the revision it
// replaces (`expected_updated_at`, null when no entry was saved); the server refuses a stale one
// with 409 `journal_entry_conflict` and writes nothing.

internal data class JournalDraft(
    val text: String = "",
    val mood: Int? = null,
    val tags: List<String> = emptyList(),
    val conditions: List<String> = emptyList(),
    /** The seal [text] came out of, sent back while the words are still the ones it holds: sealing them
     *  again would make words from another journal look written in this one. TWIN: web `sealedAsWritten`. */
    val sealed: String? = null,
) {
    val isEmpty: Boolean get() = text.isBlank() && mood == null && tags.isEmpty() && conditions.isEmpty()

    fun sameAs(other: JournalDraft): Boolean = text.trim() == other.text.trim() && mood == other.mood &&
        tags.sorted() == other.tags.sorted() && conditions.sorted() == other.conditions.sorted()
}

internal fun JournalEntryOut.toDraft() =
    JournalDraft(text, mood, tags, record_ids, encrypted_text.takeIf { text.isNotEmpty() && !words_from_here })

/** Is this draft worth offering back? Only if it holds something AND differs from what is already
 *  saved for that day. TWIN: web `draftWorthRestoring`. */
internal fun draftWorthRestoring(draft: JournalDraft?, saved: JournalDraft?): Boolean =
    draft != null && !draft.isEmpty && (saved == null || !draft.sameAs(saved))

/**
 * An unsaved draft as this device keeps it, in the encrypted offline vault: one per login (the
 * vault's directory), person and day, together with [base], the revision it was started from. The
 * author's own private journal is sealed on this device before it goes anywhere, so its draft text
 * is kept sealed too ([encrypted_text], with [text] empty).
 */
internal data class StoredJournalDraft(
    val text: String = "",
    val mood: Int? = null,
    val tags: List<String> = emptyList(),
    val conditions: List<String> = emptyList(),
    val base: String? = null,
    val encrypted_text: String? = null,
) {
    /** The draft in the clear, or null while its sealed text cannot be opened here. */
    fun open(userId: String, day: String): JournalDraft? {
        val words = if (encrypted_text == null) text else VaultCustody.decryptJournalText(userId, day, encrypted_text) ?: return null
        return JournalDraft(words, mood, tags, conditions, encrypted_text)
    }

    /** The author's journal key is here and does not fit: it was replaced (a password reset makes a
     *  new one), and the old one is gone for good. */
    fun neverOpens(userId: String, day: String): Boolean = encrypted_text != null &&
        TnoCrypto.isJournalProse(encrypted_text) &&
        // Asked before and after: a key that comes or goes during the attempt is not damage.
        VaultCustody.hasJournalKey(userId) && open(userId, day) == null && VaultCustody.hasJournalKey(userId)

    companion object {
        /** Null when the text must be sealed and the key is not here: it is then kept in memory only. */
        fun of(draft: JournalDraft, base: String?, sealAuthor: String?, day: String, familyId: String, memberId: String): StoredJournalDraft? {
            val stored = StoredJournalDraft(draft.text, draft.mood, draft.tags, draft.conditions, base)
            if (draft.text.isEmpty() || (sealAuthor == null && draft.sealed == null)) return stored
            val sealed = draft.sealed ?: sealAuthor?.let { VaultCustody.encryptJournalText(it, day, draft.text, familyId, memberId) } ?: return null
            return stored.copy(text = "", encrypted_text = sealed)
        }
    }
}

/** One day whose unsaved words are on this device and do not open. [damaged]: they never will. */
internal data class UnreadableJournalDraft(val day: String, val damaged: Boolean)

/** What this device keeps for one person, newest day first. TWIN: iOS `StoredJournalDrafts`. */
internal data class StoredJournalDrafts(
    val kept: List<Pair<String, StoredJournalDraft>> = emptyList(),
    val unreadable: List<UnreadableJournalDraft> = emptyList(),
)

internal data class RestoredJournalDraft(val day: String, val words: JournalDraft, val base: String?)
internal data class OpenedJournalDrafts(val newest: RestoredJournalDraft?, val unreadable: List<UnreadableJournalDraft>)

/** The newest words that open, and every day whose words do not. Sealed text whose journal key is not
 *  here may open later, so it is not damaged. TWIN: iOS `openJournalDrafts`. */
internal fun openJournalDrafts(stored: StoredJournalDrafts, userId: String): OpenedJournalDrafts {
    val opened = stored.kept.map { (day, draft) -> Triple(day, draft.open(userId, day), draft.base) }
    // Split on that one attempt: a key that arrives meanwhile must not drop a day from both lists.
    val sealed = stored.kept.zip(opened).filter { (_, tried) -> tried.second == null }
        .map { (kept, _) -> UnreadableJournalDraft(kept.first, damaged = kept.second.neverOpens(userId, kept.first)) }
    val newest = opened.firstOrNull { it.second?.isEmpty == false }
    return OpenedJournalDrafts(
        newest?.let { RestoredJournalDraft(it.first, it.second!!, it.third) },
        (stored.unreadable + sealed).sortedByDescending { it.day },
    )
}

/**
 * What the editor holds and what it was filled from. TWIN: web EntryEditor's `savedDraft`/`base` ↔
 * iOS `JournalEditorState`. [saved] and [base] stay put while the person types: a read of a newer
 * entry must never lend its revision to words written before it.
 */
internal class JournalEditorState {
    var text by mutableStateOf("")
    var mood by mutableStateOf<Int?>(null)
    var tagsInput by mutableStateOf("")
    var conditions by mutableStateOf<Set<String>>(emptySet())
    var saved by mutableStateOf(JournalDraft())
        private set
    var base by mutableStateOf<String?>(null)
        private set
    var restored by mutableStateOf(false)
        private set
    /** False while [saved] is not what restored words were started from: only their revision was kept. */
    private var savedKnown = true
    /** What the form was last filled with. */
    private var filled = JournalDraft()

    val tags: List<String> get() = tagsInput.split(",").map { it.trim() }.filter { it.isNotEmpty() }
    val draft: JournalDraft get() = JournalDraft(text, mood, tags, conditions.toList(),
        listOf(filled, saved).firstOrNull { it.sealed != null && it.text.trim() == text.trim() }?.sealed)
    val dirty: Boolean get() = draftWorthRestoring(draft, saved)

    private fun fill(content: JournalDraft) {
        filled = content
        text = content.text
        mood = content.mood
        tagsInput = content.tags.joinToString(", ")
        conditions = content.conditions.toSet()
    }

    /** Fill the form (and what it is compared with) from [content], saved as [revision]. */
    fun seed(content: JournalDraft, revision: String?) {
        saved = content
        base = revision
        restored = false
        savedKnown = true
        fill(content)
    }

    /** Put unsaved words back, with the revision they were started from. */
    fun restore(draft: JournalDraft, startedFrom: String?) {
        fill(draft)
        base = startedFrom
        restored = true
        savedKnown = false
    }

    /** What the day holds has landed or changed. An untouched form follows it; typed words stay, and
     *  move to the new revision only when the content they were started from is what is saved. */
    fun follow(content: JournalDraft, revision: String?) {
        if (content == saved && revision == base) return
        if (!dirty || draft.sameAs(content)) seed(content, revision)
        else if (base == revision || (base != null && revision == DAMAGED_REVISION + base) || (savedKnown && saved.sameAs(content))) keepMine(content, revision)
    }

    /** The typed words replace [content], now that the person has seen it. */
    fun keepMine(content: JournalDraft, revision: String?) {
        saved = content
        base = revision
        savedKnown = true
    }

    /** Typed words were started from another version than the one saved now. */
    fun moved(revision: String?): Boolean = dirty && base != revision
}

/** The revision of the saved entry as the person has seen it: null when none is saved, or while its
 *  sealed text is still locked, so words typed before that never replace it unseen. A damaged entry
 *  has its own notice and its own question before a save replaces it, and is marked: should it open
 *  later under the same revision, its words are still unseen. TWIN: web, iOS `seenRevision`. */
internal fun seenRevision(entry: JournalEntryOut?): String? =
    entry?.takeUnless { it.sealedHere || it.keyMissing }?.updated_at?.let { if (entry.isDamaged) DAMAGED_REVISION + it else it }

private const val DAMAGED_REVISION = "damaged:"

/** [seenRevision] as the server knows it. */
internal fun sentRevision(seen: String?): String? = seen?.removePrefix(DAMAGED_REVISION)

/** The author's sealed text, which this device has not opened. */
internal val JournalEntryOut.sealedHere: Boolean get() = text.isEmpty() && !encrypted_text.isNullOrBlank()

/** The saved entry can never be opened: the person may replace or delete it. */
internal val JournalEntryOut.isDamaged: Boolean get() = unreadable == "damaged"

/** It only lacks its key here, so nothing offers to replace or delete it. */
internal val JournalEntryOut.keyMissing: Boolean get() = unreadable != null && !isDamaged

/** What to show in place of the words of a saved entry that can't be opened by [userId]. */
internal fun unreadableNote(entry: JournalEntryOut, userId: String? = null): String? = when {
    entry.isDamaged -> JournalUnreadableCopy.DAMAGED
    entry.keyMissing -> JournalUnreadableCopy.LOCKED
    entry.sealedHere -> if (userId == null || entry.author_user_id == null || entry.author_user_id == userId) SEALED_PROSE_NOTE else WORDS_NOT_SHARED_NOTE
    else -> null
}

internal const val SEALED_PROSE_NOTE =
    "Personal diary prose is sealed with the author's journal key; only their devices can open it."

/** Someone else's shared entry whose words the author's device has not shared yet. Copy twin of web
 *  and iOS `WORDS_NOT_SHARED_NOTE`. */
internal const val WORDS_NOT_SHARED_NOTE =
    "The words of this entry aren't shared yet. The author can share them from their own device."

// Copy byte-identical with web `JOURNAL_UNREADABLE_COPY` and iOS `JournalUnreadableCopy`. [REFUSED]
// is also the server's message in `app/api/journal.py`.
internal object JournalUnreadableCopy {
    const val DAMAGED = "The entry saved for this day is damaged and can't be opened."
    const val LOCKED = "The entry saved for this day is locked with a key that isn't available here, so it can't be opened or replaced."
    const val REPLACE_TITLE = "Replace the damaged entry?"
    const val REPLACE_BODY = "What it says can't be shown. Replacing it removes it for good."
    const val REPLACE_CONFIRM = "Replace entry"
    const val REFUSED = "The saved entry for this day can't be opened. Nothing was replaced."
}

/** The one question before a save replaces an entry that can't be opened. */
@Composable
internal fun ReplaceDamagedDialog(onConfirm: () -> Unit, onDismiss: () -> Unit) = com.dossiermd.ui.design.ConfirmDialog(
    title = JournalUnreadableCopy.REPLACE_TITLE,
    body = JournalUnreadableCopy.REPLACE_BODY,
    confirmLabel = JournalUnreadableCopy.REPLACE_CONFIRM,
    destructive = true,
    onConfirm = onConfirm,
    onDismiss = onDismiss,
)

// Copy byte-identical with web `JOURNAL_CONFLICT_COPY` and iOS `JournalConflictCopy`. [REFUSED] is
// also the server's message in `app/api/journal.py`. The last three are the phones' own.
internal object JournalConflictCopy {
    const val REFUSED = "This entry changed since you opened it. Nothing was replaced."
    const val CHANGED = "A different entry is saved for this day. What you typed is still here."
    const val DELETED = "The saved entry for this day was deleted. What you typed is still here."
    const val SAVED_HEADING = "Saved entry"
    const val KEEP_MINE = "Keep mine"
    const val USE_SAVED = "Use the saved one"
    const val DISCARD_MINE = "Discard mine"
    const val RESTORED = "Restored what you were writing."
    const val DISCARD_DRAFT = "Discard draft"
    const val MINE_HEADING = "What you wrote"
    const val UNREAD = "Connect to see the saved entry, then choose which one to keep."
    const val LOCKED = "This entry is locked. Sign in again to choose which one to keep."
}

internal const val JOURNAL_CONFLICT_CODE = "journal_entry_conflict"
internal const val JOURNAL_UNREADABLE_CODE = "journal_entry_unreadable"
/** The write named another version than the saved one, or a saved entry that can't be opened:
 *  nothing was written, and the day must be read again. */
private val JOURNAL_REFUSALS = setOf(JOURNAL_CONFLICT_CODE, JOURNAL_UNREADABLE_CODE)

/** One live answer about the journal. [answered]: this device's captures that DossierMD had already
 *  confirmed or refused when the read was sent, so the answer is newer than them. [olderDays]: days
 *  before the listed window that were read too. Both are empty for an answer from the offline copy.
 *  TWIN: iOS UI/JournalDraft.swift. */
internal data class JournalRead(
    val entries: List<com.dossiermd.data.JournalEntryOut>,
    val answered: Set<String> = emptySet(),
    val olderDays: Set<String> = emptySet(),
)

/** DossierMD's own refusal, answered directly. */
internal fun isJournalConflict(error: Throwable): Boolean =
    com.dossiermd.data.offline.OfflinePolicy.isApiRejection(error, setOf(409)) &&
        (error as? retrofit2.HttpException)?.let(::httpDetailCode) in JOURNAL_REFUSALS

/** The same refusal, as the queue keeps it. */
internal fun isJournalConflict(write: OfflineQueue.PendingWrite): Boolean =
    write.kind == "journal_entry" && write.failureStatus == 409 && write.failureBody?.let(::refusalCode) in JOURNAL_REFUSALS

/** What the day holds now, beside the question it raises. */
@Composable
internal fun SavedEntrySummary(saved: JournalEntryOut, recordName: (String) -> String) =
    DraftSummary(JournalConflictCopy.SAVED_HEADING, saved.toDraft().copy(text = unreadableNote(saved) ?: saved.text), recordName)

@Composable
private fun DraftSummary(heading: String, content: JournalDraft, recordName: (String) -> String) {
    Text(heading, style = MaterialTheme.typography.labelMedium)
    if (content.text.isNotBlank()) Text(content.text, style = MaterialTheme.typography.bodyMedium)
    val rest = listOfNotNull(MOODS.firstOrNull { it.value == content.mood }?.label) +
        content.tags.map { "#$it" } + content.conditions.map(recordName)
    if (rest.isNotEmpty()) MutedText(rest.joinToString(" · "))
}

/** The day's saved entry is not the one these words started from: show it and let the person
 *  choose. [mine] is null when the words are in the editor below. TWIN: web `JournalConflict` ↔ iOS. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun JournalConflictNotice(
    message: String,
    saved: JournalEntryOut?,
    recordName: (String) -> String,
    enabled: Boolean,
    mine: JournalDraft? = null,
    /** Null when the saved entry can't be replaced. */
    onKeepMine: (() -> Unit)?,
    onUseSaved: () -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Text(message, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
        mine?.let { DraftSummary(JournalConflictCopy.MINE_HEADING, it, recordName) }
        saved?.let { SavedEntrySummary(it, recordName) }
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            onKeepMine?.let { OutlinedButton(enabled = enabled, onClick = it) { Text(JournalConflictCopy.KEEP_MINE) } }
            OutlinedButton(enabled = enabled, onClick = onUseSaved) {
                Text(if (saved == null || saved.unreadable != null) JournalConflictCopy.DISCARD_MINE else JournalConflictCopy.USE_SAVED)
            }
        }
    }
}

/**
 * A captured save the server refused because the day changed. It is held here for the person: never
 * resent as it stands (the same revision would be refused for ever), never dropped. The saved entry
 * is shown only from a live read ([seen]), so nobody chooses against a copy from before the change.
 */
@Composable
internal fun RefusedJournalCapture(
    repo: DossierMDRepository,
    familyId: String,
    capture: OfflineQueue.PendingWrite,
    body: JournalEntryUpsert,
    /** The captured words in the clear, or null while they cannot be opened. */
    mine: JournalDraft?,
    saved: JournalEntryOut?,
    seen: Boolean,
    editable: Boolean,
    sealAuthor: String?,
    recordName: (String) -> String,
    onReadAgain: () -> Unit,
    onSettled: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    var busy by remember(capture.idempotencyKey) { mutableStateOf(false) }
    var error by remember(capture.idempotencyKey) { mutableStateOf<String?>(null) }
    var replacing by remember(capture.idempotencyKey) { mutableStateOf<String?>(null) }
    fun settle(action: suspend () -> Unit) {
        if (busy) return
        busy = true
        error = null
        scope.launch {
            try {
                action()
                onSettled()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (e: Exception) {
                error = friendlyWriteError(e, "Could not save your choice. Try again.")
            } finally {
                busy = false
            }
        }
    }
    SectionCard("Journal · ${fmtDate(body.entry_date)}") {
        val locked = mine == null || saved?.sealedHere == true
        // The same words in the same seal; the revision is the one on screen.
        val keepMine = {
            settle {
                val corrected = body.copy(
                    expected_updated_at = saved?.updated_at,
                    replace_unreadable = saved?.isDamaged == true,
                )
                recaptureReviewed(repo, capture, corrected) { idempotencyKey ->
                    repo.saveJournalEntry(
                        familyId, corrected, idempotencyKey = idempotencyKey, sealAuthorUserId = sealAuthor,
                    )
                }
            }
        }
        when {
            !seen || locked -> Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(JournalConflictCopy.REFUSED)
                mine?.let { DraftSummary(JournalConflictCopy.MINE_HEADING, it, recordName) }
                MutedText(if (locked) JournalConflictCopy.LOCKED else JournalConflictCopy.UNREAD)
                if (!locked) TextButton(onClick = onReadAgain) { Text("Try again") }
            }
            else -> JournalConflictNotice(
                message = if (saved == null) JournalConflictCopy.DELETED else JournalConflictCopy.REFUSED,
                saved = saved, mine = mine, recordName = recordName, enabled = editable && !busy,
                onKeepMine = if (saved?.keyMissing == true) null else ({ if (saved?.isDamaged == true) replacing = saved.updated_at else keepMine() }),
                onUseSaved = {
                    settle { withContext(Dispatchers.IO) { repo.offlineQueue()?.remove(capture.idempotencyKey) } }
                },
            )
        }
        error?.let { com.dossiermd.ui.design.WriteError(it) }
        // Asked about the version on screen; a newer one, or its words opening, takes the question away.
        if (replacing != null && saved?.isDamaged == true && replacing == saved.updated_at) {
            ReplaceDamagedDialog(onConfirm = { replacing = null; keepMine() }, onDismiss = { replacing = null })
        }
    }
}

/** Byte-identical with iOS `UnreadableDraftCopy`. */
internal object UnreadableDraftCopy {
    const val DISCARD = "Discard unreadable words"
    const val DISCARD_TITLE = "Discard unreadable words?"
    const val DISCARD_FAILED = "Couldn't discard the unreadable words. Try again."
    const val NOT_KEPT = "What you type for this day isn't kept on this device until you save it."
    fun line(date: String, damaged: Boolean): String =
        if (damaged) "Unsaved words for $date can't be opened on this device any more. They are kept until you discard them."
        else "Unsaved words for $date can't be opened on this device right now. They are kept."
    fun discardBody(date: String): String =
        "The unsaved words for $date can never be opened again. Discarding deletes them from this device, and they can't be " +
            "recovered. If you saved an entry for that day, it stays as it is."
}

/** Unsaved words of one day that do not open: never read as "no draft". The way to discard them shows
 *  only when they never will. [onDiscard] answers false when it failed. TWIN: iOS. */
@Composable
internal fun UnreadableJournalDraftNotice(draft: UnreadableJournalDraft, editing: Boolean, onDiscard: suspend () -> Boolean) {
    val scope = rememberCoroutineScope()
    var confirming by remember { mutableStateOf(false) }
    var failed by remember { mutableStateOf(false) }
    val date = fmtDate(draft.day)
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        MutedText(UnreadableDraftCopy.line(date, draft.damaged) + if (editing) " " + UnreadableDraftCopy.NOT_KEPT else "")
        if (failed) com.dossiermd.ui.design.WriteError(UnreadableDraftCopy.DISCARD_FAILED)
        if (draft.damaged) TextButton(onClick = { failed = false; confirming = true }) { Text(UnreadableDraftCopy.DISCARD) }
    }
    if (confirming) com.dossiermd.ui.design.ConfirmDialog(
        title = UnreadableDraftCopy.DISCARD_TITLE,
        body = UnreadableDraftCopy.discardBody(date),
        confirmLabel = "Discard",
        destructive = true,
        onConfirm = {
            confirming = false
            scope.launch {
                failed = try { !onDiscard() } catch (cancelled: CancellationException) { throw cancelled } catch (_: Exception) { true }
            }
        },
        onDismiss = { confirming = false },
    )
}
