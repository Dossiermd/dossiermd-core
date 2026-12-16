package com.dossiermd.data

import com.dossiermd.ui.ConditionCatalogSelection
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.FAMILY_ID
import com.google.gson.Gson
import kotlinx.coroutines.runBlocking
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.mockwebserver.MockResponse
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class ConditionCatalogContractTest {
    @Test fun repairHintIsOptionalAndSurvivesCacheRoundTrip() {
        val gson = Gson()
        val legacy = """{"id":"r1","member_id":"m1","record_type":"allergy","title":"Tree nut allergy"}"""
        assertNull(gson.fromJson(legacy, RecordOut::class.java).catalog_repair_status)
        val current = gson.fromJson(legacy, RecordOut::class.java).copy(catalog_repair_status = "available", exclude_from_processing = true)
        assertEquals(current, gson.fromJson(gson.toJson(current), RecordOut::class.java))
    }

    @Test fun repairAdapterPostsOnlyTheSavedIdentityAndReadsStatus() = runBlocking {
        val path = "families/$FAMILY_ID/records/r1/repair-catalog"
        val api = FakeApi()
            .onMethodResponse(path, "POST") { MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody("""{"id":"r1","member_id":"m1","record_type":"allergy","title":"Tree nut allergy","code":"Z91.018","exclude_from_processing":true}""") }
            .on("families/$FAMILY_ID/catalog-repair", """{"repair_key":"condition_catalog_tree_nut_v1","version":1,"phase":"paused","scanned":2,"changed":0,"ambiguous":1,"private_skipped":1,"unresolved":2,"counts_complete":false,"busy":false,"unavailable":false}""")
        try {
            val transport = api.repository().rawApi
            val repaired = transport.repairCatalogRecord(FAMILY_ID, "r1")
            assertEquals("Z91.018", repaired.code)
            assertTrue(repaired.exclude_from_processing)
            assertNull(repaired.catalog_repair_status)
            val status = transport.catalogRepairStatus(FAMILY_ID)
            assertEquals(2, status.unresolved)
            assertFalse(status.counts_complete)
            val sent = api.requestBodies.single { it.first == "POST" && it.second == path }
            assertEquals("", sent.third)
        } finally { api.stop() }
    }

    private val previous = ConditionConceptOut("Previous myocardial infarction", "I25.2", "", "", "Condition")
    private val scope = "f1|m1|condition|icd10"

    @Test fun typedCanonicalPayloadKeepsUnsupportedCodesEmpty() {
        val body = """{"concepts":[{"label":"Previous myocardial infarction","icd10":"I25.2","snomed":"","loinc":"","category":"Condition"}]}"""
        val catalog = Gson().fromJson(body, ConditionCatalogOut::class.java)
        assertEquals(previous, catalog.concepts.single())
        assertTrue(Gson().fromJson("""{"concepts":[]}""", ConditionCatalog::class.java).concepts.isEmpty())
        val old = Gson().fromJson("""{"concepts":[{"label":"Legacy"}]}""", ConditionCatalog::class.java).concepts.single()
        assertNull(old.icd10); assertNull(old.snomed); assertNull(old.loinc); assertNull(old.category)
    }

    @Test fun adapterSendsLiteralAliasAndCategory() = runBlocking {
        val api = FakeApi().on("families/$FAMILY_ID/condition-catalog", """{"concepts":[{"label":"Myocardial infarction","icd10":"","snomed":"","loinc":"","category":"Condition"},{"label":"Acute myocardial infarction","icd10":"I21.9","snomed":"","loinc":"","category":"Condition"},{"label":"Previous myocardial infarction","icd10":"I25.2","snomed":"","loinc":"","category":"Condition"}]}""")
        try {
            val result = api.repository().api.conditionCatalog(FAMILY_ID, q = "heart attack", category = "Condition")
            assertEquals(listOf("Myocardial infarction", "Acute myocardial infarction", previous.label), result.concepts.map { it.label })
            val url = api.requestUrls.single().toHttpUrl()
            assertEquals("heart attack", url.queryParameter("q")); assertEquals("Condition", url.queryParameter("category"))
        } finally { api.stop() }
    }

    @Test fun choiceDoesNotCrossScope() {
        val selection = ConditionCatalogSelection()
        selection.choose(previous, scope)
        for (title in listOf("  PREVIOUS   myocardial infarction  ", "PREVIOUS\u00a0myocardial infarction", "\ufeffPREVIOUS\u0085myocardial infarction")) {
            selection.retain(title, scope)
            assertEquals("I25.2", selection.codeFor("icd10"))
        }
        for (other in listOf("f2|m1|condition|icd10", "f1|m2|condition|icd10", "f1|m1|allergy|icd10", "f1|m1|condition|snomed")) {
            selection.choose(previous, scope); selection.retain(previous.label, other); assertNull(selection.concept)
        }
        selection.choose(previous, scope); selection.retain("Changed title", scope); assertNull(selection.concept)
    }

    @Test fun failureAfterChoicePreservesCodingAndDeliberateFreeTextClearsIt() {
        val selection = ConditionCatalogSelection(); selection.choose(previous, scope)
        // A failed/retried read cannot choose a concept; the existing draft is retained.
        repeat(2) { selection.retain(previous.label, scope); assertEquals("I25.2", selection.codeFor("icd10")) }
        selection.clear(); assertNull(selection.codeFor("icd10"))
    }

    @Test fun savedAndSelectedCodingAreNotAlternatives() {
        val current = ConditionConceptOut("Type 2 diabetes", "E11.9", "", "", "Condition")
        val sameCode = ConditionConceptOut("Type 2 diabetes mellitus", "E11.9", "", "", "Condition")
        val alternative = ConditionConceptOut("Type 2 diabetes with retinopathy", "E11.3", "", "", "Condition")
        val catalog = listOf(current, sameCode, alternative)
        val saved = RecordOut("r1", "m1", "condition", occurred_on = "2020-04-03", title = current.label,
            code_system = "icd10", code = "E11.9", code_display = "Original clinician wording")
        val selection = ConditionCatalogSelection()
        assertEquals(listOf("Type 2 diabetes with retinopathy"), selection.alternatives(catalog, "icd10", saved).map { it.label })
        selection.choose(current, scope)
        assertEquals(listOf("Type 2 diabetes with retinopathy"), selection.alternatives(catalog, "icd10").map { it.label })
        assertEquals("E11.9", selection.codeFor("icd10"))
        selection.clear()
        // An uncoded exact title is still a choice, and a title edit passes no retained record.
        for (retained in listOf(null, saved.copy(code = null))) {
            assertEquals(listOf("Type 2 diabetes", "Type 2 diabetes mellitus", "Type 2 diabetes with retinopathy"),
                selection.alternatives(catalog, "icd10", retained).map { it.label })
        }
    }

    @Test fun noneAndUnsupportedRemainFreeText() {
        val selection = ConditionCatalogSelection(); selection.choose(previous, scope)
        for (taxonomy in listOf("none", "unknown", "loinc", "snomed")) assertNull(selection.codeFor(taxonomy))
        selection.choose(ConditionConceptOut("Myocardial infarction", "", "", "", "Condition"), scope)
        assertNull(selection.codeFor("icd10")); assertNull(selection.codeFor("snomed"))
        selection.choose(ConditionConceptOut("Type 2 diabetes mellitus", "E11", "44054006", "", "Condition"), scope)
        assertEquals("44054006", selection.codeFor("snomed"))
        for ((title, code) in listOf("Tree nut allergy" to "Z91.018", "Milk allergy" to "Z91.011", "Peanut allergy" to "Z91.010")) {
            selection.choose(ConditionConceptOut(title, code, "", "", "Allergy"), scope)
            assertEquals(code, selection.codeFor("icd10"))
        }
    }
}
