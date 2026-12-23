package com.dossiermd.ui

import androidx.compose.runtime.*
import com.dossiermd.data.AppGson
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.EventCreate
import com.dossiermd.data.MemberDto
import com.dossiermd.data.QuickLogOutcome

/** TWIN: web AddEventDialog / iOS AddEventDialog. Each selected person owns one frozen
 * attempt; corrections keep child keys/ages and never resend acknowledged children. */
@Composable
internal fun ClassBookingDialog(
    repo: DossierMDRepository,
    fid: String,
    memberId: String,
    members: List<MemberDto>,
    onDismiss: () -> Unit,
    onSaved: () -> Unit,
    onPartialChange: () -> Unit,
    open: Boolean = true,
) = key(repo, fid, repo.tokens.refreshOwner()?.generation) {
    val scope = rememberCoroutineScope()
    val generation = repo.tokens.refreshOwner()?.generation
    var attempts by remember { mutableStateOf<List<Pair<WriteSnapshot, FormWriteState>>>(emptyList()) }
    var acknowledged by remember { mutableStateOf(setOf<String>()) }
    var draftRevision by remember { mutableIntStateOf(0) }
    var activeIndex by remember { mutableIntStateOf(0) }
    val firstWrite = rememberCreateFormWrite(repo, fid, "class-first")
    val activeWrite = attempts.getOrNull(activeIndex)?.second ?: firstWrite
    DisposableEffect(repo, fid, generation) {
        onDispose { attempts.forEach { it.second.invalidate() } }
    }

    fun submit(index: Int) {
        val (attempt, write) = attempts[index]
        activeIndex = index
        write.runKeyed(attempt, write = { frozen ->
            if (OfflineState.offline) throw com.dossiermd.data.offline.KnownOfflineException()
            validateFormReceipt(repo.api.createEvent(frozen.owner.familyId, frozen.requestBody(), frozen.key))
            QuickLogOutcome.SYNCED
        }, onSuccess = {
            acknowledged = acknowledged + attempt.owner.subjectId
            val next = attempts.indexOfFirst { it.first.owner.subjectId !in acknowledged }
            if (next < 0) { attempts = emptyList(); acknowledged = emptySet(); activeIndex = 0; draftRevision++; onSaved() } else { onPartialChange(); submit(next) }
        })
    }
    fun capture(requests: List<EventCreate>) {
        if (attempts.isNotEmpty()) {
            if (activeWrite.editsLocked) return
            val base = requests.first()
            attempts = attempts.map { (attempt, write) ->
                if (attempt.owner.subjectId in acknowledged) attempt to write
                else attempt.copy(bodyJson = AppGson.toJson(base.copy(member_id = attempt.owner.subjectId))) to write
            }
        } else {
            val capturedAt = System.currentTimeMillis()
            attempts = requests.mapIndexed { index, request ->
                val owner = WriteOwner(generation, repo.offlineScope()?.first.orEmpty(), fid, request.member_id, "events")
                val write = if (index == 0) firstWrite else FormWriteState(scope, isCurrent = { submitted ->
                    repo.tokens.refreshOwner()?.generation == submitted.epoch &&
                        (repo.offlineScope()?.let { it.first == submitted.userId && it.second == submitted.familyId } ?: true)
                })
                WriteSnapshot(owner, AppGson.toJson(request), newCreateKey(), capturedAt) to write
            }
        }
        submit(attempts.indexOfFirst { it.first.owner.subjectId !in acknowledged })
    }
    key(draftRevision) { AddEventDialog(members, memberId,
        open = open,
        onDismiss = { if (!activeWrite.busy) onDismiss() },
        defaultType = "class", allowMultipleMembers = true,
        write = activeWrite, onRetry = { activeWrite.retry() }, busy = activeWrite.busy,
        membersLocked = attempts.isNotEmpty(),
        bookingStatuses = attempts.map { (attempt, write) ->
            val id = attempt.owner.subjectId
            (members.firstOrNull { it.id == id }?.display_name ?: "Person") to when {
                id in acknowledged -> "Booked"
                write.busy -> "Booking…"
                write.phase in setOf(WritePhase.UNKNOWN, WritePhase.PARKED) -> "Not confirmed"
                write.phase == WritePhase.FAILED -> "Not booked"
                else -> "Waiting"
            }
        },
        onStartNewAfterReview = {
            if (activeWrite.phase == WritePhase.PARKED) {
                val reviewedAt = System.currentTimeMillis()
                attempts = attempts.map { (attempt, write) ->
                    if (attempt.owner.subjectId in acknowledged) attempt to write
                    else {
                        // Review applies to every unfinished child, including a not-yet-sent
                        // snapshot whose original retry age has also expired. Never resend an ACK.
                        write.clear()
                        attempt.copy(key = newCreateKey(), capturedAtEpochMs = reviewedAt) to write
                    }
                }
            }
        },
        onSave = { capture(listOf(it)) },
        onSaveMembers = { ids, base ->
            val selected = ids.distinct().filter { id -> members.any { it.id == id } }
            if (selected.isNotEmpty()) capture(selected.map { base.copy(member_id = it) })
        }) }
}
