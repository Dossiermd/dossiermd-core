package com.dossiermd.data

import com.dossiermd.data.offline.*
import java.io.IOException
import java.io.InterruptedIOException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import retrofit2.HttpException

/** Client-only read provenance, never part of the wire DTO. Twin: iOS RecordExplanationAccess. */
data class ExplanationRead(val out: ExplanationOut, val savedAt: Long? = null, val isSaved: Boolean = false)
data class ExplanationOpening(val preview: SourcePreviewOut? = null, val saved: ExplanationRead? = null, val comparison: ExplanationRead? = null)

/** Every network call here is bounded: a read with a saved copy behind it
 *  at [OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS], strictly inside the screen's READ bound, so the copy
 *  still answers; the saved-question list at READ; the writes at FORM_WRITE. Nothing is queued: the
 *  create is naturally idempotent (the server returns the in-flight or current artifact for the same
 *  selection) and the saved-question PUT and the DELETE are idempotent, so none carries a key. */
class RecordExplanationAccess(private val api: ApiService, private val vault: OfflineVault?) {
    private val cache = vault?.let { RecordExplanationCache(it) }
    private fun stamp(family: String): OfflineVault.ScopeStamp? = vault?.scopeStamp()?.also {
        if (it.scope != null && it.scope.second != family) throw CancellationException("Vault scope changed")
    }
    // Every touch of the saved copy decrypts, parses, re-seals and fsyncs one envelope: never on the
    // reader's Main dispatcher. NonCancellable, because an eviction DossierMD asked for must not be
    // skipped when the screen that asked goes away meanwhile (it used to run with no suspension point).
    private suspend fun <T> onDisk(work: () -> T): T = withContext(NonCancellable + Dispatchers.IO) { work() }
    private suspend fun check(stamp: OfflineVault.ScopeStamp?) { if (stamp != null) onDisk { vault!!.requireScope(stamp) } }
    private suspend fun revisionOf(stamp: OfflineVault.ScopeStamp?): Long? = stamp?.let { onDisk { cache!!.revision(it) } }
    private suspend fun <T> authorized(stamp: OfflineVault.ScopeStamp?, revision: Long?, action: () -> T): T =
        if (stamp == null) action() else onDisk {
            vault!!.requireScope(stamp)
            if (revision != null) cache!!.withRevision(stamp, revision, action) else action()
        }
    /** One network call, bounded. Its deadline surfaces as a transport failure, as `boundedRead`'s
     *  does, so the saved-copy gate reads it as "could not reach DossierMD" and no caller mistakes it
     *  for a cancellation to swallow. */
    private suspend fun <T> bounded(deadlineMs: Long, call: suspend () -> T): T = try {
        withTimeout(deadlineMs) { call() }
    } catch (timeout: TimeoutCancellationException) {
        currentCoroutineContext().ensureActive()
        throw InterruptedIOException("record explanation request timed out after $deadlineMs ms")
    }
    suspend fun read(family: String, id: String): ExplanationRead {
        val stamp = stamp(family)
        return readCaptured(family, id, stamp, revisionOf(stamp), OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS)
    }

    private suspend fun readCaptured(family: String, id: String, stamp: OfflineVault.ScopeStamp?, revision: Long?, deadlineMs: Long): ExplanationRead {
        authorized(stamp, revision) {}
        val failure: Exception = try {
            val out = bounded(deadlineMs) { api.explanation(family, id) }
            return authorized(stamp, revision) {
                if (stamp != null) cache!!.put(stamp, out)
                ExplanationRead(out)
            }
        } catch (e: HttpException) {
            if (!explanationTransportFailure(e)) {
                if (stamp != null) onDisk { vault!!.requireScope(stamp); if (explanationDenied(e)) cache!!.removeIds(stamp, listOf(id)) }
                throw e
            }
            e
        } catch (e: IOException) {
            if (!explanationTransportFailure(e)) throw e
            e
        }
        check(stamp)
        return authorized(stamp, revision) {
            val saved = stamp?.let { cache!!.get(it, id) } ?: throw failure
            ExplanationRead(saved.out, saved.savedAt, true)
        }
    }
    suspend fun open(family: String, source: SourceRef): ExplanationOpening {
        val stamp = stamp(family)
        val revision = revisionOf(stamp)
        val started = System.nanoTime()
        val failure: Exception = try {
            val preview = bounded(OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS) { api.explanationSource(family, source.kind.name, source.id) }
            return authorized(stamp, revision) { ExplanationOpening(preview) }
        } catch (e: HttpException) {
            if (!explanationTransportFailure(e)) {
                if (stamp != null) onDisk { vault!!.requireScope(stamp); if (explanationDenied(e)) cache!!.removeSource(stamp, source) }
                throw e
            }
            e
        } catch (e: IOException) {
            if (!explanationTransportFailure(e)) throw e
            e
        }
        check(stamp)
        val normal = authorized(stamp, revision) { stamp?.let { cache!!.primary(it, source) } }
        val comparison = if (normal == null) authorized(stamp, revision) { stamp?.let { cache!!.comparison(it, source) } } else null
        val entry = normal ?: comparison ?: throw failure
        // A reachable explicit denial still outranks saved content, including comparisons. The re-read
        // spends only what is left of this attempt's budget: after a discovery that ran to its deadline
        // a fresh one lands past the screen's READ bound, and the saved copy is never shown.
        val left = OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS - (System.nanoTime() - started) / 1_000_000
        val saved = readCaptured(family, entry.out.id, stamp, revision, left)
        return (if (normal != null) ExplanationOpening(saved = saved) else ExplanationOpening(comparison = saved)).also { check(stamp) }
    }
    /** Naturally idempotent (see the class note), never queued; bounded like every form write. */
    suspend fun create(family: String, body: ExplanationCreate): ExplanationOut =
        bounded(OfflinePolicy.FORM_WRITE_DEADLINE_MS) { api.createExplanation(family, body) }
    suspend fun saveQuestions(family: String, id: String, indices: List<Int>): ExplanationRead {
        val stamp = stamp(family)
        val revision = revisionOf(stamp)
        try {
            // The PUT and the read that confirms it share ONE form-write deadline, as iOS's
            // boundedFormWrite around the pair does: a save never waits FORM_WRITE + READ.
            return bounded(OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                val response = api.saveExplanationQuestions(family, id, SavedQuestionsUpdate(indices))
                authorized(stamp, revision) {
                    require(response.id == id)
                    // A null/unreadable response replaces retained content immediately.
                    if (!explanationCacheEligible(response) && stamp != null) cache!!.removeIds(stamp, listOf(id))
                }
                if (response.result == null) return@bounded ExplanationRead(response)
                // A mutation response is not permission to display plaintext; fresh authorized GET.
                // The PUT landed, so a confirming read DossierMD did not answer leaves the save
                // unconfirmed — an InterruptedIOException, as a deadline is — never "couldn't save".
                val confirmed = try { api.explanation(family, id) } catch (e: Exception) {
                    if (e is CancellationException || explanationAnswered(e)) throw e
                    throw InterruptedIOException("saved; the confirming read did not come back").apply { initCause(e) }
                }
                authorized(stamp, revision) {
                    require(confirmed.id == id)
                    if (stamp != null) cache!!.put(stamp, confirmed)
                    ExplanationRead(confirmed)
                }
            }
        } catch (e: HttpException) {
            authorized(stamp, revision) { if (stamp != null && explanationDenied(e)) cache!!.removeIds(stamp, listOf(id)) }
            throw e
        }
    }
    suspend fun savedQuestions(family: String, member: String, cursor: String? = null): SavedQuestionsPage {
        val stamp = stamp(family)
        val revision = revisionOf(stamp)
        try {
            val page = bounded(OfflinePolicy.READ_DEADLINE_MS) { api.savedExplanationQuestions(family, member, cursor) }
            return authorized(stamp, revision) {
                require(page.items.all { out -> explanationCacheEligible(out) && out.result!!.sources.all { it.family_id == family && it.member_id == member } && out.result.saved_question_indices.isNotEmpty() })
                page.items.forEach { if (stamp != null) cache!!.put(stamp, it) }
                page
            }
        } catch (e: HttpException) {
            authorized(stamp, revision) { if (stamp != null && explanationDenied(e)) cache!!.removeIds(stamp, cache.questions(stamp, member).map { it.out.id }) }
            throw e
        }
    }
    suspend fun savedQuestionsOffline(family: String, member: String): List<ExplanationRead> {
        val stamp = stamp(family) ?: return emptyList()
        return onDisk { cache!!.questions(stamp, member).map { ExplanationRead(it.out, it.savedAt, true) } }
    }
    suspend fun savedComparison(family: String, source: SourceRef): ExplanationRead? {
        val stamp = stamp(family) ?: return null
        return onDisk { cache!!.comparison(stamp, source)?.let { ExplanationRead(it.out, it.savedAt, true) } }
    }
    /** Local copy authority when a live source cannot be admitted; no attempted request or denial
     * fallback. Twin: iOS RecordExplanationAccess.savedPrimary's saved-copy path. */
    suspend fun savedPrimary(family: String, source: SourceRef): ExplanationRead? {
        val stamp = stamp(family) ?: return null
        val revision = revisionOf(stamp)
        return authorized(stamp, revision) { cache!!.primary(stamp, source)?.let { ExplanationRead(it.out, it.savedAt, true) } }
    }
    suspend fun delete(family: String, id: String) {
        val stamp = stamp(family)
        try { bounded(OfflinePolicy.FORM_WRITE_DEADLINE_MS) { api.deleteExplanation(family, id) } }
        // Already gone, as after a first delete whose answer was lost: that is what was asked for.
        catch (e: HttpException) { if (e.code() != 404 || !explanationAnswered(e)) throw e }
        authorized(stamp, null) { if (stamp != null) cache!!.removeIds(stamp, listOf(id)) }
    }
    suspend fun revalidate() {
        val stamp = vault?.scopeStamp() ?: return
        val family = stamp.scope?.second ?: return
        val requested = onDisk { cache!!.allIds(stamp) }
        for (ids in requested.chunked(100)) {
            val revision = onDisk { cache!!.revision(stamp) }
            try {
                val statuses = api.explanationCacheStatus(family, ids)
                authorized(stamp, revision) { cache!!.reconcile(stamp, ids, statuses) }
            } catch (e: HttpException) {
                authorized(stamp, revision) {
                    if (explanationDenied(e)) cache!!.removeIds(stamp, requested)
                }
                throw e
            }
        }
    }
}

/** The ONE gate for answering from a saved copy: DossierMD could not be asked
 *  ([OfflinePolicy.isUnreachable] — a transport failure or a deadline, any 5xx, an appliance's
 *  non-JSON 401/403). Gson's truncated/malformed-body failures are also IOExceptions, and a bare
 *  EOFException even counts as a transport failure there — but they are answers we could not read,
 *  not permission to display an unchecked saved clinical result. Twin: iOS
 *  `explanationTransportFailure`. */
fun explanationTransportFailure(e: Throwable): Boolean =
    e !is java.io.EOFException && e !is com.google.gson.stream.MalformedJsonException && OfflinePolicy.isUnreachable(e)

/** DossierMD itself answered: an HTTP error in JSON, as all of its answers are (the content-type rule of
 *  [OfflinePolicy.isApiRejection]), and not [OfflinePolicy.isUnreachable]. A 404 must also be the
 *  explanation routes' own `source_not_found`: any other means the route is missing, for example on a
 *  server rolled back to an older version, and says nothing about the record. A cancellation, an
 *  unreachable server, a proxy's HTML page and an unreadable answer are failed reads. Twin: iOS `explanationAnswered`. */
fun explanationAnswered(e: Throwable): Boolean {
    val response = (e as? HttpException)?.response() ?: return false
    val contentType = response.raw().header("Content-Type") ?: response.errorBody()?.contentType()?.toString() ?: return false
    return contentType.contains("json", ignoreCase = true) && !OfflinePolicy.isUnreachable(e) &&
        (e.code() != 404 || explanationErrorCode(e) == "source_not_found")
}

private fun explanationErrorCode(e: HttpException): String? =
    peekErrorDetail(e)?.takeIf { it.isJsonPrimitive }?.asString

/** DossierMD's own denial ([explanationAnswered]): this person may no longer read the record or the
 *  explanation. Only this evicts a saved copy, drops a related record or withdraws what the reader
 *  shows; any other failure keeps them. Twin: iOS `explanationDenied`. */
fun explanationDenied(e: Throwable): Boolean = e is HttpException && explanationAnswered(e) &&
    (e.code() in listOf(401, 403, 404) || (e.code() == 422 && explanationErrorCode(e) == "excluded_from_processing"))

fun explanationPollInterval(state: ExplanationOutState, elapsedMs: Long, visible: Boolean, online: Boolean): Long? =
    if (!visible || !online || state !in listOf(ExplanationOutState.queued, ExplanationOutState.working)) null
    else if (elapsedMs >= 30000) 10000 else 2000

fun explanationReasonCopy(reason: ExplanationReason?): String = when (reason) {
    ExplanationReason.excluded_from_processing -> "This source is marked private and cannot be processed."
    ExplanationReason.no_readable_text -> "No readable text is available for this source."
    ExplanationReason.selection_required -> "Choose at least one readable passage from the primary record."
    ExplanationReason.source_changed -> "The source changed after this explanation was saved."
    ExplanationReason.provider_unavailable -> "This saved explanation is temporarily unavailable. You can reread it or view basic details."
    ExplanationReason.invalid_model_output -> "The explanation could not be completed safely."
    ExplanationReason.model_context_limit -> "The selected content is too long. Choose fewer passages and try again."
    ExplanationReason.cancelled -> "The explanation was cancelled because the source or access changed."
    null -> "This explanation is unavailable."
}
const val SAVED_EXPLANATION_BANNER = "Saved explanation — current record not checked while offline"

/** Only producer-known complete selected objects are parsed. Never consult canonical. */
fun selectedExplanationFacts(kind: SourceKind, block: EvidenceBlock): List<Pair<String, String>> {
    val path = block.field_path.orEmpty()
    val key = path.split('/').getOrNull(1).orEmpty()
    val structured = (kind == SourceKind.record && path == "/details") ||
        (kind == SourceKind.lab_panel && Regex("/results/[0-9]+").matches(path)) ||
        (kind == SourceKind.supplement && (path == "/nutrients" || Regex("/spans/[0-9]+").matches(path)))
    if (structured && block.text.startsWith("$key: ")) {
        val obj = runCatching { strictExplanationJson(block.text.removePrefix("$key: ")).takeIf { it.isJsonObject }?.asJsonObject }.getOrNull()
        if (obj != null) return obj.entrySet().filter { com.dossiermd.ui.showExplanationField(it.key) }.map { (name, value) ->
            com.dossiermd.ui.explanationFieldLabel(name) to (if (name == "source" && value.isJsonPrimitive && value.asJsonPrimitive.isString) com.dossiermd.ui.explanationSourceValue(value.asString) else com.dossiermd.ui.explanationValue(value))
        }
    }
    val text = if (kind != SourceKind.document && key.isNotEmpty()) block.text.removePrefix("$key: ") else block.text
    return if (kind != SourceKind.document && !com.dossiermd.ui.showExplanationField(key)) emptyList() else listOf((if (kind == SourceKind.document) block.label else com.dossiermd.ui.explanationFieldLabel(key.ifEmpty { block.label })) to (if (kind != SourceKind.document && key == "source") com.dossiermd.ui.explanationSourceValue(text) else text))
}

// Twins: iOS explanationCoverage and web coverageMessages; selection is not extraction loss.
fun explanationCoverage(coverage: SourceCoverage, kind: SourceKind): String = buildList {
    val document = kind == SourceKind.document
    val selected = coverage.scope == SourceCoverageScope.selected_passages
    if (selected) add(if (document) "Selected passages only" else "Selected fields only")
    if (!document) {
        if (!selected || coverage.completeness == SourceCoverageCompleteness.unknown) add(when (coverage.completeness) {
            SourceCoverageCompleteness.complete -> "Complete structured record"
            SourceCoverageCompleteness.partial -> "Only part of this source was available."
            SourceCoverageCompleteness.unknown -> "The completeness of this saved source is unknown."
        })
    } else {
        if (!selected) add(when (coverage.completeness) {
            SourceCoverageCompleteness.complete -> "Complete extraction"
            SourceCoverageCompleteness.partial -> "Partial extraction"
            SourceCoverageCompleteness.unknown -> "Extraction coverage unknown"
        }) else if (coverage.completeness == SourceCoverageCompleteness.unknown) add("Extraction coverage unknown")
        if (coverage.pages_read != null && coverage.pages_total != null) add("${coverage.pages_read} of ${coverage.pages_total} pages read")
        else { coverage.pages_read?.let { add("$it pages read") }; coverage.pages_total?.let { add("$it pages total") } }
        coverage.method?.let { add("Method: $it") }
    }
    if (coverage.text_truncated) add(if (document) "Extracted text was truncated" else "Source text was truncated")
    addAll(coverage.warnings)
}.joinToString(" · ")

// Twin: iOS explanationSectionLabel; web RecordExplanationSurface section headings.
fun explanationSectionLabel(section: ExplanationStatementSection): String = when (section) {
    ExplanationStatementSection.summary -> "What this record says"
    ExplanationStatementSection.uncertainty -> "What remains unclear"
    ExplanationStatementSection.next_steps -> "Plan recorded in this record"
    ExplanationStatementSection.questions -> "Questions to take to an appointment"
    ExplanationStatementSection.connections -> "Related-source connections"
}

// Twins: iOS explanationWithinBudget; web RecordExplanationPanel. Python len counts code points.
fun explanationWithinBudget(blocks: List<EvidenceBlock>): Boolean =
    blocks.size <= 256 && blocks.sumOf { it.text.codePointCount(0, it.text.length) } <= 24000

fun explanationLinkedSources(primary: SourceRef, documents: List<DocumentOut>): Set<SourceRef> = when (primary.kind) {
    SourceKind.record -> documents.filter { primary.id in it.linked_record_ids }.map { SourceRef(it.id, SourceKind.document) }.toSet()
    SourceKind.document -> documents.firstOrNull { it.id == primary.id }?.linked_record_ids?.map { SourceRef(it, SourceKind.record) }?.toSet() ?: emptySet()
    else -> emptySet()
}
