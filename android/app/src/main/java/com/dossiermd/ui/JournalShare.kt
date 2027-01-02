package com.dossiermd.ui

import android.content.Context
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.JournalEntryOut
import com.dossiermd.data.JournalVisibilityUpdate
import com.dossiermd.data.JournalWordsItem
import com.dossiermd.data.JournalWordsUpdate
import com.dossiermd.data.MemberDto
import com.dossiermd.security.VaultCustody
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.WriteError
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

// The words of the signed-in person's own journal, saved again after they share it with the family
// or make it private. Every ordinary save is sealed with the author's own key; only this file sends
// plain words, and only on a device where the person agreed to it. A server that merely says "this
// journal is shared" must never be enough.
// TWIN: web `lib/journalWords.ts` + `components/JournalVisibilityCard.tsx`, iOS `UI/JournalShare.swift`.

/** Copy byte-identical with web `JOURNAL_SHARE_COPY` and iOS `JournalShareCopy`. */
internal object JournalShareCopy {
    fun title(unit: String) = "Share your journal with $unit?"
    fun body(unit: String) =
        "Everyone in $unit will be able to read what you wrote on every day, and can keep a copy. " +
            "You can make it private again, but words they have already read can't be taken back. " +
            "Backups made while it is shared keep the words too."
    const val CONFIRM = "Share my journal"
    fun sharing(done: Int, total: Int) = "Sharing your entries: $done of $total"
    fun locking(done: Int, total: Int) = "Making your entries private: $done of $total"
    const val NOT_SHARED = "The words of some entries aren't shared from this device yet, so your family can't read them."
    const val SHARE_HERE = "Share the words"
    const val NOT_LOCKED = "Some entries aren't locked with your own key again yet."
    const val LOCK_HERE = "Finish making it private"
    const val FAILED = "Not every entry could be changed. Try again."
    const val NO_KEY = "This device can't open your journal's words, so it can't share or lock them. Open the journal on a device that can."
}

/** Own entries whose words were sealed for another journal: they are
 *  never shared as they are, because a compromised server could have put them in this list. [notShared]:
 *  `latest` is the newest one's day as shown. Copy byte-identical with web `JOURNAL_ELSEWHERE_COPY` and
 *  iOS `JournalElsewhereCopy`. */
internal object JournalElsewhereCopy {
    fun notShared(count: Int, latest: String) =
        if (count == 1) "Your entry for $latest came from another journal, so its words aren't shared. " +
            "To share them, open the entry, change the words and save it."
        else "$count entries, the latest for $latest, came from another journal, so their words aren't shared. " +
            "To share one, open the entry, change the words and save it."
    const val DICTATED =
        "The entry saved for this day came from another journal, so your note wasn't added. " +
            "Open the entry in your journal and add it there."
}

/** Whether the person agreed on this device that the family may read this journal's words.
 *  Cleared at sign-out with the other local state (`LocalPhi.clearAll`). */
internal object JournalShareAgreement {
    private const val PREFS = "journal_share"

    private fun prefs(context: Context) = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    private fun key(userId: String, familyId: String, memberId: String) = "$userId|$familyId|$memberId"

    fun given(context: Context, userId: String, familyId: String, memberId: String): Boolean =
        prefs(context).getBoolean(key(userId, familyId, memberId), false)

    fun set(context: Context, userId: String, familyId: String, memberId: String, agreed: Boolean) {
        prefs(context).edit().apply {
            if (agreed) putBoolean(key(userId, familyId, memberId), true) else remove(key(userId, familyId, memberId))
        }.commit()
    }

    fun clear(context: Context) { prefs(context).edit().clear().commit() }
}

private const val WORDS_BATCH = 25 // the server's cap
private const val WORDS_PAGE = 200

/** The person's own entries whose words are not in the form [visibility] calls for, and that this
 *  device can change. */
internal fun journalWordsToChange(rows: List<JournalEntryOut>, userId: String, visibility: String): List<JournalEntryOut> =
    rows.filter { row ->
        row.unreadable == null && row.updated_at != null && row.text.isNotBlank() && !clinicalTextTooLarge(row.text) &&
            if (visibility == "family") !row.encrypted_text.isNullOrBlank() && row.author_user_id == userId && row.words_from_here
            else row.encrypted_text.isNullOrBlank()
    }

/** The person's own entries that [journalWordsToChange] never shares: their words were not sealed for
 *  this journal. Only the author can bring them in, by writing in the entry. */
internal fun journalWordsFromElsewhere(rows: List<JournalEntryOut>, userId: String): List<JournalEntryOut> = rows.filter { row ->
    !row.encrypted_text.isNullOrBlank() && !row.words_from_here && row.updated_at != null &&
        row.author_user_id == userId && row.text.isNotBlank()
}

/** Whether words are in the wrong form while this device has no key to change them with. */
internal fun journalWordsNeedKey(rows: List<JournalEntryOut>, userId: String, visibility: String): Boolean = rows.any { row ->
    if (visibility == "family") !row.encrypted_text.isNullOrBlank() && row.author_user_id == userId
    else row.encrypted_text.isNullOrBlank() && row.text.isNotBlank()
}

/** Save every own entry's words in the form [visibility] calls for. Oldest first, so what an
 *  interruption leaves is among the newest entries, where opening the journal finds it. Returns the
 *  entries of the whole journal that are not shared because they came from elsewhere. */
internal suspend fun changeJournalWords(
    familyId: String,
    memberId: String,
    userId: String,
    visibility: String,
    readPage: suspend (before: String?, limit: Int) -> List<JournalEntryOut>,
    save: suspend (List<JournalWordsItem>) -> Unit,
    agreed: () -> Boolean,
    onProgress: (done: Int, total: Int) -> Unit,
): List<JournalEntryOut> {
    val rows = mutableListOf<JournalEntryOut>()
    do {
        val page = readPage(rows.lastOrNull()?.entry_date, WORDS_PAGE)
        rows += page.map { VaultCustody.decryptJournalEntry(it, familyId, memberId) }
    } while (page.size >= WORDS_PAGE)
    val own = rows.filter { it.member_id == memberId }
    val todo = journalWordsToChange(own, userId, visibility).asReversed()
    todo.chunked(WORDS_BATCH).forEachIndexed { i, batch ->
        onProgress(i * WORDS_BATCH, todo.size)
        val items = batch.map { row ->
            val revision = row.updated_at.orEmpty()
            if (visibility == "family") return@map JournalWordsItem(row.id, revision, text = row.text)
            val sealed = VaultCustody.encryptJournalText(userId, row.entry_date, row.text, familyId, memberId)
            // The plain copy is about to go: only a sealed one that opens again may replace it.
            val opened = sealed?.let { VaultCustody.openJournalText(userId, row.entry_date, it) }
            check(opened != null && opened.text == row.text && opened.writtenIn(familyId, memberId)) {
                "journal words could not be sealed"
            }
            JournalWordsItem(row.id, revision, encrypted_text = sealed)
        }
        // The answer can change while this runs: the agreement is read each time.
        if (visibility == "family" && !agreed()) return emptyList()
        save(items)
    }
    return if (visibility == "family") journalWordsFromElsewhere(own, userId) else emptyList()
}

/** Outlives the composable, which goes away while the people are read again. */
internal class JournalShareState {
    var busy by mutableStateOf(false)
    var asking by mutableStateOf(false)
    /** The "Who can see this" sheet. */
    var open by mutableStateOf(false)
    var progress by mutableStateOf<String?>(null)
    var error by mutableStateOf<String?>(null)
    /** What the last sharing left out, also from before the entries on screen. */
    var leftOut by mutableStateOf(emptyList<JournalEntryOut>())
    /** What was tried without being asked: once per set of entries. */
    var tried = ""
    /** What this card last switched to, until the people list says the same. */
    var switchedTo: String? = null
}

/**
 * Who can see this journal, as a sheet, and on the page itself whatever still needs the person: shown to the AUTHOR, or an unclaimed person's caregiver ([authorUserId]
 * null), only.
 *
 * The author's words are sealed with their own key, so sharing also saves them again in a form the
 * family can read, and making the journal private seals them again. This finishes either one
 * when the journal is next opened, also while the sheet is closed. That includes words a caregiver wrote before the person claimed
 * the journal. Until then those stay unsealed, so the copy doesn't claim nobody else can read them.
 */
@Composable
internal fun JournalVisibility(
    repo: DossierMDRepository,
    context: Context,
    scope: CoroutineScope,
    state: JournalShareState,
    familyId: String,
    member: MemberDto,
    unitName: String,
    authorUserId: String?,
    entries: List<JournalEntryOut>,
    onChanged: () -> Unit,
) {
    val value = member.journal_visibility
    val shared = value == "family"

    // [switched]: the person changed who can see the journal. Without it, only the words are finished.
    fun run(next: String, switched: Boolean) {
        if (state.busy) return
        state.busy = true
        state.error = null
        scope.launch {
            var stage = "Could not change who can see this."
            try {
                if (switched) {
                    repo.api.setJournalVisibility(familyId, member.id, JournalVisibilityUpdate(next))
                    state.switchedTo = next
                }
                if (authorUserId != null) {
                    if (switched) JournalShareAgreement.set(context, authorUserId, familyId, member.id, next == "family")
                    stage = JournalShareCopy.FAILED
                    if (VaultCustody.hasJournalKey(authorUserId)) state.leftOut = changeJournalWords(
                        familyId, member.id, authorUserId, next,
                        readPage = { before, limit -> repo.rawApi.journalPage(familyId, member.id, "9999-12-30", before, limit) },
                        save = { repo.rawApi.saveJournalWords(familyId, member.id, JournalWordsUpdate(it)) },
                        agreed = { JournalShareAgreement.given(context, authorUserId, familyId, member.id) },
                        onProgress = { done, total ->
                            state.progress = if (next == "family") JournalShareCopy.sharing(done, total) else JournalShareCopy.locking(done, total)
                        },
                    ) else if (switched) state.error = JournalShareCopy.NO_KEY
                }
                state.asking = false
                if (switched) state.open = false
                onChanged()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (e: Exception) {
                if (authorUserId != null && isJournalVisibilityChanged(e)) {
                    JournalShareAgreement.set(context, authorUserId, familyId, member.id, false)
                }
                // A finish that nobody asked for stays quiet: the card still says what is left.
                if (switched) state.error = if (stage == JournalShareCopy.FAILED) stage else friendlyWriteError(e, stage)
                if (stage == JournalShareCopy.FAILED && switched) { state.asking = false; state.open = false; onChanged() }
            } finally {
                state.busy = false
                state.progress = null
            }
        }
    }

    val hasKey = authorUserId != null && VaultCustody.hasJournalKey(authorUserId)
    val left = if (authorUserId != null && hasKey) journalWordsToChange(entries, authorUserId, value) else emptyList()
    val needsKey = authorUserId != null && !hasKey && journalWordsNeedKey(entries, authorUserId, value)
    val older = state.leftOut.filter { row -> row.member_id == member.id && entries.none { it.id == row.id } }
    val elsewhere = if (authorUserId != null && shared) journalWordsFromElsewhere(entries + older, authorUserId) else emptyList()
    val leftKey = left.joinToString { "${it.id}@${it.updated_at}" }
    val agreed = authorUserId != null && JournalShareAgreement.given(context, authorUserId, familyId, member.id)
    LaunchedEffect(value, leftKey, state.busy) {
        if (authorUserId == null || state.busy || OfflineState.offline) return@LaunchedEffect
        if (state.switchedTo != null && state.switchedTo != value) return@LaunchedEffect
        state.switchedTo = null
        // This device agreed to one sharing, not to the next.
        if (!shared) JournalShareAgreement.set(context, authorUserId, familyId, member.id, false)
        val attempt = "$value:$leftKey"
        if (leftKey.isEmpty() || state.tried == attempt) return@LaunchedEffect
        if (shared && !JournalShareAgreement.given(context, authorUserId, familyId, member.id)) return@LaunchedEffect
        state.tried = attempt
        run(value, switched = false)
    }

    val latestElsewhere = elsewhere.maxOfOrNull { it.entry_date }
    val needsAttention = (state.busy && state.progress != null) || left.isNotEmpty() || latestElsewhere != null || needsKey || state.error != null
    val attention: @Composable () -> Unit = {
        if (state.busy) {
            state.progress?.takeIf { !state.asking }?.let { MutedText(it) }
        } else if (left.isNotEmpty()) {
            Text(if (shared) JournalShareCopy.NOT_SHARED else JournalShareCopy.NOT_LOCKED, style = MaterialTheme.typography.bodyMedium)
            Button(onClick = { if (shared && !agreed) state.asking = true else run(value, switched = true) }) {
                Text(if (shared) JournalShareCopy.SHARE_HERE else JournalShareCopy.LOCK_HERE)
            }
        }
        latestElsewhere?.let {
            Text(JournalElsewhereCopy.notShared(elsewhere.size, fmtDate(it)), style = MaterialTheme.typography.bodyMedium)
        }
        if (needsKey && state.error != JournalShareCopy.NO_KEY) Text(JournalShareCopy.NO_KEY, style = MaterialTheme.typography.bodyMedium)
        state.error?.takeIf { !state.asking }?.let { WriteError(it) }
    }

    if (!state.open && needsAttention) SectionCard("Who can see this") {
        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) { attention() }
    }
    if (state.open) FormSheet(
        asksToDiscard = false,
        busy = state.busy,
        onDismissRequest = { state.open = false },
        title = { Text("Who can see this") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text(
                    if (authorUserId == null) {
                        (if (shared) "Anyone in your family can read these entries. " else "") +
                            "Caregivers with editing access can read and write until ${member.display_name} has their own account."
                    } else if (shared) "Anyone in your family can read your entries. Only you can write them."
                    else "Only you can open this journal in the app."
                )
                attention()
                MutedText(
                    "Sharing lets them read, never write. Whoever holds this family's recovery phrase " +
                        "can still restore a backup containing it."
                )
            }
        },
        dismissButton = { TextButton(enabled = !state.busy, onClick = { state.open = false }) { Text("Close") } },
        confirmButton = {
            OutlinedButton(
                enabled = !state.busy,
                onClick = {
                    if (shared) run("private", switched = true)
                    else if (authorUserId == null) run("family", switched = true)
                    else { state.error = null; state.asking = true }
                },
            ) {
                Text(if (shared) "Make it private again" else if (authorUserId == null) "Share with the family" else "Share with my family")
            }
        },
    )
    if (state.asking) {
        ConfirmDialog(
            title = JournalShareCopy.title(unitName),
            body = JournalShareCopy.body(unitName),
            confirmLabel = JournalShareCopy.CONFIRM,
            busy = state.busy,
            error = state.error,
            extraContent = state.progress?.let { line -> { MutedText(line) } },
            onDismiss = { if (!state.busy) state.asking = false },
            onConfirm = { run("family", switched = true) },
        )
    }
}

/** Who can see the journal changed while its words were being saved: nothing was stored. */
private fun isJournalVisibilityChanged(e: Exception): Boolean =
    com.dossiermd.data.offline.OfflinePolicy.isApiRejection(e, setOf(409)) &&
        (e as? retrofit2.HttpException)?.let(::httpDetailCode) == "journal_visibility_changed"
