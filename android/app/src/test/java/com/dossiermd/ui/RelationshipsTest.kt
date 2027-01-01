package com.dossiermd.ui

import com.google.gson.Gson
import com.google.gson.JsonElement
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Relationship choice/copy twins, read from the ONE fixture shared with web
 *  `relationships.test.ts` and iOS `RelationshipsTests.swift`: tests/fixtures/family_relationships_v1.json.
 *  Expected values come from the fixture, never from the production mapper. */
class RelationshipsTest {
    private val fixture: JsonObject = JsonParser.parseString(
        requireNotNull(javaClass.classLoader?.getResource("family_relationships_v1.json")) {
            "family_relationships_v1.json is missing from the test resources"
        }.readText(),
    ).asJsonObject

    private fun JsonObject.str(key: String): String? = get(key)?.takeUnless(JsonElement::isJsonNull)?.asString
    private fun JsonObject.bool(key: String): Boolean? = get(key)?.takeUnless(JsonElement::isJsonNull)?.asBoolean

    @Test fun `fixture version and copy match`() {
        assertEquals(1, fixture["version"].asInt)
        assertEquals(fixture.str("unselected"), UNSELECTED_RELATIONSHIP)
        assertEquals(fixture.str("no_edge"), NO_RELATIONSHIP)
        val copy = fixture["copy"].asJsonObject
        assertEquals(copy.str("placeholder"), RELATIONSHIP_PLACEHOLDER)
        assertEquals(copy.str("anchor_placeholder"), RELATIONSHIP_ANCHOR_PLACEHOLDER)
        assertEquals(copy.str("no_edge_label"), NO_RELATIONSHIP_LABEL)
        assertEquals(copy.str("empty_name"), RELATIONSHIP_EMPTY_NAME)
    }

    @Test fun `the twelve choices are ordered with their edge and sex`() {
        val choices = fixture["choices"].asJsonArray.map { it.asJsonObject }
        assertEquals(choices.map { it.str("label") }, RELATION_OPTIONS.map { it.label })
        choices.zip(RELATION_OPTIONS).forEach { (expected, option) ->
            assertEquals(expected.toString(), expected.str("relation_type"), option.relation)
            assertEquals(expected.toString(), expected.bool("new_is_parent"), option.newIsParent)
            assertEquals(expected.toString(), expected.str("sex"), option.sex)
        }
    }

    @Test fun `payloads match the hand-written vectors`() {
        val gson = Gson()
        for (case in fixture["payloads"].asJsonArray.map { it.asJsonObject }) {
            val payload = memberRelationship(
                case.str("choice")!!, case.str("target")!!,
                shareParents = case.bool("share_parents")!!, biological = case.bool("biological")!!,
            )
            assertEquals(case.toString(), case["expected"].asJsonObject, gson.toJsonTree(payload))
        }
    }

    @Test fun `no edge and unselected build no relationship`() {
        assertNull(memberRelationship(NO_RELATIONSHIP, "alex", shareParents = true, biological = true))
        assertNull(memberRelationship(UNSELECTED_RELATIONSHIP, "alex", shareParents = true, biological = true))
        assertNull(memberRelationship("Cousin", "alex", shareParents = true, biological = true))
    }

    /** Twins: web relationships.test.ts `sharedParentLinks`, iOS RelationshipsTests.swift. */
    @Test fun `shared parent links are listed for the second person first`() {
        fun edge(id: String, from: String, to: String, type: String, biological: Boolean = true) =
            com.dossiermd.data.RelationshipOut(id, from, to, type, biological = biological)
        val rels = listOf(
            edge("s", "alex", "sam", "sibling"),
            edge("x1", "jo", "alex", "partner"), edge("x2", "jo", "sam", "partner"),
            edge("p1", "mum", "alex", "parent"), edge("p2", "dad", "alex", "parent"),
            edge("p3", "mum", "sam", "parent", biological = false),
            edge("p5", "mum", "robin", "parent"),
        )
        // Dad is only Alex's parent, so his link is not what keeps them related.
        assertEquals(listOf("p3", "p1"), sharedParentLinks(rels, "alex", "sam").map { it.id })
        val both = rels + edge("p4", "dad", "sam", "parent")
        assertEquals(listOf("p3", "p4", "p1", "p2"), sharedParentLinks(both, "alex", "sam").map { it.id })
        assertEquals(listOf("p1", "p2", "p3", "p4"), sharedParentLinks(both, "sam", "alex").map { it.id })
    }

    @Test fun `previews use possessive copy`() {
        for (case in fixture["previews"].asJsonArray.map { it.asJsonObject }) {
            assertEquals(case.toString(), case.str("expected"),
                relationshipPreview(case.str("name")!!, case.str("term")!!, case.str("anchor")!!, case.bool("anchor_is_you")!!))
        }
        assertEquals("Tom will be added as your father", relationshipPreview("Tom", "Father", "Alex", true))
        assertEquals("Tom will be added as Alex's father", relationshipPreview("Tom", "Father", "Alex", false))
    }

    @Test fun `a choice is ready only when intentional and anchored in the roster`() {
        for (case in fixture["ready"].asJsonArray.map { it.asJsonObject }) {
            assertEquals(case.toString(), case.bool("expected"), relationshipChoiceReady(
                case.str("choice")!!, case.str("anchor")!!, case["members"].asJsonArray.map { it.asString }))
        }
    }

    /** Review: with several people, no caller anchor means an EMPTY anchor (a deliberate choice,
     *  never self or the first member); a caller-supplied anchor is kept only when it is in the roster. */
    @Test fun `the anchor defaults to empty with several people and honours only a validated caller anchor`() {
        assertEquals(UNSELECTED_RELATIONSHIP, initialRelationshipAnchor(null, listOf("self", "alex")))
        assertEquals(UNSELECTED_RELATIONSHIP, initialRelationshipAnchor("foreign", listOf("self", "alex")))
        assertEquals("alex", initialRelationshipAnchor("alex", listOf("self", "alex")))
        assertEquals(false, relationshipChoiceReady("Father", initialRelationshipAnchor(null, listOf("self", "alex")), listOf("self", "alex")))
        assertEquals(true, relationshipChoiceReady(NO_RELATIONSHIP, initialRelationshipAnchor(null, listOf("self")), listOf("self")))
    }

    @Test fun `the only person there is starts as the anchor`() {
        assertEquals("self", initialRelationshipAnchor(null, listOf("self")))
        assertEquals("self", initialRelationshipAnchor("foreign", listOf("self")))
        assertEquals(UNSELECTED_RELATIONSHIP, initialRelationshipAnchor(null, emptyList()))
    }
}
