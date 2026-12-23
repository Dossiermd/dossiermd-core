package com.dossiermd.ui

import com.dossiermd.data.*
import org.junit.Assert.*
import org.junit.Test

class TreeAnnotationsTest {
    private fun record(id: String, person: String, title: String = "Hypertension", hereditary: Boolean = true) = RecordOut(id, person, "condition", title = title, is_hereditary = hereditary)
    private fun share(id: String, family: String?, person: String?, title: String = "Hypertension") = FamilyHistoryEntry(id, owner_family_id = family, source_member_id = person, source_member_name = "Alex", record_type = "condition", title = title)
    @Test fun duplicateDisplayNamesNeverTransferAFlag() {
        val tree = TreeResponse("one", listOf(TreeNode("one", "Alex"), TreeNode("two", "Alex")))
        val projection = treeAnnotations("home", localAnnotationNodes("home", tree, null), listOf(record("r", "one")), listOf(share("s", "elsewhere", "two")))
        assertEquals(mapOf("one" to 1, "two" to 0), projection.counts)
        assertEquals(1, projection.unassigned)
    }
    @Test fun confirmedRepresentationsDeduplicateTheSameConditionAcrossFamilies() {
        val connected = ConnectedTreeResponse("person", nodes = listOf(ConnectedTreeNode("person", "Alex", representations = listOf(TreeRepresentation("home", "one"), TreeRepresentation("other", "remote")))))
        val tree = TreeResponse("one", listOf(TreeNode("one", "Alex")))
        val records = listOf(record("r", "one"), record("duplicate", "one", "  HYPERTENSION  "))
        val history = listOf(share("s", "other", "remote"))
        val local = treeAnnotations("home", localAnnotationNodes("home", tree, connected), records, history)
        val merged = treeAnnotations("home", connectedAnnotationNodes(connected), records, history)
        assertEquals(1, local.assigned); assertEquals(1, merged.assigned)
        assertEquals(0, local.unassigned); assertEquals(0, merged.unassigned)
    }
    @Test fun oneCodeUnderTwoTitlesIsOneFlag() {
        val tree = TreeResponse("one", listOf(TreeNode("one", "Alex")))
        val coded = listOf(record("a", "one", "Breast cancer"), record("b", "one", "Breast cancer (BRCA2 positive)"))
            .map { it.copy(code_system = "icd10", code = "C50") }
        val projection = treeAnnotations("home", localAnnotationNodes("home", tree, null), coded + record("c", "one", "Gout"), emptyList())
        assertEquals(mapOf("one" to 2), projection.counts)
    }
    @Test fun selfAndNonBloodPartnerKeepOwnRecordedFlagsWithoutRiskInference() {
        val tree = TreeResponse("self", listOf(TreeNode("self", "You", degree = 0), TreeNode("partner", "Partner", relation = "Partner", degree = null)))
        val projection = treeAnnotations("home", localAnnotationNodes("home", tree, null), listOf(record("self-r", "self"), record("partner-r", "partner", "Asthma"), record("not-hereditary", "partner", hereditary = false)), emptyList())
        assertEquals(mapOf("self" to 1, "partner" to 1), projection.counts)
    }
    @Test fun incompleteAndAmbiguousIdentityStaysUnassigned() {
        val identity = TreePersonIdentity("other", "remote")
        val nodes = listOf(TreeAnnotationNode("one", setOf(identity)), TreeAnnotationNode("two", setOf(identity)))
        val projection = treeAnnotations("home", nodes, emptyList(), listOf(share("ambiguous", "other", "remote"), share("missing", null, null), share("missing", null, null)))
        assertEquals(0, projection.assigned)
        assertEquals(2, projection.unassigned)
    }
}
