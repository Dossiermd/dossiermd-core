package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Delete
import androidx.compose.material.icons.outlined.Description
import androidx.compose.material.icons.outlined.KeyboardArrowDown
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.dossiermd.data.AssistantChatRequest
import com.dossiermd.data.AssistantCitation
import com.dossiermd.data.AssistantStatus
import com.dossiermd.data.AssistantStreamEvent
import com.dossiermd.data.AssistantMessage
import com.dossiermd.data.AssistantThreadSummary
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MemberDto
import com.dossiermd.data.Session
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.DossierPullToRefresh
import com.dossiermd.ui.design.DropdownMenu
import com.dossiermd.ui.design.ListDetailLayout
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.RetainedDataBanner
import com.dossiermd.ui.design.ScreenHeader
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.isTwoPane
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneTint
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch

// internal (not private): both the type and the two constants below are read directly by
// AssistantFailureCopyTest — regression coverage for the failure copy and shared citations that would otherwise need a full
// compose+intent harness for a copy-only change.
internal data class ChatTurn(
    val role: String, // "user" | "assistant"
    val content: String,
    val citations: List<AssistantCitation> = emptyList(),
    val failed: Boolean = false,
    // True only for the AI usage-cap failure (429) — that retry would just spend another attempt
    // against the same cooldown, so the Retry action is withheld rather than merely disabled.
    val capped: Boolean = false,
)

/** The AI usage-cap message (429 from `ai_rate_limit` — assistant chat is one of its cost-bearing
 *  endpoints, `app/services/ratelimit.py`). Distinct from the generic failure copy so a rate-limited
 *  user isn't invited to retry straight back into the same limit. */
internal const val ASSISTANT_RATE_LIMIT_MESSAGE =
    "You've reached the assistant's usage limit for now. Try again in a little while."

/** Shown under the screen title, and appended to a shared conversation — a shared
 *  transcript makes the same claim the screen does, so it needs the same disclaimer. */
internal const val ASSISTANT_DISCLAIMER =
    "Answers come only from your records and cite their sources. Not medical advice."

/** The plain-words disclosure that a generative provider's answers are machine-written.
 *  TWIN, byte-identical: web `lib/assistantDisclosure.ts` ↔ iOS `Screens/AssistantScreen.swift`
 *  (`AI_ANSWER_DISCLOSURE` / `showsAiDisclosure`). Pinned by AssistantDisclosureTest ↔
 *  AssistantPage.test.tsx. */
internal const val AI_ANSWER_DISCLOSURE =
    "Answers are written by an AI model and can be wrong. Check anything important against your records or with a clinician."

/** Only while a generative provider answers: never in extractive (excerpt-only) mode, never while
 *  the AI service is unreachable (answers then fall back to excerpts), not before the status read. */
internal fun showsAiDisclosure(status: AssistantStatus?): Boolean =
    status != null && status.reachable && status.chat_provider.isNotEmpty() && status.chat_provider != "extractive"

/** True only for the AI usage-cap failure — the assistant chat/stream endpoints answer 429 from
 *  `ai_rate_limit` (`app/services/ratelimit.py`), with no structured error code, so the HTTP status
 *  is the one thing to key off (matches the `code() == 429` convention used elsewhere in
 *  this client, e.g. `RecoveryPhraseScreen.kt`). */
internal fun assistantIsRateLimited(e: Throwable): Boolean = (e as? retrofit2.HttpException)?.code() == 429

// TWIN: web api.ts / iOS AssistantScreen.swift. Code-free provider errors stay transient.
internal const val ASSISTANT_UNAVAILABLE_MESSAGE =
    "This conversation is no longer available. Start a new conversation."

internal class AssistantStreamFailure(val code: String?, message: String) : RuntimeException(message)

internal fun assistantStreamFailure(event: AssistantStreamEvent): Throwable =
    AssistantStreamFailure(event.code, event.message ?: "stream error")

internal fun assistantConversationUnavailable(error: Throwable): Boolean {
    if (error is AssistantStreamFailure) return error.code == "conversation_unavailable"
    val http = error as? retrofit2.HttpException ?: return false
    if (http.code() == 404) return true
    if (http.code() != 409) return false
    return runCatching {
        com.google.gson.JsonParser.parseString(http.response()?.errorBody()?.string())
            .asJsonObject.getAsJsonObject("detail")?.get("code")?.asString == "conversation_history_unavailable"
    }.getOrDefault(false)
}

/** Maps a failed send to one of three honest messages: a real transport failure means the
 *  question is safe on-device and unsent; the AI usage cap means retrying now would just spend
 *  another attempt against the same cooldown; anything else (a genuine server error) keeps
 *  today's generic copy — pulled out of the composable so the mapping is unit-testable without a
 *  compose/network harness. */
internal fun assistantFailureMessage(e: Throwable, capped: Boolean): String = when {
    assistantConversationUnavailable(e) -> ASSISTANT_UNAVAILABLE_MESSAGE
    OfflinePolicy.isTransportFailure(e) -> "You're offline — your question is still here."
    capped -> ASSISTANT_RATE_LIMIT_MESSAGE
    else -> "Something went wrong answering that. Please try again."
}

/** The exact text handed to `ACTION_SEND` for "Share conversation": every citation and the
 *  disclaimer ride along, so a shared answer never reads as an unsourced, unqualified claim. */
internal fun assistantShareText(turns: List<ChatTurn>, generative: Boolean = false): String {
    val body = turns.joinToString("\n\n") { turn ->
        val citationLines = sourcesToList(turn.content, turn.citations).joinToString("") { "\nSource: ${it.source}" }
        (if (turn.role == "user") "You: " else "Assistant: ") + turn.content + citationLines
    }
    val disclosure = if (generative) "\n$AI_ANSWER_DISCLOSURE" else ""
    return "DossierMD assistant conversation\n\n$body\n\n$ASSISTANT_DISCLAIMER$disclosure"
}

private const val ASSISTANT_HISTORY_LOADING_BODY_TAG = "assistant-history-loading-body"
private const val ASSISTANT_HISTORY_LOADING_CARD_TAG = "assistant-history-loading-card"

private class AssistantOwnerLease {
    @Volatile var active: Boolean = true

    fun ensureCurrent() {
        if (!active) throw CancellationException("Assistant owner changed")
    }
}

/** Shown whenever no model writes the answers: a normal way to run, so never worded as a fault.
 *  TWIN, like the three below: web `lib/assistantDisclosure.ts` ↔ iOS
 *  `Screens/AssistantScreen.swift`, same names. Pinned by AssistantDisclosureTest. */
internal const val NO_AI_MODEL_NOTE = "Answers quote your records directly. No AI model is used."

/** The one line that says who writes the answers, or null while that isn't known. */
internal fun answerSourceNote(status: AssistantStatus?): String? = when {
    status == null -> null
    showsAiDisclosure(status) -> AI_ANSWER_DISCLOSURE
    status.configured && !status.reachable -> null
    else -> NO_AI_MODEL_NOTE
}

/** Each one is answered well with and without a model (server app/rag/excerpts.py). An empty
 *  conversation offers the first four. */
internal val ASSISTANT_QUESTIONS = listOf(
    "Summarise my recent lab results",
    "What medications am I taking?",
    "What allergies are on record?",
    "Which vaccinations are on record?",
    "Which results were outside their reference range?",
    "What conditions are on record?",
    "What are my latest measurements?",
    "Which supplements am I taking?",
    "How have I been sleeping?",
)

/** The next questions offered after an answer: the first three not asked yet. */
internal fun followUpQuestions(asked: List<String>): List<String> =
    ASSISTANT_QUESTIONS.filter { it !in asked }.take(3)

/** The sources to list under an answer: not the ones it already shows as a heading. A document
 *  stays, because its chip opens the file. */
internal fun sourcesToList(content: String, citations: List<AssistantCitation>): List<AssistantCitation> =
    citations.filter { it.kind == "document" || "**${it.source}**" !in content }

/**
 * "Ask your records" — chat grounded only in the user's own records/documents via local RAG.
 * Conversations are persisted server-side (encrypted) so history syncs across devices, can be
 * scoped to one family member, and cite their sources. Mirrors the web AssistantPage.
 */
@Composable
fun AssistantScreen(
    repo: DossierMDRepository,
    session: Session,
    onOpenDocument: (String) -> Unit = {},
    initialMemberId: String? = null,
    initialAsk: String? = null,
) {
    val editable = canEdit(session)
    key(repo, session.me.id, session.activeFamilyId, session.role, editable) {
        AssistantAuthorizationOwner(
            repo,
            session,
            editable,
            onOpenDocument,
            initialMemberId,
            initialAsk,
        )
    }
}

private suspend fun <T> assistantOwnedRequest(
    ownerLease: AssistantOwnerLease,
    onAuthorizationError: (Throwable) -> Boolean,
    request: suspend () -> T,
): T {
    ownerLease.ensureCurrent()
    return try {
        request().also {
            currentCoroutineContext().ensureActive()
            ownerLease.ensureCurrent()
        }
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (error: Exception) {
        currentCoroutineContext().ensureActive()
        ownerLease.ensureCurrent()
        if (OfflinePolicy.isSessionRejected(error)) onAuthorizationError(error)
        throw error
    }
}

@Composable
private fun AssistantAuthorizationOwner(
    repo: DossierMDRepository,
    session: Session,
    editable: Boolean,
    onOpenDocument: (String) -> Unit,
    initialMemberId: String?,
    initialAsk: String?,
) {
    var authorizationFailure by remember { mutableStateOf<Pair<Throwable, Long>?>(null) }
    var authorizationGeneration by remember { mutableIntStateOf(0) }
    val rejection = authorizationFailure
    if (rejection != null) {
        Column(Modifier.fillMaxSize().background(MaterialTheme.colorScheme.background)) {
            ScreenHeader(
                title = "Assistant",
                below = {
                    MutedText(
                        "Answers come only from your records and cite their sources. Not medical advice.",
                    )
                },
            )
            ListReadError(
                title = "Could not load assistant",
                description = "Access to the Assistant was rejected. Try again before showing protected conversations.",
                error = rejection.first,
                attemptedAt = rejection.second,
                modifier = Modifier.weight(1f),
                onRetry = { authorizationFailure = null },
            )
        }
        return
    }

    key(authorizationGeneration) {
        val claimedGeneration = authorizationGeneration
        val ownerLease = remember { AssistantOwnerLease() }
        DisposableEffect(ownerLease) {
            onDispose { ownerLease.active = false }
        }
        val rejectIfUnauthorized: (Throwable) -> Boolean = { error ->
            val rejected = OfflinePolicy.isSessionRejected(error)
            if (
                rejected &&
                ownerLease.active &&
                claimedGeneration == authorizationGeneration
            ) {
                ownerLease.active = false
                authorizationFailure = error to System.currentTimeMillis()
                authorizationGeneration++
            }
            rejected
        }
        AssistantContent(
            repo = repo,
            session = session,
            editable = editable,
            authorizationGeneration = claimedGeneration,
            ownerLease = ownerLease,
            onAuthorizationError = rejectIfUnauthorized,
            onOpenDocument = onOpenDocument,
            initialMemberId = initialMemberId,
            initialAsk = initialAsk,
        )
    }
}

// TWIN: web AssistantPage.tsx. Freshness follows request start, never completion order.
private class AssistantHistoryRequests {
    var started = 0
    var completed by mutableIntStateOf(0)
}

@Composable
private fun assistantHistoryState(
    enabled: Boolean,
    owner: List<Any?>,
    refresh: Int,
    repo: DossierMDRepository,
    familyId: String,
    ownerLease: AssistantOwnerLease,
    requests: AssistantHistoryRequests,
    onAuthorizationError: (Throwable) -> Boolean,
): ScopedReadState<List<AssistantThreadSummary>>? {
    if (!enabled) return null
    return scopedRead(
        identity = listOf(owner, "assistant-threads"),
        refresh = refresh,
        retainOnRefreshFailure = true,
    ) {
        val request = ++requests.started
        val rows = assistantOwnedRequest(ownerLease, onAuthorizationError) {
            repo.api.assistantThreads(familyId)
        }
        requests.completed = request
        rows
    }
}

@Composable
private fun AssistantContent(
    repo: DossierMDRepository,
    session: Session,
    editable: Boolean,
    authorizationGeneration: Int,
    ownerLease: AssistantOwnerLease,
    onAuthorizationError: (Throwable) -> Boolean,
    onOpenDocument: (String) -> Unit,
    initialMemberId: String?,
    initialAsk: String?,
) {
    val fid = session.activeFamilyId
    val twoPane = isTwoPane()
    val owner = listOf(
        repo,
        session.me.id,
        fid,
        session.role,
        editable,
        authorizationGeneration,
    )
    val scope = rememberCoroutineScope()
    var threadRefresh by remember(owner) { mutableIntStateOf(0) }
    var showHistory by remember(owner) { mutableStateOf(false) }
    var historyRequested by remember(owner) { mutableStateOf(twoPane) }
    val historyRequests = remember(owner) { AssistantHistoryRequests() }
    LaunchedEffect(twoPane) {
        if (twoPane) historyRequested = true
    }
    val threadState = assistantHistoryState(
        enabled = historyRequested || twoPane,
        owner = owner,
        refresh = threadRefresh,
        repo = repo,
        familyId = fid,
        ownerLease = ownerLease,
        requests = historyRequests,
        onAuthorizationError = onAuthorizationError,
    )
    val turns = remember(owner) { mutableStateListOf<ChatTurn>() }
    val members = remember(owner) { mutableStateListOf<MemberDto>() }
    var threadId by rememberSaveable(
        repo,
        session.me.id,
        fid,
        session.role,
        editable,
        authorizationGeneration,
    ) { mutableStateOf<String?>(null) }
    var locallyCreatedThreadId by remember(owner) { mutableStateOf<String?>(null) }
    var locallyCreatedListRequest by remember(owner) { mutableIntStateOf(0) }
    var scopeMember by remember(owner) { mutableStateOf<String?>(null) }
    var input by remember(owner) { mutableStateOf("") }
    var sending by remember(owner) { mutableStateOf(false) }
    var retryRequest by remember(owner) { mutableStateOf<AssistantChatRequest?>(null) }
    var conversationGeneration by remember(owner) { mutableIntStateOf(0) }
    var unavailable by remember(owner) { mutableStateOf(false) }
    var unavailableIds by remember(owner) { mutableStateOf(emptySet<String>()) }
    var resolvedThreadDetailId by remember(owner) { mutableStateOf<String?>(null) }
    val threadDetailLoading =
        threadId != null &&
            locallyCreatedThreadId != threadId &&
            resolvedThreadDetailId != threadId
    val listState = rememberLazyListState()
    val compactHistoryScrollState = rememberScrollState()

    fun ensureConversationCurrent(generation: Int) {
        ownerLease.ensureCurrent()
        if (generation != conversationGeneration) {
            throw CancellationException("Assistant conversation changed")
        }
    }

    // Which answer mode is live, for the AI disclosure. A failed read shows no line.
    var aiStatus by remember(owner) { mutableStateOf<AssistantStatus?>(null) }
    LaunchedEffect(owner) {
        try {
            val loaded = assistantOwnedRequest(ownerLease, onAuthorizationError) {
                repo.api.assistantStatus(fid)
            }
            ownerLease.ensureCurrent()
            aiStatus = loaded
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            // Optional: authorization failures already own the whole screen.
        }
    }

    LaunchedEffect(owner) {
        try {
            val loaded = assistantOwnedRequest(ownerLease, onAuthorizationError) {
                repo.api.members(fid)
            }
            ownerLease.ensureCurrent()
            members.clear()
            members.addAll(loaded)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            // The member picker is optional; authorization failures already own the whole screen.
        }
    }

    // Deep-link prefill (from a person page): scope a fresh chat to a member + pre-fill the question.
    LaunchedEffect(owner, initialMemberId, initialAsk) {
        if (initialMemberId != null) scopeMember = initialMemberId
        if (initialAsk != null) input = initialAsk
    }

    fun newChat() {
        if (sending) return
        conversationGeneration++
        unavailable = false
        retryRequest = null
        threadId = null
        locallyCreatedThreadId = null
        resolvedThreadDetailId = null
        scopeMember = null
        turns.clear()
        input = ""
        showHistory = false
    }

    fun openThread(id: String) {
        if (sending) return
        showHistory = false
        if (id == threadId) return
        conversationGeneration++
        unavailable = false
        retryRequest = null
        locallyCreatedThreadId = null
        resolvedThreadDetailId = null
        threadId = id
        turns.clear()
    }

    fun clearUnavailable(id: String?) {
        if (id != null) unavailableIds = unavailableIds + id
        unavailable = true
        if (id != threadId) return
        conversationGeneration++
        retryRequest = null
        threadId = null
        locallyCreatedThreadId = null
        resolvedThreadDetailId = null
        scopeMember = null
        turns.clear()
        input = ""
        sending = false
        showHistory = false
    }

    LaunchedEffect(owner, threadState?.error) {
        val error = threadState?.error ?: return@LaunchedEffect
        if (ownerLease.active && assistantConversationUnavailable(error)) {
            clearUnavailable(threadId)
        }
    }

    LaunchedEffect(owner, threadId) {
        val requestedId = threadId ?: return@LaunchedEffect
        val requestedGeneration = conversationGeneration
        if (locallyCreatedThreadId == requestedId || turns.isNotEmpty()) {
            resolvedThreadDetailId = requestedId
            return@LaunchedEffect
        }
        try {
            val detail = assistantOwnedRequest(ownerLease, onAuthorizationError) {
                repo.api.assistantThread(fid, requestedId)
            }
            currentCoroutineContext().ensureActive()
            ensureConversationCurrent(requestedGeneration)
            if (threadId != requestedId) return@LaunchedEffect
            turns.clear()
            turns.addAll(
                detail.messages.map { ChatTurn(it.role, it.content, it.citations) },
            )
            if (turns.isNotEmpty()) {
                listState.animateScrollToItem(turns.size)
            }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Exception) {
            if (ownerLease.active && requestedGeneration == conversationGeneration && threadId == requestedId &&
                assistantConversationUnavailable(error)
            ) clearUnavailable(requestedId)
        } finally {
            if (
                ownerLease.active &&
                requestedGeneration == conversationGeneration &&
                threadId == requestedId
            ) {
                resolvedThreadDetailId = requestedId
            }
        }
    }

    val completedListRequest = historyRequests.completed
    LaunchedEffect(owner, threadState, threadId, completedListRequest) {
        if (threadState?.loading != false || threadState.error != null) return@LaunchedEffect
        val selectedId = threadId ?: return@LaunchedEffect
        val loadedThreads = threadState?.data ?: return@LaunchedEffect
        if (loadedThreads.none { it.id == selectedId } &&
            (locallyCreatedThreadId != selectedId || completedListRequest > locallyCreatedListRequest)
        ) {
            clearUnavailable(selectedId)
        } else if (loadedThreads.any { it.id == selectedId }) {
            locallyCreatedThreadId = null
        }
    }

    fun send(q: String, retry: Boolean = false) {
        val question = q.trim()
        if (question.isEmpty() || sending || !editable || threadDetailLoading) return
        val history = turns.filterIndexed { index, turn ->
            !turn.failed && !(turn.role == "user" && turns.getOrNull(index + 1)?.failed == true)
        }.map { AssistantMessage(it.role, it.content) }
        val request = if (retry) retryRequest ?: return else AssistantChatRequest(
            question = question, history = history, thread_id = threadId,
            member_id = if (threadId == null) scopeMember else null,
        )
        val newThread = request.thread_id == null
        unavailable = false
        val requestGeneration = conversationGeneration
        if (retry) turns[turns.lastIndex] = ChatTurn("assistant", "")
        else {
            turns.add(ChatTurn("user", question))
            turns.add(ChatTurn("assistant", ""))
        }
        val idx = turns.lastIndex
        retryRequest = null
        input = ""
        sending = true
        scope.launch {
            var doneThread: String? = null
            var citations: List<AssistantCitation> = emptyList()
            var doneSeen = false
            try {
                assistantOwnedRequest(ownerLease, onAuthorizationError) {
                    repo.assistantStream(
                        fid,
                        request,
                    ).collect { ev ->
                        currentCoroutineContext().ensureActive()
                        ensureConversationCurrent(requestGeneration)
                        when (ev.type) {
                            "token" -> {
                                val cur = turns.getOrNull(idx)
                                    ?: throw CancellationException("Assistant conversation changed")
                                turns[idx] = cur.copy(content = cur.content + (ev.text ?: ""))
                                listState.animateScrollToItem(turns.size)
                            }
                            "done" -> {
                                doneSeen = true
                                doneThread = ev.thread_id
                                citations = ev.citations ?: emptyList()
                            }
                            "error" -> throw assistantStreamFailure(ev)
                        }
                    }
                }
                ensureConversationCurrent(requestGeneration)
                if (!doneSeen) {
                    throw IllegalStateException("Assistant stream ended before done")
                }
                if (newThread) {
                    val createdThreadId = doneThread?.takeIf { it.isNotBlank() }
                        ?: throw IllegalStateException("Assistant stream did not identify the new thread")
                    // Only a request started after done can revoke a locally created thread.
                    locallyCreatedListRequest = historyRequests.started
                    locallyCreatedThreadId = createdThreadId
                    resolvedThreadDetailId = createdThreadId
                    threadId = createdThreadId
                }
                val completedTurn = turns.getOrNull(idx)
                    ?: throw CancellationException("Assistant conversation changed")
                turns[idx] = completedTurn.copy(citations = citations)
                threadRefresh++
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                if (OfflinePolicy.isSessionRejected(e) || !ownerLease.active) return@launch
                if (requestGeneration != conversationGeneration) return@launch
                if (assistantConversationUnavailable(e)) {
                    clearUnavailable(request.thread_id)
                    return@launch
                }
                val failedTurn = turns.getOrNull(idx) ?: return@launch
                retryRequest = request
                val capped = assistantIsRateLimited(e)
                turns[idx] = failedTurn.copy(
                    content = assistantFailureMessage(e, capped),
                    failed = true,
                    capped = capped,
                )
            } finally {
                if (ownerLease.active && requestGeneration == conversationGeneration) {
                    sending = false
                    listState.animateScrollToItem(turns.size)
                }
            }
        }
    }

    val context = androidx.compose.ui.platform.LocalContext.current
    Column(Modifier.fillMaxSize().background(MaterialTheme.colorScheme.background).imePadding()) {
        ScreenHeader(
            title = "Assistant",
            below = {
                Column {
                    MutedText(ASSISTANT_DISCLAIMER)
                    answerSourceNote(aiStatus)?.let { note ->
                        Text(
                            note,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurface,
                        )
                    }
                }
            },
            trailing = { Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                if (!twoPane) {
                    TextButton(
                        enabled = !sending,
                        onClick = {
                            if (!showHistory) historyRequested = true
                            showHistory = !showHistory
                        },
                    ) { Text("History") }
                }
                TextButton(enabled = !sending, onClick = { newChat() }) { Text("New") }
                if (turns.isNotEmpty()) {
                    TextButton(onClick = {
                        val send = android.content.Intent(android.content.Intent.ACTION_SEND).apply {
                            type = "text/plain"
                            putExtra(android.content.Intent.EXTRA_TEXT, assistantShareText(turns, showsAiDisclosure(aiStatus)))
                        }
                        context.startActivity(android.content.Intent.createChooser(send, "Share conversation"))
                    }) { Text("Share") }
                }
            }
        })

        if (unavailable) {
            MutedText(ASSISTANT_UNAVAILABLE_MESSAGE)
        }

        if (
            threadState?.data != null &&
            threadState.error != null &&
            threadState.succeededAt != null
        ) {
            RetainedDataBanner(
                titlePrefix = "Showing conversation history from",
                description = "The refresh failed. Conversation history may be out of date. This chat is unchanged.",
                succeededAt = threadState.succeededAt,
                onRetry = { if (!threadState.loading) threadRefresh++ },
            )
        }

        DossierPullToRefresh(
            isRefreshing = threadState?.data != null && threadState.loading,
            onRefresh = {
                if (
                    (historyRequested || twoPane) &&
                    threadState?.loading == false
                ) {
                    threadRefresh++
                }
            },
            modifier = Modifier.weight(1f).fillMaxWidth(),
        ) {
            val historyPane: @Composable (Modifier) -> Unit = { modifier ->
                Box(
                    modifier
                        .padding(horizontal = 18.dp, vertical = 12.dp),
                ) {
                    HistoryPanel(
                        threadState = (threadState ?: ScopedReadState()).let { state ->
                            state.copy(data = state.data?.filterNot { it.id in unavailableIds })
                        },
                        activeId = threadId,
                        twoPane = twoPane,
                        onOpen = ::openThread,
                        onRetry = {
                            if (threadState?.loading != true) threadRefresh++
                        },
                        onDelete = if (!editable || sending) {
                            null
                        } else {
                            { id ->
                                val requestedGeneration = conversationGeneration
                                scope.launch {
                                    try {
                                        assistantOwnedRequest(ownerLease, onAuthorizationError) {
                                            repo.api.deleteAssistantThread(fid, id)
                                        }
                                        ensureConversationCurrent(requestedGeneration)
                                        if (id == threadId) newChat()
                                        threadRefresh++
                                    } catch (cancelled: CancellationException) {
                                        throw cancelled
                                    } catch (error: Exception) {
                                        if (ownerLease.active && requestedGeneration == conversationGeneration &&
                                            assistantConversationUnavailable(error)
                                        ) clearUnavailable(id)
                                    }
                                }
                            }
                        },
                    )
                }
            }
            val conversationPane: @Composable () -> Unit = {
                AssistantConversationPane(
                    turns = turns,
                    members = members,
                    threadId = threadId,
                    scopeMember = scopeMember,
                    onScopeMember = { scopeMember = it },
                    input = input,
                    onInput = { input = it },
                    sending = sending,
                    threadDetailLoading = threadDetailLoading,
                    editable = editable,
                    retryRequest = retryRequest,
                    onSend = ::send,
                    onOpenDocument = onOpenDocument,
                    listState = listState,
                )
            }
            when {
                twoPane -> ListDetailLayout(
                    list = { historyPane(Modifier.fillMaxSize()) },
                    detail = conversationPane,
                )
                showHistory -> Column(Modifier.fillMaxSize()) {
                    historyPane(
                        Modifier
                            .fillMaxWidth()
                            .heightIn(max = 240.dp)
                            .verticalScroll(compactHistoryScrollState),
                    )
                    Box(Modifier.weight(1f)) { conversationPane() }
                }
                else -> conversationPane()
            }
        }
    }
}

@Composable
private fun AssistantConversationPane(
    turns: List<ChatTurn>,
    members: List<MemberDto>,
    threadId: String?,
    scopeMember: String?,
    onScopeMember: (String?) -> Unit,
    input: String,
    onInput: (String) -> Unit,
    sending: Boolean,
    threadDetailLoading: Boolean,
    editable: Boolean,
    retryRequest: AssistantChatRequest?,
    onSend: (String, Boolean) -> Unit,
    onOpenDocument: (String) -> Unit,
    listState: LazyListState,
) {
    Column(Modifier.fillMaxSize()) {
        LazyColumn(
            state = listState,
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .padding(horizontal = 18.dp, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            if (turns.isEmpty()) {
                item {
                    if (threadDetailLoading) {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp)
                            MutedText("Loading conversation…")
                        }
                    } else {
                        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            if (threadId == null && members.size > 1) {
                                MemberScopePicker(
                                    members = members,
                                    selectedId = scopeMember,
                                    onSelect = onScopeMember,
                                )
                            }
                            if (editable) {
                                MutedText("Try asking:")
                                ASSISTANT_QUESTIONS.take(4).forEach { suggestion ->
                                    OutlinedButton(
                                        onClick = { onSend(suggestion, false) },
                                        modifier = Modifier.fillMaxWidth(),
                                        shape = RoundedCornerShape(12.dp),
                                    ) { Text(suggestion) }
                                }
                            }
                        }
                    }
                }
            }
            items(turns) { turn ->
                if (
                    !(
                        turn.role == "assistant" &&
                            turn.content.isEmpty() &&
                            turn.citations.isEmpty()
                        )
                ) {
                    ChatBubble(turn, onOpenDocument)
                    if (
                        turn.failed &&
                        !turn.capped &&
                        turn === turns.lastOrNull() &&
                        retryRequest != null &&
                        editable
                    ) {
                        OutlinedButton(
                            onClick = { onSend(retryRequest.question, true) },
                            enabled = !sending,
                        ) { Text("Retry") }
                    }
                }
            }
            val awaitingFirstToken =
                sending &&
                    turns.lastOrNull()?.let {
                        it.role == "assistant" && it.content.isEmpty()
                    } == true
            if (awaitingFirstToken) {
                item {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        CircularProgressIndicator(
                            Modifier.padding(4.dp),
                            strokeWidth = 2.dp,
                        )
                        MutedText("Searching your records…")
                    }
                }
            }
            val lastTurn = turns.lastOrNull()
            if (
                editable &&
                !sending &&
                lastTurn != null &&
                lastTurn.role == "assistant" &&
                !lastTurn.failed &&
                lastTurn.content.isNotEmpty()
            ) {
                item {
                    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        followUpQuestions(turns.filter { it.role == "user" }.map { it.content }).forEach { suggestion ->
                            OutlinedButton(
                                onClick = { onSend(suggestion, false) },
                                modifier = Modifier.fillMaxWidth(),
                                shape = RoundedCornerShape(12.dp),
                            ) {
                                Text(
                                    suggestion,
                                    style = MaterialTheme.typography.labelLarge,
                                )
                            }
                        }
                    }
                }
            }
        }

        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        if (editable) {
            Row(
                Modifier
                    .fillMaxWidth()
                    .background(MaterialTheme.colorScheme.surface)
                    .padding(horizontal = 18.dp, vertical = 10.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.Bottom,
            ) {
                OutlinedTextField(
                    value = input,
                    onValueChange = onInput,
                    placeholder = { Text("Ask about your records…") },
                    enabled = !threadDetailLoading,
                    modifier = Modifier.weight(1f),
                )
                Button(
                    onClick = { onSend(input, false) },
                    enabled = input.isNotBlank() && !sending && !threadDetailLoading,
                    shape = RoundedCornerShape(12.dp),
                ) { Text("Send") }
            }
        } else {
            MutedText(
                "$VIEW_ONLY_MESSAGE — you can read past conversations but not ask new questions.",
            )
        }
    }
}

@Composable
private fun HistoryPanel(
    threadState: ScopedReadState<List<AssistantThreadSummary>>,
    activeId: String?,
    twoPane: Boolean,
    onOpen: (String) -> Unit,
    onRetry: () -> Unit,
    onDelete: ((String) -> Unit)?,
) {
    val loadedThreads = threadState.data
    val loadFailure = threadState.error
    val result: Result<List<AssistantThreadSummary>>? = when {
        loadedThreads != null -> Result.success(loadedThreads)
        loadFailure != null -> Result.failure(loadFailure)
        else -> null
    }
    ListState(
        state = result,
        empty = "No saved conversations.",
        emptyContent = {
            MutedText(
                "Saved conversations will appear here after you ask your first question.",
            )
        },
        loadingContent = {
            AssistantHistoryLoading(semanticsCurrent = result == null)
        },
        errorContent = { error ->
            ListReadError(
                "Conversation history could not be loaded",
                "This chat is unchanged. You can retry loading saved conversations.",
                error,
                threadState.attemptedAt,
                onRetry = onRetry,
            )
        },
        animateLoadingTransition = true,
    ) { threads ->
        Column(
            Modifier.fillMaxWidth(),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            threads.forEach { thread ->
                val rowAction = if (twoPane) {
                    Modifier.selectable(
                        selected = thread.id == activeId,
                        onClick = { onOpen(thread.id) },
                    )
                } else {
                    Modifier.clickable { onOpen(thread.id) }
                }
                Card(
                    colors = CardDefaults.cardColors(
                        containerColor = if (thread.id == activeId) {
                            MaterialTheme.colorScheme.secondaryContainer
                        } else {
                            MaterialTheme.colorScheme.surfaceVariant
                        },
                    ),
                    modifier = Modifier
                        .fillMaxWidth()
                        .then(rowAction),
                ) {
                    Row(
                        Modifier.fillMaxWidth().padding(start = 12.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(Modifier.weight(1f).padding(vertical = 8.dp)) {
                            Text(
                                thread.title.ifBlank { "New conversation" },
                                style = MaterialTheme.typography.bodyMedium,
                                fontWeight = FontWeight.Medium,
                                maxLines = 2,
                                overflow = TextOverflow.Ellipsis,
                            )
                            val subtitle = listOfNotNull(
                                thread.member_name,
                                "${thread.message_count} messages",
                            ).joinToString(" · ")
                            Text(
                                subtitle,
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        if (onDelete != null) {
                            IconButton(onClick = { onDelete(thread.id) }) {
                                Icon(
                                    Icons.Outlined.Delete,
                                    contentDescription = "Delete conversation",
                                    modifier = Modifier.size(18.dp),
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun AssistantHistoryLoading(semanticsCurrent: Boolean) {
    val fill = MaterialTheme.colorScheme.surfaceVariant
    Column(
        Modifier
            .fillMaxWidth()
            .testTag(ASSISTANT_HISTORY_LOADING_BODY_TAG)
            .semantics {
                if (semanticsCurrent) {
                    contentDescription = "Loading conversation history"
                }
            },
    ) {
        Card(
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(min = 56.dp)
                .testTag(ASSISTANT_HISTORY_LOADING_CARD_TAG),
            colors = CardDefaults.cardColors(
                containerColor = MaterialTheme.colorScheme.surface,
            ),
        ) {
            Column(
                Modifier
                    .fillMaxWidth()
                    .heightIn(min = 56.dp)
                    .padding(horizontal = 12.dp, vertical = 10.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Box(
                    Modifier
                        .fillMaxWidth(.72f)
                        .height(14.dp)
                        .background(fill, RoundedCornerShape(6.dp)),
                )
                Box(
                    Modifier
                        .fillMaxWidth(.48f)
                        .height(10.dp)
                        .background(fill, RoundedCornerShape(6.dp)),
                )
            }
        }
    }
}

@Composable
private fun MemberScopePicker(
    members: List<MemberDto>,
    selectedId: String?,
    onSelect: (String?) -> Unit,
) {
    var open by remember { mutableStateOf(false) }
    val label = members.firstOrNull { it.id == selectedId }?.display_name ?: "Everyone in the family"
    Box(Modifier.fillMaxWidth()) {
        OutlinedButton(
            onClick = { open = true },
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(12.dp),
        ) {
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("Ask about: $label", modifier = Modifier.weight(1f).padding(end = 8.dp))
                Icon(
                    Icons.Outlined.KeyboardArrowDown,
                    contentDescription = null,
                    modifier = Modifier.size(18.dp),
                )
            }
        }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            DropdownMenuItem(text = { Text("Everyone in the family") }, onClick = { onSelect(null); open = false })
            members.forEach { m ->
                DropdownMenuItem(text = { Text(m.display_name) }, onClick = { onSelect(m.id); open = false })
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun ChatBubble(turn: ChatTurn, onOpenDocument: (String) -> Unit = {}) {
    val isUser = turn.role == "user"
    val bg = when { turn.failed -> toneTint(Tone.CLAY); isUser -> MaterialTheme.colorScheme.primary; else -> MaterialTheme.colorScheme.surfaceVariant }
    val fg = if (isUser) MaterialTheme.colorScheme.onPrimary else MaterialTheme.colorScheme.onSurface
    Column(
        Modifier.fillMaxWidth(),
        horizontalAlignment = if (isUser) Alignment.End else Alignment.Start,
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Card(
            colors = CardDefaults.cardColors(containerColor = bg),
            modifier = Modifier.widthIn(max = 320.dp),
        ) {
            // Assistant answers are markdown; render light formatting. User text stays plain.
            val text = if (isUser) androidx.compose.ui.text.AnnotatedString(turn.content)
            else assistantMarkdown(turn.content)
            Text(text, color = fg, modifier = Modifier.padding(12.dp), style = MaterialTheme.typography.bodyMedium)
        }
        // Source chips: a document opens straight in the standard viewer; other kinds are labels.
        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        turn.citations.filter { it.kind == "document" }.forEach { c ->
                AssistChip(
                    onClick = { onOpenDocument(c.source_id) },
                    label = { Text(c.source) },
                    leadingIcon = {
                        Icon(Icons.Outlined.Description, contentDescription = null, modifier = Modifier.size(16.dp))
                    },
                )
        }
        }
        sourcesToList(turn.content, turn.citations).filter { it.kind != "document" }.forEach { MutedText("• ${it.source}") }
    }
}

// Minimal markdown -> styled text for chat answers: bold (**), headings (#), and dash/star
// bullets. Destinations stay literal and inert. ↔ iOS AssistantScreen.swift assistantMarkdown
// ↔ web/src/components/Markdown.tsx (web also suppresses hidden destinations and images).
internal fun assistantMarkdown(src: String): androidx.compose.ui.text.AnnotatedString =
    androidx.compose.ui.text.buildAnnotatedString {
        val lines = src.split("\n")
        lines.forEachIndexed { i, raw ->
            var line = raw
            val heading = Regex("^#{1,6}\\s+").find(line)
            val bold = heading != null
            if (heading != null) line = line.removeRange(heading.range)
            val bullet = Regex("^\\s*[-*]\\s+").find(line)
            if (bullet != null) {
                line = "•  " + line.removeRange(bullet.range)
            }
            if (bold) {
                pushStyle(androidx.compose.ui.text.SpanStyle(fontWeight = FontWeight.Bold))
                appendInline(line)
                pop()
            } else {
                appendInline(line)
            }
            if (i < lines.size - 1) append("\n")
        }
    }

/** Append text, rendering `**bold**` spans inline. */
private fun androidx.compose.ui.text.AnnotatedString.Builder.appendInline(text: String) {
    var idx = 0
    val re = Regex("\\*\\*(.+?)\\*\\*")
    for (m in re.findAll(text)) {
        if (m.range.first > idx) append(text.substring(idx, m.range.first))
        pushStyle(androidx.compose.ui.text.SpanStyle(fontWeight = FontWeight.Bold))
        append(m.groupValues[1])
        pop()
        idx = m.range.last + 1
    }
    if (idx < text.length) append(text.substring(idx))
}
