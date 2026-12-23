package com.dossiermd

import com.dossiermd.data.*
import com.dossiermd.data.offline.*
import com.dossiermd.ui.*
import com.google.gson.Gson
import com.google.gson.JsonParser
import com.google.gson.JsonSyntaxException
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.ResponseBody.Companion.toResponseBody
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.MockResponse
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import retrofit2.Retrofit
import retrofit2.HttpException
import retrofit2.converter.gson.GsonConverterFactory
import java.util.concurrent.TimeUnit

class RecordExplanationTest {
    @get:Rule val tmp = TemporaryFolder()
    private val gson = Gson()
    private val fixture get() = JsonParser.parseString(requireNotNull(javaClass.classLoader?.getResource("record_explanations_v1.json")).readText()).asJsonObject
    private fun out(index: Int = 0) = gson.fromJson(fixture["cases"].asJsonArray[index].asJsonObject["explanation"], ExplanationOut::class.java)
    private fun outWithRelated(): ExplanationOut = out().let { it.copy(result = it.result!!.copy(sources = it.result.sources + out(1).result!!.sources.first())) }
    private fun vault() = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }.also { it.setActiveScope("user", out().result!!.sources.first().family_id) }
    private fun api(server: MockWebServer, callTimeoutSeconds: Long = 1) = Retrofit.Builder().baseUrl(server.url("/"))
        .client(OkHttpClient.Builder().retryOnConnectionFailure(false).callTimeout(callTimeoutSeconds, TimeUnit.SECONDS).build())
        .addConverterFactory(GsonConverterFactory.create(AppGson)).build().create(ApiService::class.java)
    private fun response(value: Any) = MockResponse().setBody(gson.toJson(value)).addHeader("Content-Type", "application/json")
    // DossierMD's own refusal is JSON (FastAPI); only that may evict a saved copy (OfflinePolicy.isApiRejection).
    // A 404 is an answer only with the explanation routes' own detail (explanationAnswered).
    private fun denial(code: Int, detail: String = if (code == 404) "source_not_found" else "excluded_from_processing") = MockResponse().setResponseCode(code).setBody("{\"detail\":\"$detail\"}").addHeader("Content-Type", "application/json")
    // What a proxy, captive portal or reverse-proxy auth gate answers: "we could not ask DossierMD".
    private fun appliance(code: Int) = MockResponse().setResponseCode(code).setBody("<html>Sign in to continue</html>").addHeader("Content-Type", "text/html")

    @Test fun `selected numbers retain exact tokens including nested structures`() {
        val source = out().result!!.sources.first()
        for (token in listOf("9007199254740993", "0.123456789012345678901")) {
            val block = source.blocks.first().copy(field_path = "/details", text = "details: {\"value\":$token,\"nested\":{\"value\":$token},\"string\":\"$token\"}")
            val facts = explanationFacts(source, block)
            assertEquals(token, facts.first { it.first == "Value" }.second)
            assertTrue(facts.first { it.first == "Nested" }.second.contains(token))
            assertEquals(token, facts.first { it.first == "String" }.second)
        }
    }
    @Test fun `canonical numeric type never replaces an exact selected scalar token`() {
        val source = out().result!!.sources.first().copy(canonical = mapOf("dose" to 1.0))
        val block = source.blocks.first().copy(field_path = "/dose", text = "dose: 1.0")
        assertEquals("1.0", explanationFacts(source, block).single().second)
    }
    @Test fun `source enum and legacy selected dates have honest patient labels`() {
        val source = out().result!!.sources.first().copy(canonical = emptyMap(), occurred_on = "2020-01-01", coverage = out().result!!.sources.first().coverage.copy(scope = SourceCoverageScope.selected_passages))
        val block = source.blocks.first().copy(field_path = "/source", text = "source: lab_import")
        assertEquals("Lab import", explanationFacts(source, block).single().second)
        assertTrue(explanationDate(source).contains("date certainty unavailable"))
    }
    @Test fun `guided selected object facts preserve absence false and zero without technical identifiers`() {
        val source = out().result!!.sources.first().source
        val block = EvidenceBlock(id = "details", source = source, field_path = "/details", label = "Details", text = "details: {\"status\":null,\"fasting\":false,\"value\":0,\"id\":\"private-id\"}")
        val facts = selectedExplanationFacts(SourceKind.record, block)
        assertEquals("Not recorded", facts.first().second)
        assertEquals("No", facts.first { it.first == "Fasting" }.second)
        assertEquals("0", facts.first { it.first == "Value" }.second)
        assertFalse(facts.any { it.second == "private-id" })
    }
    @Test fun `saved selections reject invalid typed objects and coerced integers`() {
        val value = out(); val result = value.result!!
        for (indices in listOf(listOf(-1), listOf(22), listOf(0, 0), listOf(0, 1, 2, 3))) {
            assertFalse("invalid indices $indices", explanationCacheEligible(value.copy(result = result.copy(saved_question_indices = indices))))
        }
        for (raw in listOf("[\"0\"]", "[0.0]", "[true]")) {
            val tree = gson.toJsonTree(value).asJsonObject
            tree.getAsJsonObject("result").add("saved_question_indices", JsonParser.parseString(raw))
            assertThrows(JsonSyntaxException::class.java) { gson.fromJson(tree, ExplanationOut::class.java) }
        }
    }
    @Test fun `all authoritative comparison vectors reject forged claims through typed cache boundary`() {
        val vectors = JsonParser.parseString(requireNotNull(javaClass.classLoader?.getResource("record_comparison_conformance_v1.json")).readText()).asJsonObject["cases"].asJsonArray
        assertEquals(16, vectors.size())
        for (vector in vectors) {
            val v = vector.asJsonObject
            val sources = v["sources"].asJsonArray.map { gson.fromJson(it, SourceSnapshot::class.java) }
            val expected = gson.fromJson(v["expected"], RecordComparison::class.java)
            val value = out().copy(state = ExplanationOutState.basic, result = out().result!!.copy(mode = ExplanationResultMode.basic, sources = sources, statements = emptyList(), terms = emptyList(), references = emptyList(), comparison = expected))
            assertTrue(v["name"].asString, explanationCacheEligible(value))
            val forged = expected.copy(items = expected.items.map { it.copy(label = "Invented clinical claim") })
            assertFalse(v["name"].asString, explanationCacheEligible(value.copy(result = value.result!!.copy(comparison = forged))))
        }
    }

    private fun questions(): ExplanationOut = out().let { original -> original.copy(result = original.result!!.copy(statements = listOf(original.result.statements.first()) + (1..4).map { ExplanationStatement(original.result.statements.first().evidence_ids, ExplanationStatementSection.questions, "Question $it?") })) }
    @Test fun `presentation distinguishes typed values preserves filename and orders only present sections`() {
        assertEquals("Not recorded", explanationValue(null)); assertEquals("No", explanationValue(false)); assertEquals("0", explanationValue(0))
        val source = out().result!!.sources.first()
        val doc = source.copy(source = source.source.copy(kind = SourceKind.document), title = "clinic_letter-2026.pdf", canonical = emptyMap())
        assertEquals(ExplanationTitle("clinic letter 2026", "clinic_letter-2026.pdf"), explanationTitle(doc))
        assertEquals(
            ExplanationTitle("Sleep_test-results.final", "clinic_letter-2026.pdf"),
            explanationTitle(doc.copy(canonical = mapOf("display_name" to "Sleep_test-results.final"))),
        )
        assertEquals(
            ExplanationTitle("Sleep_test-results.final", null),
            explanationTitle(doc.copy(title = "Sleep_test-results.final",
                coverage = doc.coverage.copy(scope = SourceCoverageScope.selected_passages))),
        )
        assertEquals("Date not recorded", explanationDate(null))
        assertTrue(explanationDate("2026-01-01", true).startsWith("Approximate date:"))
        val result = questions().result!!.copy(sources = listOf(doc), statements = questions().result!!.statements + ExplanationStatement(emptyList(), ExplanationStatementSection.next_steps, "Recorded plan"))
        assertEquals(listOf("What this record says", "Plan recorded in the document", "Questions to take to an appointment"), explanationSections(result).map { it.second })
        val saved = explanationQuestionSelection(result, 1, true)
        assertEquals(listOf(1), saved)
        assertThrows(IllegalArgumentException::class.java) { explanationQuestionSelection(result.copy(saved_question_indices = listOf(1,2,3)), 4, true) }
        assertEquals(listOf(1,3), explanationQuestionSelection(result.copy(saved_question_indices = listOf(1,2,3)), 2, false))
        assertEquals("false", selectedExplanationFacts(SourceKind.record, source.blocks.first().copy(field_path = "/body", text = "body: false")).single().second)
    }
    @Test fun `candidate ordering is same person explicit link then type without inventing date`() {
        val primary = out().result!!.sources.first()
        val same = ExplanationCandidate(SourceRef("same", SourceKind.record), "Same", primary.member_id, null, primary.record_type!!.name)
        val linked = same.copy(source = SourceRef("linked", SourceKind.document), linked = true, type = "report")
        val other = same.copy(source = SourceRef("other", SourceKind.supplement), type = "supplement", date = "2026-09-01")
        val alien = same.copy(source = SourceRef("alien", SourceKind.record), member = "other-person")
        assertEquals(listOf(linked, same, other), explanationCandidates(listOf(other, alien, same, linked), primary))
        assertEquals("Linked to this record", explanationCandidateReason(linked, primary))
        assertEquals("Date not recorded", explanationDate(same.date))
    }
    @Test fun `strict evidence parsing rejects lenient syntax trailing objects and nonfinite overflow`() {
        for (literal in listOf("{value: 1}", "{\"value\":NaN}", "{\"value\":1} {}", "{\"value\":1} // comment")) {
            assertTrue(literal, runCatching { strictExplanationJson(literal) }.isFailure)
        }
        assertFalse(typedExplanationEqual(explanationJsonValue(strictExplanationJson("{\"value\":1e999}")), mapOf("value" to Double.POSITIVE_INFINITY)))
        assertTrue(typedExplanationEqual(explanationJsonValue(strictExplanationJson("{\"value\":1.0}")), mapOf("value" to 1)))
        assertFalse(typedExplanationEqual(false, 0))
    }
    @Test fun `cache separates normal primary from comparisons and preserves valid saved question indices encrypted`() {
        val v = vault(); val cache = RecordExplanationCache(v); val stamp = v.scopeStamp()
        val value = questions().let { it.copy(result = it.result!!.copy(saved_question_indices = listOf(1,3))) }
        cache.put(stamp, value)
        assertEquals(listOf(1,3), cache.get(stamp, value.id)!!.out.result!!.saved_question_indices)
        val vectors = JsonParser.parseString(requireNotNull(javaClass.classLoader?.getResource("record_comparison_conformance_v1.json")).readText()).asJsonObject["cases"].asJsonArray
        val vector = vectors[1].asJsonObject
        val sources = vector["sources"].asJsonArray.map { gson.fromJson(it, SourceSnapshot::class.java) }
        val compared = value.copy(id = "comparison", state = ExplanationOutState.basic, result = value.result!!.copy(mode = ExplanationResultMode.basic, statements = emptyList(), saved_question_indices = emptyList(), sources = sources, comparison = gson.fromJson(vector["expected"], RecordComparison::class.java)))
        cache.put(stamp, compared)
        assertNull(cache.primary(stamp, sources.first().source))
        assertEquals("comparison", cache.comparison(stamp, sources.first().source)!!.out.id)
        val forged = compared.copy(result = compared.result!!.copy(comparison = compared.result.comparison!!.copy(items = compared.result.comparison.items.map { it.copy(status = ComparisonItemStatus.same, reason = null) })))
        v.write(stamp.scope!!.first, stamp.scope.second, VaultDatasets.RECORD_EXPLANATIONS, gson.toJson(RecordExplanationCache.Envelope(entriesById = linkedMapOf("comparison" to RecordExplanationCache.Entry(forged, 1)))))
        assertNull(cache.comparison(stamp, sources.first().source))
    }
    @Test fun `save confirms through fresh authorized read and null result replaces prior plaintext`() = runBlocking {
        val v = vault(); val value = questions(); val family = value.result!!.sources.first().family_id
        val server = MockWebServer(); server.start(); val access = RecordExplanationAccess(api(server), v)
        val saved = value.copy(result = value.result.copy(saved_question_indices = listOf(1)))
        server.enqueue(response(saved)); server.enqueue(response(saved))
        assertEquals(listOf(1), access.saveQuestions(family, value.id, listOf(1)).out.result!!.saved_question_indices)
        assertEquals("PUT", server.takeRequest().method)
        assertEquals("GET", server.takeRequest().method)
        server.enqueue(response(saved)); server.enqueue(response(value.copy(result = null, state = ExplanationOutState.failed)))
        assertNull(access.saveQuestions(family, value.id, listOf(1)).out.result)
        assertNull(RecordExplanationCache(v).get(v.scopeStamp(), value.id))
        server.shutdown()
        assertTrue(runCatching { access.saveQuestions(family, value.id, emptyList()) }.isFailure)
        assertTrue(RecordExplanationCache(v).allIds(v.scopeStamp()).isEmpty())
    }
    @Test fun `saved list retains empty continuation and old artifacts with member scoped cursor`() = runBlocking {
        val v = vault(); val value = questions(); val member = value.result!!.sources.first().member_id; val family = value.result.sources.first().family_id
        val server = MockWebServer(); server.start(); val access = RecordExplanationAccess(api(server), v)
        server.enqueue(response(SavedQuestionsPage(emptyList(), "next-token")))
        assertEquals("next-token", access.savedQuestions(family, member).next_cursor)
        server.takeRequest()
        val saved = value.copy(id = "older", result = value.result.copy(saved_question_indices = listOf(1)))
        server.enqueue(response(SavedQuestionsPage(listOf(saved))))
        assertEquals("older", access.savedQuestions(family, member, "next-token").items.single().id)
        val request = server.takeRequest()
        assertEquals(member, request.requestUrl!!.queryParameter("member_id")); assertEquals("next-token", request.requestUrl!!.queryParameter("cursor"))
        assertEquals("older", access.savedQuestionsOffline(family, member).single().out.id)
        server.shutdown()
    }
    @Test fun `late saved list and save cannot resurrect after source revocation or same account wipe`() = runBlocking {
        for (operation in listOf("list", "save")) for (wipe in listOf(false, true)) {
            val v = vault(); val value = questions().let { it.copy(result = it.result!!.copy(saved_question_indices = listOf(1))) }
            val source = value.result!!.sources.first(); val cache = RecordExplanationCache(v)
            cache.put(v.scopeStamp(), value)
            val server = MockWebServer(); server.start(); val access = RecordExplanationAccess(api(server), v)
            server.enqueue(response(if (operation == "list") SavedQuestionsPage(listOf(value)) else value).setBodyDelay(300, TimeUnit.MILLISECONDS))
            val pending = async { runCatching { if (operation == "list") access.savedQuestions(source.family_id, source.member_id) else access.saveQuestions(source.family_id, value.id, listOf(1)) } }
            withContext(Dispatchers.IO) { server.takeRequest() }
            if (wipe) { v.wipeAll(); v.setActiveScope("user", source.family_id) } else cache.removeSource(v.scopeStamp(), source.source)
            assertTrue("$operation wipe=$wipe", pending.await().exceptionOrNull() is CancellationException)
            assertTrue(cache.allIds(v.scopeStamp()).isEmpty()); server.shutdown()
        }
    }

    @Test fun `new comparison enums are closed and missing members cannot enter saved cache`() {
        for (type in listOf(ComparisonReason::class.java, ComparisonItemStatus::class.java, RecordComparisonMethod::class.java)) assertThrows(JsonSyntaxException::class.java) { gson.fromJson("\"future_value\"", type) }
        val value = gson.toJsonTree(questions()).asJsonObject
        for (field in listOf("mode", "sources", "statements", "references", "terms")) {
            val invalid = value.deepCopy(); invalid.getAsJsonObject("result").remove(field)
            assertThrows("missing $field", JsonSyntaxException::class.java) { gson.fromJson(invalid, ExplanationOut::class.java) }
        }
        for (raw in listOf("[\"1\"]", "[1.0]", "[true]", "[null]", "[-1]", "[22]", "[1,1]", "[1,2,3,4]", "[0]")) {
            val invalid = value.deepCopy(); invalid.getAsJsonObject("result").add("saved_question_indices", JsonParser.parseString(raw))
            assertThrows(raw, JsonSyntaxException::class.java) { gson.fromJson(invalid, ExplanationOut::class.java) }
        }
    }
    @Test fun `save denial evicts the artifact and malformed list never authorizes offline fallback`() = runBlocking {
        val v = vault(); val value = questions().let { it.copy(result = it.result!!.copy(saved_question_indices = listOf(1))) }
        val source = value.result!!.sources.first(); val cache = RecordExplanationCache(v)
        val server = MockWebServer(); server.start(); val access = RecordExplanationAccess(api(server), v)
        for (code in listOf(401,403,404,422)) {
            cache.put(v.scopeStamp(), value)
            server.enqueue(denial(code))
            assertTrue(runCatching { access.saveQuestions(source.family_id, value.id, emptyList()) }.exceptionOrNull() is HttpException)
            assertNull(cache.get(v.scopeStamp(), value.id))
        }
        cache.put(v.scopeStamp(), value)
        server.enqueue(MockResponse().setBody("{"))
        assertTrue(runCatching { access.savedQuestions(source.family_id, source.member_id) }.isFailure)
        assertNotNull(cache.get(v.scopeStamp(), value.id))
        server.shutdown()
    }

    @Test fun `offline source with only a comparison still offers separate restored comparison`() = runBlocking {
        val vector = JsonParser.parseString(requireNotNull(javaClass.classLoader?.getResource("record_comparison_conformance_v1.json")).readText()).asJsonObject["cases"].asJsonArray[1].asJsonObject
        val sources = vector["sources"].asJsonArray.map { gson.fromJson(it, SourceSnapshot::class.java) }
        val value = out().copy(id = "comparison-only", state = ExplanationOutState.basic, result = out().result!!.copy(mode = ExplanationResultMode.basic, statements = emptyList(), sources = sources, comparison = gson.fromJson(vector["expected"], RecordComparison::class.java)))
        val v = vault(); RecordExplanationCache(v).put(v.scopeStamp(), value)
        val server = MockWebServer(); server.start(); val api = api(server); server.shutdown()
        val opening = runCatching { RecordExplanationAccess(api, v).open(sources.first().family_id, sources.first().source) }
        assertTrue("an accepted comparison remains separately discoverable offline", opening.isSuccess)
        assertNull(opening.getOrThrow().saved)
        assertEquals("comparison-only", opening.getOrThrow().comparison!!.out.id)
    }

    @Test fun `legacy saved question selection defaults only when absent`() {
        val result = out().result!!
        assertEquals(emptyList<Int>(), result.saved_question_indices)
        assertEquals(emptyList<Int>(), result.copy().saved_question_indices)
        val invalid = gson.toJsonTree(out()).asJsonObject
        invalid.getAsJsonObject("result").add("saved_question_indices", com.google.gson.JsonNull.INSTANCE)
        assertThrows(JsonSyntaxException::class.java) { gson.fromJson(invalid, ExplanationOut::class.java) }
    }

    @Test fun `saved cache refuses one-source connections including older encrypted entries`() {
        val vault = vault(); val stamp = vault.scopeStamp(); val cache = RecordExplanationCache(vault)
        val result = out().result!!
        val invalid = out().copy(result = result.copy(statements = listOf(ExplanationStatement(listOf(result.sources[0].blocks[0].id), ExplanationStatementSection.connections, "One source"))))
        assertFalse(explanationCacheEligible(invalid))
        cache.put(stamp, invalid)
        assertNull(cache.get(stamp, invalid.id))
        val old = RecordExplanationCache.Envelope(entriesById = linkedMapOf(invalid.id to RecordExplanationCache.Entry(invalid, 1)))
        vault.write(stamp.scope!!.first, stamp.scope.second, VaultDatasets.RECORD_EXPLANATIONS, gson.toJson(old))
        assertNull(cache.get(stamp, invalid.id)); assertNull(cache.primary(stamp, result.sources[0].source))
    }
    @Test fun `missing flag is off and explicit on works`() {
        assertFalse(operatorFlagValue(emptyMap(), "record_explanations"))
        assertTrue(operatorFlagValue(mapOf("record_explanations" to true), "record_explanations"))
    }
    @Test fun `shared result collection decodes every record kind and nullable historical discovery`() {
        val cases = fixture["cases"].asJsonArray
        val results = cases.map { gson.fromJson(it.asJsonObject["explanation"], ExplanationOut::class.java) }
        assertEquals(ExplanationRecordType.entries.toSet(), results.flatMap { it.result!!.sources }.mapNotNull { it.record_type }.toSet())
        assertEquals(SourceKind.entries.toSet(), results.flatMap { it.result!!.sources }.map { it.source.kind }.toSet())
        assertTrue(results.all { it.result!!.sources.size <= 6 })
        assertTrue(results.any { it.result!!.sources.any { s -> s.coverage.completeness == SourceCoverageCompleteness.partial } })
        val historical = cases.first { it.asJsonObject["id"].asString == "nullable-source-historical" }.asJsonObject
        val preview = gson.fromJson(historical["source_preview"], SourcePreviewOut::class.java)
        assertNull(preview.source)
        assertNotNull(preview.latest_historical_result_id)
        assertEquals(ExplanationReason.entries.toSet(), fixture["terminal_reasons"].asJsonArray.map { gson.fromJson(it, ExplanationReason::class.java) }.toSet())
        for (state in fixture["state_cases"].asJsonArray) {
            val item = gson.fromJson(state.asJsonObject["explanation"], ExplanationOut::class.java)
            assertFalse(explanationCacheEligible(item))
            assertTrue(explanationReasonCopy(item.reason).isNotBlank())
        }
    }
    @Test fun `closed terminal reasons use the reviewed state copy`() {
        val expected = listOf(
            "This source is marked private and cannot be processed.",
            "No readable text is available for this source.",
            "Choose at least one readable passage from the primary record.",
            "The source changed after this explanation was saved.",
            "This saved explanation is temporarily unavailable. You can reread it or view basic details.",
            "The explanation could not be completed safely.",
            "The selected content is too long. Choose fewer passages and try again.",
            "The explanation was cancelled because the source or access changed.",
        )
        assertEquals(expected, ExplanationReason.entries.map { explanationReasonCopy(it) })
    }
    @Test fun `section headings use the established reading vocabulary`() {
        assertEquals(listOf("What this record says", "What remains unclear", "Plan recorded in this record", "Questions to take to an appointment", "Related-source connections"), ExplanationStatementSection.entries.map { explanationSectionLabel(it) })
    }
    @Test fun `structured record coverage never claims text extraction`() {
        val coverage = out().result!!.sources.first().coverage
        assertEquals("Complete structured record", explanationCoverage(coverage, SourceKind.record))
        assertEquals("Only part of this source was available.", explanationCoverage(coverage.copy(completeness = SourceCoverageCompleteness.partial), SourceKind.record))
        assertEquals("The completeness of this saved source is unknown.", explanationCoverage(coverage.copy(completeness = SourceCoverageCompleteness.unknown), SourceKind.record))
        val selected = explanationCoverage(coverage.copy(scope = SourceCoverageScope.selected_passages, pages_total = 8, pages_read = 2, method = "ocr", text_truncated = true, warnings = listOf("Review the original")), SourceKind.document)
        assertTrue(selected.contains("Selected passages only")); assertTrue(selected.contains("2 of 8 pages read"))
        assertTrue(selected.contains("Method: ocr")); assertTrue(selected.contains("truncated")); assertTrue(selected.contains("Review the original"))
    }
    @Test fun `partial field selection is not partial extraction`() {
        val coverage = out().result!!.sources.first().coverage.copy(scope = SourceCoverageScope.selected_passages, completeness = SourceCoverageCompleteness.partial)
        for (kind in listOf(SourceKind.record, SourceKind.lab_panel, SourceKind.supplement)) {
            assertEquals("Selected fields only", explanationCoverage(coverage, kind))
        }
        assertEquals("Selected passages only · 8 of 8 pages read · Method: text", explanationCoverage(coverage.copy(pages_total = 8, pages_read = 8, method = "text"), SourceKind.document))
    }
    @Test fun `selection budget counts unicode code points and caps blocks`() {
        val block = out().result!!.sources.first().blocks.first()
        val exact = block.copy(text = "😀".repeat(24000))
        assertTrue(explanationWithinBudget(listOf(exact)))
        assertFalse(explanationWithinBudget(listOf(exact.copy(text = exact.text + "a"))))
        assertFalse(explanationWithinBudget(List(257) { block.copy(text = "a") }))
        assertTrue(explanationWithinBudget(listOf(block.copy(text = "e\u0301".repeat(12000)))))
        assertFalse(explanationWithinBudget(listOf(block.copy(text = "e\u0301".repeat(12001)))))
    }
    @Test fun `explicit document links are symmetric and never inferred`() {
        val primary = SourceRef("record", SourceKind.record)
        val doc = DocumentOut("doc", "member", filename = "Linked", content_type = "text/plain", document_type = "other", linked_record_ids = listOf(primary.id))
        assertEquals(setOf(SourceRef("doc", SourceKind.document)), explanationLinkedSources(primary, listOf(doc)))
        assertEquals(setOf(primary), explanationLinkedSources(SourceRef("doc", SourceKind.document), listOf(doc)))
        assertTrue(explanationLinkedSources(SourceRef("other", SourceKind.record), listOf(doc)).isEmpty())
    }
    @Test fun `unknown wire enum is rejected`() {
        assertThrows(JsonSyntaxException::class.java) { gson.fromJson("\"future_kind\"", SourceKind::class.java) }
    }
    @Test fun `selected facts retain lab nulls flags and simultaneous values without unselected canonical fields`() {
        val sample = fixture["cases"].asJsonArray.first { it.asJsonObject["id"].asString == "lab-panel-ready" }.asJsonObject
        val out = gson.fromJson(sample["explanation"], ExplanationOut::class.java)
        val source = out.result!!.sources.first()
        val facts = source.blocks.flatMap { selectedExplanationFacts(source.source.kind, it) }.joinToString(" | ") { it.second }
        assertTrue(facts.contains("3.4"))
        assertTrue(facts.contains("mmol/L"))
        assertTrue(facts.contains("Not recorded"))
        val text = EvidenceBlock(id = "body", source = source.source.copy(kind = SourceKind.record), field_path = "/body", label = "Body", text = "body: 1e3")
        assertEquals("1e3", selectedExplanationFacts(SourceKind.record, text).single().second)
        val passage = text.copy(text = "[\"possible\", \"not confirmed\"]", field_path = "/text/0")
        assertEquals(passage.text, selectedExplanationFacts(SourceKind.document, passage).single().second)
    }
    @Test fun `truncated and malformed HTTP json never fall back to saved result`() = runBlocking {
        val v = vault(); val value = out(); val family = value.result!!.sources.first().family_id
        val server = MockWebServer(); server.start(); val access = RecordExplanationAccess(api(server), v)
        server.enqueue(response(value)); access.read(family, value.id)
        for (body in listOf("{", "{\"state\": ")) {
            server.enqueue(MockResponse().setBody(body))
            assertTrue(runCatching { access.read(family, value.id) }.isFailure)
        }
        server.shutdown()
        assertTrue(access.read(family, value.id).isSaved)
    }
    /** A proxy's 5xx while the server restarts, or a captive
     *  portal's / auth gate's HTML 401/403, means "we could not ask DossierMD". It answers from the
     *  saved copy like a dropped connection, and — not being DossierMD's refusal — evicts nothing.
     *  Master treated a 5xx as an answer (no saved copy) and any 401/403 as a revocation (evicted). */
    @Test fun `a proxy 5xx or an appliance 401 or 403 answers from the saved copy and evicts nothing`() = runBlocking {
        val v = vault(); val value = questions().let { it.copy(result = it.result!!.copy(saved_question_indices = listOf(1))) }
        val source = value.result!!.sources.first(); val family = source.family_id
        val server = MockWebServer(); server.start(); val access = RecordExplanationAccess(api(server), v)
        server.enqueue(response(value)); access.read(family, value.id)
        val unreachable = listOf({ MockResponse().setResponseCode(503) }, { appliance(502) }, { appliance(403) }, { appliance(401) })
        for (answer in unreachable) {
            server.enqueue(answer())
            assertTrue(access.read(family, value.id).isSaved)
            server.enqueue(answer()); server.enqueue(answer())
            assertTrue(access.open(family, source.source).saved!!.isSaved)
        }
        for (answer in unreachable.drop(2)) {
            server.enqueue(answer())
            assertTrue(runCatching { access.saveQuestions(family, value.id, emptyList()) }.exceptionOrNull() is HttpException)
            server.enqueue(answer())
            assertTrue(runCatching { access.savedQuestions(family, source.member_id) }.exceptionOrNull() is HttpException)
            server.enqueue(answer())
            assertTrue(runCatching { access.revalidate() }.exceptionOrNull() is HttpException)
        }
        assertEquals(listOf(value.id), RecordExplanationCache(v).allIds(v.scopeStamp()))
        server.shutdown()
    }
    /** + the offline vault's deadline ordering: on a network that associates but never
     *  routes, the saved copy must answer INSIDE the screen's READ_DEADLINE_MS. The discovery attempt
     *  and the artifact re-read behind it share one VAULT_ATTEMPT budget, or the screen's timer always
     *  wins and the copy on disk is never shown. Real time (~12 s) for the reason given in
     *  OfflineFallbackDeadlineTest: the cache hops to Dispatchers.IO. */
    @Test fun `a stalled discovery and read answer from the saved copy inside the screen read deadline`() = runBlocking {
        val v = vault(); val value = out(); val family = value.result!!.sources.first().family_id
        RecordExplanationCache(v).put(v.scopeStamp(), value)
        val access = RecordExplanationAccess(stalledExplanations(), v)
        val opening = async { boundedRead { access.open(family, value.result.sources.first().source) } }
        val read = async { boundedRead { access.read(family, value.id) } }
        assertTrue(opening.await().getOrThrow().saved!!.isSaved)
        assertTrue(read.await().getOrThrow().isSaved)
    }
    /** The saved copy is one encrypted envelope — every touch decrypts, parses, re-seals and
     *  fsyncs it. None of that may run on the calling (Main) dispatcher, and the offline lookups the
     *  reader makes must not either. The vault data key is fetched on each seal/unseal, so its
     *  test hook names the thread that did the crypto. */
    @Test fun `saved explanation cache work never runs on the calling thread`() = runBlocking {
        val value = out(); val source = value.result!!.sources.first(); val family = source.family_id
        val cryptoThreads = java.util.concurrent.ConcurrentLinkedQueue<String>()
        val v = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
            .also { it.dataKey.onUse = { cryptoThreads.add(Thread.currentThread().name) }; it.setActiveScope("user", family) }
        val main = java.util.concurrent.Executors.newSingleThreadExecutor { Thread(it, "reader-main") }
        val server = MockWebServer(); server.start(); val access = RecordExplanationAccess(api(server), v)
        try {
            server.enqueue(response(value))
            withContext(main.asCoroutineDispatcher()) {
                assertFalse(access.read(family, value.id).isSaved)
                access.savedComparison(family, source.source)
                access.savedQuestionsOffline(family, source.member_id)
            }
            assertTrue("no crypto observed", cryptoThreads.isNotEmpty())
            // Coroutine debug mode (on under -ea) names a busy thread "reader-main @coroutine#N".
            assertFalse("crypto ran on the caller: $cryptoThreads", cryptoThreads.any { it.startsWith("reader-main") })
        } finally { main.shutdownNow(); server.shutdown() }
    }
    /** The "associates but never routes" network for the two explanation reads; anything else fails loudly. */
    private fun stalledExplanations(): ApiService {
        val unexpected = java.lang.reflect.Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, method, _ ->
            throw UnsupportedOperationException("unexpected call: ${method.name}")
        } as ApiService
        return object : ApiService by unexpected {
            override suspend fun explanationSource(familyId: String, kind: String, id: String): SourcePreviewOut = awaitCancellation()
            override suspend fun explanation(familyId: String, id: String): ExplanationOut = awaitCancellation()
        }
    }
    /** One model, on both phones, of who may retire the reader's status line. Twin: iOS
     *  testTheReaderStatusLineHasOneLifetime — the same steps and the same expectations. */
    @Test fun `the reader status line has one lifetime`() {
        val unreachable = EXPLANATION_UNREACHABLE
        val status = RecordExplanationStatus()
        // A landed poll tick retires a failed poll read's line, never a write's outcome or a notice.
        status.failedRead(unreachable, denied = false, poll = true)
        assertEquals(unreachable, status.line); assertTrue(status.readFailed)
        status.pollLanded()
        assertNull(status.line); assertFalse(status.readFailed)
        status.failedRead("This explanation is unavailable. Try again.", denied = true, poll = true)
        assertFalse(status.readFailed)
        status.pollLanded()
        assertNull(status.line)
        // Nor a failed discovery's: the record itself is still unchecked.
        status.failedRead(unreachable, denied = false); status.pollLanded()
        assertEquals(unreachable, status.line)
        status.say(UNCONFIRMED_WRITE_MESSAGE); status.pollLanded()
        assertEquals(UNCONFIRMED_WRITE_MESSAGE, status.line)
        status.say("A related record is no longer available."); status.pollLanded()
        assertEquals("A related record is no longer available.", status.line)
        // A discovery clears the line when it starts; the reason copy stays withheld until it lands,
        // and its landing retires the read failure said before it started.
        status.failedRead(unreachable, denied = false)
        var mark = status.discoveryStarted()
        assertNull(status.line); assertTrue(status.readFailed)
        status.discoveryLanded(mark)
        assertFalse(status.readFailed)
        // What is said while it runs stands when it lands: a failed poll read ...
        mark = status.discoveryStarted()
        status.failedRead(unreachable, denied = false)
        status.discoveryLanded(mark)
        assertEquals(unreachable, status.line); assertTrue(status.readFailed)
        // ... and a write's outcome.
        mark = status.discoveryStarted()
        status.say(UNCONFIRMED_WRITE_MESSAGE)
        status.discoveryLanded(mark)
        assertEquals(UNCONFIRMED_WRITE_MESSAGE, status.line); assertFalse(status.readFailed)
        // A write clears the line when it starts. It says its own outcome unless the reader was
        // withdrawn since; a later write is not held back by an earlier withdrawal.
        val write = status.writeStarted()
        assertNull(status.line)
        assertFalse(status.withdrawnSince(write))
        status.withdrawn()
        assertTrue(status.withdrawnSince(write))
        val later = status.writeStarted()
        assertFalse(status.withdrawnSince(later))
    }
    @Test fun `polling stops outside visible connected pending surface`() {
        assertEquals(2000L, explanationPollInterval(ExplanationOutState.queued, 0, true, true))
        assertEquals(10000L, explanationPollInterval(ExplanationOutState.working, 30000, true, true))
        assertNull(explanationPollInterval(ExplanationOutState.ready, 0, true, true))
        assertNull(explanationPollInterval(ExplanationOutState.working, 0, false, true))
        assertNull(explanationPollInterval(ExplanationOutState.working, 0, true, false))
    }
    @Test fun `cold saved row opens only primary source and source privacy revocation evicts derivatives`() = runBlocking {
        val v = vault(); val value = outWithRelated(); val family = value.result!!.sources.first().family_id
        val primary = value.result.sources.first().source
        val server = MockWebServer(); server.start()
        val access = RecordExplanationAccess(api(server), v)
        server.enqueue(response(value)); assertFalse(access.read(family, value.id).isSaved)
        server.shutdown()
        val cold = RecordExplanationAccess(api(server), OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") })
        assertTrue(cold.open(family, primary).saved!!.isSaved)
        for (related in value.result.sources.drop(1)) {
            try { cold.open(family, related.source); fail("related-only match must not open") } catch (_: java.io.IOException) { }
        }
        val denied = MockWebServer(); denied.start()
        val deniedAccess = RecordExplanationAccess(api(denied), v)
        denied.enqueue(denial(422))
        try { deniedAccess.open(family, primary); fail("privacy denial must surface") } catch (_: retrofit2.HttpException) { }
        denied.shutdown()
        try { deniedAccess.open(family, primary); fail("must not resurrect") } catch (_: java.io.IOException) { }
    }
    @Test fun `authoritative unusable read removes saved copy and transport alone preserves it`() = runBlocking {
        val v = vault(); val value = out(); val family = value.result!!.sources.first().family_id
        val server = MockWebServer(); server.start(); val access = RecordExplanationAccess(api(server), v)
        server.enqueue(response(value)); access.read(family, value.id)
        server.enqueue(response(value.copy(state = ExplanationOutState.failed, reason = ExplanationReason.provider_unavailable, result = null)))
        assertNull(access.read(family, value.id).out.result)
        server.shutdown()
        try { access.read(family, value.id); fail("unavailable copy cannot return offline") } catch (_: java.io.IOException) { }
    }
    @Test fun `every explicit source and read denial removes saved derivative including related sources`() = runBlocking {
        val v = vault(); val value = outWithRelated(); val family = value.result!!.sources.first().family_id
        val cache = RecordExplanationCache(v)
        val server = MockWebServer(); server.start(); val access = RecordExplanationAccess(api(server), v)
        for (status in listOf(401, 403, 404, 422)) {
            for (source in value.result.sources.map { it.source }) {
                cache.put(v.scopeStamp(), value)
                server.enqueue(denial(status))
                assertTrue(runCatching { access.open(family, source) }.exceptionOrNull() is retrofit2.HttpException)
                assertTrue(cache.allIds(v.scopeStamp()).isEmpty())
            }
            cache.put(v.scopeStamp(), value)
            server.enqueue(denial(status))
            assertTrue(runCatching { access.read(family, value.id) }.exceptionOrNull() is retrofit2.HttpException)
            assertTrue(cache.allIds(v.scopeStamp()).isEmpty())
        }
        // An ordinary authoritative validation response must surface but not be misread as privacy.
        cache.put(v.scopeStamp(), value)
        server.enqueue(MockResponse().setResponseCode(422).setBody("{\"detail\":\"selection_required\"}"))
        assertTrue(runCatching { access.open(family, value.result.sources.first().source) }.isFailure)
        assertEquals(listOf(value.id), cache.allIds(v.scopeStamp()))
        server.shutdown()
    }
    @Test fun `paused reconciliation cannot delete a new generation and family switch wipes old files`() = runBlocking {
        val v = vault(); val value = out(); val family = value.result!!.sources.first().family_id
        val cache = RecordExplanationCache(v)
        cache.put(v.scopeStamp(), value)
        val server = MockWebServer(); server.start(); val access = RecordExplanationAccess(api(server), v)
        server.enqueue(response(listOf(CacheStatusOut(value.id, CacheStatusOutStatus.discard))).setBodyDelay(300, TimeUnit.MILLISECONDS))
        val pending = async { runCatching { access.revalidate() } }
        withContext(Dispatchers.IO) { server.takeRequest() }
        v.wipeAll(); v.setActiveScope("user", family); cache.put(v.scopeStamp(), value)
        assertTrue(pending.await().exceptionOrNull() is CancellationException)
        assertEquals(listOf(value.id), cache.allIds(v.scopeStamp()))
        val old = v.scopeStamp()
        v.setActiveScope("user", "other-family")
        assertTrue(cache.allIds(v.scopeStamp()).isEmpty())
        assertNull(v.read("user", family, VaultDatasets.RECORD_EXPLANATIONS))
        assertThrows(CancellationException::class.java) { cache.get(old, value.id) }
        server.shutdown()
    }
    @Test fun `old status response cannot evict a freshly authorized same id`() = runBlocking {
        for (denied in listOf(false, true)) {
            val v = vault(); val value = out(); val family = value.result!!.sources.first().family_id
            val cache = RecordExplanationCache(v); cache.put(v.scopeStamp(), value)
            val server = MockWebServer(); server.start(); val access = RecordExplanationAccess(api(server), v)
            val stale = if (denied) denial(403)
                else response(listOf(CacheStatusOut(value.id, CacheStatusOutStatus.discard)))
            server.enqueue(stale.setBodyDelay(500, TimeUnit.MILLISECONDS))
            server.enqueue(denial(403))
            server.enqueue(response(value))
            val pending = async { runCatching { access.revalidate() } }
            withContext(Dispatchers.IO) { server.takeRequest() }
            assertTrue(runCatching { access.open(family, value.result.sources.first().source) }.exceptionOrNull() is HttpException)
            assertFalse(access.read(family, value.id).isSaved)
            assertTrue("old denial=$denied", pending.await().exceptionOrNull() is CancellationException)
            server.shutdown()
            assertTrue(access.read(family, value.id).isSaved)
        }
    }
    @Test fun `current status denial returns denial and preserves ids added after snapshot`() = runBlocking {
        val v = vault(); val value = out(); val cache = RecordExplanationCache(v)
        cache.put(v.scopeStamp(), value)
        val server = MockWebServer(); server.start(); val access = RecordExplanationAccess(api(server), v)
        server.enqueue(denial(403).setBodyDelay(300, TimeUnit.MILLISECONDS))
        val pending = async { runCatching { access.revalidate() } }
        withContext(Dispatchers.IO) { server.takeRequest() }
        cache.put(v.scopeStamp(), value.copy(id = "new"))
        assertEquals(403, (pending.await().exceptionOrNull() as? HttpException)?.code())
        assertEquals(listOf("new"), cache.allIds(v.scopeStamp()))
        server.shutdown()
    }
    @Test fun `paused read cannot repopulate after wipe and same-account re-entry`() = runBlocking {
        val v = vault(); val value = out(); val family = value.result!!.sources.first().family_id
        val server = MockWebServer(); server.start(); val access = RecordExplanationAccess(api(server), v)
        server.enqueue(response(value).setBodyDelay(300, TimeUnit.MILLISECONDS))
        val pending = async { runCatching { access.read(family, value.id) } }
        withContext(Dispatchers.IO) { server.takeRequest() }
        v.wipeAll(); v.setActiveScope("user", family)
        assertTrue(pending.await().exceptionOrNull() is CancellationException)
        assertTrue(RecordExplanationCache(v).allIds(v.scopeStamp()).isEmpty())
        server.shutdown()
    }
    @Test fun `delayed successful read cannot resurrect an authoritatively revoked source`() = runBlocking {
        for ((cached, denial) in listOf(false to "source", true to "source", false to "id", true to "id", true to "status")) {
            val v = vault(); val value = out(); val family = value.result!!.sources.first().family_id
            val cache = RecordExplanationCache(v)
            if (cached) cache.put(v.scopeStamp(), value)
            val server = MockWebServer(); server.start(); val access = RecordExplanationAccess(api(server), v)
            server.enqueue(response(value).setBodyDelay(500, TimeUnit.MILLISECONDS))
            server.enqueue(if (denial == "status") response(listOf(CacheStatusOut(value.id, CacheStatusOutStatus.discard))) else denial(403))
            val pending = async { runCatching { access.read(family, value.id) } }
            withContext(Dispatchers.IO) { server.takeRequest() }
            if (denial == "status") access.revalidate()
            else assertTrue(runCatching { if (denial == "source") access.open(family, value.result.sources.first().source) else access.read(family, value.id) }.exceptionOrNull() is HttpException)
            assertTrue("cached=$cached denial=$denial", pending.await().exceptionOrNull() is CancellationException)
            assertTrue(cache.allIds(v.scopeStamp()).isEmpty())
            server.shutdown()
            assertTrue(runCatching { access.read(family, value.id) }.isFailure)
        }
    }
    @Test fun `usable reconciliation does not cancel unrelated in flight read`() = runBlocking {
        val v = vault(); val value = out(); val cache = RecordExplanationCache(v)
        cache.put(v.scopeStamp(), value)
        val server = MockWebServer(); server.start(); val access = RecordExplanationAccess(api(server), v)
        server.enqueue(response(value).setBodyDelay(300, TimeUnit.MILLISECONDS))
        server.enqueue(response(listOf(CacheStatusOut(value.id, CacheStatusOutStatus.usable))))
        val pending = async { access.read(value.result!!.sources.first().family_id, value.id) }
        withContext(Dispatchers.IO) { server.takeRequest() }
        access.revalidate()
        assertEquals(value.id, pending.await().out.id)
        server.shutdown()
    }
    /** While an explanation generates, the reader polls its queued artifact every 2 s. Reading an
     *  artifact that was never saved evicts nothing, so it must not move the revision fence: it did,
     *  and a discovery or a saved-question list DossierMD had answered meanwhile ended in a
     *  CancellationException the reader swallows ("No saved questions on this page.", a related
     *  record dropped without a word). A real eviction still moves it. Twin: iOS
     *  testAQueuedPollTickNeitherMovesTheFenceNorCancelsDiscovery. */
    @Test fun `a queued poll tick neither moves the fence nor cancels an answered discovery or saved list`() = runBlocking {
        val preview = fixture["cases"].asJsonArray[0].asJsonObject["source_preview"].toString()
        val v = vault(); val value = out(); val source = value.result!!.sources.first(); val family = source.family_id
        val cache = RecordExplanationCache(v); cache.put(v.scopeStamp(), value)
        val gate = java.util.concurrent.CountDownLatch(1); val started = java.util.concurrent.CountDownLatch(2)
        val artifact = java.util.concurrent.atomic.AtomicReference(response(ExplanationOut(id = "queued-artifact", state = ExplanationOutState.queued)))
        val server = MockWebServer()
        server.dispatcher = object : okhttp3.mockwebserver.Dispatcher() {
            override fun dispatch(request: okhttp3.mockwebserver.RecordedRequest): MockResponse {
                val path = request.path.orEmpty()
                if (path.contains("/sources/") || path.contains("/saved-questions")) {
                    started.countDown(); gate.await(5, TimeUnit.SECONDS)
                    return if (path.contains("/sources/")) MockResponse().setBody(preview).addHeader("Content-Type", "application/json")
                        else response(SavedQuestionsPage(emptyList()))
                }
                return artifact.get()
            }
        }
        server.start()
        try {
            val access = RecordExplanationAccess(api(server, callTimeoutSeconds = 5), v)
            val revision = cache.revision(v.scopeStamp())
            val discovery = async(Dispatchers.IO) { runCatching { access.open(family, source.source) } }
            val list = async(Dispatchers.IO) { runCatching { access.savedQuestions(family, source.member_id) } }
            withContext(Dispatchers.IO) { assertTrue(started.await(5, TimeUnit.SECONDS)) }
            assertEquals(ExplanationOutState.queued, access.read(family, "queued-artifact").out.state)
            val afterTick = cache.revision(v.scopeStamp())
            gate.countDown()
            assertNotNull("DossierMD answered the discovery: ${discovery.await().exceptionOrNull()}", discovery.await().getOrNull()?.preview)
            assertTrue("DossierMD answered the saved list: ${list.await().exceptionOrNull()}", list.await().isSuccess)
            assertEquals("nothing was evicted", revision, afterTick)
            artifact.set(response(value.copy(state = ExplanationOutState.failed, result = null)))
            access.read(family, value.id)
            assertEquals("a real eviction still moves the fence", revision + 1, cache.revision(v.scopeStamp()))
            assertNull(cache.get(v.scopeStamp(), value.id))
        } finally { gate.countDown(); server.shutdown() }
    }
    /** Only the explanation routes' own "source_not_found" revokes. A reverse proxy's HTML 404, or the
     *  JSON "Not Found" of a server without the route (rolled back to an older version), says nothing
     *  about the saved copies: on the sweep's status check it emptied every saved explanation, and on a
     *  saved-question list every one of the person's.
     *  Twin: iOS testOnlyDossierMDsOwnSourceNotFoundRevokesASavedExplanation. */
    @Test fun `only DossierMD's own source not found revokes a saved explanation`() = runBlocking {
        val v = vault(); val value = questions().let { it.copy(result = it.result!!.copy(saved_question_indices = listOf(1))) }
        val source = value.result!!.sources.first(); val family = source.family_id
        val cache = RecordExplanationCache(v)
        val server = MockWebServer(); server.start(); val access = RecordExplanationAccess(api(server), v)
        try {
            for (path in listOf("read", "open", "save", "saved list", "revalidate")) for (answer in listOf("html", "Not Found", "source_not_found")) {
                cache.put(v.scopeStamp(), value)
                server.enqueue(if (answer != "html") denial(404, answer) else MockResponse().setResponseCode(404).setBody("<html>Not Found</html>").addHeader("Content-Type", "text/html"))
                runCatching { when (path) {
                    "read" -> access.read(family, value.id)
                    "open" -> access.open(family, source.source)
                    "save" -> access.saveQuestions(family, value.id, emptyList())
                    "saved list" -> access.savedQuestions(family, source.member_id)
                    else -> access.revalidate()
                } }
                assertEquals("$path $answer", if (answer == "source_not_found") emptyList() else listOf(value.id), cache.allIds(v.scopeStamp()))
            }
        } finally { server.shutdown() }
    }
    /** DossierMD answers a repeated delete as done, so a 404 is a refusal: it surfaces and the saved copy
     *  stays, never "deleted". Twin: iOS testARefusedDeleteKeepsTheSavedCopy. */
    @Test fun `a refused delete keeps the saved copy`() = runBlocking {
        val v = vault(); val value = out(); val family = value.result!!.sources.first().family_id
        val cache = RecordExplanationCache(v); cache.put(v.scopeStamp(), value)
        val server = MockWebServer(); server.start(); val access = RecordExplanationAccess(api(server), v)
        try {
            for (refused in listOf(denial(404), denial(404, "Not Found"), appliance(404), denial(403))) {
                server.enqueue(refused)
                assertTrue(runCatching { access.delete(family, value.id) }.exceptionOrNull() is HttpException)
                assertEquals(listOf(value.id), cache.allIds(v.scopeStamp()))
            }
            server.enqueue(MockResponse().setResponseCode(204))
            access.delete(family, value.id)
            assertTrue(cache.allIds(v.scopeStamp()).isEmpty())
        } finally { server.shutdown() }
    }
    /** An answer that is not a denial (a rate limit, another 422) evicts nothing and says so plainly.
     *  Twin: iOS testOnlyADenialReadsAsUnavailable. */
    @Test fun `only a denial reads as unavailable`() {
        fun failure(code: Int, detail: String) = HttpException(retrofit2.Response.error<Any>(code, "{\"detail\":\"$detail\"}".toResponseBody("application/json".toMediaType())))
        for (denied in listOf(failure(401, "x"), failure(403, "x"), failure(404, "source_not_found"), failure(422, "excluded_from_processing"))) {
            assertTrue(explanationDenied(denied))
            assertEquals("Gone.", explanationReadFailure(denied, "Gone."))
        }
        for (answered in listOf(failure(429, "slow_down"), failure(422, "selection_required"))) {
            assertFalse(explanationDenied(answered)); assertTrue(explanationAnswered(answered))
            assertEquals(EXPLANATION_READ_FAILED, explanationReadFailure(answered, "Gone."))
        }
        for (unasked in listOf(failure(404, "Not Found"), failure(503, "down"), java.net.ConnectException("offline"))) {
            assertFalse(explanationDenied(unasked)); assertFalse(explanationAnswered(unasked))
            assertEquals(EXPLANATION_UNREACHABLE, explanationReadFailure(unasked, "Gone."))
        }
    }
    @Test fun `cache revalidation batches all ids and preserves concurrent addition`() = runBlocking {
        val v = vault(); val value = out(); val cache = RecordExplanationCache(v); val stamp = v.scopeStamp()
        repeat(205) { cache.put(stamp, value.copy(id = "id-$it")) }
        val server = MockWebServer(); server.start(); val access = RecordExplanationAccess(api(server), v)
        repeat(3) { batch -> server.enqueue(response((batch*100 until minOf((batch+1)*100,205)).map { CacheStatusOut("id-$it", CacheStatusOutStatus.discard) }).setBodyDelay(100, TimeUnit.MILLISECONDS)) }
        val pending = async { access.revalidate() }
        withContext(Dispatchers.IO) { server.takeRequest() }
        cache.put(stamp, value.copy(id = "new"))
        pending.await()
        assertEquals(listOf("new"), cache.allIds(stamp))
        assertEquals(3, server.requestCount)
        server.shutdown()
    }

    @Test fun `record explanation years use the canonical label and hide metadata`() {
        val original = out().result!!.sources.first()
        for ((approximate, expected) in listOf(false to "2015", true to "Around 2015")) {
            val source = original.copy(source = original.source.copy(kind = SourceKind.record),
                occurred_on = null, canonical = mapOf("date_precision" to "year",
                    "occurred_year" to 2015, "occurred_on_approximate" to approximate))
            assertEquals(expected, explanationDate(source))
        }
        // Gson reads the wire's year as a Double; it is still the same year.
        assertEquals("2015", explanationDate(original.copy(source = original.source.copy(kind = SourceKind.record),
            occurred_on = null, canonical = mapOf("date_precision" to "year", "occurred_year" to 2015.0))))
        assertEquals("Date unknown", explanationDate(original.copy(
            source = original.source.copy(kind = SourceKind.record), occurred_on = null,
            canonical = mapOf("date_precision" to "unknown"))))
        assertFalse(showExplanationField("date_precision"))
        assertFalse(showExplanationField("occurred_year"))
    }

    @Test fun `a lab result's range source is labelled and its report flag stays technical`() {
        // TWIN: web recordExplanationPresentation ↔ iOS RecordExplanationTests.
        assertTrue(showExplanationField("ref_source"))
        assertEquals("Reference range source", explanationFieldLabel("ref_source"))
        assertEquals("suggested", explanationValue("suggested"))
        assertFalse(showExplanationField("report_flag"))
        assertFalse(showExplanationField("flag_source"))
    }

    @Test fun `record candidates carry the canonical date label`() {
        val year = RecordOut(id = "r", member_id = "m", record_type = "condition", title = "Asthma", date_precision = "year", occurred_year = 2015, occurred_on_approximate = true)
        assertEquals("Around 2015", recordCandidate(year, linked = false).dateLabel)
        val unknown = RecordOut(id = "u", member_id = "m", record_type = "condition", title = "Asthma", date_precision = "unknown")
        assertEquals("Date unknown", recordCandidate(unknown, linked = true).dateLabel)
        assertNull(recordCandidate(unknown, linked = true).date)
    }
}
