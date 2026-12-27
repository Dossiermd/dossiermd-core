package com.dossiermd.ui

import com.dossiermd.data.FamilyHistoryEntry
import com.dossiermd.data.MemberDto
import com.dossiermd.data.RecordOut
import com.dossiermd.data.TreeNode
import com.dossiermd.data.TreeResponse
import com.google.gson.Gson
import com.google.gson.JsonElement
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** One subject's family history reads the same on every client. Twin of the "shared vectors" in web
 *  `familyHistory.test.ts` and iOS `FamilyHistoryTwinTests.swift`: family_history_v1.json. */
class FamilyHistoryTwinTest {
    private val gson = Gson()
    private val fixture = JsonParser.parseString(
        requireNotNull(javaClass.classLoader?.getResource("family_history_v1.json")).readText(),
    ).asJsonObject

    private fun JsonObject.text(key: String): String? = get(key)?.takeUnless(JsonElement::isJsonNull)?.asString
    private fun JsonObject.int(key: String): Int? = get(key)?.takeUnless(JsonElement::isJsonNull)?.asInt
    private fun JsonObject.flag(key: String): Boolean = get(key)?.asBoolean == true
    private fun cases(key: String) = fixture.getAsJsonArray(key).map { it.asJsonObject }
    private fun entry(json: JsonObject): FamilyHistoryEntry = gson.fromJson(json, FamilyHistoryEntry::class.java)

    private fun rows(case: JsonObject): List<HereditaryRow> {
        val local = case.getAsJsonArray("local").map { it.asJsonObject }
        val people = local.distinctBy { it.text("relative_id") }
        return hereditaryRows(
            case.getAsJsonArray("shared").map { entry(it.asJsonObject) },
            local.mapIndexed { i, r ->
                RecordOut(
                    "r$i", r.text("relative_id")!!, "condition", title = r.text("title")!!, is_hereditary = true,
                    code_system = r.text("code_system"), code = r.text("code"),
                    inheritance_pattern = r.text("inheritance_pattern"), occurred_on = r.text("occurred_on"),
                    date_precision = r.text("date_precision"), occurred_year = r.int("occurred_year"),
                    onset_age_years = r.int("onset_age_years"), onset_age_precision = r.text("onset_age_precision"),
                )
            },
            people.map { MemberDto(it.text("relative_id")!!, it.text("relative_name")!!) },
            TreeResponse("subject", people.map {
                TreeNode(it.text("relative_id")!!, it.text("relative_name")!!, degree = it.int("degree"), relation = it.text("relation"), relationship_label = "Stored label")
            }),
        )
    }

    @Test fun groupsConditionsOnTheSharedVectors() = cases("condition_groups").forEach { case ->
        val keys = case.getAsJsonArray("keys").map { key ->
            val (title, system, code) = key.asJsonArray.map { if (it.isJsonNull) null else it.asString }
            listOf(conditionKey(title!!, system, code))
        }
        assertEquals(case.text("name"), case.getAsJsonArray("first").map { it.asInt }, conditionGroups(keys))
    }

    /** Merged rows carry several keys: agreeing on one system's code never hides a conflict in another. */
    @Test fun mergedRowsThatDisagreeInOneSystemStayApart() {
        fun item(icd: String) = listOf(conditionKey("Diabetes", "snomed", "1"), conditionKey("Diabetes", "icd10", icd))
        assertEquals(listOf(0, 1, 0), conditionGroups(listOf(item("E10"), item("E11"), item("E10"))))
    }

    /** An uncoded title that fits two codes says nothing about which one a relative has. */
    @Test fun anUncodedTitleNeverPicksOneOfTwoCodesAcrossPeople() {
        fun item(icd: String?) = listOf(conditionKey("Diabetes", icd?.let { "icd10" }, icd))
        val items = listOf(item(null), item("E10"), item("E11"), item(null))
        assertEquals(listOf(0, 1, 2, 0), conditionGroupsAcrossPeople(items))
        assertEquals(listOf(0, 0), conditionGroupsAcrossPeople(items.take(2)))
        // A code from another system is just as unclear, whatever the order.
        val snomed = listOf(conditionKey("Diabetes", "snomed", "73211009"))
        val (e10, e11) = item("E10") to item("E11")
        for (order in listOf(listOf(e10, snomed, e11), listOf(e10, e11, snomed), listOf(snomed, e10, e11)))
            assertEquals(listOf(0, 1, 2), conditionGroupsAcrossPeople(order))
        assertEquals(listOf(0, 0), conditionGroupsAcrossPeople(listOf(e10, snomed)))
        // One code stays on one card, also under a title of its own.
        val retitled = listOf(conditionKey("Sugar disease", "snomed", "73211009"))
        assertEquals(listOf(0, 0, 2, 3), conditionGroupsAcrossPeople(listOf(retitled, snomed, e10, e11)))
        // Two relatives coded in both systems disagree on one; a third with only the shared code joins neither.
        val (ana, tom) = e10 + snomed to e11 + snomed
        for (order in listOf(listOf(ana, snomed, tom), listOf(tom, snomed, ana), listOf(snomed, ana, tom)))
            assertEquals(listOf(0, 1, 2), conditionGroupsAcrossPeople(order))
    }

    @Test fun mergesExposuresOnTheSharedVectors() = cases("merge").forEach { case ->
        val expected = case.getAsJsonArray("rows").map { it.asJsonObject }.map { row ->
            val date = row.getAsJsonObject("date")?.let {
                recordDateLabel(it.text("date_precision"), it.int("occurred_year"), it.text("occurred_on"), it.flag("occurred_on_approximate"))
            }
            listOf(row.text("title"), row.getAsJsonArray("also")?.map { it.asString }.orEmpty(), row.text("who"), row.int("degree"),
                row.text("source"), row.text("pattern"), row.text("body"), date, row.int("onset_age_years"))
        }
        val actual = rows(case).map {
            listOf(it.title, it.alsoRecordedAs, it.who, it.degree, it.source, it.inheritancePattern, it.body, it.date, it.onsetYears)
        }
        assertEquals(case.text("name"), expected, actual)
    }

    @Test fun namesTheOtherTitles() = cases("also_recorded_as").forEach { case ->
        assertEquals(case.text("label"), alsoRecordedAsLabel(case.getAsJsonArray("titles").map { it.asString }))
    }

    @Test fun ordersTheSharedTimeline() {
        val timeline = fixture.getAsJsonObject("timeline")
        assertEquals(
            timeline.getAsJsonArray("order").map { it.asString },
            sortSharedTimeline(timeline.getAsJsonArray("entries").map { entry(it.asJsonObject) }).map { it.shared_id },
        )
    }

    @Test fun namesAShareDateAsAShareDate() = cases("date_labels").forEach { case ->
        val entry = entry(case.getAsJsonObject("entry"))
        assertEquals(case.text("label")?.replace("{shared}", fmtDate(entry.shared_at)), sharedEntryDateLabel(entry))
    }

    @Test fun namesTheRelation() = cases("relation_labels").forEach { case ->
        assertEquals(case.text("label"), sharedRelationLabel(entry(case.getAsJsonObject("entry"))))
    }

    @Test fun aShareDateIsNeverARowsDate() {
        val entry = FamilyHistoryEntry("s", source_member_name = "Maya", relatedness_known = false, record_type = "condition",
            title = "Gout", shared_at = "2024-02-03T10:00:00Z")
        val shared = fmtDate(entry.shared_at)
        assertFalse(entry.toHereditaryRow().rowSubtitle().contains(shared))
        val row = entry.toTimelineRow("You")
        assertEquals(null, row.date)
        assertTrue(row.rowSubtitle(), row.rowSubtitle().contains("Relationship unknown · shared by another family · Date unknown · shared $shared"))
    }

    @Test fun aConditionSharedAboutTheSubjectNamesThem() {
        val row = FamilyHistoryEntry("s", source_member_name = "Me elsewhere", degree = 0, record_type = "condition",
            title = "Gout", occurred_on = "2019-03-12").toTimelineRow("You")
        assertEquals("You · shared by another family · ${fmtDate("2019-03-12")} · Onset age unknown", row.rowSubtitle())
    }
}
