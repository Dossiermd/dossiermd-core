package com.dossiermd.ui

import com.dossiermd.data.CollectionOut
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.RecordOut
import org.junit.Assert.assertEquals
import org.junit.Test

/** Twin of web documentLinks.test.ts ↔ iOS DocumentLinksTests.swift — same vectors. */
class DocumentLinksTest {
    private val names = mapOf("alex" to "Alex Morgan", "sam" to "Sam Morgan")
    private fun rec(id: String, member: String, title: String, on: String? = null, type: String = "condition") =
        RecordOut(id = id, member_id = member, record_type = type, title = title, occurred_on = on)
    private fun doc(id: String, collection: String?) = DocumentOut(
        id = id, member_id = "alex", collection_id = collection, filename = "$id.pdf",
        content_type = "application/pdf", document_type = "letter",
    )
    private fun study(id: String) = CollectionOut(id = id, member_id = "alex", name = id, document_type = "imaging")

    @Test fun onlyAWholeReadDropsAPickedCondition() {
        val picked = setOf("condition-1")
        assertEquals(picked, keptConditionSelection(picked, null, emptyList()))
        assertEquals(picked, keptConditionSelection(picked, Result.failure(java.io.IOException()), emptyList()))
        assertEquals(picked, keptConditionSelection(picked, Result.success(RecordsRead(emptyList(), complete = true, live = false)), emptyList()))
        assertEquals(emptySet<String>(), keptConditionSelection(picked, Result.success(RecordsRead(emptyList(), complete = true)), emptyList()))
    }

    @Test fun scopesIdsAndLabelsIdenticalConditionsWithoutTitlesAsIdentity() {
        val records = listOf(
            rec("11111111-0000", "alex", "Essential hypertension"),
            rec("22222222-0000", "sam", "Essential hypertension"),
            rec("33333333-0000", "alex", "Questions", type = "note"),
        )
        assertEquals(
            listOf(
                ConditionOption("11111111-0000", "Essential hypertension · Alex Morgan"),
                ConditionOption("22222222-0000", "Essential hypertension · Sam Morgan"),
            ),
            documentConditionOptions(records, names, null),
        )
        val sam = documentConditionOptions(records, names, "sam")
        assertEquals(listOf(ConditionOption("22222222-0000", "Essential hypertension")), sam)
        assertEquals(emptySet<String>(), validConditionSelection(setOf("11111111-0000"), sam))
        assertEquals(
            listOf("loose"),
            visibleRecordDocuments(listOf(doc("slice", "study"), doc("loose", null)), listOf(study("study"))).map { it.id },
        )
    }

    @Test fun datesSamePersonRepeatsThenAddsStableIdSuffixes() {
        val records = listOf(
            rec("aaaaaaaa-1111-0000", "alex", "Asthma", "2020-04-03"),
            rec("bbbbbbbb-2222-0000", "alex", " asthma ", null),
            rec("cccccccc-3333-0000", "alex", "Asthma", "2021-05-06"),
            rec("dddddddd-4444-0000", "alex", "Migraine"),
            rec("dddddddd-5555-0000", "alex", "Migraine"),
            rec("eeeeeeee-6666-0000", "alex", "Eczema"),
        )
        val options = documentConditionOptions(records, names, "alex")
        assertEquals(
            listOf(
                ConditionOption("aaaaaaaa-1111-0000", "Asthma · ${fmtDate("2020-04-03")}"),
                ConditionOption("bbbbbbbb-2222-0000", "asthma · Date unknown"),
                ConditionOption("cccccccc-3333-0000", "Asthma · ${fmtDate("2021-05-06")}"),
                ConditionOption("dddddddd-4444-0000", "Migraine · Date unknown · dddddddd-444"),
                ConditionOption("dddddddd-5555-0000", "Migraine · Date unknown · dddddddd-555"),
                ConditionOption("eeeeeeee-6666-0000", "Eczema"),
            ),
            options,
        )
        val reversed = documentConditionOptions(records.reversed(), names, "alex")
        assertEquals(options.associate { it.id to it.label }, reversed.associate { it.id to it.label })
        assertEquals(records.reversed().map { it.id }, reversed.map { it.id })
    }

    @Test fun disambiguatesTwoPeopleWithTheSameNameById() {
        val options = documentConditionOptions(
            listOf(rec("12345678-aaaa", "m1", "Asthma"), rec("87654321-bbbb", "m2", "Asthma")),
            mapOf("m1" to "Alex Morgan", "m2" to "Alex Morgan"),
            null,
        )
        assertEquals(
            listOf("Asthma · Alex Morgan · 12345678", "Asthma · Alex Morgan · 87654321"),
            options.map { it.label },
        )
    }

    @Test fun neverNamesAnotherPersonAndLabelsDatesHonestly() {
        assertEquals(
            listOf(ConditionOption("r1", "Asthma · Unknown person")),
            documentConditionOptions(listOf(rec("r1", "ghost", "Asthma")), names, null),
        )
        assertEquals("Date unknown", conditionDateLabel(null, false))
        assertEquals("~${fmtDate("2020-04-03")}", conditionDateLabel("2020-04-03", true))
        assertEquals(
            listOf("slice", "loose"),
            visibleRecordDocuments(listOf(doc("slice", "other-study"), doc("loose", null)), listOf(study("study"))).map { it.id },
        )
    }

    // Repeated conditions label year-only and unknown dates canonically, never blank or 1 January.
    @Test fun repeatedConditionsUseTheCanonicalRecordDate() {
        val options = documentConditionOptions(listOf(
            rec("r1", "alex", "Asthma").copy(date_precision = "year", occurred_year = 2015, occurred_on_approximate = true),
            rec("r2", "alex", "Asthma").copy(date_precision = "unknown"),
            rec("r3", "alex", "Asthma", on = "2020-04-03"),
        ), names, "alex")
        assertEquals(listOf("Asthma · Around 2015", "Asthma · Date unknown", "Asthma · ${fmtDate("2020-04-03")}"), options.map { it.label })
    }

    // JS trim() parity (U+FEFF, NBSP) and the linked-record labels.
    @Test fun trimsTitlesExactlyAsJavaScriptDoes() {
        val options = documentConditionOptions(
            listOf(rec("aaaaaaaa-1", "alex", "﻿Asthma "), rec("bbbbbbbb-2", "alex", "Asthma")),
            names,
            "alex",
        )
        assertEquals(
            listOf("Asthma · Date unknown · aaaaaaaa", "Asthma · Date unknown · bbbbbbbb"),
            options.map { it.label },
        )
    }

    @Test fun aMissingRecordIsFinalAndOtherFailuresRetry() {
        assertEquals("This record could not be found.", recordReadFailureMessage(true))
        assertEquals("Could not load this record. Try again.", recordReadFailureMessage(false))
        assertEquals("Linked records", LINKED_RECORDS_HEADING)
        assertEquals("Not linked to a record yet.", NOT_LINKED_YET)
    }

    @Test fun labelsOnlyTheTargetPersonsLinkedRecords() {
        val records = listOf(
            rec("a1", "alex", "Asthma", "2020-04-03"),
            rec("a2", "alex", "asthma"),
            rec("n1", "alex", "Questions", type = "note"),
            rec("t1", "sam", "Eczema"),
            rec("u1", "alex", "Unlinked"),
        )
        val linked = listOf("a2", "a1", "n1", "t1", "missing")
        assertEquals(
            listOf(
                "a1" to "Asthma · ${fmtDate("2020-04-03")} · Alex Morgan",
                "a2" to "asthma · Date unknown · Alex Morgan",
                "n1" to "Questions · Alex Morgan",
            ),
            linkedRecordOptions(records, linked, "Alex Morgan", "alex").map { it.record.id to it.label },
        )
        assertEquals(
            listOf("Questions · Unknown person"),
            linkedRecordOptions(records, listOf("n1"), null, "alex").map { it.label },
        )
    }
}
