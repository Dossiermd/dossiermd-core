package com.dossiermd.ui

import com.dossiermd.data.ConnectedTreeResponse
import com.dossiermd.data.FamilyHistoryEntry
import com.dossiermd.data.RecordOut
import com.dossiermd.data.TreeResponse

/** Names, kinship and biological degree never participate in clinical provenance matching. */
internal data class TreePersonIdentity(val familyId: String, val memberId: String)
internal data class TreeAnnotationNode(val id: String, val identities: Set<TreePersonIdentity>)
internal data class TreeAnnotationProjection(val counts: Map<String, Int>, val unassigned: Int) {
    val assigned: Int get() = counts.values.sum()
}

internal fun localAnnotationNodes(familyId: String, tree: TreeResponse?, connected: ConnectedTreeResponse?): List<TreeAnnotationNode> =
    tree?.nodes.orEmpty().map { node ->
        val own = TreePersonIdentity(familyId, node.id)
        val matches = connected?.nodes.orEmpty().filter { n -> n.representations.any { it.family_id == familyId && it.member_id == node.id } }
        val aliases = matches.singleOrNull()?.representations.orEmpty().map { TreePersonIdentity(it.family_id, it.member_id) }
        TreeAnnotationNode(node.id, (aliases + own).toSet())
    }

internal fun connectedAnnotationNodes(tree: ConnectedTreeResponse?): List<TreeAnnotationNode> =
    tree?.nodes.orEmpty().map { n -> TreeAnnotationNode(n.logical_id, n.representations.map { TreePersonIdentity(it.family_id, it.member_id) }.toSet()) }

/** A flag is one condition (ui/ConditionIdentity.kt: its code, else its title) on one explicitly identified logical person.
 * Different source records of that same condition do not inflate the count. An unidentified
 * shared record stays separate by shared_id; no title/name match ever assigns it to a person.
 * These are recorded facts, including a partner's own history, not inferred familial risk. */
internal fun treeAnnotations(familyId: String, nodes: List<TreeAnnotationNode>, records: List<RecordOut>, history: List<FamilyHistoryEntry>): TreeAnnotationProjection {
    val candidates = nodes.flatMap { node -> node.identities.map { it to node.id } }.groupBy({ it.first }, { it.second })
    val targets = candidates.mapNotNull { (identity, ids) -> ids.distinct().singleOrNull()?.let { identity to it } }.toMap()
    val conditions = linkedMapOf<String, MutableList<ConditionKey>>()
    fun add(identity: TreePersonIdentity?, recordKey: String, condition: ConditionKey) {
        val target = identity?.let(targets::get)
        val key = if (target != null) "node:$target" else identity?.let { "unassigned:${it.familyId}/${it.memberId}" } ?: "unassigned:$recordKey"
        conditions.getOrPut(key) { mutableListOf() } += condition
    }
    records.filter { it.is_hereditary }.forEach { add(TreePersonIdentity(familyId, it.member_id), "record:${it.id}", conditionKey(it.title, it.code_system, it.code)) }
    history.forEach { share ->
        val identity = if (!share.owner_family_id.isNullOrBlank() && !share.source_member_id.isNullOrBlank()) TreePersonIdentity(share.owner_family_id, share.source_member_id) else null
        add(identity, "share:${share.shared_id}", conditionKey(share.title, null, null))
    }
    val flags = conditions.mapValues { (_, keys) -> conditionGroups(keys.map(::listOf)).distinct().size }
    return TreeAnnotationProjection(nodes.associate { n -> n.id to (flags["node:${n.id}"] ?: 0) }, flags.filterKeys { it.startsWith("unassigned:") }.values.sum())
}
