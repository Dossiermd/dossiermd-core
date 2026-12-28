package com.dossiermd.data.offline

import com.dossiermd.data.*
import com.dossiermd.data.AppGson

/** Validate typed objects too: Kotlin copy() bypasses every JSON adapter. */
fun validExplanationResult(result: ExplanationResult): Boolean = runCatching {
    require(result.schema_version == 1 && result.sources.size in 1..6)
    val primary = result.sources.first()
    requireNotNull(result.mode)
    requireNotNull(result.references)
    require(result.sources.map { it.source }.distinct().size == result.sources.size)
    val blocks = result.sources.flatMap { it.blocks }
    require(blocks.isNotEmpty() && explanationWithinBudget(blocks) && blocks.map { it.id }.distinct().size == blocks.size)
    require(result.sources.all { source ->
        source.family_id == primary.family_id && source.member_id == primary.member_id && source.source.kind in SourceKind.entries &&
            source.coverage.completeness in SourceCoverageCompleteness.entries && source.coverage.scope in SourceCoverageScope.entries && source.blocks.isNotEmpty() && source.blocks.all { it.source == source.source }
    })
    val byId = blocks.associateBy { it.id }
    require(result.statements.size <= 22 && result.statements.all { statement ->
        statement.section in ExplanationStatementSection.entries && statement.evidence_ids.distinct().size == statement.evidence_ids.size && statement.evidence_ids.all { it in byId } &&
            (statement.section != ExplanationStatementSection.connections || statement.evidence_ids.map { byId[it]!!.source }.distinct().size >= 2)
    })
    require(result.terms.all { term -> term.evidence_ids.all { it in byId } && result.references.any { it.id == term.reference_id } })
    val saved = result.saved_question_indices
    require(saved.size <= 3 && saved.distinct().size == saved.size && saved.all { it in 0..21 && result.statements.getOrNull(it)?.section == ExplanationStatementSection.questions })
    require(saved.isEmpty() || result.mode == ExplanationResultMode.explanation)
    result.comparison?.let { comparison ->
        require(result.mode == ExplanationResultMode.basic && result.statements.isEmpty() && comparison.method == RecordComparisonMethod.literal_fields_v1)
        require(comparison.items.isNotEmpty() && comparison.items.size <= blocks.size)
        require(recordComparisonMatches(result.sources, comparison))
    }
    true
}.getOrDefault(false)

fun explanationCacheEligible(out: ExplanationOut): Boolean = out.result != null &&
    out.state in setOf(ExplanationOutState.ready, ExplanationOutState.basic, ExplanationOutState.historical) && validExplanationResult(out.result)

/** The saved copies changed while a call was in flight, so its answer is stale. Not a revocation, which
 *  announces itself through [OfflineVault.explanationAuthorizationChanged]: the same call may be made again. */
class ExplanationFenceMoved : kotlinx.coroutines.CancellationException("Saved explanation authorization changed")

/** One encrypted envelope; all reads/mutations share the vault lifecycle's monitor. */
class RecordExplanationCache(private val vault: OfflineVault) {
    data class Entry(val out: ExplanationOut, val savedAt: Long)
    data class Envelope(val version: Int = 1, var revision: Long = 0, val entriesById: MutableMap<String, Entry> = linkedMapOf(), val sourceIndex: MutableMap<String, MutableList<String>> = linkedMapOf())
    private val gson = AppGson
    private fun load(stamp: OfflineVault.ScopeStamp): Envelope {
        vault.requireScope(stamp)
        val scope = stamp.scope ?: return Envelope()
        return vault.read(scope.first, scope.second, VaultDatasets.RECORD_EXPLANATIONS)?.let {
            runCatching { gson.fromJson(it.first, Envelope::class.java) }.getOrNull()
        }?.takeIf { it.version == 1 }?.also { envelope -> envelope.entriesById.entries.removeAll { !explanationCacheEligible(it.value.out) } } ?: Envelope()
    }
    private fun save(stamp: OfflineVault.ScopeStamp, envelope: Envelope) {
        vault.requireScope(stamp)
        val scope = stamp.scope ?: return
        envelope.sourceIndex.clear()
        envelope.entriesById.forEach { (id, entry) -> entry.out.result?.sources?.forEach {
            envelope.sourceIndex.getOrPut("${it.source.kind}:${it.source.id}") { mutableListOf() }.add(id)
        } }
        vault.write(scope.first, scope.second, VaultDatasets.RECORD_EXPLANATIONS, gson.toJson(envelope))
    }
    fun revision(stamp: OfflineVault.ScopeStamp): Long = synchronized(vault) { load(stamp).revision }
    fun <T> withRevision(stamp: OfflineVault.ScopeStamp, revision: Long, action: () -> T): T = synchronized(vault) {
        if (load(stamp).revision != revision) throw ExplanationFenceMoved()
        action()
    }
    fun get(stamp: OfflineVault.ScopeStamp, id: String): Entry? = synchronized(vault) { load(stamp).entriesById[id] }
    fun primary(stamp: OfflineVault.ScopeStamp, source: SourceRef): Entry? = synchronized(vault) {
        load(stamp).entriesById.values.filter { it.out.result?.comparison == null && it.out.result?.sources?.firstOrNull()?.source == source }.maxByOrNull { it.savedAt }
    }
    fun comparison(stamp: OfflineVault.ScopeStamp, source: SourceRef): Entry? = synchronized(vault) {
        load(stamp).entriesById.values.filter { it.out.result?.comparison != null && it.out.result.sources.firstOrNull()?.source == source }.maxByOrNull { it.savedAt }
    }
    fun questions(stamp: OfflineVault.ScopeStamp, member: String): List<Entry> = synchronized(vault) {
        load(stamp).entriesById.values.filter { it.out.result?.sources?.firstOrNull()?.member_id == member && it.out.result.saved_question_indices.isNotEmpty() }.sortedByDescending { it.savedAt }
    }
    fun allIds(stamp: OfflineVault.ScopeStamp): List<String> = synchronized(vault) { load(stamp).entriesById.keys.toList() }
    fun put(stamp: OfflineVault.ScopeStamp, out: ExplanationOut) = synchronized(vault) {
        val envelope = load(stamp)
        if (explanationCacheEligible(out)) envelope.entriesById[out.id] = Entry(out, System.currentTimeMillis())
        // Only an eviction moves the revision fence. Reading a queued or failed artifact that was never
        // saved evicts nothing, and bumping on it (every 2 s poll tick while one generates) cancelled a
        // concurrent read DossierMD had answered. Twin: iOS RecordExplanationCache.put.
        else if (envelope.entriesById.remove(out.id) != null) envelope.revision++
        save(stamp, envelope)
    }
    fun removeIds(stamp: OfflineVault.ScopeStamp, ids: Collection<String>) = synchronized(vault) {
        val envelope = load(stamp); if (ids.isNotEmpty()) envelope.revision++; ids.forEach { envelope.entriesById.remove(it) }; save(stamp, envelope); if (ids.isNotEmpty()) vault.explanationAuthorizationChanged()
    }
    fun removeSource(stamp: OfflineVault.ScopeStamp, source: SourceRef) = synchronized(vault) {
        val envelope = load(stamp)
        envelope.revision++
        envelope.sourceIndex["${source.kind}:${source.id}"]?.forEach { envelope.entriesById.remove(it) }
        save(stamp, envelope)
        vault.explanationAuthorizationChanged()
    }
    /** Everything goes, and an answer on the wire can't come back: the revision outlives the entries.
     *  An envelope that can't be written is deleted instead. TWIN: iOS RecordExplanationCache.forgetAll. */
    fun forgetAll(userId: String, familyId: String) = synchronized(vault) {
        val stamp = vault.scopeStamp()
        if (stamp.scope != (userId to familyId)) return@synchronized
        runCatching { save(stamp, Envelope(revision = load(stamp).revision + 1)) }
            .onFailure { runCatching { vault.remove(userId, familyId, VaultDatasets.RECORD_EXPLANATIONS) } }
        vault.explanationAuthorizationChanged()
    }
    fun reconcile(stamp: OfflineVault.ScopeStamp, requested: List<String>, statuses: List<CacheStatusOut>) {
        val usable = statuses.filter { it.status == CacheStatusOutStatus.usable }.map { it.id }.toSet()
        removeIds(stamp, requested.filter { it !in usable })
    }
}
